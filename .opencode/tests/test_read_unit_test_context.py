from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

import read_unit_test_context as tool  # noqa: E402
from unit_test_worktree import WorktreeError, validation_log  # noqa: E402

WORKTREE = "unit-test-worktrees/service-1"
FILES = {
    "app/Service.java": """package app;
import app.model.Order;
import app.port.*;
public class Service extends Base implements UseCase {
    private final Gateway gateway;
    public Service(Gateway gateway) { this.gateway = gateway; }
    @Override public String run(Order order) {
        return gateway.send(order.total()) + Hash.of(order);
    }
}
""",
    "app/Base.java": """package app;
abstract class Base {
    public String template() {
        String value = "a";
        return value.trim();
    }
}
""",
    "app/UseCase.java": """package app;
import app.model.Order;
interface UseCase {
    /** Spec: never returns null. */
    String run(Order order);
}
""",
    "app/Hash.java": """package app;
final class Hash {
    static String of(Object value) {
        String text = pad(value);
        return text + "!";
    }
    private static String pad(Object value) {
        String text = "" + value;
        return text + " ";
    }
}
""",
    "app/Unrelated.java": "package app;\nclass Unrelated {}\n",
    "app/port/Gateway.java": """/* License */
package app.port;
import java.util.List;
import java.util.Map;
public interface Gateway {
    /** Sends the amount. */
    String send(Money amount);
    /** Not used by the service. */
    List<String> history(
        String id
    );
}
""",
    "app/port/Money.java": """package app.port;
public record Money(int cents) {
    public Money {
        if (cents < 0) {
            throw new IllegalArgumentException("negative");
        }
    }
}
""",
    "app/model/Order.java": """package app.model;
import app.port.Money;
public class Order {
    private final Money total;
    private final Customer customer;
    public Order(Money total, Customer customer) {
        this.total = check(total);
        this.customer = customer;
    }
    private static Money check(Money total) {
        if (total == null) { throw new NullPointerException("total"); }
        return total;
    }
    public Money total() { return total; }
    /** Cancels the order. */
    @Deprecated
    @Override
    public void cancel(String reason) {
        if (reason.isBlank()) {
            throw new IllegalStateException(reason);
        }
        audit(reason);
    }
    private void audit(String reason) {
        System.out.println(reason);
        System.out.println("audited");
    }
}
""",
    "app/model/Customer.java": "package app.model;\npublic enum Customer { VIP, NORMAL }\n",
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    for command in (
        ["init", "-q"],
        [*identity, "commit", "-q", "--allow-empty", "-m", "init"],
        ["worktree", "add", "-q", "--detach", WORKTREE],
    ):
        subprocess.run(["git", "-C", str(tmp_path), *command], check=True)
    for name, content in FILES.items():
        path = tmp_path / WORKTREE / "src/main/java" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return tmp_path


def read(repo: Path, omitted: str = "", mode: str = "compact") -> str:
    payload = {"target_class": "app.Service", "worktree": WORKTREE, "omitted": omitted}
    return tool.read(repo, payload, mode)


def test_target_is_complete_and_only_related_classes_are_listed(repo: Path) -> None:
    context = read(repo)
    assert FILES["app/Service.java"].strip() in context
    # Customer 只出現在 Order 的建構子，但測試要靠它建立 Order。
    for name in ("Base", "UseCase", "Hash", "port.Gateway", "port.Money", "model.Customer"):
        assert f"相依類別 app.{name} " in context
    assert "Unrelated" not in context


def test_keeps_everything_the_target_runs_or_a_test_must_build(repo: Path) -> None:
    context = read(repo)
    for kept in (
        'throw new IllegalArgumentException("negative")',  # 值物件驗證
        'throw new NullPointerException("total")',  # 建構子呼叫的私有方法
        'return text + "!";',  # 靜態方法無法用替身取代
        'return text + " ";',
        "VIP, NORMAL",
        "/** Sends the amount. */",
        "/** Spec: never returns null. */",  # 受測方法的規格寫在介面
        "return value.trim();",  # 父類別的公開方法也是受測行為
    ):
        assert kept in context, kept


def test_unused_members_shrink_to_signatures(repo: Path) -> None:
    context = read(repo)
    assert (
        "@Deprecated public void cancel(String reason) "
        "{ /* 省略 6 行，會拋出 IllegalStateException */ }" in context
    )
    assert "List<String> history( String id );" in context
    for removed in ("Cancels the order", "Not used by", "audit(", "License", "java.util.Map"):
        assert removed not in context, removed
    assert "import java.util.List;" in context


def test_full_mode_lists_the_same_classes_without_omission(repo: Path) -> None:
    compact, full = read(repo), read(repo, mode="full")
    headings = [line for line in compact.splitlines() if line.startswith("=====")]
    assert headings == [line for line in full.splitlines() if line.startswith("=====")]
    for name, content in FILES.items():
        assert (content.strip() in full) == (name != "app/Unrelated.java")


def test_omitted_content_can_be_read_back_and_is_counted(repo: Path) -> None:
    read(repo)
    assert "audit(reason);" in read(repo, "app.model.Order#cancel")
    assert FILES["app/model/Order.java"].strip() in read(repo, "app.model.Order")
    with pytest.raises(tool.ContextError, match="cancel"):
        read(repo, "app.model.Order#missing")
    with pytest.raises(tool.ContextError, match="找不到"):
        read(repo, "app.Missing")
    log = validation_log(repo / WORKTREE).with_name(tool.CONTEXT_LOG_NAME)
    entries = [json.loads(line) for line in log.read_text("utf-8").splitlines()]
    assert [(item["omitted"], item["ok"]) for item in entries] == [
        (None, True),
        ("app.model.Order#cancel", True),
        ("app.model.Order", True),
        ("app.model.Order#missing", False),
        ("app.Missing", False),
    ]
    assert entries[0]["bytes"] > entries[1]["bytes"] > 0
    # 紀錄不得放進工作樹，否則驗證工具會當成多餘的變更。
    assert not list((repo / WORKTREE).rglob("*.jsonl"))


def test_large_dependencies_are_named_instead_of_silently_dropped(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool, "MAX_BYTES", 900)
    context = read(repo)
    listing = context.split("篇幅不足而未列出的相依類別")[1]
    assert "app.model.Order" in listing
    assert "省略" not in context.split("相依類別")[0]


def test_unparsable_dependency_is_given_in_full(repo: Path) -> None:
    path = repo / WORKTREE / "src/main/java/app/Hash.java"
    broken = "package app;\nclass Hash { static String of(Object v) { return (; } }"
    path.write_text(broken, encoding="utf-8")
    assert broken in read(repo)


@pytest.mark.parametrize(
    "change",
    [
        {"worktree": "unit-test-worktrees/../src"},
        {"worktree": "unit-test-worktrees/missing"},
        {"target_class": "app.Missing"},
        {"target_class": "../app/Service"},
        {"omitted": "../../pom#x"},
    ],
)
def test_rejects_invalid_requests(repo: Path, change: dict[str, str]) -> None:
    payload = {"target_class": "app.Service", "worktree": WORKTREE, **change}
    with pytest.raises((tool.ContextError, WorktreeError)):
        tool.read(repo, payload, "compact")


def test_command_line_switch(repo: Path) -> None:
    script = str(TOOLS / "read_unit_test_context.py")
    payload = json.dumps({"target_class": "app.Service", "worktree": WORKTREE})

    def run(mode: str) -> dict[str, str]:
        result = subprocess.run(
            [sys.executable, script, "--repo", str(repo)],
            input=payload,
            env={"PATH": "/usr/bin:/bin", "UNIT_TEST_CONTEXT": mode},
            capture_output=True,
            text=True,
        )
        return json.loads(result.stdout)

    assert "省略 6 行" in run("")["context"]
    assert "省略 6 行" not in run("full")["context"]
    assert run("typo")["status"] == "context-failed"

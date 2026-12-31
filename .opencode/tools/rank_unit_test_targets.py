# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "tree-sitter==0.26.1",
#   "tree-sitter-java==0.23.5",
# ]
# ///
"""不呼叫模型，盤點正式 Java 型別並列出還沒決定要不要測的候選。

分數只是給協調代理的參考，要測哪些、先後順序由協調代理決定。

分數來自程式裡的判斷、拒絕、計算與狀態改變。註解、匯入與套件名稱只用來辨識
框架轉接層並降低權重，不會因為名稱叫 Service 就加分。被越多型別使用的規則，
出錯影響越大，所以小幅加分。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import tree_sitter_java
from maven_layout import (
    ROOT,
    SOURCE_ROOT,
    documentation_files,
    missing_pom_message,
    read_source,
    source_modules,
    candidate_file,
    unsupported_modules,
)
from tree_sitter import Language, Node, Parser
from read_unit_test_specs import forget_reading
from submit_unit_test import publish_target
from unit_test_plan import (
    BLOCKED,
    EXCLUDED,
    ON_BRANCH,
    PENDING,
    SKIPPED,
    TESTED,
    UNDECIDED,
    State,
    classify,
    pending,
    preview,
    read_plan,
    unpublished_runs,
    write_inventory,
    write_plan,
    write_report,
)
from unit_test_records import Inventory
from unit_test_worktree import WorktreeError, content_hash
from validate_unit_test import RequestError as TargetError

BRANCH_PREFIX = "opencode/unit-test"
# 一次列出的上限；其餘在這批決定後再盤點，避免清單太長而看漏。
MAX_SHOWN = 100

# 每種程式內容的分數；空值檢查最容易寫，也最不像商業規則，所以最低。
WEIGHTS = {
    "判斷": 2,
    "拒絕": 2,
    "計算": 2,
    "界線比較": 1,
    "狀態改變": 1,
    "空值檢查": 1,
}
ADAPTER_FACTOR = 0.5
DATABASE_FACTOR = 0.25
# 每多一個使用者加 5%，最多加 50%。
USER_BONUS = 0.05
MAX_COUNTED_USERS = 10

TYPE_KINDS = {
    "class_declaration",
    "record_declaration",
    "enum_declaration",
    "interface_declaration",
    "annotation_type_declaration",
}
GENERATED_METHODS = {"equals", "hashCode", "toString"}
CONFIGURATION = {"Configuration", "SpringBootApplication", "TestConfiguration"}
WEB = {"RestController", "Controller", "ControllerAdvice", "RestControllerAdvice"}
SPRING_DATA_REPOSITORY = re.compile(
    r"\b(?:Reactive)?(?:Jpa|Crud|ListCrud|PagingAndSorting|ListPagingAndSorting"
    r"|Mongo|Elasticsearch|Neo4j|Cassandra|R2dbc|Jdbc)?Repository\s*<"
)
DATABASE_IMPORT = re.compile(
    r"^(?:javax?\.sql\.|org\.springframework\.(?:jdbc|r2dbc)\."
    r"|(?:javax|jakarta)\.persistence\.(?:EntityManager|Query|TypedQuery|criteria)"
    r"|org\.hibernate\.Session|org\.(?:apache\.ibatis|mybatis|jooq)\.)"
)
ADAPTER_PACKAGES = {
    "adapter",
    "adapters",
    "config",
    "configuration",
    "controller",
    "controllers",
    "dao",
    "infra",
    "infrastructure",
    "persistence",
    "web",
}

BRANCH_NODES = {
    "ternary_expression",
    "for_statement",
    "enhanced_for_statement",
    "while_statement",
    "do_statement",
    "catch_clause",
}
ARITHMETIC = {"+", "-", "*", "/", "%"}
DECIMAL_METHODS = {
    "abs",
    "add",
    "divide",
    "max",
    "min",
    "multiply",
    "negate",
    "remainder",
    "setScale",
    "subtract",
}
DECIMAL_TYPE = re.compile(rb"\bBig(?:Decimal|Integer)\b")
TIME_METHOD = re.compile(r"(?:plus|minus)(?:[A-Z]\w*)?|truncatedTo|between")
COMPARISON_METHODS = {"compareTo", "isAfter", "isBefore"}
# 用方法呼叫表達的判斷，包含 Stream、Optional 與 Vavr 的樣式比對。
DECISION_METHODS = {
    "Case",
    "allMatch",
    "anyMatch",
    "dropWhile",
    "filter",
    "ifPresentOrElse",
    "noneMatch",
    "takeWhile",
}
REJECTION_METHODS = {"getOrElseThrow", "orElseThrow"}
BLANK_CHECK = re.compile(
    r"\(*(?:[\w.()]+\s*[!=]=\s*null|null\s*[!=]=\s*[\w.()]+"
    r"|!?[\w.()]+\.(?:isBlank|isEmpty)\(\)"
    r"|!?\w*(?:StringUtils|ObjectUtils|CollectionUtils)\.\w+\([\w.()]*\))\)*"
)

EXCLUDED_CONFIGURATION = "設定或啟動類別，應由啟動或整合測試檢查"
EXCLUDED_REPOSITORY = (
    "Spring Data repository，查詢由框架產生，要接資料庫才測得到，請用整合測試"
)
EXCLUDED_INTERFACE = "純介面或註解，沒有可執行的內容"
EXCLUDED_CONSTANTS = "只有常數的 enum"
EXCLUDED_DATABASE = "只呼叫資料庫，沒有自己的判斷，請用整合測試"
EXCLUDED_WEB = "只轉接 HTTP，沒有自己的判斷，請用 Web 層測試"
EXCLUDED_NO_LOGIC = "沒有判斷、計算或驗證，例如資料類別、單純轉換或轉呼叫"
EXCLUDED_NO_TYPE = "檔案內沒有同名型別或無法解析"
EXCLUDED_NOT_MAVEN = "所在目錄沒有 pom.xml，不是 Maven 模組"
EXCLUDED_DUPLICATE = "多個模組有同名類別，無法判斷要測哪一個"
EXCLUDED_SHARED_FILE = "寫在其他型別的檔案裡，驗證工具不支援，請先拆成獨立檔案"


UNSUPPORTED = {EXCLUDED_NO_TYPE, EXCLUDED_SHARED_FILE, EXCLUDED_DUPLICATE, EXCLUDED_NOT_MAVEN}
DOUBTFUL = {EXCLUDED_NO_LOGIC, EXCLUDED_WEB, EXCLUDED_DATABASE}


class RequestError(RuntimeError):
    """可安全回傳給代理的輸入或環境錯誤。"""


@dataclass
class JavaType:
    name: str
    source: PurePosixPath
    module: PurePosixPath = ROOT
    factor: float = 1
    users: int = 0
    signals: Counter[str] = field(default_factory=Counter)
    adapter: str | None = None
    excluded: str | None = None
    specs: set[str] = field(default_factory=set)
    has_test: bool = False
    test_branch: str | None = None

    @property
    def score(self) -> float:
        points = sum(WEIGHTS[key] * count for key, count in self.signals.items())
        bonus = 1 + USER_BONUS * min(self.users, MAX_COUNTED_USERS)
        return round(points * self.factor * bonus, 1)

    @property
    def simple_name(self) -> str:
        return self.name.rsplit(".", 1)[-1]

    @property
    def test_file(self) -> PurePosixPath:
        return candidate_file(self.module, self.name)

    @property
    def reason(self) -> str:
        counts = "、".join(
            f"{name} {self.signals[name]}" for name in WEIGHTS if self.signals[name]
        )
        if counts and self.users:
            counts += f"、{self.users} 個型別使用"
        return (
            f"{counts}（{self.adapter}，降低排序）"
            if counts and self.adapter
            else counts
        )


def text(node: Node | None) -> str:
    return node.text.decode("utf-8", "replace") if node and node.text else ""


def required_child(node: Node, name: str) -> Node:
    """取得語法上一定存在的子節點；沒有就代表原始碼有語法錯誤。"""
    child = node.child_by_field_name(name)
    if child is None:
        line = node.start_point[0] + 1
        raise RequestError(f"Java 原始碼第 {line} 行有語法錯誤，無法分析")
    return child


def annotation_names(declaration: Node) -> set[str]:
    return {
        text(node.child_by_field_name("name")).rsplit(".", 1)[-1]
        for modifiers in declaration.children
        if modifiers.type == "modifiers"
        for node in modifiers.children
        if node.type in ("marker_annotation", "annotation")
    }


def split_condition(node: Node) -> Iterator[Node]:
    if node.type == "parenthesized_expression":
        yield from split_condition(node.named_children[0])
    elif node.type == "binary_expression" and text(
        node.child_by_field_name("operator")
    ) in ("&&", "||"):
        yield from split_condition(required_child(node, "left"))
        yield from split_condition(required_child(node, "right"))
    else:
        yield node


def joins_text(node: Node) -> bool:
    """判斷 `+` 是否在串接字串，而不是計算。"""
    if node.type == "string_literal":
        return True
    return node.type in ("binary_expression", "parenthesized_expression") and any(
        joins_text(child) for child in node.named_children
    )


def only_throws(node: Node) -> bool:
    body = [child for child in node.named_children if "comment" not in child.type]
    if node.type == "block":
        return len(body) == 1 and only_throws(body[0])
    return node.type == "throw_statement"


class SignalCounter:
    def __init__(self, uses_decimal: bool) -> None:
        self.uses_decimal = uses_decimal
        self.counts: Counter[str] = Counter()

    def visit(self, node: Node, in_constructor: bool = False) -> None:
        kind = node.type
        if kind == "method_declaration":
            in_constructor = False
            if text(node.child_by_field_name("name")) in GENERATED_METHODS:
                return
        elif kind in ("constructor_declaration", "compact_constructor_declaration"):
            in_constructor = True
        elif kind == "if_statement" and self.count_if(node):
            alternative = node.child_by_field_name("alternative")
            if alternative:
                self.visit(alternative, in_constructor)
            return
        elif kind in BRANCH_NODES:
            self.counts["判斷"] += 1
        elif kind == "switch_label":
            self.counts["判斷"] += text(node) != "default"
        elif kind == "throw_statement":
            self.counts["拒絕"] += 1
        elif kind == "binary_expression":
            self.count_operator(node)
        elif kind == "method_invocation":
            self.count_call(node)
        elif kind in ("assignment_expression", "update_expression"):
            self.count_assignment(node, in_constructor)
        for child in node.named_children:
            self.visit(child, in_constructor)

    def count_if(self, node: Node) -> bool:
        """整個條件都是空值檢查，而且只丟例外時，視為一項空值檢查。"""
        conditions = list(split_condition(required_child(node, "condition")))
        if all(
            BLANK_CHECK.fullmatch(text(part)) for part in conditions
        ) and only_throws(required_child(node, "consequence")):
            self.counts["空值檢查"] += 1
            return True
        self.counts["判斷"] += len(conditions)
        return False

    def count_operator(self, node: Node) -> None:
        operator = text(node.child_by_field_name("operator"))
        if operator in ("<", "<=", ">", ">="):
            self.counts["界線比較"] += 1
        elif operator in ARITHMETIC and not joins_text(node):
            self.counts["計算"] += 1

    def count_call(self, node: Node) -> None:
        name = text(node.child_by_field_name("name"))
        # Vavr 的 Case($(), ...) 等於 switch 的 default。
        if name in DECISION_METHODS and not text(
            node.child_by_field_name("arguments")
        ).startswith("($(),"):
            self.counts["判斷"] += 1
        elif name in REJECTION_METHODS:
            self.counts["拒絕"] += 1
        elif name in COMPARISON_METHODS:
            self.counts["界線比較"] += 1
        elif TIME_METHOD.fullmatch(name) or (
            self.uses_decimal and name in DECIMAL_METHODS
        ):
            self.counts["計算"] += 1

    def count_assignment(self, node: Node, in_constructor: bool) -> None:
        if in_constructor:
            return
        if node.type == "update_expression":
            changed = node.named_children[0]
        else:
            changed = required_child(node, "left")
            value = required_child(node, "right")
            # setter 只是把參數存進欄位。
            if value.type == "identifier" and is_setter(node):
                return
            if text(node.child_by_field_name("operator")) != "=" and not joins_text(
                value
            ):
                self.counts["計算"] += 1
        if changed.type == "field_access":
            self.counts["狀態改變"] += 1


def is_setter(node: Node) -> bool:
    method: Node | None = node
    while method and method.type != "method_declaration":
        method = method.parent
    return method is not None and text(method.child_by_field_name("name")).startswith("set")


def has_code(declaration: Node) -> bool:
    """介面或 enum 是否含有可執行的方法、建構子或 lambda。"""
    pending = [declaration]
    while pending:
        node = pending.pop()
        if node.type == "lambda_expression" or (
            node.type in ("method_declaration", "constructor_declaration")
            and node.child_by_field_name("body")
        ):
            return True
        pending.extend(node.named_children)
    return False


def analyze(
    name: str, source: PurePosixPath, content: bytes, parser: Parser
) -> list[JavaType]:
    """分析一個檔案；第一個是和檔案同名的型別，其餘是寫在同一檔案、含有規則的型別。"""
    root = parser.parse(content).root_node
    package, _, simple_name = name.rpartition(".")
    declarations = {
        text(node.child_by_field_name("name")): node
        for node in root.named_children
        if node.type in TYPE_KINDS
    }
    if simple_name not in declarations:
        return [JavaType(name, source, excluded=EXCLUDED_NO_TYPE)]
    main_type = JavaType(name, source)
    classify_type(main_type, declarations.pop(simple_name), root, content)
    types = [main_type]
    for other, declaration in declarations.items():
        java_type = JavaType(f"{package}.{other}" if package else other, source)
        classify_type(java_type, declaration, root, content)
        if not java_type.excluded:
            java_type.excluded = EXCLUDED_SHARED_FILE
            types.append(java_type)
    return types


def classify_type(
    java_type: JavaType, declaration: Node, root: Node, content: bytes
) -> None:
    name = java_type.name
    annotations = annotation_names(declaration)
    header = content[
        declaration.start_byte : required_child(declaration, "body").start_byte
    ]
    interface = declaration.type == "interface_declaration"
    if annotations & CONFIGURATION:
        java_type.excluded = EXCLUDED_CONFIGURATION
    elif interface and (
        "Repository" in annotations
        or SPRING_DATA_REPOSITORY.search(header.decode("utf-8", "replace"))
    ):
        java_type.excluded = EXCLUDED_REPOSITORY
    elif declaration.type == "annotation_type_declaration" or (
        interface and not has_code(declaration)
    ):
        java_type.excluded = EXCLUDED_INTERFACE
    elif not has_code(declaration) and declaration.type == "enum_declaration":
        java_type.excluded = EXCLUDED_CONSTANTS
    if java_type.excluded:
        return

    counter = SignalCounter(bool(DECIMAL_TYPE.search(content)))
    counter.visit(required_child(declaration, "body"))
    java_type.signals = +counter.counts

    imports = [
        re.sub(r"^import\s+(?:static\s+)?|\s*;$", "", text(node))
        for node in root.named_children
        if node.type == "import_declaration"
    ]
    if annotations & WEB:
        java_type.factor, java_type.adapter = ADAPTER_FACTOR, "HTTP 轉接"
    elif "Entity" not in annotations and (
        "Repository" in annotations or any(map(DATABASE_IMPORT.match, imports))
    ):
        java_type.factor, java_type.adapter = DATABASE_FACTOR, "資料庫存取"
    elif "ConfigurationProperties" in annotations:
        java_type.factor, java_type.adapter = ADAPTER_FACTOR, "設定值"
    elif ADAPTER_PACKAGES & set(name.lower().split(".")[:-1]):
        java_type.factor, java_type.adapter = ADAPTER_FACTOR, "套件名稱像轉接層"

    if not java_type.signals:
        java_type.excluded = {
            "資料庫存取": EXCLUDED_DATABASE,
            "HTTP 轉接": EXCLUDED_WEB,
        }.get(java_type.adapter or "", EXCLUDED_NO_LOGIC)


def scan(repo: Path) -> list[JavaType]:
    modules = source_modules(repo)
    if not any((repo / module / "pom.xml").is_file() for module in modules):
        if not (repo / "pom.xml").is_file():
            raise RequestError(missing_pom_message(repo, ROOT))
        raise RequestError(f"找不到 {SOURCE_ROOT}；目前只支援 Maven 標準目錄")
    parser = Parser(Language(tree_sitter_java.language()))
    specs = read_specs(repo)
    types: list[JavaType] = []
    users: Counter[str] = Counter()
    paths = [
        (item, path)
        for item in modules
        for path in sorted((repo / item / SOURCE_ROOT).rglob("*.java"))
    ]
    for module, path in paths:
        if path.name in ("package-info.java", "module-info.java"):
            continue
        relative = path.relative_to(repo / module / SOURCE_ROOT)
        source_text = read_source(path)
        content = source_text.encode()
        code = re.sub(
            r"^\s*(?:import|package)\s.*$", "", source_text, flags=re.MULTILINE
        )
        users.update(set(re.findall(r"\b[A-Z]\w*", code)) - {path.stem})
        found = analyze(
            ".".join(relative.with_suffix("").parts),
            module / SOURCE_ROOT / relative.as_posix(),
            content,
            parser,
        )
        found[0].specs = {
            spec
            for spec, words in specs.items()
            if spec in source_text or path.stem in words
        }
        for java_type in found:
            java_type.module = module
            if not (repo / module / "pom.xml").is_file():
                java_type.excluded = EXCLUDED_NOT_MAVEN
        found[0].has_test = (repo / found[0].test_file).is_file()
        types.extend(found)
    for java_type in types:
        java_type.users = users[java_type.simple_name]
    # 計畫以類別全名記錄，同名時只留一項並標成不支援。
    unique = {java_type.name: java_type for java_type in types}
    for name, count in Counter(java_type.name for java_type in types).items():
        if count > 1:
            unique[name].excluded = EXCLUDED_DUPLICATE
    return list(unique.values())


def read_specs(repo: Path) -> dict[str, set[str]]:
    """回傳規格檔路徑與其中出現的字詞，用來找出點名某個型別的規格。"""
    return {
        path.relative_to(repo).as_posix(): set(
            re.findall(r"[A-Za-z_]\w*", read_source(path), re.ASCII)
        )
        for path in documentation_files(repo)
        if path.suffix.lower() in ("", ".adoc", ".md", ".rst", ".txt")
    }


def git(repo: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.quotePath=false", *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise RequestError(f"Git 指令失敗：{result.stderr.strip()[-1000:]}")
    return result.stdout.strip()


def mark_test_branches(repo: Path, types: list[JavaType]) -> None:
    """標出已推過測試、但測試還沒合併進目前版本的型別，避免每次都重做同一批。"""
    waiting = {
        java_type.test_file.as_posix(): java_type
        for java_type in types
        if not java_type.has_test
    }
    refs = git(
        repo, "for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes"
    ).splitlines()
    for ref in refs:
        if f"{BRANCH_PREFIX}/" not in ref:
            continue
        files = git(repo, "ls-tree", "-r", "--name-only", ref)
        for path in files.splitlines():
            if path in waiting:
                waiting[path].test_branch = ref


def changed_sources(repo: Path, reference: str) -> set[str]:
    try:
        commit = git(
            repo,
            "rev-parse",
            "--verify",
            "--quiet",
            "--end-of-options",
            f"{reference}^{{commit}}",
        )
    except RequestError as exc:
        raise RequestError(f"找不到 Git 版本：{reference}") from exc
    return set(
        git(
            repo,
            "diff",
            "--name-only",
            "--diff-filter=d",
            f"{commit}...HEAD",
            "--",
            f":(glob)**/{SOURCE_ROOT}/**",
        ).splitlines()
    )


def match_scope(
    types: list[JavaType], scope: list[str]
) -> tuple[list[JavaType], list[JavaType]]:
    """回傳（直接指定的型別, 指定套件內的型別）。"""
    named: list[JavaType] = []
    packaged: list[JavaType] = []
    for item in dict.fromkeys(scope):
        exact = [t for t in types if item in (t.name, t.simple_name)]
        inside = [t for t in types if f".{item}." in f".{t.name}"]
        if not exact and not inside:
            raise RequestError(f"找不到指定的類別或套件：{item}")
        named.extend(t for t in exact if t not in named)
        if not exact:
            packaged.extend(t for t in inside if t not in packaged)
    return named, [t for t in packaged if t not in named]


def check_latest(repo: Path) -> str:
    """和遠端的實際版本比對。雲端對話可能還原到舊的快照，分支名稱對，內容卻是舊的。"""
    try:
        remote, branch = publish_target(repo)
    except TargetError as exc:
        return f"沒有核對：{exc}"
    try:
        answer = git(repo, "ls-remote", remote, f"refs/heads/{branch}")
    except RequestError as exc:
        return f"沒有核對，連不到遠端：{exc}"
    latest = answer.partition("\t")[0]
    if not latest:
        return f"沒有核對：遠端沒有 {branch} 分支"
    try:
        # 本機沒有這個提交時也會失敗，同樣代表不是最新版。
        git(repo, "merge-base", "--is-ancestor", latest, "HEAD")
    except RequestError as exc:
        raise RequestError(
            f"程式不是最新版：遠端 {remote}/{branch} 是 {latest[:7]}，"
            f"目前是 {git(repo, 'rev-parse', '--short=7', 'HEAD')}。請先更新再重新執行"
        ) from exc
    return f"已包含 {remote}/{branch} 的最新提交 {latest[:7]}"


def rank(repo: Path, request: dict[str, Any]) -> dict[str, Any]:
    version = check_latest(repo)
    types = scan(repo)
    mark_test_branches(repo, types)
    types.sort(key=lambda t: (-t.score, t.name))

    scope = request.get("scope") or []
    named, pool = match_scope(types, scope) if scope else ([], types)
    unsupported = [t.name for t in named if t.excluded in UNSUPPORTED]
    if unsupported:
        raise RequestError(f"驗證工具只支援有同名檔案、而且只出現在一個模組的型別："
            f"{'、'.join(unsupported)}")
    changed_since = request.get("changed_since")
    if changed_since:
        changed = changed_sources(repo, changed_since)
        pool = [t for t in pool if t.source.as_posix() in changed]

    forget_reading(repo)
    plan = read_plan(repo)
    requested = {t.name for t in named}
    in_scope = requested | {t.name for t in pool}
    inventory: Inventory = {
        "head": git(repo, "rev-parse", "HEAD"),
        "types": {
            t.name: {
                "source_sha256": content_hash(repo / t.source),
                "signals": t.reason,
                "excluded": t.excluded,
                "unsupported": t.excluded in UNSUPPORTED,
                "has_test": t.has_test,
                "test_branch": t.test_branch,
                "in_scope": t.name in in_scope,
                "requested": t.name in requested,
                # 程式有改動時，舊測試可能已經不夠，所以有測試也要重新決定。
                "redo": bool(changed_since),
            }
            for t in types
        },
        "shown": [],
    }
    # 工程師再次直接指定時要重新決定；正在排隊的維持原計畫。
    before = classify(repo, inventory, plan)
    for name in requested & plan.keys():
        if before[name].status != PENDING:
            del plan[name]
    write_plan(repo, plan)
    states = classify(repo, inventory, plan)

    undecided = [t for t in types if (states.get(t.name) or ("",))[0] == UNDECIDED]
    shown = undecided[:MAX_SHOWN]
    inventory["shown"] = [t.name for t in shown]
    write_inventory(repo, inventory)

    groups: dict[str, list[str]] = {}
    for t in shown:
        groups.setdefault(t.name.rpartition(".")[0], []).append(describe(t))
    covered = [n for n, state in states.items() if state.status in (TESTED, ON_BRANCH)]
    return {
        "status": "ranked",
        "version": version,
        "scanned": len(types),
        "in_scope": len(in_scope),
        "to_decide": groups,
        "to_decide_later": len(undecided) - len(shown),
        "planned": preview(pending(states, plan)),
        "blocked": {
            name: state.detail
            for name, state in states.items()
            if state.status == BLOCKED
        },
        "unpublished_runs": unpublished_runs(repo),
        "already_tested": preview(covered),
        "skipped_before": sum(state.status == SKIPPED for state in states.values()),
        "excluded": excluded_groups(types, states),
        "unsupported_modules": unsupported_modules(repo),
        # 工作樹共用同一個 Git 目錄；寫在那裡不會弄髒工作目錄，準備工具才能執行。
        "report": write_report(repo, inventory, plan, states),
    }


def describe(java_type: JavaType) -> str:
    """一個型別一行，讓協調代理不必打開原始碼就能先判斷。"""
    parts = [
        java_type.simple_name,
        f"{java_type.score:g} 分",
        java_type.reason or java_type.excluded or "",
    ]
    if java_type.specs:
        parts.append("規格提到：" + "、".join(sorted(java_type.specs)))
    if java_type.has_test:
        parts.append("已有測試")
    if java_type.test_branch:
        parts.append(f"測試在未合併分支 {java_type.test_branch}")
    return "｜".join(parts)


def excluded_groups(
    types: list[JavaType], states: dict[str, State]
) -> dict[str, dict[str, Any]]:
    """程式排除的數量與理由；可能誤判的理由附上名稱，協調代理可以改列為要測。"""
    groups: dict[str, list[str]] = {}
    for t in types:
        if t.name in states and states[t.name].status == EXCLUDED:
            groups.setdefault(t.excluded or "", []).append(t.simple_name)
    return {
        reason: {"count": len(names)}
        | ({"classes": names[:MAX_SHOWN]} if reason in DOUBTFUL else {})
        for reason, names in sorted(groups.items(), key=lambda item: -len(item[1]))
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    args = parser.parse_args()
    try:
        result = rank(Path(args.repo).resolve(), json.load(sys.stdin))
        successful = True
    except (RequestError, WorktreeError, OSError) as exc:
        result = {"status": "ranking-failed", "message": str(exc)}
        successful = False
    except Exception as exc:  # noqa: BLE001 - CLI 邊界需回傳結構化錯誤
        result = {"status": "internal-error", "message": str(exc)}
        successful = False
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if successful else 3


if __name__ == "__main__":
    raise SystemExit(main())

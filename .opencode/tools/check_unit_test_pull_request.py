"""在 CI 重新驗證 AI 寫的測試 PR，不依賴本機的驗證紀錄。

每個類別都用本機同一套 `validate()`，因此固定規則、測試、覆蓋率與突變測試的標準相同。
不呼叫模型，也不需要密鑰。
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

from maven_layout import SOURCE_ROOT, TEST_ROOT, class_path, candidate_file
from unit_test_feedback import concise_result
from unit_test_records import Combinations, ValidationResult
from unit_test_survivors import split_confirmed
from unit_test_worktree import GIT_TIMEOUT_SECONDS, WorktreeError
from validate_unit_test import (
    RequestError,
    Target,
    install_signal_handlers,
    run_command,
    validate,
)

CASE_ID = re.compile(r"\bUT-[0-9]{3,}\b")


def changed_files(repo: Path, base: str) -> list[tuple[str, str]]:
    """列出 PR 相對於目標分支的變更：（狀態、路徑）。"""
    result = run_command(
        ["git", "diff", "--name-status", "--no-renames", "-z", f"{base}...HEAD"],
        cwd=repo,
        timeout=GIT_TIMEOUT_SECONDS,
        env=None,
    )
    if result.returncode != 0:
        raise RequestError(f"無法比對 {base}：{result.stderr.strip()[-2_000:]}")
    fields = result.stdout.split("\0")[:-1]
    return list(zip(fields[::2], fields[1::2], strict=True))


def target_for(repo: Path, status: str, path: str) -> Target | None:
    """只接受新增或修改 `XTest.java`，而且 X 必須是既有的正式類別。"""
    file = PurePosixPath(path)
    match = re.fullmatch(rf"(?:(.+?)/)?{TEST_ROOT}/(.+)", path)
    if status not in ("A", "M") or match is None:
        return None
    module = PurePosixPath(match[1] or ".")
    if not file.name.endswith("Test.java"):
        return None
    candidate = ".".join(PurePosixPath(match[2]).with_suffix("").parts)
    target_class = candidate.removesuffix("Test")
    source = repo / module / SOURCE_ROOT / class_path(target_class)
    if candidate_file(module, target_class) != file or not source.is_file():
        return None
    return Target(repo, ".", target_class, candidate, path, module)


def commit_messages(repo: Path, base: str, path: str) -> str:
    result = run_command(
        ["git", "log", "--format=%B", f"{base}..HEAD", "--", path],
        cwd=repo,
        timeout=GIT_TIMEOUT_SECONDS,
        env=None,
    )
    if result.returncode != 0:
        raise RequestError(f"無法讀取提交訊息：{result.stderr.strip()[-2_000:]}")
    return result.stdout


def accept_confirmed(
    repo: Path, base: str, target: Target, result: ValidationResult
) -> tuple[ValidationResult, list[str]]:
    """沒抓到的改法全部確認過才算通過；確認過的仍逐項列出。"""
    if result["status"] != "mutation-survived":
        return result, []
    confirmed, unconfirmed = split_confirmed(
        result["mutation_survivors"], commit_messages(repo, base, target.test_file)
    )
    warnings = [
        f"第 {item['line']} 行 {item['original']} → {item['mutated']} 沒抓到，"
        "commit 記錄為已確認，理由見 PR 說明"
        for item in confirmed
    ]
    if unconfirmed:
        result = {
            **result,
            "message": f"{len(unconfirmed)} 個改壞的地方沒被測試抓到，也沒有確認紀錄。",
            "mutation_survivors": unconfirmed,
        }
        return result, warnings
    return {**result, "status": "validation-passed", "mutation_survivors": []}, warnings


def check(repo: Path, base: str, target: Target) -> dict[str, Any]:
    content = (repo / target.test_file).read_text(encoding="utf-8")
    ids = sorted(set(CASE_ID.findall(content)))
    if not ids:
        return {
            "status": "test-cases-missing",
            "message": "測試檔沒有任何 UT-001 格式的案例編號。",
        }
    try:
        result = validate(
            target,
            {
                "test_cases": [{"id": case_id} for case_id in ids],
                # AI 說明過「測不到」的組合只記在本機，CI 分不出來，因此只提醒。
                "combinations_required": False,
            },
        )
        result, survivor_warnings = accept_confirmed(repo, base, target, result)
    except (RequestError, WorktreeError, OSError, UnicodeError) as exc:
        return {"status": "validation-failed", "message": str(exc)}
    validation = result.get("validation")
    combinations: Combinations | None = validation.get("combinations") if validation else None
    return {
        **concise_result(result, repo),
        "warnings": survivor_warnings
        + [
            f"{item['name']} 共 {item['total']} 組，有 {item['missing_count']} 組沒測："
            + "；".join(item["missing"])
            for item in (combinations.get("missing", []) if combinations else [])
        ],
    }


def report(path: str, result: dict[str, Any]) -> str:
    warnings = [f"  提醒：{line}" for line in result.pop("warnings", [])]
    if result["status"] == "validation-passed":
        return "\n".join([f"通過　{path}", *warnings])
    lines = [f"不通過　{path}", f"  {result['status']}：{result['message']}"]
    for item in result.pop("lint_violations", []):
        lines += [f"  {path}:{line} {item['rule']}：{item['fix']}" for line in item["lines"]]
    lines += warnings
    details = {key: value for key, value in result.items() if key not in ("status", "message")}
    if details:
        lines.append(json.dumps(details, ensure_ascii=False, indent=2))
    return "\n".join(lines)


def check_pull_request(repo: Path, base: str) -> bool:
    changes = changed_files(repo, base)
    if not changes:
        raise RequestError(f"和 {base} 相比沒有任何變更")
    targets: list[tuple[str, Target]] = []
    unexpected: list[str] = []
    for status, path in changes:
        target = target_for(repo, status, path)
        if target is None:
            unexpected.append(path)
        else:
            targets.append((path, target))
    if unexpected:
        # 正式程式、建置設定或工具被改過時，後面的驗證結果都不能相信。
        print(
            "不通過　這個 PR 只能新增或修改既有類別的 XTest.java，但還改了：\n  "
            + "\n  ".join(unexpected)
        )
        return False
    passed = True
    for path, target in targets:
        result = check(repo, base, target)
        passed &= result["status"] == "validation-passed"
        print(report(path, result), flush=True)
    return passed


def main() -> int:
    install_signal_handlers()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--base", required=True, help="PR 的目標分支，例如 origin/main")
    args = parser.parse_args()
    try:
        return 0 if check_pull_request(Path(args.repo).resolve(), args.base) else 1
    except RequestError as exc:
        print(f"無法檢查：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

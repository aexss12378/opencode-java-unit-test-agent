"""把全部規格交給協調代理讀完，並記錄讀到哪裡；沒讀完就不能派工。

讓代理自己搜尋時，可能整份規格都沒發現，測試就會把和規格不同的行為當成正確答案。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, cast

from unit_test_records import SpecReading, UnusedSpec
from unit_test_worktree import WorktreeError, git_directory, read_record, write_record

READING_NAME = "opencode-unit-test-spec-reading.json"
MAX_BYTES = 40_000
TEXT_SUFFIXES = {".md", ".markdown", ".mdx", ".adoc", ".asciidoc", ".rst", ".txt", ".feature"}
# 可能寫著規格，但工具讀不出文字；列給工程師知道，不默默略過。
UNREADABLE_SUFFIXES = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".htm", ".html"
}


def specification_files(repo: Path) -> tuple[list[str], list[str]]:
    """回傳（讀得出文字的規格, 讀不出的文件）。"""
    readable, unreadable = [], []
    patterns = ("README*", "docs/**/*", "openspec/specs/**/*")
    for path in sorted({path for pattern in patterns for path in repo.glob(pattern)}):
        if not path.is_file() or not path.resolve().is_relative_to(repo):
            continue
        name = path.relative_to(repo).as_posix()
        suffix = path.suffix.lower()
        if suffix in TEXT_SUFFIXES or path.name == "README":
            readable.append(name)
        elif suffix in UNREADABLE_SUFFIXES:
            unreadable.append(name)
    return readable, unreadable


def read_text(repo: Path, name: str) -> str:
    return (repo / name).read_text(encoding="utf-8", errors="replace")


def split_parts(repo: Path, names: list[str]) -> list[str]:
    """附上行號，方便直接填寫規則出處；檔案跨到下一部分時重複標示檔名。"""
    parts: list[str] = []
    current = ""
    for name in names:
        heading = f"=== {name} ===\n"
        pending = heading
        for number, line in enumerate(read_text(repo, name).splitlines(), start=1):
            pending += f"{number}: {line}\n"
            if len((current + pending).encode()) > MAX_BYTES and current:
                parts.append(current)
                current = ""
                if not pending.startswith(heading):
                    pending = heading + pending
            current += pending
            pending = ""
        current += pending
    return [*parts, current] if current else parts


def digest(parts: list[str]) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def reading_file(repo: Path) -> Path:
    return git_directory(repo, "--git-common-dir") / READING_NAME


def forget_reading(repo: Path) -> None:
    """重新盤點代表換了一次執行，先前的對話內容已經不在，要重新讀。"""
    reading_file(repo).unlink(missing_ok=True)


def read_part(repo: Path, number: int) -> dict[str, Any]:
    names, unreadable = specification_files(repo)
    parts = split_parts(repo, names)
    if not parts:
        return {"status": "no-specs", "parts": 0, "unreadable": unreadable}
    if not 1 <= number <= len(parts):
        raise WorktreeError(f"part 必須在 1 到 {len(parts)} 之間")
    current = digest(parts)
    record = cast(SpecReading | None, read_record(reading_file(repo)))
    read = set(record["read"]) if record and record["sha256"] == current else set()
    read.add(number)
    reading: SpecReading = {"sha256": current, "read": sorted(read)}
    write_record(reading_file(repo), reading)
    result: dict[str, Any] = {
        "status": "specs",
        "part": number,
        "parts": len(parts),
        "unread_parts": [n for n in range(1, len(parts) + 1) if n not in read],
        "content": parts[number - 1],
    }
    if number == 1:
        result |= {"files": names, "unreadable": unreadable}
    return result


def class_name_in(repo: Path, name: str, target_classes: list[str]) -> list[str]:
    """內文出現的受測類別名稱；不分大小寫，也接受拆成多個單字的寫法。"""
    text = read_text(repo, name)
    found = []
    for target in target_classes:
        simple = target.rsplit(".", 1)[-1]
        words = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", simple) or [simple]
        pattern = r"[\s_-]*".join(map(re.escape, words))
        if re.search(rf"(?<![A-Za-z]){pattern}s?(?![A-Za-z])", text, re.IGNORECASE):
            found.append(simple)
    return found


def check_specs(
    repo: Path, targets: list[dict[str, Any]], unused: list[dict[str, str]]
) -> tuple[list[UnusedSpec], list[str], list[str]]:
    """每份規格都要讀過，而且有規則引用或說明為什麼沒用到。

    回傳（沒用到的規格, 讀不出的文件, 問題）。
    """
    names, unreadable = specification_files(repo)
    parts = split_parts(repo, names)
    record = cast(SpecReading | None, read_record(reading_file(repo)))
    read = record["read"] if record and record["sha256"] == digest(parts) else []
    unread = [n for n in range(1, len(parts) + 1) if n not in read]
    if unread:
        return [], unreadable, [
            "規格還沒讀完，請用 read_unit_test_specs 讀 part "
            + "、".join(map(str, unread))
        ]
    cited = {
        rule["source"].partition(":")[0]
        for target in targets
        for rule in target["brief"]["rules"]
    }
    explained = [item["path"] for item in unused]
    problems = [
        f"沒有規則引用這份規格，請補上規則，或在 unused_specs 說明理由：{name}"
        for name in names
        if name not in cited and name not in explained
    ]
    problems += [
        f"unused_specs 的檔案不在規格清單，或重複填寫：{name}"
        for name in dict.fromkeys(explained)
        if name not in names or explained.count(name) > 1
    ]
    problems += [
        f"已經有規則引用，不能同時列在 unused_specs：{name}"
        for name in dict.fromkeys(explained)
        if name in cited
    ]
    if problems:
        return [], unreadable, problems
    classes = [target["target_class"] for target in targets]
    return (
        [
            {
                "path": item["path"],
                "reason": item["reason"],
                "mentions": class_name_in(repo, item["path"], classes),
            }
            for item in unused
        ],
        unreadable,
        [],
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    args = parser.parse_args()
    try:
        result = read_part(Path(args.repo).resolve(), json.load(sys.stdin)["part"])
    except (WorktreeError, OSError, ValueError) as exc:
        result = {"status": "specs-failed", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001 - CLI 邊界需回傳結構化錯誤
        result = {"status": "internal-error", "message": str(exc)}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] in ("specs", "no-specs") else 3


if __name__ == "__main__":
    raise SystemExit(main())

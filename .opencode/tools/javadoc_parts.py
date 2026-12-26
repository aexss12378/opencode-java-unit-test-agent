"""大檔案的 Javadoc：切成幾份、保存各份交回的文字，全部有結果後才寫回檔案。

子代理只交文字，不直接改檔案。多個子代理同時處理同一個檔案時不會互相覆蓋，
大家看到的行號也一直是原始檔案的行號。
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path

from apply_javadocs import replace_javadocs
from apply_javadocs import scan as scan_for_changes
from java_parts import MAX_CHARACTERS, Member, Part, helpers, read_members, size, split
from javadoc_records import Outcome, PartResult, ReportedConflict, State
from javadoc_style import check_style
from maven_layout import source_codec
from submit_javadoc import save_record
from validate_javadocs import (
    Declaration,
    ValidationError,
    git_blob,
    load_state,
    normalize_path,
    outcome_file,
    resolve_worktree,
    run_command,
    scan,
    shorten,
    style_problems,
    utf8_source,
)

INSTRUCTIONS = """\
{path} 第 {number} 份，共 {total} 份。行號是原始檔案的行號，寫入後也不會改變。

{types}

"""
TARGETS = "## 要處理的宣告\n\n"
CONTEXT = "## 一起讀的內容（不用處理）\n\n"
REFERENCES = "## 會呼叫到、由其他份處理的宣告\n\n"
OUTLINE = "## 各成員與說明\n\n"
OMITTED = "（第 {first}–{last} 行，太長沒有附上；要用時以 Read 分段讀取）\n\n"


@dataclass
class LargeFile:
    """一個大檔案的切割結果；同樣的原始碼每次算出來都相同，不必另外保存。"""

    path: str
    source: bytes
    members: list[Member]
    declarations: list[Declaration]
    # 成員在 members 的位置，對應到宣告在 declarations 的位置。
    ordinals: dict[int, int]
    parts: list[Part]
    # 檔案原本的編碼；source 已轉成 UTF-8。
    codec: str

    def frame(self, number: int) -> str:
        types = "\n".join(f"`{item.signature}`" for item in self.members if item.is_type)
        return INSTRUCTIONS.format(
            path=self.path, number=number, total=len(self.parts) or 999, types=types
        )

    def targets(self, number: int) -> dict[int, Declaration]:
        found = {}
        for index in self.parts[number - 1].targets:
            ordinal = self.ordinals[index]
            found[ordinal] = self.declarations[ordinal]
        return found


def load_large_file(worktree: Path, state: State, path: str) -> LargeFile | None:
    """一次讀得完或無法解析的檔案回傳 None，照原本的方式整個檔案交給一個子代理。

    不是 UTF-8 的檔案再小也由這裡處理：子代理自己讀會是亂碼，要由工具轉好再給。
    """
    content = git_blob(worktree, state["base_sha"], path)
    codec = source_codec(content, worktree / path)
    source = utf8_source(worktree, path, content)
    if codec == "utf-8" and size(source.decode("utf-8", "replace")) <= MAX_CHARACTERS:
        return None
    try:
        declarations = scan(source, path)
    except ValidationError:
        return None
    members = read_members(source)
    starts = {item.start: ordinal for ordinal, item in enumerate(declarations)}
    ordinals = {
        index: starts[member.start]
        for index, member in enumerate(members)
        if member.start in starts
    }
    # 要寫的，以及原本就有 Javadoc、要核對的宣告。
    wanted = {
        index
        for index, ordinal in ordinals.items()
        if declarations[ordinal].visible or declarations[ordinal].has_javadoc
    }
    if not wanted:
        return None
    large = LargeFile(path, source, members, declarations, ordinals, [], codec)
    fixed = large.frame(999) + TARGETS + CONTEXT + REFERENCES
    limit = MAX_CHARACTERS - size(fixed)
    everything = [*sorted(wanted), *helpers(members, wanted, wanted)]
    if sum(size(members[index].block) for index in everything) <= limit:
        large.parts = [Part(sorted(wanted), everything[len(wanted) :], [])]
    else:
        large.parts = split(members, wanted, limit)
    return large


def part_file(repo: Path, state: State, path: str, number: int) -> Path:
    file = outcome_file(repo, state, path)
    return file.with_name(f"{file.stem}.{number}.json")


def load_part(repo: Path, state: State, path: str, number: int) -> PartResult:
    file = part_file(repo, state, path, number)
    if not file.is_file():
        return {"status": "draft", "message": "", "javadocs": {}, "blocked": {}}
    result: PartResult = json.loads(file.read_text(encoding="utf-8"))
    return result


def save_part(repo: Path, state: State, path: str, number: int, result: PartResult) -> None:
    save_record(part_file(repo, state, path, number), result)


def open_part(
    repo: Path, worktree_name: object, path_value: object, number: object
) -> tuple[State, LargeFile, int, PartResult]:
    if not isinstance(worktree_name, str) or not isinstance(path_value, str):
        raise ValidationError("worktree 與 path 必須是字串")
    state = load_state(repo, worktree_name)
    path = normalize_path(path_value)
    if state["status"] != "prepared" or path not in state["files"]:
        raise ValidationError("此檔案不在這次的處理範圍")
    large = load_large_file(resolve_worktree(repo, worktree_name), state, path)
    if large is None:
        raise ValidationError("這個檔案沒有分份，請直接讀取檔案")
    if not isinstance(number, int) or not 1 <= number <= len(large.parts):
        raise ValidationError(f"part 必須介於 1 與 {len(large.parts)}")
    result = load_part(repo, state, path, number)
    if result["status"] != "draft" or outcome_file(repo, state, path).is_file():
        raise ValidationError("這一份已有結果，不需要再處理")
    return state, large, number, result


def with_javadocs(large: LargeFile, javadocs: dict[str, str]) -> bytes:
    declarations = scan_for_changes(large.source, large.path)
    return replace_javadocs(
        large.source, [(declarations[int(ordinal)], body) for ordinal, body in javadocs.items()]
    )


def part_problems(large: LargeFile, number: int, result: PartResult, state: State) -> str:
    """只檢查這一份的宣告；其他份還沒寫的不算。"""
    source = with_javadocs(large, result["javadocs"])
    targets = large.targets(number)
    with tempfile.TemporaryDirectory(prefix="opencode-javadoc-") as temporary:
        root = Path(temporary).resolve()
        file = root / large.path
        file.parent.mkdir(parents=True)
        file.write_bytes(source)
        violations = check_style(root, [large.path], state["style_tool"], run_command)
    skipped = {
        ordinal
        for ordinal in range(len(large.declarations))
        if ordinal not in targets or str(ordinal) in result["blocked"]
    }
    return shorten(
        style_problems(
            source,
            scan(source, large.path),
            skipped,
            violations.get(large.path, []),
            labels=large.declarations,
        )
    )


def current_javadocs(repo: Path, state: State, large: LargeFile) -> dict[int, str]:
    """每個宣告目前的說明：已完成的份以交回的文字為準，其餘是原本的 Javadoc。"""
    found = {}
    for ordinal, item in enumerate(large.declarations):
        if item.has_javadoc:
            raw = large.source[item.javadoc_start : item.javadoc_end].decode("utf-8", "replace")
            lines = raw.removeprefix("/**").removesuffix("*/").splitlines()
            found[ordinal] = "\n".join(
                line.strip().removeprefix("*").strip() for line in lines
            ).strip()
    for number in range(1, len(large.parts) + 1):
        result = load_part(repo, state, large.path, number)
        if result["status"] == "completed":
            found |= {int(ordinal): body for ordinal, body in result["javadocs"].items()}
    return found


def summary(javadoc: str) -> str:
    """只留標籤與空行之前的第一段。"""
    lines = []
    for line in javadoc.splitlines():
        if not line.strip() or line.lstrip().startswith("@"):
            break
        lines.append(line.strip())
    return " ".join(lines)


def brief(repo: Path, state: State, large: LargeFile, number: int) -> str:
    """子代理需要的內容：要寫的宣告全文、一起讀的成員，以及呼叫到的宣告的說明。"""
    part = large.parts[number - 1]
    members = large.members
    text = large.frame(number) + TARGETS
    javadocs = current_javadocs(repo, state, large)

    def add(value: str, reserve: int = 0) -> bool:
        nonlocal text
        if size(text) + size(value) + reserve > MAX_CHARACTERS:
            return False
        text += value
        return True

    def add_member(index: int) -> None:
        member = members[index]
        if not add(member.block):
            add(
                f"### {member.label}\n"
                + OMITTED.format(first=member.first_line, last=member.last_line)
            )

    for index in part.targets:
        add_member(index)
    if part.context:
        add(CONTEXT)
        for index in part.context:
            add_member(index)

    if any(members[index].is_type for index in part.targets):
        title, others = OUTLINE, [
            index for index, ordinal in large.ordinals.items()
            if not members[index].is_type
            and large.declarations[ordinal].visible
            and index not in part.targets
        ]
    else:
        title = REFERENCES
        shown = [*part.targets, *part.context]
        others = sorted(
            {call for index in shown for call in members[index].calls} - set(shown)
        )
    if others and add(title):
        remaining = sum(size(members[index].reference) for index in others)
        for index in others:
            remaining -= size(members[index].reference)
            javadoc = javadocs.get(large.ordinals.get(index, -1), "")
            reference = members[index].reference
            # 全文放不下時只給第一段，再放不下就只給簽章，把空間留給後面的宣告。
            full = f"{reference}{javadoc}\n\n" if title == REFERENCES else ""
            short = f"{reference}{summary(javadoc)}\n"
            if not any(add(value, remaining) for value in (full, short) if value and javadoc):
                add(reference)
    written = load_part(repo, state, large.path, number)["javadocs"]
    if written:
        names = "、".join(
            f"{large.declarations[int(ordinal)].name}@{large.declarations[int(ordinal)].line}"
            for ordinal in written
        )
        add(f"\n## 上一個子代理已交、不必重寫的宣告\n\n{names}\n")
    return text


def assemble(repo: Path, worktree: Path, state: State, large: LargeFile) -> Outcome:
    """全部份都有結果後寫回檔案；沒完成的那幾份保持原樣，另外列出。"""
    javadocs: dict[str, str] = {}
    blocked: dict[int, str] = {}
    unfinished: dict[int, str] = {}
    for number in range(1, len(large.parts) + 1):
        result = load_part(repo, state, large.path, number)
        if result["status"] == "completed":
            javadocs |= result["javadocs"]
            blocked |= {int(ordinal): reason for ordinal, reason in result["blocked"].items()}
        else:
            unfinished |= dict.fromkeys(large.targets(number), result["message"])
    if len(unfinished) == sum(len(part.targets) for part in large.parts):
        return {
            "path": large.path,
            "status": "failed",
            "message": "；".join(dict.fromkeys(unfinished.values())),
            "blocked_declarations": [],
        }
    source = with_javadocs(large, javadocs)
    (worktree / large.path).write_bytes(source.decode().encode(large.codec))
    current = scan(source, large.path)

    def report(items: dict[int, str]) -> list[ReportedConflict]:
        return [
            {"line": current[ordinal].line, "name": current[ordinal].name, "reason": reason}
            for ordinal, reason in sorted(items.items())
        ]

    return {
        "path": large.path,
        "status": "completed",
        "message": "",
        "blocked_declarations": report(blocked),
        "unfinished_declarations": report(unfinished),
    }

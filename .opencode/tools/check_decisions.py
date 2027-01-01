"""找出這次新增的條件、門檻數值、預設值等決定，確認每一項都有規格依據，或標明是推測。

寫程式的 agent 不需要承認自己在猜：說不出規格位置的，一律要在程式上方標「推測」才能通過。
不呼叫模型，也不執行專案的程式。
"""

from __future__ import annotations

import argparse
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from typing import NamedTuple

from change_records import explained_records
from check_unit_test_pull_request import changed_files
from java_environment import installed_jdks
from maven_layout import SOURCE_LOCATION, is_specification, read_source, source_codec
from submit_unit_test import git, location_problem
from unit_test_worktree import WorktreeError
from validate_unit_test import (
    RequestError,
    install_signal_handlers,
    run_command,
    run_java_tool,
)

# 英文開頭供不是用 UTF-8 編譯的專案使用；和測試檔的標記相同（unit_test_marks.py）。
MARK = re.compile(r"(?://|#)\s*(?:推測[：:]|Inferred:)\s*(\S.*)")
CONFIGURATION = re.compile(r"(?:.+/)?src/main/resources/.+\.(?:ya?ml|properties)")
# 設定檔只看數值與開關；`${NAME:30}` 的預設值也算。
SETTING = re.compile(
    r"""\s*(?:-\s+)?(?P<name>[^\s#:=][^:=]*?)\s*[:=]\s*["']?(?:\$\{[^:}]+:)?(?:-?\d|(?:true|false)\b).*"""
)
# 變更紀錄「- `位置#名稱`：`程式內容` ← 規格 `docs/rules.md:12`（補充）」。
ENTRY = re.compile(
    r"^- `(?P<place>[^`]+)`：`(?P<code>[^`]+)` ← (?P<kind>規格|改寫自) `(?P<source>[^`]+)`(?:（(?P<note>.+)）)?\s*$",
    re.MULTILINE,
)
NEW_SPEC = "這次新增"
# 由 /unit-test-spec 寫入，見 unit_test_spec.py。
CONFIRMED_GUESS = re.compile(r"<!-- 確認的推測：(.+) -->")
NUMBER = re.compile(r"(?<![\w.])\d[\d_,]*(?:\.\d+)?(?=[lLfFdD]?(?!\w))")
STRING = re.compile(r'"(?:\\.|[^"\\])*"')
CHINESE_NUMBERS = dict(zip("二兩三四五六七八九十", (2, 2, 3, 4, 5, 6, 7, 8, 9, 10), strict=True))
PARSE_TIMEOUT_SECONDS = 300
COMMITTED_PATHS = (":(glob)**/src/main/**", ":(glob)**/openspec/**", ":(glob)**/docs/**")


class Item(NamedTuple):
    path: str
    line: int
    name: str
    code: str
    guess: str | None

    @property
    def place(self) -> str:
        return f"{self.path}#{self.name}"


class Pending(NamedTuple):
    item: Item
    problem: str


class Entry(NamedTuple):
    kind: str
    source: str
    note: str


class Decisions(NamedTuple):
    guesses: list[Item]
    pending: list[Pending]


def key(code: str) -> str:
    """換行與縮排不同不算改變。"""
    return re.sub(r"\s+", "", code)


def comment_safe(text: str) -> str:
    """能放進 HTML 註解的一行文字。"""
    return re.sub(r"-{2,}", "—", " ".join(text.split()))


def mark_above(lines: list[str], number: int) -> str | None:
    """同一行，或緊接在上方的整行註解。"""
    if match := MARK.search(lines[number - 1]):
        return match[1].strip()
    for line in reversed(lines[: number - 1]):
        if not line.strip().startswith(("//", "#")):
            return None
        if match := MARK.search(line):
            return match[1].strip()
    return None


def remove_mark(path: Path, guess: str) -> None:
    """拿掉寫著這個推測的註解；同一行有程式時只拿掉註解。"""
    content = path.read_bytes()
    codec = source_codec(content, path)
    lines = []
    for line in content.decode(codec).splitlines(keepends=True):
        match = MARK.search(line)
        if match is None or match[1].strip() != guess:
            lines.append(line)
        elif code := line[: match.start()].rstrip():
            lines.append(code + line[len(line.rstrip("\r\n")) :])
    path.write_bytes("".join(lines).encode(codec))


def marks_in(path: Path) -> list[str]:
    return [match[1].strip() for line in read_source(path).splitlines() if (match := MARK.search(line))]


def read_version(repo: Path, commit: str, path: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{commit}:{path}"], capture_output=True, check=False
    )
    if result.returncode != 0:
        raise RequestError(f"無法讀取 {commit[:8]} 的 {path}")
    return result.stdout.decode(source_codec(result.stdout, repo / path), "replace")


def java_items(repo: Path, sources: dict[str, str]) -> list[Item]:
    if not sources:
        return []
    # 新版的解析器看得懂舊語法，反過來不行。
    java_home = max(installed_jdks(), default=(0, None))[1]
    if java_home is None:
        raise RequestError("找不到 JDK，無法解析 Java 程式")
    with tempfile.TemporaryDirectory(prefix="opencode-decisions-") as directory:
        files = {}
        for number, (path, text) in enumerate(sources.items()):
            file = Path(directory) / f"{number}.java"
            file.write_bytes(text.encode())
            files[str(file)] = path
        listing = Path(directory) / "files.txt"
        listing.write_text("\n".join(files), encoding="utf-8")
        result = run_java_tool(
            java_home, "DecisionLocator", [str(listing)], cwd=repo, timeout=PARSE_TIMEOUT_SECONDS
        )
        if result.returncode != 0:
            message = result.stderr.strip()[-2_000:]
            for name, path in files.items():
                message = message.replace(name, path)
            raise RequestError(f"無法解析 Java 程式：{message}")
    items = []
    lines = {path: text.split("\n") for path, text in sources.items()}
    for row in result.stdout.splitlines():
        file_name, line, name, code = row.split("\t", 3)
        path = files[file_name]
        items.append(Item(path, int(line), name, code, mark_above(lines[path], int(line))))
    return items


def setting_items(path: str, text: str) -> list[Item]:
    lines = text.splitlines()
    return [
        # 一行只有一個設定，註解不算內容。
        Item(path, number, match["name"].strip(), re.sub(r"\s#.*", "", line).strip().replace("`", "'"),
             mark_above(lines, number))
        for number, line in enumerate(lines, start=1)
        if (match := SETTING.fullmatch(line))
    ]


def items_in(repo: Path, commit: str, paths: list[str]) -> list[Item]:
    sources = {path: read_version(repo, commit, path) for path in paths}
    java = {path: text for path, text in sources.items() if path.endswith(".java")}
    settings = [
        item
        for path, text in sources.items()
        if path not in java
        for item in setting_items(path, text)
    ]
    return java_items(repo, java) + settings


def numbers_in(text: str) -> set[float]:
    return {float(re.sub(r"[_,]", "", match)) for match in NUMBER.findall(text)}


def missing_numbers(code: str, specification: str) -> list[str]:
    """程式用到、規格那幾行卻沒有的數字；0 和 1 太常見，不核對。"""
    kept = STRING.sub(
        lambda match: match[0].strip('"') if NUMBER.fullmatch(match[0].strip('"')) else '""', code
    )
    known = numbers_in(specification) | {0, 1}
    known |= {float(value) / 100 for value in re.findall(r"(\d+(?:\.\d+)?)\s*[%％]", specification)}
    known |= {value for character, value in CHINESE_NUMBERS.items() if character in specification}
    return [f"{value:g}" for value in sorted(numbers_in(kept) - known)]


def added_lines(repo: Path, start: str, path: str) -> set[int]:
    diff = git(repo, "diff", "-U0", "--no-renames", "--no-ext-diff", f"{start}..HEAD", "--", path)
    return {
        number
        for first, count in re.findall(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", diff, re.MULTILINE)
        for number in range(int(first), int(first) + int(count or 1))
    }


def specification_problem(repo: Path, start: str, item: Item, entry: Entry) -> str | None:
    if not is_specification(entry.source) or "src/main/resources/" in entry.source:
        return f"依據必須是 README、docs/ 或 openspec/specs/ 的行號：{entry.source}"
    if problem := location_problem(repo, entry.source):
        return problem
    path, _, span = entry.source.rpartition(":")
    first, _, last = span.partition("-")
    numbers = range(int(first), int(last or first) + 1)
    if set(numbers) & added_lines(repo, start, path) and NEW_SPEC not in entry.note:
        return f"這段規格是同一次改動才寫的，要在後面註明（{NEW_SPEC}），讓審查的人知道要看"
    text = "\n".join(
        (repo / path).read_text(encoding="utf-8", errors="replace").splitlines()[numbers[0] - 1 : numbers[-1]]
    )
    missing = missing_numbers(item.code, text)
    if missing and not re.sub(rf"{NEW_SPEC}|[\s；;，,。]", "", entry.note):
        return f"{entry.source} 沒有寫 {'、'.join(missing)}。指到正確的位置，或在後面用（）說明怎麼換算"
    return None


def find_decisions(repo: Path, base: str) -> Decisions:
    if git(repo, "status", "--porcelain", "--", *COMMITTED_PATHS):
        raise RequestError("還有沒提交的修改，請先提交再檢查")
    changes = changed_files(repo, base)
    start = git(repo, "merge-base", base, "HEAD")
    changed = [
        (status, path)
        for status, path in changes
        if (path.endswith(".java") and SOURCE_LOCATION.fullmatch(path)) or CONFIGURATION.fullmatch(path)
    ]
    before = items_in(repo, start, [path for status, path in changed if status != "A"])
    after = items_in(repo, "HEAD", [path for status, path in changed if status != "D"])
    unmarked = Counter(key(item.code) for item in before if item.guess is None)
    guessed: dict[str, list[str]] = {}
    for item in before:
        if item.guess is not None:
            guessed.setdefault(key(item.code), []).append(item.guess)
    original = set(unmarked) | set(guessed)
    present = {key(item.code) for item in after}

    confirmed = {
        match[1]
        for status, path in changes
        if status != "D" and re.fullmatch(r"(?:.+/)?openspec/specs/.+\.md", path)
        for number, line in enumerate(read_version(repo, "HEAD", path).splitlines(), start=1)
        if (match := CONFIRMED_GUESS.fullmatch(line.strip())) and number in added_lines(repo, start, path)
    }
    entries: dict[tuple[str, str], Entry] = {}
    for text in explained_records(repo, "HEAD", changes):
        for match in ENTRY.finditer(text):
            entries[(match["place"], key(match["code"]))] = Entry(
                match["kind"], match["source"], match["note"] or ""
            )

    def problem(item: Item) -> str | None:
        was_guess = guessed.get(key(item.code), [])
        if any(comment_safe(guess) in confirmed for guess in was_guess):
            return None
        entry = entries.get((item.place, key(item.code)))
        if entry is None:
            if was_guess:
                return f"原本標著「推測：{was_guess[0]}」，沒有確認就拿掉了"
            return "沒有說明依據"
        if entry.kind == "規格":
            return specification_problem(repo, start, item, entry)
        old = key(entry.source)
        if old not in original or old in present:
            return f"改動前沒有這段程式，或它現在還在，不能算改寫：{entry.source}"
        if old in guessed:
            return f"原本的程式標著「推測：{guessed[old][0]}」，改寫後要保留標記"
        if changed_numbers := missing_numbers(item.code, entry.source):
            return f"原本的程式沒有 {'、'.join(changed_numbers)}，換了數字就不是改寫"
        return None

    guesses, pending = [], []
    for item in after:
        if item.guess is not None:
            if item.guess not in guessed.get(key(item.code), []):
                guesses.append(item)
        elif unmarked[key(item.code)] > 0:
            unmarked[key(item.code)] -= 1
        elif found := problem(item):
            pending.append(Pending(item, found))
    return Decisions(guesses, pending)


HELP = """\
每一項選一種處理，全部處理完才會通過：

1. 規格沒寫，是你自己決定的：在那一行正上方加註解（設定檔把 // 換成 #），寫出你猜了什麼：
   // 推測：<你決定了什麼、為什麼這樣選>
2. 規格有寫，或只是改寫原本的程式：在這次新增的 openspec/changes/archive/<日期>-<名稱>/proposal.md
   寫「## Why」（為什麼要做這次改動；不知道就寫不知道）和「## 依據」，每項一行：
   - `位置`：`程式內容` ← 規格 `docs/rules.md:12`
   - `位置`：`程式內容` ← 改寫自 `原本的程式內容`

說不出規格在哪裡的，就是推測。不確定時標推測，不要硬找一段規格。可以直接複製的開頭："""


def report(result: Decisions) -> str:
    lines = []
    for item, problem in result.pending:
        lines += [f"不通過　`{item.path}:{item.line}`　{item.code}", f"  {problem}"]
    if result.pending:
        lines += ["", HELP]
        lines += [f"- `{item.place}`：`{item.code}` ← " for item, _ in result.pending]
    else:
        lines.append("通過　新增的條件、數值與預設值都有依據，或已標明是推測")
    if result.guesses:
        lines += ["", f"這次新增 {len(result.guesses)} 個推測，請審查的人確認："]
        lines += [f"- {item.path}:{item.line}　{item.guess}" for item in result.guesses]
    return "\n".join(lines)


def default_base(repo: Path) -> str:
    result = run_command(
        ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
        cwd=repo, timeout=120, env=None,
    )
    if result.returncode != 0:
        raise RequestError("不知道要和哪個分支比較，請指定 base，例如 origin/main")
    return result.stdout.strip()


def main() -> int:
    install_signal_handlers()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--base", help="PR 的目標分支，例如 origin/main；省略代表遠端預設分支")
    args = parser.parse_args()
    repo = Path(args.repo).resolve()
    try:
        result = find_decisions(repo, args.base or default_base(repo))
    except (RequestError, WorktreeError, OSError) as exc:
        print(f"無法檢查：{exc}")
        return 1
    print(report(result))
    return 1 if result.pending else 0


if __name__ == "__main__":
    raise SystemExit(main())

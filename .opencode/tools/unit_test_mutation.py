"""用 PIT 做突變測試：逐一改壞受測類別的位元組碼，檢查候選測試是否會失敗。

PIT 由受測專案的 Maven 下載，不會改動專案的 pom.xml。PIT 沒有「改變取位方式」和「傳錯參數」
這兩條規則，由 `pit/` 內的外掛補上。「改掉文字」只在找多餘的測試時使用：平常要求測試驗證每段文字會太吵。
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NamedTuple

from java_environment import RunCommand, ToolDownloadError, ToolNetworkError, tool_classpath
from unit_test_records import MutationSummary, Survivor

PIT_DIRECTORY = Path(__file__).resolve().parent / "pit"
SWITCH_MAP_READER = Path(__file__).resolve().parent / "java/SwitchMapReader.java"
TIMEOUT_SECONDS = 1_200
NOTHING_TO_MUTATE = "PIT 在受測類別找不到可以改壞的程式，不能當成通過"
RECHECK_TIMEOUT_SECONDS = 120
WORKERS = min(4, os.cpu_count() or 1)
# 1.30.1 需要 Java 11 以上，1.31.1 已不能在 Java 11 執行；Java 8 要用 1.17.4。
PIT_VERSION = "1.30.1"
JAVA_8_PIT_VERSION = "1.17.4"
ENGINE = "org.pitest.mutationtest.engine.gregor"
# PIT 以 ServiceLoader 載入補充的規則與篩選：服務名稱與實作類別。
ADDED_SERVICES = {
    f"{ENGINE}.MethodMutatorFactory": "RoundingModeMutator\nStringConstantMutator",
    f"{ENGINE}.config.MutatorGroup": "ArgumentMutator$Group",
    "org.pitest.mutationtest.build.MutationInterceptorFactory": "ArraySizeFilter",
}
# 移除建構式呼叫只會讓 `throw new X()` 多出重複的改法。
STRICT_MUTATORS = "ALL,-CONSTRUCTOR_CALLS"
MUTATORS = f"{STRICT_MUTATORS},-STRING_CONSTANT"
# 移除 Objects.requireNonNull 後，通常仍會在稍後拋出相同例外；lombok 是產生的程式碼。
# 不用 PIT 的 --avoidCallsTo：它會略過整行，例如 Java 21 的 switch 由編譯器加上 requireNonNull，整行就都測不到。
IGNORED_CALLS = ("java/util/Objects::requireNonNull", "lombok/")
# 匯出的改法附帶的說明，例如 clazz=a.B, method=<clinit>, methodDesc=()V], indexes=[4], mutator=X]。
EXPORTED = re.compile(
    r"clazz=(?P<owner>[^,]+), method=(?P<method>[^,]+), .*?"
    r"indexes=\[(?P<index>\d+)[^\]]*\], mutator=(?P<mutator>[^\]]+)\]"
)
HINTS = {
    "界線值": "補一個輸入剛好等於界線值的案例。",
    "忽略條件": "補一個只有這個條件成立（或不成立）的案例，並驗證兩者結果不同。",
    "算術運算": "使用會讓兩種運算得到不同結果的數值，並驗證確切結果。",
    "取位方式": "改用取位前後會不同的數值，例如第三位小數為 5 以上，並驗證確切結果。",
    "傳入參數": "驗證相依物件收到的確切參數值，不要使用 any() 或 anyString()；呼叫靜態方法時，補一個參數改壞後結果會不同的輸入。",
    "移除呼叫": "驗證這個呼叫確實發生且參數正確，或驗證用到它回傳值的確切結果。",
    "略過呼叫": "補一個會被這個呼叫擋下或改變結果的案例，並驗證確切的例外或結果。",
    "回傳值": "驗證確切的回傳值。",
    "欄位值": "驗證用到這個欄位的確切結果。",
    "常數": "驗證受這個數值影響的確切結果。",
    "分支": "為 switch 的每個分支各補一個案例，並驗證確切結果。",
}
# PIT 的類別名稱；部分規則「_」後面還有細項名稱。
OPERATORS = {
    "ConditionalsBoundaryMutator": "界線值",
    "NegateConditionalsMutator": "忽略條件",
    "RemoveConditionalMutator": "忽略條件",
    "MathMutator": "算術運算",
    "IncrementsMutator": "算術運算",
    "RemoveIncrementsMutator": "算術運算",
    "InvertNegsMutator": "算術運算",
    "BigDecimalMutator": "算術運算",
    "BigIntegerMutator": "算術運算",
    "RoundingModeMutator": "取位方式",
    "ArgumentMutator": "傳入參數",
    "VoidMethodCallMutator": "移除呼叫",
    "NonVoidMethodCallMutator": "移除呼叫",
    "ArgumentPropagationMutator": "略過呼叫",
    "NakedReceiverMutator": "略過呼叫",
    "BooleanFalseReturnValsMutator": "回傳值",
    "BooleanTrueReturnValsMutator": "回傳值",
    "EmptyObjectReturnValsMutator": "回傳值",
    "NullReturnValsMutator": "回傳值",
    "PrimitiveReturnsMutator": "回傳值",
    "MemberVariableMutator": "欄位值",
    "InlineConstantMutator": "常數",
    "StringConstantMutator": "常數",
    "SwitchMutator": "分支",
    "RemoveSwitchMutator": "分支",
}


class MutationError(RuntimeError):
    """突變測試無法執行；不是候選測試的錯誤。"""


class MutationNetworkError(MutationError):
    """下載 PIT 時的網路問題。"""


class MutationRun(NamedTuple):
    exit_code: int
    summary: MutationSummary
    survivors: list[Survivor]


@dataclass(frozen=True)
class Mutation:
    line: int
    operator: str
    description: str
    owner: str
    method: str
    status: str
    # PIT 用來認出同一個改法的位置與規則。
    key: tuple[str, str]
    # 執行過與抓到這個改法的測試，只有 `strict` 時才有。
    covering: tuple[str, ...] = ()
    killing: tuple[str, ...] = ()


def compile_java(
    java_home: Path,
    sources: list[Path],
    classpath: str,
    output: Path,
    run: RunCommand,
    environment: dict[str, str],
) -> None:
    output.mkdir()
    result = run(
        [
            str(java_home / "bin/javac"),
            "-encoding",
            "UTF-8",
            "-proc:none",
            "-cp",
            classpath,
            "-d",
            str(output),
            *map(str, sources),
        ],
        cwd=output,
        timeout=TIMEOUT_SECONDS,
        env=environment,
    )
    if result.returncode != 0:
        raise MutationError(f"無法編譯突變測試的輔助程式：{result.stderr.strip()[-2_000:]}")


PRIMITIVES = {
    "B": "byte", "C": "char", "D": "double", "F": "float",
    "I": "int", "J": "long", "S": "short", "Z": "boolean",
}


def constructor(node: ET.Element) -> str:
    """把 `(Ljava/lang/Integer;[I)V` 寫成 `new Foo(Integer, int[])`。"""
    parameters = [
        (PRIMITIVES.get(kind) or re.split(r"[/$]", kind[1:-1])[-1]) + "[]" * len(arrays)
        for arrays, kind in re.findall(
            r"(\[*)(L[^;]+;|[BCDFIJSZ])", node.findtext("methodDescription", "").split(")")[0]
        )
    ]
    owner = re.split(r"[.$]", node.findtext("mutatedClass", ""))[-1]
    return f"new {owner}({', '.join(parameters)})"


def operator_name(node: ET.Element) -> str:
    return OPERATORS[node.findtext("mutator", "").rsplit(".", 1)[-1].split("_", 1)[0]]


def place(node: ET.Element) -> tuple[str, ...]:
    return tuple(
        node.findtext(name, "")
        for name in ("mutatedClass", "mutatedMethod", "methodDescription", "lineNumber")
    )


def statement(lines: list[str], line: int) -> str:
    """從這一行取到括號成對為止；條件常拆成好幾行，只列第一行會看不到改壞的是哪一個。"""
    if not 0 < line <= len(lines):
        return ""
    taken: list[str] = []
    depth = 0
    for text in lines[line - 1 :]:
        taken.append(text)
        code = re.sub(r"//.*|\"(\\.|[^\"\\])*\"|'(\\.|[^'\\])*'", "", text)
        depth += code.count("(") - code.count(")")
        if depth <= 0:
            return " ".join(" ".join(taken).split())
    return " ".join(lines[line - 1].split())


def read_report(report: Path) -> list[Mutation]:
    try:
        root = ET.parse(report).getroot()
    except (ET.ParseError, OSError) as exc:
        raise MutationError("突變測試沒有產生有效報告") from exc
    nodes = list(root.iter("mutation"))
    # 欄位初始值會編進每個建構子，同一行可能只在其中一個建構子沒抓到。
    constructors: dict[str, set[str]] = {}
    for node in nodes:
        if node.findtext("mutatedMethod") == "<init>":
            constructors.setdefault(node.findtext("lineNumber", "0"), set()).add(
                node.findtext("methodDescription", "")
            )

    # `a && b && c` 編成三個跳躍，位置的先後就是條件的先後。
    conditions: dict[tuple[str, ...], set[int]] = {}
    for node in nodes:
        if operator_name(node) == "忽略條件":
            conditions.setdefault(place(node), set()).add(int(node.findtext("indexes/index", "0")))

    def description(node: ET.Element) -> str:
        text = node.findtext("description", "")
        positions = sorted(conditions.get(place(node), ()))
        if operator_name(node) == "忽略條件" and len(positions) > 1:
            number = positions.index(int(node.findtext("indexes/index", "0"))) + 1
            text += f"（第 {number} 個條件，共 {len(positions)} 個）"
        shared = constructors.get(node.findtext("lineNumber", "0"), set())
        if node.findtext("mutatedMethod") != "<init>" or len(shared) < 2:
            return text
        return f"{text}（{constructor(node)}）"

    def tests(node: ET.Element, name: str) -> tuple[str, ...]:
        return tuple(filter(None, node.findtext(name, "").split("|")))

    return [
        Mutation(
            line=int(node.findtext("lineNumber", "0")),
            operator=operator_name(node),
            description=description(node),
            owner=node.findtext("mutatedClass", ""),
            method=node.findtext("mutatedMethod", ""),
            status=node.attrib["status"],
            key=(node.findtext("indexes/index", ""), node.findtext("mutator", "")),
            covering=tests(node, "coveringTests"),
            killing=tests(node, "killingTests"),
        )
        for node in nodes
    ]


def generated_by_lombok(mutation: Mutation, source: str) -> bool:
    """舊版 Lombok 不會標記自己產生的程式碼，PIT 認不出來，只能對照原始碼。"""
    if mutation.method.startswith("lambda$"):
        return False
    if mutation.method in ("<init>", "<clinit>"):
        # 產生的建構式沒有自己的程式碼，行號落在註解上。
        line = source.splitlines()[mutation.line - 1].strip()
        return line.startswith("@") and "=" not in line and "{" not in line
    declaration = rf"\b{re.escape(mutation.method)}\s*\([^;{{}}]*\)\s*(throws\s[^;{{]+)?\{{"
    return re.search(declaration, source) is None


def numbers_enum_constant(mutation: Mutation, line: str) -> bool:
    """編譯器替 enum 常數編的序號；該行自己寫了數字、字元或布林值時無法分辨，照樣列出。"""
    return (
        mutation.method == "<clinit>"
        and mutation.operator == "常數"
        # Foo$1 是編譯器替 switch 產生的對照表，不是 enum。
        and re.search(r"\$\d+$", mutation.owner) is None
        and re.match(r"\s*(@\w+\s+)*[A-Za-z_$][\w$]*\s*(\(.*|[,;{}].*|//.*|/\*.*)?$", line) is not None
        and re.search(r"\b\d|'|\b(true|false)\b", re.sub(r'"(\\.|[^"\\])*"', "", line)) is None
    )


def returns_null_constant(line: str, source: str) -> bool:
    """`return NONE;` 而 NONE 是值為 null 的常數時，改成回傳 null 和原本完全一樣。"""
    returned = re.search(r"\breturn\s+(\w+)\s*;", line)
    if returned is None:
        return False
    constant = rf"\bstatic\s+final\s[^;=(){{}}]*\b{returned.group(1)}\s*=\s*null\s*;"
    return re.search(constant, source) is not None


def ignored(mutation: Mutation, source: str) -> bool:
    # 少算一個欄位的 hashCode 仍符合規定，只是比較容易碰撞，沒有測試該失敗。
    if mutation.method == "hashCode":
        return True
    if numbers_enum_constant(mutation, source.splitlines()[mutation.line - 1]):
        return True
    if mutation.description.startswith("replaced return value with null"):
        return returns_null_constant(source.splitlines()[mutation.line - 1], source)
    called = mutation.description.partition(" call to ")[2]
    if called.startswith(IGNORED_CALLS):
        return True
    # JDK 19 以上的編譯器串接字串時，會自己加上 String.valueOf。
    return (
        called == "java/lang/String::valueOf"
        and "valueOf" not in source.splitlines()[mutation.line - 1]
    )


def branching_methods(jacoco_report: Path, target_class: str) -> set[tuple[str, str]]:
    """有判斷式的方法一定找得到改法；用另一個工具的結果核對，PIT 漏掉時才不會當成通過。"""
    name = target_class.replace(".", "/")
    return {
        (owner.attrib["name"].replace("/", "."), method.attrib["name"])
        for owner in ET.parse(jacoco_report).getroot().iter("class")
        if owner.attrib["name"].partition("$")[0] == name
        for method in owner.iter("method")
        if any(counter.attrib["type"] == "BRANCH" for counter in method.iter("counter"))
    }


def require_complete(mutations: list[Mutation], expected: set[tuple[str, str]]) -> None:
    skipped = expected - {(item.owner, item.method) for item in mutations}
    if skipped:
        names = "、".join(f"{owner}.{method}" for owner, method in sorted(skipped))
        raise MutationError(f"PIT 略過了有判斷式的方法，不能當成通過：{names}")


def used_by_static_initializer(mutations: list[Mutation]) -> set[tuple[str, str]]:
    """靜態初始化和它直接或間接呼叫的方法；每個呼叫都會有一個「removed call to」改法。"""
    calls: dict[tuple[str, str], set[tuple[str, str]]] = {}
    for item in mutations:
        owner, separator, method = item.description.partition("removed call to ")[2].partition("::")
        if separator:
            called = (owner.replace("/", "."), method)
            calls.setdefault((item.owner, item.method), set()).add(called)
    found: set[tuple[str, str]] = set()
    pending = [(item.owner, item.method) for item in mutations if item.method == "<clinit>"]
    while pending:
        current = pending.pop()
        if current not in found:
            found.add(current)
            pending += calls.get(current, ())
    return found


def exported_classes(exported: Path) -> dict[tuple[str, str, tuple[str, str]], Path]:
    """每個改法改壞後的類別檔。"""
    found = {}
    for details in exported.rglob("details.txt"):
        match = EXPORTED.search(details.read_text(encoding="utf-8"))
        if match is not None:
            key = (match["owner"], match["method"], (match["index"], match["mutator"]))
            found[key] = details.parent / f"{match['owner']}.class"
    return found


def switch_targets(bytecode: str, owner: str, table: str) -> list[dict[str, str]] | None:
    """列出用到這張對照表的每個 switch，各編號會跳到哪裡；有任何一處看不懂就回傳 None。"""
    name = re.escape(f"{owner.replace('.', '/')}.{table}:[I")
    uses = re.findall(
        rf"getstatic .*// Field {name}\n"
        r"(?:(?!.*(?:switch|\$SwitchMap\$)).*\n)*?"
        r".*: invokevirtual .*\.ordinal:\(\)I\n"
        r".*: iaload\n"
        r".*: (?:table|lookup)switch .*\n"
        r"((?:\s+(?:-?\d+|default): \d+\n)+)",
        bytecode,
    )
    if not uses or len(uses) != len(re.findall(name, bytecode)):
        return None
    return [dict(re.findall(r"(-?\d+|default): (\d+)", body)) for body in uses]


def same_switch_result(before: str, after: str, owner: str, bytecode: str) -> bool:
    """對照表內容相同，或改變的編號在每個用到它的 switch 都跳到同一處，才算結果不變。"""
    original = dict(item.split("=") for item in before.split())
    if after == "failed":
        return False
    changed = dict(item.split("=") for item in after.split())
    for table, values in original.items():
        old, new = values.split(","), changed[table].split(",")
        if old == new:
            continue
        switches = switch_targets(bytecode, owner, table)
        if switches is None or len(old) != len(new):
            return False
        for targets in switches:
            for left, right in zip(old, new, strict=True):
                if targets.get(left, targets["default"]) != targets.get(right, targets["default"]):
                    return False
    return True


def drop_unchanged_switch_maps(
    mutations: list[Mutation],
    exported: Path,
    java_home: Path,
    entries: list[str],
    work: Path,
    run: RunCommand,
    environment: dict[str, str],
) -> list[Mutation]:
    """enum 的 switch 靠編譯器產生的對照表運作。改了這張表而每個 switch 的走向都沒變時，沒有測試抓得到。

    只移除能從類別檔證明沒有差別的改法；其餘照樣列出。
    """
    suspects: dict[str, list[Mutation]] = {}
    for item in mutations:
        if (
            item.status in ("SURVIVED", "NO_COVERAGE")
            and item.method == "<clinit>"
            and re.search(r"\$\d+$", item.owner)
        ):
            suspects.setdefault(item.owner, []).append(item)
    unchanged: set[Mutation] = set()
    files = exported_classes(exported) if suspects else {}
    for owner, items in suspects.items():
        outer = owner.partition("$")[0].replace(".", "/")
        folder = next((Path(entry) for entry in entries if (Path(entry) / f"{outer}.class").is_file()), None)
        if folder is None:
            continue
        users = [
            str(path)
            for path in sorted((folder / outer).parent.glob("*.class"))
            if path.stem.partition("$")[0] == Path(outer).name and path.stem != owner.rpartition(".")[2]
        ]
        bytecode = run(
            [str(java_home / "bin/javap"), "-c", "-p", *users],
            cwd=work, timeout=TIMEOUT_SECONDS, env=environment,
        )
        if bytecode.returncode != 0 or f"{owner.replace('.', '/')}.$SwitchMap$" not in bytecode.stdout:
            continue
        compiled = work / "switch-maps"
        if not compiled.exists():
            compile_java(java_home, [SWITCH_MAP_READER], os.pathsep.join(entries), compiled, run, environment)
        tables = run(
            [
                str(java_home / "bin/java"), "-cp", os.pathsep.join([*entries, str(compiled)]),
                SWITCH_MAP_READER.stem, owner,
                *(str(files[(item.owner, item.method, item.key)]) for item in items),
            ],
            cwd=work, timeout=TIMEOUT_SECONDS, env=environment,
        )
        lines = tables.stdout.splitlines()
        if tables.returncode != 0 or len(lines) != len(items) + 1:
            continue
        unchanged.update(
            item
            for item, line in zip(items, lines[1:], strict=True)
            if same_switch_result(lines[0], line, owner, bytecode.stdout)
        )
    return [item for item in mutations if item not in unchanged]


def recheck_static_initializers(
    mutations: list[Mutation],
    exported: Path,
    passes: Callable[[Path | None], bool],
) -> list[Mutation]:
    """靜態初始化只在第一個用到類別的測試執行，PIT 因此只用那個測試檢查，會誤報沒抓到。

    這些改法改用全部測試、各開一個新的 JVM 重跑。
    """
    affected = used_by_static_initializer(mutations)
    suspects = [
        item for item in mutations
        if item.status == "SURVIVED" and (item.owner, item.method) in affected
    ]
    if not suspects:
        return mutations
    if not passes(None):
        raise MutationError("候選測試在 Maven 通過，但重跑靜態初始化的改法前，用未修改的類別執行沒有通過")
    files = exported_classes(exported)
    detected = set()
    for number, item in enumerate(suspects):
        classes = exported / f"recheck-{number}"
        copy = classes / f"{item.owner.replace('.', '/')}.class"
        copy.parent.mkdir(parents=True)
        shutil.copyfile(files[(item.owner, item.method, item.key)], copy)
        if not passes(classes):
            detected.add(item)
    return [replace(item, status="KILLED") if item in detected else item for item in mutations]


def summarize(mutations: list[Mutation], source: str) -> tuple[MutationSummary, list[Survivor]]:
    """同一行、同一類的改法補強方向相同，合併成一項，避免重複說明。"""
    lines = source.splitlines()
    missed: dict[tuple[int, str], list[str]] = {}
    detected = 0
    for mutation in mutations:
        if mutation.status not in ("SURVIVED", "NO_COVERAGE"):
            detected += 1
        else:
            descriptions = missed.setdefault((mutation.line, mutation.operator), [])
            if mutation.description not in descriptions:
                descriptions.append(mutation.description)
    survivors: list[Survivor] = [
        {
            "id": f"M-{number:02d}",
            "line": line,
            "operator": operator,
            "original": statement(lines, line),
            # 排序讓本機與 CI 的內容一致，才能比對 commit 裡的確認紀錄。
            "mutated": "；".join(sorted(descriptions)),
            "hint": HINTS[operator],
        }
        for number, ((line, operator), descriptions) in enumerate(sorted(missed.items()), start=1)
    ]
    summary: MutationSummary = {
        "total": detected + len(survivors),
        "detected": detected,
        "timed_out": sum(mutation.status == "TIMED_OUT" for mutation in mutations),
        "survived": len(survivors),
    }
    return summary, survivors


def run_pit(
    worktree: Path,
    project: Path,
    target_classes: list[str],
    candidate_class: str,
    java_home: Path,
    test_classpath: str,
    runner: Path,
    branching: set[tuple[str, str]],
    run: RunCommand,
    environment: dict[str, str],
    *,
    strict: bool = False,
) -> tuple[int, list[Mutation]]:
    """`strict` 會跑完每個測試，才知道一個改法被哪些測試抓到；也會改掉文字。"""
    entries = test_classpath.split(os.pathsep)
    with tempfile.TemporaryDirectory(prefix="opencode-mutation-") as temporary:
        work = Path(temporary).resolve()
        version = PIT_VERSION
        if (java_home / "lib/tools.jar").is_file():
            version = JAVA_8_PIT_VERSION
        try:
            downloaded = tool_classpath(
                worktree,
                PIT_DIRECTORY / "pom.xml",
                work,
                java_home,
                run,
                environment,
                f"-Dpit.version={version}",
            )
        except ToolNetworkError as error:
            raise MutationNetworkError(str(error)) from error
        except ToolDownloadError as error:
            raise MutationError(f"無法取得 PIT：{error}") from error
        tools = downloaded.split(os.pathsep)
        if not any(Path(entry).name.startswith("junit-platform-engine-") for entry in entries):
            # 只有 JUnit 4 時，載入 JUnit 5 外掛會失敗。
            tools = [tool for tool in tools if not Path(tool).name.startswith("pitest-junit5-plugin-")]
        added = work / "added"
        compile_java(
            java_home,
            sorted(PIT_DIRECTORY.glob("*.java")),
            os.pathsep.join(tools),
            added,
            run,
            environment,
        )
        services = added / "META-INF/services"
        services.mkdir(parents=True)
        for service, name in ADDED_SERVICES.items():
            (services / service).write_text(name, encoding="utf-8")
        # PIT 自己只用自己的套件，否則會用到專案的舊版 ASM 而無法執行；
        # 跑測試時專案的套件放前面，測試才會用到專案自己的版本。
        tested = work / "classpath.txt"
        tested.write_text("\n".join([*entries, str(added), *tools]), encoding="utf-8")
        report = work / "report"
        result = run(
            [
                str(java_home / "bin/java"),
                "-cp",
                os.pathsep.join([str(added), *tools]),
                "org.pitest.mutationtest.commandline.MutationCoverageReport",
                f"--reportDir={report}",
                "--includeLaunchClasspath=false",
                f"--classPathFile={tested}",
                "--targetClasses=" + ",".join(f"{name},{name}$*" for name in target_classes),
                f"--targetTests={candidate_class}",
                "--sourceDirs=src/main/java",
                f"--mutators={STRICT_MUTATORS if strict else MUTATORS}",
                *(["--fullMutationMatrix=true"] if strict else []),
                # FSTATI 會連寫成靜態常數的 lambda 一起略過，業務規則就測不到。
                "--features=-FSTATI,+EXPORT",
                "--outputFormats=XML",
                "--timestampedReports=false",
                f"--threads={WORKERS}",
            ],
            cwd=project,
            timeout=TIMEOUT_SECONDS,
            env=environment,
        )
        if result.returncode in (124, 130):
            return result.returncode, []
        if result.returncode != 0:
            log = (result.stdout + result.stderr).strip()
            if "No mutations found" in log:
                raise MutationError(NOTHING_TO_MUTATE)
            raise MutationError(f"PIT 執行失敗：{log[-2_000:]}")
        mutations = read_report(report / "mutations.xml")
        require_complete(mutations, branching)

        def passes(classes: Path | None) -> bool:
            compiled = work / "runner"
            if not compiled.exists():
                compile_java(java_home, [runner], test_classpath, compiled, run, environment)
            process = run(
                [
                    str(java_home / "bin/java"),
                    "-cp",
                    os.pathsep.join([*([str(classes)] if classes else []), *entries, str(compiled)]),
                    runner.stem,
                    candidate_class,
                ],
                cwd=project,
                timeout=RECHECK_TIMEOUT_SECONDS,
                env=environment,
            )
            return process.returncode == 0

        mutations = drop_unchanged_switch_maps(
            mutations, report / "export", java_home, entries, work, run, environment
        )
        return 0, recheck_static_initializers(mutations, report / "export", passes)


def run_mutation_tests(
    worktree: Path,
    project: Path,
    source_file: str,
    target_class: str,
    candidate_class: str,
    java_home: Path,
    test_classpath: str,
    runner: Path,
    branching: set[tuple[str, str]],
    run: RunCommand,
    environment: dict[str, str],
    source_encoding: str = "UTF-8",
) -> MutationRun:
    """`worktree` 有 Maven Wrapper；`project` 是受測類別所在的模組。"""
    exit_code, mutations = run_pit(
        worktree, project, [target_class], candidate_class, java_home, test_classpath,
        runner, branching, run, environment,
    )
    if exit_code != 0:
        nothing: MutationSummary = {"total": 0, "detected": 0, "timed_out": 0, "survived": 0}
        return MutationRun(exit_code, nothing, [])
    source = (worktree / source_file).read_text(encoding=source_encoding)
    if any(Path(entry).name.startswith("lombok-") for entry in test_classpath.split(os.pathsep)):
        mutations = [item for item in mutations if not generated_by_lombok(item, source)]
    mutations = [item for item in mutations if not ignored(item, source)]
    if not mutations:
        raise MutationError(NOTHING_TO_MUTATE)
    return MutationRun(0, *summarize(mutations, source))

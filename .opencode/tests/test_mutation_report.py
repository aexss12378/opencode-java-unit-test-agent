"""確認突變報告會指出同一行的改法是哪個建構子沒抓到。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import pytest
from unit_test_mutation import Mutation, numbers_enum_constant, read_report

MUTATION = """<mutation status="SURVIVED"><mutatedClass>a.Foo$Bar</mutatedClass>
<mutatedMethod>&lt;init&gt;</mutatedMethod><methodDescription>{signature}</methodDescription>
<lineNumber>{line}</lineNumber>
<mutator>org.pitest.mutationtest.engine.gregor.mutators.experimental.MemberVariableMutator</mutator>
<indexes><index>1</index></indexes><description>removed</description></mutation>"""


def test_shared_field_initializers_name_the_constructor(tmp_path: Path) -> None:
    report = tmp_path / "mutations.xml"
    report.write_text(
        "<mutations>"
        + MUTATION.format(signature="()V", line=3)
        + MUTATION.format(signature="(Ljava/lang/Integer;[I)V", line=3)
        + MUTATION.format(signature="(Ljava/lang/Integer;[I)V", line=9)
        + "</mutations>",
        encoding="utf-8",
    )
    assert [item.description for item in read_report(report)] == [
        "removed（new Bar()）",
        "removed（new Bar(Integer, int[])）",
        "removed",
    ]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("    STAT,", True),
        ("    STAT // 2 小時內", False),
        ('    STAT("急件 24"),', True),
        ("    STAT(24),", False),
        ("    STAT(true);", False),
        ("    static final int LIMIT = MAXIMUM;", False),
    ],
)
def test_enum_numbers_made_by_the_compiler_are_ignored(line: str, expected: bool) -> None:
    mutation = Mutation(1, "常數", "Substituted 1 with 0", "a.Foo$Urgency", "<clinit>", "SURVIVED", ("1", "m"))
    assert numbers_enum_constant(mutation, line) is expected

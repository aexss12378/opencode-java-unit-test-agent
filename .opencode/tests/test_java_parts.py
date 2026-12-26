"""大檔案的切割：關係近的放在一起，大小不超過上限，每個成員剛好由一份負責。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from java_parts import Member, Part, read_members, ready, size, split

SOURCE = """\
package example;

public class Shop {
  private int stock;
  private int tax;

  public int price(int amount) { return base(amount) + tax; }
  // 說明
  private int base(int amount) { return amount * 2; }
  public void save(int amount) { repository.price(amount); }
  public int price(int amount, String... names) { return price(amount); }
  public void take() { stock--; }
  public void restock(int amount) { stock += amount; }
  public boolean even(int n) { return n == 0 || odd(n - 1); }
  public boolean odd(int n) { return n != 0 && even(n - 1); }

  static class Line {
    Line(int amount) {}
    static Line of(int amount) { return new Line(amount); }
  }
  enum Mode { FAST, SLOW; void run() { of(FAST); } }
}
"""


def names(members: list[Member], indexes: object) -> list[str]:
    assert isinstance(indexes, (list, set))
    return [",".join(members[index].names) for index in sorted(indexes)]


def cut(source: str, limit: int) -> tuple[list[Member], list[Part]]:
    members = read_members(source.encode())
    wanted = {index for index, item in enumerate(members) if item.signature.startswith("public")}
    parts = split(members, wanted, limit)
    # 每個要處理的成員都剛好屬於一份。
    assert sorted(index for part in parts for index in part.targets) == sorted(wanted)
    return members, parts


def test_relations_inside_the_file() -> None:
    members = read_members(SOURCE.encode())
    found = {item.label: item for item in members}
    assert names(members, found["price@7"].calls) == ["base"]
    assert names(members, found["price@7"].fields) == ["tax"]
    # 不定長度參數的多載也可能被呼叫；其他物件的同名方法不算。
    assert names(members, found["price@11"].calls) == ["price"]
    assert found["save@10"].calls == set()
    assert names(members, found["of@19"].calls) == ["Line"]
    assert names(members, found["run@21"].fields) == ["FAST"]
    assert found["base@9"].text.startswith("// 說明")
    assert (found["base@9"].first_line, found["base@9"].last_line) == (8, 9)
    assert found["Shop@3"].text == "public class Shop"


def test_related_members_stay_together_and_types_come_last() -> None:
    # 只放得下兩、三個方法，看得出優先和誰放在一起。
    members, parts = cut(SOURCE, 330)
    together = [names(members, part.targets) for part in parts]
    assert ["price", "price"] in together
    assert ["even", "odd"] in together
    # 共用同一個欄位。
    assert any({"take", "restock"} <= {*items} for items in together)
    assert together[-1] == ["Shop"]
    assert parts[-1].after == list(range(len(parts) - 1))
    price = parts[together.index(["price", "price"])]
    # 私有方法不必寫，但要一起讀。
    assert names(members, price.context) == ["tax", "base"]


@pytest.mark.parametrize("limit", [1_000, 5_000, 50_000])
def test_every_part_fits_the_limit(limit: int) -> None:
    methods = [
        f"  public int step{n}(int a) {{ total{n % 7}++; {'work(); ' * (n % 9)}return step{n // 2}(a); }}"
        for n in range(400)
    ]
    fields = [f"  private int total{n};" for n in range(7)]
    source = "\n".join(["public class Big {", *fields, *methods, "}"])
    members, parts = cut(source, limit)
    for part in parts:
        used = [*part.targets, *part.context]
        assert sum(size(members[index].block) for index in used) <= limit
    # 沒有半數以上放得下卻沒合併的份。
    assert len(parts) <= 2 + 2 * sum(size(item.block) for item in members) // limit


def test_a_member_larger_than_the_limit_gets_its_own_part() -> None:
    source = f"public class Big {{\n  public void huge() {{ {'work(); ' * 200}}}\n  public void small() {{}}\n}}"
    members, parts = cut(source, 500)
    assert [names(members, part.targets) for part in parts] == [["huge"], ["small"], ["Big"]]


def test_called_parts_go_first_and_cycles_do_not_block() -> None:
    parts = [Part([0], [], [1]), Part([1], [], []), Part([2], [], [3]), Part([3], [], [2, 1])]
    assert ready(parts, set()) == [1]
    assert ready(parts, {1}) == [0]
    # 剩下的兩份互相等待，先放行一份。
    assert ready(parts, {0, 1}) == [2]
    assert ready(parts, {0, 1, 2}) == [3]
    assert ready(parts, {0, 1, 2, 3}) == []


def test_non_ascii_text_counts_double() -> None:
    assert size("ab") == 2
    assert size("金額") == 4

"""以真的 Checkstyle 確認規則：哪些要寫、哪些能略過，以及格式。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from javadoc_declarations import scan
from javadoc_fixtures import style_tool
from javadoc_style import StyleError, check_style
from javadoc_worktree import run_command
from validate_javadocs import style_problems

# 每行最後的「// 問題」是預期的訊息片段；沒有標的行不得有問題。
SAMPLE = """\
package example;

/** Orders. */
public class Sample {
  private int count;
  public static final int MAX = 1; // Missing
  private static final long serialVersionUID = 1L;

  public int getCount() { return count; }
  public int getCountAgain() {
    return this.count;
  }
  public boolean isEmpty() { return empty; }
  public void setCount(int count) { this.count = count; }
  public void setAgain(int value) {
    count = value;
  }
  @Override public String toString() { return ""; }

  public Sample() {} // Missing
  public int count() { return count; } // Missing
  public int getTotal() { return count * 2; } // Missing
  public int getRemote() { return client.load(); } // Missing
  public int getNext() { // Missing
    count++;
    return count;
  }
  public void setChecked(int value) { this.count = Math.abs(value); } // Missing
  public Sample setChained(int value) { // Missing
    count = value;
    return this;
  }
  protected void hook() {} // Missing
  void internal() {}

  /**
   * Finds an order.
   *
   * @param id identifier
   */
  public String find(String id, int page) throws java.io.IOException { // @param tag for 'page' | @return | IOException
    return id;
  }

  /**
   * Checks the value.
   *
   * @param value checked value
   */
  public void check(int value) {
    if (value < 0) {
      throw new IllegalArgumentException(); // IllegalArgumentException
    }
    if (value > 9) {
      throw new NullPointerException();
    }
    throw new AssertionError();
  }

  /**
   * 計算總額。
   *
   * @return 總額
   */
  public int chinese() { return 1; }

  /**
   * No final stop
   */
  public void unfinished() {} // First sentence

  /**
   * This method returns nothing.
   */
  public void filler() {} // Forbidden summary fragment

  /**
   * Returns it.
   *
   * @return
   */
  public int emptyTag() { return 1; } // description

  /** Unclosed <b>tag. */
  public void html() {} // Unclosed HTML tag

  /** no rules here */
  private int hidden(int a) { return a; }

  static class Inner {
    public int field;
    public void run() {}
  }

  public enum Kind { // Missing
    ONE // Missing
  }
}

interface PackageApi {
  void run();
}
"""


def problems(tmp_path: Path, source: str, project_java: int, name: str = "Sample.java") -> dict[int, str]:
    (tmp_path / name).write_text(source, encoding="utf-8")
    declarations = scan(source.encode(), name)
    found = check_style(tmp_path, [name], style_tool(project_java), run_command)
    text = style_problems(source.encode(), declarations, set(), found.get(name, []))
    result: dict[int, str] = {}
    for line in text.splitlines():
        message, _, names = line.removeprefix("- ").rpartition("：")
        for number in re.findall(r"@(\d+)", names):
            result[int(number)] = f"{result.get(int(number), '')} {message}"
    return result


@pytest.mark.parametrize("project_java", [8, 11], ids=["checkstyle-9.3", "checkstyle-10"])
def test_rules_report_exactly_the_marked_declarations(tmp_path: Path, project_java: int) -> None:
    expected: dict[int, list[str]] = {}
    for number, line in enumerate(SAMPLE.splitlines(), 1):
        code, marker, wanted = line.partition(" // ")
        if marker:
            # 方法本體裡的問題算在方法名稱那一行。
            owner = number if "throw new" not in code else SAMPLE[: SAMPLE.index("void check")].count("\n") + 1
            expected.setdefault(owner, []).extend(wanted.split(" | "))
    actual = problems(tmp_path, SAMPLE, project_java)
    assert actual.keys() == expected.keys()
    for number, fragments in expected.items():
        for fragment in fragments:
            assert fragment in actual[number]
    assert not any("NullPointer" in text or "AssertionError" in text for text in actual.values())


def test_record_components_need_a_param_tag(tmp_path: Path) -> None:
    source = """\
package example;

/**
 * Money.
 *
 * @param amount amount in cents
 */
public record Sample<T>(long amount, String currency) {}
"""
    found = problems(tmp_path, source, 11)
    assert "@param currency" in found[8]
    assert "@param <T>" in found[8]
    assert "@param amount" not in found[8]


def test_inline_return_is_a_summary(tmp_path: Path) -> None:
    source = """\
package example;

/** Orders. */
public class Sample {
  /** {@return the display label} */
  public String label() { return "x"; }
}
"""
    assert problems(tmp_path, source, 11) == {}


def test_package_info_needs_javadoc_and_module_info_is_skipped(tmp_path: Path) -> None:
    assert "package-info" in problems(tmp_path, "package example;\n", 11, "package-info.java")[1]
    assert problems(tmp_path, "module example {}\n", 11, "module-info.java") == {}


def test_blocked_declarations_are_not_reported(tmp_path: Path) -> None:
    source = "package example;\npublic class Sample {}\n"
    (tmp_path / "Sample.java").write_text(source)
    found = check_style(tmp_path, ["Sample.java"], style_tool(), run_command)
    declarations = scan(source.encode(), "Sample.java")
    assert style_problems(source.encode(), declarations, {0}, found["Sample.java"]) == ""


def test_a_broken_tool_is_not_a_pass(tmp_path: Path) -> None:
    (tmp_path / "Sample.java").write_text("class Sample {}\n")
    broken = {**style_tool(), "classpath": "/missing.jar"}
    with pytest.raises(StyleError, match="Checkstyle 執行失敗"):
        check_style(tmp_path, ["Sample.java"], broken, run_command)


def test_comments_outside_declarations_do_not_block(tmp_path: Path) -> None:
    source = """/**
 * Licensed to someone.
 *
 * See the license.
 */
package example;

/** Orders. */
public class Sample {
  /**
   * Runs.
   */
  public void run() {
    /**
     * inner note
     *
     * more
     */
  }

  public void missing() {}
}
"""
    declarations = scan(source.encode(), "Sample.java")
    (tmp_path / "Sample.java").write_text(source)
    found = check_style(tmp_path, ["Sample.java"], style_tool(), run_command)["Sample.java"]
    # Checkstyle 會檢查這些註解，但代理只能改宣告的 Javadoc。
    assert any(item["line"] == 3 for item in found)
    text = style_problems(source.encode(), declarations, set(), found)
    assert text.count("\n") == 0
    assert "missing@" in text

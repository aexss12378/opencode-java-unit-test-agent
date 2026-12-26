"""設定 FORBID_SKIPS=1 時，只要有測試被略過，整次測試就算失敗。

CI 少裝 JDK 或套件時，需要它們的測試會自行略過；沒有這項檢查，CI 會在沒測到的情況下顯示通過。
"""

from __future__ import annotations

import os

import pytest

_skipped: list[str] = []


def _record(report: pytest.CollectReport | pytest.TestReport) -> None:
    if report.skipped:
        _skipped.append(report.nodeid)


pytest_runtest_logreport = _record
pytest_collectreport = _record


def _forbidden() -> bool:
    return os.environ.get("FORBID_SKIPS") == "1" and bool(_skipped)


def pytest_sessionfinish(session: pytest.Session) -> None:
    if _forbidden() and session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    if _forbidden():
        terminalreporter.section("這次不允許略過測試，但有測試被略過", red=True)
        for nodeid in sorted(set(_skipped)):
            terminalreporter.line(nodeid)

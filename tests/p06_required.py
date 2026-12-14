"""Opt-in pytest plugin. A missing fixture cannot silently pass current-head CI."""
import pytest


def pytest_sessionfinish(session, exitstatus):
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if exitstatus == pytest.ExitCode.OK and (not reporter or reporter.stats.get("skipped")):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED

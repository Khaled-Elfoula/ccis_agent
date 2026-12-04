"""Tests for scripts/behavior_check.py, the offline behaviour check."""

import config
import pytest
from scripts.behavior_check import (
    CHECKS,
    check_calendar,
    check_guards,
    check_names,
    check_no_booking,
    check_prompt,
    check_term_context,
    check_tools,
    main,
)


@pytest.mark.parametrize(
    "check",
    [
        check_prompt,
        check_term_context,
        check_names,
        check_calendar,
        check_tools,
        check_no_booking,
        check_guards,
    ],
)
def test_every_check_passes_on_this_repo(check):
    assert check() is None


def test_the_check_list_covers_the_behaviour():
    names = [name for name, _ in CHECKS]
    assert names == [
        "system prompt",
        "term context",
        "name lookup",
        "calendar",
        "tool set",
        "no booking",
        "answer guards",
    ]


def test_the_script_reports_each_check_and_returns_zero(capsys):
    assert main() == 0
    output = capsys.readouterr().out
    assert output.count("ok   ") == len(CHECKS)
    assert "FAIL" not in output


def test_a_failing_check_returns_one(capsys):
    assert main([("broken", lambda: "it broke")]) == 1
    assert "FAIL broken: it broke" in capsys.readouterr().out


def test_a_check_that_raises_is_a_failure_not_a_crash(capsys):
    def explode():
        raise RuntimeError("boom")

    assert main([("exploding", explode)]) == 1
    assert "FAIL exploding: raised RuntimeError: boom" in capsys.readouterr().out


def test_a_missing_calendar_is_an_error_not_a_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "missing.sqlite")
    assert check_calendar() is None


def test_the_name_check_holds_on_a_database_without_faculty(tmp_path, monkeypatch):
    import db as database

    path = tmp_path / "empty.sqlite"
    database.init_db(path).close()
    monkeypatch.setattr(config, "DB_PATH", path)
    assert check_names() is None

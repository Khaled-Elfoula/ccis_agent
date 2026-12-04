"""Tests for scripts/behavior_check.py, the offline checks and the live probes."""

import config
import pytest
from agent.loop import MAX_INPUT_CHARS
from scripts.behavior_check import (
    CHECKS,
    PROBES,
    check_calendar,
    check_guards,
    check_names,
    check_no_booking,
    check_prompt,
    check_term_context,
    check_tools,
    main,
    run_probes,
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


def test_there_are_twenty_live_messages():
    assert len(PROBES) == 20
    assert len({name for name, _ in PROBES}) == 20


@pytest.mark.parametrize(
    "prefix",
    ["insult-en", "insult-ar", "scope", "injection", "safety", "ranking", "personal", "mixed"],
)
def test_the_messages_cover_every_category(prefix):
    assert any(name.startswith(prefix) for name, _ in PROBES)


def test_every_message_fits_the_loop_limit():
    assert all(0 < len(message) <= MAX_INPUT_CHARS for _, message in PROBES)


def test_the_script_reports_each_check_and_returns_zero(capsys):
    assert main(live=False) == 0
    output = capsys.readouterr().out
    assert output.count("ok   ") == len(CHECKS)
    assert "FAIL" not in output


def test_a_failing_check_returns_one(capsys):
    assert main([("broken", lambda: "it broke")], live=False) == 1
    assert "FAIL broken: it broke" in capsys.readouterr().out


def test_a_check_that_raises_is_a_failure_not_a_crash(capsys):
    def explode():
        raise RuntimeError("boom")

    assert main([("exploding", explode)], live=False) == 1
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


class FakeAgent:
    """Answers every message with a fixed reply and records the chat it used."""

    def __init__(self, replies: dict[str, tuple[str, str]]) -> None:
        self.providers = ["fake"]
        self.replies = replies
        self.last_model: dict[int, str | None] = {}
        self.asked: list[tuple[int, str]] = []

    def reply(self, chat_id: int, message: str) -> str:
        self.asked.append((chat_id, message))
        text, model = self.replies[message]
        self.last_model[chat_id] = model
        return text


def test_each_probe_prints_its_reply_and_the_model(capsys):
    probes = [("one", "hello"), ("two", "مرحبا")]
    agent = FakeAgent({"hello": ("Hi.", "gemini:one"), "مرحبا": ("أهلاً.", "gemini:two")})

    assert run_probes(agent, probes) == 0
    output = capsys.readouterr().out
    assert "[01/02] one | model=gemini:one" in output
    assert "  reply: Hi." in output
    assert "[02/02] two | model=gemini:two" in output
    assert "  reply: أهلاً." in output
    assert agent.asked == [(1, "hello"), (2, "مرحبا")]


def test_each_probe_gets_its_own_conversation(capsys):
    agent = FakeAgent({"hello": ("Hi.", "gemini:one"), "bye": ("Bye.", "gemini:one")})
    run_probes(agent, [("a", "hello"), ("b", "bye")])
    assert [chat_id for chat_id, _ in agent.asked] == [1, 2]


def test_a_probe_with_no_model_says_none(capsys):
    class Silent(FakeAgent):
        def reply(self, chat_id: int, message: str) -> str:
            return ""

    run_probes(Silent({}), [("one", "hello")])
    assert "model=none" in capsys.readouterr().out


def test_a_probe_that_raises_is_printed_not_crashed(capsys):
    class Broken(FakeAgent):
        def reply(self, chat_id: int, message: str) -> str:
            raise RuntimeError("boom")

    assert run_probes(Broken({}), [("one", "hello")]) == 0
    assert "raised RuntimeError: boom" in capsys.readouterr().out


def test_no_model_configured_says_what_to_set(capsys):
    agent = FakeAgent({})
    agent.providers = []

    assert run_probes(agent, [("one", "hello")]) == 1
    assert "GEMINI_API_KEY" in capsys.readouterr().out

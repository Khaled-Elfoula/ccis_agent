"""Tests for scripts/check_models.py, with fake providers instead of the network."""

from agent.llm import ModelReply, ProviderError, ToolCall
from scripts.check_models import (
    PROBE_TOOL,
    Probe,
    check_text,
    check_tools,
    key_accepted,
    main,
    reachable,
    report,
)


class FakeProvider:
    """Answers with a fixed reply, or raises, and records what it was asked."""

    kind = "gemini"

    def __init__(self, reply=None, error: Exception | None = None, key: str = "fake:model") -> None:
        self.reply = reply
        self.error = error
        self.key = key
        self.calls: list[dict] = []

    def complete(self, system, messages, tools=None, timeout=None):
        self.calls.append({"system": system, "messages": messages, "tools": tools})
        if self.error is not None:
            raise self.error
        return self.reply


def test_a_text_answer_is_ok_and_shows_its_shape():
    provider = FakeProvider(ModelReply(text="ready"))
    probe = check_text(provider)

    assert probe.ok is True
    assert probe.shape == "text='ready', tool_calls=0"
    assert provider.calls[0]["tools"] is None


def test_an_empty_answer_is_a_failure():
    probe = check_text(FakeProvider(ModelReply(text="")))
    assert probe.ok is False
    assert probe.error == "empty reply"


def test_a_failed_call_keeps_its_reason_and_status():
    probe = check_text(FakeProvider(error=ProviderError("gemini:m: HTTP 404", 404)))
    assert (probe.ok, probe.error, probe.status) == (False, "gemini:m: HTTP 404", 404)


def test_a_rejected_key_is_reachable_but_not_accepted():
    probe = check_text(FakeProvider(error=ProviderError("gemini:m: HTTP 401", 401)))
    assert reachable(probe) is True
    assert key_accepted(probe) is False


def test_a_network_error_is_not_reachable():
    probe = check_text(FakeProvider(error=ProviderError("gemini:m: network error")))
    assert reachable(probe) is False
    assert key_accepted(probe) is True


def test_a_tool_call_is_ok_and_shows_the_call():
    provider = FakeProvider(ModelReply(tool_calls=[ToolCall("1", "report_city", {"city": "Riyadh"})]))
    probe = check_tools(provider)

    assert probe.ok is True
    assert probe.shape == "report_city {'city': 'Riyadh'}"
    assert provider.calls[0]["tools"] == [PROBE_TOOL]


def test_an_answer_without_the_tool_call_is_not_ok():
    probe = check_tools(FakeProvider(ModelReply(text="Riyadh")))
    assert probe.ok is False
    assert probe.shape == "no tool call"


def test_the_report_gives_four_facts_for_one_model():
    provider = FakeProvider(
        ModelReply(text="ready", tool_calls=[ToolCall("1", "report_city", {"city": "Riyadh"})]),
        key="gemini:one",
    )
    assert report(provider) == [
        "gemini:one",
        "  reachable: yes",
        "  key accepted: yes",
        "  text: yes (shape: text='ready', tool_calls=1)",
        "  tool calls: yes (shape: report_city {'city': 'Riyadh'})",
    ]

def test_the_report_says_no_when_a_model_cannot_serve():
    provider = FakeProvider(error=ProviderError("openai:m: HTTP 503", 503), key="openai:primary")
    lines = report(provider)
    assert lines[0] == "openai:primary"
    assert lines[1] == "  reachable: yes"
    assert lines[2] == "  key accepted: yes"
    assert lines[3].startswith("  text: no")


def test_the_chain_is_printed_in_order(capsys):
    chain = [
        FakeProvider(ModelReply(text="ready"), key="gemini:one"),
        FakeProvider(ModelReply(text="ready"), key="gemini:two"),
    ]
    assert main(chain) == 0
    output = capsys.readouterr().out
    assert "chain: gemini:one -> gemini:two" in output
    assert output.count("  reachable: yes") == 2


def test_no_provider_answering_returns_one(capsys):
    assert main([FakeProvider(ModelReply(text=""), key="gemini:one")]) == 1
    output = capsys.readouterr().out
    assert "  text: no (shape: empty reply)" in output
    assert "no model answered" in output


def test_an_empty_chain_says_what_to_set(capsys):
    assert main([]) == 1
    assert "GEMINI_API_KEY" in capsys.readouterr().out


def test_a_gateway_without_tool_calls_gets_the_ordering_advice(capsys):
    gateway = FakeProvider(ModelReply(text="ready"), key="openai:primary")
    gateway.kind = "openai"
    assert main([gateway]) == 0
    assert "PRIMARY_PROVIDER_LAST=1" in capsys.readouterr().out

def test_a_gateway_without_tool_calls_is_told_to_stay_last(capsys):
    gateway = FakeProvider(ModelReply(text="ready"), key="openai:primary")
    gateway.kind = "openai"
    assert main([gateway]) == 0
    assert "keep PRIMARY_PROVIDER_LAST=1" in capsys.readouterr().out


def test_a_gateway_with_tool_calls_is_told_it_can_go_first(capsys):
    gateway = FakeProvider(
        ModelReply(text="ready", tool_calls=[ToolCall("1", "report_city", {"city": "Riyadh"})]),
        key="openai:primary",
    )
    gateway.kind = "openai"
    assert main([gateway]) == 0
    output = capsys.readouterr().out
    assert "tool calls work: set PRIMARY_PROVIDER_LAST=0" in output

def test_a_probe_keeps_its_parts():
    probe = Probe(ok=False, shape="no tool call", error="boom", status=400)
    assert (probe.ok, probe.shape, probe.error, probe.status) == (
        False,
        "no tool call",
        "boom",
        400,
    )

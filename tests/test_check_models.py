"""Tests for scripts/check_models.py, with fake providers instead of the network."""

from types import SimpleNamespace

from agent.llm import ModelReply, ProviderError, ToolCall
from agent.llm.types import tool_call_turn
from scripts.check_models import (
    PROBE_TOOL,
    Probe,
    check_two_step,
    gateway_report,
    key_accepted,
    main,
    reachable,
    report,
)


class FakeProvider:
    """Replays the scripted replies, or raises, and records what it was asked."""

    kind = "gemini"

    def __init__(self, replies, key: str = "fake:model", kind: str = "gemini") -> None:
        self.replies = list(replies)
        self.key = key
        self.kind = kind
        self.calls: list[dict] = []

    def complete(self, system, messages, tools=None, timeout=None):
        self.calls.append({"system": system, "messages": messages, "tools": tools})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def call(city: str = "Riyadh") -> ModelReply:
    """A reply that calls the dummy tool."""
    return ModelReply(tool_calls=[ToolCall("1", PROBE_TOOL.name, {"city": city})])


def test_the_two_step_conversation_passes_when_the_tool_is_called_twice():
    provider = FakeProvider([call(), call()])
    probe = check_two_step(provider)

    assert probe.ok is True
    assert probe.shape == "report_city x2"
    assert probe.tool_calls == 2
    assert provider.calls[0]["tools"] == [PROBE_TOOL]
    sent_back = provider.calls[1]["messages"][-1]
    assert sent_back["role"] == "tool"
    assert '"Riyadh"' in sent_back["content"]


def test_the_second_request_carries_the_first_function_call():
    provider = FakeProvider([call(), call()])
    check_two_step(provider)
    messages = provider.calls[1]["messages"]
    assert messages[-2]["role"] == "assistant"
    assert messages[-2]["tool_calls"][0].name == PROBE_TOOL.name

def test_a_text_answer_on_the_second_step_still_passes():
    """The request after a function response was answered: the round trip works."""
    provider = FakeProvider([call(), ModelReply(text="Riyadh")])
    probe = check_two_step(provider)

    assert probe.ok is True
    assert probe.shape == "report_city x1, then a text answer"
    assert probe.tool_calls == 1


def test_a_reply_without_the_tool_call_on_the_first_step_fails():
    probe = check_two_step(FakeProvider([ModelReply(text="Riyadh")]))
    assert probe.ok is False
    assert probe.shape == "step 1: no tool call"
    assert probe.error == "the model answered without calling the tool"


def test_a_400_on_the_second_step_is_reported_with_its_text():
    error = ProviderError(
        "gemini:m: 400 INVALID_ARGUMENT Function call is missing a thought_signature", 400
    )
    probe = check_two_step(FakeProvider([call(), error]))

    assert probe.ok is False
    assert probe.shape == "step 2: no reply"
    assert probe.status == 400
    assert "thought_signature" in probe.error
    assert probe.tool_calls == 1


def test_a_rejected_key_is_reachable_but_not_accepted():
    probe = check_two_step(FakeProvider([ProviderError("gemini:m: HTTP 401", 401)]))
    assert reachable(probe) is True
    assert key_accepted(probe) is False


def test_a_network_error_is_not_reachable():
    probe = check_two_step(FakeProvider([ProviderError("gemini:m: network error")]))
    assert reachable(probe) is False
    assert key_accepted(probe) is True


def test_a_pass_is_printed_as_one_line():
    provider = FakeProvider([call(), call()], key="gemini:one")
    assert report(provider, check_two_step(provider)) == [
        "gemini:one: pass (report_city x2)"
    ]


def test_a_failure_prints_the_error_text():
    provider = FakeProvider([ProviderError("gemini:one: HTTP 504", 504)], key="gemini:one")
    assert report(provider, check_two_step(provider)) == [
        "gemini:one: fail (step 1: no reply)",
        "  error: gemini:one: HTTP 504",
    ]


def test_the_gateway_report_says_what_it_can_do():
    gateway = FakeProvider([call(), call()], key="openai:primary", kind="openai")
    lines = gateway_report(gateway, check_two_step(gateway))
    assert lines == [
        "  reachable: yes",
        "  key accepted: yes",
        "  tool calls supported: yes",
    ]


def test_a_gateway_without_tool_calls_is_reported_as_unsupported():
    gateway = FakeProvider([ModelReply(text="Riyadh")], key="openai:primary", kind="openai")
    lines = gateway_report(gateway, check_two_step(gateway))
    assert "  tool calls supported: no" in lines
    assert any("not emulated" in line for line in lines)


def test_every_model_is_printed_with_its_result(capsys):
    chain = [
        FakeProvider([call(), call()], key="gemini:one"),
        FakeProvider([ModelReply(text="no")], key="gemini:two"),
    ]
    assert main(chain) == 0
    output = capsys.readouterr().out
    assert "chain: gemini:one -> gemini:two" in output
    assert "gemini:one: pass (report_city x2)" in output
    assert "gemini:two: fail (step 1: no tool call)" in output
    assert "1 of 2 models passed" in output


def test_no_model_passing_returns_one(capsys):
    assert main([FakeProvider([ModelReply(text="no")], key="gemini:one")]) == 1
    assert "no model passed" in capsys.readouterr().out


def test_an_empty_chain_says_what_to_set(capsys):
    assert main([]) == 1
    assert "GEMINI_API_KEY" in capsys.readouterr().out


def test_a_probe_keeps_its_parts():
    probe = Probe(ok=False, shape="step 1: no reply", error="boom", status=400, tool_calls=1)
    assert (probe.ok, probe.shape, probe.error, probe.status, probe.tool_calls) == (
        False,
        "step 1: no reply",
        "boom",
        400,
        1,
    )

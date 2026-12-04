"""Tests for scripts/check_models.py, with fake providers instead of the network."""

from types import SimpleNamespace

from agent.llm import ModelReply, ProviderError, ToolCall
from scripts.check_models import PROBE_TOOL, check_text, check_tools, main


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


def test_a_text_answer_is_ok():
    provider = FakeProvider(ModelReply(text="ready"))
    assert check_text(provider) == "ok"
    assert provider.calls[0]["tools"] is None


def test_an_empty_answer_is_a_failure():
    assert check_text(FakeProvider(ModelReply(text=""))) == "failed: empty reply"


def test_a_failed_call_is_reported_with_its_reason():
    provider = FakeProvider(error=ProviderError("gemini:m: HTTP 404", 404))
    assert check_text(provider) == "failed: gemini:m: HTTP 404"


def test_a_tool_call_is_ok():
    provider = FakeProvider(ModelReply(tool_calls=[ToolCall("1", "report_city", {"city": "Riyadh"})]))
    assert check_tools(provider) == "ok"
    assert provider.calls[0]["tools"] == [PROBE_TOOL]


def test_an_answer_without_the_tool_call_is_missing():
    provider = FakeProvider(ModelReply(text="Riyadh"))
    assert check_tools(provider) == "missing: the model answered without calling the tool"


def test_a_provider_that_errors_on_the_tool_call_fails():
    provider = FakeProvider(error=ProviderError("openai:m: HTTP 429", 429))
    assert check_tools(provider) == "failed: openai:m: HTTP 429"


def test_the_report_names_each_model_and_returns_zero(capsys):
    chain = [FakeProvider(ModelReply(text="ready"), key="gemini:one")]
    assert main(chain) == 0
    assert "gemini:one: text ok" in capsys.readouterr().out


def test_no_provider_answering_returns_one(capsys):
    chain = [FakeProvider(ModelReply(text=""), key="gemini:one")]
    assert main(chain) == 1
    output = capsys.readouterr().out
    assert "gemini:one: text failed: empty reply" in output
    assert "no model answered" in output


def test_an_empty_chain_says_what_to_set(capsys):
    assert main([]) == 1
    assert "GEMINI_API_KEY" in capsys.readouterr().out


def test_a_gateway_without_tool_calls_gets_the_ordering_advice(capsys):
    gateway = FakeProvider(ModelReply(text="ready"), key="openai:primary")
    gateway.kind = "openai"
    assert main([gateway]) == 0
    assert "PRIMARY_PROVIDER_LAST=1" in capsys.readouterr().out


def test_a_working_gateway_gets_no_advice(capsys):
    gateway = FakeProvider(
        ModelReply(text="ready", tool_calls=[ToolCall("1", "report_city", {"city": "Riyadh"})]),
        key="openai:primary",
    )
    gateway.kind = "openai"
    assert main([gateway]) == 0
    assert "PRIMARY_PROVIDER_LAST" not in capsys.readouterr().out

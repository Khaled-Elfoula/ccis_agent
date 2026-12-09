"""Tests for the provider layer: the neutral types, the two providers and the chain."""

import logging
from types import SimpleNamespace

import httpx
import pytest

import agent.llm as llm
import config
from agent.llm.gemini import GeminiProvider, to_contents, to_gemini_tools
from agent.llm.openai import OpenAICompatibleProvider, strip_reasoning, to_wire_messages
from agent.llm.types import ModelReply, ProviderError, ToolCall, ToolSpec

SPEC = ToolSpec(
    name="search_kb",
    description="Search the stored pages.",
    parameters={"type": "object", "properties": {"query": {"type": "string"}}},
)


class FakeResponse:
    """A stand-in for httpx.Response."""

    def __init__(self, status_code: int = 200, data: dict | None = None, broken=False) -> None:
        self.status_code = status_code
        self._data = data or {}
        self._broken = broken

    def json(self):
        if self._broken:
            raise ValueError("not JSON")
        return self._data


class FakeHTTP:
    """Records the one POST the provider makes."""

    def __init__(self, response=None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[dict] = []

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        if self.error is not None:
            raise self.error
        return self.response


def make_provider(http) -> OpenAICompatibleProvider:
    """A gateway provider wired to a fake transport."""
    return OpenAICompatibleProvider(
        base_url="https://gateway.example/v1",
        api_key="secret-key",
        model="DeepSeek-V4.1-Flash",
        client=http,
    )


def test_the_neutral_tool_call_keeps_its_arguments():
    call = ToolCall(id="c1", name="search_kb", arguments={"query": "القبول"})
    assert (call.id, call.name, call.arguments) == ("c1", "search_kb", {"query": "القبول"})


def test_the_neutral_reply_can_carry_text_or_tools():
    assert ModelReply(text="hi").tool_calls == []
    assert ModelReply().text is None


def test_a_provider_error_carries_the_http_status():
    error = ProviderError("rate limit", 429)
    assert error.status == 429
    assert str(error) == "rate limit"


def test_the_gateway_request_is_a_chat_completion_with_tools():
    http = FakeHTTP(FakeResponse(data={"choices": [{"message": {"content": "hi"}}]}))
    provider = make_provider(http)
    reply = provider.complete(
        "system text", [{"role": "user", "content": "hello"}], [SPEC]
    )

    assert reply.text == "hi"
    call = http.calls[0]
    assert call["url"] == "https://gateway.example/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer secret-key"
    assert call["json"]["model"] == "DeepSeek-V4.1-Flash"
    assert call["json"]["messages"][0] == {"role": "system", "content": "system text"}
    assert call["json"]["tools"][0]["function"]["name"] == "search_kb"
    assert call["json"]["tool_choice"] == "auto"


def test_the_gateway_request_has_no_tools_when_none_are_given():
    http = FakeHTTP(FakeResponse(data={"choices": [{"message": {"content": "hi"}}]}))
    make_provider(http).complete("system", [{"role": "user", "content": "x"}], None)
    assert "tools" not in http.calls[0]["json"]


def test_the_gateway_key_names_the_provider():
    provider = make_provider(FakeHTTP())
    assert provider.key == "openai:DeepSeek-V4.1-Flash"


def test_a_gateway_tool_call_is_decoded():
    http = FakeHTTP(
        FakeResponse(
            data={
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "function": {
                                        "name": "search_kb",
                                        "arguments": '{"query": "القبول"}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        )
    )
    reply = make_provider(http).complete("system", [{"role": "user", "content": "x"}], [SPEC])
    assert reply.text is None
    assert reply.tool_calls == [ToolCall("call_1", "search_kb", {"query": "القبول"})]


def test_a_reasoning_block_is_stripped_from_the_answer():
    http = FakeHTTP(
        FakeResponse(
            data={
                "choices": [
                    {"message": {"content": "<think>let me look</think>The answer."}}
                ]
            }
        )
    )
    reply = make_provider(http).complete("system", [{"role": "user", "content": "x"}])
    assert reply.text == "The answer."
    assert strip_reasoning("") == ""


def test_a_bad_status_becomes_a_provider_error_with_its_code():
    http = FakeHTTP(FakeResponse(status_code=429))
    with pytest.raises(ProviderError) as caught:
        make_provider(http).complete("system", [{"role": "user", "content": "x"}])
    assert caught.value.status == 429


def test_a_missing_model_is_reported_as_a_404():
    http = FakeHTTP(FakeResponse(status_code=404))
    with pytest.raises(ProviderError) as caught:
        make_provider(http).complete("system", [{"role": "user", "content": "x"}])
    assert caught.value.status == 404


def test_a_broken_response_is_a_provider_error():
    with pytest.raises(ProviderError):
        make_provider(FakeHTTP(FakeResponse(broken=True))).complete(
            "system", [{"role": "user", "content": "x"}]
        )
    with pytest.raises(ProviderError):
        make_provider(FakeHTTP(FakeResponse(data={"choices": []}))).complete(
            "system", [{"role": "user", "content": "x"}]
        )
    with pytest.raises(ProviderError):
        make_provider(FakeHTTP(FakeResponse(data={"choices": [{"message": {}}]}))).complete(
            "system", [{"role": "user", "content": "x"}]
        )


def test_a_network_error_is_a_provider_error():
    http = FakeHTTP(error=httpx.ConnectError("no route"))
    with pytest.raises(ProviderError) as caught:
        make_provider(http).complete("system", [{"role": "user", "content": "x"}])
    assert caught.value.status is None


def test_malformed_tool_arguments_are_a_provider_error():
    http = FakeHTTP(
        FakeResponse(
            data={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {"id": "1", "function": {"name": "search_kb", "arguments": "{"}}
                            ]
                        }
                    }
                ]
            }
        )
    )
    with pytest.raises(ProviderError):
        make_provider(http).complete("system", [{"role": "user", "content": "x"}], [SPEC])


def test_the_neutral_history_becomes_wire_messages():
    messages = [
        {"role": "user", "content": "hello"},
        {
            "role": "assistant",
            "tool_calls": [ToolCall("c1", "search_kb", {"query": "القبول"})],
        },
        {"role": "tool", "tool_call_id": "c1", "name": "search_kb", "content": '{"ok": 1}'},
        {"role": "assistant", "content": "done"},
    ]
    wire = to_wire_messages("system", messages)
    assert wire[0] == {"role": "system", "content": "system"}
    assert wire[1] == {"role": "user", "content": "hello"}
    assert wire[2]["tool_calls"][0]["function"]["name"] == "search_kb"
    assert wire[2]["tool_calls"][0]["function"]["arguments"] == '{"query": "القبول"}'
    assert wire[3]["tool_call_id"] == "c1"
    assert wire[4] == {"role": "assistant", "content": "done"}


def test_the_neutral_history_becomes_gemini_contents():
    messages = [
        {"role": "user", "content": "hello"},
        {
            "role": "assistant",
            "tool_calls": [ToolCall("c1", "search_kb", {"query": "القبول"})],
        },
        {"role": "tool", "name": "search_kb", "content": '{"ok": 1}'},
        {"role": "assistant", "content": "done"},
    ]
    contents = to_contents(messages)
    assert [content.role for content in contents] == ["user", "model", "user", "model"]
    assert contents[1].parts[0].function_call.name == "search_kb"
    assert contents[2].parts[0].function_response.response == {"result": {"ok": 1}}


def test_the_neutral_tools_become_gemini_declarations():
    declarations = to_gemini_tools([SPEC])[0].function_declarations
    assert declarations[0].name == "search_kb"
    assert declarations[0].description == "Search the stored pages."


class FakeModels:
    def __init__(self, response) -> None:
        self.response = response
        self.calls: list[dict] = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


class FakeGeminiClient:
    def __init__(self, response) -> None:
        self.models = FakeModels(response)


def test_the_gemini_provider_decodes_text_and_calls():
    response = SimpleNamespace(
        text="The answer.",
        function_calls=[SimpleNamespace(name="search_kb", args={"query": "x"})],
    )
    client = FakeGeminiClient(response)
    provider = GeminiProvider(model="gemini-3.8-flash", client=client)
    reply = provider.complete("system", [{"role": "user", "content": "x"}], [SPEC])

    assert reply.text == "The answer."
    assert reply.tool_calls[0].name == "search_kb"
    assert reply.tool_calls[0].id == "search_kb-0"
    assert client.models.calls[0]["model"] == "gemini-3.8-flash"
    assert provider.key == "gemini:gemini-3.8-flash"


def test_the_gemini_provider_reports_an_empty_response():
    client = FakeGeminiClient(SimpleNamespace(text="", function_calls=[]))
    provider = GeminiProvider(model="m", client=client)
    with pytest.raises(ProviderError):
        provider.complete("system", [{"role": "user", "content": "x"}])


def test_a_gemini_failure_becomes_a_provider_error():
    class Failing:
        models = SimpleNamespace()

    provider = GeminiProvider(model="m", client=SimpleNamespace(models=SimpleNamespace(
        generate_content=lambda **kwargs: (_ for _ in ()).throw(RuntimeError("boom"))
    )))
    with pytest.raises(ProviderError) as caught:
        provider.complete("system", [{"role": "user", "content": "x"}])
    assert caught.value.status is None


def test_the_chain_is_gemini_models_then_the_primary(monkeypatch):
    monkeypatch.setattr(llm.config, "PRIMARY_PROVIDER_API_KEY", "key")
    monkeypatch.setattr(llm.config, "PRIMARY_PROVIDER_LAST", False)
    monkeypatch.setattr(llm.config, "MODELS", ["first-model", "second-model"])
    monkeypatch.setattr(llm, "GeminiProvider", _fake_gemini)
    monkeypatch.setattr(llm, "OpenAICompatibleProvider", _fake_primary)

    keys = [provider.key for provider in llm.build_providers()]
    assert keys == ["openai:primary", "gemini:first-model", "gemini:second-model"]


def test_the_primary_goes_last_when_it_is_flagged(monkeypatch):
    monkeypatch.setattr(llm.config, "PRIMARY_PROVIDER_API_KEY", "key")
    monkeypatch.setattr(llm.config, "PRIMARY_PROVIDER_LAST", True)
    monkeypatch.setattr(llm.config, "MODELS", ["first-model"])
    monkeypatch.setattr(llm, "GeminiProvider", _fake_gemini)
    monkeypatch.setattr(llm, "OpenAICompatibleProvider", _fake_primary)

    keys = [provider.key for provider in llm.build_providers()]
    assert keys == ["gemini:first-model", "openai:primary"]


def test_no_primary_without_a_key(monkeypatch):
    monkeypatch.setattr(llm.config, "PRIMARY_PROVIDER_API_KEY", "")
    monkeypatch.setattr(llm.config, "MODELS", ["first-model"])
    monkeypatch.setattr(llm, "GeminiProvider", _fake_gemini)

    keys = [provider.key for provider in llm.build_providers()]
    assert keys == ["gemini:first-model"]


def test_a_model_that_cannot_be_configured_is_left_out(monkeypatch):
    monkeypatch.setattr(llm.config, "PRIMARY_PROVIDER_API_KEY", "")
    monkeypatch.setattr(llm.config, "MODELS", ["broken-model", "good-model"])

    def factory(model, api_key=None):
        if model == "broken-model":
            raise ValueError("bad model name")
        return SimpleNamespace(key=f"gemini:{model}")

    monkeypatch.setattr(llm, "GeminiProvider", factory)
    keys = [provider.key for provider in llm.build_providers()]
    assert keys == ["gemini:good-model"]

def test_a_primary_that_cannot_be_configured_is_left_out(monkeypatch):
    monkeypatch.setattr(llm.config, "PRIMARY_PROVIDER_API_KEY", "key")
    monkeypatch.setattr(llm.config, "MODELS", ["first-model"])

    def failing(**kwargs):
        raise ValueError("bad base url")

    monkeypatch.setattr(llm, "OpenAICompatibleProvider", failing)
    monkeypatch.setattr(llm, "GeminiProvider", _fake_gemini)
    keys = [provider.key for provider in llm.build_providers()]
    assert keys == ["gemini:first-model"]


def test_the_default_chain_is_the_four_gemini_ids_in_order(monkeypatch):
    monkeypatch.setattr(llm.config, "PRIMARY_PROVIDER_API_KEY", "")
    monkeypatch.setattr(llm.config, "MODELS", list(config.DEFAULT_MODEL_FALLBACKS))
    monkeypatch.setattr(llm, "GeminiProvider", _fake_gemini)

    keys = [provider.key for provider in llm.build_providers()]
    assert keys == [
        "gemini:gemini-3.1-flash-lite",
        "gemini:gemini-4-hydrogen",
        "gemini:gemini-3.6-flash",
        "gemini:gemini-3.5-flash-lite",
    ]


def test_the_primary_goes_last_until_check_models_confirms_tool_calls(monkeypatch):
    """The gateway is not trusted with tool calls until check_models.py says so."""
    monkeypatch.setattr(llm.config, "PRIMARY_PROVIDER_API_KEY", "key")
    monkeypatch.setattr(llm.config, "MODELS", ["gemini-3.1-flash-lite"])
    monkeypatch.setattr(llm, "GeminiProvider", _fake_gemini)
    monkeypatch.setattr(llm, "OpenAICompatibleProvider", _fake_primary)

    keys = [provider.key for provider in llm.build_providers()]
    assert keys == ["gemini:gemini-3.1-flash-lite", "openai:primary"]


def test_a_display_name_is_never_built_as_a_model(monkeypatch, caplog):
    monkeypatch.setattr(llm.config, "PRIMARY_PROVIDER_API_KEY", "")
    monkeypatch.setattr(
        llm.config, "MODELS", ["Gemini 4 Hydrogen", "gemini-3.1-flash-lite"]
    )
    monkeypatch.setattr(llm, "GeminiProvider", _fake_gemini)

    with caplog.at_level(logging.WARNING):
        keys = [provider.key for provider in llm.build_providers()]
    assert keys == ["gemini:gemini-3.1-flash-lite"]
    assert "Gemini 4 Hydrogen" in caplog.text


def _fake_gemini(model, api_key=None):
    return SimpleNamespace(key=f"gemini:{model}")


def _fake_primary(base_url, api_key, model):
    return SimpleNamespace(key="openai:primary")

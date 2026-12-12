"""Tests for the provider layer: the neutral types, the two providers and the chain."""

import json
import logging
from types import SimpleNamespace

import httpx
import pytest
from google.genai import types

import agent.llm as llm
import agent.loop as loop_module
import config
from agent.llm.gemini import GeminiProvider, to_contents, to_gemini_tools
from agent.llm.openai import OpenAICompatibleProvider, strip_reasoning, to_wire_messages
from agent.llm.types import (
    ModelReply,
    ProviderError,
    ToolCall,
    ToolSpec,
    tool_call_turn,
    tool_result_turn,
    user_message,
)

SPEC = ToolSpec(
    name="search_kb",
    description="Search the stored pages.",
    parameters={"type": "object", "properties": {"query": {"type": "string"}}},
)
SIGNATURE = b"\x08\x01thought-signature"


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
    assert ModelReply().raw is None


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
            data={"choices": [{"message": {"content": "<think>let me look</think>The answer."}}]}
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


def test_the_gateway_never_sees_a_providers_original_content():
    """The original content of another provider stays out of the wire messages."""
    messages = [
        user_message("hello"),
        {
            "role": "assistant",
            "tool_calls": [ToolCall("c1", "search_kb", {"query": "x"})],
            "raw": object(),
            "raw_owner": "gemini:gemini-4-hydrogen",
        },
    ]
    wire = to_wire_messages("system", messages)
    assert "raw" not in wire[2]
    assert wire[2]["tool_calls"][0]["function"]["name"] == "search_kb"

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


def test_consecutive_tool_results_become_one_user_turn_in_order():
    messages = [
        user_message("hello"),
        {
            "role": "assistant",
            "tool_calls": [
                ToolCall("c1", "search_kb", {"query": "a"}),
                ToolCall("c2", "find_course", {"query": "b"}),
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "name": "search_kb", "content": '{"ok": 1}'},
        {"role": "tool", "tool_call_id": "c2", "name": "find_course", "content": '{"ok": 2}'},
    ]
    contents = to_contents(messages)
    assert [content.role for content in contents] == ["user", "model", "user"]
    assert [part.function_response.name for part in contents[2].parts] == [
        "search_kb",
        "find_course",
    ]


def test_the_neutral_tools_become_gemini_declarations():
    declarations = to_gemini_tools([SPEC])[0].function_declarations
    assert declarations[0].name == "search_kb"
    assert declarations[0].description == "Search the stored pages."


class FakeModels:
    """Replays the scripted responses and records every request."""

    def __init__(self, responses) -> None:
        self.responses = list(responses) if isinstance(responses, list) else [responses]
        self.calls: list[dict] = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeGeminiClient:
    def __init__(self, responses) -> None:
        self.models = FakeModels(responses)


def gemini_response(parts, text: str = "") -> SimpleNamespace:
    """A response shaped like the SDK's: its content keeps the parts untouched."""
    content = types.Content(role="model", parts=parts)
    return SimpleNamespace(
        text=text,
        function_calls=[
            SimpleNamespace(
                name=part.function_call.name, args=dict(part.function_call.args or {})
            )
            for part in parts
            if part.function_call is not None
        ],
        candidates=[SimpleNamespace(content=content)],
    )


def gemini_call(name: str = "search_kb", arguments: dict | None = None) -> types.Part:
    """One function-call part carrying the thought signature Gemini 3 requires back."""
    return types.Part(
        function_call=types.FunctionCall(name=name, args=arguments or {"query": "x"}),
        thought_signature=SIGNATURE,
    )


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
    provider = GeminiProvider(
        model="m",
        client=SimpleNamespace(
            models=SimpleNamespace(
                generate_content=lambda **kwargs: (_ for _ in ()).throw(RuntimeError("boom"))
            )
        ),
    )
    with pytest.raises(ProviderError) as caught:
        provider.complete("system", [{"role": "user", "content": "x"}])
    assert caught.value.status is None


def test_a_gemini_tool_call_keeps_the_original_content():
    """The reply carries the SDK content object itself, signature included."""
    part = gemini_call()
    response = gemini_response([part])
    client = FakeGeminiClient([response, gemini_response([], text="تم")])
    provider = GeminiProvider(model="gemini-4-hydrogen", client=client)

    reply = provider.complete("system", [user_message("سؤال")], [SPEC])

    assert reply.raw is response.candidates[0].content
    assert reply.raw.parts[0] is part
    assert reply.raw.parts[0].thought_signature == SIGNATURE
    assert reply.raw_owner == "gemini:gemini-4-hydrogen"


def test_the_signature_is_sent_back_unchanged_on_the_next_call():
    part = gemini_call()
    first_response = gemini_response([part])
    original = first_response.candidates[0].content
    client = FakeGeminiClient([first_response, gemini_response([], text="تم")])
    provider = GeminiProvider(model="gemini-4-hydrogen", client=client)

    messages = [user_message("سؤال")]
    reply = provider.complete("system", messages, [SPEC])
    messages.append(tool_call_turn(reply))
    messages.append(tool_result_turn(reply.tool_calls[0], {"ok": True}))
    provider.complete("system", messages, [SPEC])

    contents = client.models.calls[1]["contents"]
    assert contents[1] is original
    assert contents[1].parts[0] is part
    assert contents[1].parts[0].thought_signature == SIGNATURE
    assert contents[1].role == "model"
    assert contents[2].role == "user"
    assert contents[2].parts[0].function_response.name == "search_kb"


def test_two_function_calls_are_echoed_in_one_model_turn():
    parts = [
        gemini_call("search_kb", {"query": "a"}),
        gemini_call("find_course", {"query": "hab312"}),
    ]
    first_response = gemini_response(parts)
    original = first_response.candidates[0].content
    client = FakeGeminiClient([first_response, gemini_response([], text="تم")])
    provider = GeminiProvider(model="gemini-4-hydrogen", client=client)

    messages = [user_message("سؤال")]
    reply = provider.complete("system", messages, [SPEC])
    assert [call.name for call in reply.tool_calls] == ["search_kb", "find_course"]
    messages.append(tool_call_turn(reply))
    for call in reply.tool_calls:
        messages.append(tool_result_turn(call, {"ok": call.name}))

    provider.complete("system", messages, [SPEC])

    contents = client.models.calls[1]["contents"]
    assert contents[1] is original
    assert [part.thought_signature for part in contents[1].parts] == [SIGNATURE, SIGNATURE]
    assert len(contents) == 3
    assert [part.function_response.name for part in contents[2].parts] == [
        "search_kb",
        "find_course",
    ]
    assert [part.function_response.response for part in contents[2].parts] == [
        {"result": {"ok": "search_kb"}},
        {"result": {"ok": "find_course"}},
    ]

def test_another_gemini_model_rebuilds_the_turn_without_the_signature():
    """Cross-provider history is model-neutral: a different model never sees the parts."""
    part = gemini_call()
    original = types.Content(role="model", parts=[part])
    first = GeminiProvider(
        model="gemini-4-hydrogen",
        client=FakeGeminiClient([gemini_response([part])]),
    )
    reply = first.complete("system", [user_message("سؤال")], [SPEC])

    second_client = FakeGeminiClient([gemini_response([], text="تم")])
    second = GeminiProvider(model="gemini-3.1-flash-lite", client=second_client)
    second.complete("system", [user_message("سؤال"), tool_call_turn(reply)], [SPEC])

    contents = second_client.models.calls[0]["contents"]
    assert contents[1] is not original
    assert contents[1].parts[0].function_call.name == "search_kb"
    assert contents[1].parts[0].thought_signature is None


def test_the_gemini_turn_without_an_owner_is_rebuilt_neutral():
    """A raw content with no owner, or a stale owner, is never replayed."""
    original = types.Content(role="model", parts=[gemini_call()])
    for message in (
        {"role": "assistant", "tool_calls": [ToolCall("c1", "search_kb", {"query": "x"})],
         "raw": original},
        {"role": "assistant", "tool_calls": [ToolCall("c1", "search_kb", {"query": "x"})],
         "raw": original, "raw_owner": "gemini:gemini-3.1-flash-lite"},
    ):
        contents = to_contents([message], "gemini:gemini-4-hydrogen")
        assert contents[0] is not original
        assert contents[0].parts[0].thought_signature is None


def test_the_default_chain_is_the_gemini_models_then_the_gateway(monkeypatch):
    monkeypatch.setattr(llm.config, "CHAIN", list(config.DEFAULT_CHAIN))
    monkeypatch.setattr(llm.config, "GEMINI_API_KEY", "key")
    monkeypatch.setattr(llm.config, "PRIMARY_PROVIDER_API_KEY", "key")
    monkeypatch.setattr(llm, "GeminiProvider", _fake_gemini)
    monkeypatch.setattr(llm, "OpenAICompatibleProvider", _fake_primary)

    keys = [provider.key for provider in llm.build_providers()]
    assert keys == [
        "gemini:gemini-3.1-flash-lite",
        "gemini:gemini-4-hydrogen",
        "gemini:gemini-3.6-flash",
        "gemini:gemini-3.5-flash-lite",
        "openai:DeepSeek-V4.1-Flash",
    ]


def test_the_chain_order_comes_from_the_config(monkeypatch):
    monkeypatch.setattr(
        llm.config, "CHAIN", [("openai", "DeepSeek-V4.1-Flash"), ("gemini", "a-model")]
    )
    monkeypatch.setattr(llm.config, "GEMINI_API_KEY", "key")
    monkeypatch.setattr(llm.config, "PRIMARY_PROVIDER_API_KEY", "key")
    monkeypatch.setattr(llm, "GeminiProvider", _fake_gemini)
    monkeypatch.setattr(llm, "OpenAICompatibleProvider", _fake_primary)

    keys = [provider.key for provider in llm.build_providers()]
    assert keys == ["openai:DeepSeek-V4.1-Flash", "gemini:a-model"]


def test_a_chain_entry_without_a_key_is_left_out(monkeypatch, caplog):
    monkeypatch.setattr(llm.config, "CHAIN", [("gemini", "a-model"), ("openai", "B-model")])
    monkeypatch.setattr(llm.config, "GEMINI_API_KEY", "key")
    with caplog.at_level(logging.WARNING):
        keys = [provider.key for provider in llm.build_providers()]
    assert keys == ["gemini:a-model"]
    assert "dropping openai:B-model" in caplog.text


def test_the_final_chain_is_logged_at_startup(monkeypatch, caplog):
    monkeypatch.setattr(llm.config, "CHAIN", [("gemini", "a-model"), ("openai", "B-model")])
    monkeypatch.setattr(llm.config, "GEMINI_API_KEY", "key")
    monkeypatch.setattr(llm.config, "PRIMARY_PROVIDER_API_KEY", "key")
    monkeypatch.setattr(llm, "GeminiProvider", _fake_gemini)
    monkeypatch.setattr(llm, "OpenAICompatibleProvider", _fake_primary)

    with caplog.at_level(logging.INFO, logger="agent.llm"):
        llm.build_providers()
    assert "model chain: gemini:a-model -> openai:B-model" in caplog.text
    assert "key" not in caplog.text.replace("gemini:", "").replace("openai:", "")


def test_a_model_that_cannot_be_configured_is_left_out(monkeypatch):
    monkeypatch.setattr(llm.config, "CHAIN", [("gemini", "broken-model"), ("gemini", "good-model")])
    monkeypatch.setattr(llm.config, "GEMINI_API_KEY", "key")

    def factory(model, api_key=None):
        if model == "broken-model":
            raise ValueError("bad model name")
        return SimpleNamespace(key=f"gemini:{model}")

    monkeypatch.setattr(llm, "GeminiProvider", factory)
    keys = [provider.key for provider in llm.build_providers()]
    assert keys == ["gemini:good-model"]


def test_a_gateway_that_cannot_be_configured_is_left_out(monkeypatch):
    monkeypatch.setattr(llm.config, "CHAIN", [("openai", "B-model")])
    monkeypatch.setattr(llm.config, "PRIMARY_PROVIDER_API_KEY", "key")

    def failing(**kwargs):
        raise ValueError("bad base url")

    monkeypatch.setattr(llm, "OpenAICompatibleProvider", failing)
    assert llm.build_providers() == []


def test_an_unknown_provider_is_left_out(monkeypatch, caplog):
    monkeypatch.setattr(llm.config, "CHAIN", [("other", "x"), ("gemini", "a-model")])
    monkeypatch.setattr(llm.config, "GEMINI_API_KEY", "key")
    monkeypatch.setattr(llm, "GeminiProvider", _fake_gemini)

    with caplog.at_level(logging.WARNING):
        keys = [provider.key for provider in llm.build_providers()]
    assert keys == ["gemini:a-model"]
    assert "unknown provider" in caplog.text


def test_a_four_step_tool_loop_echoes_every_function_call(monkeypatch):
    """Four tool calls in one attempt: every later request carries the original
    model content back, and the closing answer needs no tools."""
    responses = [gemini_response([gemini_call(arguments={"query": f"q{index}"})])
                 for index in range(4)]
    responses.append(gemini_response([], text="تم"))
    client = FakeGeminiClient(responses)
    provider = GeminiProvider(model="gemini-4-hydrogen", client=client)
    monkeypatch.setattr(loop_module, "execute_tool", lambda name, arguments: {"ok": True})
    monkeypatch.setattr(loop_module.terms, "context_line", lambda day: "term")
    agent = loop_module.Agent(
        providers=[provider],
        system_prompt="prompt {today} {term_context}",
        history_messages=10,
    )

    assert agent.reply(1, "ما شروط القبول؟") == "تم"

    assert len(client.models.calls) == 5
    for step in range(4):
        contents = client.models.calls[step + 1]["contents"]
        original = responses[step].candidates[0].content
        assert any(content is original for content in contents)
        assert any(
            part.function_response is not None and part.function_response.name == "search_kb"
            for content in contents
            for part in content.parts
        )
    assert client.models.calls[4]["config"].tools is None

def _fake_gemini(model, api_key=None):
    return SimpleNamespace(key=f"gemini:{model}", kind="gemini")


def _fake_primary(base_url, api_key, model):
    return SimpleNamespace(key=f"openai:{model}", kind="openai")

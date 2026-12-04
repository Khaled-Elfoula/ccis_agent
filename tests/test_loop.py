"""Tests for the agent loop: tool calls, budget, repeat guard and the provider chain."""

import json

import pytest

import agent.loop as loop_module
from agent.llm import ModelReply, ProviderError, ToolCall
from agent.loop import FRIENDLY_ERROR, Agent

PROMPT = "test prompt {today} {term_context}"


def text_response(text: str) -> ModelReply:
    """A model reply that answers without calling a tool."""
    return ModelReply(text=text)


def tool_response(query: str = "شروط القبول") -> ModelReply:
    """A model reply that asks for one search_kb call."""
    return ModelReply(tool_calls=[ToolCall("call-1", "search_kb", {"query": query})])


def rate_limited() -> ProviderError:
    """The error a provider raises when the model is out of quota."""
    return ProviderError("rate limit", status=429)


class FakeProvider:
    """Replays scripted replies and records what it was asked."""

    def __init__(self, responses, key: str = "fake:test-model") -> None:
        self.key = key
        self.responses = list(responses)
        self.requests: list[dict] = []

    def complete(self, system, messages, tools=None, timeout=None) -> ModelReply:
        self.requests.append({"system": system, "messages": list(messages), "tools": tools})
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def build(providers, max_tool_calls: int = 4) -> Agent:
    """An Agent over the given providers, with a prompt that has both placeholders."""
    return Agent(
        providers=providers,
        system_prompt=PROMPT,
        max_tool_calls=max_tool_calls,
        history_messages=10,
    )


def make_agent(responses, max_tool_calls: int = 4) -> tuple[Agent, FakeProvider]:
    """Build an Agent wired to one scripted provider."""
    provider = FakeProvider(responses)
    return build([provider], max_tool_calls), provider


@pytest.fixture(autouse=True)
def fixed_term_context(monkeypatch):
    """Keep the loop offline: the term context is a fixed string here."""
    monkeypatch.setattr(loop_module.terms, "context_line", lambda day: "term context")


@pytest.fixture()
def no_pause(monkeypatch):
    """Skip the pauses between providers and passes."""
    monkeypatch.setattr(loop_module.time, "sleep", lambda _: None)


@pytest.fixture()
def recorded_tools(monkeypatch):
    """Replace tool execution with a recorder."""
    calls: list[tuple[str, dict]] = []

    def fake_execute(name: str, arguments: dict):
        calls.append((name, arguments))
        return [{"text": "شروط القبول", "source_url": "https://ccis.ksu.edu.sa/ar/masters"}]

    monkeypatch.setattr(loop_module, "execute_tool", fake_execute)
    return calls


def test_answers_without_tools():
    agent, provider = make_agent([text_response("مرحباً")])
    assert agent.reply(1, "hi") == "مرحباً"
    assert len(provider.requests) == 1


def test_runs_a_tool_then_answers(recorded_tools):
    agent, provider = make_agent([tool_response("القبول"), text_response("الجواب")])
    assert agent.reply(1, "ما شروط القبول؟") == "الجواب"
    assert recorded_tools == [("search_kb", {"query": "القبول"})]
    assert len(provider.requests) == 2
    sent_back = provider.requests[1]["messages"][-1]
    assert sent_back["role"] == "tool"
    assert json.loads(sent_back["content"])[0]["source_url"]


def test_stops_after_the_tool_budget(recorded_tools):
    agent, provider = make_agent(
        [tool_response(f"سؤال {index}") for index in range(4)] + [text_response("توقف")]
    )
    assert agent.reply(1, "سؤال") == "توقف"
    assert len(recorded_tools) == 4
    assert len(provider.requests) == 5
    assert provider.requests[-1]["tools"] is None


def test_ignores_a_repeated_call(recorded_tools):
    agent, provider = make_agent([tool_response(), tool_response(), text_response("جواب")])
    assert agent.reply(1, "سؤال") == "جواب"
    assert len(recorded_tools) == 1
    assert len(provider.requests) == 3


def test_retries_once_on_rate_limit(no_pause):
    agent, provider = make_agent([rate_limited(), text_response("تم")])
    assert agent.reply(1, "hi") == "تم"
    assert len(provider.requests) == 2


def test_friendly_message_when_the_model_keeps_failing(no_pause):
    agent, provider = make_agent([rate_limited(), rate_limited()])
    assert agent.reply(1, "hi") == FRIENDLY_ERROR
    assert len(provider.requests) == 2


def test_a_rate_limited_model_cools_down_before_it_is_tried_again(no_pause):
    main = FakeProvider([rate_limited()], "main:model")
    backup = FakeProvider([text_response("تم"), text_response("مرة أخرى")], "backup:model")
    agent = build([main, backup])

    assert agent.reply(1, "hi") == "تم"
    assert agent.reply(2, "hi") == "مرة أخرى"
    assert len(main.requests) == 1
    assert len(backup.requests) == 2


def test_a_missing_model_is_dropped_for_the_process(no_pause):
    gone = ProviderError("model not found", status=404)
    main = FakeProvider([gone], "main:model")
    backup = FakeProvider([text_response("تم"), text_response("مرة أخرى")], "backup:model")
    agent = build([main, backup])

    assert agent.reply(1, "hi") == "تم"
    assert agent.reply(2, "hi") == "مرة أخرى"
    assert len(main.requests) == 1



def test_a_400_on_one_model_moves_to_the_next(no_pause):
    """A model name the API rejects with 400 is skipped, not dropped for the process."""
    rejected = ProviderError("gemini:bad-name: HTTP 400", status=400)
    bad = FakeProvider([rejected, rejected], "gemini:bad-name")
    good = FakeProvider([text_response("تم"), text_response("مرة أخرى")], "gemini:good")
    agent = build([bad, good])

    assert agent.reply(1, "hi") == "تم"
    assert agent.last_model[1] == "gemini:good"
    assert agent.reply(2, "hi") == "مرة أخرى"
    assert len(bad.requests) == 2

def test_reset_clears_the_history(recorded_tools):
    agent, provider = make_agent([text_response("أولاً"), text_response("ثانياً")])
    agent.reply(7, "hi")
    agent.reset(7)
    agent.reply(7, "hi")
    assert len(provider.requests[1]["messages"]) == 1


def test_uses_the_fallback_model_after_the_main_one_fails(no_pause):
    main = FakeProvider([rate_limited()], "main:model")
    backup = FakeProvider([text_response("تم")], "backup:model")
    agent = build([main, backup])

    assert agent.reply(1, "hi") == "تم"
    assert len(main.requests) == 1
    assert len(backup.requests) == 1
    assert agent.last_model[1] == "backup:model"


def test_walks_the_provider_chain_in_order(no_pause):
    """The providers are tried one by one, in the configured order, until one answers."""
    providers = [
        FakeProvider([rate_limited()], "main:model"),
        FakeProvider([rate_limited()], "first:model"),
        FakeProvider([rate_limited()], "second:model"),
        FakeProvider([text_response("تم")], "third:model"),
    ]
    agent = build(providers)

    assert agent.reply(1, "hi") == "تم"
    assert [len(provider.requests) for provider in providers] == [1, 1, 1, 1]
    assert agent.last_model[1] == "third:model"


def test_the_chain_is_retried_once_before_giving_up(no_pause):
    """Two passes over the chain: every provider is tried once, then once more."""
    providers = [
        FakeProvider([rate_limited(), text_response("تم")], "main:model"),
        FakeProvider([rate_limited(), rate_limited()], "backup:model"),
    ]
    agent = build(providers)

    assert agent.reply(1, "hi") == "تم"
    assert len(providers[0].requests) == 2
    assert len(providers[1].requests) == 1


def test_friendly_message_when_every_provider_fails(no_pause):
    providers = [
        FakeProvider([rate_limited(), rate_limited()], "main:model"),
        FakeProvider([rate_limited(), rate_limited()], "backup:model"),
    ]
    agent = build(providers)

    assert agent.reply(1, "hi") == FRIENDLY_ERROR
    assert [len(provider.requests) for provider in providers] == [2, 2]


def test_the_chain_is_built_from_the_config_by_default(monkeypatch):
    provider = FakeProvider([text_response("تم")])
    monkeypatch.setattr(loop_module, "build_providers", lambda: [provider])
    agent = Agent(system_prompt=PROMPT, history_messages=10)

    assert agent.reply(1, "hi") == "تم"
    assert agent.providers == [provider]


def test_a_working_main_model_never_reaches_the_chain():
    main = FakeProvider([text_response("تم")], "main:model")
    backup = FakeProvider([], "backup:model")
    agent = build([main, backup])

    assert agent.reply(1, "hi") == "تم"
    assert len(main.requests) == 1
    assert backup.requests == []


def test_english_message_asks_for_an_english_reply():
    agent, provider = make_agent([text_response("The college offers several programs.")])
    agent.reply(1, "What programs does the college offer?")
    instruction = provider.requests[0]["system"]
    assert "written in English" in instruction
    assert "test prompt" in instruction
    assert "term context" in instruction


def test_arabic_message_asks_for_an_arabic_reply():
    agent, provider = make_agent([text_response("تقدم الكلية عدة برامج.")])
    agent.reply(1, "ما هي برامج الكلية؟")
    instruction = provider.requests[0]["system"]
    assert "written in Arabic" in instruction


def test_the_language_rule_reaches_the_closing_answer(recorded_tools):
    agent, provider = make_agent(
        [tool_response(f"سؤال {index}") for index in range(4)] + [text_response("توقف")]
    )
    agent.reply(1, "What are the transfer conditions?")
    instruction = provider.requests[-1]["system"]
    assert "written in English" in instruction


def test_a_reply_in_another_script_moves_to_the_next_provider(no_pause):
    main = FakeProvider([text_response("回答")], "main:model")
    backup = FakeProvider([text_response("The answer.")], "backup:model")
    agent = build([main, backup])

    assert agent.reply(1, "hi") == "The answer."
    assert len(main.requests) == 1
    assert len(backup.requests) == 1


def test_an_ambiguous_lookup_is_listed_in_full(recorded_tools, monkeypatch):
    """The loop keeps an ambiguous result and lets the answer guard list every name."""
    matches = [
        {"name": "محمد عبدالله السالم", "department": "CS", "rank": "أستاذ"},
        {"name": "محمد سعد السالم", "department": "IT", "rank": "أستاذ مساعد"},
    ]

    def fake_execute(name: str, arguments: dict):
        return {"matches": matches, "match_count": 2, "ambiguous": True, "layer": "exact"}

    monkeypatch.setattr(loop_module, "execute_tool", fake_execute)
    call = ToolCall("call-1", "find_contact", {"person_or_role": "محمد السالم"})
    agent, _ = make_agent(
        [ModelReply(tool_calls=[call]), text_response("محمد السالم أستاذ في الكلية.")]
    )

    answer = agent.reply(1, "من هو محمد السالم؟")
    assert "يوجد 2 أشخاص مطابقون" in answer
    assert "محمد عبدالله السالم" in answer
    assert "محمد سعد السالم" in answer


def test_an_email_no_tool_returned_is_not_repeated(recorded_tools, monkeypatch):
    def fake_execute(name: str, arguments: dict):
        return {"email": "salahmadi@ksu.edu.sa", "name": "سعد الأحمدي"}

    monkeypatch.setattr(loop_module, "execute_tool", fake_execute)
    call = ToolCall("call-1", "find_contact", {"person_or_role": "سعد"})
    agent, _ = make_agent(
        [ModelReply(tool_calls=[call]), text_response("بريده other@example.com.")]
    )

    assert "other@example.com" not in agent.reply(1, "بريد سعد؟")


def test_too_long_a_message_is_shortened_without_a_model_call():
    agent, provider = make_agent([])
    answer = agent.reply(1, "ا" * 1001)
    assert answer == loop_module.SHORTEN["ar"]
    assert provider.requests == []

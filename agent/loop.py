"""The agent loop: one user message in, one answer out, tool calls in between."""

import json
import logging
import re
import time
from dataclasses import dataclass, field

import config
from agent import clock, terms
from agent.answer import (
    clean_answer,
    collect_emails,
    collect_urls,
    guard_ambiguity,
    guard_emails,
)
from agent.arabic import detect_language
from agent.llm import ProviderError, build_providers
from agent.llm.specs import TOOL_SPECS
from agent.llm.types import (
    assistant_message,
    error_class,
    tool_call_turn,
    tool_result_turn,
    user_message,
)
from agent.prompts import load_prompt_template, render_prompt
from agent.tools import execute_tool

logger = logging.getLogger(__name__)

FRIENDLY_ERROR = (
    "Sorry, something went wrong on my side just now. Please try again in a moment.\n"
    "عذراً، حدث خطأ مؤقت. حاول مرة أخرى بعد قليل."
)
SHORTEN = {
    "ar": "رسالتك طويلة جداً. اختصرها إلى 1000 حرف أو أقل وسأجيبك.",
    "en": "That message is too long. Please shorten it to 1000 characters or fewer and I will answer.",
}
MAX_INPUT_CHARS = 1000
BUDGET_SECONDS = 75.0
CALL_TIMEOUT = 15.0
MODEL_PAUSE = 1.0
EXTRA_PASS_DELAY = 3.0
COOLDOWN_SECONDS = 60.0
SIGNATURE_COOLDOWN_SECONDS = 600.0
# With less budget than this left, the next attempt goes to another provider.
JUMP_SECONDS = 25.0
COOLDOWN_STATUS = {400, 429, 503, 504}
DROP_STATUS = {404}
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
FINAL_NUDGE = (
    "You have reached the tool-call limit for this message. Answer now with what you "
    "already have, or hand off if you still cannot answer."
)
LANGUAGE_NAMES = {"ar": "Arabic", "en": "English"}
LANGUAGE_RULE = (
    "The user's latest message is written in {name}. Write your whole reply in {name} — "
    "the greeting, the body, any list and the closing. Do not switch to another language "
    "because the tool results or the sources are in one."
)


@dataclass
class TurnResult:
    """One finished turn: the text, the model that produced it and any ambiguous lookups."""

    text: str
    model: str | None = None
    ambiguous: list[dict] = field(default_factory=list)


def sanitize_input(text: str) -> str:
    """Drop control characters and surrounding whitespace from the user's message."""
    return CONTROL.sub("", text or "").strip()


def has_foreign_script(text: str) -> bool:
    """True when the reply contains letters from a script other than Arabic or Latin."""
    for char in text or "":
        if not char.isalpha():
            continue
        if char.isascii():
            continue
        code = ord(char)
        if 0x0600 <= code <= 0x06FF or 0x0750 <= code <= 0x077F:
            continue
        if 0xFB50 <= code <= 0xFDFF or 0xFE70 <= code <= 0xFEFF:
            continue
        return True
    return False


def next_index(pending: list, failed_kind: str | None, remaining: float) -> int:
    """Which pending provider to try next.

    Normally the head of the chain. With less than JUMP_SECONDS of the budget left,
    the first model of another provider than the one that just failed, so the gateway
    always gets a real try instead of being cut off by the budget.
    """
    if failed_kind is None or remaining >= JUMP_SECONDS:
        return 0
    for index, provider in enumerate(pending):
        if getattr(provider, "kind", "") != failed_kind:
            return index
    return 0


def next_name(pending: list, failed_kind: str | None, deadline: float) -> str:
    """The model the next attempt will use, for the log line."""
    if not pending:
        return "none"
    remaining = deadline - time.monotonic()
    return pending[next_index(pending, failed_kind, remaining)].key


class Agent:
    """Runs one turn per chat and keeps short in-memory history."""

    def __init__(
        self,
        providers: list | None = None,
        system_prompt: str | None = None,
        template: str | None = None,
        max_tool_calls: int | None = None,
        history_messages: int | None = None,
        today=None,
    ) -> None:
        self.providers = providers if providers is not None else build_providers()
        self.template = system_prompt or template or load_prompt_template()
        self.max_tool_calls = config.MAX_TOOL_CALLS if max_tool_calls is None else max_tool_calls
        self.history_messages = (
            config.HISTORY_MESSAGES if history_messages is None else history_messages
        )
        self._today = today or clock.today
        self._history: dict[int, list[dict]] = {}
        self.last_tools: dict[int, list[str]] = {}
        self.last_model: dict[int, str | None] = {}
        self._cooldown: dict[str, float] = {}
        self._dropped: set[str] = set()

    def reset(self, chat_id: int) -> None:
        """Forget the conversation with one chat."""
        self._history.pop(chat_id, None)
        self.last_tools.pop(chat_id, None)
        self.last_model.pop(chat_id, None)

    def reply(self, chat_id: int, text: str) -> str:
        """Answer one user message, walking the model chain until one turn succeeds."""
        text = sanitize_input(text)
        if not text:
            return ""
        language = detect_language(text)
        if len(text) > MAX_INPUT_CHARS:
            return SHORTEN[language]

        history = self._history.setdefault(chat_id, [])
        messages = [*history, user_message(text)]
        tools: list[str] = []
        allowed_urls = collect_urls(text)
        allowed_emails: set[str] = set()
        system = _system_prompt(self.template, self._today(), language)
        result = self._run(messages, system, language, tools, allowed_urls, allowed_emails)

        answer = guard_ambiguity(result.text, result.ambiguous, language)
        answer = guard_emails(answer, allowed_emails, language)
        answer = clean_answer(answer, allowed_urls)
        self.last_tools[chat_id] = tools
        self.last_model[chat_id] = result.model
        if result.model:
            logger.info("reply served by %s", result.model)
        history.extend([user_message(text), assistant_message(answer)])
        del history[: max(0, len(history) - self.history_messages)]
        return answer

    def _run(
        self,
        messages: list[dict],
        system: str,
        language: str,
        tools: list[str],
        allowed_urls: set[str],
        allowed_emails: set[str],
    ) -> TurnResult:
        """Walk the provider chain once, then once more if the budget allows."""
        deadline = time.monotonic() + BUDGET_SECONDS
        chain = self._available()
        for attempt_pass in range(2):
            pending = list(chain)
            failed_kind: str | None = None
            while pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                provider = pending.pop(next_index(pending, failed_kind, remaining))
                if provider.key in self._dropped:
                    continue
                try:
                    return self._attempt(
                        provider,
                        messages,
                        system,
                        language,
                        tools,
                        allowed_urls,
                        allowed_emails,
                        deadline,
                    )
                except ProviderError as exc:
                    self._record_failure(provider, exc)
                    failed_kind = getattr(provider, "kind", "")
                    logger.warning(
                        "model %s failed: status=%s class=%s next=%s",
                        provider.key,
                        exc.status,
                        error_class(exc),
                        next_name(pending, failed_kind, deadline),
                    )
                if time.monotonic() < deadline:
                    time.sleep(MODEL_PAUSE)
            if attempt_pass == 0 and deadline - time.monotonic() > EXTRA_PASS_DELAY:
                time.sleep(EXTRA_PASS_DELAY)
                continue
            break
        return TurnResult(FRIENDLY_ERROR)

    def _attempt(
        self,
        provider,
        messages: list[dict],
        system: str,
        language: str,
        tools: list[str],
        allowed_urls: set[str],
        allowed_emails: set[str],
        deadline: float,
    ) -> TurnResult:
        """Run one fresh tool loop on one provider; raise ProviderError to move on.

        The turn starts from the model-neutral messages only, so nothing another
        provider produced is carried over.
        """
        turn = [dict(message) for message in messages]
        seen: set[str] = set()
        calls = 0
        ambiguous: list[dict] = []
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderError(f"{provider.key}: time budget exhausted")
            specs = TOOL_SPECS if calls < self.max_tool_calls else None
            reply = provider.complete(
                system, turn, specs, timeout=min(CALL_TIMEOUT, remaining)
            )
            if reply.tool_calls:
                turn.append(tool_call_turn(reply))
                executed = 0
                for call in reply.tool_calls:
                    key = f"{call.name}:{json.dumps(call.arguments, sort_keys=True, default=str)}"
                    if key in seen or calls >= self.max_tool_calls:
                        result: object = {
                            "error": "repeated call ignored"
                            if key in seen
                            else "tool-call limit reached"
                        }
                    else:
                        seen.add(key)
                        calls += 1
                        executed += 1
                        tools.append(call.name)
                        result = execute_tool(call.name, call.arguments)
                        allowed_urls.update(collect_urls(result))
                        allowed_emails.update(collect_emails(result))
                        if isinstance(result, dict) and result.get("ambiguous"):
                            ambiguous.append(result)
                    turn.append(tool_result_turn(call, result))
                if calls >= self.max_tool_calls or executed == 0:
                    return self._final_answer(
                        provider, turn, system, language, deadline, ambiguous
                    )
                continue

            text = (reply.text or "").strip()
            if not text:
                raise ProviderError(f"{provider.key}: empty response")
            if has_foreign_script(text):
                raise ProviderError(f"{provider.key}: reply is in an unsupported script")
            return TurnResult(text, provider.key, ambiguous)

    def _final_answer(
        self,
        provider,
        turn: list[dict],
        system: str,
        language: str,
        deadline: float,
        ambiguous: list[dict],
    ) -> TurnResult:
        """Ask for a closing answer without tools once the budget is spent."""
        turn.append(user_message(FINAL_NUDGE))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProviderError(f"{provider.key}: time budget exhausted")
        reply = provider.complete(system, turn, None, timeout=min(CALL_TIMEOUT, remaining))
        text = (reply.text or "").strip()
        if not text:
            raise ProviderError(f"{provider.key}: empty response")
        if has_foreign_script(text):
            raise ProviderError(f"{provider.key}: reply is in an unsupported script")
        return TurnResult(text, provider.key, ambiguous)

    def _available(self) -> list:
        """The chain without the dropped models: the cooling ones are skipped first,
        but still tried in chain order when every model is cooling."""
        now = time.monotonic()
        live = [provider for provider in self.providers if provider.key not in self._dropped]
        ready = [
            provider
            for provider in live
            if self._cooldown.get(provider.key, 0.0) <= now
        ]
        return ready or live

    def _record_failure(self, provider, exc: ProviderError) -> None:
        """Drop a missing model for the process; cool a failing one before the next message.

        A 400 that mentions thought_signature cools the model for ten minutes, because
        every call after a function call would fail the same way.
        """
        if exc.status in DROP_STATUS:
            self._dropped.add(provider.key)
            return
        if exc.status in COOLDOWN_STATUS:
            seconds = COOLDOWN_SECONDS
            if exc.status == 400 and "thought_signature" in str(exc).lower():
                seconds = SIGNATURE_COOLDOWN_SECONDS
            self._cooldown[provider.key] = time.monotonic() + seconds


def _system_prompt(template: str, day, language: str) -> str:
    """Render the prompt for this turn and add the per-message language rule."""
    context = terms.context_line(day)
    rendered = render_prompt(template, day, context)
    name = LANGUAGE_NAMES.get(language, LANGUAGE_NAMES["en"])
    return f"{rendered}\n\n{LANGUAGE_RULE.format(name=name)}"

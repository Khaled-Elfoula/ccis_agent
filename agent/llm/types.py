"""Provider-neutral request and reply types.

Tool definitions and conversation messages are written once in this shape and each
provider converts them to its own wire format. A provider that needs its own reply
content back (Gemini's thought signatures) attaches it as ``raw`` together with the
key of the provider that produced it, so it is only ever replayed to that provider.
"""

import json
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ToolSpec:
    """One tool, as a JSON Schema declaration any provider can convert."""

    name: str
    description: str
    parameters: dict


@dataclass
class ToolCall:
    """A tool the model asked for, already decoded to a dict of arguments."""

    id: str
    name: str
    arguments: dict


@dataclass
class ModelReply:
    """What one model call produced: text, tool calls, or both.

    ``raw`` is the provider's own response content, kept byte for byte so the same
    provider can send it back unchanged on the next call of the same attempt.
    ``raw_owner`` is the provider key that produced it; another provider never sees it.
    """

    text: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw: object | None = None
    raw_owner: str | None = None


class ProviderError(Exception):
    """One model call failed; the status is the HTTP code when there was one."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def user_message(text: str) -> dict:
    """A neutral user turn."""
    return {"role": "user", "content": text}


def assistant_message(text: str) -> dict:
    """A neutral assistant turn."""
    return {"role": "assistant", "content": text}


def tool_call_turn(reply: ModelReply) -> dict:
    """The assistant turn for a reply that asked for tools.

    The neutral calls are kept for the record; ``raw`` rides along for the provider
    that produced it and is ignored by every other provider.
    """
    return {
        "role": "assistant",
        "tool_calls": list(reply.tool_calls),
        "raw": reply.raw,
        "raw_owner": reply.raw_owner,
    }


def tool_result_turn(call: ToolCall, result: object) -> dict:
    """The tool turn that answers one call."""
    return {
        "role": "tool",
        "tool_call_id": call.id,
        "name": call.name,
        "content": json.dumps(result, ensure_ascii=False, default=str),
    }


def raw_content(message: dict, owner: str) -> object | None:
    """The original content of this turn, but only when this provider produced it."""
    raw = message.get("raw")
    if raw is not None and message.get("raw_owner") == owner:
        return raw
    return None


def error_class(exc: ProviderError) -> str:
    """A short, text-free class for a failed call, for the log line."""
    text = str(exc).lower()
    if "thought_signature" in text:
        return "thought_signature"
    status = exc.status
    if status in (401, 403):
        return "auth"
    if status == 404:
        return "not_found"
    if status == 400:
        return "invalid_argument"
    if status == 429:
        return "rate_limit"
    if status == 503:
        return "unavailable"
    if status == 504:
        return "timeout"
    if status is not None and status >= 500:
        return "server_error"
    if status is not None:
        return f"http_{status}"
    if "budget" in text:
        return "budget"
    if "network" in text:
        return "network"
    if "empty response" in text:
        return "empty"
    if "unsupported script" in text:
        return "script"
    return "provider_error"

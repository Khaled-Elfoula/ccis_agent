"""Provider-neutral request and reply types.

Tool definitions and conversation messages are written once in this shape and each
provider converts them to its own wire format.
"""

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
    """What one model call produced: text, tool calls, or both."""

    text: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)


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

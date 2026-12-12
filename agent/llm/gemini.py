"""The Gemini provider, using the google-genai SDK and function calling.

A Gemini 3-family model needs the thought signature of every function-call part it
produced sent back unchanged on the next call. The provider therefore returns the
model's original response content as ``ModelReply.raw`` and ``to_contents`` appends
that exact object again instead of rebuilding the parts.
"""

import json
import logging

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

import config
from agent.llm.types import ModelReply, ProviderError, ToolCall, ToolSpec, raw_content

logger = logging.getLogger(__name__)


def to_contents(messages: list[dict], owner: str | None = None) -> list[types.Content]:
    """Convert the neutral conversation to Gemini contents.

    An assistant turn that carries the original content of this provider is appended
    exactly as the model returned it, signatures included. Every other turn is built
    from the neutral text and tool calls, and consecutive tool results become one
    user turn with all the function responses in their original order.
    """
    contents: list[types.Content] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        role = message.get("role")
        if role == "tool":
            parts: list[types.Part] = []
            while index < len(messages) and messages[index].get("role") == "tool":
                parts.append(_function_response_part(messages[index]))
                index += 1
            contents.append(types.Content(role="user", parts=parts))
            continue
        if role == "assistant" and message.get("tool_calls"):
            original = raw_content(message, owner) if owner else None
            contents.append(original if original is not None else _tool_content(message))
        elif role == "assistant":
            contents.append(
                types.Content(role="model", parts=[types.Part(text=message.get("content") or "")])
            )
        else:
            contents.append(
                types.Content(role="user", parts=[types.Part(text=message.get("content") or "")])
            )
        index += 1
    return contents


def _function_response_part(message: dict) -> types.Part:
    """One tool turn as a function response part."""
    try:
        result = json.loads(message.get("content") or "{}")
    except ValueError:
        result = message.get("content")
    return types.Part.from_function_response(
        name=message.get("name") or "tool", response={"result": result}
    )


def _tool_content(message: dict) -> types.Content:
    """A model turn rebuilt from neutral tool calls, for a provider that is not the one
    that produced the original content. It carries no signature."""
    return types.Content(
        role="model",
        parts=[
            types.Part(function_call=types.FunctionCall(name=call.name, args=call.arguments))
            for call in message["tool_calls"]
        ],
    )


def to_gemini_tools(tools: list[ToolSpec]) -> list[types.Tool]:
    """Convert the neutral tool specs to Gemini function declarations."""
    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name=tool.name,
                    description=tool.description,
                    parameters_json_schema=tool.parameters,
                )
                for tool in tools
            ]
        )
    ]


class GeminiProvider:
    """Calls one Gemini model through the SDK."""

    kind = "gemini"

    def __init__(
        self,
        model: str,
        api_key: str | None = None,
        client: genai.Client | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.model = model
        self._client = client or genai.Client(
            api_key=api_key or config.GEMINI_API_KEY,
            http_options=types.HttpOptions(timeout=int(timeout * 1000)),
        )

    @property
    def key(self) -> str:
        """A stable name for the fallback chain's cooldown and drop bookkeeping."""
        return f"{self.kind}:{self.model}"

    def complete(
        self,
        system: str,
        messages: list[dict],
        tools: list[ToolSpec] | None = None,
        timeout: float | None = None,
    ) -> ModelReply:
        """One generate_content call, decoded into a neutral reply."""
        generation_config = types.GenerateContentConfig(
            system_instruction=system,
            temperature=0.3,
            tools=to_gemini_tools(tools) if tools else None,
        )
        try:
            response = self._client.models.generate_content(
                model=self.model,
                contents=to_contents(messages, self.key),
                config=generation_config,
            )
        except genai_errors.APIError as exc:
            raise ProviderError(f"{self.key}: {exc}", getattr(exc, "code", None)) from exc
        except Exception as exc:  # network errors and SDK quirks
            raise ProviderError(f"{self.key}: {exc}") from exc

        text = _text(response)
        calls = [
            ToolCall(
                id=f"{call.name}-{index}",
                name=call.name,
                arguments=dict(call.args or {}),
            )
            for index, call in enumerate(response.function_calls or [])
            if call.name
        ]
        if not text and not calls:
            raise ProviderError(f"{self.key}: empty response")
        return ModelReply(
            text=text or None,
            tool_calls=calls,
            raw=_content(response),
            raw_owner=self.key,
        )


def _content(response) -> object | None:
    """The model's original response content, kept for the next call of this attempt."""
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return None
    return getattr(candidates[0], "content", None)


def _text(response) -> str:
    """Read the text of a model response, tolerating responses without text."""
    try:
        return (response.text or "").strip()
    except (ValueError, AttributeError):
        return ""

"""The Gemini provider, using the google-genai SDK and function calling."""

import json
import logging

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

import config
from agent.llm.types import ModelReply, ProviderError, ToolCall, ToolSpec

logger = logging.getLogger(__name__)


def to_contents(messages: list[dict]) -> list[types.Content]:
    """Convert the neutral conversation to Gemini contents."""
    contents: list[types.Content] = []
    for message in messages:
        role = message.get("role")
        if role == "tool":
            try:
                result = json.loads(message.get("content") or "{}")
            except ValueError:
                result = message.get("content")
            contents.append(
                types.Content(
                    role="user",
                    parts=[
                        types.Part.from_function_response(
                            name=message.get("name") or "tool", response={"result": result}
                        )
                    ],
                )
            )
        elif role == "assistant" and message.get("tool_calls"):
            contents.append(
                types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            function_call=types.FunctionCall(
                                name=call.name, args=call.arguments
                            )
                        )
                        for call in message["tool_calls"]
                    ],
                )
            )
        elif role == "assistant":
            contents.append(
                types.Content(role="model", parts=[types.Part(text=message.get("content") or "")])
            )
        else:
            contents.append(
                types.Content(role="user", parts=[types.Part(text=message.get("content") or "")])
            )
    return contents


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
        timeout: float = 20.0,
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
                contents=to_contents(messages),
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
        return ModelReply(text=text or None, tool_calls=calls)


def _text(response) -> str:
    """Read the text of a model response, tolerating responses without text."""
    try:
        return (response.text or "").strip()
    except (ValueError, AttributeError):
        return ""

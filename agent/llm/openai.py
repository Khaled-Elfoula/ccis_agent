"""An OpenAI-compatible chat-completions provider (any gateway that speaks the format)."""

import json
import logging
import re

import httpx

from agent.llm.types import ModelReply, ProviderError, ToolCall, ToolSpec

logger = logging.getLogger(__name__)

REASONING = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.IGNORECASE | re.DOTALL)


def strip_reasoning(text: str) -> str:
    """Remove the  thinking...</think> block some reasoning models put in the content."""
    return REASONING.sub("", text or "").strip()


def to_wire_messages(system: str, messages: list[dict]) -> list[dict]:
    """Convert the neutral conversation to chat-completions messages."""
    wire: list[dict] = [{"role": "system", "content": system}]
    for message in messages:
        role = message.get("role")
        if role == "tool":
            wire.append(
                {
                    "role": "tool",
                    "tool_call_id": message.get("tool_call_id") or message.get("name") or "tool",
                    "content": message.get("content") or "",
                }
            )
        elif role == "assistant" and message.get("tool_calls"):
            wire.append(
                {
                    "role": "assistant",
                    "content": message.get("content"),
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                "arguments": json.dumps(call.arguments, ensure_ascii=False),
                            },
                        }
                        for call in message["tool_calls"]
                    ],
                }
            )
        else:
            wire.append({"role": role or "user", "content": message.get("content") or ""})
    return wire


class OpenAICompatibleProvider:
    """Calls POST {base_url}/chat/completions with Bearer auth and function tools."""

    kind = "openai"

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        client: httpx.Client | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self._client = client or httpx.Client()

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
        """One chat-completions call, decoded into a neutral reply."""
        payload: dict = {
            "model": self.model,
            "messages": to_wire_messages(system, messages),
            "temperature": 0.3,
        }
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
                for tool in tools
            ]
            payload["tool_choice"] = "auto"
        try:
            response = self._client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=payload,
                timeout=timeout or self.timeout,
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"{self.key}: network error: {exc}") from exc
        except Exception as exc:  # a transport that raises its own error type
            raise ProviderError(f"{self.key}: request failed: {exc}") from exc

        if response.status_code >= 400:
            raise ProviderError(f"{self.key}: HTTP {response.status_code}", response.status_code)
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(f"{self.key}: response is not JSON") from exc
        choices = data.get("choices") or []
        if not choices:
            raise ProviderError(f"{self.key}: response has no choices")
        message = choices[0].get("message") or {}
        text = strip_reasoning(message.get("content") or "")
        calls = [self._tool_call(item) for item in message.get("tool_calls") or []]
        if not text and not calls:
            raise ProviderError(f"{self.key}: empty response")
        return ModelReply(text=text or None, tool_calls=calls)

    def _tool_call(self, item: dict) -> ToolCall:
        """Decode one wire tool call, refusing a malformed one."""
        function = item.get("function") or {}
        name = function.get("name")
        raw = function.get("arguments")
        if isinstance(raw, dict):
            arguments = raw
        else:
            try:
                arguments = json.loads(raw or "{}")
            except (TypeError, ValueError) as exc:
                raise ProviderError(f"{self.key}: malformed tool arguments") from exc
        if not name or not isinstance(arguments, dict):
            raise ProviderError(f"{self.key}: malformed tool call")
        return ToolCall(id=str(item.get("id") or name), name=name, arguments=arguments)

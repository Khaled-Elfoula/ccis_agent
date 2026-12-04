"""The model provider chain: one primary gateway, then the Gemini fallbacks."""

import logging

import config
from agent.llm.gemini import GeminiProvider
from agent.llm.openai import OpenAICompatibleProvider
from agent.llm.types import ModelReply, ProviderError, ToolCall, ToolSpec

logger = logging.getLogger(__name__)

__all__ = [
    "GeminiProvider",
    "ModelReply",
    "OpenAICompatibleProvider",
    "ProviderError",
    "ToolCall",
    "ToolSpec",
    "build_providers",
]


def build_providers() -> list:
    """The configured chain: the primary gateway first when it has a key, then Gemini.

    A provider that cannot be constructed (a missing or rejected key at client setup)
    is left out instead of stopping the process. When PRIMARY_PROVIDER_LAST is set,
    the primary goes after the Gemini models: that is the setting to use if the
    gateway turns out not to support tool calls.
    """
    primary = None
    if config.PRIMARY_PROVIDER_API_KEY:
        try:
            primary = OpenAICompatibleProvider(
                base_url=config.PRIMARY_PROVIDER_BASE_URL,
                api_key=config.PRIMARY_PROVIDER_API_KEY,
                model=config.PRIMARY_PROVIDER_MODEL,
            )
        except Exception as exc:  # never echo the key
            logger.warning("primary provider could not be configured: %s", type(exc).__name__)

    providers: list = []
    for model in config.MODELS:
        try:
            providers.append(GeminiProvider(model=model, api_key=config.GEMINI_API_KEY))
        except Exception as exc:
            logger.warning("gemini model %s could not be configured: %s", model, type(exc).__name__)

    if primary is not None:
        if config.PRIMARY_PROVIDER_LAST:
            providers.append(primary)
        else:
            providers.insert(0, primary)
    return providers

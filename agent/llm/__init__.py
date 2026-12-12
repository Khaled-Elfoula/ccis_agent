"""The model provider chain: the Gemini models first, the gateway last."""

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
    """The configured chain, in order: one provider per CHAIN entry that has a key.

    A provider that cannot be constructed (a rejected key at client setup) is left out
    instead of stopping the process. The final order is logged once, with the provider
    and model IDs only.
    """
    providers: list = []
    for kind, model in config.CHAIN:
        if kind == "gemini":
            if not config.GEMINI_API_KEY:
                logger.warning("dropping %s:%s: GEMINI_API_KEY is not set", kind, model)
                continue
            try:
                providers.append(
                    GeminiProvider(model=model, api_key=config.GEMINI_API_KEY)
                )
            except Exception as exc:  # never echo the key
                logger.warning(
                    "gemini model %s could not be configured: %s", model, type(exc).__name__
                )
        elif kind == "openai":
            if not config.PRIMARY_PROVIDER_API_KEY:
                logger.warning(
                    "dropping %s:%s: PRIMARY_PROVIDER_API_KEY is not set", kind, model
                )
                continue
            try:
                providers.append(
                    OpenAICompatibleProvider(
                        base_url=config.PRIMARY_PROVIDER_BASE_URL,
                        api_key=config.PRIMARY_PROVIDER_API_KEY,
                        model=model,
                    )
                )
            except Exception as exc:  # never echo the key
                logger.warning(
                    "gateway model %s could not be configured: %s", model, type(exc).__name__
                )
        else:
            logger.warning("dropping chain entry %s:%s: unknown provider", kind, model)

    logger.info(
        "model chain: %s", " -> ".join(provider.key for provider in providers) or "empty"
    )
    return providers

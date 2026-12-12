"""Settings read from .env, with defaults for everything except the secrets."""

import logging
import os
import re
from pathlib import Path

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")


def _int(name: str, default: int) -> int:
    """Read an int setting, falling back to the default when unset or invalid."""
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
PRIMARY_PROVIDER_BASE_URL = os.getenv(
    "PRIMARY_PROVIDER_BASE_URL", "https://ai-gateway.seai-x.com/inference/v1"
)
PRIMARY_PROVIDER_MODEL = os.getenv("PRIMARY_PROVIDER_MODEL", "DeepSeek-V4.1-Flash")
# Optional: without it the gateway is not part of the chain.
PRIMARY_PROVIDER_API_KEY = os.getenv("PRIMARY_PROVIDER_API_KEY", "")

# Only real API IDs belong here: a display name such as "Gemini 4 Hydrogen" is
# rejected by the API with a 400, so it would cost every turn a failed call.
MAIN_MODEL = "gemini-3.1-flash-lite"

# The chain in the order the models are tried: the Gemini models first, the
# OpenAI-compatible gateway last, so it only answers when Gemini cannot.
DEFAULT_CHAIN = (
    ("gemini", MAIN_MODEL),
    ("gemini", "gemini-4-hydrogen"),
    ("gemini", "gemini-3.6-flash"),
    ("gemini", "gemini-3.5-flash-lite"),
    ("openai", "DeepSeek-V4.1-Flash"),
)
# The provider names that appear in the log lines and in CHAIN.
PROVIDER_NAMES = ("gemini", "openai")

# A model ID is lowercase letters, digits, dots and hyphens: "gemini-3.1-flash-lite".
MODEL_ID = re.compile(r"^[a-z0-9][a-z0-9.\-]*$")


def is_model_id(value: str) -> bool:
    """True when a setting looks like an API model ID and not a display name."""
    return bool(MODEL_ID.match(value or ""))


def provider_key(provider: str) -> str:
    """The key a provider needs, read now so a test or a late .env change is seen."""
    if provider == "gemini":
        return GEMINI_API_KEY
    if provider == "openai":
        return PRIMARY_PROVIDER_API_KEY
    return ""


def parse_chain(raw: str) -> list[tuple[str, str]]:
    """Read CHAIN as provider:model entries, dropping each malformed one with a warning."""
    entries: list[tuple[str, str]] = []
    for item in (raw or "").split(","):
        item = item.strip()
        if not item:
            continue
        provider, separator, model = item.partition(":")
        provider, model = provider.strip().lower(), model.strip()
        if not separator or not provider or not model:
            logger.warning("dropping chain entry %r: expected provider:model", item)
            continue
        if provider not in PROVIDER_NAMES:
            logger.warning("dropping chain entry %r: unknown provider %r", item, provider)
            continue
        if provider == "gemini" and not is_model_id(model):
            logger.warning(
                "dropping chain entry %r: not a lowercase API model ID "
                "(letters, digits, dots and hyphens, no spaces)",
                item,
            )
            continue
        if (provider, model) not in entries:
            entries.append((provider, model))
    return entries


def chain_with_keys(entries: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Keep the entries whose provider has a key, warning about each one dropped."""
    kept: list[tuple[str, str]] = []
    for provider, model in entries:
        if provider_key(provider):
            kept.append((provider, model))
        else:
            logger.warning(
                "dropping chain entry %s:%s: no key for %s", provider, model, provider
            )
    return kept


def chain(raw: str | None = None) -> list[tuple[str, str]]:
    """The chain the bot will try: CHAIN when it names any entry, else the default
    order, without the providers whose key is not set."""
    entries = parse_chain(os.getenv("CHAIN", "") if raw is None else raw)
    return chain_with_keys(entries or list(DEFAULT_CHAIN))


CHAIN = chain()

# The model main.py checks for at startup: the first model of the final chain.
MODEL = CHAIN[0][1] if CHAIN else MAIN_MODEL


MAX_TOOL_CALLS = _int("MAX_TOOL_CALLS", 4)
HISTORY_MESSAGES = _int("HISTORY_MESSAGES", 10)
STALE_AFTER_DAYS = _int("STALE_AFTER_DAYS", 30)

DB_PATH = Path(os.getenv("DB_PATH") or ROOT / "db" / "ccis.sqlite")

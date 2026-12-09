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


def _models(name: str, default: tuple[str, ...] = ()) -> list[str]:
    """Read a comma-separated model list, dropping blanks and repeats."""
    raw = os.getenv(name, "")
    values = raw.split(",") if raw.strip() else list(default)
    chain: list[str] = []
    for value in values:
        model = value.strip()
        if model and model not in chain:
            chain.append(model)
    return chain


TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
PRIMARY_PROVIDER_BASE_URL = os.getenv(
    "PRIMARY_PROVIDER_BASE_URL", "https://ai-gateway.seai-x.com/inference/v1"
)
PRIMARY_PROVIDER_MODEL = os.getenv("PRIMARY_PROVIDER_MODEL", "DeepSeek-V4.1-Flash")
PRIMARY_PROVIDER_API_KEY = os.getenv("PRIMARY_PROVIDER_API_KEY", "")
# The primary gateway stays last until scripts/check_models.py confirms it can call
# tools: a model that answers but cannot call a tool cannot serve a turn. Set
# PRIMARY_PROVIDER_LAST=0 once the check reports tool calls ok, to put it first.
PRIMARY_PROVIDER_LAST = os.getenv("PRIMARY_PROVIDER_LAST", "1").strip().lower() not in (
    "0",
    "false",
    "no",
)

# Only real API IDs belong here: a display name such as "Gemini 4 Hydrogen" is
# rejected by the API with a 400, so it would cost every turn a failed call.
MAIN_MODEL = "gemini-3.1-flash-lite"
DEFAULT_MODEL_FALLBACKS = (
    MAIN_MODEL,
    "gemini-4-hydrogen",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
)

# A model ID is lowercase letters, digits, dots and hyphens: "gemini-3.1-flash-lite".
MODEL_ID = re.compile(r"^[a-z0-9][a-z0-9.\-]*$")


def is_model_id(value: str) -> bool:
    """True when a setting looks like an API model ID and not a display name."""
    return bool(MODEL_ID.match(value or ""))


def valid_models(models: list[str]) -> list[str]:
    """Keep the entries that are API model IDs, warning about each one dropped."""
    kept: list[str] = []
    for model in models:
        if is_model_id(model):
            kept.append(model)
        else:
            logger.warning(
                "dropping model entry %r: not a lowercase API model ID "
                "(letters, digits, dots and hyphens, no spaces)",
                model,
            )
    return kept


def _model_chain() -> list[str]:
    """The ordered Gemini chain: MODELS, else the older settings, else the default."""
    candidates = (
        _models("MODELS")
        or _models("MODEL_FALLBACKS")
        or _models("MODEL_FALLBACK")
        or list(DEFAULT_MODEL_FALLBACKS)
    )
    return valid_models(candidates)


MODELS = _model_chain()
MODEL_FALLBACKS = MODELS
# The main Gemini model, which main.py checks for at startup.
MODEL = MODELS[0] if MODELS else MAIN_MODEL


MAX_TOOL_CALLS = _int("MAX_TOOL_CALLS", 4)
HISTORY_MESSAGES = _int("HISTORY_MESSAGES", 10)
STALE_AFTER_DAYS = _int("STALE_AFTER_DAYS", 30)

DB_PATH = Path(os.getenv("DB_PATH") or ROOT / "db" / "ccis.sqlite")

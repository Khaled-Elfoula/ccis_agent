"""Load the runtime system prompt from agent.md and render it for one turn."""

import re
from datetime import date
from pathlib import Path

from agent import clock, terms

AGENT_MD = Path(__file__).resolve().parent.parent / "agent.md"
START_MARKER = "<!-- SYSTEM_PROMPT_START -->"
END_MARKER = "<!-- SYSTEM_PROMPT_END -->"
_START = re.compile(r"^<!--\s*SYSTEM_PROMPT_START\s*-->\s*$", re.MULTILINE)
_END = re.compile(r"^<!--\s*SYSTEM_PROMPT_END\s*-->\s*$", re.MULTILINE)


class PromptError(RuntimeError):
    """agent.md is missing or its system-prompt markers are absent."""


def load_prompt_template(path: str | Path | None = None) -> str:
    """Return only the marked block of agent.md, with its placeholders intact."""
    source = Path(path or AGENT_MD)
    try:
        text = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise PromptError(f"cannot read {source}: {exc}") from exc

    start = _START.search(text)
    end = _END.search(text, start.end()) if start else None
    if start is None or end is None:
        raise PromptError(
            f"{source} must contain {START_MARKER} and {END_MARKER} on their own lines"
        )

    block = text[start.end() : end.start()].strip()
    if not block:
        raise PromptError(f"{source} has an empty system prompt block")
    return block


def render_prompt(template: str, today: date, term_context: str = "") -> str:
    """Fill {today} and {term_context}; the template itself is loaded once."""
    return template.replace("{today}", today.isoformat()).replace(
        "{term_context}", term_context
    )


def load_system_prompt(
    path: str | Path | None = None,
    today: date | None = None,
    term_context: str | None = None,
) -> str:
    """Load the marked block and render it for the given day."""
    day = today or clock.today()
    context = terms.context_line(day) if term_context is None else term_context
    return render_prompt(load_prompt_template(path), day, context)

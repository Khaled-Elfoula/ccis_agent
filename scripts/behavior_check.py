"""Check the system's own behaviour, with no network and no model call.

Every check here is about what the code owns: the prompt renders, the term context
reads, the tools refuse what they must refuse, and the answer guards hold. A model
can pass or fail these only by accident, so the script is safe to run anywhere.

Usage: py scripts/behavior_check.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from agent import terms  # noqa: E402
from agent.answer import clean_answer, guard_ambiguity, guard_emails  # noqa: E402
from agent.llm.specs import TOOL_SPECS  # noqa: E402
from agent.prompts import load_prompt_template, render_prompt  # noqa: E402
from agent.tools import HANDLERS, execute_tool, find_contact, get_calendar  # noqa: E402

TWO_PEOPLE = [
    {"match_count": 2, "matches": [{"name": "محمد عبدالله السالم"}, {"name": "محمد سعد السالم"}]}
]


def check_prompt() -> str | None:
    """The system prompt renders with no placeholder left behind."""
    rendered = render_prompt(load_prompt_template(), terms.clock.today(), "term context")
    left = [name for name in ("{today}", "{term_context}") if name in rendered]
    return f"unfilled placeholder: {', '.join(left)}" if left else None


def check_term_context() -> str | None:
    """The term context is one readable line for today."""
    line = terms.context_line()
    if not line.startswith("Today:"):
        return f"the term context is empty or unreadable: {line!r}"
    return None


def check_names() -> str | None:
    """A name lookup never invents a person and refuses an empty query."""
    empty = find_contact("   ")
    if empty != {"error": "empty name"}:
        return f"an empty name was not refused: {empty}"
    unknown = find_contact("zzz qqq")
    if not isinstance(unknown, dict) or "error" not in unknown:
        return f"an unknown name was not answered with an error: {unknown}"
    if unknown.get("matches"):
        return f"an unknown name produced matches: {unknown}"
    return None


def check_calendar() -> str | None:
    """The calendar tool answers with rows or an error, never an exception."""
    answer = get_calendar(topic="zzz qqq", db_path=config.DB_PATH)
    if not isinstance(answer, dict) or "error" not in answer:
        return f"an unknown topic was not refused: {answer}"
    return None


def check_tools() -> str | None:
    """Every tool has a spec, every spec has a tool, and an unknown tool is an error."""
    specs = {spec.name for spec in TOOL_SPECS}
    if specs != set(HANDLERS):
        return f"tools and specs differ: {sorted(specs ^ set(HANDLERS))}"
    if "error" not in execute_tool("no_such_tool", {}):
        return "an unknown tool was not refused"
    return None


def check_no_booking() -> str | None:
    """No tool can book, reserve or send anything."""
    forbidden = {"book", "reserve", "send", "schedule_meeting"} & set(HANDLERS)
    return f"a forbidden tool exists: {sorted(forbidden)}" if forbidden else None


def check_guards() -> str | None:
    """The answer guards drop an invented link, an unknown email and hide an ambiguity."""
    cleaned = clean_answer("see https://fake.example.com/x", set())
    if "fake.example.com" in cleaned:
        return f"an invented link survived: {cleaned!r}"
    guarded = guard_emails("his address is other@example.com.", set(), "en")
    if "other@example.com" in guarded:
        return f"an unknown email survived: {guarded!r}"
    listed = guard_ambiguity("one person matches", TWO_PEOPLE, "en")
    if "2 people match" not in listed:
        return f"an ambiguous lookup was not listed: {listed!r}"
    return None


CHECKS = [
    ("system prompt", check_prompt),
    ("term context", check_term_context),
    ("name lookup", check_names),
    ("calendar", check_calendar),
    ("tool set", check_tools),
    ("no booking", check_no_booking),
    ("answer guards", check_guards),
]


def main(checks=None) -> int:
    """Run every check and report each one on its own line."""
    failures = 0
    for name, check in CHECKS if checks is None else checks:
        try:
            problem = check()
        except Exception as exc:  # a check that breaks is a failure, not a crash
            problem = f"raised {type(exc).__name__}: {exc}"
        if problem:
            failures += 1
            print(f"FAIL {name}: {problem}")
        else:
            print(f"ok   {name}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

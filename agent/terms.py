"""The academic term in progress, computed in code from the stored calendar rows."""

import sqlite3
from dataclasses import dataclass
from datetime import date

import config
import db as database
from agent import clock
from agent.arabic import normalize_arabic

FIRST = "first"
SECOND = "second"
SUMMER = "summer"
NEXT_YEAR = "next_year"

LABELS = {
    FIRST: "first semester",
    SECOND: "second semester",
    SUMMER: "summer term",
    NEXT_YEAR: "the first semester of the next academic year",
}
PHASES = {
    "before_classes": "classes have not started",
    "classes": "classes running",
    "final_exams": "final exams",
    "break": "between terms",
}


@dataclass(frozen=True)
class Term:
    """One stored term: when it starts, when its final exams start and when it ends."""

    key: str
    start: date
    exam_start: date | None
    end: date
    academic_year: str | None


@dataclass(frozen=True)
class Context:
    """Where today sits in the academic year."""

    today: date
    academic_year: str | None
    term: str | None
    phase: str
    term_start: date | None
    term_end: date | None
    next_term: str | None
    next_term_start: date | None
    next_milestone: tuple[date, str] | None
    stale: bool
    last_date: date | None


def term_key(text: str | None) -> str | None:
    """Read the term a stored label names: first, second, summer, or None for the next year."""
    label = normalize_arabic(text or "")
    if "الصيفي" in label or "الصيف" in label:
        return SUMMER
    if "الثاني" in label:
        return SECOND
    if "الاول" in label:
        return FIRST
    return None


def _rows(db_path=None) -> list[dict]:
    """Every stored calendar date and academic movement, in one shape."""
    rows: list[dict] = []
    try:
        conn = database.connect(db_path or config.DB_PATH)
        try:
            for row in conn.execute(
                "SELECT title, term, academic_year, date_gregorian AS start_date,"
                " date_gregorian AS end_date FROM calendar_events"
            ):
                rows.append(dict(row))
            for row in conn.execute(
                "SELECT title, term, academic_year, start_date, end_date FROM academic_deadlines"
            ):
                rows.append(dict(row))
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return rows


def _date(value) -> date | None:
    """Read a stored ISO date, or None."""
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _terms(rows: list[dict]) -> tuple[list[Term], date | None, date | None]:
    """Build the term list, the next academic year's start and the last stored date."""
    starts: dict[str, date] = {}
    exam_start: dict[str, date] = {}
    exam_end: dict[str, date] = {}
    years: dict[str, str] = {}
    next_year: date | None = None
    last: date | None = None

    for row in rows:
        title = normalize_arabic(row.get("title") or "")
        key = term_key(row.get("term"))
        start = _date(row.get("start_date"))
        end = _date(row.get("end_date"))
        for value in (start, end):
            if value and (last is None or value > last):
                last = value
        if start is None:
            continue
        if title.startswith("بدايه الدراسه للعام") or title.startswith("بدايه العام الدراسي"):
            next_year = start if next_year is None else min(next_year, start)
            continue
        if key is None:
            continue
        if title.startswith("بدايه الدراسه للفصل") or title.startswith("بدايه الفصل"):
            starts[key] = start if key not in starts else min(starts[key], start)
            years.setdefault(key, row.get("academic_year") or "")
        if "بدايه الاختبارات النهائيه" in title:
            exam_start[key] = start if key not in exam_start else min(exam_start[key], start)
        elif "الاختبارات النهائيه" in title and end:
            exam_start[key] = start if key not in exam_start else min(exam_start[key], start)
            exam_end[key] = end if key not in exam_end else max(exam_end[key], end)
        if "نهايه الاختبارات النهائيه" in title and end:
            exam_end[key] = end if key not in exam_end else max(exam_end[key], end)

    terms: list[Term] = []
    for key in (FIRST, SECOND, SUMMER):
        if key not in starts:
            continue
        terms.append(
            Term(
                key=key,
                start=starts[key],
                exam_start=exam_start.get(key),
                end=exam_end.get(key) or starts[key],
                academic_year=years.get(key) or None,
            )
        )
    terms.sort(key=lambda term: term.start)
    return terms, next_year, last


def _next_term(terms: list[Term], next_year: date | None, today: date):
    """The next term to start after today, and its first day."""
    for term in terms:
        if term.start > today:
            return term.key, term.start
    if next_year and next_year > today:
        return NEXT_YEAR, next_year
    return None, None


def _milestones(rows: list[dict]) -> list[tuple[date, str]]:
    """Every key date the term context may name as the next milestone."""
    found: list[tuple[date, str]] = []
    for row in rows:
        title = normalize_arabic(row.get("title") or "")
        key = term_key(row.get("term"))
        start = _date(row.get("start_date"))
        end = _date(row.get("end_date"))
        if start is None:
            continue
        if title.startswith("بدايه الدراسه للعام"):
            found.append((start, "the academic year starts"))
        elif key and (title.startswith("بدايه الدراسه للفصل") or title.startswith("بدايه الفصل")):
            found.append((start, f"{LABELS[key]} starts"))
        if key and "بدايه الاختبارات النهائيه" in title:
            found.append((start, f"{LABELS[key]} final exams start"))
        if key and "نهايه الاختبارات النهائيه" in title and end:
            found.append((end, f"{LABELS[key]} final exams end"))
    return found


def build_context(today: date | None = None, db_path=None) -> Context:
    """Read the stored rows and describe where today sits in the academic year."""
    day = today or clock.today()
    rows = _rows(db_path)
    if not rows:
        return Context(day, None, None, "break", None, None, None, None, None, True, None)

    terms, next_year, last = _terms(rows)
    stale = bool(last and day > last)
    current = next((term for term in terms if term.start <= day <= term.end), None)
    if current is not None:
        term, phase = current.key, "classes"
        if current.exam_start and day >= current.exam_start:
            phase = "final_exams"
        term_start, term_end = current.start, current.end
    elif terms and day < terms[0].start:
        term, phase, term_start, term_end = None, "before_classes", None, None
    else:
        term, phase, term_start, term_end = None, "break", None, None

    next_term, next_term_start = _next_term(terms, next_year, day)
    milestones = sorted(
        (item for item in _milestones(rows) if item[0] > day), key=lambda item: item[0]
    )
    academic_year = current.academic_year if current is not None else (terms[0].academic_year if terms else None)
    return Context(
        today=day,
        academic_year=academic_year,
        term=term,
        phase=phase,
        term_start=term_start,
        term_end=term_end,
        next_term=next_term,
        next_term_start=next_term_start,
        next_milestone=milestones[0] if milestones else None,
        stale=stale,
        last_date=last,
    )


def format_date(value: date) -> str:
    """A date the way the prompt writes it: Sunday 13 December 2026."""
    return f"{value.strftime('%A')} {value.day} {value.strftime('%B %Y')}"


def describe(context: Context) -> str:
    """One or two lines of term context for the system prompt."""
    parts = [f"Today: {format_date(context.today)} (Riyadh)."]
    if context.academic_year:
        parts.append(f"Academic year {context.academic_year}.")
    if context.term:
        parts.append(f"Current term: {LABELS[context.term]}, {PHASES[context.phase]}.")
    elif context.phase == "before_classes":
        parts.append("Current term: the academic year has not started yet.")
    else:
        parts.append("Current term: between terms.")
    if context.next_milestone:
        when, label = context.next_milestone
        parts.append(f"Next milestone: {label} {format_date(when)}.")
    if context.next_term and context.next_term_start:
        parts.append(f"Next term: {LABELS[context.next_term]} starts {format_date(context.next_term_start)}.")
    if context.stale and context.last_date:
        parts.append(f"The stored calendar ends on {format_date(context.last_date)}; do not state dates after it.")
    return " ".join(parts)


def context_line(today: date | None = None, db_path=None) -> str:
    """The {term_context} value for one turn."""
    try:
        return describe(build_context(today, db_path))
    except Exception:  # the prompt must render even when the data is unreadable
        return ""

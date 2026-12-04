"""Tests for the academic term computed in code from the stored calendar rows."""

from datetime import date

import pytest

import db as database
from agent import terms

FIRST_TERM = "الفصل الدراسي الأول للعام 2026/2027"
SECOND_TERM = "الفصل الدراسي الثاني للعام 2026/2027"
SUMMER_TERM = "الفصل الصيفي للعام 2026/2027"

CALENDAR_ROWS = [
    (FIRST_TERM, "بداية الدراسة للفصل الدراسي الأول", "2026-08-23"),
    (FIRST_TERM, "بداية الاختبارات النهائية للفصل الدراسي الأول", "2026-12-13"),
    (FIRST_TERM, "نهاية الاختبارات النهائية للفصل الدراسي الأول", "2026-12-24"),
    (SECOND_TERM, "بداية الدراسة للفصل الدراسي الثاني", "2027-01-17"),
    (SECOND_TERM, "بداية الاختبارات النهائية للفصل الدراسي الثاني", "2027-05-09"),
    (SECOND_TERM, "نهاية الاختبارات النهائية للفصل الدراسي الثاني", "2027-05-20"),
    (SUMMER_TERM, "بداية الدراسة للفصل الصيفي", "2027-06-13"),
    (SUMMER_TERM, "نهاية الاختبارات النهائية للفصل الصيفي", "2027-07-15"),
]

DEADLINE_ROWS = [
    (
        "2027-2028",
        None,
        "بداية الدراسة للعام الدراسي 2027/2028",
        "semester_start",
        "2027-08-22",
        None,
    ),
]


@pytest.fixture()
def calendar_db(tmp_path):
    """A temporary calendar with three terms and the next academic year's first day."""
    path = tmp_path / "terms.sqlite"
    conn = database.init_db(path)
    conn.executemany(
        "INSERT INTO calendar_events (academic_year, term, title, weekday, date_gregorian,"
        " date_hijri, source_url, scraped_at) VALUES (?, ?, ?, 'الأحد', ?, ?, ?, ?)",
        [
            (
                "2026-2027",
                term,
                title,
                day,
                "1448-03-10",
                "https://www.ksu.edu.sa/ar/calendar",
                "2026-11-10T10:00:00+00:00",
            )
            for term, title, day in CALENDAR_ROWS
        ],
    )
    conn.executemany(
        "INSERT INTO academic_deadlines (academic_year, term, title, kind, start_date,"
        " end_date, source_url, scraped_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (year, term, title, kind, start, end, "https://www.ksu.edu.sa/ar/deadlines",
             "2026-11-10T10:00:00+00:00")
            for year, term, title, kind, start, end in DEADLINE_ROWS
        ],
    )
    conn.commit()
    conn.close()
    return path


def test_term_key_reads_the_stored_labels():
    assert terms.term_key("الفصل الدراسي الأول للعام 2026/2027") == terms.FIRST
    assert terms.term_key("الفصل الدراسي الثاني للعام 2026/2027") == terms.SECOND
    assert terms.term_key("الفصل الصيفي للعام 2026/2027") == terms.SUMMER
    assert terms.term_key("الفصل الصيفي") == terms.SUMMER
    assert terms.term_key(None) is None
    assert terms.term_key("عام دراسي") is None


def test_a_day_inside_the_first_term_is_the_classes_phase(calendar_db):
    context = terms.build_context(date(2026, 11, 1), calendar_db)
    assert context.term == terms.FIRST
    assert context.phase == "classes"
    assert context.term_start == date(2026, 8, 23)
    assert context.term_end == date(2026, 12, 24)
    assert context.academic_year == "2026-2027"
    assert context.stale is False


def test_the_final_exams_phase_starts_on_the_exam_day(calendar_db):
    before = terms.build_context(date(2026, 12, 12), calendar_db)
    during = terms.build_context(date(2026, 12, 13), calendar_db)
    assert before.phase == "classes"
    assert during.phase == "final_exams"
    assert during.term == terms.FIRST


def test_a_day_between_two_terms_is_a_break(calendar_db):
    context = terms.build_context(date(2026, 12, 30), calendar_db)
    assert context.term is None
    assert context.phase == "break"
    assert context.next_term == terms.SECOND
    assert context.next_term_start == date(2027, 1, 17)


def test_a_day_before_the_year_starts_is_before_classes(calendar_db):
    context = terms.build_context(date(2026, 7, 1), calendar_db)
    assert context.term is None
    assert context.phase == "before_classes"
    assert context.next_term == terms.FIRST
    assert context.next_term_start == date(2026, 8, 23)
    assert context.next_milestone == (date(2026, 8, 23), "first semester starts")


def test_the_next_milestone_is_the_nearest_date_after_today(calendar_db):
    context = terms.build_context(date(2026, 11, 1), calendar_db)
    assert context.next_milestone == (
        date(2026, 12, 13),
        "first semester final exams start",
    )


def test_after_the_summer_the_next_term_is_the_next_academic_year(calendar_db):
    context = terms.build_context(date(2027, 7, 20), calendar_db)
    assert context.phase == "break"
    assert context.next_term == terms.NEXT_YEAR
    assert context.next_term_start == date(2027, 8, 22)


def test_a_day_after_the_last_stored_date_is_marked_stale(calendar_db):
    context = terms.build_context(date(2027, 9, 1), calendar_db)
    assert context.stale is True
    assert context.last_date == date(2027, 8, 22)
    assert "do not state dates after it" in terms.describe(context)


def test_an_empty_calendar_is_between_terms(tmp_path):
    path = tmp_path / "empty.sqlite"
    database.init_db(path).close()
    context = terms.build_context(date(2026, 11, 1), path)
    assert context.term is None
    assert context.phase == "break"
    assert context.stale is True
    assert context.academic_year is None


def test_an_unreadable_database_still_renders(tmp_path):
    """A path that is not a database reads as an empty calendar, never an exception."""
    junk = tmp_path / "junk.sqlite"
    junk.write_text("not a database", encoding="utf-8")
    line = terms.context_line(date(2026, 11, 1), junk)
    assert "Today:" in line
    assert "between terms" in line
def test_describe_names_the_term_the_year_and_the_next_term(calendar_db):
    line = terms.describe(terms.build_context(date(2026, 11, 1), calendar_db))
    assert line.startswith("Today: Sunday 1 November 2026 (Riyadh).")
    assert "Academic year 2026-2027." in line
    assert "Current term: first semester, classes running." in line
    assert "Next milestone: first semester final exams start Sunday 13 December 2026." in line
    assert "Next term: second semester starts Sunday 17 January 2027." in line


def test_describe_before_the_year_starts(calendar_db):
    line = terms.describe(terms.build_context(date(2026, 7, 1), calendar_db))
    assert "Current term: the academic year has not started yet." in line


def test_describe_between_terms(calendar_db):
    line = terms.describe(terms.build_context(date(2026, 12, 30), calendar_db))
    assert "Current term: between terms." in line


def test_format_date_writes_the_weekday_first():
    assert terms.format_date(date(2026, 12, 13)) == "Sunday 13 December 2026"


def test_context_line_is_one_line_for_the_prompt(calendar_db):
    line = terms.context_line(date(2026, 11, 1), calendar_db)
    assert "\n" not in line
    assert "first semester" in line

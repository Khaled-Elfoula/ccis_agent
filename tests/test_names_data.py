"""Name counts against the committed faculty table.

The resolver has to answer "how many people is this name?" from real data, not only
from a fixture: one family name can belong to several doctors, and a very common
first name must report the full count while the display list stays capped.
"""

import sqlite3

import pytest

import config
from agent.names import DISPLAY_CAP, load_overrides, resolve

pytestmark = pytest.mark.skipif(
    not config.DB_PATH.exists(), reason="the committed database is not present"
)


@pytest.fixture(scope="module")
def faculty_rows():
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(row) for row in conn.execute("SELECT * FROM faculty")]
    finally:
        conn.close()
    assert rows, "the faculty table is empty; run py -m scrapers.run --faculty"
    return rows


def lookup(rows, query):
    return resolve(query, rows, load_overrides())


def test_a_family_name_reports_every_person_who_carries_it(faculty_rows):
    result = lookup(faculty_rows, "السدحان")
    assert result.layer == "partial"
    assert result.total == 3
    assert result.ambiguous is True
    assert len(result.rows) == 3
    assert result.confirmed is True


def test_a_rare_family_name_resolves_to_one_person(faculty_rows):
    result = lookup(faculty_rows, "السراء")
    assert result.total == 1
    assert result.ambiguous is False
    assert result.confirmed is True


def test_a_common_first_name_reports_the_full_count_and_caps_the_list(faculty_rows):
    result = lookup(faculty_rows, "محمد")
    assert result.total > DISPLAY_CAP
    assert len(result.rows) == DISPLAY_CAP
    assert result.ambiguous is True


def test_the_curated_override_beats_the_scraped_spelling(faculty_rows):
    result = lookup(faculty_rows, "سعد الاحمدي")
    assert result.layer == "override"
    assert [row["username"] for row in result.rows] == ["salahmadi"]

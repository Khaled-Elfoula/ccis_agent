"""M8 finish checks: fixtures, database and the data_check script."""

import sqlite3
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

import config
from scrapers.faculty import parse_list
from scrapers.sources import FACULTY_LISTS

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "db" / "cache"

pytestmark = pytest.mark.skipif(
    not config.DB_PATH.exists() or not CACHE.exists(),
    reason="the database or the cached pages are not present",
)


@pytest.fixture(scope="module")
def rows():
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM faculty")]
    finally:
        conn.close()


def test_every_department_page_count_equals_the_database(rows):
    for source in FACULTY_LISTS:
        page = parse_list(
            (CACHE / f"{source.id}.html").read_text(encoding="utf-8"),
            source.department,
            source.url,
        )
        stored = [row for row in rows if row["department"] == source.department]
        assert len(page) == len(stored), source.department


def test_the_known_office_case_is_correct(rows):
    rahal = next(row for row in rows if "رحال" in (row.get("name_norm") or ""))
    dahlawi = next(row for row in rows if "دهلوي" in (row.get("name_norm") or ""))
    assert rahal["room"] is None
    assert dahlawi["room"] == "2214"


def test_no_two_people_share_a_personal_email(rows):
    counts = Counter(
        row["email"].lower() for row in rows if row.get("email")
    )
    assert [email for email, count in counts.items() if count > 1] == []


def test_the_data_check_script_passes():
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "data_check.py")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
    )
    assert result.returncode == 0, result.stdout + result.stderr

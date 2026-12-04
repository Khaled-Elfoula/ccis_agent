"""M8 step 5: generated name variants from the committed database only.

The variants are the ones a person actually types: two adjacent tokens joined, a fused
عبد/أبو form split, a question mark on the last token, and a leading title. Every variant
must return the person it came from; a single result must be confirmed.
"""

import random
import sqlite3

import pytest

import config
from agent.names import DISPLAY_CAP, load_overrides, name_tokens, resolve
from agent.tools import find_contact

pytestmark = pytest.mark.skipif(
    not config.DB_PATH.exists(), reason="the committed database is not present"
)

SAMPLE = 200
SEED = 20261204


@pytest.fixture(scope="module")
def faculty_rows():
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(row) for row in conn.execute("SELECT * FROM faculty")]
    finally:
        conn.close()
    assert rows, "the faculty table is empty"
    return rows


def variants(person):
    """The queries generated from one stored name."""
    tokens = name_tokens(person.get("name_ar") or person.get("name_en") or "")
    if not tokens:
        return []
    queries = []
    if len(tokens) >= 2:
        queries.append(" ".join(tokens[:1] + ["".join(tokens[1:2])] + tokens[2:]))
        queries.append("".join(tokens))
    for index, token in enumerate(tokens):
        for prefix in ("عبد", "ابو", "أبو"):
            if token.startswith(prefix) and len(token) - len(prefix) >= 2:
                queries.append(
                    " ".join(
                        tokens[:index]
                        + [prefix, token[len(prefix):]]
                        + tokens[index + 1:]
                    )
                )
    queries.append(" ".join(tokens[:-1] + [tokens[-1] + "؟"]))
    queries.append(" ".join(tokens[:-1] + [tokens[-1] + "?"]))
    queries.append("أ.د. " + " ".join(tokens))
    queries.append("د. " + " ".join(tokens))
    return queries


def test_generated_variants_return_their_person(faculty_rows):
    rng = random.Random(SEED)
    sample = rng.sample(faculty_rows, min(SAMPLE, len(faculty_rows)))
    overrides = load_overrides()
    tested = 0
    for person in sample:
        for query in variants(person):
            tested += 1
            result = resolve(query, faculty_rows, overrides)
            assert person["username"] in {
                row["username"] for row in result.rows
            }, f"{query!r} did not return {person.get('name_ar')!r}"
            if result.total == 1:
                assert result.confirmed, f"{query!r} returned one unconfirmed result"
    assert tested > SAMPLE


def test_every_person_has_the_search_columns(faculty_rows):
    for person in faculty_rows:
        assert person["name_norm"]
        assert person["name_nospace"]
        assert person["name_latin"]
        assert person["name_latin_nospace"]


def test_an_administrative_row_is_searchable(faculty_rows):
    admins = [row for row in faculty_rows if row.get("role") == "admin"]
    assert admins
    person = admins[0]
    result = resolve(person["name_ar"], faculty_rows, load_overrides())
    assert person["username"] in {row["username"] for row in result.rows}


def test_a_two_letter_query_asks_for_a_longer_name():
    result = find_contact("مح", db_path=config.DB_PATH)
    assert result["error"] == "name too short"
    assert "longer name" in result["message"]


def test_more_than_twenty_matches_report_the_true_count(faculty_rows):
    result = find_contact("محمد", db_path=config.DB_PATH)
    assert result["match_count"] > DISPLAY_CAP
    assert result["displayed"] == DISPLAY_CAP
    assert "first name or the department" in result["note"]

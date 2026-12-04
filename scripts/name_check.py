"""Check the name matcher over every person in the database.

Three checks, all against the stored faculty rows and through the same resolver
`find_contact` uses (`agent.names.resolve` with the stored overrides):

  a. every name token (3+ letters, no titles, particles or articles) is queried on its
     own; the result must be exactly the people whose name holds that token
  b. for 200 random people, "first name + last name" must contain that person
  c. for the same 200, one letter of the family name is changed; the result must be
     empty, unconfirmed, or the same person, never a different person with confidence

The expected set in (a) is the identity rule the matcher documents, restated here on its
own: the same folded token, one trailing hamza, or the same consonant shape. Anything the
resolver adds beyond that (a prefix, a ta-marbuta) is a mismatch and is printed.

The sample is seeded, so two runs are comparable. Nothing here writes to the database.

Usage: py scripts/name_check.py
"""

import random
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
import db as database  # noqa: E402
from agent import names  # noqa: E402

SAMPLE = 200
SEED = 20261204
MIN_TOKEN = 3
EXAMPLES = 5
TOP_FAMILIES = 10
# Letters that stay distinct after normalize_arabic, so a mutation is a real change.
MUTATION_LETTERS = "بتثجحخدذرزسشصضطظعغفقلمنو"

_LETTER_FOLD = str.maketrans({"a": "", "e": "", "o": "", "u": "w", "i": "y"})
_REPEATS = re.compile(r"(.)\1+")
_HAMZA = "\u0621"


def load_people(db_path=None) -> list[dict]:
    """Every stored faculty row, the same rows find_contact resolves against."""
    conn = database.connect(db_path or config.DB_PATH)
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM faculty")]
    finally:
        conn.close()


def _tokens(person: dict) -> list[str]:
    """The folded Arabic name tokens of one person."""
    return names.match_tokens(person.get("name_ar") or "")


def _query_tokens(person: dict, latin: bool) -> list[str]:
    """The tokens the resolver compares for this person under this query language."""
    return names.latin_tokens(person) if latin else _tokens(person)


def _is_latin(token: str) -> bool:
    """True when the token is written in Latin letters, the way a user would type it."""
    return any(char.isascii() and char.isalpha() for char in token)


def _consonants(token: str) -> str:
    """The consonant shape of a folded token: doubled letters and short vowels dropped."""
    if not token:
        return ""
    token = _REPEATS.sub(r"\1", token)
    return token[0] + token[1:].translate(_LETTER_FOLD)


def _same_name(left: str, right: str) -> bool:
    """True when two folded tokens are one name: equal, one hamza, or the same consonants."""
    if left == right:
        return True
    if left + _HAMZA == right or right + _HAMZA == left:
        return True
    consonants = _consonants(left)
    if not consonants or consonants != _consonants(right):
        return False
    return len(consonants) >= 3 or (len(left) >= 4 and len(right) >= 4)


def _usernames(resolution) -> set[str]:
    """The usernames the resolver returned."""
    return {row.get("username") for row in resolution.rows}


def _show(usernames: set[str], people: list[dict], limit: int = 3) -> str:
    """A few readable names for a set of usernames."""
    by_username = {person.get("username"): person for person in people}
    shown = [
        (by_username.get(username) or {}).get("name_ar") or str(username)
        for username in sorted(usernames, key=str)[:limit]
    ]
    more = len(usernames) - len(shown)
    return "; ".join(shown) + (f" (+{more})" if more > 0 else "")


def check_tokens(people: list[dict], overrides: dict, out=print) -> tuple[int, int]:
    """Query every name token alone: the result must be exactly the people holding it."""
    tested = sorted(
        {
            token
            for person in people
            for token in names.match_tokens(person.get("name_ar") or "")
            + names.match_tokens(person.get("name_en") or "")
            if len(token) >= MIN_TOKEN
        }
    )
    mismatches = 0
    shown = 0
    for token in tested:
        latin = _is_latin(token)
        expected = {
            person.get("username")
            for person in people
            if any(_same_name(token, other) for other in _query_tokens(person, latin))
        }
        resolution = names.resolve(token, people, overrides)
        got = _usernames(resolution)
        complete = resolution.total <= len(resolution.rows)
        missing = expected - got if complete else set()
        extra = got - expected
        if resolution.total == len(expected) and not missing and not extra:
            continue
        mismatches += 1
        if shown < EXAMPLES:
            shown += 1
            out(
                f"  token {token!r}: expected {len(expected)}, got {resolution.total}"
                f" (layer {resolution.layer})"
            )
            if missing:
                out(f"    missing: {_show(missing, people)}")
            if extra:
                out(f"    extra: {_show(extra, people)}")
    return len(tested), mismatches


def _name_parts(person: dict) -> list[str]:
    """The person's normalized name tokens, titles removed."""
    return names.name_tokens(person.get("name_ar") or "")


def _first_last(person: dict) -> str | None:
    """The query "first name + last name" for one person."""
    tokens = _name_parts(person)
    if len(tokens) < 2:
        return None
    return f"{tokens[0]} {tokens[-1]}"


def check_pairs(people: list[dict], overrides: dict, sample: int = SAMPLE, out=print) -> tuple[int, int]:
    """First name plus last name must find that person."""
    chosen = random.sample(people, min(sample, len(people)))
    tested = 0
    missing = 0
    capped = 0
    for person in chosen:
        query = _first_last(person)
        if query is None:
            continue
        tested += 1
        resolution = names.resolve(query, people, overrides)
        if person.get("username") in _usernames(resolution):
            continue
        if resolution.total > len(resolution.rows):
            capped += 1
            continue
        missing += 1
        if missing <= EXAMPLES:
            out(f"  {query!r} did not return {person.get('name_ar')!r}")
    if capped:
        out(f"  ({capped} matched more people than the display cap, not counted as missing)")
    return tested, missing


def _mutate_family(person: dict, rng: random.Random) -> str | None:
    """First name plus a family name with one letter changed."""
    tokens = _name_parts(person)
    if len(tokens) < 2:
        return None
    family = tokens[-1]
    spots = [index for index, char in enumerate(family) if char in MUTATION_LETTERS]
    if not spots:
        return None
    index = rng.choice(spots)
    choices = [letter for letter in MUTATION_LETTERS if letter != family[index]]
    return f"{tokens[0]} {family[:index]}{rng.choice(choices)}{family[index + 1:]}"


def check_mutations(people: list[dict], overrides: dict, sample: int = SAMPLE, out=print) -> tuple[int, int]:
    """A one-letter change must never return a different person with confidence."""
    chosen = random.sample(people, min(sample, len(people)))
    rng = random.Random(SEED)
    tested = 0
    wrong = 0
    empty = 0
    unconfirmed = 0
    same = 0
    for person in chosen:
        query = _mutate_family(person, rng)
        if query is None:
            continue
        tested += 1
        resolution = names.resolve(query, people, overrides)
        if not resolution.total:
            empty += 1
        elif not resolution.confirmed:
            unconfirmed += 1
        elif person.get("username") in _usernames(resolution):
            same += 1
        else:
            wrong += 1
            if wrong <= EXAMPLES:
                out(
                    f"  {query!r} returned {resolution.total} confirmed match(es) and not"
                    f" {person.get('name_ar')!r}: {_show(_usernames(resolution), people)}"
                )
    out(f"  empty {empty}, unconfirmed {unconfirmed}, same person {same}")
    return tested, wrong


def family_names(people: list[dict], limit: int = TOP_FAMILIES) -> list[tuple[str, int]]:
    """The family names (last token) shared by the most people."""
    counts = Counter(
        tokens[-1] for tokens in (_tokens(person) for person in people) if tokens
    )
    return counts.most_common(limit)


def main(people: list[dict] | None = None, out=print) -> int:
    """Run the three checks and print the counts."""
    people = load_people() if people is None else people
    overrides = names.load_overrides()
    random.seed(SEED)
    out(f"people: {len(people)}")

    tokens, token_mismatches = check_tokens(people, overrides, out)
    out(f"(a) tokens tested: {tokens}, mismatches: {token_mismatches}")

    tested, missing = check_pairs(people, overrides, out=out)
    out(f"(b) first+last tested: {tested}, person missing: {missing}")

    tested, wrong = check_mutations(people, overrides, out=out)
    out(f"(c) mutations tested: {tested}, different person with confidence: {wrong}")

    out(f"top {TOP_FAMILIES} family names:")
    for name, count in family_names(people):
        out(f"  {count:4d}  {name}")

    return 1 if (token_mismatches or missing or wrong) else 0


if __name__ == "__main__":
    raise SystemExit(main())

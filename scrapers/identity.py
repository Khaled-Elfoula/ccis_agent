"""Identity matching, the email chain and the office/building rules (M8 steps 3 and 4).

Nothing here writes to the database. The functions take plain rows so they can be tested on
their own and reused by scripts/m8_sync.py.

Email chain, first hit wins:
  1. the official directory, by identical username or a unique confident name match
  2. a mailto on the department list page
  3. the email on the person's own profile page
  4. the directory's name search (the caller supplies those rows)
  5. username@ksu.edu.sa, marked derived
  6. empty - an address is never built from a name

Priority when two sources disagree: directory, then list, then profile, then derived.
"""

import re
from dataclasses import dataclass

from rapidfuzz import fuzz

from agent.names import THRESHOLD, match_tokens, normalize_name, same_name
PRIORITY = {"directory": 4, "list": 3, "profile": 2, "unknown": 2, "username_rule": 1}
ORIGINS = ("directory", "list", "profile", "username_rule")
GAP = 5.0
KSU_DOMAIN = "ksu.edu.sa"

WOMEN_BUILDING = "06"
MEN_BUILDING = "31"
# Wording that tells the row is about a woman, which is the only signal on the page.
FEMININE_MARKERS = (
    "معيدة",
    "محاضرة",
    "أستاذة",
    "مساعدة رئيس القسم",
    "سكرتيرة",
    "للطالبات",
    " بنت ",
)
SHAPE_MIN_ROWS = 10
SHAPE_MIN_SHARE = 0.95
ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def normalize_building(value: str | None) -> str | None:
    """Buildings are written 06, 6, ٣١ and 31; store 06 and 31."""
    if not value:
        return None
    value = str(value).strip().translate(ARABIC_DIGITS)
    return f"0{value}" if value.isdigit() and len(value) == 1 else value


FIRST_NAME_MIN_ROWS = 2


def valid_email(value: str | None) -> str | None:
    """A lowercase address on an official KSU domain, or None.

    The directory sometimes shows a local part with the domain spelled into it; such a value
    is rejected rather than repaired, so an address is never assembled from a guess.
    """
    value = (value or "").strip().lower()
    if "@" not in value:
        return None
    local, _, domain = value.partition("@")
    if not local or not re.match(r"^[a-z0-9._%+\-]+$", local):
        return None
    if "ksu" in local or local.endswith("-at-"):
        return None
    return value if domain == KSU_DOMAIN or domain.endswith("." + KSU_DOMAIN) else None



@dataclass
class EmailHit:
    """One resolved email and the source it came from."""

    email: str | None
    origin: str | None
    detail: str = ""

    @property
    def source(self) -> str | None:
        """The stored email_source for this hit."""
        if not self.email:
            return None
        return "derived" if self.origin == "username_rule" else "scraped"

    @property
    def priority(self) -> int:
        """Higher wins when two sources disagree."""
        return PRIORITY.get(self.origin or "", 0)


def _first_last_agree(left: list[str], right: list[str]) -> bool:
    """True when the first and last tokens of two names are the same name."""
    return bool(left and right) and same_name(left[0], right[0]) and same_name(left[-1], right[-1])


def _attr(row, name):
    """Read a field from a directory dataclass or a plain dict."""
    if isinstance(row, dict):
        return row.get(name)
    return getattr(row, name, None)


def match_directory(name: str, username: str | None, rows: list) -> tuple[object | None, str]:
    """Find the one directory row for a person, or (None, reason).

    An identical username wins outright. Otherwise every directory name whose tokens all agree
    with the query, or that scores at or above the threshold with the first and last names
    agreeing, is a candidate; only a single candidate, or a clear leader, is accepted.
    """
    if username:
        for row in rows:
            candidate_username = _attr(row, "username")
            if candidate_username and candidate_username.lower() == username.lower():
                return row, "username"
    query = match_tokens(name)
    if len(query) < 2:
        return None, "name too short"
    candidates: list[tuple[float, object]] = []
    for row in rows:
        tokens = match_tokens(_attr(row, "name_ar") or _attr(row, "name_en") or "")
        if not tokens:
            continue
        if set(query) <= set(tokens):
            candidates.append((100.0, row))
            continue
        score = fuzz.token_set_ratio(" ".join(query), " ".join(tokens))
        if score >= THRESHOLD and _first_last_agree(query, tokens):
            candidates.append((score, row))
    if not candidates:
        return None, "no name match"
    candidates.sort(key=lambda item: item[0], reverse=True)
    best_score, best = candidates[0]
    if len(candidates) == 1:
        return best, f"unique ({best_score:.0f})"
    runner_up = candidates[1][0]
    if best_score - runner_up >= GAP:
        return best, f"clear lead ({best_score:.0f} vs {runner_up:.0f})"
    return None, f"ambiguous ({len(candidates)} candidates)"


def email_chain(
    name: str,
    username: str | None,
    list_email: str | None,
    directory_rows: list,
    directory_search_rows: list | None = None,
    profile_email: str | None = None,
) -> EmailHit:
    """Resolve one person's email by the documented chain, stopping at the first hit."""
    row, detail = match_directory(name, username, directory_rows)
    if row is not None and valid_email(getattr(row, "email", None)):
        return EmailHit(valid_email(row.email), "directory", detail)
    if valid_email(list_email):
        return EmailHit(valid_email(list_email), "list", "mailto on the list page")
    if valid_email(profile_email):
        return EmailHit(valid_email(profile_email), "profile", "profile page")
    for candidate in directory_search_rows or []:
        if candidate is None:
            continue
        if valid_email(getattr(candidate, "email", None)):
            return EmailHit(valid_email(candidate.email), "directory", "directory name search")
    if username and not username.startswith("nolink:") and re.match(r"^[a-z0-9_.\-]+$", username):
        return EmailHit(f"{username.lower()}@{KSU_DOMAIN}", "username_rule", "username rule")
    return EmailHit(None, None, "unresolved")


def prefer(current: EmailHit, candidate: EmailHit) -> EmailHit:
    """The higher-priority of two hits; a tie keeps the current one."""
    if candidate.email is None:
        return current
    if current.email is None:
        return candidate
    return candidate if candidate.priority > current.priority else current


def feminine(text: str) -> bool:
    """True when the row's wording marks the person as a woman."""
    text = f" {text or ''} "
    return any(marker in text for marker in FEMININE_MARKERS)


def room_shape(room: str | None) -> str | None:
    """The shape of a room number: its letter prefix, or its first digit when numeric."""
    room = (room or "").strip()
    if not room:
        return None
    letters = re.sub(r"[^A-Za-z\u0600-\u06FF]", "", room)
    if letters:
        return f"letter:{letters[0].upper()}"
    digits = re.sub(r"\D", "", room)
    if not digits:
        return None
    return f"digits:{digits[0]}"


def learn_room_shapes(rows: list[dict]) -> dict[str, tuple[str, int, float]]:
    """For each room shape, the building most known rows agree on (count and share)."""
    counts: dict[str, dict[str, int]] = {}
    for row in rows:
        building = (row.get("building") or "").strip()
        shape = room_shape(row.get("room"))
        if not building or not shape:
            continue
        counts.setdefault(shape, {}).setdefault(building, 0)
        counts[shape][building] += 1
    learned: dict[str, tuple[str, int, float]] = {}
    for shape, buildings in counts.items():
        total = sum(buildings.values())
        building, count = max(buildings.items(), key=lambda item: item[1])
        learned[shape] = (building, total, count / total)
    return learned


def learn_first_names(rows: list[dict]) -> dict[str, tuple[str, int]]:
    """For each first name, the one building every known row agrees on."""
    counts: dict[str, dict[str, int]] = {}
    for row in rows:
        building = (row.get("building") or "").strip()
        tokens = match_tokens(row.get("name_ar") or row.get("name_en") or "")
        if not building or not tokens:
            continue
        first = tokens[0]
        counts.setdefault(first, {}).setdefault(building, 0)
        counts[first][building] += 1
    learned: dict[str, tuple[str, int]] = {}
    for first, buildings in counts.items():
        total = sum(buildings.values())
        building, count = max(buildings.items(), key=lambda item: item[1])
        if len(buildings) == 1 and total >= FIRST_NAME_MIN_ROWS:
            learned[first] = (building, total)
    return learned


def infer_building(
    name: str,
    row_text: str,
    room: str | None,
    source_building: str | None,
    gender: str | None,
    first_names: dict[str, tuple[str, int]],
    shapes: dict[str, tuple[str, int, float]],
) -> tuple[str | None, bool, str | None]:
    """The building for one person: (building, inferred, reason).

    A building read from a page is not inferred. Otherwise the order is the row's feminine
    wording, the directory's stock image, a first name that only ever appears with one building,
    and finally a room shape that at least ten known rows agree on.
    """
    if source_building:
        return source_building, False, "page"
    if feminine(row_text):
        return WOMEN_BUILDING, True, "feminine wording"
    if gender == "female":
        return WOMEN_BUILDING, True, "directory default female image"
    if gender == "male":
        return MEN_BUILDING, True, "directory default male image"
    tokens = match_tokens(name)
    if tokens and tokens[0] in first_names:
        building, count = first_names[tokens[0]]
        return building, True, f"first name {tokens[0]} ({count} rows)"
    shape = room_shape(room)
    if shape and shape in shapes:
        building, total, share = shapes[shape]
        if total >= SHAPE_MIN_ROWS and share >= SHAPE_MIN_SHARE:
            return building, True, f"room shape {shape} ({total} rows, {share:.0%})"
    return None, False, None

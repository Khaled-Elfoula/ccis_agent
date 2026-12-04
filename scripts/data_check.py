"""Verify the M8 faculty data against the cached pages and the directory.

Checks, all per department where the data allows it:
  1. every department page count equals the stored count
  2. every explicit email on a list page is the stored email, or a documented conflict
  3. every explicit directory email is the stored email for a matched person
  4. no two people share a personal email
  5. no room is taken from a neighbour card (the known عبد الملك رحال case)
  6. the search columns are filled for every person, administrative rows included

Read-only. Exit code 1 when any check fails.

Usage: py scripts/data_check.py
"""

import csv
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import db as database  # noqa: E402
from agent import names  # noqa: E402
from scrapers import directory  # noqa: E402
from scrapers.faculty import parse_list  # noqa: E402
from scrapers.identity import normalize_building, valid_email  # noqa: E402
from scrapers.sources import FACULTY_LISTS  # noqa: E402

CACHE = ROOT / "db" / "cache"
DATA = ROOT / "data"
DEPARTMENTS = ("CE", "CS", "IT", "SE", "IS")
CONFLICTS_CSV = DATA / "email_conflicts.csv"
ROLE_MAILBOXES = frozenset(
    {
        "info", "admin", "office", "dept", "department", "support", "help",
        "contact", "webmaster", "noreply", "no-reply", "faculty", "staff",
        "secretary", "ccis", "cs", "it", "se", "is",
    }
)


def load_pages() -> dict[str, list]:
    """Parse the five cached department pages."""
    pages = {}
    for source in FACULTY_LISTS:
        path = CACHE / f"{source.id}.html"
        if not path.exists():
            raise SystemExit(f"missing cached page {path}")
        pages[source.department] = parse_list(
            path.read_text(encoding="utf-8"), source.department, source.url
        )
    return pages


def load_directory() -> list:
    """Parse the cached main-college directory pages."""
    rows = []
    for page in range(12):
        path = CACHE / f"dir_main_p{page}.html"
        if path.exists():
            rows.extend(directory.parse_rows(path.read_text(encoding="utf-8"), "main"))
    return rows


def load_conflicts() -> list[dict]:
    """The documented email conflicts, if the sync has written them."""
    if not CONFLICTS_CSV.exists():
        return []
    with CONFLICTS_CSV.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def index_people(rows: list[dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    """Index stored people by lowercase username and by normalized name."""
    by_username = {(row.get("username") or "").lower(): row for row in rows}
    by_name = {}
    for row in rows:
        key = names.normalize_name(row.get("name_ar") or row.get("name_en") or "")
        if key:
            by_name[key] = row
    return by_username, by_name


def find_person(row: dict, by_username: dict, by_name: dict) -> dict | None:
    """The stored person a page or directory row refers to."""
    username = (getattr(row, "username", None) or "").lower()
    if username and username in by_username:
        return by_username[username]
    key = names.normalize_name(
        getattr(row, "name", None)
        or getattr(row, "name_ar", None)
        or getattr(row, "name_en", None)
        or ""
    )
    return by_name.get(key)


def documented_conflict(
    conflicts: list[dict], person: str, stored: str, explicit: str
) -> bool:
    """True when the chosen stored email is a logged directory-over-list conflict."""
    for conflict in conflicts:
        if conflict.get("chosen") != stored:
            continue
        if conflict.get("person") != person:
            continue
        if explicit in (conflict.get("list"), conflict.get("directory"), conflict.get("profile")):
            return True
    return False


def check_counts(conn, pages: dict[str, list], out=print) -> list[str]:
    """Every department page count must equal the stored count."""
    errors = []
    out("department counts")
    out("dept  page  database  difference")
    for department in DEPARTMENTS:
        stored = conn.execute(
            "SELECT COUNT(*) FROM faculty WHERE department = ?", (department,)
        ).fetchone()[0]
        page = len(pages[department])
        out(f"{department:4}  {page:4}  {stored:8}  {page - stored:10}")
        if page != stored:
            errors.append(f"{department}: page {page} != database {stored}")
    return errors


def check_list_emails(conn, pages: dict[str, list], conflicts: list[dict], out=print) -> list[str]:
    """Every list-page mailto must be the stored email, or a logged conflict."""
    rows = [dict(row) for row in conn.execute("SELECT * FROM faculty")]
    by_username, by_name = index_people(rows)
    errors = []
    out("list-page emails")
    out("dept  checked  mismatch  invalid")
    for department in DEPARTMENTS:
        checked = 0
        mismatches = 0
        invalid = 0
        for person in pages[department]:
            if person.email and not valid_email(person.email):
                invalid += 1
                continue
            email = valid_email(person.email)
            if not email:
                continue
            checked += 1
            stored = find_person(person, by_username, by_name)
            if stored is None:
                mismatches += 1
                errors.append(f"{department}: {person.name} is on the page but not in the database")
                continue
            if (stored.get("email") or "").lower() == email:
                continue
            if documented_conflict(
                conflicts, f"{person.name} ({person.username})", stored.get("email") or "", email
            ):
                continue
            mismatches += 1
            errors.append(
                f"{department}: {person.name} list email {email} != stored {stored.get('email')}"
            )
        out(f"{department:4}  {checked:7}  {mismatches:8}  {invalid:7}")
    return errors


def check_directory_emails(conn, directory_rows: list, conflicts: list[dict], out=print) -> list[str]:
    """Every directory email for a stored person must be the stored email."""
    rows = [dict(row) for row in conn.execute("SELECT * FROM faculty")]
    by_username, by_name = index_people(rows)
    errors = []
    checked = 0
    mismatches = 0
    for person in directory_rows:
        email = valid_email(person.email)
        if not email:
            continue
        stored = find_person(person, by_username, by_name)
        if stored is None:
            continue
        checked += 1
        if (stored.get("email") or "").lower() == email:
            continue
        if documented_conflict(
            conflicts, f"{stored.get('name_ar') or stored.get('name_en')} ({stored.get('username')})",
            stored.get("email") or "", email,
        ):
            continue
        mismatches += 1
        errors.append(
            f"directory: {person.name_ar or person.name_en} {email} != stored"
            f" {stored.get('email')}"
        )
    out("directory emails")
    out(f"matched {checked}, mismatch {mismatches}")
    return errors


def check_duplicate_emails(conn, out=print) -> list[str]:
    """No two people may share a personal email."""
    rows = [dict(row) for row in conn.execute("SELECT * FROM faculty")]
    counts = Counter(
        (row.get("email") or "").lower()
        for row in rows
        if row.get("email")
    )
    duplicates = [
        email for email, count in counts.items()
        if count > 1 and email.split("@")[0] not in ROLE_MAILBOXES
    ]
    out("duplicate personal emails")
    out(f"duplicates {len(duplicates)}")
    return [f"shared email: {email}" for email in duplicates]


def check_known_office(conn, out=print) -> list[str]:
    """The known CE card case: رحال has no office; 2214 belongs to الدهلوي."""
    errors = []
    rahal = conn.execute(
        "SELECT username, name_ar, room, email FROM faculty"
        " WHERE name_norm LIKE ?",
        ("%رحال%",),
    ).fetchone()
    dahlawi = conn.execute(
        "SELECT username, name_ar, room FROM faculty WHERE name_norm LIKE ?",
        ("%دهلوي%",),
    ).fetchone()
    if rahal is None or dahlawi is None:
        return ["known office case: one of the two people is missing"]
    if rahal["room"]:
        errors.append(f"known office case: {rahal['name_ar']} has room {rahal['room']}")
    if dahlawi["room"] != "2214":
        errors.append(f"known office case: {dahlawi['name_ar']} has room {dahlawi['room']}")
    out("known office case")
    out(f"  رحال room={rahal['room']}, الدهلوي room={dahlawi['room']}")
    return errors


def check_search_columns(conn, out=print) -> list[str]:
    """Every person must carry the four search columns."""
    errors = []
    rows = [dict(row) for row in conn.execute("SELECT * FROM faculty")]
    for row in rows:
        name = row.get("name_ar") or row.get("name_en") or ""
        if not name:
            errors.append(f"{row.get('username')}: no name")
            continue
        for column in ("name_norm", "name_nospace", "name_latin", "name_latin_nospace"):
            if not row.get(column):
                errors.append(f"{row.get('username')}: {column} is empty")
    buildings = {row.get("building") for row in rows if row.get("building")}
    invalid = sorted(value for value in buildings if value not in {"06", "31"})
    for value in invalid:
        errors.append(f"building not normalized: {value}")
    out("search columns")
    out(f"people {len(rows)}, missing columns {sum(1 for e in errors if 'is empty' in e)}")
    out(f"buildings {sorted(buildings)}")
    return errors
    return errors


def main() -> int:
    conn = database.connect(config.DB_PATH)
    conn.row_factory = database.sqlite3.Row if hasattr(database, "sqlite3") else conn.row_factory
    pages = load_pages()
    directory_rows = load_directory()
    conflicts = load_conflicts()
    errors = []
    errors += check_counts(conn, pages)
    errors += check_list_emails(conn, pages, conflicts)
    errors += check_directory_emails(conn, directory_rows, conflicts)
    errors += check_duplicate_emails(conn)
    errors += check_known_office(conn)
    errors += check_search_columns(conn)
    conn.close()
    print("errors:", len(errors))
    for error in errors[:20]:
        print("  -", error)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

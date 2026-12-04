"""M8: complete and verify the faculty data, in two separate phases.

Phase A compares each department page with the database and INSERTs every person who is
missing (faculty and administrative rows, with or without a profile link). It never
changes, merges, deletes or overwrites an existing row.

Phase B then takes the rows that were already in the database (the backup taken before
Phase A), runs the same email chain and the same office/building rules on them, and
applies the priority rules. Every change is written to data/m8_changes.csv.

Nothing here deletes a person. A person who is no longer on the page is only reported.

    py scripts/m8_sync.py            # run both phases against db/ccis.sqlite
    py scripts/m8_sync.py --report   # print the numbers from the current database only

The raw HTML must already be cached: run scripts/refresh_faculty.py first.
"""

import csv
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import db as database  # noqa: E402
from agent import names  # noqa: E402
from scrapers import base, directory  # noqa: E402
from scrapers.faculty import FacultyRow, parse_list  # noqa: E402
from scrapers.identity import (  # noqa: E402
    EmailHit,
    feminine,
    infer_building,
    learn_first_names,
    learn_room_shapes,
    match_directory,
    normalize_building,
    prefer,
    valid_email,
)
from scrapers.profiles import ParseError, parse_profile  # noqa: E402
from scrapers.sources import FACULTY_LISTS  # noqa: E402

CACHE = ROOT / "db" / "cache"
DATA = ROOT / "data"
BACKUP = ROOT / "db" / "backup_before_M8.sqlite"
DEPARTMENTS = ("CE", "CS", "IT", "SE", "IS")

CHANGES_CSV = DATA / "m8_changes.csv"
CONFLICTS_CSV = DATA / "email_conflicts.csv"
DIRECTORY_ONLY_CSV = DATA / "directory_only.csv"
UNRESOLVED_CSV = DATA / "faculty_unresolved.csv"
OFFICES_CSV = DATA / "offices_review.csv"
NOT_ON_PAGE_CSV = DATA / "not_on_page.csv"

MAX_PROFILE_FETCHES = 40
MAX_DIRECTORY_SEARCHES = 60
DIRECTORY_PAGES = 12

LIST_URLS = {source.department: source.url for source in FACULTY_LISTS}

# A department or role mailbox, never a person's own address.
ROLE_MAILBOXES = frozenset(
    {
        "info",
        "admin",
        "office",
        "dept",
        "department",
        "support",
        "help",
        "contact",
        "webmaster",
        "noreply",
        "no-reply",
        "faculty",
        "staff",
        "secretary",
        "ccis",
        "cs",
        "it",
        "se",
        "is",
    }
)


def now() -> str:
    """The timestamp written to new rows."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Subject:
    """One person the email chain runs for."""

    name: str
    username: str | None
    department: str
    list_email: str | None = None
    list_row: FacultyRow | None = None
    db_row: dict | None = None
    rank: str | None = None

    @property
    def row_text(self) -> str:
        """The words the feminine-wording rule reads."""
        return f"{self.name} {self.rank or ''}"


@dataclass
class Resolved:
    """Everything one person's email resolution produced."""

    hit: EmailHit
    directory_row: object | None = None
    profile: object | None = None
    sources: dict[str, str] = field(default_factory=dict)
    search_url: str | None = None


class Budget:
    """Counts the live requests the milestone allows."""

    def __init__(self) -> None:
        self.profiles = 0
        self.searches = 0

    def spend_profile(self) -> bool:
        if self.profiles >= MAX_PROFILE_FETCHES:
            return False
        self.profiles += 1
        return True

    def spend_search(self) -> bool:
        if self.searches >= MAX_DIRECTORY_SEARCHES:
            return False
        self.searches += 1
        return True


def is_role_mailbox(email: str, username: str | None = None, name: str = "") -> bool:
    """True for a known department or role mailbox, never a person's address."""
    local = (email or "").split("@")[0].lower().strip()
    if not local:
        return False
    if username and local == username.lower():
        return False
    return local in ROLE_MAILBOXES


def load_pages() -> dict[str, list[FacultyRow]]:
    """Parse the five cached department pages."""
    pages: dict[str, list[FacultyRow]] = {}
    for source in FACULTY_LISTS:
        path = CACHE / f"{source.id}.html"
        if not path.exists():
            raise SystemExit(f"missing cached page {path}; run scripts/refresh_faculty.py")
        pages[source.department] = parse_list(
            path.read_text(encoding="utf-8"), source.department, source.url
        )
    return pages


def load_directory(conn) -> tuple[list, list]:
    """Parse the cached directory pages into directory_people; return (main, branch)."""
    main: list = []
    branch: list = []
    for page in range(DIRECTORY_PAGES):
        path = CACHE / f"dir_main_p{page}.html"
        if path.exists():
            main.extend(directory.parse_rows(path.read_text(encoding="utf-8"), "main"))
    path = CACHE / "dir_branch_p0.html"
    if path.exists():
        branch.extend(directory.parse_rows(path.read_text(encoding="utf-8"), "branch"))
    stamp = now()
    with conn:
        conn.execute("DELETE FROM directory_people")
        for person in main + branch:
            conn.execute(
                "INSERT OR IGNORE INTO directory_people (identity, username, node_id, name_ar,"
                " name_en, name_norm, rank, job_title, email, gender, college, profile_url,"
                " scraped_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    person.identity,
                    person.username,
                    person.node_id,
                    person.name_ar,
                    person.name_en,
                    person.name_norm,
                    person.rank,
                    person.job_title,
                    person.email,
                    person.gender,
                    person.college,
                    person.profile_url,
                    stamp,
                ),
            )
    return main, branch


def profile_index() -> dict[str, Path]:
    """Every cached profile, keyed by lowercase username."""
    index: dict[str, Path] = {}
    for path in CACHE.glob("fac_profile_*.html"):
        username = path.stem[len("fac_profile_"):]
        index[username.lower()] = path
    return index


def read_profile(index: dict[str, Path], username: str | None):
    """Parse a cached profile for this exact person, or return None."""
    if not username:
        return None
    path = index.get(username.lower())
    if path is None:
        return None
    url = f"https://faculty.ksu.edu.sa/ar/{username}"
    try:
        return parse_profile(path.read_text(encoding="utf-8"), url)
    except ParseError:
        return None


def live_profile(username: str | None, budget: Budget):
    """Fetch one profile page when the budget allows, and parse it."""
    if not username or username.startswith("nolink:") or not budget.spend_profile():
        return None
    url = f"https://faculty.ksu.edu.sa/ar/{username}"
    try:
        fetched = base.fetch(f"fac_profile_{username}", url, force=False)
        return parse_profile(fetched.html, url)
    except (base.ScrapeError, ParseError):
        return None


def _cached_search(url: str) -> str | None:
    """A cached directory search page for this exact URL, if one exists."""
    for meta in CACHE.glob("dir_search_*.json"):
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("url") != url:
            continue
        html = meta.with_suffix(".html")
        if html.exists():
            return html.read_text(encoding="utf-8")
    return None


def directory_search(name: str, budget: Budget):
    """Ask the directory's own search for a name, or return ([], None) when out of budget."""
    if not name or not budget.spend_search():
        return [], None
    url = directory.search_url(name)
    html = _cached_search(url)
    if html is None:
        key = "dir_search_" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
        try:
            html = base.fetch(key, url, force=False).html
        except base.ScrapeError:
            return [], url
    return directory.parse_rows(html), url


def resolve(
    subject: Subject,
    directory_rows: list,
    index: dict[str, Path],
    budget: Budget,
) -> Resolved:
    """Run the email chain for one person and keep every explicit source for the audit.

    The chain stops at the first hit, in the documented order: directory match, list mailto,
    profile page, directory name search, username rule. The username rule is tried only after
    the name search, so a real profile username never short-circuits the search.
    """
    directory_row, _detail = match_directory(subject.name, subject.username, directory_rows)
    profile = read_profile(index, subject.username)
    sources: dict[str, str] = {}
    if directory_row is not None and valid_email(getattr(directory_row, "email", None)):
        sources["directory"] = valid_email(directory_row.email)
    if valid_email(subject.list_email):
        sources["list"] = valid_email(subject.list_email)
    if profile is not None and valid_email(profile.email):
        sources["profile"] = valid_email(profile.email)

    search_url = None
    if "directory" in sources:
        hit = EmailHit(sources["directory"], "directory", "directory username")
    elif "list" in sources:
        hit = EmailHit(sources["list"], "list", "mailto on the list page")
    elif "profile" in sources:
        hit = EmailHit(sources["profile"], "profile", "cached profile page")
    else:
        hit = EmailHit(None, None)
        if subject.username and not subject.username.startswith("nolink:"):
            fetched_profile = live_profile(subject.username, budget)
            if fetched_profile is not None and valid_email(fetched_profile.email):
                profile = fetched_profile
                sources["profile"] = valid_email(fetched_profile.email)
                hit = EmailHit(sources["profile"], "profile", "profile page (fetched)")
        if hit.email is None:
            queries = [subject.name]
            english = subject.list_row.name_en if subject.list_row is not None else None
            if english and english not in queries:
                queries.append(english)
            for query in queries:
                search_rows, search_url = directory_search(query, budget)
                if not search_rows:
                    continue
                found, _reason = match_directory(subject.name, subject.username, search_rows)
                if found is not None and valid_email(getattr(found, "email", None)):
                    directory_row = found
                    sources.setdefault("directory", valid_email(found.email))
                    hit = EmailHit(valid_email(found.email), "directory", "directory name search")
                    break
        if hit.email is None and subject.username and not subject.username.startswith("nolink:"):
            username = subject.username.lower()
            if re.match(r"^[a-z0-9_.\-]+$", username):
                hit = EmailHit(f"{username}@ksu.edu.sa", "username_rule", "username rule")
    return Resolved(hit, directory_row, profile, sources, search_url)


def page_person_for(row: dict, pages: dict[str, list[FacultyRow]]) -> FacultyRow | None:
    """The list-page row for a stored person: same username, else the same name."""
    department = row.get("department")
    username = (row.get("username") or "").lower()
    order = [department, *[item for item in DEPARTMENTS if item != department]]
    for name in order:
        for person in pages.get(name, []):
            if username and username in {person.username.lower(), *person.alt_usernames}:
                return person
    normalized = names.normalize_name(row.get("name_ar") or row.get("name_en") or "")
    for name in order:
        for person in pages.get(name, []):
            if normalized and names.normalize_name(person.name) == normalized:
                return person
    return None


def find_existing(person: FacultyRow, rows: list[dict]) -> dict | None:
    """The stored row this page person already is, by username or exact normalized name."""
    wanted = {person.username.lower(), *person.alt_usernames}
    for row in rows:
        if (row.get("username") or "").lower() in wanted:
            return row
    normalized = names.normalize_name(person.name)
    for row in rows:
        if names.normalize_name(row.get("name_ar") or row.get("name_en") or "") == normalized:
            return row
    return None


def build_values(
    subject: Subject,
    resolved: Resolved,
    first_names,
    shapes,
) -> dict:
    """Every column for one person from the resolved email and the office rules."""
    person = subject.list_row
    profile = resolved.profile
    directory_row = resolved.directory_row
    name = subject.name
    name_ar = (
        person.name_ar
        if person is not None
        else (name if re.search(r"[\u0600-\u06FF]", name) else None)
    )
    name_en = (
        person.name_en
        if person is not None
        else (None if name_ar else name)
    )
    source_building = normalize_building(
        (person.building if person is not None else None)
        or (profile.building if profile is not None else None)
    )
    room = (person.room if person is not None else None) or (
        profile.room if profile is not None else None
    )
    gender = getattr(directory_row, "gender", None) if directory_row is not None else None
    building, inferred, reason = infer_building(
        name, subject.row_text, room, source_building, gender, first_names, shapes
    )
    return {
        "name_ar": name_ar,
        "name_en": name_en,
        "name_norm": names.normalize_name(name_ar or name_en or ""),
        "name_nospace": names.name_nospace(name_ar or name_en or ""),
        "name_latin": names.latin_name(name_ar or name_en or ""),
        "name_latin_nospace": names.latin_nospace(name_ar or name_en or ""),
        "rank": (person.rank if person is not None else None) or subject.rank,
        "building": building,
        "room": room,
        "phone": person.phone if person is not None else None,
        "email": resolved.hit.email,
        "email_source": resolved.hit.source,
        "email_origin": resolved.hit.origin,
        "role": (person.role if person is not None else None) or "faculty",
        "profile_url": (person.profile_url if person is not None else None),
        "list_url": LIST_URLS.get(subject.department),
        "building_inferred": 1 if inferred else 0,
        "building_reason": reason,
    }


INSERT_SQL = (
    "INSERT INTO faculty (username, name_ar, name_en, name_norm, name_nospace, name_latin,"
    " name_latin_nospace, rank, department, building, room, phone, email, email_source,"
    " email_origin, role, profile_url, list_url, building_inferred, building_reason,"
    " scraped_at) VALUES (:username, :name_ar, :name_en, :name_norm, :name_nospace,"
    " :name_latin, :name_latin_nospace, :rank, :department, :building, :room, :phone,"
    " :email, :email_source, :email_origin, :role, :profile_url, :list_url,"
    " :building_inferred, :building_reason, :scraped_at)"
)


def count_department(conn, department: str) -> int:
    """How many stored people a department has."""
    return conn.execute(
        "SELECT COUNT(*) FROM faculty WHERE department = ?", (department,)
    ).fetchone()[0]


def record_conflict(
    conflicts: list[dict],
    phase: str,
    name: str,
    username: str | None,
    department: str,
    resolved: Resolved,
    stored: str = "",
) -> None:
    """Write one row when the explicit email sources disagree."""
    explicit = {key: value for key, value in resolved.sources.items() if value}
    if len(set(explicit.values())) <= 1:
        return
    conflicts.append(
        {
            "phase": phase,
            "person": f"{name} ({username})",
            "department": department,
            "directory": explicit.get("directory", ""),
            "list": explicit.get("list", ""),
            "profile": explicit.get("profile", ""),
            "stored": stored or "",
            "chosen": resolved.hit.email or "",
            "reason": resolved.hit.origin or "unresolved",
        }
    )


def phase_a(
    conn,
    pages: dict[str, list[FacultyRow]],
    directory_rows: list,
    index: dict[str, Path],
    budget: Budget,
    first_names,
    shapes,
    conflicts: list[dict],
    unresolved: list[dict],
) -> dict[str, dict]:
    """Insert every person on the pages who is not in the database yet."""
    summary: dict[str, dict] = {}
    stored = [dict(row) for row in conn.execute("SELECT * FROM faculty")]
    for department in DEPARTMENTS:
        before = count_department(conn, department)
        added: list[dict] = []
        for person in pages[department]:
            if find_existing(person, stored) is not None:
                continue
            subject = Subject(
                name=person.name,
                username=person.username,
                department=department,
                list_email=person.email,
                list_row=person,
                rank=person.rank,
            )
            resolved = resolve(subject, directory_rows, index, budget)
            values = build_values(subject, resolved, first_names, shapes)
            values["username"] = person.username
            values["department"] = department
            values["scraped_at"] = now()
            with conn:
                conn.execute(INSERT_SQL, values)
            stored.append(dict(values))
            added.append(
                {
                    "name": person.name,
                    "username": person.username,
                    "email": resolved.hit.email,
                    "origin": resolved.hit.origin,
                    "role": person.role or "faculty",
                }
            )
            record_conflict(conflicts, "A", person.name, person.username, department, resolved)
            if resolved.hit.email is None:
                unresolved.append(
                    {
                        "name": person.name,
                        "department": department,
                        "username": person.username,
                        "directory_search_url": resolved.search_url
                        or directory.search_url(person.name),
                        "reason": resolved.hit.detail or "no source",
                    }
                )
        after = count_department(conn, department)
        summary[department] = {
            "page": len(pages[department]),
            "before": before,
            "added": len(added),
            "after": after,
            "people": added,
        }
    return summary


def classify_stored(row: dict, resolved: Resolved, list_email: str | None) -> EmailHit:
    """Where a stored email appears to have come from, for the priority rule."""
    email = valid_email(row.get("email"))
    if not email:
        return EmailHit(None, None)
    username = (row.get("username") or "").lower()
    if username and email == f"{username}@ksu.edu.sa" and row.get("email_source") in (
        "derived",
        "derived_unverified",
    ):
        return EmailHit(email, "username_rule")
    if resolved.directory_row is not None and email == valid_email(
        getattr(resolved.directory_row, "email", None)
    ):
        return EmailHit(email, "directory")
    if list_email and email == valid_email(list_email):
        return EmailHit(email, "list")
    if resolved.profile is not None and email == valid_email(resolved.profile.email):
        return EmailHit(email, "profile")
    return EmailHit(email, "unknown")


def phase_b(
    conn,
    backup_rows: list[dict],
    pages: dict[str, list[FacultyRow]],
    directory_rows: list,
    index: dict[str, Path],
    budget: Budget,
    first_names,
    shapes,
    changes: list[dict],
    conflicts: list[dict],
    offices: list[dict],
    unresolved: list[dict],
    not_on_page: list[dict],
) -> dict[str, dict]:
    """Check the rows we already had, apply the priority rules, and log every change."""
    summary: dict[str, dict] = {}
    for department in DEPARTMENTS:
        rows = [row for row in backup_rows if row.get("department") == department]
        stats = {"checked": 0, "email": 0, "room": 0, "building": 0, "conflicts": 0}
        for row in rows:
            stats["checked"] += 1
            person = page_person_for(row, pages)
            stored_name = row.get("name_ar") or row.get("name_en") or ""
            if not names.match_tokens(stored_name):
                stored_name = ""
            name = stored_name or (person.name if person is not None else "")
            if not stored_name and person is not None:
                _update(
                    conn,
                    row["username"],
                    name_ar=person.name_ar,
                    name_en=person.name_en,
                    name_norm=names.normalize_name(person.name),
                    name_nospace=names.name_nospace(person.name),
                    name_latin=names.latin_name(person.name),
                    name_latin_nospace=names.latin_nospace(person.name),
                )
                changes.append(
                    {
                        "person": f"{person.name} ({row.get('username')})",
                        "department": department,
                        "field": "name",
                        "old": "",
                        "new": person.name,
                        "reason": "the stored row had no name; taken from the list page",
                    }
                )
            if person is None:
                not_on_page.append(
                    {
                        "name": stored_name or (row.get("username") or ""),
                        "department": department,
                        "username": row.get("username") or "",
                        "email": row.get("email") or "",
                    }
                )
            subject = Subject(
                name=name,
                username=row.get("username"),
                department=department,
                list_email=person.email if person is not None else None,
                list_row=person,
                db_row=row,
                rank=row.get("rank"),
            )
            resolved = resolve(subject, directory_rows, index, budget)
            record_conflict(
                conflicts, "B", name, row.get("username"), department, resolved,
                row.get("email") or "",
            )
            if len({value for value in resolved.sources.values() if value}) > 1:
                stats["conflicts"] += 1

            stored_hit = classify_stored(row, resolved, subject.list_email)
            best = prefer(stored_hit, resolved.hit)
            stored_email = (row.get("email") or "").lower()
            if (
                best.email
                and best.email != stored_email
                and is_role_mailbox(best.email, row.get("username"), name)
                and not is_role_mailbox(stored_email, row.get("username"), name)
            ):
                best = stored_hit
            if best.email and best.email != stored_email:
                _update(
                    conn,
                    row["username"],
                    email=best.email,
                    email_source=best.source,
                    email_origin=best.origin,
                )
                changes.append(
                    {
                        "person": f"{name} ({row.get('username')})",
                        "department": department,
                        "field": "email",
                        "old": row.get("email") or "",
                        "new": best.email,
                        "reason": f"{best.origin} beats {stored_hit.origin or 'none'}",
                    }
                )
                stats["email"] += 1
            elif best.email:
                fields = {}
                if not row.get("email_origin"):
                    fields["email_origin"] = best.origin or "unknown"
                if best.origin in ("directory", "list", "profile"):
                    if row.get("email_source") != "scraped":
                        fields["email_source"] = "scraped"
                elif best.origin == "username_rule":
                    if row.get("email_source") not in ("derived", "derived_unverified"):
                        fields["email_source"] = "derived"
                if fields:
                    _update(conn, row["username"], **fields)

            page_room = person.room if person is not None else None
            profile_room = resolved.profile.room if resolved.profile is not None else None
            if page_room and page_room != (row.get("room") or None):
                _update(conn, row["username"], room=page_room)
                changes.append(
                    {
                        "person": f"{name} ({row.get('username')})",
                        "department": department,
                        "field": "room",
                        "old": row.get("room") or "",
                        "new": page_room,
                        "reason": "the list page office line",
                    }
                )
                stats["room"] += 1
            elif not (row.get("room") or "") and profile_room:
                _update(conn, row["username"], room=profile_room)
                changes.append(
                    {
                        "person": f"{name} ({row.get('username')})",
                        "department": department,
                        "field": "room",
                        "old": "",
                        "new": profile_room,
                        "reason": "the cached profile office line",
                    }
                )
                stats["room"] += 1
            elif (
                person is not None
                and resolved.profile is not None
                and (row.get("room") or "")
                and not page_room
                and not profile_room
            ):
                # Neither the list page nor this exact person's profile has an office:
                # the stored room came from somewhere else, so it is not kept.
                _update(conn, row["username"], room=None)
                changes.append(
                    {
                        "person": f"{name} ({row.get('username')})",
                        "department": department,
                        "field": "room",
                        "old": row.get("room") or "",
                        "new": "",
                        "reason": "no office on the list page or the exact person's profile",
                    }
                )
                stats["room"] += 1

            values = build_values(subject, resolved, first_names, shapes)
            stored_building = normalize_building(row.get("building"))
            if stored_building and stored_building != (row.get("building") or ""):
                _update(conn, row["username"], building=stored_building)
                changes.append(
                    {
                        "person": f"{name} ({row.get('username')})",
                        "department": department,
                        "field": "building",
                        "old": row.get("building") or "",
                        "new": stored_building,
                        "reason": "normalized to 06 or 31",
                    }
                )
                stats["building"] += 1
            explicit_building = normalize_building(
                (person.building if person is not None else None)
                or (resolved.profile.building if resolved.profile is not None else None)
            )
            if explicit_building:
                if explicit_building != stored_building:
                    if stored_building:
                        offices.append(
                            {
                                "person": f"{name} ({row.get('username')})",
                                "department": department,
                                "building": explicit_building,
                                "room": page_room or profile_room or "",
                                "inferred": "no",
                                "reason": "page",
                                "contradiction": (
                                    f"stored {stored_building}, page says {explicit_building}"
                                ),
                            }
                        )
                    _update(
                        conn,
                        row["username"],
                        building=explicit_building,
                        building_inferred=0,
                        building_reason="page",
                    )
                    changes.append(
                        {
                            "person": f"{name} ({row.get('username')})",
                            "department": department,
                            "field": "building",
                            "old": stored_building or "",
                            "new": explicit_building,
                            "reason": "the list page or the exact person's profile",
                        }
                    )
                    stats["building"] += 1
                    stored_building = explicit_building
            elif not stored_building and values["building"]:
                _update(
                    conn,
                    row["username"],
                    building=values["building"],
                    building_inferred=values["building_inferred"],
                    building_reason=values["building_reason"],
                )
                changes.append(
                    {
                        "person": f"{name} ({row.get('username')})",
                        "department": department,
                        "field": "building",
                        "old": "",
                        "new": values["building"],
                        "reason": values["building_reason"] or "page",
                    }
                )
                stats["building"] += 1
                if values["building_inferred"]:
                    offices.append(
                        {
                            "person": f"{name} ({row.get('username')})",
                            "department": department,
                            "building": values["building"],
                            "room": values["room"] or "",
                            "inferred": "yes",
                            "reason": values["building_reason"] or "",
                            "contradiction": "",
                        }
                    )
            elif stored_building and values["building"] and values["building"] != stored_building:
                offices.append(
                    {
                        "person": f"{name} ({row.get('username')})",
                        "department": department,
                        "building": stored_building,
                        "room": row.get("room") or "",
                        "inferred": "no",
                        "reason": values["building_reason"] or "page",
                        "contradiction": (
                            f"stored {stored_building}, inference {values['building']}"
                        ),
                    }
                )
            if stored_building and feminine(subject.row_text) and stored_building != "06":
                offices.append(
                    {
                        "person": f"{name} ({row.get('username')})",
                        "department": department,
                        "building": stored_building,
                        "room": row.get("room") or "",
                        "inferred": "no",
                        "reason": "feminine wording",
                        "contradiction": "feminine wording but building is not 06",
                    }
                )

            page_role = person.role if person is not None else None
            if page_role and page_role != (row.get("role") or None):
                _update(conn, row["username"], role=page_role)
                changes.append(
                    {
                        "person": f"{name} ({row.get('username')})",
                        "department": department,
                        "field": "role",
                        "old": row.get("role") or "",
                        "new": page_role,
                        "reason": "administrative row on the page",
                    }
                )

            if not best.email and not valid_email(row.get("email")):
                unresolved.append(
                    {
                        "name": name,
                        "department": department,
                        "username": row.get("username"),
                        "directory_search_url": resolved.search_url
                        or directory.search_url(name),
                        "reason": resolved.hit.detail or "no source",
                    }
                )
        summary[department] = stats
    return summary


def _update(conn, username: str, **fields) -> None:
    """Update the named columns of one stored person."""
    columns = ", ".join(f"{column} = :{column}" for column in fields)
    params = dict(fields, username=username)
    with conn:
        conn.execute(f"UPDATE faculty SET {columns} WHERE username = :username", params)


def backfill_names(conn) -> None:
    """Store the search columns for every person, existing rows included."""
    rows = conn.execute("SELECT username, name_ar, name_en FROM faculty").fetchall()
    with conn:
        for row in rows:
            name = row["name_ar"] or row["name_en"] or ""
            conn.execute(
                "UPDATE faculty SET name_norm = ?, name_nospace = ?, name_latin = ?,"
                " name_latin_nospace = ? WHERE username = ?",
                (
                    names.normalize_name(name),
                    names.name_nospace(name),
                    names.latin_name(name),
                    names.latin_nospace(name),
                    row["username"],
                ),
            )


def write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    """Write one report CSV, creating the data directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in columns})


def directory_only(directory_rows: list, pages: dict[str, list[FacultyRow]]) -> list[dict]:
    """Main-college directory people who are on no department page."""
    page_usernames = {
        person.username.lower() for department in DEPARTMENTS for person in pages[department]
    }
    page_names = {
        names.normalize_name(person.name)
        for department in DEPARTMENTS
        for person in pages[department]
    }
    only = []
    for person in directory_rows:
        if person.username and person.username.lower() in page_usernames:
            continue
        if person.name_norm in page_names:
            continue
        only.append(
            {
                "name": person.name_ar or person.name_en or "",
                "username": person.username or "",
                "node_id": person.node_id or "",
                "rank": person.rank or "",
                "email": person.email or "",
                "job_title": person.job_title or "",
                "profile_url": person.profile_url or "",
            }
        )
    return only


def report(conn) -> dict[str, dict]:
    """Per-department numbers read back from the database."""
    result = {}
    for department in DEPARTMENTS:
        rows = [dict(row) for row in conn.execute(
            "SELECT * FROM faculty WHERE department = ?", (department,)
        )]
        origins: dict[str, int] = {}
        for row in rows:
            key = row.get("email_origin") or ("none" if not row.get("email") else "unknown")
            origins[key] = origins.get(key, 0) + 1
        explicit = [row for row in rows if row.get("email_source") == "scraped" and row.get("email")]
        same_as_username = [
            row for row in explicit
            if (row.get("email") or "").lower()
            == f"{(row.get('username') or '').lower()}@ksu.edu.sa"
        ]
        result[department] = {
            "count": len(rows),
            "origins": origins,
            "no_email": sum(1 for row in rows if not row.get("email")),
            "derived": sum(1 for row in rows if row.get("email_origin") == "username_rule"),
            "explicit": len(explicit),
            "same_as_username": len(same_as_username),
            "rooms": sum(1 for row in rows if row.get("room")),
            "buildings": sum(1 for row in rows if row.get("building")),
            "admins": sum(1 for row in rows if row.get("role") == "admin"),
        }
    return result


def main(argv: list[str] | None = None) -> int:
    """Run both phases, write the reports and print the numbers."""
    args = argv if argv is not None else sys.argv[1:]
    conn = database.init_db(config.DB_PATH)

    if "--report" in args:
        for department, stats in report(conn).items():
            print(department, stats)
        conn.close()
        return 0

    pages = load_pages()
    directory_rows, branch_rows = load_directory(conn)
    print(f"directory rows: main {len(directory_rows)}, branch {len(branch_rows)}")
    if not BACKUP.exists():
        raise SystemExit(f"missing backup {BACKUP}")
    backup_conn = database.connect(BACKUP)
    try:
        backup_rows = [dict(row) for row in backup_conn.execute("SELECT * FROM faculty")]
    finally:
        backup_conn.close()

    index = profile_index()
    budget = Budget()
    known = [dict(row) for row in conn.execute("SELECT * FROM faculty")]
    for department in DEPARTMENTS:
        known.extend(
            {
                "name_ar": person.name,
                "building": person.building,
                "room": person.room,
            }
            for person in pages[department]
        )
    first_names = learn_first_names(known)
    shapes = learn_room_shapes(known)

    changes: list[dict] = []
    conflicts: list[dict] = []
    offices: list[dict] = []
    unresolved: list[dict] = []
    not_on_page: list[dict] = []

    phase_a_summary = phase_a(
        conn, pages, directory_rows, index, budget, first_names, shapes,
        conflicts, unresolved,
    )
    phase_b_summary = phase_b(
        conn, backup_rows, pages, directory_rows, index, budget, first_names, shapes,
        changes, conflicts, offices, unresolved, not_on_page,
    )
    backfill_names(conn)

    write_csv(
        CHANGES_CSV,
        ["person", "department", "field", "old", "new", "reason"],
        changes,
    )
    write_csv(
        CONFLICTS_CSV,
        ["phase", "person", "department", "directory", "list", "profile", "stored",
         "chosen", "reason"],
        conflicts,
    )
    write_csv(
        DIRECTORY_ONLY_CSV,
        ["name", "username", "node_id", "rank", "email", "job_title", "profile_url"],
        directory_only(directory_rows, pages),
    )
    write_csv(
        UNRESOLVED_CSV,
        ["name", "department", "username", "directory_search_url", "reason"],
        unresolved,
    )
    write_csv(
        OFFICES_CSV,
        ["person", "department", "building", "room", "inferred", "reason", "contradiction"],
        offices,
    )
    write_csv(
        NOT_ON_PAGE_CSV,
        ["name", "department", "username", "email"],
        not_on_page,
    )

    print("PHASE A - added")
    print("dept  page  before  added  after")
    for department in DEPARTMENTS:
        stats = phase_a_summary[department]
        print(
            f"{department:4}  {stats['page']:4}  {stats['before']:6}  {stats['added']:5}"
            f"  {stats['after']:5}"
        )
        for person in stats["people"]:
            print(
                f"    + {person['name']} | {person['username']} | {person['origin']}"
                f" | {person['email'] or '-'}"
            )

    print("PHASE B - checked and changed")
    print("dept  checked  email  room  building  conflicts")
    for department in DEPARTMENTS:
        stats = phase_b_summary[department]
        print(
            f"{department:4}  {stats['checked']:7}  {stats['email']:5}  {stats['room']:4}"
            f"  {stats['building']:8}  {stats['conflicts']:9}"
        )

    print("FINAL - per department")
    print("dept  people  no_email  directory  list  profile  username_rule  rooms  buildings  admins")
    for department, stats in report(conn).items():
        origins = stats["origins"]
        print(
            f"{department:4}  {stats['count']:6}  {stats['no_email']:8}"
            f"  {origins.get('directory', 0):9}  {origins.get('list', 0):4}"
            f"  {origins.get('profile', 0):7}  {origins.get('username_rule', 0):13}"
            f"  {stats['rooms']:5}  {stats['buildings']:9}  {stats['admins']:6}"
        )
    print(f"profile requests: {budget.profiles}, directory searches: {budget.searches}")
    print(
        f"changes: {len(changes)}, conflicts: {len(conflicts)}, "
        f"unresolved: {len(unresolved)}, not on page: {len(not_on_page)}"
    )
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

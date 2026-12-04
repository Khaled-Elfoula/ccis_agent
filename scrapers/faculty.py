"""Parse the CCIS faculty list pages into one row per person (spec.md sections 7, 8, 11).

The five pages do not share a layout: CE is a stack of cards grouped in sections, CS
and IT are one table per rank, SE is a single table whose rank sections are rows, and
IS is a single table with a rank column. One generic extractor reads a *person block*
- a table row, a card or a list item - and fills the same fields for every layout.

A block always yields a name. The email is read from a mailto link first, then from an
email-like value in an attribute (alt, title, data-*, href) or inline script near the
email icon, and only then from the visible text. A person block with an icon and no
address anywhere in the HTML gets no email; an address is never built from a name.
"""

import logging
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

from agent.names import normalize_name
from scrapers.ccis import ParseError
from scrapers.sources import username_from_url

logger = logging.getLogger(__name__)

RANKS = ("أستاذ مشارك", "أستاذ مساعد", "أستاذ", "محاضر", "معيد", "مدرس")
# Section headings, as the five pages write them, mapped to the rank they announce.
RANK_HEADINGS = {
    "الأساتذة": "أستاذ",
    "الأساتذة المشاركون": "أستاذ مشارك",
    "الأساتذة المساعدون": "أستاذ مساعد",
    "المحاضرون": "محاضر",
    "المعيدون": "معيد",
    "المحاضرون والمعيدون": "محاضر",
    "الأساتذة | الأساتذة المشاركون | الأساتذة المساعدون | المحاضرون": None,
}
# Card sections on the CE page carry the rank in the container id.
SECTION_IDS = {
    "prof": "أستاذ",
    "assoc-prof": "أستاذ مشارك",
    "asst-prof": "أستاذ مساعد",
    "Lecturers": "محاضر",
    "ta": "معيد",
    "admin": None,
}
ADMIN_SECTION = "admin"
ADMIN_WORDS = re.compile(r"سكرتير|سكرتيرة|رئيس القسم|مساعدة رئيس|مساعد رئيس|الشؤون الإدارية")
ADMIN_RANKS = frozenset({"رئيس القسم", "مساعدة رئيس القسم", "سكرتير القسم", "سكرتيرة القسم للطالبات"})
NO_VALUE = re.compile(r"لا\s*يوجد|غير\s*محدد|^_+$")
OFFICE_LABELLED = re.compile(
    r"(?:مكتب|كتب)\s*:?\s*([0-9A-Za-z\u0600-\u06FF]+)\s*\|\s*([0-9A-Za-z\u0600-\u06FF]+)"
)
OFFICE_BARE = re.compile(r"(?<![\w])([0-9A-Za-z]{1,8})\|([0-9A-Za-z]{1,8})(?![\w])")
OFFICE_COMPACT = re.compile(r"(?<![\w])([0-9]{1,2})([A-Za-z][0-9]{1,3})(?![\w])")
OFFICE_LETTER = re.compile(r"(?:مكتب|كتب)\s*([\u0600-\u06FF])\s*(\d{2,4})")
OFFICE_BUILDING_ONLY = re.compile(r"(?:مكتب|كتب)\s*:?\s*(\d{1,2})\s*\|")
OFFICE_LABELS = frozenset({"هاتف", "جوال", "تحويلة", "تحويله", "مكتب", "كتب", "الهاتف", "لا", "يوجد"})
SECTION_MARKERS = ("هيئة التدريس", "هيئة تدريس", "قسم ", "الأقسام", "الدرجة العلمية")
PHONE_LABELLED = re.compile(r"(?:هاتف|جوال|تحويلة|تحويله)\s*:?\s*([+\d][\d\s-]{4,})")
PHONE_BARE = re.compile(r"^\+?\d{6,10}$")
ROOM_LABELLED = re.compile(r"(?:مكتب|كتب)\s*(\d+[A-Za-z]?)")
ROOM_LETTER_LABELLED = re.compile(r"(?:مكتب|كتب)\s*([\u0600-\u06FF])\s*(\d{2,4})")
ARABIC_CHAR = re.compile(r"[\u0600-\u06FF]")
NON_ARABIC = re.compile(r"[^\u0600-\u06FF\s]+")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
TITLE_FRAGMENT = re.compile(r"^(?:أ\.?|د\.?|أ\.د\.?|م\.?|أ\.م\.?)$")
HEADER_NAMES = frozenset(
    {
        "الاسم",
        "الإسم",
        "اسم",
        "name",
        "القسم",
        "للتواصل",
        "هاتف",
        "الهاتف",
        "المكتب",
        "البريد",
        "الدرجة العلمية",
        "الدرجة العلميه",
        "العنوان",
    }
)
FORMER_HEADING = re.compile(r"سابق")


@dataclass
class FacultyRow:
    """One person as shown on a department list page."""

    username: str
    name: str
    department: str
    profile_url: str | None
    list_url: str
    rank: str | None = None
    building: str | None = None
    room: str | None = None
    phone: str | None = None
    email: str | None = None
    role: str | None = None
    email_location: str | None = None
    section: str | None = None
    alt_usernames: tuple[str, ...] = ()

    @property
    def name_ar(self) -> str | None:
        """The name when it is written in Arabic."""
        return self.name if ARABIC_CHAR.search(self.name) else None

    @property
    def name_en(self) -> str | None:
        """The name when it is written in Latin script."""
        return None if ARABIC_CHAR.search(self.name) else self.name

    @property
    def name_norm(self) -> str:
        """Normalized name for matching."""
        return normalize_name(self.name)


ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def _normalize_building(value: str | None) -> str | None:
    """Buildings are written 06, 6, ٣١ and 31 on the pages; store 06 and 31."""
    if not value:
        return None
    value = value.strip().translate(ARABIC_DIGITS)
    return f"0{value}" if value.isdigit() and len(value) == 1 else value



def parse_office(text: str) -> tuple[str | None, str | None]:
    """Read a building and room out of '31|2115' style text, in either order.

    Accepts the page's typo 'كتب' for 'مكتب', a letter before the room number
    ('مكتب أ 085'), a compact '6T40', and a building with no room ('مكتب: 31|').
    """
    text = text or ""
    match = OFFICE_LABELLED.search(text) or OFFICE_BARE.search(text)
    if match is not None:
        first, second = match.group(1), match.group(2)
        if second in OFFICE_LABELS:
            return (_normalize_building(first), None) if first not in OFFICE_LABELS else (None, None)
        if first in OFFICE_LABELS:
            return (_normalize_building(second), None) if second not in OFFICE_LABELS else (None, None)
        if first.isdigit() and not second.isdigit():
            return _normalize_building(first), second
        if second.isdigit() and not first.isdigit():
            return _normalize_building(second), first
        return _normalize_building(first), second

    letter = OFFICE_LETTER.search(text)
    if letter is not None:
        return None, f"{letter.group(1)}{letter.group(2)}"

    compact = OFFICE_COMPACT.search(text)
    if compact is not None:
        return _normalize_building(compact.group(1)), compact.group(2)

    building_only = OFFICE_BUILDING_ONLY.search(text)
    if building_only is not None:
        return _normalize_building(building_only.group(1)), None

    letter_room = ROOM_LETTER_LABELLED.search(text)
    if letter_room is not None:
        return None, f"{letter_room.group(1)}{letter_room.group(2)}"

    room = ROOM_LABELLED.search(text)
    if room is not None:
        value = room.group(1)
        # A one- or two-digit number after 'مكتب' is a building, not a room.
        if value.isdigit() and len(value) <= 2:
            return _normalize_building(value), None
        return None, value
    return None, None


def parse_phone(text: str) -> str | None:
    """Read a phone or extension, ignoring 'لا يوجد' and empty markers."""
    text = (text or "").strip()
    if not text or NO_VALUE.search(text):
        return None
    match = PHONE_LABELLED.search(text)
    if match:
        digits = re.sub(r"\D", "", match.group(1))
        return digits or None
    return re.sub(r"\D", "", text) if PHONE_BARE.match(text) else None


def parse_rank(text: str) -> str | None:
    """Find an academic rank in a cell, preferring the longer titles."""
    for rank in RANKS:
        if rank in (text or ""):
            return rank
    return None


def _clean_text(value: str) -> str:
    """Collapse whitespace in one cell or card label."""
    return re.sub(r"\s+", " ", value or "").strip()


def _clean_name(value: str) -> str:
    """Tidy a name cell: collapse spaces and rejoin a title split from its dot.

    SE writes the title in its own cell ('د' then '. عهود ...'), so 'د . عهود' becomes
    'د. عهود' and a name that is only punctuation is dropped.
    """
    text = _clean_text(value)
    text = re.sub(r"\s+\.\s*", ". ", text)
    text = re.sub(r"^[\s.،,;:·\-]+", "", text)
    return _clean_text(text)


def _heading_rank(tag) -> str | None:
    """Read the rank from the closest section heading above a table."""
    for previous in tag.find_all_previous(["h2", "h3", "h4"]):
        text = _clean_text(NON_ARABIC.sub(" ", previous.get_text(" ", strip=True)))
        if text in RANK_HEADINGS:
            return RANK_HEADINGS[text]
    return None


def _cell_phone(cells) -> str | None:
    """Take the first cell that holds a phone number or extension."""
    for cell in cells:
        phone = parse_phone(cell.get_text(" ", strip=True))
        if phone:
            return phone
    return None


def _mailto_email(href: str | None) -> str | None:
    """Read a real mailto address, ignoring the page's share link."""
    if not href or not str(href).lower().startswith("mailto:"):
        return None
    address = str(href)[7:].split("?", 1)[0].strip()
    return address.lower() if "@" in address else None


def _email_username(email: str | None) -> str | None:
    """Derive a stable username from an email local part."""
    if not email or "@" not in email:
        return None
    local = re.sub(r"[^A-Za-z0-9_.-]", "", email.split("@", 1)[0])
    return local.lower() or None


def _synthetic_username(department: str, name: str) -> str:
    """A stable key for a person the page lists without a profile link or email."""
    slug = re.sub(r"\s+", "-", normalize_name(name)).strip("-") or "unknown"
    return f"nolink:{department.lower()}:{slug}"


def _name_like(text: str) -> bool:
    """True when a link's text is a real name and not a stray dot or a title."""
    text = _clean_name(text)
    if not text or text in HEADER_NAMES:
        return False
    if TITLE_FRAGMENT.match(text):
        return False
    return bool(ARABIC_CHAR.search(text) or re.search(r"[A-Za-z]{2,}", text))


def _usernames(block) -> tuple[str, ...]:
    """Every profile username a person block links to, lowercased.

    SE sometimes wraps one person in two links (a stray '.' link and the real name); all of
    them identify the same person, so identity matching uses the whole set.
    """
    found = {
        username_from_url(anchor["href"]).lower()
        for anchor in block.find_all("a", href=True)
        if username_from_url(anchor["href"])
    }
    return tuple(sorted(found))


def _profile_links(block) -> list:
    """Every anchor in a block that points at a faculty profile."""
    return [
        anchor
        for anchor in block.find_all("a", href=True)
        if username_from_url(anchor["href"])
    ]


def _profile_link(block):
    """The profile link that carries the person's name, preferring a real name."""
    links = _profile_links(block)
    for anchor in links:
        if _name_like(anchor.get_text(" ", strip=True)):
            return anchor
    return links[0] if links else None


def _mail_link(block):
    """The first anchor in a block that holds a real mailto address."""
    for anchor in block.find_all("a", href=True):
        if _mailto_email(anchor["href"]) is not None:
            return anchor
    return None


def _attribute_email(block) -> str | None:
    """An email-like value in an attribute or inline script near the block's icon."""
    for tag in block.find_all(True):
        for value in tag.attrs.values():
            if isinstance(value, str):
                match = EMAIL_RE.search(value)
                if match:
                    return match.group(0).lower()
    for script in block.find_all("script"):
        match = EMAIL_RE.search(script.get_text(" ", strip=True))
        if match:
            return match.group(0).lower()
    return None


def _text_email(block) -> str | None:
    """An email-like string in the block's visible text."""
    match = EMAIL_RE.search(block.get_text(" ", strip=True))
    return match.group(0).lower() if match else None


def _email_icon(block) -> bool:
    """True when the block shows an email icon, with or without an address."""
    for image in block.find_all("img"):
        label = " ".join(
            str(image.get(name) or "") for name in ("src", "alt", "title")
        ).lower()
        if "mail" in label or "email" in label or "بريد" in label:
            return True
    return False


def _email_and_location(block, mail_link) -> tuple[str | None, str]:
    """Resolve a block's email and say where it came from."""
    email = _mailto_email(mail_link["href"] if mail_link is not None else None)
    if email:
        return email, "mailto"
    email = _attribute_email(block)
    if email:
        return email, "attribute"
    email = _text_email(block)
    if email:
        return email, "text"
    return None, "icon" if _email_icon(block) else "none"


def _section_of(tag) -> tuple[str | None, str | None]:
    """The section id and visible heading a card sits under."""
    for parent in tag.parents:
        if getattr(parent, "name", None) != "div":
            continue
        section_id = parent.get("id")
        if section_id:
            return section_id, _clean_text(parent.get_text(" ", strip=True))[:40]
    return None, None


def _rank_from_text(text: str) -> str | None:
    """Read the academic rank out of a card, ignoring the admin title after it."""
    head = _clean_text(text).split("·", 1)[0]
    return parse_rank(head) or parse_rank(text)


def _table_rows(table, department: str, list_url: str) -> list[FacultyRow]:
    """Read every person row of one table, including rows with no profile link."""
    rows: list[FacultyRow] = []
    rank = _heading_rank(table)
    role = None
    former = False
    for tr in table.find_all("tr"):
        cells = tr.find_all(["td", "th"])
        if not cells:
            continue
        texts = [_clean_text(cell.get_text(" ", strip=True)) for cell in cells]
        joined = " ".join(texts).strip()
        if not joined:
            continue
        if FORMER_HEADING.search(joined):
            former = True
            continue
        if former:
            continue

        # A one-cell row announces a rank section; it is not a person.
        if len(cells) == 1:
            section = _clean_text(NON_ARABIC.sub(" ", joined))
            if section in RANK_HEADINGS:
                rank = RANK_HEADINGS[section]
                role = "admin" if ADMIN_WORDS.search(section) else None
                continue

        if all(text in HEADER_NAMES for text in texts if text):
            continue
        if texts[0] in HEADER_NAMES:
            continue

        link = _profile_link(tr)
        mail_link = _mail_link(tr)
        name = _clean_name(texts[0]) if texts else ""
        if not _name_like(name) and link is not None:
            name = _clean_name(link.get_text(" ", strip=True))
        if not _name_like(name):
            continue
        if name in RANK_HEADINGS or any(marker in name for marker in SECTION_MARKERS):
            continue

        email, location = _email_and_location(tr, mail_link)
        username = _row_username(link, mail_link) or _synthetic_username(department, name)
        row_rank = rank
        for text in texts:
            cell_rank = parse_rank(text)
            if cell_rank:
                row_rank = cell_rank
                break
        building, room = parse_office(joined)
        rows.append(
            FacultyRow(
                username=username,
                name=name,
                department=department,
                profile_url=link["href"] if link is not None else None,
                list_url=list_url,
                rank=row_rank,
                building=building,
                room=room,
                phone=_cell_phone(cells),
                email=email,
                role=_role_of(joined, role),
                email_location=location,
                section=None,
                alt_usernames=_usernames(tr),
            )
        )
    return rows


def _role_of(text: str, section_role: str | None) -> str | None:
    """A row is administrative when its section or its own title says so."""
    if section_role == "admin":
        return "admin"
    if ADMIN_WORDS.search(text or ""):
        return "admin"
    return None


def _find_card(link):
    """Find the full card around a link, even when it has no office line."""
    card = link.find_parent("div", attrs={"style": re.compile(r"background-color:\s*#ffffff")})
    return card if card is not None else _card_container(link)


def _card_container(link):
    """Walk up from a link to the card that holds its office line."""
    node = link
    for _ in range(6):
        node = node.parent
        if node is None:
            return None
        text = node.get_text(" ", strip=True)
        if "مكتب" in text or "كتب" in text or "تحويلة" in text or "تحويله" in text:
            return node
    return None


def _card_name(card, profile_link) -> str:
    """Read a card's name from its profile link or its name span."""
    if profile_link is not None:
        name = _clean_name(profile_link.get_text(" ", strip=True))
        if _name_like(name):
            return name
    tag = card.select_one("span[style*='color:#1a1f2b']")
    if tag is not None:
        name = _clean_name(tag.get_text(" ", strip=True))
        if _name_like(name):
            return name
    for tag in card.find_all(["b", "strong", "span"]):
        text = _clean_name(tag.get_text(" ", strip=True))
        if (
            _name_like(text)
            and "@" not in text
            and "مكتب" not in text
            and "تحويلة" not in text
            and "تحويله" not in text
            and parse_rank(text) is None
        ):
            return text
    return ""


def _card_rows(soup: BeautifulSoup, department: str, list_url: str) -> list[FacultyRow]:
    """Read the card layout used by the CE page (no tables, one card per person)."""
    rows: list[FacultyRow] = []
    cards = []
    for div in soup.find_all("div", attrs={"style": re.compile(r"background-color")}):
        if div not in cards:
            cards.append(div)
    for card in cards:
        profile_link = _profile_link(card)
        mail_link = _mail_link(card)
        if profile_link is None and mail_link is None:
            continue
        name = _card_name(card, profile_link)
        if not _name_like(name):
            continue
        section_id, section_text = _section_of(card)
        email, location = _email_and_location(card, mail_link)
        text = card.get_text(" ", strip=True)
        building, room = parse_office(text)
        rows.append(
            FacultyRow(
                username=_row_username(profile_link, mail_link)
                or _synthetic_username(department, name),
                name=name,
                department=department,
                profile_url=profile_link["href"] if profile_link is not None else None,
                list_url=list_url,
                rank=_rank_from_text(text),
                building=building,
                room=room,
                phone=parse_phone(text),
                email=email,
                role=_role_of(text, section_id),
                email_location=location,
                section=section_text,
                alt_usernames=_usernames(card),
            )
        )
    return rows


def _row_username(link, mail_link) -> str | None:
    """Prefer the profile username, then the email local part."""
    if link is not None:
        username = username_from_url(link["href"])
        if username:
            return username
    return _email_username(_mailto_email(mail_link["href"] if mail_link is not None else None))


def _fill_missing(target: FacultyRow, source: FacultyRow) -> None:
    """Fill a duplicate's missing fields without overwriting a real value."""
    for field in ("rank", "building", "room", "phone", "profile_url", "section"):
        if not getattr(target, field) and getattr(source, field):
            setattr(target, field, getattr(source, field))
    if not target.email and source.email:
        target.email = source.email
        target.email_location = source.email_location
    if source.role == "admin":
        target.role = "admin"
    target.alt_usernames = tuple(sorted(set(target.alt_usernames) | set(source.alt_usernames)))


def _dedupe(rows: list[FacultyRow]) -> list[FacultyRow]:
    """Keep one row per username or name, filling a missing value from a duplicate."""
    by_username: dict[str, FacultyRow] = {}
    by_name: dict[str, FacultyRow] = {}
    synthetic_counts: dict[str, int] = {}
    for row in rows:
        name_key = normalize_name(row.name)
        same_name = by_name.get(name_key)
        if same_name is not None:
            if same_name.profile_url and not row.profile_url:
                _fill_missing(same_name, row)
                continue
            if row.profile_url and not same_name.profile_url:
                _fill_missing(row, same_name)
                by_username.pop(same_name.username.lower(), None)
                by_name[name_key] = row
                by_username[row.username.lower()] = row
                continue
            _fill_missing(same_name, row)
            continue

        key = row.username.lower()
        existing = by_username.get(key)
        if existing is None:
            by_username[key] = row
            by_name[name_key] = row
            continue
        if existing.username.startswith("nolink:") and not row.username.startswith("nolink:"):
            by_username[key] = row
            by_name[name_key] = row
            _fill_missing(row, existing)
            continue
        if row.username.startswith("nolink:") and not existing.username.startswith("nolink:"):
            _fill_missing(existing, row)
            continue
        if row.username.startswith("nolink:") and existing.username.startswith("nolink:"):
            count = synthetic_counts.get(key, 1) + 1
            synthetic_counts[key] = count
            row.username = f"{row.username}-{count}"
            by_username[row.username.lower()] = row
            by_name[name_key] = row
            continue
        _fill_missing(existing, row)
    return list(by_username.values())


def parse_list(html: str, department: str, list_url: str) -> list[FacultyRow]:
    """Parse one faculty list page, raising ParseError when nothing was found."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[FacultyRow] = []
    for table in soup.find_all("table"):
        rows.extend(_table_rows(table, department, list_url))
    if not rows:
        rows = _card_rows(soup, department, list_url)
    rows = _dedupe(rows)
    if not rows:
        raise ParseError(f"no faculty rows found on {list_url}")
    return rows

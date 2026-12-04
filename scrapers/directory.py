"""Parse KSU's official faculty directory (faculty.ksu.edu.sa/ar/faculty).

The directory is one row per person (div.professor) with a name, an academic degree, a
hidden job title, an email written as text and a profile link. A person without a photo
shows one of two stock images, which is the only gender signal the directory gives.

The list is filtered by college: 10 is the main CCIS college and 592 is its Al-Muzahimiyah
branch, which is a different college and is counted separately.
"""

import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

from agent.names import normalize_name

DIRECTORY_URL = "https://faculty.ksu.edu.sa/ar/faculty"
COLLEGE_MAIN = "10"
COLLEGE_BRANCH = "592"
ITEMS_PER_PAGE = 50

TOTAL_RE = re.compile(r"من\s*أصل\s*([\d,]+)")
NODE_RE = re.compile(r"/(?:ar|en)/node/(\d+)")
USERNAME_RE = re.compile(r"/(?:ar|en)/([A-Za-z0-9_.\-]+)")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
GENDER_MALE = "default_image_male"
GENDER_FEMALE = "default_image_female"

TOTAL_RE = re.compile(r"من\s*أصل(?:<[^>]*>|\s)*([\d,]+)")
@dataclass
class DirectoryPerson:
    """One row of the official directory."""

    username: str | None
    node_id: str | None
    name_ar: str | None
    name_en: str | None
    rank: str | None
    job_title: str | None
    email: str | None
    gender: str | None
    profile_url: str | None
    college: str = "main"

    @property
    def name_norm(self) -> str:
        """Normalized name for matching."""
        return normalize_name(self.name_ar or self.name_en or "")

    @property
    def identity(self) -> str:
        """A stable key for this directory row."""
        return self.username or (f"node:{self.node_id}" if self.node_id else self.name_norm)


def profile_key(href: str) -> tuple[str | None, str | None, str | None]:
    """Read (username, node_id, profile_url) from a directory profile link."""
    href = (href or "").strip()
    if not href:
        return None, None, None
    node = NODE_RE.search(href)
    if node:
        return None, node.group(1), href
    match = USERNAME_RE.search(href)
    if match:
        username = match.group(1).strip(".-_").lower() or None
        return username, None, href
    return None, None, href


def decode_email_text(text: str | None) -> str | None:
    """Decode the directory's anti-spam spelling of an address.

    The page writes some addresses as 'malsabaan at ksu dot edu dot sa' or 'mohalzaid ksu
    edu sa', and some as the bare local part. This decodes those spellings; it never guesses
    a local part that the page does not show.
    """
    text = re.sub(r"\s+", " ", (text or "")).strip().lower()
    if not text:
        return None
    # Dashes are separators the page inserts around 'at' and 'dot'.
    text = re.sub(r"\s*[-\u2013\u2014]\s*", " ", text)
    if "@" in text:
        return text if EMAIL_RE.fullmatch(text) else None
    tokens = [token for token in text.split() if token not in {"-", ".", ""}]
    if "at" in tokens:
        index = tokens.index("at")
        local = "".join(tokens[:index])
        domain = ".".join(token for token in tokens[index + 1 :] if token != "dot")
        return f"{local}@{domain}" if local and domain else None
    if len(tokens) > 3 and tokens[-3:] == ["ksu", "edu", "sa"]:
        return "".join(tokens[:-3]) + "@ksu.edu.sa"
    local = "".join(tokens)
    return f"{local}@ksu.edu.sa" if local else None
    local = "".join(tokens)
    return f"{local}@ksu.edu.sa" if local else None


def parse_email(text: str | None) -> str | None:
    """Read an email the directory shows as text, decoding its anti-spam spelling."""
    return decode_email_text(text)


def _clean(text: str | None) -> str:
    """Collapse whitespace."""
    return re.sub(r"\s+", " ", text or "").strip()


def parse_rows(html: str, college: str = "main") -> list[DirectoryPerson]:
    """Read every person row of one directory page."""
    soup = BeautifulSoup(html, "lxml")
    people: list[DirectoryPerson] = []
    for row in soup.select("div.views-row, div.professor"):
        name_tag = row.select_one("h2.professor_name")
        if name_tag is None:
            continue
        link = name_tag.find("a", href=True)
        name = _clean(name_tag.get_text(" ", strip=True))
        if not name:
            continue
        username, node_id, profile_url = profile_key(link["href"] if link else "")
        degree = row.select_one("p.professor_academic_degree")
        job = row.select_one("p.professor_job_title")
        mail = row.select_one("a.professor_mail")
        email = parse_email(mail.get_text(" ", strip=True)) if mail is not None else None
        if email is None and mail is not None:
            email = parse_email(mail.get("href", "").replace("mailto:", ""))
        gender = None
        image = row.find("img")
        if image is not None:
            source = str(image.get("src") or "")
            if GENDER_FEMALE in source:
                gender = "female"
            elif GENDER_MALE in source:
                gender = "male"
        people.append(
            DirectoryPerson(
                username=username,
                node_id=node_id,
                name_ar=name if re.search(r"[\u0600-\u06FF]", name) else None,
                name_en=None if re.search(r"[\u0600-\u06FF]", name) else name,
                rank=_clean(degree.get_text(" ", strip=True)) if degree is not None else None,
                job_title=_clean(job.get_text(" ", strip=True)) if job is not None else None,
                email=email,
                gender=gender,
                profile_url=profile_url,
                college=college,
            )
        )
    return people


def printed_total(html: str) -> int | None:
    """The total the page prints ('... نتيجة من أصل 409').

    The number sits inside a span, so the tags between the words are skipped.
    """
    match = TOTAL_RE.search(html)
    if match is None:
        return None
    return int(match.group(1).replace(",", ""))


def page_url(college: str, page: int, items: int = ITEMS_PER_PAGE) -> str:
    """The URL of one directory page under a college filter."""
    return (
        f"{DIRECTORY_URL}?field_faculty_college_target_id={college}"
        f"&items_per_page={items}&page={page}"
    )


def search_url(name: str, college: str = COLLEGE_MAIN, items: int = ITEMS_PER_PAGE) -> str:
    """The directory's own name/title search URL for one name."""
    from urllib.parse import quote_plus

    return (
        f"{DIRECTORY_URL}?field_faculty_college_target_id={college}"
        f"&items_per_page={items}&search={quote_plus(name)}"
    )

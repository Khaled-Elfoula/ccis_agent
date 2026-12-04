"""Clean the model's final answer before it is sent to the user."""

import re
from urllib.parse import urlsplit

URL_RE = re.compile(r"https?://[^\s<>\"']+")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
MARKDOWN_LINK = re.compile(r"\[([^\]]+)\]\(\s*(https?://[^)\s]+)\s*\)")
HEADING = re.compile(r"(?m)^#{1,6}\s*")
BULLET = re.compile(r"(?m)^\s*[*+]\s+")
BOLD = re.compile(r"\*\*|__")
ITALIC = re.compile(r"(?<!\w)\*(?=\S)(.+?)(?<=\S)\*(?!\w)")
CODE = re.compile(r"`+")
SOURCE_LABEL = re.compile(r"(?im)\s*(?:source|المصدر)\s*:\s*$")
SOURCE_ONLY = re.compile(r"(?im)^\s*(?:source|المصدر)\s*:\s*$")
CONJUNCTION_END = re.compile(r"(?im)\s+(?:أو|or)\s*$")
SPACE_BEFORE_PUNCT = re.compile(r" +([.,;:!?،؛])")
EXTRA_BLANKS = re.compile(r"\n{3,}")
BOUNDARY = re.compile(r"(?<=[.!?؟])\s+")
TRAILING_URL_PUNCT = ".,;:!?)]}>'\""
NO_EMAIL = {
    "ar": "لا أملك هذا البريد الإلكتروني.",
    "en": "I don't have that email.",
}


def _url_key(url: str) -> str:
    """Normalize a URL to host plus path, ignoring scheme, query and trailing slash."""
    parsed = urlsplit(str(url).strip().strip(TRAILING_URL_PUNCT))
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/")
    return f"{host}{path}" if host else ""


def collect_urls(value: object) -> set[str]:
    """Collect every URL found in a tool result or in the user's message."""
    found: set[str] = set()
    if isinstance(value, str):
        found.update(match.group(0) for match in URL_RE.finditer(value))
    elif isinstance(value, dict):
        for item in value.values():
            found.update(collect_urls(item))
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            found.update(collect_urls(item))
    return found


def collect_emails(value: object) -> set[str]:
    """Collect every email address found in a tool result, lowercased."""
    found: set[str] = set()
    if isinstance(value, str):
        found.update(match.group(0).lower() for match in EMAIL_RE.finditer(value))
    elif isinstance(value, dict):
        for item in value.values():
            found.update(collect_emails(item))
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            found.update(collect_emails(item))
    return found


def _allowed(url: str, allowed: set[str]) -> bool:
    """Accept a URL only when a tool result or the user supplied it."""
    key = _url_key(url)
    if not key:
        return False
    if key in allowed:
        return True
    return any(
        key.startswith(candidate + "/") or candidate.startswith(key + "/")
        for candidate in allowed
    )


def _links(text: str, allowed: set[str]) -> str:
    """Turn markdown links into plain text, keeping only a known URL."""

    def replace(match: re.Match) -> str:
        label, url = match.group(1), match.group(2)
        return f"{label} ({url})" if _allowed(url, allowed) else label

    return MARKDOWN_LINK.sub(replace, text)


def _strip_urls(text: str, allowed: set[str]) -> str:
    """Remove bare URLs that did not come from a tool result or the user."""

    def replace(match: re.Match) -> str:
        url = match.group(0)
        return url if _allowed(url, allowed) else ""

    return URL_RE.sub(replace, text)


def _sentence_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """The sentence around one match, splitting only where a dot ends a sentence."""
    left = 0
    for boundary in BOUNDARY.finditer(text, 0, start):
        left = boundary.end()
    following = BOUNDARY.search(text, end)
    right = following.start() if following else len(text)
    return left, right


def guard_emails(text: str, allowed_emails: set[str], language: str = "en") -> str:
    """Replace any sentence that carries an email no tool returned this turn."""
    if not text or not EMAIL_RE.search(text):
        return text
    allowed = {email.lower() for email in allowed_emails or set()}
    replacement = NO_EMAIL.get(language, NO_EMAIL["en"])
    spans: list[tuple[int, int]] = []
    for match in EMAIL_RE.finditer(text):
        if match.group(0).lower() in allowed:
            continue
        start, end = _sentence_bounds(text, match.start(), match.end())
        if spans and start < spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], end))
        else:
            spans.append((start, end))
    if not spans:
        return text
    pieces: list[str] = []
    cursor = 0
    for start, end in spans:
        pieces.append(text[cursor:start])
        pieces.append(replacement)
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _ambiguous_text(result: dict, language: str) -> str:
    """A deterministic list of the people who match, so the model cannot pick one."""
    matches = result.get("matches") or []
    names = [person.get("name") or person.get("name_en") or "" for person in matches]
    names = [name for name in names if name]
    total = result.get("match_count") or len(names)
    if language == "ar":
        lines = [f"يوجد {total} أشخاص مطابقون:"]
        for person, name in zip(matches, names):
            details = ", ".join(
                part for part in (person.get("department"), person.get("rank")) if part
            )
            line = f"- {name}" + (f" ({details})" if details else "")
            if total <= 3 and person.get("email"):
                line += f" — {person['email']}"
            lines.append(line)
        lines.append("أيّهم تقصد؟")
        return "\n".join(lines)
    lines = [f"{total} people match:"]
    for person, name in zip(matches, names):
        details = ", ".join(
            part for part in (person.get("department"), person.get("rank")) if part
        )
        line = f"- {name}" + (f" ({details})" if details else "")
        if total <= 3 and person.get("email"):
            line += f" — {person['email']}"
        lines.append(line)
    lines.append("Which one do you mean?")
    return "\n".join(lines)


def guard_ambiguity(answer: str, results: list[dict] | None, language: str = "en") -> str:
    """Replace a reply that hides an ambiguous name result with the full candidate list."""
    for result in results or []:
        count = result.get("match_count") or 0
        if not 2 <= count <= 20:
            continue
        matches = result.get("matches") or []
        names = [person.get("name") or person.get("name_en") or "" for person in matches]
        names = [name for name in names if name]
        if not names:
            continue
        if all(name in (answer or "") for name in names):
            continue
        return _ambiguous_text(result, language)
    return answer


def clean_answer(text: str, allowed_urls: set[str] | None = None) -> str:
    """Remove markdown markers and any URL the model invented."""
    if not text:
        return text
    allowed = {_url_key(url) for url in (allowed_urls or set()) if _url_key(url)}
    cleaned = _links(text, allowed)
    cleaned = _strip_urls(cleaned, allowed)
    cleaned = HEADING.sub("", cleaned)
    cleaned = BULLET.sub("- ", cleaned)
    cleaned = BOLD.sub("", cleaned)
    cleaned = ITALIC.sub(r"\1", cleaned)
    cleaned = CODE.sub("", cleaned)
    cleaned = SOURCE_ONLY.sub("", cleaned)
    cleaned = SOURCE_LABEL.sub("", cleaned)
    cleaned = CONJUNCTION_END.sub("", cleaned)
    cleaned = SPACE_BEFORE_PUNCT.sub(r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r" *\n *", "\n", cleaned)
    cleaned = EXTRA_BLANKS.sub("\n\n", cleaned)
    return cleaned.strip()

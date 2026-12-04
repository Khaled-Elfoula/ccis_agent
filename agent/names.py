"""Arabic-aware name normalization and the layered faculty name resolver.

The resolver answers a name in layers, in order:
  L1 exact   - every query token is a token of the person's name, and the query
               has at least two tokens
  L2 partial - every query token is the same name as a token of the name: equal, one
               trailing hamza apart, or sharing the consonant skeleton
  L3 fuzzy   - Latin spelling similarity of 85 or more over the transliterated
               names, the usernames and the email local parts
  L4 none    - nothing matched

L1 and L2 return every person who matches and never pick one out of several.
L3 is always flagged as not confirmed. A single-token query always runs L2 over
every person, so a family name returns everyone who shares it.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from rapidfuzz import fuzz

from agent.arabic import normalize_arabic

THRESHOLD = 85.0
DISPLAY_CAP = 20
OVERRIDES_PATH = Path(__file__).resolve().parent.parent / "data" / "name_overrides.json"

ARABIC_TITLES = frozenset({"أ.د", "أ.م.د", "د", "أ"})
LATIN_TITLES = frozenset({"dr", "prof", "professor"})
_PUNCTUATION = re.compile(r"[^\w\s]+", re.UNICODE)
_WHITESPACE = re.compile(r"\s+")
_JOINERS = str.maketrans("", "", "-'\u2019\u02bc`\u0640")
_ARABIC_LETTER = re.compile(r"[\u0621-\u064A]")
_REPEATS = re.compile(r"(.)\1+")
_VOWELS = str.maketrans("", "", "aeiou")

# Tokens that only join name parts ("Sami bin Salih", "سامي بن صالح") and identify nobody.
NAME_SEPARATORS = frozenset({"bin", "ibn", "ben", "bint", "بن", "ابن", "بنت"})
# The Arabic article: on its own ("Al-Ahmadi" -> "al ahmadi") or fused ("AlAhmadi", "الأحمدي").
ARTICLES = ("al", "el", "ال")
MIN_ARTICLE_STEM = 3
# Words that begin with the letters of an article but are not article + name.
NOT_ARTICLES = frozenset({"allah", "ullah", "ali", "alaa"})
# "Abdul" / "Abdel" / "Abdol" fused to the rest of the name: "Abdulrahman" == "Abdul Rahman".
FUSED_ABD = ("abdul", "abdel", "abdol", "abdal")
# Spelling variants of one name, folded to a single form.
# Saud (سعود) is deliberately absent: it is a different name from Saad (سعد).
TOKEN_ALIASES = {
    "abdullah": "abdullah",
    "abdallah": "abdullah",
    "abdulla": "abdullah",
    "abdalla": "abdullah",
    "abdollah": "abdullah",
    "abdolah": "abdullah",
    "muhammad": "muhammad",
    "mohammed": "muhammad",
    "mohamed": "muhammad",
    "mohamad": "muhammad",
    "mohammad": "muhammad",
    "muhammed": "muhammad",
    "ahmad": "ahmad",
    "ahmed": "ahmad",
    "ahmet": "ahmad",
    "saad": "saad",
    "saed": "saad",
    "husayn": "husayn",
    "husain": "husayn",
    "hussain": "husayn",
    "hussein": "husayn",
    "salih": "salih",
    "saleh": "salih",
    "abd": "abd",
    "abdul": "abd",
    "abdel": "abd",
    "abdol": "abd",
    "abdal": "abd",
}

# A deterministic Arabic-to-Latin transliteration. Short vowels are not written in
# Arabic, so the result is a consonant skeleton the fuzzy layer compares against.
_AR2LAT = str.maketrans(
    {
        "ا": "a", "أ": "a", "إ": "a", "آ": "a", "ٱ": "a",
        "ب": "b", "ت": "t", "ث": "th", "ج": "j", "ح": "h", "خ": "kh",
        "د": "d", "ذ": "dh", "ر": "r", "ز": "z", "س": "s", "ش": "sh",
        "ص": "s", "ض": "d", "ط": "t", "ظ": "z", "ع": "a", "غ": "gh",
        "ف": "f", "ق": "q", "ك": "k", "ل": "l", "م": "m", "ن": "n",
        "ه": "h", "و": "w", "ي": "y", "ى": "a", "ة": "h", "ء": "a",
        "ئ": "a", "ؤ": "a", "ھ": "h", "ی": "y", "ک": "k",
    }
)

# Consonant skeletons that stand for a known Latin spelling of the same name.
LATIN_ALIASES = {
    "ahmd": "ahmad",
    "mhmd": "muhammad",
    "sad": "saad",
    "swd": "saud",
    "smy": "sami",
}


def strip_titles(text: str) -> str:
    """Drop leading honorifics such as أ.د. / أ. / د. / Dr / Prof."""
    tokens = (text or "").split()
    while tokens:
        head = tokens[0].strip(".").lower()
        if head in ARABIC_TITLES or head in LATIN_TITLES:
            tokens.pop(0)
            continue
        break
    return " ".join(tokens)


def normalize_name(text: str) -> str:
    """Normalize a person's name: no titles, tashkeel, joiners or punctuation.

    Hyphens and apostrophes are removed rather than replaced with a space, so
    "Al-Ahmadi" stays one word and "Sa'ad" does not split into "sa ad".
    """
    if not text:
        return ""
    text = strip_titles(text)
    text = normalize_arabic(text)
    text = text.translate(_JOINERS)
    text = _PUNCTUATION.sub(" ", text)
    text = _WHITESPACE.sub(" ", text).strip().lower()
    return text


def name_tokens(text: str) -> list[str]:
    """Split a name into its normalized tokens."""
    return normalize_name(text).split()


def _fold_spelling(token: str) -> str:
    """Fold common Latin transliteration variants: ee/oo/ou, ph, and a final y."""
    token = token.replace("ee", "i").replace("oo", "u").replace("ou", "u")
    token = token.replace("ph", "f")
    if len(token) > 2 and token.endswith("y"):
        token = token[:-1] + "i"
    return token


def _fold_token(token: str) -> list[str]:
    """Fold one token: no joiner characters, articles or name separators; spelling unified."""
    token = token.translate(_JOINERS)
    if not token or token in NAME_SEPARATORS or token in ARTICLES:
        return []
    if token not in NOT_ARTICLES:
        for article in ARTICLES:
            if token.startswith(article) and len(token) - len(article) >= MIN_ARTICLE_STEM:
                token = token[len(article) :]
                break
    if token in TOKEN_ALIASES:
        return [_fold_spelling(TOKEN_ALIASES[token])]
    for prefix in FUSED_ABD:
        if token.startswith(prefix) and len(token) - len(prefix) >= MIN_ARTICLE_STEM:
            return ["abd", _fold_spelling(token[len(prefix) :])]
    return [_fold_spelling(token)]


def match_tokens(text: str) -> list[str]:
    """Tokens of a name after title, article, separator and transliteration folding."""
    raw = normalize_name(text).split()
    folded: list[str] = []
    index = 0
    while index < len(raw):
        token = raw[index]
        if token == "abd" and index + 1 < len(raw) and raw[index + 1] in {"allah", "ullah"}:
            folded.append("abdullah")
            index += 2
            continue
        folded.extend(_fold_token(token))
        index += 1
    return folded


def name_key(text: str) -> str:
    """The folded token string two names are compared as."""
    return " ".join(match_tokens(text))


def transliterate(token: str) -> str:
    """A deterministic Arabic-to-Latin transliteration of one token."""
    return token.translate(_AR2LAT)


def _collapse(token: str) -> str:
    """Collapse a doubled letter, so Sarra and Sara compare as one."""
    return _REPEATS.sub(r"\1", token)


def _latin(token: str) -> str:
    """A Latin form of a folded token: transliterated, respelled and aliased."""
    if _ARABIC_LETTER.search(token):
        token = transliterate(token)
    token = _fold_spelling(token)
    return LATIN_ALIASES.get(token, token)


def latin_tokens(row: dict) -> list[str]:
    """The Latin token list a person can be matched on: name, username and email."""
    tokens: list[str] = []
    for value in (row.get("name_ar"), row.get("name_en")):
        tokens.extend(_latin(token) for token in match_tokens(value or ""))
    for value in (row.get("username"), (row.get("email") or "").split("@")[0]):
        tokens.extend(_latin(token) for token in match_tokens(value or ""))
    return [token for token in tokens if token]


def name_nospace(text: str | None) -> str:
    """The normalized name with every space removed, for the contains layer."""
    return normalize_name(text or "").replace(" ", "")


def latin_name(text: str | None) -> str:
    """A deterministic Latin form of a whole name, tokens joined by one space."""
    return " ".join(_latin(token) for token in match_tokens(text or "") if token)


def latin_nospace(text: str | None) -> str:
    """The Latin form with every space removed, for the contains layer."""
    return latin_name(text).replace(" ", "")


_LETTER_FOLD = str.maketrans({"a": "", "e": "", "o": "", "u": "w", "i": "y"})


def _skeleton(token: str) -> str:
    """The consonant shape of a Latin token, keeping its first letter.

    Arabic writes no short vowels, so a transliterated name loses them. A doubled
    letter is collapsed first (Sarra == Sara), u and i fold to the letters Arabic
    writes (و and ي), and the first letter is kept because it separates names that
    differ only there: Ahmed (احمد) is "ahmd" while Hamad (حمد) is "hmd".
    """
    if not token:
        return ""
    token = _collapse(token)
    return token[0] + token[1:].translate(_LETTER_FOLD)


@dataclass
class Resolution:
    """The people a query resolved to, the layer that found them and the full count."""

    rows: list[dict] = field(default_factory=list)
    layer: str | None = None
    total: int = 0
    certain: bool = False

    @property
    def ambiguous(self) -> bool:
        """True when more than one person matched."""
        return self.total > 1

    @property
    def confirmed(self) -> bool:
        """True for exact, partial, override, or a contains match on a whole name run."""
        return self.certain or self.layer in ("exact", "partial", "override")


def same_name(left: str, right: str) -> bool:
    """True when two folded tokens are the same name.

    The comparison accepts an exact token, one trailing hamza (السرا == السراء) and the
    same consonant skeleton, which is how a Latin spelling meets an Arabic name
    (alsadhan == السدحان). A prefix is not the same name, so "abd" does not return every
    Abdullah, "نور" does not return "نوره", and a ta-marbuta stays a different name.
    """
    if left == right:
        return True
    if left + "ء" == right or right + "ء" == left:
        return True
    skeleton = _skeleton(left)
    if not skeleton or skeleton != _skeleton(right):
        return False
    return len(skeleton) >= 3 or (len(left) >= 4 and len(right) >= 4)


def _contained(query_token: str, tokens: list[str]) -> bool:
    """True when a query token is the same name as one of the name's tokens."""
    return any(same_name(query_token, token) for token in tokens)


def _variants(token: str) -> set[str]:
    """The spellings of a token the fuzzy layer compares: plain, undoubled, skeleton."""
    variants = {token, _collapse(token)}
    skeleton = _skeleton(token)
    if len(skeleton) >= 3:
        variants.add(skeleton)
    return variants


def _similarity(left: str, right: str) -> float:
    """The best spelling similarity between two folded tokens."""
    return max(fuzz.ratio(a, b) for a in _variants(left) for b in _variants(right))


def _fuzzy(query_tokens: list[str], tokens: list[str]) -> bool:
    """True when every query token has a name token at the similarity threshold."""
    if not tokens:
        return False
    return all(
        max(_similarity(token, candidate) for candidate in tokens) >= THRESHOLD
        for token in query_tokens
    )


def _unique(rows: list[dict]) -> list[dict]:
    """Drop duplicate rows, keeping the first, and order them by name."""
    seen: set[object] = set()
    unique: list[dict] = []
    for row in rows:
        key = row.get("username") or id(row)
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    return sorted(
        unique,
        key=lambda row: (
            normalize_name(row.get("name_ar") or row.get("name_en") or ""),
            str(row.get("username") or ""),
        ),
    )


def _resolution(rows: list[dict], layer: str) -> Resolution:
    """Cap the display list at DISPLAY_CAP while keeping the full count."""
    ordered = _unique(rows)
    return Resolution(ordered[:DISPLAY_CAP], layer, len(ordered))
def _resolution(rows: list[dict], layer: str, certain: bool = False) -> Resolution:
    """Cap the display list at DISPLAY_CAP while keeping the full count."""
    ordered = _unique(rows)
    return Resolution(ordered[:DISPLAY_CAP], layer, len(ordered), certain)


# Arabic letters the normalizer keeps distinct but a user may type interchangeably.
_ARABIC_VARIANTS = {
    "ا": "اأإآٱ",
    "أ": "اأإآٱ",
    "إ": "اأإآٱ",
    "آ": "اأإآٱ",
    "ٱ": "اأإآٱ",
    "ي": "يىی",
    "ى": "يىی",
    "ی": "يىی",
    "ك": "كک",
    "ک": "كک",
    "ة": "ةه",
    "ه": "ةه",
}


def _variant_pattern(text: str) -> re.Pattern | None:
    """A regex that accepts the common Arabic spellings of each letter."""
    if not _ARABIC_LETTER.search(text):
        return None
    parts = []
    for char in text:
        variants = _ARABIC_VARIANTS.get(char)
        parts.append(f"[{variants}]" if variants else re.escape(char))
    return re.compile("".join(parts))


def _whole_run(query_nospace: str, row: dict) -> bool:
    """True when the query is a whole token, or a whole run of tokens, of this person."""
    tokens = normalize_name(row.get("name_ar") or row.get("name_en") or "").split()
    for start in range(len(tokens)):
        run = ""
        for token in tokens[start:]:
            run += token
            if run == query_nospace:
                return True
            if len(run) >= len(query_nospace):
                break
    return False


def _contains_matches(query: str, rows: list[dict]) -> tuple[list[dict], bool]:
    """The contains layer: every person whose stored no-space form holds the query.

    The query must hold at least three letters. It is compared with the stored
    name_nospace, the Latin no-space form, and a variant regex; every match is returned.
    The result is certain only when the query is a whole token, or a whole run of tokens,
    of exactly one person (عبدالملك against عبد الملك).
    """
    query_nospace = normalize_name(query).replace(" ", "")
    if len(re.sub(r"[^\w]", "", query_nospace)) < 3:
        return [], False
    query_latin = latin_nospace(query)
    pattern = _variant_pattern(query_nospace)
    matched: list[dict] = []
    for row in rows:
        name = row.get("name_ar") or row.get("name_en") or ""
        stored = row.get("name_nospace") or name_nospace(name)
        stored_latin = row.get("name_latin_nospace") or latin_nospace(name)
        if query_nospace and query_nospace in stored:
            matched.append(row)
        elif query_latin and query_latin in stored_latin:
            matched.append(row)
        elif pattern is not None and pattern.search(stored):
            matched.append(row)
    certain = len(matched) == 1 and _whole_run(query_nospace, matched[0])
    return matched, certain


def resolve(query: str, rows: list[dict], overrides: dict[str, str] | None = None) -> Resolution:
    """Resolve a name to everyone it matches, by the exact, partial, contains and fuzzy layers."""
    text = normalize_name(query)
    if not text or not rows:
        return Resolution()
    if overrides:
        username = overrides.get(text)
        if username:
            row = next((item for item in rows if item.get("username") == username), None)
            if row is not None:
                return Resolution([row], "override", 1)

    query_tokens = match_tokens(query)
    if not query_tokens:
        return Resolution()
    latin_query = any(char.isascii() and char.isalpha() for char in text)

    if latin_query:
        table = [(row, latin_tokens(row)) for row in rows]
    else:
        table = [(row, match_tokens(row.get("name_ar") or "")) for row in rows]

    if len(query_tokens) >= 2:
        exact = [
            row
            for row, tokens in table
            if tokens and all(token in tokens for token in query_tokens)
        ]
        if exact:
            return _resolution(exact, "exact")

    partial = [
        row
        for row, tokens in table
        if tokens and all(_contained(token, tokens) for token in query_tokens)
    ]
    if partial:
        return _resolution(partial, "partial")

    contains, certain = _contains_matches(query, rows)
    if contains:
        return _resolution(contains, "contains", certain)

    fuzzy_tokens = [_latin(token) for token in query_tokens]
    fuzzy = [
        row
        for row in rows
        if _fuzzy(fuzzy_tokens, latin_tokens(row))
    ]
    if fuzzy:
        return _resolution(fuzzy, "fuzzy")
    return Resolution()


def load_overrides(path: str | Path | None = None) -> dict[str, str]:
    """Read data/name_overrides.json as {normalized name: username}."""
    overrides_path = Path(path) if path is not None else OVERRIDES_PATH
    try:
        data = json.loads(overrides_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        normalize_name(key): value
        for key, value in data.items()
        if isinstance(key, str) and isinstance(value, str) and value.strip()
    }

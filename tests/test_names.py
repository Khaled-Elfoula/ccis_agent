"""Tests for Arabic name normalization and the layered resolver (spec.md section 8)."""

import json

from agent.names import (
    DISPLAY_CAP,
    THRESHOLD,
    load_overrides,
    match_tokens,
    name_tokens,
    normalize_name,
    resolve,
    same_name,
    strip_titles,
)

FACULTY = [
    {
        "username": "salahmadi",
        "name_ar": "سعد عبدالله الأحمدي",
        "name_en": "Saad Abdullah AlAhmadi",
    },
    {"username": "asoudani", "name_ar": "عادل خليفة سوداني", "name_en": None},
    {"username": "salman", "name_ar": "عبدالملك سلمان السلمان", "name_en": None},
    {"username": "msalem", "name_ar": "محمد عبدالله السالم", "name_en": None},
    {"username": "msalem2", "name_ar": "محمد سعد السالم", "name_en": None},
    {"username": "swakeel", "name_ar": "سامي بن صالح الوكيل", "name_en": "Sami Alwakeel"},
    {"username": "sharbi", "name_ar": "سامي الحربي", "name_en": "Sami AlHarbi"},
]


def usernames(resolution):
    return [row["username"] for row in resolution.rows]


def test_normalize_strips_titles_tashkeel_and_alef_variants():
    assert normalize_name("أ.د. سَعْد عَبدالله الأَحْمَدِي") == "سعد عبدالله الاحمدي"
    assert normalize_name("  د. سعد   الأحمدي ") == "سعد الاحمدي"


def test_normalize_folds_ta_marbuta_and_alef_maqsura():
    assert normalize_name("سلمى") == normalize_name("سلمي")
    assert normalize_name("حمزة") == normalize_name("حمزه")


def test_strip_titles_handles_spaced_and_latin_titles():
    assert strip_titles("أ. د. احمد عبدالله سند") == "احمد عبدالله سند"
    assert strip_titles("Dr. Saad AlAhmadi") == "Saad AlAhmadi"
    assert strip_titles("أحمد سند") == "أحمد سند"


def test_name_tokens_are_normalized():
    assert name_tokens("أ.م.د. عادل خليفة سوداني") == ["عادل", "خليفه", "سوداني"]


def test_folding_drops_hyphens_apostrophes_and_the_article():
    assert match_tokens("Al-Ahmadi") == ["ahmadi"]
    assert match_tokens("AlAhmadi") == ["ahmadi"]
    assert match_tokens("Sa'ad Al-Ahmadi") == ["saad", "ahmadi"]
    assert match_tokens("سعد الأحمدي") == ["سعد", "احمدي"]


def test_folding_treats_bin_and_ibn_as_separators():
    assert match_tokens("Sami bin Salih Alwakeel") == ["sami", "salih", "wakil"]
    assert match_tokens("سامي بن صالح الوكيل") == ["سامي", "صالح", "وكيل"]
    assert match_tokens("سامي ابن صالح الوكيل") == ["سامي", "صالح", "وكيل"]


def test_folding_unifies_common_transliteration_variants():
    for variant in ("Abdullah", "Abdallah", "Abdulla"):
        assert match_tokens(variant) == ["abdullah"]
    for variant in ("Mohammed", "Muhammad", "Mohamed"):
        assert match_tokens(variant) == ["muhammad"]
    assert match_tokens("Saed") == match_tokens("Saad") == ["saad"]
    assert match_tokens("Samy") == match_tokens("Sami") == ["sami"]
    assert match_tokens("Al-Wakeel") == match_tokens("Alwakeel") == ["wakil"]


def test_folding_keeps_saud_distinct_from_saad():
    """Saud (سعود) is a different name, so it must not be folded into Saad (سعد)."""
    assert match_tokens("Saud") != match_tokens("Saad")


def test_the_exact_layer_accepts_a_full_name():
    result = resolve("عادل خليفة سوداني", FACULTY)
    assert result.layer == "exact"
    assert result.confirmed is True
    assert result.ambiguous is False
    assert usernames(result) == ["asoudani"]


def test_the_exact_layer_accepts_a_name_without_the_middle_name():
    result = resolve("سعد الاحمدي", FACULTY)
    assert result.layer == "exact"
    assert usernames(result) == ["salahmadi"]


def test_the_exact_layer_accepts_a_misspelled_final_letter():
    result = resolve("سعد عبدالله الاحمدى", FACULTY)
    assert result.layer == "exact"
    assert usernames(result) == ["salahmadi"]


def test_the_exact_layer_accepts_an_english_name():
    result = resolve("Saad AlAhmadi", FACULTY)
    assert result.layer == "exact"
    assert usernames(result) == ["salahmadi"]


def test_the_short_english_name_resolves_to_the_right_person():
    """The demo case: "Dr. Saad Al-Ahmadi" must never land on somebody else."""
    result = resolve("Dr. Saad Al-Ahmadi", FACULTY)
    assert result.layer == "exact"
    assert usernames(result) == ["salahmadi"]


def test_both_wakeel_spellings_resolve_to_the_same_person():
    for query in ("Sami Alwakeel", "Sami Al-Wakeel", "Dr. Sami Al Wakeel"):
        result = resolve(query, FACULTY)
        assert usernames(result) == ["swakeel"]
        assert result.ambiguous is False


def test_an_english_misspelling_still_reaches_the_exact_layer():
    result = resolve("Saad Al-Ahmdi", FACULTY)
    assert result.layer == "exact"
    assert usernames(result) == ["salahmadi"]


def test_the_partial_layer_returns_every_person_sharing_the_family_name():
    result = resolve("السالم", FACULTY)
    assert result.layer == "partial"
    assert result.total == 2
    assert result.ambiguous is True
    assert usernames(result) == ["msalem2", "msalem"]


def test_the_partial_layer_keeps_a_single_family_name_confirmed():
    result = resolve("الاحمدي", FACULTY)
    assert result.layer == "partial"
    assert result.confirmed is True
    assert result.ambiguous is False


def test_an_ambiguous_full_name_returns_every_match_not_one():
    result = resolve("محمد السالم", FACULTY)
    assert result.total == 2
    assert result.ambiguous is True
    assert set(usernames(result)) == {"msalem", "msalem2"}


def test_an_ambiguous_first_name_returns_every_match():
    result = resolve("Sami", FACULTY)
    assert result.ambiguous is True
    assert set(usernames(result)) == {"swakeel", "sharbi"}


def test_a_first_name_alone_is_never_confirmed_as_one_person():
    result = resolve("سعد", FACULTY)
    assert result.ambiguous is True
    assert result.total == 2


def test_the_fuzzy_layer_is_flagged_as_not_confirmed():
    """Saud shares only the family name with Saad: offer it, never confirm it."""
    result = resolve("Saud AlAhmadi", FACULTY)
    assert result.layer == "fuzzy"
    assert result.confirmed is False
    assert usernames(result) == ["salahmadi"]


def test_sharing_only_the_first_name_finds_nobody():
    """A stranger must not be offered just because the first name matches."""
    result = resolve("محمد الحسين", FACULTY)
    assert result.layer is None
    assert result.rows == []

def test_a_latin_prefix_stays_a_fuzzy_candidate():
    """Typing "ahmad" may offer Dr. AlAhmadi as a candidate, never as a match."""
    assert same_name("ahmad", "ahmadi") is False
    result = resolve("ahmad", FACULTY)
    assert result.layer == "fuzzy"
    assert result.confirmed is False

def test_the_contains_layer_joins_a_fused_abd_and_a_split_name():
    rows = [{"username": "malik", "name_ar": "عبد الملك رحال", "name_en": None}]
    fused = resolve("عبدالملك", rows)
    assert fused.layer == "contains"
    assert fused.total == 1
    assert fused.confirmed is True
    assert usernames(fused) == ["malik"]


def test_the_contains_layer_splits_a_fused_stored_name():
    rows = [{"username": "abdullah", "name_ar": "عبدالله السالم", "name_en": None}]
    result = resolve("عبد الله", rows)
    assert result.layer == "contains"
    assert result.total == 1
    assert result.confirmed is True
    assert usernames(result) == ["abdullah"]


def test_a_contains_match_inside_a_token_stays_unconfirmed():
    rows = [{"username": "malik", "name_ar": "عبد الملك رحال", "name_en": None}]
    result = resolve("حال", rows)
    assert result.layer == "contains"
    assert result.total == 1
    assert result.confirmed is False

def test_two_contains_matches_are_listed_and_not_confirmed():
    rows = [
        {"username": "one", "name_ar": "عبد الملك رحال", "name_en": None},
        {"username": "two", "name_ar": "عبد الملك السالم", "name_en": None},
    ]
    result = resolve("عبدالملك", rows)
    assert result.layer == "contains"
    assert result.total == 2
    assert result.confirmed is False
    assert result.total == 2
    assert result.confirmed is False


def test_punctuation_and_a_leading_title_do_not_hide_a_name():
    result = resolve("أ.د. عبدالملك رحال؟", FACULTY + [
        {"username": "malik", "name_ar": "عبد الملك رحال", "name_en": None}
    ])
    assert "malik" in usernames(result)


def test_a_ta_marbuta_keeps_a_name_distinct():
    """نور is not نوره: one letter at the end is a different person."""
    rows = [
        {"username": "nour", "name_ar": "نور علي السالم", "name_en": None},
        {"username": "noura", "name_ar": "نوره علي السالم", "name_en": None},
    ]
    result = resolve("نور", rows)
    assert usernames(result) == ["nour"]
    assert result.confirmed is True


def test_one_trailing_hamza_is_still_the_same_name():
    """السرا and السراء are one name, so a family name still resolves."""
    assert same_name("سرا", "سراء") is True
    assert same_name("سراء", "سرا") is True


def test_the_consonant_skeleton_still_bridges_the_scripts():
    assert same_name("aziz", "azyz") is True
    assert same_name("sadhan", "sdhan") is True


def test_a_single_letter_token_matches_nothing():
    """A stray initial such as م. must not pull a person into a name query."""
    rows = [{"username": "m", "name_ar": "م. عبد الملك رحال", "name_en": None}]
    assert resolve("مها", rows).rows == []


def test_an_unknown_name_finds_nobody():
    result = resolve("خالد الغامدي", FACULTY)
    assert result.layer is None
    assert result.rows == []
    assert result.confirmed is False


def test_nonsense_finds_nobody():
    result = resolve("zzz qqq", FACULTY)
    assert result.layer is None
    assert result.rows == []
    assert THRESHOLD == 85.0


def test_an_empty_query_finds_nobody():
    assert resolve("   ", FACULTY).layer is None
    assert resolve("   ", FACULTY).rows == []


def test_the_full_count_survives_the_display_cap():
    rows = [
        {"username": f"u{index:02d}", "name_ar": f"محمد {index} السدحان", "name_en": None}
        for index in range(25)
    ]
    result = resolve("السدحان", rows)
    assert result.total == 25
    assert result.ambiguous is True
    assert len(result.rows) == DISPLAY_CAP == 20


def test_an_override_wins_over_every_layer():
    result = resolve("السدحان", FACULTY, {"السدحان": "swakeel"})
    assert result.layer == "override"
    assert result.confirmed is True
    assert usernames(result) == ["swakeel"]


def test_an_override_for_a_missing_username_falls_through():
    result = resolve("السدحان", FACULTY, {"السدحان": "nobody"})
    assert result.layer != "override"


def test_overrides_file_is_read_and_normalized(tmp_path):
    path = tmp_path / "name_overrides.json"
    path.write_text(json.dumps({"أ.د. سعد الاحمدي": "salahmadi"}), encoding="utf-8")
    assert load_overrides(path) == {"سعد الاحمدي": "salahmadi"}


def test_a_missing_or_broken_overrides_file_is_ignored(tmp_path):
    assert load_overrides(tmp_path / "missing.json") == {}
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert load_overrides(broken) == {}

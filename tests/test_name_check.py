"""Tests for scripts/name_check.py, the whole-database name audit."""

import config
import db as database
from scripts.name_check import _same_name, family_names, load_people, main

PEOPLE = [
    ("nour", "نور علي السالم", "Nour AlSalem"),
    ("noura", "نوره علي السالم", "Noura AlSalem"),
    ("salahmadi", "سعد عبدالله الأحمدي", "Saad AlAhmadi"),
    ("mshossain", "محمد شميم حسين", "M Shamim Hossain"),
]


def make_db(tmp_path, monkeypatch, people=PEOPLE):
    """A temporary database with the given faculty rows."""
    path = tmp_path / "faculty.sqlite"
    conn = database.init_db(path)
    conn.executemany(
        "INSERT INTO faculty (username, name_ar, name_en, rank, department, building, room, "
        "email, profile_url, list_url, scraped_at) VALUES (?, ?, ?, 'أستاذ', 'SE', '31', "
        "'2115', ?, ?, ?, '2026-11-10T10:00:00+00:00')",
        [
            (
                username,
                name_ar,
                name_en,
                f"{username}@ksu.edu.sa",
                f"https://faculty.ksu.edu.sa/ar/{username}",
                "https://ccis.ksu.edu.sa/ar/se/faculty-and-staff",
            )
            for username, name_ar, name_en in people
        ],
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "DB_PATH", path)
    return path


def test_the_script_reads_every_stored_person(tmp_path, monkeypatch):
    path = make_db(tmp_path, monkeypatch)
    assert [row["username"] for row in load_people(path)] == [
        "nour",
        "noura",
        "salahmadi",
        "mshossain",
    ]


def test_the_audit_passes_on_a_clean_table(tmp_path, monkeypatch, capsys):
    make_db(tmp_path, monkeypatch)
    assert main() == 0
    printed = capsys.readouterr().out
    assert "people: 4" in printed
    assert "(a) tokens tested:" in printed
    assert "(b) first+last tested:" in printed
    assert "(c) mutations tested:" in printed


def test_a_clean_table_reports_no_mismatch(tmp_path, monkeypatch, capsys):
    make_db(tmp_path, monkeypatch)
    main()
    printed = capsys.readouterr().out
    assert "mismatches: 0" in printed
    assert "person missing: 0" in printed
    assert "different person with confidence: 0" in printed


def test_the_family_names_are_counted_from_the_stored_names(tmp_path, monkeypatch):
    path = make_db(tmp_path, monkeypatch)
    assert family_names(load_people(path))[0] == ("سالم", 2)


def test_the_identity_rule_behind_the_check():
    """The check's own rule: no prefix, no ta-marbuta, one hamza, same consonants."""
    assert _same_name("نور", "نوره") is False
    assert _same_name("ahmad", "ahmadi") is False
    assert _same_name("سرا", "سراء") is True
    assert _same_name("aziz", "azyz") is True
    assert _same_name("مها", "م") is False

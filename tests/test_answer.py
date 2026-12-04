"""Tests for cleaning the model's final answer."""

from agent.answer import clean_answer, collect_emails, collect_urls, guard_emails


def test_clean_answer_removes_an_invented_url():
    answer = "راجع https://fake.example.com/ccis للحصول على الشروط."
    assert clean_answer(answer, set()) == "راجع للحصول على الشروط."


def test_clean_answer_keeps_a_url_from_a_tool_result():
    url = "https://ccis.ksu.edu.sa/ar/masters"
    answer = f"المصدر: {url}"
    assert clean_answer(answer, collect_urls({"source_url": url})) == f"المصدر: {url}"


def test_clean_answer_keeps_a_url_the_user_wrote():
    url = "https://ccis.ksu.edu.sa/ar/contact-us"
    assert clean_answer(f"هذه الصفحة: {url}", collect_urls(f"افتح {url}")) == f"هذه الصفحة: {url}"


def test_clean_answer_keeps_a_known_subpage():
    url = "https://ccis.ksu.edu.sa/ar/masters"
    answer = "التفاصيل: https://ccis.ksu.edu.sa/ar/masters/cybersecurity"
    assert "cybersecurity" in clean_answer(answer, collect_urls({"source_url": url}))


def test_clean_answer_drops_an_unknown_markdown_link_but_keeps_its_label():
    answer = "[قسم علوم الحاسب](https://fake.example.com/cs)"
    assert clean_answer(answer, set()) == "قسم علوم الحاسب"


def test_clean_answer_removes_markdown_markers():
    answer = "### عنوان\n**د. سعد**\n* نقطة أولى\n* نقطة ثانية"
    assert clean_answer(answer, set()) == "عنوان\nد. سعد\n- نقطة أولى\n- نقطة ثانية"


def test_clean_answer_removes_a_source_line_left_empty_by_a_removed_url():
    answer = "الجواب صحيح.\nالمصدر: https://fake.example.com/x"
    assert clean_answer(answer, set()) == "الجواب صحيح."


def test_collect_urls_walks_nested_results():
    found = collect_urls(
        {"faculty": {"profile_url": "https://faculty.ksu.edu.sa/ar/x"}, "items": ["https://a.ksu.edu.sa"]}
    )
    assert found == {
        "https://faculty.ksu.edu.sa/ar/x",
        "https://a.ksu.edu.sa",
    }


def test_collect_emails_lowercases_nested_results():
    found = collect_emails({"faculty": {"email": "SalahMadi@KSU.edu.sa"}, "items": ["a@b.co"]})
    assert found == {"salahmadi@ksu.edu.sa", "a@b.co"}


def test_guard_emails_replaces_a_sentence_with_an_unknown_email():
    answer = "بريده other@example.com. وهو أستاذ في القسم."
    assert guard_emails(answer, set(), "ar") == "لا أملك هذا البريد الإلكتروني. وهو أستاذ في القسم."


def test_guard_emails_keeps_the_email_a_tool_returned():
    email = "salahmadi@ksu.edu.sa"
    answer = f"بريده {email}."
    assert guard_emails(answer, collect_emails({"email": email}), "ar") == answer


def test_guard_emails_replaces_only_the_unknown_sentence():
    answer = "a@ksu.edu.sa is the first. other@example.com is the second."
    assert (
        guard_emails(answer, {"a@ksu.edu.sa"}, "en")
        == "a@ksu.edu.sa is the first. I don't have that email."
    )


def test_guard_emails_leaves_text_without_an_email_alone():
    assert guard_emails("no address here.", set()) == "no address here."

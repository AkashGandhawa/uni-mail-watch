import json

import pytest

from src.fetcher import FetchedEmail
from src.rules import RuleEngine, RuleMatch


def _email(
    *,
    subject: str = "",
    sender: str = "",
    snippet: str = "",
    attachments: list[str] | None = None,
) -> FetchedEmail:
    return FetchedEmail(
        message_id="message-id",
        subject=subject,
        sender=sender,
        date_str="",
        snippet=snippet,
        attachments=attachments or [],
    )


def _rules_file(tmp_path, rules: dict) -> str:
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(json.dumps(rules), encoding="utf-8")
    return str(rules_path)


# ---------------------------------------------------------------------------
# Precedence
# ---------------------------------------------------------------------------


def test_urgent_precedes_club_when_both_match(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(
            tmp_path,
            {
                "URGENT": {"subject_keywords": ["exam"]},
                "CLUB": {"subject_keywords": ["workshop"]},
            },
        )
    )

    match = engine.evaluate(_email(subject="Exam workshop details"))

    assert match.priority == "URGENT"
    assert match.matched_tags == ["subject:exam"]


@pytest.mark.parametrize(
    ("winner", "loser"),
    [
        ("URGENT", "ACADEMIC"),
        ("URGENT", "CLUB"),
        ("URGENT", "IGNORE"),
        ("ACADEMIC", "CLUB"),
        ("ACADEMIC", "IGNORE"),
        ("CLUB", "IGNORE"),
    ],
)
def test_tier_precedence_ignores_json_key_order(tmp_path, winner: str, loser: str) -> None:
    # The losing tier is deliberately declared first: precedence must come from
    # the engine's fixed tier order, never from the rules file ordering.
    rules = {
        loser: {"subject_keywords": ["shared"]},
        winner: {"subject_keywords": ["shared"]},
    }

    match = RuleEngine(_rules_file(tmp_path, rules)).evaluate(_email(subject="shared"))

    assert match.priority == winner
    assert match.matched_tags == ["subject:shared"]


def test_urgent_sender_match_outranks_club_subject_match(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(
            tmp_path,
            {
                "URGENT": {"sender_contains": ["@dept.university.edu"]},
                "CLUB": {"subject_keywords": ["workshop"]},
            },
        )
    )

    match = engine.evaluate(
        _email(
            subject="Robotics workshop",
            sender="CSE Lecturer <lecturer@dept.university.edu>",
        )
    )

    assert match.priority == "URGENT"
    assert match.matched_tags == ["sender:dept.university.edu"]


def test_only_winning_tier_tags_are_reported(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(
            tmp_path,
            {
                "URGENT": {"subject_keywords": ["exam"]},
                "ACADEMIC": {"subject_keywords": ["lecture"]},
                "CLUB": {"subject_keywords": ["workshop"]},
            },
        )
    )

    match = engine.evaluate(_email(subject="Exam lecture workshop"))

    assert match.priority == "URGENT"
    assert match.matched_tags == ["subject:exam"]


# ---------------------------------------------------------------------------
# Word-boundary matching
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("subject", "should_match"),
    [
        ("Midterm Exam Tomorrow", True),
        ("Exam:", True),
        ("exam", True),
        ("Final EXAM of the semester", True),
        ("Please see the attached example", False),
        ("examination_template", False),
        ("examples", False),
        ("exams", False),
        # Hyphens are word separators, so a bounded keyword still matches.
        ("pre-exam", True),
    ],
)
def test_subject_keyword_uses_word_boundaries(
    tmp_path,
    subject: str,
    should_match: bool,
) -> None:
    engine = RuleEngine(
        _rules_file(tmp_path, {"URGENT": {"subject_keywords": ["exam"]}})
    )

    match = engine.evaluate(_email(subject=subject))

    assert match.priority == ("URGENT" if should_match else "NORMAL")
    assert match.matched_tags == (["subject:exam"] if should_match else [])


@pytest.mark.parametrize(
    ("snippet", "should_match"),
    [
        ("The deadline is Friday", True),
        ("Deadline:", True),
        ("The deadline_for_submission", False),
        ("deadlines", False),
        ("No date given", False),
    ],
)
def test_body_keyword_uses_word_boundaries(
    tmp_path,
    snippet: str,
    should_match: bool,
) -> None:
    engine = RuleEngine(
        _rules_file(tmp_path, {"ACADEMIC": {"body_keywords": ["deadline"]}})
    )

    match = engine.evaluate(_email(subject="Lesson notes", snippet=snippet))

    assert match.priority == ("ACADEMIC" if should_match else "NORMAL")
    assert match.matched_tags == (["body:deadline"] if should_match else [])


def test_multi_word_keyword_matches_across_a_single_space(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(tmp_path, {"IGNORE": {"subject_keywords": ["daily digest"]}})
    )

    assert engine.evaluate(_email(subject="Your Daily Digest")).priority == "IGNORE"
    assert engine.evaluate(_email(subject="Your dailydigest")).priority == "NORMAL"


@pytest.mark.parametrize(
    ("keyword", "subject"),
    [
        ("C++", "Intro to C++"),
        ("moodle@", "moodle@university.edu"),
        ("v1.0", "Release v1.0 notes"),
    ],
)
def test_keywords_with_punctuation_edges_still_match(
    tmp_path,
    keyword: str,
    subject: str,
) -> None:
    engine = RuleEngine(_rules_file(tmp_path, {"CLUB": {"subject_keywords": [keyword]}}))

    match = engine.evaluate(_email(subject=subject))

    assert match.priority == "CLUB"
    assert match.matched_tags == [f"subject:{keyword}"]


def test_subject_keyword_does_not_scan_body_or_sender(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(tmp_path, {"URGENT": {"subject_keywords": ["exam"]}})
    )

    match = engine.evaluate(
        _email(
            subject="Lecture notes",
            sender="exam-office@university.edu",
            snippet="The exam timetable is attached",
        )
    )

    assert match.priority == "NORMAL"
    assert match.matched_tags == []


# ---------------------------------------------------------------------------
# Case-insensitivity and sender matching
# ---------------------------------------------------------------------------


def test_sender_substring_matching_is_case_insensitive(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(
            tmp_path,
            {"URGENT": {"sender_contains": ["@dept.university.edu"]}},
        )
    )

    match = engine.evaluate(_email(sender="Lecturer <LECTURER@DEPT.UNIVERSITY.EDU>"))

    assert match.priority == "URGENT"
    assert match.matched_tags == ["sender:dept.university.edu"]


def test_sender_tag_strips_leading_at_sign(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(tmp_path, {"ACADEMIC": {"sender_contains": ["moodle@"]}})
    )

    match = engine.evaluate(_email(sender="Moodle <MOODLE@university.edu>"))

    assert match.priority == "ACADEMIC"
    assert match.matched_tags == ["sender:moodle@"]


def test_keyword_matching_is_case_insensitive_and_keeps_configured_tag(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(tmp_path, {"URGENT": {"subject_keywords": ["ExAm"]}})
    )

    match = engine.evaluate(_email(subject="eXaM timetable released"))

    assert match.priority == "URGENT"
    assert match.matched_tags == ["subject:ExAm"]


def test_all_matching_keywords_in_a_tier_are_tagged_in_configured_order(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(
            tmp_path,
            {
                "CLUB": {
                    "subject_keywords": ["club", "society", "event"],
                    "body_keywords": ["club"],
                }
            },
        )
    )

    match = engine.evaluate(_email(subject="Club society event", snippet="Join the club"))

    assert match.priority == "CLUB"
    assert match.matched_tags == [
        "subject:club",
        "subject:society",
        "subject:event",
        "body:club",
    ]


def test_empty_sender_and_subject_do_not_match(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(
            tmp_path,
            {
                "URGENT": {
                    "sender_contains": ["@dept.university.edu"],
                    "subject_keywords": ["exam"],
                }
            },
        )
    )

    match = engine.evaluate(_email())

    assert match.priority == "NORMAL"
    assert match.matched_tags == []


# ---------------------------------------------------------------------------
# Ignore tier and fallback behaviour
# ---------------------------------------------------------------------------


def test_ignore_match_suppresses_toast(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(
            tmp_path,
            {
                "IGNORE": {
                    "subject_keywords": ["daily digest"],
                    "suppress_toast": True,
                }
            },
        )
    )

    match = engine.evaluate(_email(subject="Your daily digest"))

    assert match.priority == "IGNORE"
    assert match.matched_tags == ["subject:daily digest"]
    assert match.suppress_toast is True


def test_ignore_suppresses_toast_by_default(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(tmp_path, {"IGNORE": {"subject_keywords": ["newsletter"]}})
    )

    assert engine.evaluate(_email(subject="Weekly newsletter")).suppress_toast is True


def test_ignore_can_explicitly_keep_toasts(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(
            tmp_path,
            {"IGNORE": {"subject_keywords": ["newsletter"], "suppress_toast": False}},
        )
    )

    match = engine.evaluate(_email(subject="Weekly newsletter"))

    assert match.priority == "IGNORE"
    assert match.suppress_toast is False


@pytest.mark.parametrize("tier", ["URGENT", "ACADEMIC", "CLUB"])
def test_non_ignore_tiers_do_not_suppress_toasts(tmp_path, tier: str) -> None:
    engine = RuleEngine(_rules_file(tmp_path, {tier: {"subject_keywords": ["notice"]}}))

    assert engine.evaluate(_email(subject="Notice")).suppress_toast is False


def test_unmatched_email_defaults_to_normal(tmp_path) -> None:
    engine = RuleEngine(_rules_file(tmp_path, {"URGENT": {"subject_keywords": ["exam"]}}))

    match = engine.evaluate(_email(subject="Lecture notes"))

    assert match.priority == "NORMAL"
    assert match.matched_tags == []
    assert match.suppress_toast is False


def test_empty_rules_object_degrades_to_normal(tmp_path) -> None:
    engine = RuleEngine(_rules_file(tmp_path, {}))

    match = engine.evaluate(_email(subject="Exam", sender="lecturer@dept.university.edu"))

    assert match.priority == "NORMAL"
    assert match.matched_tags == []


def test_missing_rules_file_warns_and_defaults_to_normal(tmp_path, caplog) -> None:
    missing_rules = tmp_path / "missing-rules.json"

    with caplog.at_level("WARNING", logger="uni_mail_watch.rules"):
        engine = RuleEngine(missing_rules)

    match = engine.evaluate(_email(subject="Exam"))

    assert match.priority == "NORMAL"
    assert match.matched_tags == []
    assert match.suppress_toast is False
    assert "was not found" in caplog.text


def test_default_rules_path_is_used_when_none_is_given() -> None:
    engine = RuleEngine()

    assert engine.rules_path.name == "rules.json"
    assert engine.evaluate(_email(subject="Anything")) is not None


def test_rule_match_defaults_are_not_shared_between_instances() -> None:
    first = RuleMatch()
    second = RuleMatch()

    first.matched_tags.append("subject:exam")

    assert second.matched_tags == []
    assert second.priority == "NORMAL"
    assert second.suppress_toast is False


# ---------------------------------------------------------------------------
# Attachment filename keywords
# ---------------------------------------------------------------------------


def test_attachment_keyword_promotes_vague_email_to_urgent(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(tmp_path, {"URGENT": {"attachment_keywords": ["timetable"]}})
    )

    match = engine.evaluate(
        _email(
            subject="Important Notice",
            snippet="See attached.",
            attachments=["Semester_Exam_Timetable.pdf"],
        )
    )

    assert match.priority == "URGENT"
    assert match.matched_tags == ["attachment:timetable"]


@pytest.mark.parametrize(
    "name",
    [
        "viva-group-list.xlsx",
        "VIVA_schedule_2026.pdf",
        "viva.docx",
        "Viva.PDF",
    ],
)
def test_attachment_keyword_matches_across_separators_and_extensions(
    tmp_path, name: str
) -> None:
    engine = RuleEngine(
        _rules_file(tmp_path, {"URGENT": {"attachment_keywords": ["viva"]}})
    )

    match = engine.evaluate(_email(attachments=[name]))

    assert match.priority == "URGENT"
    assert match.matched_tags == ["attachment:viva"]


def test_attachment_keyword_respects_token_boundaries(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(
            tmp_path,
            {"URGENT": {"attachment_keywords": ["viva", "repeat"]}},
        )
    )

    match = engine.evaluate(
        _email(attachments=["revival_poster.png", "unrepeatable_demo.zip"])
    )

    assert match.priority == "NORMAL"
    assert match.matched_tags == []


def test_multi_word_attachment_keyword_matches_split_filename(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(
            tmp_path,
            {"URGENT": {"attachment_keywords": ["hall_allocation"]}},
        )
    )

    match = engine.evaluate(_email(attachments=["Hall-Allocation-2026.pdf"]))

    assert match.priority == "URGENT"
    assert match.matched_tags == ["attachment:hall_allocation"]


def test_attachment_tier_precedence_beats_lower_tier_subject(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(
            tmp_path,
            {
                "URGENT": {"attachment_keywords": ["repeat"]},
                "CLUB": {"subject_keywords": ["workshop"]},
            },
        )
    )

    match = engine.evaluate(_email(subject="Workshop", attachments=["repeat_list.xlsx"]))

    assert match.priority == "URGENT"
    assert match.matched_tags == ["attachment:repeat"]


def test_missing_attachment_keywords_key_defaults_to_no_match(tmp_path) -> None:
    # Older rules.json files predate this key: they must load without KeyError
    # and simply never match on attachment names.
    engine = RuleEngine(
        _rules_file(tmp_path, {"ACADEMIC": {"subject_keywords": ["lecture"]}})
    )

    match = engine.evaluate(
        _email(subject="Lecture notes", attachments=["exam_timetable.pdf"])
    )

    assert match.priority == "ACADEMIC"
    assert match.matched_tags == ["subject:lecture"]


def test_none_attachments_are_treated_as_empty(tmp_path) -> None:
    engine = RuleEngine(
        _rules_file(tmp_path, {"URGENT": {"attachment_keywords": ["timetable"]}})
    )
    email = FetchedEmail(
        message_id="message-id",
        subject="Notice",
        sender="",
        date_str="",
        snippet="",
        attachments=None,  # type: ignore[arg-type]
    )

    match = engine.evaluate(email)

    assert match.priority == "NORMAL"
    assert match.matched_tags == []


# ---------------------------------------------------------------------------
# Invalid configuration is rejected loudly
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rules", "message"),
    [
        (["not", "an", "object"], "must contain a JSON object"),
        ({"URGENT": ["exam"]}, "must be an object"),
        ({"URGENT": {"subject_keywords": "exam"}}, "must be a list"),
        ({"URGENT": {"subject_keywords": [123]}}, "non-empty strings"),
        ({"URGENT": {"body_keywords": ["   "]}}, "non-empty strings"),
        ({"URGENT": {"attachment_keywords": "timetable"}}, "must be a list"),
        ({"URGENT": {"suppress_toast": "yes"}}, "must be boolean"),
    ],
)
def test_invalid_rules_file_raises_value_error(tmp_path, rules, message: str) -> None:
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(json.dumps(rules), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        RuleEngine(rules_path)


def test_malformed_json_rules_file_raises_value_error(tmp_path) -> None:
    rules_path = tmp_path / "rules.json"
    rules_path.write_text("{not valid json", encoding="utf-8")

    with pytest.raises(ValueError):
        RuleEngine(rules_path)

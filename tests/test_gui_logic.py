import json
import sqlite3
import threading
from types import SimpleNamespace

from src.db import StateDB
from src.fetcher import FetchedEmail
from src.rules import RuleEngine, _PRIORITY_TIERS
from src.ui.logic import (
    filter_inbox_items,
    normalize_rule_tier,
    normalize_rules_data,
    parse_keyword_input,
    parse_rules_json_text,
    run_mail_check,
    run_mail_check_worker,
    save_rules_file,
    validate_rules_data,
)


def _make_config(tmp_path):
    return SimpleNamespace(
        imap_host="mail.university.edu",
        imap_port=993,
        username="user@university.edu",
        password="secret",  # not used by mocked fetch
        lookback_days=2,
        db_path=str(tmp_path / "mail_state.db"),
        retention_days=30,
    )


def _sample_rules_raw():
    # Includes messy whitespace, duplicates, trailing commas/newlines, and mixed case dupes.
    return {
        "URGENT": {
            "sender_contains": " exam-office@university.edu , EXAM-OFFICE@university.edu,\n dean@university.edu, ",
            "subject_keywords": "exam, Exam,  deadline,\nVIVA,,",
            "body_keywords": "  submit  \n submit,deadline ",
            "attachment_keywords": "timetable, TIMETABLE, hall_allocation,\n",
            "suppress_toast": False,
        },
        "ACADEMIC": {
            "sender_contains": ["lms@university.edu", " LMS@university.edu ", ""],
            "subject_keywords": "lecture, quiz\nquiz",
            "body_keywords": "",
            "attachment_keywords": "notes,notes,",
            "suppress_toast": False,
        },
        "CLUB": {
            "sender_contains": "",
            "subject_keywords": "club, , club",
            "body_keywords": "\n",
            "attachment_keywords": "poster\nposter",
            "suppress_toast": True,
        },
        "IGNORE": {
            "sender_contains": "noreply@university.edu, noreply@university.edu",
            "subject_keywords": "newsletter",
            "body_keywords": "",
            "attachment_keywords": "",
            "suppress_toast": True,
        },
    }


def test_parse_keyword_input_normalizes_and_dedupes():
    assert parse_keyword_input(" exam, Exam,deadline,\nVIVA,, ") == [
        "exam",
        "deadline",
        "VIVA",
    ]
    assert parse_keyword_input([" a ", "A", "b", "", "B", "a"]) == ["a", "b"]
    assert parse_keyword_input("") == []
    assert parse_keyword_input(None) == []


def test_rule_editor_normalization_and_round_trip(tmp_path):
    raw = _sample_rules_raw()
    normalized = normalize_rules_data(raw)

    assert normalized["URGENT"]["sender_contains"] == ["exam-office@university.edu", "dean@university.edu"]
    assert normalized["URGENT"]["subject_keywords"] == ["exam", "deadline", "VIVA"]
    assert normalized["URGENT"]["body_keywords"] == ["submit", "deadline"]
    assert normalized["URGENT"]["attachment_keywords"] == ["timetable", "hall_allocation"]

    # suppress_toast preserved for every tier
    assert normalized["URGENT"]["suppress_toast"] is False
    assert normalized["ACADEMIC"]["suppress_toast"] is False
    assert normalized["CLUB"]["suppress_toast"] is True
    assert normalized["IGNORE"]["suppress_toast"] is True

    rules_path = tmp_path / "rules.json"
    ok, error = save_rules_file(rules_path, normalized)
    assert ok is True
    assert error == ""
    assert rules_path.exists()

    # valid, indented UTF-8 JSON
    text = rules_path.read_text(encoding="utf-8")
    assert text.endswith("\n")
    assert '\n  "URGENT"' in text  # indented
    loaded = json.loads(text)
    assert set(loaded.keys()) == set(_PRIORITY_TIERS)

    # Round-trip loads cleanly with RuleEngine
    engine = RuleEngine(rules_path)
    match = engine.evaluate(
        FetchedEmail(
            message_id="<1@university.edu>",
            subject="Exam timetable",
            sender="exam-office@university.edu",
            date_str="Fri, 18 Dec 2026 10:00:00 +0000",
            snippet="submit before deadline",
            attachments=["hall_allocation.pdf"],
        )
    )
    assert match.priority == "URGENT"
    assert "sender:exam-office@university.edu" in match.matched_tags
    assert "subject:exam" in match.matched_tags
    assert "attachment:hall_allocation" in match.matched_tags
    assert match.suppress_toast is False


def test_save_rules_does_not_overwrite_valid_file_on_invalid_input(tmp_path):
    rules_path = tmp_path / "rules.json"
    valid = normalize_rules_data(_sample_rules_raw())
    ok, err = save_rules_file(rules_path, valid)
    assert ok is True
    original = rules_path.read_text(encoding="utf-8")

    invalid_missing_tier = {
        "URGENT": valid["URGENT"],
        "ACADEMIC": valid["ACADEMIC"],
        "CLUB": valid["CLUB"],
        # IGNORE missing
    }
    ok, err = save_rules_file(rules_path, invalid_missing_tier)
    assert ok is False
    assert "IGNORE" in err
    assert rules_path.read_text(encoding="utf-8") == original

    invalid_non_list = {**valid, "ACADEMIC": {**valid["ACADEMIC"], "subject_keywords": "not-a-list"}}
    ok, err = save_rules_file(rules_path, invalid_non_list)
    assert ok is False
    assert "subject_keywords" in err
    assert "list" in err.lower()
    assert rules_path.read_text(encoding="utf-8") == original


def test_validate_rules_data_reports_clear_errors():
    ok, err = validate_rules_data({"URGENT": {}, "ACADEMIC": {}, "CLUB": {}})
    assert ok is False
    assert "IGNORE" in err

    bad = normalize_rules_data(_sample_rules_raw())
    bad["CLUB"]["body_keywords"] = [1, "ok"]  # type: ignore[list-item]
    ok, err = validate_rules_data(bad)
    assert ok is False
    assert "CLUB.body_keywords" in err

    bad = normalize_rules_data(_sample_rules_raw())
    bad["URGENT"]["suppress_toast"] = "yes"  # type: ignore[assignment]
    ok, err = validate_rules_data(bad)
    assert ok is False
    assert "suppress_toast" in err


def test_parse_rules_json_text_rejects_malformed_json():
    try:
        parse_rules_json_text("{not json")
    except ValueError as exc:
        msg = str(exc)
        assert "Malformed JSON" in msg
        assert "line" in msg.lower()
    else:
        raise AssertionError("Expected ValueError for malformed JSON")


def test_empty_keyword_strings_and_trailing_commas_are_stripped():
    tier = normalize_rule_tier(
        "ACADEMIC",
        {
            "sender_contains": ",, ,",
            "subject_keywords": "lecture, , tutorial,",
            "body_keywords": "\n\n",
            "attachment_keywords": ["", "  ", "notes", ""],
            "suppress_toast": False,
        },
    )
    assert tier["sender_contains"] == []
    assert tier["subject_keywords"] == ["lecture", "tutorial"]
    assert tier["body_keywords"] == []
    assert tier["attachment_keywords"] == ["notes"]


def test_filter_inbox_items_by_priority_and_search():
    items = [
        {"priority": "URGENT", "subject": "Exam timetable", "sender": "exam-office@university.edu", "reviewed": 0},
        {"priority": "ACADEMIC", "subject": "Lecture notes", "sender": "lecturer@university.edu", "reviewed": 1},
        {"priority": "CLUB", "subject": "Club meetup", "sender": "club@university.edu", "reviewed": 0},
        {"priority": "NORMAL", "subject": "Hello", "sender": "friend@example.com", "reviewed": 1},
    ]

    assert [i["priority"] for i in filter_inbox_items(items, priority="ALL", query="")] == [
        "URGENT",
        "ACADEMIC",
        "CLUB",
        "NORMAL",
    ]
    assert [i["priority"] for i in filter_inbox_items(items, priority="URGENT", query="")] == ["URGENT"]
    assert [i["subject"] for i in filter_inbox_items(items, priority="NEW", query="")] == [
        "Exam timetable",
        "Club meetup",
    ]
    # case-insensitive subject match
    assert [i["subject"] for i in filter_inbox_items(items, priority="ALL", query="timetable")] == ["Exam timetable"]
    # case-insensitive sender match
    assert [i["subject"] for i in filter_inbox_items(items, priority="ALL", query="LECTURER@UNIVERSITY.EDU")] == ["Lecture notes"]
    # priority filter is respected when query also matches
    assert [i["subject"] for i in filter_inbox_items(items, priority="ACADEMIC", query="club")] == []
    # case-insensitive substring across subject and sender
    assert [i["subject"] for i in filter_inbox_items(items, priority="ALL", query="  CLuB  ")] == ["Club meetup"]


def test_background_worker_is_thread_safe_and_updates_db(tmp_path):
    config = _make_config(tmp_path)
    rules_path = tmp_path / "rules.json"
    save_rules_file(rules_path, normalize_rules_data(_sample_rules_raw()))

    calls = {"fetch": 0, "notify": 0}
    worker_threads = []

    def fake_fetch(host, port, username, password, lookback_days):
        calls["fetch"] += 1
        worker_threads.append(threading.current_thread().name)
        assert host == "mail.university.edu"
        return [
            FetchedEmail(
                message_id="<msg-1@university.edu>",
                subject="Exam notice",
                sender="exam-office@university.edu",
                date_str="Fri, 18 Dec 2026 10:00:00 +0000",
                snippet="See attached timetable",
                attachments=["timetable.pdf"],
            )
        ]

    def fake_notify(classified, digest_directory):
        calls["notify"] += 1
        assert classified
        p = tmp_path / "digests" / "2026-12-18.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# digest\n", encoding="utf-8")
        return p

    def fake_prune_digests(retention_days, digest_directory):
        assert retention_days == 30
        return []

    callback = {}
    state = {"running": False}
    done = threading.Event()

    def on_complete(ok, message, result):
        callback["ok"] = ok
        callback["message"] = message
        callback["result"] = result
        callback["thread"] = threading.current_thread().name
        done.set()

    thread = run_mail_check_worker(
        config=config,
        rules_path=rules_path,
        digest_dir=tmp_path / "digests",
        fetch_fn=fake_fetch,
        notify_fn=fake_notify,
        prune_digests_fn=fake_prune_digests,
        on_complete=on_complete,
        state=state,
    )

    thread.join(timeout=5)
    assert not thread.is_alive()
    assert done.wait(timeout=1)

    assert callback["ok"] is True
    assert "Fetched 1 message(s), 1 new." in callback["message"]
    assert callback["result"]["urgent_found"] is True
    assert calls == {"fetch": 1, "notify": 1}
    assert state["running"] is False
    assert worker_threads == ["mail-check-worker"]

    # DB was updated by worker-owned short-lived connections (no cross-thread error).
    with StateDB(config.db_path, read_only=True) as db:
        assert db.is_seen("<msg-1@university.edu>") is True
        stats = db.get_stats()
        assert stats["total"] == 1


def test_background_worker_surfaces_fetch_error_and_clears_running_state(tmp_path):
    config = _make_config(tmp_path)
    rules_path = tmp_path / "rules.json"
    save_rules_file(rules_path, normalize_rules_data(_sample_rules_raw()))

    def failing_fetch(*args, **kwargs):
        raise RuntimeError("transient network failure")

    notify_calls = []

    def fake_notify(*args, **kwargs):
        notify_calls.append(args)
        return None

    callback = {}
    state = {"running": False}
    done = threading.Event()

    def on_complete(ok, message, result):
        callback["ok"] = ok
        callback["message"] = message
        callback["result"] = result
        done.set()

    thread = run_mail_check_worker(
        config=config,
        rules_path=rules_path,
        digest_dir=tmp_path / "digests",
        fetch_fn=failing_fetch,
        notify_fn=fake_notify,
        prune_digests_fn=lambda *a, **k: [],
        on_complete=on_complete,
        state=state,
    )

    thread.join(timeout=5)
    assert not thread.is_alive()
    assert done.wait(timeout=1)

    assert callback["ok"] is False
    assert "transient network failure" in callback["message"]
    assert callback["result"] is None
    assert state["running"] is False  # never stuck
    assert notify_calls == []  # no toast/notification side effects


def test_run_mail_check_uses_injected_dependencies_no_network(tmp_path):
    # Direct helper coverage (also used by the GUI) with no real IMAP/toast calls.
    config = _make_config(tmp_path)
    rules_path = tmp_path / "rules.json"
    save_rules_file(rules_path, normalize_rules_data(_sample_rules_raw()))

    seen_hosts = []

    def fake_fetch(host, port, username, password, lookback_days):
        seen_hosts.append(host)
        return []

    result = run_mail_check(
        config=config,
        rules_path=rules_path,
        digest_dir=tmp_path / "digests",
        fetch_fn=fake_fetch,
        notify_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("notify should not be called")),
        prune_digests_fn=lambda *a, **k: [],
    )

    assert seen_hosts == ["mail.university.edu"]
    assert result["fetched"] == 0
    assert result["new"] == 0
    assert result["digest_path"] is None
    assert "No new unseen mail." in result["message"]


def test_state_db_open_close_in_worker_thread_no_cross_thread_error(tmp_path):
    # Explicitly prove StateDB usage pattern is safe when called from a worker thread.
    db_path = tmp_path / "mail_state.db"
    errors = []
    done = threading.Event()

    def worker():
        try:
            with StateDB(str(db_path)) as db:
                db.mark_seen("m1", "s", "f", "d")
            with StateDB(str(db_path), read_only=True) as db:
                assert db.is_seen("m1") is True
        except Exception as exc:  # pragma: no cover - assertion path
            errors.append(exc)
        finally:
            done.set()

    t = threading.Thread(target=worker)
    t.start()
    t.join(timeout=5)
    assert done.is_set()
    assert errors == []
    # sqlite3.ProgrammingError would have been captured above; explicit sanity check:
    for err in errors:
        assert not isinstance(err, sqlite3.ProgrammingError)

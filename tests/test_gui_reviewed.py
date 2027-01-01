"""Headless tests for local-only NEW/REVIEWED GUI status persistence."""

import src.ui.app as app_module
from src.db import StateDB
from src.ui.app import App


def test_set_message_reviewed_updates_local_db_without_imap(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "mail_state.db"
    with StateDB(str(db_path)) as db:
        db.mark_seen("msg-1", "Exam timetable", "exam-office@university.edu", "date")

    monkeypatch.setattr(app_module, "_resolve_db_path", lambda: str(db_path))
    monkeypatch.setattr(app_module, "REPO_ROOT", tmp_path)

    fake = object.__new__(App)
    item = {"message_id": "msg-1", "subject": "Exam timetable", "sender": "exam-office@university.edu", "reviewed": 0}

    assert fake._set_message_reviewed(item, True) is True
    assert item["reviewed"] == 1
    with StateDB(str(db_path), read_only=True) as db:
        assert db.is_reviewed("msg-1") is True

    assert fake._set_message_reviewed(item, False) is True
    assert item["reviewed"] == 0
    with StateDB(str(db_path), read_only=True) as db:
        assert db.is_reviewed("msg-1") is False


def test_set_message_reviewed_legacy_digest_matches_subject_and_sender(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "mail_state.db"
    with StateDB(str(db_path)) as db:
        db.mark_seen("msg-2", "Club meetup", "club@university.edu", "date")

    monkeypatch.setattr(app_module, "_resolve_db_path", lambda: str(db_path))
    monkeypatch.setattr(app_module, "REPO_ROOT", tmp_path)

    fake = object.__new__(App)
    # Older digest entries have no Message-ID field.
    item = {"subject": "Club meetup", "sender": "club@university.edu", "reviewed": 0}

    assert fake._set_message_reviewed(item, True) is True
    assert item["message_id"] == "msg-2"
    assert item["reviewed"] == 1
    with StateDB(str(db_path), read_only=True) as db:
        assert db.is_reviewed("msg-2") is True


def test_load_inbox_items_merges_reviewed_status(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "mail_state.db"
    with StateDB(str(db_path)) as db:
        db.mark_seen("msg-3", "Lecture notes", "lecturer@university.edu", "date")
        db.mark_reviewed("msg-3", True)

    digest_dir = tmp_path / "digests"
    digest_dir.mkdir()
    (digest_dir / "2026-12-25.md").write_text(
        "## 🔴 Lecture notes — 2026-12-25T09:00:00+00:00\n\n"
        "- **Priority:** URGENT\n"
        "- **Sender:** lecturer@university.edu\n"
        "- **Subject:** Lecture notes\n"
        "- **Message-ID:** msg-3\n"
        "- **Attachments:** No\n"
        "- **Snippet:** Notes\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(app_module, "_resolve_db_path", lambda: str(db_path))
    monkeypatch.setattr(app_module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(app_module, "DIGEST_DIR", digest_dir)

    items = app_module.load_inbox_items()
    assert len(items) == 1
    assert items[0]["message_id"] == "msg-3"
    assert items[0]["reviewed"] == 1

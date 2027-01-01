import os
import sqlite3
import types
from datetime import datetime, timedelta, timezone

import pytest

import main as cli
from src.db import StateDB
from src.rules import RuleMatch


def _utc(hours_ago: int = 0) -> str:
    moment = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    return (moment - timedelta(hours=hours_ago)).isoformat()


def _insert_rows(db_path, count: int) -> None:
    connection = sqlite3.connect(db_path)
    connection.execute(
        "CREATE TABLE seen_emails ("
        "message_id TEXT PRIMARY KEY, "
        "subject TEXT, "
        "sender TEXT, "
        "received_date TEXT, "
        "notified_at TEXT)"
    )
    for index in range(count):
        connection.execute(
            "INSERT INTO seen_emails VALUES (?, ?, ?, ?, ?)",
            (
                f"id-{index}",
                f"Subject {index}",
                f"Sender {index} <sender{index}@university.edu>",
                "Sat, 13 Dec 2026 09:00:00 +0530",
                _utc(index),
            ),
        )
    connection.commit()
    connection.close()


@pytest.fixture(autouse=True)
def offline_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    # Keep tests independent of a developer's real .env / DB_PATH.
    monkeypatch.setattr(cli, "_REPO_ROOT", tmp_path)
    monkeypatch.setenv("DB_PATH", "mail_state.db")
    # Task Scheduler inspection must never hit the real system during tests.
    monkeypatch.setattr(
        cli.subprocess,
        "run",
        lambda *_args, **_kwargs: types.SimpleNamespace(returncode=1, stdout=""),
    )

    def _unexpected_call(*_args, **_kwargs):
        raise AssertionError("offline command must not contact the mailbox")

    monkeypatch.setattr(cli, "fetch_recent_emails", _unexpected_call)
    monkeypatch.setattr(cli, "notify_new_emails", _unexpected_call)
    return tmp_path


def test_recent_without_database_does_not_create_one(capsys, tmp_path) -> None:
    exit_code = cli.main(["--recent"])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "No tracked emails yet" in output
    assert "mail_state.db" in output
    assert not (tmp_path / "mail_state.db").exists()
    assert not (tmp_path / "logs").exists()


def test_recent_empty_database_reports_no_emails(capsys, tmp_path) -> None:
    with StateDB(str(tmp_path / "mail_state.db")):
        pass

    assert cli.main(["--recent"]) == 0
    assert "No tracked emails yet" in capsys.readouterr().out


def test_recent_prints_aligned_table_newest_first(capsys, tmp_path) -> None:
    db_path = tmp_path / "mail_state.db"
    _insert_rows(db_path, 3)

    assert cli.main(["--recent", "2"]) == 0

    output = capsys.readouterr().out
    lines = output.splitlines()
    assert lines[0] == "Most recent tracked emails (2):"
    assert "Seen (UTC)" in lines[1]
    assert "Priority" in lines[1]
    assert "From" in lines[1]
    # Newest (lowest "hours ago") first, limited to two rows.
    assert "Subject 0" in output
    assert "Subject 1" in output
    assert "Subject 2" not in output
    assert "sender0@univer" in output  # sender is truncated in the fixed-width table
    assert "2026-12-13 12:00:00" in output
    # Legacy schema has no priority column; render a placeholder.
    row_lines = [
        line for line in lines if line.startswith("2026-12-13 12:00:00")
    ]
    assert row_lines
    assert row_lines[0][19:22] == "  -"


def test_recent_defaults_to_ten_rows(capsys, tmp_path) -> None:
    _insert_rows(tmp_path / "mail_state.db", 12)

    assert cli.main(["--recent"]) == 0

    output = capsys.readouterr().out
    assert "Most recent tracked emails (10):" in output
    assert "Subject 0" in output
    assert "Subject 9" in output
    assert "Subject 10" not in output


def test_recent_shows_stored_priority(capsys, tmp_path) -> None:
    db_path = tmp_path / "mail_state.db"
    connection = sqlite3.connect(db_path)
    connection.execute(
        "CREATE TABLE seen_emails ("
        "message_id TEXT PRIMARY KEY, subject TEXT, sender TEXT, "
        "received_date TEXT, notified_at TEXT, priority TEXT)"
    )
    connection.execute(
        "INSERT INTO seen_emails VALUES (?, ?, ?, ?, ?, ?)",
        ("id-1", "Midterm Exam", "Exams Unit", "date", _utc(1), "URGENT"),
    )
    connection.commit()
    connection.close()

    assert cli.main(["--recent", "1"]) == 0
    assert "URGENT" in capsys.readouterr().out


def test_recent_rejects_invalid_limits() -> None:
    for value in ("0", "-3", "abc"):
        with pytest.raises(SystemExit):
            cli.main(["--recent", value])


def test_status_without_any_local_state(capsys, tmp_path) -> None:
    assert cli.main(["--status"]) == 0

    output = capsys.readouterr().out
    assert "Uni Mail Watch status" in output
    assert "mail_state.db (not created yet)" in output
    assert "Tracked emails : 0" in output
    assert "Last recorded  : (none)" in output
    assert "none yet" in output
    assert "no log file yet" in output
    assert "Scheduler errors: None" in output
    assert "Scheduled task : not registered" in output
    assert not (tmp_path / "mail_state.db").exists()
    assert not (tmp_path / "logs").exists()


def test_status_summarises_database_digest_logs_and_errors(capsys, tmp_path) -> None:
    db_path = tmp_path / "mail_state.db"
    _insert_rows(db_path, 2)

    digest = tmp_path / "digests" / "2026-12-13.md"
    digest.parent.mkdir()
    digest.write_text(
        "## First — 2026-12-13T08:30:00\n\n- **Priority:** URGENT\n\n"
        "## Second — 2026-12-13T18:30:00\n\n- **Priority:** NORMAL\n",
        encoding="utf-8",
    )

    log_directory = tmp_path / "logs"
    log_directory.mkdir()
    (log_directory / "watch.log").write_text(
        "\n".join(f"line {index}" for index in range(1, 8)) + "\n",
        encoding="utf-8",
    )
    (log_directory / "scheduler_errors.log").write_text(
        "".join(
            f"[2026-12-0{index} 08:30:00] failure {index}\n    detail {index}\n"
            for index in range(1, 6)
        ),
        encoding="utf-8",
    )

    assert cli.main(["--status"]) == 0

    output = capsys.readouterr().out
    assert "mail_state.db" in output
    assert "Tracked emails : 2" in output
    assert "Latest digest  : " in output
    assert "2026-12-13.md (2 entries)" in output
    assert "line 7" in output
    assert "line 5" in output
    assert "line 4" in output
    assert "line 3" in output
    assert "line 2" not in output
    assert "line 1" not in output
    assert "WARNING: scheduler errors detected" in output
    assert "failure 5" in output
    assert "failure 3" in output
    assert "failure 2" not in output
    assert "failure 1" not in output


def test_status_treats_empty_scheduler_error_log_as_clean(capsys, tmp_path) -> None:
    log_directory = tmp_path / "logs"
    log_directory.mkdir()
    (log_directory / "scheduler_errors.log").touch()

    assert cli.main(["--status"]) == 0
    assert "Scheduler errors: None" in capsys.readouterr().out


def test_status_handles_corrupt_database(capsys, tmp_path) -> None:
    (tmp_path / "mail_state.db").write_bytes(b"not a sqlite database")

    assert cli.main(["--status"]) == 0

    output = capsys.readouterr().out
    assert "Database error" in output
    assert "Tracked emails : 0" in output


def test_scheduled_task_status_reports_missing_task(monkeypatch) -> None:
    if os.name != "nt":
        pytest.skip("Windows Task Scheduler is Windows-only")

    monkeypatch.setattr(
        cli.subprocess,
        "run",
        lambda *_args, **_kwargs: types.SimpleNamespace(returncode=1, stdout=""),
    )
    assert cli._scheduled_task_status() == "not registered"


def test_scheduled_task_status_returns_task_summary(monkeypatch) -> None:
    if os.name != "nt":
        pytest.skip("Windows Task Scheduler is Windows-only")

    monkeypatch.setattr(
        cli.subprocess,
        "run",
        lambda *_args, **_kwargs: types.SimpleNamespace(
            returncode=0, stdout="State: Ready | Last run: today\n"
        ),
    )
    assert cli._scheduled_task_status() == "State: Ready | Last run: today"


def test_scheduled_task_status_never_raises(monkeypatch) -> None:
    if os.name != "nt":
        pytest.skip("Windows Task Scheduler is Windows-only")

    def _boom(*_args, **_kwargs):
        raise TimeoutError("powershell hung")

    monkeypatch.setattr(cli.subprocess, "run", _boom)
    assert cli._scheduled_task_status() == "unavailable (TimeoutError)"


def test_dry_run_prints_attachment_filenames(
    monkeypatch,
    tmp_path,
    capsys,
) -> None:
    config = cli.Config(
        imap_host="mail.university.edu",
        imap_port=993,
        username="user@example.edu",
        password="secret",
        lookback_days=2,
        db_path="mail_state.db",
        retention_days=30,
    )
    email = cli.FetchedEmail(
        message_id="<attachments@example.edu>",
        subject="Lab results",
        sender="Lecturer <lecturer@example.edu>",
        date_str="Mon, 30 Nov 2026 10:00:00 +0530",
        snippet="Please find the attachments.",
        attachments=["timetable.pdf", "lab_sheet.docx"],
    )

    class _StubRuleEngine:
        def evaluate(self, _email):
            return RuleMatch("URGENT", ["subject:results"])

    monkeypatch.setattr(cli.Config, "from_env", classmethod(lambda cls: config))
    monkeypatch.setattr(cli, "fetch_recent_emails", lambda *args, **kwargs: [email])
    monkeypatch.setattr(cli, "RuleEngine", _StubRuleEngine)

    assert cli.main(["--dry-run"]) == 0

    output = capsys.readouterr().out
    assert "Subject: Lab results" in output
    assert "Priority: URGENT" in output
    assert "Attachments: timetable.pdf, lab_sheet.docx" in output
    assert not (tmp_path / "mail_state.db").exists()

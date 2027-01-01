import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import main as watch_main
from src.config import Config
from src.notifier import prune_old_digests


def _digest_name(days_ago: int) -> str:
    return (datetime.now().date() - timedelta(days=days_ago)).isoformat() + ".md"


def _seed_record(db_path: Path, *, days_ago: int) -> None:
    notified_at = (
        datetime.now(timezone.utc) - timedelta(days=days_ago)
    ).isoformat()
    connection = sqlite3.connect(db_path)
    connection.execute(
        "CREATE TABLE IF NOT EXISTS seen_emails ("
        "message_id TEXT PRIMARY KEY, subject TEXT, sender TEXT, "
        "received_date TEXT, notified_at TEXT)"
    )
    connection.execute(
        "INSERT INTO seen_emails VALUES ('old', 'Old mail', "
        "'sender@example.edu', 'date', ?)",
        (notified_at,),
    )
    connection.commit()
    connection.close()


def _count_rows(db_path: Path) -> int:
    connection = sqlite3.connect(db_path)
    try:
        return int(
            connection.execute("SELECT COUNT(*) FROM seen_emails").fetchone()[0]
        )
    finally:
        connection.close()


def _fake_config(*, retention_days: int = 30) -> Config:
    return Config(
        imap_host="mail.university.edu",
        imap_port=993,
        username="user@example.edu",
        password="secret",
        lookback_days=2,
        db_path="mail_state.db",
        retention_days=retention_days,
    )


def _prepare_offline_run(monkeypatch, tmp_path, *, retention_days: int = 30):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(watch_main, "_REPO_ROOT", tmp_path)
    _seed_record(tmp_path / "mail_state.db", days_ago=40)

    directory = tmp_path / "digests"
    directory.mkdir()
    expired_digest = directory / _digest_name(40)
    recent_digest = directory / _digest_name(2)
    expired_digest.write_text("## old\n", encoding="utf-8")
    recent_digest.write_text("## recent\n", encoding="utf-8")

    config = _fake_config(retention_days=retention_days)
    monkeypatch.setattr(
        watch_main.Config,
        "from_env",
        classmethod(lambda cls: config),
    )
    monkeypatch.setattr(watch_main, "fetch_recent_emails", lambda *args, **kwargs: [])
    monkeypatch.setattr(watch_main, "RuleEngine", lambda: object())
    monkeypatch.setattr(
        watch_main,
        "_configure_logging",
        lambda: logging.getLogger("test_retention"),
    )

    def _unexpected(*_args, **_kwargs):
        raise AssertionError("no new mail should be notified")

    monkeypatch.setattr(watch_main, "notify_new_emails", _unexpected)
    return expired_digest, recent_digest


# ---------------------------------------------------------------------------
# Digest pruning
# ---------------------------------------------------------------------------


def test_prune_old_digests_deletes_only_expired_dated_files(tmp_path) -> None:
    directory = tmp_path / "digests"
    directory.mkdir()

    expired = directory / _digest_name(31)
    boundary = directory / _digest_name(30)
    recent = directory / _digest_name(1)
    unparseable = directory / "notes.md"
    invalid_date = directory / "2026-13-40.md"
    for path in (expired, boundary, recent, unparseable, invalid_date):
        path.write_text("## entry\n", encoding="utf-8")

    directory_named_like_digest = directory / "2020-01-01.md"
    directory_named_like_digest.mkdir()

    removed = prune_old_digests(30, directory)

    assert removed == [expired]
    assert not expired.exists()
    for kept in (boundary, recent, unparseable, invalid_date):
        assert kept.exists()
    assert directory_named_like_digest.is_dir()


def test_prune_old_digests_missing_directory_returns_empty(tmp_path) -> None:
    assert prune_old_digests(30, tmp_path / "missing") == []


def test_prune_old_digests_non_positive_retention_is_noop(tmp_path) -> None:
    directory = tmp_path / "digests"
    directory.mkdir()
    old = directory / _digest_name(500)
    old.write_text("## old\n", encoding="utf-8")

    assert prune_old_digests(0, directory) == []
    assert prune_old_digests(-1, directory) == []
    assert old.exists()


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_config_retention_days_default_is_30(monkeypatch) -> None:
    monkeypatch.setattr("src.config.load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("UNI_USERNAME", "user")
    monkeypatch.setenv("UNI_PASSWORD", "secret")
    monkeypatch.delenv("RETENTION_DAYS", raising=False)

    assert Config.from_env().retention_days == 30


def test_config_reads_retention_days_override(monkeypatch) -> None:
    monkeypatch.setattr("src.config.load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("UNI_USERNAME", "user")
    monkeypatch.setenv("UNI_PASSWORD", "secret")
    monkeypatch.setenv("RETENTION_DAYS", "45")

    assert Config.from_env().retention_days == 45


# ---------------------------------------------------------------------------
# Wiring into the regular (non-dry-run) execution path
# ---------------------------------------------------------------------------


def test_successful_run_prunes_old_records_and_digests(
    monkeypatch,
    tmp_path,
) -> None:
    expired_digest, recent_digest = _prepare_offline_run(monkeypatch, tmp_path)

    assert watch_main.main(["--silent-empty"]) == 0

    assert not expired_digest.exists()
    assert recent_digest.exists()

    assert _count_rows(tmp_path / "mail_state.db") == 0


def test_retention_setting_controls_pruning(monkeypatch, tmp_path) -> None:
    expired_digest, recent_digest = _prepare_offline_run(
        monkeypatch,
        tmp_path,
        retention_days=60,
    )

    assert watch_main.main(["--silent-empty"]) == 0

    # 40-day-old state is inside a 60-day window and must be kept.
    assert expired_digest.exists()
    assert recent_digest.exists()
    assert _count_rows(tmp_path / "mail_state.db") == 1


def test_dry_run_never_prunes(monkeypatch, tmp_path) -> None:
    expired_digest, recent_digest = _prepare_offline_run(monkeypatch, tmp_path)

    assert watch_main.main(["--dry-run", "--silent-empty"]) == 0

    assert expired_digest.exists()
    assert recent_digest.exists()
    assert _count_rows(tmp_path / "mail_state.db") == 1

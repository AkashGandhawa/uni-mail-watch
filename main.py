import argparse
import logging
import os
import re
import sqlite3
import subprocess
import sys
from collections import deque
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Sequence

from dotenv import load_dotenv

from src.config import Config
from src.db import StateDB
from src.fetcher import EmailFetchError, FetchedEmail, fetch_recent_emails
from src.notifier import notify_new_emails, prune_old_digests
from src.paths import (
    ensure_default_config,
    get_app_dir,
    get_data_dir,
    get_db_path,
    get_digests_dir,
    get_env_path,
    is_frozen,
)
from src.rules import RuleEngine


_REPO_ROOT = get_app_dir()


def _digest_directory() -> Path:
    """Digest directory for the current mode (honours test _REPO_ROOT overrides)."""
    return get_digests_dir() if is_frozen() else _REPO_ROOT / "digests"


def _log_directory() -> Path:
    return get_data_dir() / "logs" if is_frozen() else _REPO_ROOT / "logs"


_SCHEDULED_TASK_NAME = "UniMailWatch"
_RECENT_TIME_WIDTH = 19
_RECENT_PRIORITY_WIDTH = 8
_RECENT_SENDER_WIDTH = 28
_RECENT_SUBJECT_WIDTH = 60


def _configure_logging() -> logging.Logger:
    log_directory = _log_directory()
    log_directory.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("uni_mail_watch")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()

    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    file_handler = RotatingFileHandler(
        log_directory / "watch.log",
        maxBytes=1_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)
    return logger


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer value: {value!r}") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _resolve_db_path() -> str:
    """Read DB_PATH without requiring mail credentials.

    Config.from_env() validates UNI_USERNAME/UNI_PASSWORD, which offline
    inspection commands must not depend on.
    """
    load_dotenv(dotenv_path=get_env_path() if is_frozen() else _REPO_ROOT / ".env")
    return os.getenv("DB_PATH", str(get_db_path() if is_frozen() else _REPO_ROOT / "mail_state.db"))


def _shorten(value: object, width: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= width:
        return text
    if width <= 1:
        return "…"[:width]
    return text[: width - 1] + "…"


def _format_timestamp(value: object) -> str:
    if not value:
        return "(none)"
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return text[:19]
    # Timestamps are recorded in UTC; treat legacy naive values the same way.
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _human_size(byte_count: int) -> str:
    if byte_count < 1024:
        return f"{byte_count} B"
    if byte_count < 1024 * 1024:
        return f"{byte_count / 1024:.1f} KB"
    return f"{byte_count / (1024 * 1024):.1f} MB"


def _tail_lines(path: Path, count: int) -> list[str]:
    with path.open(encoding="utf-8", errors="replace") as log_file:
        return [line.rstrip("\r\n") for line in deque(log_file, maxlen=count)]


def _split_error_entries(text: str) -> list[str]:
    pattern = re.compile(r"(?m)^(?=\[\d{4}-\d{2}-\d{2}\s)")
    entries = [entry.strip() for entry in pattern.split(text) if entry.strip()]
    if entries:
        return entries
    stripped = text.strip()
    return [stripped] if stripped else []


def _latest_digest() -> tuple[Path | None, int]:
    digest_dir = _digest_directory()
    if not digest_dir.is_dir():
        return None, 0

    candidates = list(digest_dir.glob("*.md"))
    if not candidates:
        return None, 0

    def _sort_key(path: Path) -> tuple[float, str]:
        try:
            modified = path.stat().st_mtime
        except OSError:
            modified = 0.0
        return modified, path.name

    latest = max(candidates, key=_sort_key)
    try:
        text = latest.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return latest, 0

    entries = sum(1 for line in text.splitlines() if line.startswith("## "))
    return latest, entries


def _scheduled_task_status() -> str:
    if os.name != "nt":
        return "not available (Windows only)"

    command = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        (
            f"$task = Get-ScheduledTask -TaskName '{_SCHEDULED_TASK_NAME}' -ErrorAction Stop; "
            f"$info = Get-ScheduledTaskInfo -TaskName '{_SCHEDULED_TASK_NAME}'; "
            "Write-Output ('State: {0} | Last run: {1} | Next run: {2} | "
            "Last result: {3}' -f $task.State, $info.LastRunTime, "
            "$info.NextRunTime, $info.LastTaskResult)"
        ),
    ]

    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except Exception as exc:  # Status output must never crash the CLI.
        return f"unavailable ({type(exc).__name__})"

    if completed.returncode != 0:
        return "not registered"

    output = (completed.stdout or "").strip()
    return output or "not registered"


def _run_recent(limit: int) -> int:
    db_path = _resolve_db_path()
    database_path = Path(db_path)

    if not database_path.is_file():
        print(f"No tracked emails yet: database not found at {db_path}.")
        return 0

    try:
        with StateDB(db_path, read_only=True) as database:
            records = database.get_recent(limit)
    except (sqlite3.Error, OSError) as exc:
        print(f"Could not read email history from {db_path}: {exc}")
        return 1

    if not records:
        print(f"No tracked emails yet in {db_path}.")
        return 0

    header = (
        f"{'Seen (UTC)':<{_RECENT_TIME_WIDTH}}  "
        f"{'Priority':<{_RECENT_PRIORITY_WIDTH}}  "
        f"{'From':<{_RECENT_SENDER_WIDTH}}  Subject"
    )
    print(f"Most recent tracked emails ({len(records)}):")
    print(header)
    print(
        "-"
        * (
            _RECENT_TIME_WIDTH
            + 2
            + _RECENT_PRIORITY_WIDTH
            + 2
            + _RECENT_SENDER_WIDTH
            + 2
            + _RECENT_SUBJECT_WIDTH
        )
    )
    for record in records:
        priority = str(record.get("priority") or "-").upper()
        print(
            f"{_format_timestamp(record.get('notified_at')):<{_RECENT_TIME_WIDTH}}  "
            f"{priority:<{_RECENT_PRIORITY_WIDTH}}  "
            f"{_shorten(record.get('sender'), _RECENT_SENDER_WIDTH):<{_RECENT_SENDER_WIDTH}}  "
            f"{_shorten(record.get('subject'), _RECENT_SUBJECT_WIDTH)}"
        )
    return 0


def _print_watch_log_tail() -> None:
    watch_log_path = _log_directory() / "watch.log"
    if not watch_log_path.is_file():
        print("Watch log      : no log file yet")
        return

    try:
        lines = _tail_lines(watch_log_path, 5)
    except OSError as exc:
        print(f"Watch log      : could not read ({exc})")
        return

    print("Watch log      : last 5 lines")
    for line in lines:
        print(f"  {line}")


def _print_scheduler_errors() -> None:
    try:
        scheduler_log_path = _log_directory() / "scheduler_errors.log"
        has_errors = (
            scheduler_log_path.is_file()
            and scheduler_log_path.stat().st_size > 0
        )
    except OSError:
        has_errors = False

    if not has_errors:
        print("Scheduler errors: None")
        return

    try:
        text = scheduler_log_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"Scheduler errors: could not read {scheduler_log_path} ({exc})")
        return

    entries = _split_error_entries(text)[-3:]
    if not entries:
        print("Scheduler errors: None")
        return

    banner = "!" * 60
    print(banner)
    print("WARNING: scheduler errors detected (showing the last 3 entries)")
    print(banner)
    for index, entry in enumerate(entries):
        if index:
            print()
        for line in entry.splitlines():
            print(f"  {line}")


def _run_status() -> int:
    db_path = _resolve_db_path()
    database_path = Path(db_path)

    print("Uni Mail Watch status")
    print("=" * 60)

    stats = {"total": 0, "last_24h": 0, "last_7d": 0, "latest_notified_at": None}
    if database_path.is_file():
        try:
            size = _human_size(database_path.stat().st_size)
        except OSError:
            size = "unknown size"
        print(f"Database       : {db_path} ({size})")
        try:
            with StateDB(db_path, read_only=True) as database:
                stats = database.get_stats()
        except (sqlite3.Error, OSError) as exc:
            print(f"Database error : {exc}")
    else:
        print(f"Database       : {db_path} (not created yet)")

    print(f"Tracked emails : {stats['total']}")
    print(f"Last recorded  : {_format_timestamp(stats['latest_notified_at'])}")
    print(f"Seen 24h / 7d  : {stats['last_24h']} / {stats['last_7d']}")

    digest_path, digest_entries = _latest_digest()
    if digest_path is None:
        print("Latest digest  : none yet (digests/)")
    else:
        label = "entry" if digest_entries == 1 else "entries"
        print(f"Latest digest  : {digest_path} ({digest_entries} {label})")

    print()
    _print_watch_log_tail()
    _print_scheduler_errors()
    print()
    print(f"Scheduled task : {_scheduled_task_status()}")
    return 0


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Monitor a university webmail inbox.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print unseen emails without changing the database or showing notifications.",
    )
    parser.add_argument(
        "--silent-empty",
        action="store_true",
        help="Suppress console output when no unseen emails are found.",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Show local scheduler, database, digest and log health without connecting to IMAP.",
    )
    parser.add_argument(
        "--recent",
        nargs="?",
        const=10,
        type=_positive_int,
        metavar="N",
        help="Show the N most recently tracked emails (default 10) without connecting to IMAP.",
    )
    return parser.parse_args(argv)


def _filter_unseen(
    emails: Sequence[FetchedEmail],
    db_path: str,
    *,
    read_only: bool,
) -> list[FetchedEmail]:
    if read_only and not Path(db_path).exists():
        return list(emails)

    with StateDB(db_path, read_only=read_only) as database:
        return [email for email in emails if not database.is_seen(email.message_id)]


def _print_email(email: FetchedEmail, priority: str, matched_tags: Sequence[str]) -> None:
    print(f"Priority: {priority}")
    print(f"Matched rule tags: {', '.join(matched_tags) or '(none)'}")
    print(f"From: {email.sender}")
    print(f"Subject: {email.subject}")
    if email.attachments:
        attachments = ", ".join(_shorten(name, 60) for name in email.attachments)
        print(f"Attachments: {attachments}")
    else:
        print("Attachments: none")
    print(f"Date: {email.date_str}")
    print(f"Snippet: {email.snippet[:250]}")
    print()


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)

    # Offline inspection commands must not touch IMAP, notifications, or even
    # create logs/ and the database when they do not exist yet.
    if args.status:
        return _run_status()
    if args.recent is not None:
        return _run_recent(args.recent)

    logger = _configure_logging()

    try:
        if is_frozen():
            ensure_default_config()
        config = Config.from_env()
        rule_engine = RuleEngine()
        fetched_emails = fetch_recent_emails(
            config.imap_host,
            config.imap_port,
            config.username,
            config.password,
            config.lookback_days,
        )

        if args.dry_run:
            new_emails = _filter_unseen(
                fetched_emails,
                config.db_path,
                read_only=True,
            )
            if not new_emails:
                logger.debug("No unseen emails found.")
                if not args.silent_empty:
                    print("No unseen emails found.")
                return 0

            logger.debug("Dry run found %d unseen email(s).", len(new_emails))
            for email in new_emails:
                match = rule_engine.evaluate(email)
                _print_email(email, match.priority, match.matched_tags)
            return 0

        with StateDB(config.db_path) as database:
            new_emails = [
                email
                for email in fetched_emails
                if not database.is_seen(email.message_id)
            ]
            if new_emails:
                classified_emails = [
                    (email, rule_engine.evaluate(email)) for email in new_emails
                ]
                digest_path = notify_new_emails(
                    classified_emails,
                    _digest_directory(),
                    webmail_url=config.webmail_url,
                )
                if digest_path is None:
                    raise RuntimeError(
                        "Notifier did not create a digest for new emails."
                    )

                for email in new_emails:
                    database.mark_seen(
                        email.message_id,
                        email.subject,
                        email.sender,
                        email.date_str,
                    )
            else:
                logger.debug("No unseen emails found.")
                if not args.silent_empty:
                    print("No unseen emails found.")

            # Prune even on runs with no new mail so stale history disappears
            # from laptops that go weeks without messages.
            pruned_records = database.prune_old_records(config.retention_days)

        pruned_digests = prune_old_digests(config.retention_days, _digest_directory())
        if pruned_records or pruned_digests:
            logger.info(
                "Retention pruning removed %d record(s) and %d digest file(s) "
                "older than %d days.",
                pruned_records,
                len(pruned_digests),
                config.retention_days,
            )

        if new_emails:
            logger.info(
                "Processed %d new email(s); digest saved to %s.",
                len(new_emails),
                digest_path,
            )
        return 0
    except (ValueError, EmailFetchError, sqlite3.Error, OSError) as exc:
        logger.error("%s", exc, exc_info=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
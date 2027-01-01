import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.paths import get_db_path


class StateDB:
    def __init__(self, db_path: str | Path | None = None, *, read_only: bool = False) -> None:
        if db_path is None:
            db_path = str(get_db_path())
        self._read_only = read_only
        if read_only:
            uri = f"{Path(db_path).resolve().as_uri()}?mode=ro"
            self._connection = sqlite3.connect(uri, uri=True)
        else:
            self._connection = sqlite3.connect(db_path)
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_emails (
                    message_id TEXT PRIMARY KEY,
                    subject TEXT,
                    sender TEXT,
                    received_date TEXT,
                    notified_at TEXT,
                    reviewed INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            self._ensure_reviewed_column()
            self._connection.commit()

    def __enter__(self) -> "StateDB":
        return self

    def __exit__(
        self,
        exc_type: object,
        _exc_value: object,
        _traceback: object,
    ) -> None:
        del _exc_value, _traceback
        try:
            if not self._read_only:
                if exc_type is None:
                    self._connection.commit()
                else:
                    self._connection.rollback()
        finally:
            self._connection.close()

    def is_seen(self, message_id: str) -> bool:
        row = self._connection.execute(
            "SELECT 1 FROM seen_emails WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        return row is not None

    def _existing_columns(self) -> set[str]:
        rows = self._connection.execute("PRAGMA table_info(seen_emails)").fetchall()
        return {row[1] for row in rows}

    def _ensure_reviewed_column(self) -> None:
        """Add reviewed column for older local DBs (safe, local-only migration)."""
        columns = self._existing_columns()
        if not columns or "reviewed" in columns:
            return
        self._connection.execute(
            "ALTER TABLE seen_emails ADD COLUMN reviewed INTEGER NOT NULL DEFAULT 0"
        )

    def get_recent(self, limit: int = 10) -> list[dict]:
        """Return the most recently recorded emails, newest first."""
        if limit <= 0:
            return []

        columns = self._existing_columns()
        if not columns:
            return []

        select_columns = [
            name
            for name in ("message_id", "subject", "sender", "received_date", "notified_at")
            if name in columns
        ]
        if "priority" in columns:
            select_columns.append("priority")
        if "reviewed" in columns:
            select_columns.append("reviewed")
        if not select_columns:
            return []

        order_terms = []
        if "notified_at" in columns:
            order_terms.append("notified_at DESC")
        order_terms.append("rowid DESC")

        rows = self._connection.execute(
            f"SELECT {', '.join(select_columns)} FROM seen_emails "
            f"ORDER BY {', '.join(order_terms)} LIMIT ?",
            (limit,),
        ).fetchall()

        records: list[dict] = []
        for row in rows:
            record = dict(zip(select_columns, row))
            # Older databases may be missing newer columns; callers can still rely
            # on the keys being present.
            for name in ("message_id", "subject", "sender", "received_date", "notified_at", "priority"):
                record.setdefault(name, None)
            record["reviewed"] = int(record.get("reviewed") or 0)
            records.append(record)
        return records

    def get_stats(self) -> dict:
        """Return counts used by the offline status command."""
        stats: dict = {
            "total": 0,
            "last_24h": 0,
            "last_7d": 0,
            "latest_notified_at": None,
        }
        columns = self._existing_columns()
        if not columns:
            return stats

        stats["total"] = int(
            self._connection.execute("SELECT COUNT(*) FROM seen_emails").fetchone()[0]
        )
        # Timestamps are stored as ISO-8601 UTC strings, so lexical comparison
        # is also chronological comparison.
        if "notified_at" not in columns:
            return stats

        now = datetime.now(timezone.utc)
        cutoff_24h = (now - timedelta(hours=24)).isoformat()
        cutoff_7d = (now - timedelta(days=7)).isoformat()

        stats["last_24h"] = int(
            self._connection.execute(
                "SELECT COUNT(*) FROM seen_emails WHERE notified_at >= ?",
                (cutoff_24h,),
            ).fetchone()[0]
        )
        stats["last_7d"] = int(
            self._connection.execute(
                "SELECT COUNT(*) FROM seen_emails WHERE notified_at >= ?",
                (cutoff_7d,),
            ).fetchone()[0]
        )
        stats["latest_notified_at"] = self._connection.execute(
            "SELECT MAX(notified_at) FROM seen_emails"
        ).fetchone()[0]
        return stats

    def prune_old_records(self, retention_days: int = 30) -> int:
        """Delete tracked emails older than retention_days.

        Returns the number of deleted rows. A non-positive retention disables
        pruning so a misconfigured RETENTION_DAYS cannot wipe the history.
        """
        if self._read_only:
            raise sqlite3.ProgrammingError(
                "Cannot prune records in read-only mode."
            )
        if retention_days <= 0:
            return 0

        columns = self._existing_columns()
        if "notified_at" not in columns:
            return 0

        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=retention_days)
        ).isoformat()
        cursor = self._connection.execute(
            "DELETE FROM seen_emails "
            "WHERE notified_at IS NOT NULL AND notified_at < ?",
            (cutoff,),
        )
        self._connection.commit()
        return max(cursor.rowcount, 0)

    def mark_seen(
        self,
        message_id: str,
        subject: str,
        sender: str,
        received_date: str,
    ) -> None:
        if self._read_only:
            raise sqlite3.ProgrammingError("Cannot mark emails seen in read-only mode.")

        self._ensure_reviewed_column()
        notified_at = datetime.now(timezone.utc).isoformat()
        self._connection.execute(
            """
            INSERT OR IGNORE INTO seen_emails (
                message_id, subject, sender, received_date, notified_at, reviewed
            ) VALUES (?, ?, ?, ?, ?, 0)
            """,
            (message_id, subject, sender, received_date, notified_at),
        )
        self._connection.commit()

    def mark_reviewed(self, message_id: str, reviewed: bool = True) -> None:
        """Set local reviewed status for a tracked email (no IMAP side effects)."""
        if self._read_only:
            raise sqlite3.ProgrammingError("Cannot update reviewed status in read-only mode.")
        self._ensure_reviewed_column()
        self._connection.execute(
            "UPDATE seen_emails SET reviewed = ? WHERE message_id = ?",
            (1 if reviewed else 0, message_id),
        )
        self._connection.commit()

    def is_reviewed(self, message_id: str) -> bool:
        columns = self._existing_columns()
        if "reviewed" not in columns:
            return False
        row = self._connection.execute(
            "SELECT reviewed FROM seen_emails WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        if row is None:
            return False
        return bool(int(row[0] or 0))
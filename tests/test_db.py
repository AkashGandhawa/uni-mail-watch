import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.db import StateDB


def _utc(hours_ago: float = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()


def _create_db(path, rows=(), *, with_priority: bool = False) -> None:
    connection = sqlite3.connect(path)
    priority_column = ", priority TEXT" if with_priority else ""
    connection.execute(
        "CREATE TABLE seen_emails ("
        "message_id TEXT PRIMARY KEY, "
        "subject TEXT, "
        "sender TEXT, "
        "received_date TEXT, "
        "notified_at TEXT"
        f"{priority_column})"
    )
    for index, row in enumerate(rows):
        columns = ["message_id", "subject", "sender", "received_date", "notified_at"]
        values = [
            f"id-{index}",
            row["subject"],
            row.get("sender", "sender@example.edu"),
            "Mon, 1 Dec 2026 10:00:00 +0530",
            row["notified_at"],
        ]
        if with_priority:
            columns.append("priority")
            values.append(row.get("priority"))
        placeholders = ", ".join("?" for _ in columns)
        connection.execute(
            f"INSERT INTO seen_emails ({', '.join(columns)}) VALUES ({placeholders})",
            values,
        )
    connection.commit()
    connection.close()


def test_get_recent_returns_newest_first_with_expected_fields(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    _create_db(
        db_path,
        [
            {"subject": "Oldest", "notified_at": _utc(30)},
            {"subject": "Newest", "notified_at": _utc(1)},
            {"subject": "Middle", "notified_at": _utc(5)},
        ],
    )

    with StateDB(str(db_path), read_only=True) as database:
        records = database.get_recent()

    assert [record["subject"] for record in records] == ["Newest", "Middle", "Oldest"]
    assert set(records[0]) >= {
        "subject",
        "sender",
        "received_date",
        "notified_at",
        "priority",
    }
    # Legacy databases have no priority column; the key must still exist.
    assert records[0]["priority"] is None
    assert records[0]["sender"] == "sender@example.edu"


def test_get_recent_respects_limit(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    _create_db(
        db_path,
        [
            {"subject": f"Mail {index}", "notified_at": _utc(index)}
            for index in range(5)
        ],
    )

    with StateDB(str(db_path), read_only=True) as database:
        assert [record["subject"] for record in database.get_recent(2)] == [
            "Mail 0",
            "Mail 1",
        ]
        assert database.get_recent(0) == []


def test_get_recent_includes_priority_when_column_exists(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    _create_db(
        db_path,
        [
            {
                "subject": "Exam moved",
                "notified_at": _utc(1),
                "priority": "URGENT",
            },
            {
                "subject": "Club meeting",
                "notified_at": _utc(2),
                "priority": None,
            },
        ],
        with_priority=True,
    )

    with StateDB(str(db_path), read_only=True) as database:
        records = database.get_recent()

    assert [record["priority"] for record in records] == ["URGENT", None]


def test_get_recent_empty_database_returns_empty_list(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    _create_db(db_path)

    with StateDB(str(db_path), read_only=True) as database:
        assert database.get_recent() == []


def test_get_recent_without_table_returns_empty_list(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    connection = sqlite3.connect(db_path)
    connection.execute("CREATE TABLE unrelated (id INTEGER)")
    connection.commit()
    connection.close()

    with StateDB(str(db_path), read_only=True) as database:
        assert database.get_recent() == []
        assert database.get_stats()["total"] == 0


def test_get_stats_counts_totals_and_time_windows(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    _create_db(
        db_path,
        [
            {"subject": "Fresh", "notified_at": _utc(1)},
            {"subject": "This week", "notified_at": _utc(24 * 3)},
            {"subject": "Old", "notified_at": _utc(24 * 10)},
        ],
    )

    with StateDB(str(db_path), read_only=True) as database:
        stats = database.get_stats()

    assert stats["total"] == 3
    assert stats["last_24h"] == 1
    assert stats["last_7d"] == 2
    assert stats["latest_notified_at"] is not None
    assert datetime.fromisoformat(stats["latest_notified_at"]) == pytest.approx(
        datetime.fromisoformat(_utc(1)),
        abs=timedelta(minutes=1),
    )


def test_get_stats_empty_database(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    _create_db(db_path)

    with StateDB(str(db_path), read_only=True) as database:
        stats = database.get_stats()

    assert stats == {
        "total": 0,
        "last_24h": 0,
        "last_7d": 0,
        "latest_notified_at": None,
    }


def test_get_stats_without_timestamp_column(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    connection = sqlite3.connect(db_path)
    connection.execute(
        "CREATE TABLE seen_emails (message_id TEXT PRIMARY KEY)"
    )
    connection.execute("INSERT INTO seen_emails VALUES ('id-1')")
    connection.commit()
    connection.close()

    with StateDB(str(db_path), read_only=True) as database:
        records = database.get_recent()
        assert len(records) == 1
        assert records[0]["message_id"] == "id-1"
        assert records[0]["subject"] is None
        assert records[0]["reviewed"] == 0
        assert database.get_stats() == {
            "total": 1,
            "last_24h": 0,
            "last_7d": 0,
            "latest_notified_at": None,
        }


def test_mark_seen_round_trips_into_get_recent(tmp_path) -> None:
    db_path = str(tmp_path / "state.db")
    with StateDB(db_path) as database:
        database.mark_seen(
            "message-1",
            "Exam timetable",
            "CSE Lecturer <lecturer@dept.university.edu>",
            "Mon, 1 Dec 2026 10:00:00 +0530",
        )

    with StateDB(db_path, read_only=True) as database:
        records = database.get_recent()

    assert len(records) == 1
    assert records[0]["message_id"] == "message-1"
    assert records[0]["subject"] == "Exam timetable"
    assert records[0]["sender"] == "CSE Lecturer <lecturer@dept.university.edu>"
    assert records[0]["priority"] is None
    assert records[0]["reviewed"] == 0
    assert records[0]["notified_at"]


def test_prune_old_records_deletes_only_expired_rows(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    _create_db(
        db_path,
        [
            {"subject": "Expired", "notified_at": _utc(24 * 40)},
            {"subject": "Recent", "notified_at": _utc(24 * 2)},
            {"subject": "Almost expired", "notified_at": _utc(24 * 30 - 1)},
        ],
    )

    with StateDB(str(db_path)) as database:
        removed = database.prune_old_records(30)
        remaining = [record["subject"] for record in database.get_recent()]

    assert removed == 1
    assert remaining == ["Recent", "Almost expired"]


def test_prune_old_records_non_positive_retention_is_noop(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    _create_db(
        db_path,
        [{"subject": "Ancient", "notified_at": _utc(24 * 500)}],
    )

    with StateDB(str(db_path)) as database:
        assert database.prune_old_records(0) == 0
        assert database.prune_old_records(-5) == 0
        assert len(database.get_recent()) == 1


def test_prune_old_records_keeps_rows_without_timestamp(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    _create_db(db_path)
    connection = sqlite3.connect(db_path)
    connection.execute(
        "INSERT INTO seen_emails VALUES (?, ?, ?, ?, ?)",
        ("legacy", "Legacy mail", "sender@example.edu", "date", None),
    )
    connection.commit()
    connection.close()

    with StateDB(str(db_path)) as database:
        assert database.prune_old_records(30) == 0
        assert len(database.get_recent()) == 1


def test_prune_old_records_without_table_returns_zero(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    connection = sqlite3.connect(db_path)
    connection.execute("CREATE TABLE unrelated (id INTEGER)")
    connection.commit()
    connection.close()

    with StateDB(str(db_path)) as database:
        assert database.prune_old_records(30) == 0


def test_prune_old_records_rejects_read_only_mode(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    _create_db(db_path)

    with StateDB(str(db_path), read_only=True) as database:
        with pytest.raises(sqlite3.ProgrammingError):
            database.prune_old_records(30)


def test_new_rows_default_to_unreviewed(tmp_path) -> None:
    db_path = str(tmp_path / "state.db")
    with StateDB(db_path) as database:
        database.mark_seen("m1", "Subject 1", "a@example.edu", "date")
        database.mark_seen("m2", "Subject 2", "b@example.edu", "date")

    with StateDB(db_path, read_only=True) as database:
        records = {row["message_id"]: row for row in database.get_recent(10)}
        assert records["m1"]["reviewed"] == 0
        assert records["m2"]["reviewed"] == 0
        assert database.is_reviewed("m1") is False


def test_mark_reviewed_toggles_status_locally(tmp_path) -> None:
    db_path = str(tmp_path / "state.db")
    with StateDB(db_path) as database:
        database.mark_seen("m1", "Subject 1", "a@example.edu", "date")
        database.mark_reviewed("m1", True)

    with StateDB(db_path, read_only=True) as database:
        assert database.is_reviewed("m1") is True
        row = database.get_recent(1)[0]
        assert row["message_id"] == "m1"
        assert row["reviewed"] == 1

    with StateDB(db_path) as database:
        database.mark_reviewed("m1", False)

    with StateDB(db_path, read_only=True) as database:
        assert database.is_reviewed("m1") is False
        assert database.get_recent(1)[0]["reviewed"] == 0


def test_legacy_db_without_reviewed_column_is_migrated_safely(tmp_path) -> None:
    db_path = tmp_path / "state.db"
    # Simulate an older local DB schema (no reviewed column).
    connection = sqlite3.connect(db_path)
    connection.execute(
        "CREATE TABLE seen_emails ("
        "message_id TEXT PRIMARY KEY, "
        "subject TEXT, "
        "sender TEXT, "
        "received_date TEXT, "
        "notified_at TEXT)"
    )
    connection.execute(
        "INSERT INTO seen_emails VALUES (?, ?, ?, ?, ?)",
        ("legacy-1", "Old subject", "old@example.edu", "old-date", _utc(2)),
    )
    connection.commit()
    connection.close()

    with StateDB(str(db_path)) as database:
        records = database.get_recent()
        assert len(records) == 1
        assert records[0]["message_id"] == "legacy-1"
        assert records[0]["subject"] == "Old subject"
        assert records[0]["reviewed"] == 0
        database.mark_reviewed("legacy-1", True)

    # Migration must not lose existing rows and must persist reviewed status.
    with StateDB(str(db_path), read_only=True) as database:
        records = database.get_recent()
        assert len(records) == 1
        assert records[0]["message_id"] == "legacy-1"
        assert records[0]["reviewed"] == 1

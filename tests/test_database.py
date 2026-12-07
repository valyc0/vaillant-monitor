import sqlite3
from datetime import datetime, timedelta

from app.database import Database
from app.timeutil import UTC


def make_db(tmp_path) -> Database:
    db = Database(str(tmp_path / "test.db"))
    db.init()
    return db


def test_transitions_and_summary(tmp_path):
    db = make_db(tmp_path)
    start = datetime(2026, 1, 15, 6, 0, tzinfo=UTC)

    assert db.update_state(True, start) == "initial_on"
    assert db.update_state(True, start + timedelta(seconds=300)) == "unchanged"
    assert db.update_state(False, start + timedelta(seconds=600)) == "stopped"

    events = db.get_events()
    assert len(events) == 1
    assert events[0]["duration_seconds"] == 600
    assert events[0]["ended_at"] is not None

    summary = db.summary(
        start, start + timedelta(days=1), start + timedelta(hours=12)
    )
    assert summary == {"starts": 1, "seconds": 600, "average_seconds": 600}


def test_open_event_counts_elapsed_time(tmp_path):
    db = make_db(tmp_path)
    start = datetime(2026, 2, 1, 8, 0, tzinfo=UTC)
    db.update_state(True, start)

    summary = db.summary(
        start,
        start + timedelta(days=1),
        start + timedelta(minutes=30),
    )
    assert summary["starts"] == 1
    assert summary["seconds"] == 1800
    assert summary["average_seconds"] == 1800


def test_off_without_open_event_is_unchanged_history(tmp_path):
    db = make_db(tmp_path)
    start = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)

    assert db.update_state(False, start) == "initial_off"
    assert db.update_state(False, start + timedelta(seconds=300)) == "unchanged"
    assert db.update_state(True, start + timedelta(seconds=600)) == "started"
    assert db.get_events()[0]["ended_at"] is None


def test_reconcile_closes_event_when_state_is_off(tmp_path):
    db = make_db(tmp_path)
    start = datetime(2026, 4, 1, 10, 0, tzinfo=UTC)
    db.update_state(True, start)

    with db.connect() as conn:
        conn.execute(
            "UPDATE state SET burner_on = 0, checked_at = ? WHERE id = 1",
            (start.replace(minute=30).isoformat(),),
        )

    db.reconcile()

    event = db.get_events()[0]
    assert event["duration_seconds"] == 1800
    assert event["ended_at"] is not None


def test_reconcile_recreates_missing_open_event(tmp_path):
    db = make_db(tmp_path)
    start = datetime(2026, 5, 1, 7, 0, tzinfo=UTC)
    db.update_state(True, start)

    with db.connect() as conn:
        conn.execute("DELETE FROM events")

    db.reconcile()

    events = db.get_events()
    assert len(events) == 1
    assert events[0]["ended_at"] is None

def test_record_samples(tmp_path):
    db = make_db(tmp_path)
    start = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    db.record_sample(
        False,
        start,
        "derived",
        ["circuits[0].circuit_state"],
        {
            "outdoor_temperature": 9.5,
            "indoor_temperature": 20.1,
            "indoor_humidity": 47.0,
            "indoor_zone": "Soggiorno",
        },
    )
    db.record_sample(True, start + timedelta(minutes=5), "explicit", ["burner_state"])

    samples = db.get_samples()
    assert db.count_samples() == 2
    assert samples[0]["burner_on"] == 1
    assert samples[0]["strategy"] == "explicit"
    assert samples[1]["source"] == "circuits[0].circuit_state"
    assert samples[1]["outdoor_temperature"] == 9.5
    assert samples[1]["indoor_temperature"] == 20.1
    assert samples[1]["indoor_humidity"] == 47.0
    assert samples[1]["indoor_zone"] == "Soggiorno"

def test_record_and_read_snapshots(tmp_path):
    db = make_db(tmp_path)
    start = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
    payload = {
        "system": {"id": "system-1", "zones": [{"name": "Casa"}]},
        "temperatures": {"indoor": 20.5, "outdoor": 8.0},
        "generated_at": start,
        "repeated": "x" * 5000,
    }

    db.record_snapshot(start, "system-1", True, "derived", payload)
    db.record_snapshot(
        start + timedelta(minutes=5), "system-1", False, "derived", payload
    )

    assert db.count_snapshots() == 2
    latest = db.get_latest_snapshot()
    assert latest["captured_at"] == "2026-07-01T12:05:00+00:00"
    assert latest["system_id"] == "system-1"
    assert latest["burner_on"] is False
    assert latest["strategy"] == "derived"
    assert latest["payload"]["temperatures"]["indoor"] == 20.5
    assert latest["payload"]["generated_at"] == "2026-07-01 12:00:00+00:00"

    snapshots = db.get_snapshots()
    assert snapshots[0]["captured_at"] == "2026-07-01T12:05:00+00:00"
    assert snapshots[1]["captured_at"] == "2026-07-01T12:00:00+00:00"

    with db.connect() as conn:
        stored_size = conn.execute(
            "SELECT LENGTH(payload) FROM snapshots LIMIT 1"
        ).fetchone()[0]
    assert stored_size < 5000


def test_prune_snapshots_removes_rows_older_than_retention(tmp_path):
    db = make_db(tmp_path)
    now = datetime(2026, 9, 30, 12, 0, tzinfo=UTC)

    db.record_snapshot(
        now - timedelta(days=40), "system-1", True, "derived", {"tag": "old"}
    )
    db.record_snapshot(
        now - timedelta(days=2), "system-1", False, "derived", {"tag": "new"}
    )

    assert db.prune_snapshots(0, now) == 0
    assert db.count_snapshots() == 2

    assert db.prune_snapshots(30, now) == 1
    assert db.count_snapshots() == 1
    assert db.get_snapshots()[0]["payload"]["tag"] == "new"


def test_metadata_roundtrip(tmp_path):
    db = make_db(tmp_path)

    assert db.get_metadata("quota_resume_at") is None
    db.set_metadata("quota_resume_at", "2026-12-03T22:00:00+00:00")
    assert db.get_metadata("quota_resume_at") == "2026-12-03T22:00:00+00:00"
    db.set_metadata("quota_resume_at", "2026-12-03T23:00:00+00:00")
    assert db.get_metadata("quota_resume_at") == "2026-12-03T23:00:00+00:00"
    db.clear_metadata("quota_resume_at")
    assert db.get_metadata("quota_resume_at") is None


def test_database_backup_is_valid_and_prunes_old_copies(tmp_path):
    db = make_db(tmp_path)
    start = datetime(2026, 8, 1, 10, 0, tzinfo=UTC)
    db.update_state(True, start)

    backup_dir = tmp_path / "backups"
    old_backup = backup_dir / "vaillant-20000101-000000.db"
    backup_dir.mkdir()
    old_backup.write_bytes(b"old")

    backup = db.backup(str(backup_dir), keep=1)

    assert backup.exists()
    assert backup.parent == backup_dir
    assert backup.stat().st_mode & 0o777 == 0o600
    assert not old_backup.exists()
    assert sorted(path.name for path in backup_dir.iterdir()) == [backup.name]

    with sqlite3.connect(backup) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1


def test_samples_table_migration(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sampled_at TEXT NOT NULL,
            burner_on INTEGER NOT NULL,
            strategy TEXT,
            source TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO samples(sampled_at, burner_on) VALUES (?, ?)",
        ("2026-01-01T00:00:00+00:00", 0),
    )
    conn.commit()
    conn.close()

    db = Database(str(path))
    db.init()
    db.record_sample(
        True,
        datetime(2026, 1, 2, tzinfo=UTC),
        "explicit",
        [],
        {"outdoor_temperature": 3.0},
    )

    samples = db.get_samples()
    assert len(samples) == 2
    assert samples[1]["outdoor_temperature"] is None
    assert samples[0]["outdoor_temperature"] == 3.0


def test_samples_filtered_and_paginated(tmp_path):
    db = make_db(tmp_path)
    start = datetime(2026, 12, 6, 0, 0, tzinfo=UTC)
    for hours in (-1, 1, 2, 3, 25):
        db.record_sample(False, start + timedelta(hours=hours), "derived", [])

    end = start + timedelta(days=1)
    assert db.count_samples(start, end) == 3
    first = db.get_samples(2, 0, start, end)
    second = db.get_samples(2, 2, start, end)
    assert [row["sampled_at"][11:13] for row in first + second] == [
        "03",
        "02",
        "01",
    ]


def test_events_filtered_and_paginated(tmp_path):
    db = make_db(tmp_path)
    start = datetime(2026, 12, 6, 0, 0, tzinfo=UTC)
    # Prima del periodo, a cavallo della mezzanotte, dentro, dopo.
    for minutes in (-120, -5, 60, 1500):
        db.update_state(True, start + timedelta(minutes=minutes))
        db.update_state(False, start + timedelta(minutes=minutes + 10))

    end = start + timedelta(days=1)
    assert db.count_events() == 4
    assert db.count_events(start, end) == 2
    assert db.get_events(1, 0, start, end)[0]["started_at"][11:16] == "01:00"
    assert db.get_events(1, 1, start, end)[0]["started_at"][11:16] == "23:55"

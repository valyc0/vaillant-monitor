from __future__ import annotations

import gzip
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator

from app.timeutil import UTC, from_iso, to_iso


class Database:
    """SQLite persistence for burner ON/OFF transitions."""

    def __init__(self, path: str) -> None:
        self.path = path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init(self) -> None:
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    ended_at TEXT,
                    duration_seconds INTEGER
                )
                """
            )
            db.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_events_started_at
                ON events(started_at)
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS state (
                    id INTEGER PRIMARY KEY CHECK(id = 1),
                    burner_on INTEGER NOT NULL,
                    checked_at TEXT NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sampled_at TEXT NOT NULL,
                    burner_on INTEGER NOT NULL,
                    strategy TEXT,
                    source TEXT
                )
                """
            )
            db.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_samples_sampled_at
                ON samples(sampled_at)
                """
            )
            self._migrate_samples(db)
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    captured_at TEXT NOT NULL,
                    system_id TEXT,
                    burner_on INTEGER NOT NULL,
                    strategy TEXT,
                    payload BLOB NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_snapshots_captured_at
                ON snapshots(captured_at)
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
                """
            )

    def backup(self, backup_dir: str, keep: int = 30) -> Path:
        target_dir = Path(backup_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        destination = target_dir / f"vaillant-{stamp}.db"
        temporary = destination.with_suffix(".db.tmp")
        self._remove_backup_files(temporary)

        try:
            source = sqlite3.connect(self.path, timeout=30)
            target = sqlite3.connect(temporary)
            try:
                source.backup(target)
                target.execute("PRAGMA journal_mode = DELETE")
            finally:
                target.close()
                source.close()

            check = sqlite3.connect(temporary)
            try:
                result = check.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                check.close()
            if result != "ok":
                raise RuntimeError(f"Integrity check fallito: {result}")

            os.chmod(temporary, 0o600)
            os.replace(temporary, destination)
        except Exception:
            self._remove_backup_files(temporary)
            raise

        self._prune_backups(target_dir, keep)
        return destination

    @staticmethod
    def _remove_backup_files(path: Path) -> None:
        path.unlink(missing_ok=True)
        Path(f"{path}-wal").unlink(missing_ok=True)
        Path(f"{path}-shm").unlink(missing_ok=True)

    @staticmethod
    def _prune_backups(backup_dir: Path, keep: int) -> None:
        if keep <= 0:
            return
        backups = sorted(
            backup_dir.glob("vaillant-*.db"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        for stale in backups[keep:]:
            stale.unlink(missing_ok=True)

    @staticmethod
    def _migrate_samples(db: sqlite3.Connection) -> None:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(samples)")}
        additions = {
            "outdoor_temperature": "REAL",
            "indoor_temperature": "REAL",
            "indoor_humidity": "REAL",
            "indoor_zone": "TEXT",
        }
        for name, column_type in additions.items():
            if name not in columns:
                db.execute(
                    f"ALTER TABLE samples ADD COLUMN {name} {column_type}"
                )

    def record_sample(
        self,
        on: bool,
        timestamp: datetime,
        strategy: str | None,
        source: list[str] | None,
        climate: dict | None = None,
    ) -> None:
        climate = climate or {}
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO samples(
                    sampled_at, burner_on, strategy, source,
                    outdoor_temperature, indoor_temperature,
                    indoor_humidity, indoor_zone
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    to_iso(timestamp),
                    int(on),
                    strategy,
                    ", ".join(source or []),
                    climate.get("outdoor_temperature"),
                    climate.get("indoor_temperature"),
                    climate.get("indoor_humidity"),
                    climate.get("indoor_zone"),
                ),
            )

    @staticmethod
    def _samples_filter(
        start: datetime | None, end: datetime | None
    ) -> tuple[str, tuple]:
        if start is None or end is None:
            return "", ()
        return (
            "WHERE sampled_at >= ? AND sampled_at <= ?",
            (to_iso(start), to_iso(end)),
        )

    def get_samples(
        self,
        limit: int = 200,
        offset: int = 0,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[dict]:
        where, params = self._samples_filter(start, end)
        with self.connect() as db:
            rows = db.execute(
                f"""
                SELECT * FROM samples
                {where}
                ORDER BY sampled_at DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                (*params, limit, offset),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_samples_between(self, start: datetime, end: datetime) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                """
                SELECT sampled_at, burner_on, indoor_temperature, outdoor_temperature
                FROM samples
                WHERE sampled_at >= ? AND sampled_at <= ?
                ORDER BY sampled_at ASC
                """,
                (to_iso(start), to_iso(end)),
            ).fetchall()
            return [dict(row) for row in rows]

    def count_samples(
        self, start: datetime | None = None, end: datetime | None = None
    ) -> int:
        where, params = self._samples_filter(start, end)
        with self.connect() as db:
            row = db.execute(
                f"SELECT COUNT(*) AS count FROM samples {where}", params
            ).fetchone()
            return int(row["count"])

    def record_snapshot(
        self,
        timestamp: datetime,
        system_id: str | None,
        on: bool,
        strategy: str | None,
        payload: dict,
    ) -> None:
        encoded = json.dumps(
            payload, default=str, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        compressed = gzip.compress(encoded, compresslevel=9)
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO snapshots(
                    captured_at, system_id, burner_on, strategy, payload
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (to_iso(timestamp), system_id, int(on), strategy, compressed),
            )

    @staticmethod
    def _snapshot_dict(row: sqlite3.Row) -> dict:
        payload = json.loads(
            gzip.decompress(row["payload"]).decode("utf-8")
        )
        return {
            "id": row["id"],
            "captured_at": row["captured_at"],
            "system_id": row["system_id"],
            "burner_on": bool(row["burner_on"]),
            "strategy": row["strategy"],
            "payload": payload,
        }

    def get_snapshots(self, limit: int = 20) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                """
                SELECT * FROM snapshots
                ORDER BY captured_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [self._snapshot_dict(row) for row in rows]

    def get_latest_snapshot(self) -> dict | None:
        snapshots = self.get_snapshots(1)
        return snapshots[0] if snapshots else None

    def count_snapshots(self) -> int:
        with self.connect() as db:
            row = db.execute("SELECT COUNT(*) AS count FROM snapshots").fetchone()
            return int(row["count"])

    def prune_snapshots(
        self, keep_days: int, now: datetime | None = None
    ) -> int:
        """Delete snapshots older than ``keep_days`` and reclaim disk space.

        Returns the number of deleted rows. With ``keep_days`` <= 0 nothing is
        removed and the retention is considered disabled.
        """
        if keep_days <= 0:
            return 0

        cutoff = (now or datetime.now(UTC)) - timedelta(days=keep_days)
        with self.connect() as db:
            cursor = db.execute(
                "DELETE FROM snapshots WHERE captured_at < ?",
                (to_iso(cutoff),),
            )
            removed = max(0, cursor.rowcount)
            if removed:
                # VACUUM cannot run inside an open transaction.
                db.commit()
                db.execute("VACUUM")
        return removed

    def get_metadata(self, key: str) -> str | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT value FROM metadata WHERE key = ?", (key,)
            ).fetchone()
            return row["value"] if row else None

    def set_metadata(self, key: str, value: str) -> None:
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO metadata(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def clear_metadata(self, key: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM metadata WHERE key = ?", (key,))

    def get_state(self) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM state WHERE id = 1").fetchone()
            return dict(row) if row else None

    def update_state(self, on: bool, timestamp: datetime) -> str:
        """Apply a sampled burner state and record transitions.

        Returns one of: initial_on, initial_off, started, stopped, unchanged.
        """
        ts = to_iso(timestamp)
        with self.connect() as db:
            previous = db.execute(
                "SELECT burner_on, checked_at FROM state WHERE id = 1"
            ).fetchone()

            if previous is None:
                if on:
                    db.execute(
                        "INSERT INTO events(started_at) VALUES (?)",
                        (ts,),
                    )
                db.execute(
                    "INSERT INTO state(id, burner_on, checked_at) VALUES (1, ?, ?)",
                    (int(on), ts),
                )
                return "initial_on" if on else "initial_off"

            was_on = bool(previous["burner_on"])
            if was_on == on:
                db.execute(
                    "UPDATE state SET checked_at = ? WHERE id = 1",
                    (ts,),
                )
                return "unchanged"

            if on:
                open_event = db.execute(
                    """
                    SELECT id FROM events
                    WHERE ended_at IS NULL
                    ORDER BY started_at DESC LIMIT 1
                    """
                ).fetchone()
                if open_event is None:
                    db.execute(
                        "INSERT INTO events(started_at) VALUES (?)",
                        (ts,),
                    )
                action = "started"
            else:
                open_event = db.execute(
                    """
                    SELECT id, started_at FROM events
                    WHERE ended_at IS NULL
                    ORDER BY started_at DESC LIMIT 1
                    """
                ).fetchone()
                if open_event is not None:
                    self._close_event(db, open_event["id"], open_event["started_at"], ts)
                action = "stopped"

            db.execute(
                "UPDATE state SET burner_on = ?, checked_at = ? WHERE id = 1",
                (int(on), ts),
            )
            return action

    @staticmethod
    def _close_event(
        db: sqlite3.Connection, event_id: int, started_at: str, ended_at: str
    ) -> None:
        start = from_iso(started_at)
        end = from_iso(ended_at)
        duration = max(0, int((end - start).total_seconds()))
        db.execute(
            """
            UPDATE events
            SET ended_at = ?, duration_seconds = ?
            WHERE id = ?
            """,
            (ended_at, duration, event_id),
        )

    def reconcile(self) -> None:
        """Repair the database after an unclean shutdown."""
        state = self.get_state()
        with self.connect() as db:
            open_events = db.execute(
                """
                SELECT id, started_at FROM events
                WHERE ended_at IS NULL
                ORDER BY started_at ASC
                """
            ).fetchall()

            if state is None:
                return

            checked_at = state["checked_at"]
            if not open_events:
                if state["burner_on"]:
                    db.execute(
                        "INSERT INTO events(started_at) VALUES (?)",
                        (checked_at,),
                    )
                return

            latest = open_events[-1]
            for stale in open_events[:-1]:
                self._close_event(db, stale["id"], stale["started_at"], stale["started_at"])

            if not state["burner_on"]:
                self._close_event(
                    db, latest["id"], latest["started_at"], checked_at
                )

    @staticmethod
    def _events_filter(
        start: datetime | None, end: datetime | None
    ) -> tuple[str, tuple]:
        """Match events overlapping the interval, open events included."""
        if start is None or end is None:
            return "", ()
        return (
            "WHERE started_at < ? AND (ended_at IS NULL OR ended_at > ?)",
            (to_iso(end), to_iso(start)),
        )

    def get_events(
        self,
        limit: int = 100,
        offset: int = 0,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[dict]:
        where, params = self._events_filter(start, end)
        with self.connect() as db:
            rows = db.execute(
                f"""
                SELECT * FROM events
                {where}
                ORDER BY started_at DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                (*params, limit, offset),
            ).fetchall()
            return [dict(row) for row in rows]

    def count_events(
        self, start: datetime | None = None, end: datetime | None = None
    ) -> int:
        where, params = self._events_filter(start, end)
        with self.connect() as db:
            row = db.execute(
                f"SELECT COUNT(*) AS count FROM events {where}", params
            ).fetchone()
            return int(row["count"])

    def get_events_between(self, start: datetime, end: datetime) -> list[dict]:
        where, params = self._events_filter(start, end)
        with self.connect() as db:
            rows = db.execute(
                f"SELECT * FROM events {where} ORDER BY started_at ASC",
                params,
            ).fetchall()
            return [dict(row) for row in rows]

    def summary(
        self, start: datetime, end: datetime, now: datetime
    ) -> dict:
        events = self.get_events_between(start, end)
        starts = 0
        seconds = 0

        for event in events:
            event_start = from_iso(event["started_at"])
            if start <= event_start < end:
                starts += 1

            event_end = from_iso(event["ended_at"]) if event["ended_at"] else now
            overlap_start = max(event_start, start)
            overlap_end = min(event_end, end)
            if overlap_end > overlap_start:
                seconds += int((overlap_end - overlap_start).total_seconds())

        return {
            "starts": starts,
            "seconds": seconds,
            "average_seconds": seconds // starts if starts else 0,
        }

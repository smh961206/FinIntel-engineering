from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .models import ProcessIdentity, SegmentRow, utc_now


class StateStore:
    """Small SQLite state store used only to validate POC invariants."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.executescript(
                """
                PRAGMA journal_mode = WAL;
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    channel_id TEXT NOT NULL,
                    capture_started_at TEXT NOT NULL,
                    source_pts_origin REAL,
                    requested_duration_s REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES sessions(id),
                    run_index INTEGER NOT NULL,
                    output_dir TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    ended_at TEXT,
                    status TEXT NOT NULL,
                    reason TEXT,
                    exit_code INTEGER,
                    media_start_pts REAL,
                    media_end_pts REAL,
                    UNIQUE(session_id, run_index)
                );
                CREATE TABLE IF NOT EXISTS processes (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES runs(id),
                    kind TEXT NOT NULL,
                    pid INTEGER NOT NULL,
                    pgid INTEGER NOT NULL,
                    started_epoch REAL NOT NULL,
                    marker TEXT NOT NULL,
                    runtime_epoch TEXT NOT NULL DEFAULT 'host',
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS segments (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES sessions(id),
                    run_id TEXT NOT NULL REFERENCES runs(id),
                    kind TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    path TEXT NOT NULL UNIQUE,
                    relative_start_s REAL NOT NULL,
                    relative_end_s REAL NOT NULL,
                    absolute_start_s REAL NOT NULL,
                    duration_s REAL NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    keyframe_start INTEGER,
                    sample_count INTEGER,
                    sample_rate INTEGER,
                    channels INTEGER,
                    session_start_s REAL,
                    session_end_s REAL,
                    detail_path TEXT
                );
                CREATE TABLE IF NOT EXISTS gaps (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES sessions(id),
                    previous_run_id TEXT NOT NULL REFERENCES runs(id),
                    next_run_id TEXT NOT NULL REFERENCES runs(id),
                    previous_segment_id TEXT REFERENCES segments(id),
                    next_segment_id TEXT REFERENCES segments(id),
                    start_session_s REAL NOT NULL,
                    end_session_s REAL NOT NULL,
                    duration_s REAL NOT NULL,
                    reason TEXT NOT NULL,
                    precision TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    occurred_at TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    session_id TEXT,
                    run_id TEXT,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runs_session ON runs(session_id, run_index);
                CREATE INDEX IF NOT EXISTS idx_segments_session
                    ON segments(session_id, kind, absolute_start_s);
                CREATE INDEX IF NOT EXISTS idx_processes_status ON processes(status, pid);
                """
            )
            process_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(processes)").fetchall()
            }
            if "runtime_epoch" not in process_columns:
                connection.execute(
                    "ALTER TABLE processes ADD COLUMN runtime_epoch TEXT NOT NULL DEFAULT 'host'"
                )

    def create_session(
        self,
        session_id: str,
        channel_id: str,
        capture_started_at: str,
        requested_duration_s: float,
    ) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO sessions(id, channel_id, capture_started_at, requested_duration_s)
                VALUES (?, ?, ?, ?)
                """,
                (session_id, channel_id, capture_started_at, requested_duration_s),
            )

    def get_session(self, session_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
        if row is None:
            raise KeyError(session_id)
        return dict(row)

    def set_session_origin(self, session_id: str, source_pts_origin: float) -> None:
        with self.connect() as connection:
            connection.execute(
                "UPDATE sessions SET source_pts_origin = ? WHERE id = ?",
                (source_pts_origin, session_id),
            )

    def create_run(
        self,
        session_id: str,
        output_dir: Path,
        status: str = "STARTING",
    ) -> dict[str, Any]:
        run_id = str(uuid.uuid4())
        started_at = utc_now()
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT COALESCE(MAX(run_index), -1) + 1 AS next_index "
                "FROM runs WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            assert row is not None
            run_index = int(row["next_index"])
            connection.execute(
                """
                INSERT INTO runs(
                    id, session_id, run_index, output_dir, started_at, status
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (run_id, session_id, run_index, str(output_dir), started_at, status),
            )
        output_dir.mkdir(parents=True, exist_ok=True)
        return {
            "id": run_id,
            "session_id": session_id,
            "run_index": run_index,
            "output_dir": str(output_dir),
            "started_at": started_at,
            "status": status,
        }

    def finish_run(
        self,
        run_id: str,
        status: str,
        reason: str,
        exit_code: int | None,
        media_start_pts: float | None = None,
        media_end_pts: float | None = None,
    ) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE runs SET
                    ended_at = ?,
                    status = ?,
                    reason = ?,
                    exit_code = ?,
                    media_start_pts = COALESCE(?, media_start_pts),
                    media_end_pts = COALESCE(?, media_end_pts)
                WHERE id = ?
                """,
                (
                    utc_now(),
                    status,
                    reason,
                    exit_code,
                    media_start_pts,
                    media_end_pts,
                    run_id,
                ),
            )

    def set_run_status(self, run_id: str, status: str) -> None:
        with self.connect() as connection:
            connection.execute("UPDATE runs SET status = ? WHERE id = ?", (status, run_id))

    def update_run_media_bounds(
        self,
        run_id: str,
        media_start_pts: float,
        media_end_pts: float,
    ) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE runs SET media_start_pts = ?, media_end_pts = ?
                WHERE id = ?
                """,
                (media_start_pts, media_end_pts, run_id),
            )

    def add_process(self, run_id: str, kind: str, identity: ProcessIdentity) -> str:
        process_id = str(uuid.uuid4())
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO processes(
                    id, run_id, kind, pid, pgid, started_epoch, marker,
                    runtime_epoch, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE')
                """,
                (
                    process_id,
                    run_id,
                    kind,
                    identity.pid,
                    identity.pgid,
                    identity.started_epoch,
                    identity.marker,
                    identity.runtime_epoch,
                ),
            )
        return process_id

    def finish_process(self, process_id: str, status: str) -> None:
        with self.connect() as connection:
            connection.execute(
                "UPDATE processes SET status = ? WHERE id = ?",
                (status, process_id),
            )

    def active_processes(self, session_id: str | None = None) -> list[dict[str, Any]]:
        query = """
            SELECT p.*, r.session_id, r.run_index
            FROM processes p
            JOIN runs r ON r.id = p.run_id
            WHERE p.status = 'ACTIVE'
        """
        parameters: tuple[Any, ...] = ()
        if session_id is not None:
            query += " AND r.session_id = ?"
            parameters = (session_id,)
        query += " ORDER BY p.started_epoch"
        with self.connect() as connection:
            return [dict(row) for row in connection.execute(query, parameters).fetchall()]

    def add_event(
        self,
        kind: str,
        payload: dict[str, Any],
        session_id: str | None = None,
        run_id: str | None = None,
    ) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO events(occurred_at, kind, session_id, run_id, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    utc_now(),
                    kind,
                    session_id,
                    run_id,
                    json.dumps(payload, ensure_ascii=False, sort_keys=True),
                ),
            )

    def upsert_segment(
        self,
        session_id: str,
        run_id: str,
        kind: str,
        sequence: int,
        segment: SegmentRow,
    ) -> None:
        with self.connect() as connection:
            existing = connection.execute(
                "SELECT id FROM segments WHERE path = ?",
                (segment.path,),
            ).fetchone()
            segment_id = str(existing["id"]) if existing is not None else str(uuid.uuid4())
            values = (
                segment_id,
                session_id,
                run_id,
                kind,
                sequence,
                segment.path,
                segment.relative_start_s,
                segment.relative_end_s,
                segment.absolute_start_s,
                segment.duration_s,
                segment.size_bytes,
                segment.sha256,
                segment.status,
                int(segment.keyframe_start) if segment.keyframe_start is not None else None,
                segment.sample_count,
                segment.sample_rate,
                segment.channels,
                segment.detail_path,
            )
            connection.execute(
                """
                INSERT INTO segments(
                    id, session_id, run_id, kind, sequence, path,
                    relative_start_s, relative_end_s, absolute_start_s, duration_s,
                    size_bytes, sha256, status, keyframe_start, sample_count,
                    sample_rate, channels, detail_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    relative_start_s = excluded.relative_start_s,
                    relative_end_s = excluded.relative_end_s,
                    absolute_start_s = excluded.absolute_start_s,
                    duration_s = excluded.duration_s,
                    size_bytes = excluded.size_bytes,
                    sha256 = excluded.sha256,
                    status = excluded.status,
                    keyframe_start = excluded.keyframe_start,
                    sample_count = excluded.sample_count,
                    sample_rate = excluded.sample_rate,
                    channels = excluded.channels,
                    detail_path = excluded.detail_path
                """,
                values,
            )

    def update_segment_session_offsets(
        self,
        segment_id: str,
        session_start_s: float,
        session_end_s: float,
    ) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE segments SET session_start_s = ?, session_end_s = ?
                WHERE id = ?
                """,
                (session_start_s, session_end_s, segment_id),
            )

    def clear_gaps(self, session_id: str) -> None:
        with self.connect() as connection:
            connection.execute("DELETE FROM gaps WHERE session_id = ?", (session_id,))

    def add_gap(
        self,
        session_id: str,
        previous_run_id: str,
        next_run_id: str,
        previous_segment_id: str | None,
        next_segment_id: str | None,
        start_session_s: float,
        end_session_s: float,
        reason: str,
        precision: str,
    ) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO gaps(
                    id, session_id, previous_run_id, next_run_id,
                    previous_segment_id, next_segment_id,
                    start_session_s, end_session_s, duration_s,
                    reason, precision, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    session_id,
                    previous_run_id,
                    next_run_id,
                    previous_segment_id,
                    next_segment_id,
                    start_session_s,
                    end_session_s,
                    max(0.0, end_session_s - start_session_s),
                    reason,
                    precision,
                    utc_now(),
                ),
            )

    def list_runs(self, session_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM runs WHERE session_id = ? ORDER BY run_index",
                (session_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_segments(self, session_id: str, kind: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM segments WHERE session_id = ?"
        parameters: list[Any] = [session_id]
        if kind is not None:
            query += " AND kind = ?"
            parameters.append(kind)
        query += " ORDER BY absolute_start_s, sequence"
        with self.connect() as connection:
            rows = connection.execute(query, tuple(parameters)).fetchall()
        return [dict(row) for row in rows]

    def list_gaps(self, session_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM gaps WHERE session_id = ? ORDER BY start_session_s",
                (session_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_events(
        self,
        session_id: str | None = None,
        run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM events WHERE 1 = 1"
        parameters: list[Any] = []
        if session_id is not None:
            query += " AND session_id = ?"
            parameters.append(session_id)
        if run_id is not None:
            query += " AND run_id = ?"
            parameters.append(run_id)
        query += " ORDER BY id"
        with self.connect() as connection:
            rows = connection.execute(query, tuple(parameters)).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json"))
            result.append(item)
        return result

    def snapshot(self) -> dict[str, Any]:
        with self.connect() as connection:
            sessions = [
                dict(row) for row in connection.execute("SELECT * FROM sessions").fetchall()
            ]
            runs = [dict(row) for row in connection.execute("SELECT * FROM runs").fetchall()]
            processes = [
                dict(row) for row in connection.execute("SELECT * FROM processes").fetchall()
            ]
            segments = [
                dict(row) for row in connection.execute("SELECT * FROM segments").fetchall()
            ]
            gaps = [dict(row) for row in connection.execute("SELECT * FROM gaps").fetchall()]
        return {
            "sessions": sessions,
            "runs": runs,
            "processes": processes,
            "segments": segments,
            "gaps": gaps,
        }

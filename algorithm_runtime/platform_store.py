"""Durable metadata store for the canonical Algorithm Platform gateway.

This store is intentionally separate from business databases and from the
algorithm services' own task registries.  It persists gateway routing state,
idempotency, terminal results and artifact metadata.  SQLite is the supported
single-gateway topology; a future multi-gateway deployment must replace this
adapter with a database providing the same atomic idempotency semantics.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading
import uuid
from typing import Any, Iterator, Mapping


TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "CANCELLED"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _json(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _from_json(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class IdempotencyConflict(ValueError):
    """The same consumer/idempotency key was reused for different work."""


class PlatformJobStore:
    """Thread-safe SQLite implementation of durable platform metadata."""

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        configured = path or os.environ.get("PLATFORM_JOB_DB_PATH")
        if configured:
            self.path = Path(configured).expanduser().resolve()
        else:
            self.path = (Path(__file__).resolve().parent.parent / ".runtime" / "platform" / "jobs.sqlite3").resolve()
        self._init_lock = threading.Lock()
        self._initialized = False

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.initialize()
        connection = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        try:
            yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        if self._initialized:
            return
        with self._init_lock:
            if self._initialized:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(str(self.path), timeout=30)
            try:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("PRAGMA synchronous=FULL")
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS platform_jobs (
                        job_id TEXT PRIMARY KEY,
                        kind TEXT NOT NULL CHECK(kind IN ('JOB','BATCH')),
                        algorithm_key TEXT NOT NULL,
                        status TEXT NOT NULL,
                        stage TEXT,
                        progress REAL NOT NULL DEFAULT 0,
                        consumer_id TEXT NOT NULL,
                        request_id TEXT NOT NULL,
                        trace_id TEXT NOT NULL,
                        idempotency_key TEXT NOT NULL,
                        request_fingerprint TEXT NOT NULL,
                        request_json TEXT,
                        external_task_id TEXT,
                        result_json TEXT,
                        error_json TEXT,
                        provenance_json TEXT,
                        cancel_requested INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        started_at TEXT,
                        finished_at TEXT,
                        updated_at TEXT NOT NULL,
                        UNIQUE(consumer_id, algorithm_key, kind, idempotency_key)
                    );
                    CREATE INDEX IF NOT EXISTS idx_platform_jobs_status
                        ON platform_jobs(status, updated_at);
                    CREATE TABLE IF NOT EXISTS platform_artifacts (
                        artifact_id TEXT PRIMARY KEY,
                        job_id TEXT NOT NULL REFERENCES platform_jobs(job_id) ON DELETE CASCADE,
                        metadata_json TEXT NOT NULL,
                        storage_uri TEXT NOT NULL,
                        retention_class TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        expires_at TEXT
                    );
                    CREATE INDEX IF NOT EXISTS idx_platform_artifacts_job
                        ON platform_artifacts(job_id);
                    CREATE TABLE IF NOT EXISTS platform_release_metadata (
                        release_id TEXT PRIMARY KEY,
                        metadata_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    """
                )
                connection.commit()
            finally:
                connection.close()
            self._initialized = True

    def ready(self) -> bool:
        try:
            with self._connect() as connection:
                connection.execute("SELECT 1").fetchone()
            return True
        except (OSError, sqlite3.Error):
            return False

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        value = dict(row)
        value["cancel_requested"] = bool(value.get("cancel_requested"))
        value["request"] = _from_json(value.pop("request_json", None), {})
        value["result"] = _from_json(value.pop("result_json", None), None)
        value["error"] = _from_json(value.pop("error_json", None), None)
        value["provenance"] = _from_json(value.pop("provenance_json", None), {})
        return value

    def create(
        self,
        *,
        kind: str,
        algorithm_key: str,
        consumer_id: str,
        request_id: str,
        trace_id: str,
        idempotency_key: str,
        request_fingerprint: str,
        durable_request: Mapping[str, Any],
        provenance: Mapping[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        kind = kind.upper()
        now = utc_now()
        job_id = str(uuid.uuid4())
        try:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    """INSERT INTO platform_jobs (
                        job_id,kind,algorithm_key,status,stage,progress,consumer_id,
                        request_id,trace_id,idempotency_key,request_fingerprint,
                        request_json,provenance_json,created_at,updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        job_id, kind, algorithm_key, "QUEUED", "VALIDATING", 0,
                        consumer_id, request_id, trace_id, idempotency_key,
                        request_fingerprint, _json(durable_request), _json(provenance),
                        now, now,
                    ),
                )
                connection.commit()
        except sqlite3.IntegrityError:
            with self._connect() as connection:
                row = connection.execute(
                    """SELECT * FROM platform_jobs
                       WHERE consumer_id=? AND algorithm_key=? AND kind=? AND idempotency_key=?""",
                    (consumer_id, algorithm_key, kind, idempotency_key),
                ).fetchone()
            existing = self._row(row)
            if existing is None:
                raise
            if existing["request_fingerprint"] != request_fingerprint:
                raise IdempotencyConflict("idempotency key belongs to a different request")
            return existing, False
        created = self.get(job_id)
        assert created is not None
        return created, True

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM platform_jobs WHERE job_id=?", (str(job_id),)).fetchone()
        return self._row(row)

    def update(self, job_id: str, **changes: Any) -> dict[str, Any] | None:
        allowed = {
            "status", "stage", "progress", "external_task_id", "result_json",
            "error_json", "provenance_json", "cancel_requested", "started_at", "finished_at",
        }
        assignments: list[str] = []
        values: list[Any] = []
        for key, value in changes.items():
            if key not in allowed:
                raise ValueError(f"unsupported platform store field: {key}")
            if key in {"result_json", "error_json", "provenance_json"}:
                value = _json(value)
            if key == "cancel_requested":
                value = int(bool(value))
            assignments.append(f"{key}=?")
            values.append(value)
        if not assignments:
            return self.get(job_id)
        assignments.append("updated_at=?")
        values.append(utc_now())
        values.append(str(job_id))
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                f"UPDATE platform_jobs SET {', '.join(assignments)} WHERE job_id=?",
                values,
            )
            connection.commit()
        return self.get(job_id)

    def request_cancel(self, job_id: str) -> dict[str, Any] | None:
        current = self.get(job_id)
        if current is None or current["status"] in TERMINAL_STATUSES:
            return current
        return self.update(job_id, cancel_requested=True, stage="CANCEL_REQUESTED")

    def recoverable(self) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in TERMINAL_STATUSES)
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM platform_jobs WHERE status NOT IN ({placeholders}) ORDER BY created_at",
                tuple(sorted(TERMINAL_STATUSES)),
            ).fetchall()
        return [item for row in rows if (item := self._row(row)) is not None]

    def add_artifact(
        self,
        *,
        artifact_id: str,
        job_id: str,
        metadata: Mapping[str, Any],
        storage_uri: str,
        retention_class: str = "RESULT",
        expires_at: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """INSERT OR REPLACE INTO platform_artifacts
                   (artifact_id,job_id,metadata_json,storage_uri,retention_class,created_at,expires_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (artifact_id, job_id, _json(metadata), storage_uri, retention_class, utc_now(), expires_at),
            )
            connection.commit()

    def get_artifact(self, artifact_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM platform_artifacts WHERE artifact_id=?", (str(artifact_id),)
            ).fetchone()
        if row is None:
            return None
        value = dict(row)
        value["metadata"] = _from_json(value.pop("metadata_json", None), {})
        return value

    def list_artifacts(self, job_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM platform_artifacts WHERE job_id=? ORDER BY created_at", (str(job_id),)
            ).fetchall()
        values = []
        for row in rows:
            value = dict(row)
            value["metadata"] = _from_json(value.pop("metadata_json", None), {})
            values.append(value)
        return values

    def expired_artifacts(self, *, as_of: str | None = None) -> list[dict[str, Any]]:
        cutoff = as_of or utc_now()
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT * FROM platform_artifacts
                   WHERE expires_at IS NOT NULL AND expires_at <= ? ORDER BY expires_at""",
                (cutoff,),
            ).fetchall()
        values = []
        for row in rows:
            value = dict(row)
            value["metadata"] = _from_json(value.pop("metadata_json", None), {})
            values.append(value)
        return values

    def delete_artifact_record(self, artifact_id: str) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM platform_artifacts WHERE artifact_id=?", (str(artifact_id),))
            connection.commit()

    def record_release(self, release_id: str, metadata: Mapping[str, Any]) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO platform_release_metadata(release_id,metadata_json,created_at) VALUES(?,?,?)",
                (release_id, _json(metadata), utc_now()),
            )
            connection.commit()

    def backup_to(self, destination: str | os.PathLike[str]) -> Path:
        """Create a consistent SQLite online backup without overwriting an existing file."""
        self.initialize()
        target = Path(destination).expanduser().resolve()
        if target == self.path:
            raise ValueError("backup destination must differ from the live metadata database")
        if target.exists():
            raise FileExistsError(f"backup destination already exists: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        source_connection = sqlite3.connect(str(self.path), timeout=30)
        target_connection = sqlite3.connect(str(target), timeout=30)
        try:
            source_connection.backup(target_connection)
            integrity = target_connection.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise sqlite3.DatabaseError("backup integrity check failed")
            target_connection.commit()
        except Exception:
            target_connection.close()
            source_connection.close()
            target.unlink(missing_ok=True)
            raise
        else:
            target_connection.close()
            source_connection.close()
        return target


__all__ = ["IdempotencyConflict", "PlatformJobStore", "TERMINAL_STATUSES", "utc_now"]

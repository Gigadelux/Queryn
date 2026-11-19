"""SQLite registry — the queryable source of truth for engine state.

One file (`data/queryn.db`, WAL), one writer process. Tables:

    jobs                one row per migration, *including its resume point*
                        (cursor, batches_done, rows_done, cost) — committed in the
                        same transaction as progress, so the two can't disagree
                        after a crash
    providers           embedding-provider accounts (BYOK; the key itself lives in
                        secrets.json)
    connections         Qdrant / Weaviate stores the user administers
    adapters_installed  ONNX adapters downloaded from the Hub
    drift_runs          Drift-test history

The high-frequency live feed is *not* here — see core/progress.py.
Schema is versioned with `PRAGMA user_version`; `_migrate()` upgrades in place.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from functools import lru_cache
from typing import Any

from core.config import Settings, get_settings
from core.models import Control, Job, JobMode, JobStatus, Phase, utcnow

SCHEMA_VERSION = 4

# v1 — the original demo table (kept so old databases upgrade in place).
_V1 = """
CREATE TABLE IF NOT EXISTS jobs (
    id            TEXT PRIMARY KEY,
    source_model  TEXT NOT NULL,
    target_model  TEXT NOT NULL,
    rows_total    INTEGER NOT NULL,
    adapter_pair_id TEXT,
    status        TEXT NOT NULL,
    phase         TEXT NOT NULL,
    rows_done     INTEGER NOT NULL DEFAULT 0,
    cost_usd      REAL NOT NULL DEFAULT 0,
    cos_sample    REAL,
    error         TEXT,
    created_at    TEXT NOT NULL,
    started_at    TEXT,
    finished_at   TEXT
);
CREATE INDEX IF NOT EXISTS ix_jobs_status  ON jobs(status);
CREATE INDEX IF NOT EXISTS ix_jobs_created ON jobs(created_at);
"""

_V2_JOB_COLUMNS = [
    ("mode", "TEXT NOT NULL DEFAULT 'adapter'"),
    ("connection_id", "TEXT"),
    ("provider_id", "TEXT"),
    ("source_collection", "TEXT NOT NULL DEFAULT ''"),
    ("target_collection", "TEXT NOT NULL DEFAULT ''"),
    ("text_field", "TEXT NOT NULL DEFAULT 'text'"),
    ("batch_size", "INTEGER NOT NULL DEFAULT 256"),
    ("cursor", "TEXT"),
    ("batches_done", "INTEGER NOT NULL DEFAULT 0"),
    ("control", "TEXT NOT NULL DEFAULT 'run'"),
    ("retries", "INTEGER NOT NULL DEFAULT 0"),
    ("last_error_at", "TEXT"),
]

_V2_TABLES = """
CREATE TABLE IF NOT EXISTS providers (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    nickname    TEXT NOT NULL UNIQUE,
    base_url    TEXT NOT NULL,
    secret_ref  TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS connections (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    nickname    TEXT NOT NULL UNIQUE,
    url         TEXT NOT NULL,
    secret_ref  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS adapters_installed (
    pair_id      TEXT PRIMARY KEY,
    version      TEXT NOT NULL,
    sha256       TEXT NOT NULL,
    path         TEXT NOT NULL,
    installed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS drift_runs (
    id            TEXT PRIMARY KEY,
    provider_id   TEXT NOT NULL,
    model_id      TEXT NOT NULL,
    connection_id TEXT NOT NULL,
    kind          TEXT NOT NULL,
    mean_cos      REAL,
    min_cos       REAL,
    per_topic     TEXT NOT NULL DEFAULT '{}',
    cost_usd      REAL NOT NULL DEFAULT 0,
    verdict       TEXT NOT NULL DEFAULT '',
    ts            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_drift_model ON drift_runs(provider_id, model_id, ts);
"""


def migrate_schema(conn: sqlite3.Connection) -> int:
    """Bring any Queryn database (fresh, v1 demo, or an older export) up to
    SCHEMA_VERSION in place. Returns the version it started from."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < 1:
        conn.executescript(_V1)
    if version < 2:
        have = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
        for name, ddl in _V2_JOB_COLUMNS:
            if name not in have:
                conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {ddl}")
        conn.executescript(_V2_TABLES)
    if version < 3:
        # v3: every drift run records the date of the footprint it was compared with
        have = {r[1] for r in conn.execute("PRAGMA table_info(drift_runs)")}
        if "baseline_ts" not in have:
            conn.execute("ALTER TABLE drift_runs ADD COLUMN baseline_ts TEXT")
    if version < 4:
        # v4: a paused job can carry a machine-readable blocker (e.g. the store's
        # collection quota) and an opt-in to replace its source collection in place
        have = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
        if "blocker" not in have:
            conn.execute("ALTER TABLE jobs ADD COLUMN blocker TEXT")
        if "replace_source" not in have:
            conn.execute("ALTER TABLE jobs ADD COLUMN replace_source INTEGER NOT NULL DEFAULT 0")
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return version


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _row_to_job(row: sqlite3.Row) -> Job:
    return Job(
        id=row["id"],
        source_model=row["source_model"],
        target_model=row["target_model"],
        rows_total=row["rows_total"],
        adapter_pair_id=row["adapter_pair_id"],
        mode=JobMode(row["mode"]),
        connection_id=row["connection_id"],
        provider_id=row["provider_id"],
        source_collection=row["source_collection"],
        target_collection=row["target_collection"],
        text_field=row["text_field"],
        batch_size=row["batch_size"],
        cursor=row["cursor"],
        batches_done=row["batches_done"],
        control=Control(row["control"]),
        retries=row["retries"],
        blocker=row["blocker"],
        replace_source=bool(row["replace_source"]),
        status=JobStatus(row["status"]),
        phase=Phase(row["phase"]),
        rows_done=row["rows_done"],
        cost_usd=row["cost_usd"],
        cos_sample=row["cos_sample"],
        error=row["error"],
        created_at=_dt(row["created_at"]),
        started_at=_dt(row["started_at"]),
        finished_at=_dt(row["finished_at"]),
    )


def _plain(value: Any) -> Any:
    if isinstance(value, (JobStatus, Phase, JobMode, Control)):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    return value


class Registry:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.settings.ensure_dirs()
        self._init_db()

    # ---- connection + schema -----------------------------------------------

    @contextmanager
    def conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.settings.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self.conn() as conn:
            migrate_schema(conn)

    def schema_version(self) -> int:
        with self.conn() as conn:
            return conn.execute("PRAGMA user_version").fetchone()[0]

    # ---- jobs: writes -------------------------------------------------------

    def create_job(
        self,
        *,
        source_model: str,
        target_model: str,
        rows_total: int,
        adapter_pair_id: str | None,
        mode: JobMode = JobMode.ADAPTER,
        connection_id: str | None = None,
        provider_id: str | None = None,
        source_collection: str = "",
        target_collection: str = "",
        text_field: str = "text",
        batch_size: int | None = None,
        status: JobStatus = JobStatus.QUEUED,
    ) -> Job:
        job = Job(
            id=new_id(),
            source_model=source_model,
            target_model=target_model,
            rows_total=rows_total,
            adapter_pair_id=adapter_pair_id,
            mode=mode,
            connection_id=connection_id,
            provider_id=provider_id,
            source_collection=source_collection,
            target_collection=target_collection,
            text_field=text_field,
            batch_size=batch_size or self.settings.batch_size,
            status=status,
        )
        with self.conn() as conn:
            conn.execute(
                """INSERT INTO jobs (id, source_model, target_model, rows_total,
                       adapter_pair_id, status, phase, created_at, mode, connection_id,
                       provider_id, source_collection, target_collection, text_field,
                       batch_size, control)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    job.id, job.source_model, job.target_model, job.rows_total,
                    job.adapter_pair_id, job.status.value, job.phase.value,
                    job.created_at.isoformat(), job.mode.value, job.connection_id,
                    job.provider_id, job.source_collection, job.target_collection,
                    job.text_field, job.batch_size, job.control.value,
                ),
            )
        return job

    def update(self, job_id: str, **fields: object) -> None:
        if not fields:
            return
        cols = [f"{key} = ?" for key in fields]
        vals = [_plain(v) for v in fields.values()]
        vals.append(job_id)
        with self.conn() as conn:
            conn.execute(f"UPDATE jobs SET {', '.join(cols)} WHERE id = ?", vals)

    def commit_batch(
        self,
        job_id: str,
        *,
        rows_done: int,
        cursor: Any,
        batches_done: int,
        cost_usd: float,
        phase: Phase,
    ) -> None:
        """The checkpoint: progress + resume point in one atomic transaction."""
        self.update(
            job_id,
            rows_done=rows_done,
            cursor=json.dumps(cursor),
            batches_done=batches_done,
            cost_usd=cost_usd,
            phase=phase,
            retries=0,
        )

    def mark_started(self, job_id: str) -> None:
        self.update(job_id, status=JobStatus.RUNNING, phase=Phase.READING,
                    started_at=utcnow(), error=None)

    def mark_finished(self, job_id: str, status: JobStatus, error: str | None = None) -> None:
        job = self.get(job_id)
        self.update(
            job_id,
            status=status,
            phase=Phase.DONE if status is JobStatus.DONE else job.phase,
            finished_at=utcnow(),
            error=error,
        )

    def mark_paused(self, job_id: str, reason: str | None = None) -> None:
        self.update(job_id, status=JobStatus.PAUSED, control=Control.PAUSE,
                    error=reason, last_error_at=utcnow() if reason else None)

    def requeue(self, job_id: str) -> bool:
        """Resume a paused / interrupted / failed job from its stored cursor."""
        job = self.try_get(job_id)
        if job is None or not job.status.is_resumable:
            return False
        self.update(job_id, status=JobStatus.QUEUED, control=Control.RUN,
                    error=None, finished_at=None, blocker=None)
        return True

    def set_control(self, job_id: str, control: Control) -> None:
        self.update(job_id, control=control)

    def get_control(self, job_id: str) -> tuple[Control, int]:
        with self.conn() as conn:
            row = conn.execute(
                "SELECT control, batch_size FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        return Control(row["control"]), int(row["batch_size"])

    def set_batch_size(self, job_id: str, size: int) -> None:
        self.update(job_id, batch_size=int(size))

    def delete_job(self, job_id: str) -> bool:
        with self.conn() as conn:
            cur = conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        return cur.rowcount > 0

    def mark_orphans_interrupted(self) -> list[str]:
        """Startup sweep: any row still `running` after a crash has no live runner."""
        with self.conn() as conn:
            rows = conn.execute(
                "SELECT id FROM jobs WHERE status = ?", (JobStatus.RUNNING.value,)
            ).fetchall()
            ids = [r["id"] for r in rows]
            if ids:
                conn.executemany(
                    "UPDATE jobs SET status = ?, finished_at = ? WHERE id = ?",
                    [(JobStatus.INTERRUPTED.value, utcnow().isoformat(), i) for i in ids],
                )
        return ids

    # ---- jobs: reads --------------------------------------------------------

    def get(self, job_id: str) -> Job:
        with self.conn() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(job_id)
        return _row_to_job(row)

    def try_get(self, job_id: str) -> Job | None:
        try:
            return self.get(job_id)
        except KeyError:
            return None

    def list_jobs(self, limit: int = 100) -> list[Job]:
        with self.conn() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_row_to_job(r) for r in rows]

    def claim_next_queued(self) -> Job | None:
        """Atomically move the oldest queued job to running. Serial runner (§6):
        returns None while another job is already running."""
        with self.conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            running = conn.execute(
                "SELECT COUNT(*) AS n FROM jobs WHERE status = ?",
                (JobStatus.RUNNING.value,),
            ).fetchone()["n"]
            if running >= self.settings.max_concurrent_jobs:
                return None
            row = conn.execute(
                "SELECT * FROM jobs WHERE status = ? ORDER BY created_at ASC LIMIT 1",
                (JobStatus.QUEUED.value,),
            ).fetchone()
            if row is None:
                return None
            started = row["started_at"] or utcnow().isoformat()
            conn.execute(
                "UPDATE jobs SET status = ?, phase = ?, started_at = ?, control = ? "
                "WHERE id = ?",
                (JobStatus.RUNNING.value, Phase.READING.value, started,
                 Control.RUN.value, row["id"]),
            )
        return self.get(row["id"])

    def counts_by_status(self) -> dict[str, int]:
        with self.conn() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"
            ).fetchall()
        return {r["status"]: r["n"] for r in rows}

    def has_live(self) -> bool:
        c = self.counts_by_status()
        return any(c.get(s.value, 0) for s in JobStatus if s.is_live)

    # Back-compat name used by older controllers/templates.
    has_active = has_live

    def is_empty(self) -> bool:
        """No jobs and no connections — the first-run setup wizard should show."""
        with self.conn() as conn:
            jobs = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
            conns = conn.execute("SELECT COUNT(*) FROM connections").fetchone()[0]
        return jobs == 0 and conns == 0


@lru_cache(maxsize=1)
def get_registry() -> Registry:
    return Registry(get_settings())

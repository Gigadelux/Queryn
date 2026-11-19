"""Settings → export / import / delete local data.

Export is a zip a user can hand to support or archive:
    queryn.db              online snapshot via sqlite3.backup (consistent while running)
    jobs/<id>/progress.jsonl
    providers.json / connections.json   config only — keys are NEVER included
    drift_runs.json
    README.txt
`secrets.json` is excluded by construction (it is never read here).

Import takes one of those zips (from this machine or another) and *merges* it:
rows whose id already exists locally are kept as they are (INSERT OR IGNORE),
an older export's schema is upgraded first, and imported jobs that were still
queued/running/paused arrive PAUSED so nothing starts on its own. Only
`queryn.db` and `jobs/<id>/progress.jsonl` are read from the zip — anything
else (including a stray `secrets.json`) is ignored, and paths are validated so
an archive can't write outside the data dir. Keys never travel: imported
providers show "key missing" until you paste it again.

Delete scopes: jobs · drift · adapters · accounts (providers + connections +
their secrets) · all. Nothing outside QUERYN_DATA_DIR is touched; data in the
user's own vector DBs (migrated collections, drift footprints) is left alone.
"""

from __future__ import annotations

import io
import re
import json
import shutil
import sqlite3
import tempfile
import zipfile
from dataclasses import asdict
from pathlib import Path

from core import __version__, secrets
from core import connections as connections_store
from core import providers as providers_store
from core.config import get_settings
from core.models import JobStatus, utcnow
from core.registry import get_registry, migrate_schema
from services import adapter_store

SCOPES = ("jobs", "drift", "adapters", "accounts", "all")


class DataAdminError(ValueError):
    pass


MAX_IMPORT_BYTES = 512 * 1024 * 1024          # 512 MB zip
MAX_IMPORT_MEMBERS = 50_000
_PROGRESS_RE = re.compile(r"^jobs/([0-9a-f]{6,32})/progress\.jsonl$")
# Tables merged on import, in FK-safe order. adapters_installed is skipped on
# purpose: the ONNX files aren't in the zip, so re-download them on this machine.
_IMPORT_TABLES = ("providers", "connections", "jobs", "drift_runs")


def _scrub(d: dict) -> dict:
    return {k: v for k, v in d.items() if k not in ("key_masked",)}


def export_zip() -> bytes:
    s = get_settings()
    reg = get_registry()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "queryn.db"
            src = sqlite3.connect(s.db_path)
            dst = sqlite3.connect(snap)
            with dst:
                src.backup(dst)
            src.close()
            dst.close()
            zf.write(snap, "queryn.db")
        for p in sorted(s.jobs_dir.glob("*/progress.jsonl")):
            zf.write(p, f"jobs/{p.parent.name}/progress.jsonl")
        zf.writestr("providers.json", json.dumps(
            [_scrub(asdict(p)) for p in providers_store.load()], indent=2))
        zf.writestr("connections.json", json.dumps(
            [_scrub(asdict(c)) for c in connections_store.load()], indent=2))
        with reg.conn() as conn:
            drift = [dict(r) for r in conn.execute("SELECT * FROM drift_runs ORDER BY ts")]
        zf.writestr("drift_runs.json", json.dumps(drift, indent=2))
        zf.writestr("README.txt",
                    f"Queryn engine export · v{__version__} · {utcnow().isoformat()}\n"
                    "API keys are not included.\n")
    return buf.getvalue()


def delete(scopes: list[str], confirm: str) -> dict[str, int]:
    if confirm.strip().lower() != "delete":
        raise DataAdminError('type "delete" to confirm')
    scopes = [x for x in scopes if x in SCOPES]
    if not scopes:
        raise DataAdminError("choose at least one thing to delete")
    wipe_all = "all" in scopes
    if wipe_all:
        scopes = ["jobs", "drift", "adapters", "accounts"]
    reg = get_registry()
    s = get_settings()
    out: dict[str, int] = {}

    if "jobs" in scopes:
        if reg.counts_by_status().get(JobStatus.RUNNING.value):
            raise DataAdminError("a migration is running — stop it before deleting jobs")
        with reg.conn() as conn:
            out["jobs"] = conn.execute("DELETE FROM jobs").rowcount
        shutil.rmtree(s.jobs_dir, ignore_errors=True)
        s.jobs_dir.mkdir(parents=True, exist_ok=True)
    if "drift" in scopes:
        with reg.conn() as conn:
            out["drift"] = conn.execute("DELETE FROM drift_runs").rowcount
    if "adapters" in scopes:
        out["adapters"] = adapter_store.uninstall_all()
    if "accounts" in scopes:
        with reg.conn() as conn:
            out["providers"] = conn.execute("DELETE FROM providers").rowcount
            out["connections"] = conn.execute("DELETE FROM connections").rowcount
        secrets.wipe()
    if wipe_all:
        s.pricing_cache_path.unlink(missing_ok=True)
    return out


def import_zip(data: bytes) -> dict[str, int]:
    """Merge an export zip into the local data. Returns counts per table:
    `<table>` = rows added, `<table>_skipped` = rows already present."""
    if not data:
        raise DataAdminError("choose an export zip to import")
    if len(data) > MAX_IMPORT_BYTES:
        raise DataAdminError("that file is larger than 512 MB")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise DataAdminError("that file isn't a zip archive") from exc

    infos = zf.infolist()
    if len(infos) > MAX_IMPORT_MEMBERS:
        raise DataAdminError("the archive has too many files")
    names = {i.filename for i in infos}
    if "queryn.db" not in names:
        raise DataAdminError("no queryn.db inside — is this a Queryn export?")

    s = get_settings()
    reg = get_registry()
    out: dict[str, int] = {}
    with tempfile.TemporaryDirectory() as tmp:
        imp_path = Path(tmp) / "import.db"
        with zf.open("queryn.db") as src, open(imp_path, "wb") as dst:
            shutil.copyfileobj(src, dst)

        # Validate + upgrade the imported copy before touching local data.
        try:
            check = sqlite3.connect(imp_path)
            ok = check.execute("PRAGMA integrity_check").fetchone()[0]
            if ok != "ok":
                raise DataAdminError(f"the database in the zip is damaged ({ok})")
            migrate_schema(check)
            check.commit()
            check.close()
        except sqlite3.DatabaseError as exc:
            raise DataAdminError(f"queryn.db in the zip can't be read: {exc}") from exc

        with reg.conn() as conn:
            conn.execute("ATTACH DATABASE ? AS imp", (str(imp_path),))
            try:
                new_job_ids = [r[0] for r in conn.execute(
                    "SELECT id FROM imp.jobs WHERE id NOT IN (SELECT id FROM main.jobs)")]
                for table in _IMPORT_TABLES:
                    local = [r[1] for r in conn.execute(f"PRAGMA main.table_info({table})")]
                    theirs = {r[1] for r in conn.execute(f"PRAGMA imp.table_info({table})")}
                    cols = ", ".join(c for c in local if c in theirs)
                    total = conn.execute(f"SELECT COUNT(*) FROM imp.{table}").fetchone()[0]
                    cur = conn.execute(
                        f"INSERT OR IGNORE INTO main.{table} ({cols}) SELECT {cols} FROM imp.{table}")
                    out[table] = cur.rowcount
                    out[f"{table}_skipped"] = total - cur.rowcount
                # Nothing imported starts by itself.
                if new_job_ids:
                    marks = ",".join("?" * len(new_job_ids))
                    conn.execute(
                        f"UPDATE main.jobs SET status = 'paused', control = 'pause', "
                        f"error = 'imported — check the vector store, then resume' "
                        f"WHERE id IN ({marks}) AND status IN ('queued','running','paused')",
                        new_job_ids)
                conn.commit()
            finally:
                conn.execute("DETACH DATABASE imp")

    # Event feeds for the jobs we just added (never overwrite a local feed).
    added = set(new_job_ids)
    feeds = 0
    for info in infos:
        m = _PROGRESS_RE.match(info.filename)
        if not m or m.group(1) not in added:
            continue
        dest = s.progress_path(m.group(1))
        if dest.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, open(dest, "wb") as dst:
            shutil.copyfileobj(src, dst)
        feeds += 1
    out["progress_feeds"] = feeds
    return out

"""View logic for Settings (export / delete local data)."""

from __future__ import annotations

from core.config import get_settings
from core.registry import get_registry
from services import data_admin


def context(**extra) -> dict:
    s = get_settings()
    reg = get_registry()
    with reg.conn() as conn:
        n = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
             for t in ("jobs", "drift_runs", "adapters_installed", "providers", "connections")}
    return {"data_dir": str(s.data_dir), "counts": n, **extra}


def import_data(data: bytes) -> dict:
    try:
        out = data_admin.import_zip(data)
    except data_admin.DataAdminError as exc:
        return context(import_error=str(exc))
    added = {k: v for k, v in out.items() if not k.endswith("_skipped") and v}
    skipped = sum(v for k, v in out.items() if k.endswith("_skipped"))
    labels = {"jobs": "jobs", "providers": "providers", "connections": "vector stores",
              "drift_runs": "drift runs", "progress_feeds": "event feeds"}
    parts = [f"{v} {labels.get(k, k)}" for k, v in added.items()]
    msg = ("Imported " + ", ".join(parts) + ".") if parts else "Nothing new to import."
    if skipped:
        msg += f" {skipped} already existed and were kept as they are."
    if out.get("providers"):
        msg += " Paste the API keys again on the Providers page; exports never include them."
    if out.get("jobs"):
        msg += " Imported unfinished jobs are paused."
    return context(import_saved=msg)


def delete(scopes: list[str], confirm: str) -> dict:
    try:
        out = data_admin.delete(scopes, confirm)
    except data_admin.DataAdminError as exc:
        return context(error=str(exc))
    summary = ", ".join(f"{v} {k}" for k, v in out.items()) or "nothing"
    return context(saved=f"Deleted {summary}.")

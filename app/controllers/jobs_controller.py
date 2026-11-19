"""View logic for migration jobs: list, detail, the new-job wizard, the dock.

Pure Python — no FastAPI here. The endpoint layer calls these and renders.
Job controls go through `services.job_control.JobControl` (the dock service).
"""

from __future__ import annotations

import re

from core import catalog
from core import connections as connections_store
from core import providers as providers_store
from core.models import Job, JobMode, JobStatus
from core.progress import last_event, series, tail
from core.registry import get_registry
from helpers.formatting import (
    humanize_bytes,
    humanize_cost,
    humanize_count,
    humanize_duration,
    humanize_rate,
)
from helpers.sparkline import sparkline
from services import estimator, pricing
from services.connectors import translate_conn as tc
from services.job_control import JobControl, clamp_batch


class JobInputError(ValueError):
    pass


def registry():
    return get_registry()


def control() -> JobControl:
    return JobControl(get_registry())


# ---- list -----------------------------------------------------------------

def _job_row(job: Job) -> dict:
    return {
        "id": job.id,
        "source": job.source_model,
        "target": job.target_model,
        "collection": job.source_collection,
        "status": job.status.value,
        "phase": job.phase.value,
        "pct": job.pct,
        "rows_done": humanize_count(job.rows_done),
        "rows_total": humanize_count(job.rows_total),
        "cost": humanize_cost(job.cost_usd),
        "cos": f"{job.cos_sample:.3f}" if job.cos_sample is not None else "—",
        "duration": humanize_duration(job.duration_s),
        "method": job.adapter_pair_id if job.mode is JobMode.ADAPTER else "re-embed",
        "is_live": job.status.is_live,
    }


def list_context() -> dict:
    reg = get_registry()
    counts = reg.counts_by_status()
    return {
        "jobs": [_job_row(j) for j in reg.list_jobs()],
        "any_active": reg.has_live(),
        "counts": {
            "running": counts.get("running", 0),
            "queued": counts.get("queued", 0) + counts.get("paused", 0),
            "done": counts.get("done", 0),
            "failed": counts.get("failed", 0) + counts.get("interrupted", 0),
        },
    }


def rows_context() -> dict:
    reg = get_registry()
    return {"jobs": [_job_row(j) for j in reg.list_jobs()], "any_active": reg.has_live()}


# ---- detail ---------------------------------------------------------------

_PHASES = ["reading", "translating", "writing", "validating"]


def _phase_steps(job: Job) -> list[dict]:
    done_terminal = job.status is JobStatus.DONE
    cur = job.phase.value
    cur_idx = _PHASES.index(cur) if cur in _PHASES else (len(_PHASES) if done_terminal else -1)
    steps = []
    for i, name in enumerate(_PHASES):
        if done_terminal or i < cur_idx:
            state = "done"
        elif i == cur_idx and job.status is JobStatus.RUNNING:
            state = "active"
        elif i == cur_idx:
            state = "stopped"
        else:
            state = "pending"
        steps.append({"name": name, "state": state})
    return steps


def dock_context(job_id: str) -> dict:
    st = control().state(job_id)
    return {"dock": st.__dict__}


def detail_context(job_id: str) -> dict | None:
    job = get_registry().try_get(job_id)
    if job is None:
        return None
    adapter = catalog.manifest_entry(job.adapter_pair_id) if job.adapter_pair_id else None
    conn = connections_store.get(job.connection_id) if job.connection_id else None
    prov = providers_store.get(job.provider_id) if job.provider_id else None
    return {
        "job": job,
        "row": _job_row(job),
        "progress": progress_fragment_context(job_id),
        "adapter": adapter,
        "connection": conn,
        "provider": prov,
        **dock_context(job_id),
    }


def progress_fragment_context(job_id: str) -> dict:
    job = get_registry().get(job_id)
    ev = last_event(job_id)
    rate = ev.rate_s if ev else 0.0
    eta = ev.eta_s if ev else None
    cos_points = series(job_id, "cos_sample", 80) if job.phase.value == "validating" \
        or job.status is JobStatus.DONE else []
    rate_points = series(job_id, "rate_s", 80)
    spark = sparkline(cos_points) if cos_points else sparkline(rate_points)
    return {
        "job_id": job.id,
        "status": job.status.value,
        "phase": job.phase.value,
        "pct": job.pct,
        "rows_done": humanize_count(job.rows_done),
        "rows_total": humanize_count(job.rows_total),
        "rate": humanize_rate(rate) if job.status is JobStatus.RUNNING else "—",
        "eta": humanize_duration(eta) if job.status is JobStatus.RUNNING else "—",
        "cost": humanize_cost(job.cost_usd),
        "cos": f"{job.cos_sample:.4f}" if job.cos_sample is not None else "—",
        "batch_size": job.batch_size,
        "message": ev.message if ev else ("waiting for the runner" if job.status
                                          is JobStatus.QUEUED else ""),
        "sparkline": spark,
        "spark_label": "sampled cosine" if cos_points else "throughput (rows/s)",
        "phase_steps": _phase_steps(job),
        "live": job.status.is_live,
        "log": [
            {"ts": e.ts[11:19], "phase": e.phase, "msg": e.message
             or f"{e.rows_done:,}/{e.rows_total:,} rows"}
            for e in reversed(tail(job_id, 14))
        ],
    }


def stream_payload(job_id: str) -> dict:
    """Compact JSON pushed over SSE; the page updates the bar in place so the
    CSS width transition actually animates (no element swap)."""
    p = progress_fragment_context(job_id)
    keys = ("status", "phase", "pct", "rows_done", "rows_total", "rate", "eta", "cost",
            "cos", "message", "batch_size")
    return {k: p[k] for k in keys} | {"steps": [s["state"] for s in p["phase_steps"]]}


# ---- new-job wizard -----------------------------------------------------

def _slug(model_id: str) -> str:
    return re.sub(r"[^0-9a-zA-Z]+", "_", model_id.split("/")[-1]).strip("_").lower()


def default_target_collection(source_collection: str, target_model: str) -> str:
    return f"{source_collection}__{_slug(target_model)}" if source_collection else ""


def new_job_context() -> dict:
    snap = pricing.snapshot()
    models = pricing.list_embedding_models()
    return {
        "connections": connections_store.load(),
        "providers": providers_store.usable(),
        "all_providers": providers_store.load(),
        "models": [{"id": m.id, "price": _price_label(m.price_per_mtok)} for m in models],
        "models_stale": snap.get("stale", False),
        "known_source_ids": sorted(catalog.MODEL_ALIASES),
        # adapter names ("fastembed-bge-small", "te3-small", …) are accepted too
        "adapter_names": sorted({k: catalog.model_id_for(k) for k in catalog.MODEL_ROSTER}.items()),
    }


def _price_label(per_mtok: float | None) -> str:
    if per_mtok is None:
        return "price n/a"
    if per_mtok == 0:
        return "free"
    return f"${per_mtok:.3f}/M tok"


def collections_context(connection_id: str) -> dict:
    conn = connections_store.get(connection_id)
    if conn is None:
        return {"error": "Choose a vector store first.", "collections": []}
    try:
        with tc.TranslateConn.from_connection(conn, attempts=1) as store:
            cols = store.list_collections()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"Couldn't reach {conn.nickname}: {exc}", "collections": []}
    return {"error": None, "collections": [c for c in cols
                                           if not c.name.lower().startswith("queryn_drift__")]}


def preview(*, connection_id: str, collection: str, source_model: str, target_model: str,
            mode: str, text_field: str) -> dict:
    source_model = catalog.canonical_model_id(source_model)
    target_model = catalog.canonical_model_id(target_model)
    adapter = catalog.pick_adapter_by_ids(source_model, target_model)
    ctx: dict = {
        "source_model": source_model,
        "target_model": target_model,
        "adapter": adapter,
        "mode": mode,
        "pair_id": adapter.pair_id if adapter else None,
        "installed": bool(adapter and adapter.installed),
        "target_collection": default_target_collection(collection, target_model),
        "error": None,
    }
    if not (connection_id and collection and source_model and target_model):
        ctx["error"] = "Pick a store, a collection and both models to see the estimate."
        return ctx
    if source_model == target_model:
        ctx["error"] = "Source and target are the same model."
        return ctx
    conn = connections_store.get(connection_id)
    if conn is None:
        ctx["error"] = "That vector store no longer exists."
        return ctx
    try:
        with tc.TranslateConn.from_connection(conn, attempts=1) as store:
            est = estimator.estimate(conn=store, collection=collection, text_field=text_field,
                                     source_model=source_model, target_model=target_model,
                                     mode=mode)
    except Exception as exc:  # noqa: BLE001
        ctx["error"] = f"Couldn't read {collection}: {exc}"
        return ctx
    ctx["est"] = {
        "rows": humanize_count(est.rows),
        "in_dim": est.in_dim,
        "out_dim": est.out_dim or "auto",
        "dim_ok": not adapter or est.in_dim in (0, adapter.in_dim),
        "tokens_per_row": est.tokens_per_row,
        "sampled": est.sampled_rows,
        "eta": humanize_duration(est.est_seconds),
        "cost": humanize_cost(est.est_cost_usd) if est.priced else "price n/a",
        "reembed_cost": humanize_cost(est.est_reembed_cost_usd) if est.priced else "price n/a",
        "write": humanize_bytes(est.write_bytes) if est.out_dim else "—",
        "price": _price_label(est.price_per_mtok),
        "adapter_cos": f"{adapter.best_test_cos:.3f}" if adapter else None,
    }
    return ctx


def create_job(form: dict, *, hold: bool = False) -> Job:
    """`hold=True` creates the job PAUSED (e.g. while a pre-flight drift check runs)."""
    connection_id = form.get("connection_id", "").strip()
    collection = form.get("source_collection", "").strip()
    # Accept "fastembed-bge-small", "BAAI/bge-m3", … but store the exact provider id.
    source_model = catalog.canonical_model_id(form.get("source_model", ""))
    target_model = catalog.canonical_model_id(form.get("target_model", ""))
    mode = JobMode(form.get("mode", "adapter"))
    text_field = form.get("text_field", "").strip()
    provider_id = form.get("provider_id", "").strip() or None
    target_collection = (form.get("target_collection", "").strip()
                         or default_target_collection(collection, target_model))

    if not connections_store.get(connection_id):
        raise JobInputError("Choose a vector store.")
    if not collection:
        raise JobInputError("Choose the source collection.")
    if not source_model or not target_model or source_model == target_model:
        raise JobInputError("Choose two different models.")
    if target_collection == collection:
        raise JobInputError("The target collection must differ from the source.")
    provider = providers_store.get(provider_id) if provider_id else None
    if mode is JobMode.REEMBED:
        if provider is None or not provider.key_present:
            raise JobInputError("Re-embedding needs a provider with an API key.")
        if not text_field:
            raise JobInputError("Re-embedding needs the payload field that holds the text.")
    adapter = catalog.pick_adapter_by_ids(source_model, target_model)
    if mode is JobMode.ADAPTER:
        if adapter is None:
            raise JobInputError("No trained adapter for this pair. Use re-embed instead.")
        if not adapter.installed:
            raise JobInputError(f"Download the {adapter.pair_id} adapter first.")

    # Count the source now so the batch-size limits (2 … half the rows) apply
    # from the first batch. If the store is unreachable, the runner counts later.
    rows_total = 0
    try:
        with tc.TranslateConn.from_connection(connections_store.get(connection_id),
                                              attempts=1) as store:
            rows_total = store.count(collection)
    except Exception:  # noqa: BLE001
        rows_total = 0
    if rows_total == 1:
        raise JobInputError("The collection has a single vector. Batches need at least 2.")

    reg = get_registry()
    return reg.create_job(
        batch_size=clamp_batch(reg.settings.batch_size, rows_total, reg.settings),
        source_model=source_model, target_model=target_model, rows_total=rows_total,
        adapter_pair_id=adapter.pair_id if (adapter and mode is JobMode.ADAPTER) else None,
        mode=mode, connection_id=connection_id, provider_id=provider_id,
        source_collection=collection, target_collection=target_collection,
        text_field=text_field,
        status=JobStatus.PAUSED if hold else JobStatus.QUEUED,
    )

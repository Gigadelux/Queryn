"""Drift test — has the provider's embedding model silently changed?

The input is frozen (`data/drift_corpus.py`: 10 topics × 10 chunks). We embed
it through the user's provider and compare against the *last footprint*:

    first run   no footprint yet → embed, store it          → "footprint saved"
    next runs   embed again, cosine per chunk vs footprint  → report + verdict,
                then the new vectors become the last footprint

Footprints live in the **user's own vector DB** (collection
`queryn_drift__<model-slug>`, point id = uuid5(provider, model, chunk)), reached
through translate_conn like every other store call. Each run's summary goes to
the `drift_runs` table, which is the history the Drift page shows.

The same model id can return different vectors on different upstream providers
(OpenRouter may route to several) — the UI disclaimer says so, and footprints
are keyed by *our* provider account so two accounts never share one.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field

import numpy as np

from core.models import Connection, DriftRun, Provider, utcnow
from core.registry import get_registry, new_id
from data.drift_corpus import CHUNKS
from services import pricing
from services.connectors import translate_conn as tc

STABLE = 0.9999
MINOR = 0.99
_NS = uuid.UUID("6f1c8f3e-8a1e-4c55-9d1e-71a0c0de0d21")
_EMBED_BATCH = 50


@dataclass
class DriftReport:
    mean_cos: float
    min_cos: float
    per_topic: dict[str, float]
    per_chunk: dict[str, float] = field(default_factory=dict)
    verdict: str = ""


def collection_for(model_id: str) -> str:
    return "queryn_drift__" + re.sub(r"[^0-9a-zA-Z]+", "_", model_id).strip("_").lower()


def point_id(provider_id: str, model_id: str, chunk_id: str) -> str:
    return str(uuid.uuid5(_NS, f"{provider_id}|{model_id}|{chunk_id}"))


def verdict_for(mean_cos: float, min_cos: float) -> str:
    if min_cos >= STABLE:
        return "stable"
    if mean_cos >= MINOR:
        return "minor drift"
    return "drifted"


def estimate(model_id: str) -> dict:
    tokens = pricing.estimate_tokens([c["text"] for c in CHUNKS])
    price = pricing.price_per_token(model_id)
    return {
        "chunks": len(CHUNKS),
        "tokens": tokens,
        "price_per_mtok": None if price is None else price * 1_000_000,
        "cost_usd": None if price is None else price * tokens,
        "priced": price is not None,
    }


def compare(old: dict[str, np.ndarray], new: dict[str, np.ndarray]) -> DriftReport:
    common = [c for c in CHUNKS if c["id"] in old and c["id"] in new]
    if not common:
        raise ValueError("no overlapping chunks to compare")
    a = np.stack([old[c["id"]] for c in common])
    b = np.stack([new[c["id"]] for c in common])
    if a.shape[1] != b.shape[1]:
        return DriftReport(0.0, 0.0, {}, {}, "drifted (dimension changed)")
    cos = tc.cosine_rows(a, b)
    per_chunk = {c["id"]: float(x) for c, x in zip(common, cos)}
    per_topic: dict[str, list[float]] = {}
    for c, x in zip(common, cos):
        per_topic.setdefault(c["topic"], []).append(float(x))
    mean, mn = float(np.mean(cos)), float(np.min(cos))
    return DriftReport(
        mean_cos=mean, min_cos=mn,
        per_topic={t: float(np.mean(v)) for t, v in per_topic.items()},
        per_chunk=per_chunk, verdict=verdict_for(mean, mn),
    )


def _embed_corpus(embedder, model_id: str) -> tuple[dict[str, np.ndarray], float]:
    vecs: dict[str, np.ndarray] = {}
    cost = 0.0
    for i in range(0, len(CHUNKS), _EMBED_BATCH):
        part = CHUNKS[i:i + _EMBED_BATCH]
        res = embedder.embed([c["text"] for c in part], model_id)
        cost += (res.cost_usd if res.cost_usd is not None
                 else pricing.cost_for_tokens(model_id, res.prompt_tokens) or 0.0)
        for c, v in zip(part, res.vectors):
            vecs[c["id"]] = np.asarray(v, dtype=np.float32)
    return vecs, cost


def _load_footprint(store: tc.TranslateConn, provider_id: str, model_id: str
                    ) -> dict[str, np.ndarray]:
    coll = collection_for(model_id)
    if not store.exists(coll):
        return {}
    ids = {point_id(provider_id, model_id, c["id"]): c["id"] for c in CHUNKS}
    got = store.fetch(coll, list(ids))
    return {ids[pid]: v for pid, v in got.items() if pid in ids}


def footprint_date(store: tc.TranslateConn, provider_id: str, model_id: str) -> str | None:
    """ISO timestamp of the stored footprint (from its payload), or None."""
    coll = collection_for(model_id)
    if not store.exists(coll):
        return None
    payload = store.fetch_payload(coll, point_id(provider_id, model_id, CHUNKS[0]["id"]))
    return (payload or {}).get("ts")


def footprint_info(provider: Provider, model_id: str, connection: Connection) -> dict:
    """For the confirm dialog: is there a complete footprint, and from when?"""
    try:
        with tc.TranslateConn.from_connection(connection, attempts=1) as store:
            complete = has_footprint(store, provider.id, model_id)
            ts = footprint_date(store, provider.id, model_id) if complete else None
    except Exception as exc:  # noqa: BLE001
        return {"exists": False, "ts": None, "error": str(exc)}
    return {"exists": complete, "ts": ts, "error": None}


def has_footprint(store: tc.TranslateConn, provider_id: str, model_id: str) -> bool:
    return len(_load_footprint(store, provider_id, model_id)) == len(CHUNKS)


def _save_footprint(store: tc.TranslateConn, provider: Provider, model_id: str,
                    vecs: dict[str, np.ndarray], ts: str) -> None:
    coll = collection_for(model_id)
    dim = len(next(iter(vecs.values())))
    if store.exists(coll) and store.dim(coll) not in (None, dim):
        store.delete_collection(coll)         # model changed dimension — start over
    store.ensure_collection(coll, dim)
    by_id = {c["id"]: c for c in CHUNKS}
    batch = tc.VectorBatch(
        ids=[point_id(provider.id, model_id, cid) for cid in vecs],
        vectors=np.stack(list(vecs.values())),
        payloads=[{"chunk_id": cid, "topic": by_id[cid]["topic"], "model_id": model_id,
                   "provider_id": provider.id, "provider_nickname": provider.nickname,
                   "ts": ts, "footprint_date": ts[:10]} for cid in vecs],
    )
    store.upsert(coll, batch)


def _record(run: DriftRun) -> DriftRun:
    with get_registry().conn() as conn:
        conn.execute(
            "INSERT INTO drift_runs (id, provider_id, model_id, connection_id, kind, mean_cos,"
            " min_cos, per_topic, cost_usd, verdict, ts, baseline_ts)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (run.id, run.provider_id, run.model_id, run.connection_id, run.kind, run.mean_cos,
             run.min_cos, json.dumps(run.per_topic), run.cost_usd, run.verdict, run.ts,
             run.baseline_ts),
        )
    return run


def run(provider: Provider, model_id: str, connection: Connection) -> tuple[DriftRun, DriftReport | None]:
    embedder = tc.embedder_for(provider)
    now = utcnow().isoformat()
    with tc.TranslateConn.from_connection(connection) as store:
        previous = _load_footprint(store, provider.id, model_id)
        baseline_ts = footprint_date(store, provider.id, model_id) if previous else None
        new, cost = _embed_corpus(embedder, model_id)
        report = None
        if len(previous) < len(CHUNKS):
            kind, mean, mn, per_topic, verdict = "footprint", None, None, {}, "footprint saved"
            baseline_ts = None
        else:
            report = compare(previous, new)
            kind, mean, mn = "test", report.mean_cos, report.min_cos
            per_topic, verdict = report.per_topic, report.verdict
        _save_footprint(store, provider, model_id, new, now)
    return _record(DriftRun(
        id=new_id(), provider_id=provider.id, model_id=model_id, connection_id=connection.id,
        kind=kind, mean_cos=mean, min_cos=mn, per_topic=per_topic, cost_usd=cost,
        verdict=verdict, ts=now, baseline_ts=baseline_ts,
    )), report


def history(limit: int = 50) -> list[DriftRun]:
    with get_registry().conn() as conn:
        rows = conn.execute("SELECT * FROM drift_runs ORDER BY ts DESC LIMIT ?",
                            (limit,)).fetchall()
    return [DriftRun(
        id=r["id"], provider_id=r["provider_id"], model_id=r["model_id"],
        connection_id=r["connection_id"], kind=r["kind"], mean_cos=r["mean_cos"],
        min_cos=r["min_cos"], per_topic=json.loads(r["per_topic"] or "{}"),
        cost_usd=r["cost_usd"], verdict=r["verdict"], ts=r["ts"],
        baseline_ts=r["baseline_ts"],
    ) for r in rows]


def footprints() -> list[dict]:
    """Latest footprint per (provider, model): its date and the last verdict."""
    with get_registry().conn() as conn:
        rows = conn.execute(
            "SELECT provider_id, model_id, connection_id, MAX(ts) AS ts, COUNT(*) AS runs "
            "FROM drift_runs GROUP BY provider_id, model_id ORDER BY ts DESC").fetchall()
        out = []
        for r in rows:
            last = conn.execute(
                "SELECT verdict FROM drift_runs WHERE provider_id=? AND model_id=? AND ts=?",
                (r["provider_id"], r["model_id"], r["ts"])).fetchone()
            out.append({**dict(r), "last_verdict": last["verdict"] if last else "",
                        "collection": collection_for(r["model_id"])})
    return out

"""View logic for the Drift test tab."""

from __future__ import annotations

from core import connections as connections_store
from core import providers as providers_store
from data.drift_corpus import CHUNKS, TOPICS
from helpers.formatting import humanize_cost
from services import drift, pricing


def page_context(**extra) -> dict:
    provs = {p.id: p for p in providers_store.load()}
    return {
        "providers": providers_store.usable(),
        "connections": connections_store.load(),
        "models": [m.id for m in pricing.list_embedding_models()],
        "topics": list(TOPICS),
        "chunk_count": len(CHUNKS),
        "footprints": [
            {**f, "provider": provs[f["provider_id"]].nickname
             if f["provider_id"] in provs else "removed provider"}
            for f in drift.footprints()
        ],
        "history": [
            {**r.__dict__, "provider": provs[r.provider_id].nickname
             if r.provider_id in provs else "removed provider",
             "cost": humanize_cost(r.cost_usd)}
            for r in drift.history()
        ],
        **extra,
    }


def confirm_context(provider_id: str, model_id: str, connection_id: str) -> dict:
    p = providers_store.get(provider_id)
    c = connections_store.get(connection_id)
    if p is None or c is None or not model_id:
        return {"error": "Choose a provider, a model and where to store the footprint."}
    est = drift.estimate(model_id)
    return {
        "footprint": drift.footprint_info(p, model_id, c),
        "provider": p, "connection": c, "model_id": model_id,
        "est": est,
        "cost": humanize_cost(est["cost_usd"]) if est["priced"] else "unknown",
        "collection": drift.collection_for(model_id),
        "error": None,
    }


def run(provider_id: str, model_id: str, connection_id: str) -> dict:
    p = providers_store.get(provider_id)
    c = connections_store.get(connection_id)
    if p is None or c is None:
        return {"error": "Provider or vector store not found."}
    try:
        result, report = drift.run(p, model_id, c)
    except Exception as exc:  # noqa: BLE001 — shown to the user verbatim
        from services.connectors import translate_conn as tc

        if tc.is_collection_limit(exc):
            return {"error": f"{c.nickname} is at its collection limit, so the footprint "
                             f"collection {drift.collection_for(model_id)} can't be created. "
                             "Free a collection there, or save footprints in another vector "
                             "store. Your provider was already called, so this run was billed."}
        return {"error": f"Drift test failed: {exc}"}
    worst = []
    if report:
        worst = sorted(report.per_chunk.items(), key=lambda kv: kv[1])[:5]
    return {
        "error": None,
        "run": result,
        "report": report,
        "worst": worst,
        "cost": humanize_cost(result.cost_usd),
        "collection": drift.collection_for(model_id),
    }

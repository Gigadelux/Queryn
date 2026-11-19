"""View logic for the adapter catalog page + selective downloads."""

from __future__ import annotations

from core import catalog
from services import adapter_store, hub_catalog, pricing


def _band(cos: float) -> str:
    if cos >= 0.90:
        return "high"
    if cos >= 0.80:
        return "mid"
    return "low"


def _mb(info) -> str:
    size = (info.files.get("model.onnx") or {}).get("bytes")
    return f"{size / 1e6:.1f} MB" if size else "—"


def _source_view(meta: dict) -> dict:
    """What the page says about where the list came from."""
    src = meta.get("source")
    if src == "hub" and not meta.get("stale"):
        state = "live"
    elif src == "hub":
        state = "stale"
    else:
        state = "fallback"
    return {
        "state": state,
        "fetched_at": meta.get("fetched_at"),
        "error": meta.get("error"),
        "fallback_label": {"local": "the local export", "bundled": "the bundled list"}.get(
            src, "the bundled list"),
        "skipped": meta.get("skipped") or [],
    }


def _live_model_ids() -> set[str]:
    """OpenRouter's current embedding models (cached 6 h). Empty when unknown."""
    try:
        return {m.id for m in pricing.list_embedding_models()}
    except Exception:  # noqa: BLE001 — never break the page over the badge
        return set()


def list_context(**extra) -> dict:
    infos = catalog.all_adapters()
    meta = catalog.catalog_meta()
    live = _live_model_ids()
    return {
        "meta": meta,
        "catalog_source": _source_view(meta),
        "stats": catalog.stats(),
        "deprecation_known": bool(live),
        "adapters": [
            {
                "pair_id": a.pair_id,
                "source": a.source_model,
                "target": a.target_model,
                "source_id": catalog.model_id_for(a.source_model),
                "target_id": catalog.model_id_for(a.target_model),
                "in_dim": a.in_dim,
                "out_dim": a.out_dim,
                "arch": a.architecture,
                "cos": f"{a.best_test_cos:.4f}",
                "cos_pct": round(a.best_test_cos * 100, 1),
                "band": _band(a.best_test_cos),
                "installed": a.installed,
                "has_update": a.update_available,   # not "update": Jinja would resolve dict.update
                "size": _mb(a),
                "repo": a.repo_id or adapter_store.repo_id(a.pair_id),
                "revision": (a.revision or "")[:7],
                "converted_at": a.converted_at,
                "deprecated": catalog.deprecated_models(a, live),
            }
            for a in infos
        ],
        **extra,
    }


def download(pair_ids: list[str]) -> dict:
    if not pair_ids:
        return list_context(error="Tick at least one adapter to download.")
    results = adapter_store.download(pair_ids)
    ok = [r.pair_id for r in results if r.ok]
    bad = [f"{r.pair_id}: {r.message}" for r in results if not r.ok]
    return list_context(
        saved=f"Downloaded {len(ok)} adapter(s)." if ok else None,
        error="; ".join(bad) or None,
    )


def remove(pair_id: str) -> dict:
    adapter_store.uninstall(pair_id)
    return list_context(saved=f"Removed {pair_id}.")


def refresh() -> dict:
    """Force a re-read of every repo's config.json revision from the Hub."""
    snap = hub_catalog.snapshot(force=True)
    catalog.reset()
    if snap is None:
        return list_context(error="Couldn't reach Hugging Face. Showing the bundled list.")
    if snap.get("stale"):
        return list_context(error=f"Couldn't reach Hugging Face ({snap.get('error')}). "
                                  "Showing the last saved list.")
    n = snap.get("fetched_configs", 0)
    return list_context(saved=f"Catalog refreshed: {len(snap['entries'])} adapters, "
                              f"{n} changed since the last check.")

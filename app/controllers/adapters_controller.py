"""View logic for the adapter catalog page + selective downloads."""

from __future__ import annotations

from core import catalog
from services import adapter_store


def _band(cos: float) -> str:
    if cos >= 0.90:
        return "high"
    if cos >= 0.80:
        return "mid"
    return "low"


def _mb(info) -> str:
    size = (info.files.get("model.onnx") or {}).get("bytes")
    return f"{size / 1e6:.1f} MB" if size else "—"


def list_context(**extra) -> dict:
    infos = catalog.all_adapters()
    return {
        "meta": catalog.catalog_meta(),
        "stats": catalog.stats(),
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
                "size": _mb(a),
                "repo": adapter_store.repo_id(a.pair_id),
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

"""Adapter catalog — the set of trained model-pair translators.

The *catalog* (what exists) comes from the exported manifest: the real
`Adapters/models/exported/v1/manifest.json` when this checkout has it, otherwise
the copy bundled at `data/manifest.sample.json`. What is *installed* (downloaded
from the Hugging Face Hub into `data/adapters/<pair_id>/`) is tracked in the
`adapters_installed` table — see services/adapter_store.py.

Adapters are keyed by short training names ("ada-002"); the UI and jobs always
use exact provider model ids ("openai/text-embedding-ada-002"). `MODEL_ALIASES`
is the bridge.
"""

from __future__ import annotations

import json
from functools import lru_cache

from core.config import get_settings
from core.models import AdapterInfo

# Adapter key -> output dim (the 8 models the training pipeline covers).
MODEL_ROSTER: dict[str, int] = {
    "ada-002": 1536,
    "te3-small": 1536,
    "qwen3-emb-8b": 4096,
    "bge-m3": 1024,
    "me5-large": 1024,
    "pplx-embed-1": 1024,
    "nemotron-1b-free": 2048,
    "fastembed-bge-small": 384,
}

# Exact OpenRouter model id -> adapter key. Taken from the embedding pipeline's
# config (Adapters/embedding_pipeline.py). `fastembed-bge-small` is a local ONNX
# model with no OpenRouter id, so pairs involving it can't be selected while
# OpenRouter is the only provider.
MODEL_ALIASES: dict[str, str] = {
    "openai/text-embedding-ada-002": "ada-002",
    "openai/text-embedding-3-small": "te3-small",
    "qwen/qwen3-embedding-8b": "qwen3-emb-8b",
    "baai/bge-m3": "bge-m3",
    "intfloat/multilingual-e5-large": "me5-large",
    "perplexity/pplx-embed-v1-0.6b": "pplx-embed-1",
    "nvidia/llama-nemotron-embed-vl-1b-v2": "nemotron-1b-free",
    "nvidia/llama-nemotron-embed-vl-1b-v2:free": "nemotron-1b-free",
}
# Preferred id per key (first one listed wins for the reverse lookup).
_KEY_TO_ID: dict[str, str] = {}
for _id, _key in MODEL_ALIASES.items():
    _KEY_TO_ID.setdefault(_key, _id)


def adapter_key(model_id: str) -> str | None:
    return MODEL_ALIASES.get(model_id)


def model_id_for(key: str) -> str | None:
    return _KEY_TO_ID.get(key)


def _manifest_path_and_source() -> tuple[object, str]:
    s = get_settings()
    if s.real_manifest.exists():
        return s.real_manifest, "local"
    return s.bundled_manifest, "bundled"


@lru_cache(maxsize=1)
def load_manifest() -> dict:
    path, source = _manifest_path_and_source()
    data = json.loads(path.read_text())
    data["_source"] = source
    return data


@lru_cache(maxsize=1)
def _by_pair() -> dict[str, AdapterInfo]:
    manifest = load_manifest()
    source = manifest.get("_source", "bundled")
    out: dict[str, AdapterInfo] = {}
    for p in manifest.get("pairs", []):
        out[p["pair_id"]] = AdapterInfo(
            pair_id=p["pair_id"],
            source_model=p["source_model"],
            target_model=p["target_model"],
            in_dim=p["in_dim"],
            out_dim=p["out_dim"],
            architecture=p["architecture"],
            best_test_cos=float(p["best_test_cos"]),
            source=source,
            files=p.get("files", {}),
        )
    return out


def _installed_ids() -> set[str]:
    from core.registry import get_registry

    with get_registry().conn() as conn:
        rows = conn.execute("SELECT pair_id FROM adapters_installed").fetchall()
    return {r["pair_id"] for r in rows}


def _with_installed(infos: list[AdapterInfo]) -> list[AdapterInfo]:
    installed = _installed_ids()
    out = []
    for a in infos:
        copy = AdapterInfo(**{**a.__dict__})
        copy.installed = a.pair_id in installed
        out.append(copy)
    return out


def all_adapters() -> list[AdapterInfo]:
    infos = sorted(_by_pair().values(), key=lambda a: (a.source_model, a.target_model))
    return _with_installed(infos)


def manifest_entry(pair_id: str) -> AdapterInfo | None:
    return _by_pair().get(pair_id)


def catalog_meta() -> dict:
    m = load_manifest()
    return {
        "version": m.get("version", "?"),
        "pair_count": m.get("pair_count", len(_by_pair())),
        "onnx_opset": m.get("onnx_opset"),
        "generated_at": m.get("generated_at"),
        "source": m.get("_source", "bundled"),
    }


def pair_id(source_key: str, target_key: str) -> str:
    return f"{source_key}_to_{target_key}"


def pick_adapter(source_key: str, target_key: str) -> AdapterInfo | None:
    info = _by_pair().get(pair_id(source_key, target_key))
    return _with_installed([info])[0] if info else None


def pick_adapter_by_ids(source_model_id: str, target_model_id: str) -> AdapterInfo | None:
    """Adapter for two exact provider model ids, or None if no trained pair."""
    s, t = adapter_key(source_model_id), adapter_key(target_model_id)
    if not s or not t:
        return None
    return pick_adapter(s, t)


def is_installed(pair: str) -> bool:
    return pair in _installed_ids()


def stats() -> dict:
    infos = list(_by_pair().values())
    if not infos:
        return {"count": 0}
    cos = sorted(a.best_test_cos for a in infos)
    mid = len(cos) // 2
    linear = sum(1 for a in infos if a.architecture == "linear")
    return {
        "count": len(infos),
        "installed": len(_installed_ids()),
        "mean_cos": round(sum(cos) / len(cos), 3),
        "median_cos": round(cos[mid], 3),
        "min_cos": round(cos[0], 3),
        "max_cos": round(cos[-1], 3),
        "linear": linear,
        "deep": len(infos) - linear,
    }

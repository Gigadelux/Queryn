"""Adapter catalog — the set of trained model-pair translators.

The *catalog* (what exists) is built live from the Hugging Face Hub: every
`QuerynAi/queryn-adapter-<pair>` repo's `config.json` (services/hub_catalog.py,
cached 6 h, incremental by revision). Offline with no cache, it falls back to
the exported `Adapters/models/exported/v1/manifest.json` when this checkout has
it, otherwise the copy bundled at `data/manifest.sample.json`. What is *installed* (downloaded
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

# Adapter key -> dim. Fallback only; the live dims come from each adapter's
# config.json (see model_dim()).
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

# Exact model id -> adapter key. Taken from the embedding pipeline's config
# (Adapters/pipelines/embedding_pipeline.py). `fastembed-bge-small` is the local
# FastEmbed model (no OpenRouter id): it can be a migration *source* in adapter
# mode (e.g. the try/ sample collections), but not a re-embed target.
MODEL_ALIASES: dict[str, str] = {
    "openai/text-embedding-ada-002": "ada-002",
    "openai/text-embedding-3-small": "te3-small",
    "qwen/qwen3-embedding-8b": "qwen3-emb-8b",
    "baai/bge-m3": "bge-m3",
    "intfloat/multilingual-e5-large": "me5-large",
    "perplexity/pplx-embed-v1-0.6b": "pplx-embed-1",
    "nvidia/llama-nemotron-embed-vl-1b-v2": "nemotron-1b-free",
    "nvidia/llama-nemotron-embed-vl-1b-v2:free": "nemotron-1b-free",
    "BAAI/bge-small-en-v1.5": "fastembed-bge-small",
}
# Preferred id per key (first one listed wins for the reverse lookup).
_KEY_TO_ID: dict[str, str] = {}
for _id, _key in MODEL_ALIASES.items():
    _KEY_TO_ID.setdefault(_key, _id)


# Models that run locally (FastEmbed) and are never served by OpenRouter, so they
# can't be "deprecated" by disappearing from it.
LOCAL_MODEL_KEYS = {"fastembed-bge-small"}


def model_ids_for(key: str) -> list[str]:
    """Every exact provider id that maps to an adapter key (some have two, e.g. :free)."""
    return [i for i, k in MODEL_ALIASES.items() if k == key]


def deprecated_models(info: "AdapterInfo", live_ids: set[str] | None) -> list[str]:
    """Adapter keys of this pair whose model is no longer listed by the provider.

    `live_ids` is the provider's current embedding-model list (OpenRouter's
    /embeddings/models). None or empty means "unknown" (offline): nothing is
    flagged rather than everything. Local models are never flagged."""
    if not live_ids:
        return []
    out = []
    for key in (info.source_model, info.target_model):
        if key in LOCAL_MODEL_KEYS:
            continue
        if not any(i in live_ids for i in model_ids_for(key)):
            out.append(key)
    return out


def _known_keys() -> set[str]:
    keys = set(MODEL_ROSTER) | set(MODEL_ALIASES.values())
    try:
        for a in _by_pair().values():
            keys.update((a.source_model, a.target_model))
    except Exception:  # noqa: BLE001 — catalog not loadable yet: aliases are enough
        pass
    return keys


def adapter_key(model_id: str) -> str | None:
    """Adapter key for a model name, leniently. Accepts:
      - an exact provider id:             "BAAI/bge-small-en-v1.5", "baai/bge-m3"
      - any capitalisation of one:        "baai/bge-small-en-v1.5", "BAAI/bge-m3"
      - the id without its org prefix:    "bge-small-en-v1.5", "text-embedding-3-small"
      - the Queryn/adapter name itself:   "fastembed-bge-small", "bge-m3"
    """
    name = (model_id or "").strip()
    if not name:
        return None
    if name in MODEL_ALIASES:
        return MODEL_ALIASES[name]
    low = name.lower()
    keys = {k.lower(): k for k in _known_keys()}
    if low in keys:
        return keys[low]
    by_lower = {i.lower(): k for i, k in MODEL_ALIASES.items()}
    if low in by_lower:
        return by_lower[low]
    if "/" not in low:                       # "bge-small-en-v1.5" → unique suffix match
        hits = {k for i, k in MODEL_ALIASES.items() if i.lower().split("/", 1)[-1] == low}
        if len(hits) == 1:
            return hits.pop()
    return None


def canonical_model_id(name: str) -> str:
    """The exact provider id to store on a job / send to the provider. Known models
    resolve to their canonical id ("fastembed-bge-small" → "BAAI/bge-small-en-v1.5",
    "BAAI/bge-m3" → "baai/bge-m3"); unknown names are kept as typed."""
    name = (name or "").strip()
    if name in MODEL_ALIASES:
        return name
    key = adapter_key(name)
    if key:
        # keep the user's exact alias if it is one (e.g. the ':free' variant)
        for alias, k in MODEL_ALIASES.items():
            if k == key and alias.lower() == name.lower():
                return alias
        return model_id_for(key) or name
    return name


def model_id_for(key: str) -> str | None:
    return _KEY_TO_ID.get(key)


def _manifest_path_and_source() -> tuple[object, str]:
    s = get_settings()
    if s.real_manifest.exists():
        return s.real_manifest, "local"
    return s.bundled_manifest, "bundled"


@lru_cache(maxsize=1)
def load_manifest() -> dict:
    """The offline fallback: the local export, else the bundled sample."""
    path, source = _manifest_path_and_source()
    data = json.loads(path.read_text())
    data["_source"] = source
    return data


# Memo of the parsed catalog, keyed on the Hub snapshot it came from, so a
# refresh is picked up without a restart and repeated reads stay cheap.
_MEMO: dict = {"key": None, "by_pair": {}, "meta": {}}


def _from_hub(snap: dict) -> dict[str, AdapterInfo]:
    out: dict[str, AdapterInfo] = {}
    for e in snap.get("entries", {}).values():
        out[e["pair_id"]] = AdapterInfo(
            pair_id=e["pair_id"],
            source_model=e["source_model"],
            target_model=e["target_model"],
            in_dim=int(e["in_dim"]),
            out_dim=int(e["out_dim"]),
            architecture=e.get("architecture", "unknown"),
            best_test_cos=float(e["best_test_cos"]),
            source="hub",
            files=e.get("files", {}),
            repo_id=e.get("repo_id"),
            revision=e.get("revision"),
            best_epoch=e.get("best_epoch"),
            opset=e.get("opset"),
            converted_at=e.get("converted_at"),
        )
    return out


def _from_manifest(manifest: dict) -> dict[str, AdapterInfo]:
    s = get_settings()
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
            repo_id=f"{s.hf_namespace}/{s.hf_repo_prefix}{p['pair_id']}",
            best_epoch=p.get("best_epoch"),
            opset=manifest.get("onnx_opset"),
        )
    return out


def _load() -> tuple[dict[str, AdapterInfo], dict]:
    from services import hub_catalog

    snap = hub_catalog.snapshot()
    if snap and snap.get("entries"):
        key = ("hub", snap.get("fetched_at"), snap.get("stale"))
        if _MEMO["key"] != key:
            _MEMO.update(key=key, by_pair=_from_hub(snap), meta={
                "source": "hub",
                "fetched_at": snap.get("fetched_at"),
                "stale": bool(snap.get("stale")),
                "error": snap.get("error"),
                "repo_count": snap.get("repo_count"),
                "skipped": snap.get("errors", []),
                "version": "hub",
                "onnx_opset": next((e.get("opset") for e in snap["entries"].values()
                                    if e.get("opset")), None),
            })
        return _MEMO["by_pair"], _MEMO["meta"]

    manifest = load_manifest()
    key = ("file", manifest.get("_source"))
    if _MEMO["key"] != key:
        _MEMO.update(key=key, by_pair=_from_manifest(manifest), meta={
            "source": manifest.get("_source", "bundled"),
            "fetched_at": None,
            "stale": True,
            "error": None,
            "repo_count": None,
            "skipped": [],
            "version": manifest.get("version", "?"),
            "onnx_opset": manifest.get("onnx_opset"),
            "generated_at": manifest.get("generated_at"),
        })
    return _MEMO["by_pair"], _MEMO["meta"]


def reset() -> None:
    _MEMO.update(key=None, by_pair={}, meta={})


def _by_pair() -> dict[str, AdapterInfo]:
    return _load()[0]


def _installed_rows() -> dict[str, str]:
    from core.registry import get_registry

    with get_registry().conn() as conn:
        rows = conn.execute("SELECT pair_id, version FROM adapters_installed").fetchall()
    return {r["pair_id"]: r["version"] for r in rows}


def _installed_ids() -> set[str]:
    return set(_installed_rows())


def _with_installed(infos: list[AdapterInfo]) -> list[AdapterInfo]:
    installed = _installed_rows()
    out = []
    for a in infos:
        copy = AdapterInfo(**{**a.__dict__})
        copy.installed = a.pair_id in installed
        copy.installed_revision = installed.get(a.pair_id)
        out.append(copy)
    return out


def all_adapters() -> list[AdapterInfo]:
    infos = sorted(_by_pair().values(), key=lambda a: (a.source_model, a.target_model))
    return _with_installed(infos)


def manifest_entry(pair_id: str) -> AdapterInfo | None:
    return _by_pair().get(pair_id)


def catalog_meta() -> dict:
    by_pair, meta = _load()
    return {**meta, "pair_count": len(by_pair)}


def model_dim(key: str) -> int | None:
    """Output dim of a model (adapter key), from the catalog, else the roster."""
    for a in _by_pair().values():
        if a.target_model == key:
            return a.out_dim
        if a.source_model == key:
            return a.in_dim
    return MODEL_ROSTER.get(key)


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

"""Live model list + pricing from OpenRouter.

Two public endpoints (no key needed):

    GET /api/v1/models              chat/completion models (no embedders in it)
    GET /api/v1/embeddings/models   embedding models — the ones Queryn can use

Both carry `pricing.prompt` in USD per token. The merged result is cached in
`data/pricing_cache.json` for `pricing_ttl_s` (6 h); when OpenRouter can't be
reached we serve the stale cache rather than nothing, and report `stale=True`.

Read by: estimator (pre-flight cost), migrator (actual cost when OpenRouter
doesn't return `usage.cost`), drift test (disclaimer estimate), new-job modal
(model dropdowns — exact ids, no nicknames).
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass

import httpx

from core.config import get_settings
from helpers.atomic import write_json_atomic

_LOCK = threading.Lock()
_MEMO: dict | None = None


@dataclass
class ModelPrice:
    id: str
    name: str
    context_length: int | None
    price_per_token: float | None     # USD per prompt token
    is_embedding: bool

    @property
    def price_per_mtok(self) -> float | None:
        return None if self.price_per_token is None else self.price_per_token * 1_000_000


def _parse(payload: dict, *, embedding: bool) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for m in payload.get("data", []) or []:
        mid = m.get("id")
        if not mid:
            continue
        outs = (m.get("architecture") or {}).get("output_modalities") or []
        is_emb = embedding or "embeddings" in outs
        raw = (m.get("pricing") or {}).get("prompt")
        try:
            price = float(raw) if raw is not None else None
        except (TypeError, ValueError):
            price = None
        if price is not None and price < 0:      # OpenRouter uses -1 for "variable"
            price = None
        out[mid] = {
            "id": mid,
            "name": m.get("name") or mid,
            "context_length": m.get("context_length"),
            "price_per_token": price,
            "is_embedding": is_emb,
        }
    return out


def _fetch(client: httpx.Client | None = None) -> dict[str, dict]:
    base = get_settings().openrouter_base_url
    own = client is None
    client = client or httpx.Client(timeout=20)
    try:
        models = client.get(f"{base}/models")
        models.raise_for_status()
        emb = client.get(f"{base}/embeddings/models")
        emb.raise_for_status()
    finally:
        if own:
            client.close()
    merged = _parse(models.json(), embedding=False)
    merged.update(_parse(emb.json(), embedding=True))
    return merged


def _load_cache() -> dict | None:
    path = get_settings().pricing_cache_path
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except (ValueError, OSError):
        return None


def snapshot(*, force: bool = False, client: httpx.Client | None = None) -> dict:
    """{"fetched_at": epoch, "stale": bool, "error": str|None, "models": {id: {...}}}"""
    global _MEMO
    ttl = get_settings().pricing_ttl_s
    with _LOCK:
        cached = _MEMO or _load_cache()
        fresh = cached and (time.time() - cached.get("fetched_at", 0)) < ttl
        if fresh and not force:
            _MEMO = cached
            return {**cached, "stale": False, "error": None}
        try:
            models = _fetch(client)
        except (httpx.HTTPError, ValueError) as exc:
            if cached:
                _MEMO = cached
                return {**cached, "stale": True, "error": str(exc)}
            return {"fetched_at": 0, "models": {}, "stale": True, "error": str(exc)}
        snap = {"fetched_at": time.time(), "models": models}
        write_json_atomic(get_settings().pricing_cache_path, snap)
        _MEMO = snap
        return {**snap, "stale": False, "error": None}


def reset_memo() -> None:
    global _MEMO
    _MEMO = None


def get(model_id: str) -> ModelPrice | None:
    m = snapshot()["models"].get(model_id)
    return ModelPrice(**m) if m else None


def price_per_token(model_id: str) -> float | None:
    m = get(model_id)
    return m.price_per_token if m else None


def list_embedding_models() -> list[ModelPrice]:
    models = [ModelPrice(**m) for m in snapshot()["models"].values() if m["is_embedding"]]
    return sorted(models, key=lambda m: m.id)


def cost_for_tokens(model_id: str, tokens: int) -> float | None:
    p = price_per_token(model_id)
    return None if p is None else p * tokens


def estimate_tokens(texts: list[str]) -> int:
    """~4 characters per token — the same heuristic the embedding pipeline used."""
    return max(1, sum(len(t or "") for t in texts) // 4)

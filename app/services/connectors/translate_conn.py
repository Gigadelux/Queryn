"""translate_conn — the one library the engine uses to reach the outside world.

Everything outside `services/connectors/` (migrator, estimator, drift test,
setup wizard, controllers) imports *only this module*. It wraps:

    vector stores   QdrantConn | WeaviateConn  →  TranslateConn
    providers       OpenRouterConn             →  embedder_for(provider)
    adapters        OnnxAdapterRunner          →  adapter_for(pair_id)

and adds the crash/outage discipline in one place: every store call is retried
with exponential backoff + jitter, and a store that stays down raises
`StoreUnavailable` (→ the migrator pauses the job instead of failing it).
Provider errors are re-exported so callers catch one family of exceptions.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Iterator
from typing import Any, TypeVar

import numpy as np

from core.config import get_settings
from core.connectors.base import CollectionInfo, VectorBatch
from core.models import Connection, Provider
from services.connectors.openrouter_conn import (  # re-exported
    EmbedResult,
    OpenRouterConn,
    ProviderError,
    ProviderFatal,
    ProviderUnavailable,
)

__all__ = [
    "TranslateConn", "StoreUnavailable", "StoreError", "CollectionLimitReached",
    "is_collection_limit", "CollectionInfo", "VectorBatch",
    "embedder_for", "adapter_for", "EmbedResult", "OpenRouterConn",
    "ProviderError", "ProviderFatal", "ProviderUnavailable", "cosine_rows",
    "register_backend", "clear_backends",
]

T = TypeVar("T")


class StoreError(RuntimeError):
    """Non-retryable store problem (missing collection, dim mismatch, bad auth)."""


class StoreUnavailable(RuntimeError):
    """The store stayed unreachable through every retry — pause and resume later."""


class CollectionLimitReached(StoreError):
    """The store refuses to create another collection (plan quota, e.g. a Weaviate
    Cloud sandbox: 429 USAGE_LIMIT_EXCEEDED, limit 'collections'). Retrying can't
    help; the user must free a slot or replace the source collection in place."""


def is_collection_limit(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "usage_limit_exceeded" in text and "collection" in text


# Test / embedding hook: connection_id -> ready backend (e.g. QdrantConn(":memory:")).
_BACKENDS: dict[str, Any] = {}


def register_backend(connection_id: str, backend: Any) -> None:
    _BACKENDS[connection_id] = backend


def clear_backends() -> None:
    _BACKENDS.clear()


def _is_transient(exc: Exception) -> bool:
    if isinstance(exc, (ValueError, KeyError, StoreError)):
        return False
    if is_collection_limit(exc):             # a quota, not an outage: don't retry
        return False
    text = f"{type(exc).__name__} {exc}".lower()
    if any(s in text for s in ("not found", "doesn't exist", "does not exist",
                               "unauthorized", "forbidden", "401", "403", "404")):
        return False
    return True


class TranslateConn:
    """Uniform, retrying facade over one vector-store backend."""

    def __init__(self, backend: Any, *, attempts: int | None = None,
                 base_s: float | None = None, max_s: float | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 should_abort: Callable[[], bool] | None = None) -> None:
        s = get_settings()
        self.backend = backend
        self.kind: str = getattr(backend, "kind", "unknown")
        self.attempts = attempts if attempts is not None else s.retry_attempts
        self._base = base_s if base_s is not None else s.retry_base_s
        self._max = max_s if max_s is not None else s.retry_max_s
        self._sleep = sleep
        self._abort = should_abort or (lambda: False)
        self._owned = True

    @classmethod
    def from_connection(cls, conn: Connection, api_key: str | None = None,
                        **kw: Any) -> "TranslateConn":
        if conn.id in _BACKENDS:
            inst = cls(_BACKENDS[conn.id], **kw)
            inst._owned = False
            return inst
        if api_key is None:
            from core import connections as connections_store

            api_key = connections_store.api_key(conn)
        if conn.kind == "qdrant":
            from services.connectors.qdrant_conn import QdrantConn

            try:
                return cls(QdrantConn(conn.url, api_key), **kw)
            except RuntimeError as exc:          # client library missing: setup, not outage
                raise StoreError(str(exc)) from exc
        if conn.kind == "weaviate":
            from services.connectors.weaviate_conn import WeaviateConn

            try:
                backend = WeaviateConn(conn.url, api_key)
            except RuntimeError as exc:
                if "isn't installed" in str(exc):
                    raise StoreError(str(exc)) from exc
                raise StoreUnavailable(f"cannot reach Weaviate at {conn.url}: {exc}") from exc
            except Exception as exc:
                raise StoreUnavailable(f"cannot reach Weaviate at {conn.url}: {exc}") from exc
            return cls(backend, **kw)
        raise StoreError(f"unsupported vector store {conn.kind!r}")

    # ---- retry core -------------------------------------------------------

    def _call(self, what: str, fn: Callable[[], T]) -> T:
        last: Exception | None = None
        for attempt in range(max(1, self.attempts)):
            if self._abort():
                raise StoreUnavailable(f"{what}: aborted")
            try:
                return fn()
            except Exception as exc:  # noqa: BLE001 — classified below
                if is_collection_limit(exc):
                    raise CollectionLimitReached(f"{what}: {exc}") from exc
                if not _is_transient(exc):
                    raise StoreError(f"{what}: {exc}") from exc
                last = exc
                if attempt < self.attempts - 1:
                    wait = min(self._max, self._base * (2 ** attempt))
                    self._sleep(wait * (0.5 + random.random() / 2))
        raise StoreUnavailable(f"{self.kind} unavailable during {what}: {last}")

    # ---- uniform surface ------------------------------------------------

    def ping(self) -> bool:
        try:
            return bool(self.backend.ping())
        except Exception:
            return False

    def list_collections(self) -> list[CollectionInfo]:
        return self._call("list collections", self.backend.list_collections)

    def exists(self, collection: str) -> bool:
        return self._call("check collection", lambda: self.backend.exists(collection))

    def count(self, collection: str) -> int:
        return self._call("count", lambda: self.backend.count(collection))

    def dim(self, collection: str) -> int | None:
        return self._call("read dim", lambda: self.backend.dim(collection))

    def sample_payloads(self, collection: str, field: str, n: int = 200) -> list[str]:
        return self._call("sample payloads",
                          lambda: self.backend.sample_payloads(collection, field, n))

    def read_page(self, collection: str, *, cursor: Any, batch_size: int,
                  text_field: str | None) -> VectorBatch | None:
        """One page starting at `cursor`, with retry. None = no more rows."""
        def page() -> VectorBatch | None:
            gen = self.backend.iter_batches(collection, cursor=cursor,
                                            batch_size=lambda: batch_size,
                                            text_field=text_field)
            try:
                return next(gen, None)
            finally:
                gen.close()
        return self._call("read batch", page)

    def iter_batches(self, collection: str, *, cursor: Any,
                     batch_size: Callable[[], int],
                     text_field: str | None) -> Iterator[VectorBatch]:
        """Pages until exhausted. `batch_size` is re-read before every page, so
        the job dock's ×2 / ÷2 takes effect on the very next batch."""
        cur = cursor
        while True:
            batch = self.read_page(collection, cursor=cur, batch_size=batch_size(),
                                   text_field=text_field)
            if batch is None or not batch.ids:
                return
            yield batch
            if batch.next_cursor is None:
                return
            cur = batch.next_cursor

    def ensure_collection(self, name: str, dim: int) -> None:
        self._call("create target collection", lambda: self.backend.ensure_collection(name, dim))

    def upsert(self, collection: str, batch: VectorBatch) -> None:
        self._call("write batch", lambda: self.backend.upsert(collection, batch))

    def fetch(self, collection: str, ids: list[str]) -> dict[str, np.ndarray]:
        return self._call("fetch vectors", lambda: self.backend.fetch(collection, ids))

    def fetch_payload(self, collection: str, point: str) -> dict | None:
        return self._call("fetch payload", lambda: self.backend.fetch_payload(collection, point))

    def delete_collection(self, name: str) -> None:
        self._call("delete collection", lambda: self.backend.delete_collection(name))

    def replace_collection(self, name: str, dim: int) -> None:
        """Drop `name` and recreate it empty for `dim`-d vectors, keeping what the
        backend can keep (Weaviate: property schema). Used by in-place replacement."""
        def go() -> None:
            if hasattr(self.backend, "replace_collection"):
                self.backend.replace_collection(name, dim)
            else:
                self.backend.delete_collection(name)
                self.backend.ensure_collection(name, dim)
        self._call("replace collection", go)

    def close(self) -> None:
        if self._owned:
            try:
                self.backend.close()
            except Exception:
                pass

    def __enter__(self) -> "TranslateConn":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


# ---- providers / adapters ---------------------------------------------------

# Test hook: provider_id -> embedder (anything with .embed(texts, model_id)).
_EMBEDDERS: dict[str, Any] = {}


def register_embedder(provider_id: str, embedder: Any) -> None:
    _EMBEDDERS[provider_id] = embedder


def clear_embedders() -> None:
    _EMBEDDERS.clear()


def embedder_for(provider: Provider, *, should_abort: Callable[[], bool] | None = None
                 ) -> OpenRouterConn:
    if provider.id in _EMBEDDERS:
        return _EMBEDDERS[provider.id]
    if provider.kind != "openrouter":
        raise ProviderFatal(f"provider kind {provider.kind!r} is not supported yet")
    from core import providers as providers_store

    s = get_settings()
    return OpenRouterConn(
        providers_store.api_key(provider) or "",
        provider.base_url,
        attempts=s.retry_attempts,
        backoff_base_s=s.retry_base_s,
        backoff_max_s=s.retry_max_s,
        should_abort=should_abort,
    )


def adapter_for(pair_id: str):
    from core.adapters.onnx import OnnxAdapterRunner

    return OnnxAdapterRunner(get_settings().adapter_dir(pair_id))


def cosine_rows(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Row-wise cosine similarity of two (n, d) arrays."""
    a = np.asarray(a, dtype=np.float32)
    b = np.asarray(b, dtype=np.float32)
    na = np.linalg.norm(a, axis=1) + 1e-12
    nb = np.linalg.norm(b, axis=1) + 1e-12
    return (a * b).sum(axis=1) / (na * nb)

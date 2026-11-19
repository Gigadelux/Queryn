"""Test doubles. These replace the old demo mocks (MockVectorStore /
MockAdapterRunner), which now exist only here.

* FakeVectorStore  — in-memory store implementing the connector Protocol, with
                     injectable outages (`fail_next`) to exercise retry/pause
* FakeEmbedder     — deterministic text → vector (sha256-seeded), with
                     injectable outages / drift
* make_onnx_adapter — writes a real tiny ONNX linear adapter + config.json
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np

from core.connectors.base import CollectionInfo, VectorBatch
from services.connectors.openrouter_conn import EmbedResult, ProviderUnavailable


# The exact error a Weaviate Cloud sandbox returns for a second collection.
COLLECTION_LIMIT_429 = (
    "Collection may not have been created properly.! Unexpected status code: 429, with "
    "response body: {'errorCode': 'USAGE_LIMIT_EXCEEDED', 'limit': 'collections', "
    "'message': 'collections count limit of 1 reached for this instance.', 'value': 1}.")


class Outage(ConnectionError):
    """Simulated transient network failure."""


class FakeVectorStore:
    kind = "fake"

    def __init__(self) -> None:
        self.colls: dict[str, dict[str, tuple[np.ndarray, dict]]] = {}
        self.dims: dict[str, int] = {}
        self.fail_next = 0          # next N calls raise Outage
        self.fail_on: set[str] = set()   # only fail these methods (empty = any)
        self.calls: list[str] = []
        self.max_collections: int | None = None   # simulate a plan's collection quota

    def _maybe_fail(self, what: str) -> None:
        self.calls.append(what)
        if self.fail_next > 0 and (not self.fail_on or what in self.fail_on):
            self.fail_next -= 1
            raise Outage(f"simulated outage in {what}")

    # seed helper
    def add(self, collection: str, vectors: np.ndarray, payloads: list[dict] | None = None,
            ids: list[str] | None = None) -> None:
        self.dims.setdefault(collection, vectors.shape[1])
        c = self.colls.setdefault(collection, {})
        ids = ids or [str(len(c) + i) for i in range(len(vectors))]
        for i, v in enumerate(vectors):
            c[ids[i]] = (np.asarray(v, np.float32), (payloads or [{}] * len(vectors))[i])

    def ping(self) -> bool:
        return True

    def exists(self, collection: str) -> bool:
        self._maybe_fail("exists")
        return collection in self.colls

    def count(self, collection: str) -> int:
        self._maybe_fail("count")
        return len(self.colls[collection])

    def dim(self, collection: str) -> int | None:
        self._maybe_fail("dim")
        return self.dims.get(collection)

    def list_collections(self) -> list[CollectionInfo]:
        return [CollectionInfo(n, len(c), self.dims.get(n)) for n, c in self.colls.items()]

    def sample_payloads(self, collection: str, field: str, n: int = 200) -> list[str]:
        out = []
        for _, (_, p) in list(self.colls[collection].items())[:n]:
            if p.get(field):
                out.append(str(p[field]))
        return out

    def _sorted_ids(self, collection: str) -> list[str]:
        return sorted(self.colls[collection], key=lambda x: (len(x), x))

    def iter_batches(self, collection: str, *, cursor: Any, batch_size: Callable[[], int],
                     text_field: str | None) -> Iterator[VectorBatch]:
        ids = self._sorted_ids(collection)
        pos = int(cursor or 0)
        while pos < len(ids):
            self._maybe_fail("read")
            n = max(1, int(batch_size()))
            chunk = ids[pos:pos + n]
            rows = [self.colls[collection][i] for i in chunk]
            nxt = pos + n if pos + n < len(ids) else None
            yield VectorBatch(
                ids=list(chunk),
                vectors=np.stack([r[0] for r in rows]),
                texts=[r[1].get(text_field) if text_field else None for r in rows],
                payloads=[dict(r[1]) for r in rows],
                next_cursor=nxt,
            )
            if nxt is None:
                return
            pos = nxt

    def ensure_collection(self, name: str, dim: int) -> None:
        self._maybe_fail("ensure")
        if name in self.colls and self.dims.get(name) not in (None, dim):
            raise ValueError("dim mismatch")
        if (name not in self.colls and self.max_collections is not None
                and len(self.colls) >= self.max_collections):
            raise RuntimeError(COLLECTION_LIMIT_429)
        self.colls.setdefault(name, {})
        self.dims[name] = dim

    def upsert(self, collection: str, batch: VectorBatch) -> None:
        self._maybe_fail("upsert")
        c = self.colls.setdefault(collection, {})
        for i, oid in enumerate(batch.ids):
            c[oid] = (np.asarray(batch.vectors[i], np.float32),
                      (batch.payloads or [{}] * len(batch.ids))[i])

    def fetch(self, collection: str, ids: list[str]) -> dict[str, np.ndarray]:
        c = self.colls.get(collection, {})
        return {i: c[i][0] for i in ids if i in c}

    def fetch_payload(self, collection: str, point: str) -> dict | None:
        row = self.colls.get(collection, {}).get(point)
        return dict(row[1]) if row else None

    def delete_collection(self, name: str) -> None:
        self.colls.pop(name, None)
        self.dims.pop(name, None)

    def close(self) -> None:
        pass


def text_vector(text: str, dim: int, salt: str = "") -> np.ndarray:
    seed = int.from_bytes(hashlib.sha256((salt + text).encode()).digest()[:8], "big")
    v = np.random.default_rng(seed).standard_normal(dim).astype(np.float32)
    return v / (np.linalg.norm(v) + 1e-12)


class FakeEmbedder:
    """Deterministic embedder. `drift` adds noise of that scale (to test the drift
    verdicts); `fail_next` raises ProviderUnavailable for the next N calls."""

    def __init__(self, dim: int = 8, *, price_per_token: float = 1e-8) -> None:
        self.dim = dim
        self.drift = 0.0
        self.fail_next = 0
        self.calls = 0
        self.price = price_per_token

    def embed(self, texts: list[str], model_id: str) -> EmbedResult:
        self.calls += 1
        if self.fail_next > 0:
            self.fail_next -= 1
            raise ProviderUnavailable("simulated provider outage")
        vecs = np.stack([text_vector(t, self.dim, model_id) for t in texts])
        if self.drift:
            rng = np.random.default_rng(self.calls)
            vecs = vecs + rng.standard_normal(vecs.shape).astype(np.float32) * self.drift
            vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
        tokens = sum(len(t) for t in texts) // 4
        return EmbedResult(vecs.astype(np.float32), tokens, tokens * self.price)


def make_onnx_adapter(dest: Path, pair_id: str, in_dim: int, out_dim: int,
                      *, seed: int = 0) -> np.ndarray:
    """Write a real ONNX MatMul adapter (+ config.json) and return its weight."""
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    w = np.random.default_rng(seed).standard_normal((in_dim, out_dim)).astype(np.float32)
    graph = helper.make_graph(
        [helper.make_node("MatMul", ["source_embedding", "W"], ["target_embedding"])],
        "adapter",
        [helper.make_tensor_value_info("source_embedding", TensorProto.FLOAT, [None, in_dim])],
        [helper.make_tensor_value_info("target_embedding", TensorProto.FLOAT, [None, out_dim])],
        initializer=[numpy_helper.from_array(w, "W")],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    model.ir_version = 9
    dest.mkdir(parents=True, exist_ok=True)
    onnx.save(model, dest / "model.onnx")
    (dest / "config.json").write_text(json.dumps({
        "pair_id": pair_id, "best_test_cos": 0.9,
        "io": {"input_name": "source_embedding", "output_name": "target_embedding",
               "input_dim": in_dim, "output_dim": out_dim},
    }))
    return w

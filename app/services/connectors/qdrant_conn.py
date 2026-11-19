"""Qdrant connector (qdrant-client).

Reads with `scroll` (stable order by point id, opaque `next_page_offset` cursor),
writes with idempotent `upsert` keyed on the *same* point ids, so replaying a
batch after a crash rewrites rather than duplicates. Payloads are copied across
so the migrated collection is a drop-in replacement.

`url=":memory:"` gives an in-process store (tests); `url="file:///path"` an
embedded on-disk store (no server needed, one process at a time).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import numpy as np

from core.connectors.base import CollectionInfo, VectorBatch


def _point_id(raw: str) -> int | str:
    return int(raw) if raw.isdigit() else raw


def _extract_vector(vec: Any, name: str | None) -> list[float] | None:
    if vec is None:
        return None
    if isinstance(vec, dict):
        if not vec:
            return None
        return vec.get(name) if name else next(iter(vec.values()))
    return vec


class QdrantConn:
    kind = "qdrant"

    def __init__(self, url: str, api_key: str | None = None, *,
                 vector_name: str | None = None, timeout: int = 60) -> None:
        try:
            from qdrant_client import QdrantClient
        except ImportError as exc:
            import sys

            raise RuntimeError(
                "the qdrant-client package isn't installed in the Python running Queryn "
                f"({sys.executable}). Start the engine from app/ with `uv run uvicorn main:app` "
                "(or `uv sync` first) so it uses the app's virtualenv.") from exc

        if url and url != ":memory:" and "://" not in url:
            # bare host: Qdrant Cloud is https, anything else defaults to http
            url = f"{'https' if 'cloud.qdrant.io' in url else 'http'}://{url}"
        if url == ":memory:":
            self._client = QdrantClient(location=":memory:")
        elif url.startswith("file://"):
            # Embedded on-disk Qdrant (no server, no Docker). Single-process only.
            self._client = QdrantClient(path=url[len("file://"):])
        else:
            self._client = QdrantClient(url=url, api_key=api_key or None, timeout=timeout)
        self.vector_name = vector_name

    # ---- inspection -------------------------------------------------------

    def ping(self) -> bool:
        try:
            self._client.get_collections()
            return True
        except Exception:
            return False

    def _vector_params(self, collection: str):
        params = self._client.get_collection(collection).config.params.vectors
        if isinstance(params, dict):
            if not params:
                return None
            return params.get(self.vector_name) if self.vector_name else next(iter(params.values()))
        return params

    def dim(self, collection: str) -> int | None:
        try:
            params = self._vector_params(collection)
        except Exception:
            return None
        return int(params.size) if params is not None else None

    def count(self, collection: str) -> int:
        return int(self._client.count(collection, exact=True).count)

    def list_collections(self) -> list[CollectionInfo]:
        out = []
        for c in self._client.get_collections().collections:
            try:
                n = self.count(c.name)
            except Exception:
                n = 0
            out.append(CollectionInfo(name=c.name, count=n, dim=self.dim(c.name)))
        return sorted(out, key=lambda c: c.name)

    def exists(self, collection: str) -> bool:
        return bool(self._client.collection_exists(collection))

    def sample_payloads(self, collection: str, field: str, n: int = 200) -> list[str]:
        points, _ = self._client.scroll(collection, limit=n, with_payload=[field],
                                        with_vectors=False)
        return [str(p.payload.get(field)) for p in points
                if p.payload and p.payload.get(field)]

    # ---- read / write -------------------------------------------------------

    def iter_batches(
        self,
        collection: str,
        *,
        cursor: Any,
        batch_size: Callable[[], int],
        text_field: str | None,
    ) -> Iterator[VectorBatch]:
        offset = cursor
        while True:
            points, next_offset = self._client.scroll(
                collection,
                limit=max(1, int(batch_size())),
                offset=offset,
                with_payload=True,
                with_vectors=[self.vector_name] if self.vector_name else True,
            )
            if not points:
                return
            ids, vecs, texts, payloads = [], [], [], []
            for p in points:
                v = _extract_vector(p.vector, self.vector_name)
                if v is None:
                    continue
                ids.append(str(p.id))
                vecs.append(v)
                payload = dict(p.payload or {})
                payloads.append(payload)
                texts.append(str(payload[text_field]) if text_field and payload.get(text_field)
                             else None)
            yield VectorBatch(
                ids=ids,
                vectors=np.asarray(vecs, dtype=np.float32).reshape(len(ids), -1),
                texts=texts,
                payloads=payloads,
                next_cursor=next_offset,
            )
            if next_offset is None:
                return
            offset = next_offset

    def ensure_collection(self, name: str, dim: int) -> None:
        from qdrant_client.models import Distance, VectorParams

        if self.exists(name):
            have = self.dim(name)
            if have is not None and have != dim:
                raise ValueError(
                    f"target collection {name!r} exists with dim {have}, need {dim}")
            return
        params = VectorParams(size=int(dim), distance=Distance.COSINE)
        vectors = {self.vector_name: params} if self.vector_name else params
        self._client.create_collection(name, vectors_config=vectors)

    def upsert(self, collection: str, batch: VectorBatch) -> None:
        from qdrant_client.models import PointStruct

        payloads = batch.payloads or [{} for _ in batch.ids]
        points = [
            PointStruct(
                id=_point_id(pid),
                vector={self.vector_name: vec.tolist()} if self.vector_name else vec.tolist(),
                payload=payload,
            )
            for pid, vec, payload in zip(batch.ids, batch.vectors, payloads)
        ]
        self._client.upsert(collection, points=points, wait=True)

    def fetch(self, collection: str, ids: list[str]) -> dict[str, np.ndarray]:
        if not ids:
            return {}
        pts = self._client.retrieve(collection, ids=[_point_id(i) for i in ids],
                                    with_vectors=True, with_payload=False)
        out = {}
        for p in pts:
            v = _extract_vector(p.vector, self.vector_name)
            if v is not None:
                out[str(p.id)] = np.asarray(v, dtype=np.float32)
        return out

    def fetch_payload(self, collection: str, point: str) -> dict | None:
        pts = self._client.retrieve(collection, ids=[_point_id(point)], with_payload=True,
                                    with_vectors=False)
        return dict(pts[0].payload or {}) if pts else None

    def delete_collection(self, name: str) -> None:
        if self.exists(name):
            self._client.delete_collection(name)

    def replace_collection(self, name: str, dim: int) -> None:
        self.delete_collection(name)
        self.ensure_collection(name, dim)

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass

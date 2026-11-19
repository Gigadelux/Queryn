"""Weaviate connector (weaviate-client v4).

Reads with the cursor API (`fetch_objects(after=<uuid>)`, stable UUID order),
writes with the batch API keyed on the *same* UUIDs (insert-or-replace), so a
replayed batch after a crash is idempotent. Target collections are created with
self-provided vectors (no server-side vectorizer).

Weaviate class names must start with an uppercase letter — `class_name()`
normalises user input ("docs__bge-m3" -> "Docs__bge_m3").
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import urlparse

import numpy as np

from core.connectors.base import CollectionInfo, VectorBatch


def class_name(name: str) -> str:
    clean = re.sub(r"[^0-9A-Za-z_]", "_", name.strip()) or "Queryn"
    if not clean[0].isalpha():
        clean = "C" + clean
    return clean[0].upper() + clean[1:]


def _vector_of(obj: Any, name: str | None) -> list[float] | None:
    vec = getattr(obj, "vector", None)
    if vec is None:
        return None
    if isinstance(vec, dict):
        if not vec:
            return None
        return vec.get(name or "default") or next(iter(vec.values()))
    return vec


class WeaviateConn:
    kind = "weaviate"

    def __init__(self, url: str, api_key: str | None = None, *, grpc_port: int | None = None,
                 vector_name: str | None = None, client: Any = None) -> None:
        self.vector_name = vector_name
        if client is not None:          # injected (tests)
            self._client = client
            return
        import weaviate
        from weaviate.classes.init import Auth

        u = urlparse(url if "://" in url else f"http://{url}")
        secure = u.scheme == "https"
        host = u.hostname or "localhost"
        port = u.port or (443 if secure else 8080)
        self._client = weaviate.connect_to_custom(
            http_host=host, http_port=port, http_secure=secure,
            grpc_host=host, grpc_port=grpc_port or (443 if secure else 50051),
            grpc_secure=secure,
            auth_credentials=Auth.api_key(api_key) if api_key else None,
            skip_init_checks=False,
        )

    def _coll(self, name: str):
        return self._client.collections.get(class_name(name))

    # ---- inspection -------------------------------------------------------

    def ping(self) -> bool:
        try:
            return bool(self._client.is_ready())
        except Exception:
            return False

    def exists(self, collection: str) -> bool:
        return bool(self._client.collections.exists(class_name(collection)))

    def count(self, collection: str) -> int:
        res = self._coll(collection).aggregate.over_all(total_count=True)
        return int(res.total_count or 0)

    def dim(self, collection: str) -> int | None:
        res = self._coll(collection).query.fetch_objects(limit=1, include_vector=True)
        if not res.objects:
            return None
        v = _vector_of(res.objects[0], self.vector_name)
        return len(v) if v is not None else None

    def list_collections(self) -> list[CollectionInfo]:
        out = []
        for name in self._client.collections.list_all(simple=True):
            try:
                n = self.count(name)
                d = self.dim(name)
            except Exception:
                n, d = 0, None
            out.append(CollectionInfo(name=name, count=n, dim=d))
        return sorted(out, key=lambda c: c.name)

    def sample_payloads(self, collection: str, field: str, n: int = 200) -> list[str]:
        res = self._coll(collection).query.fetch_objects(limit=n, return_properties=[field])
        return [str(o.properties.get(field)) for o in res.objects
                if o.properties and o.properties.get(field)]

    # ---- read / write -------------------------------------------------------

    def iter_batches(
        self,
        collection: str,
        *,
        cursor: Any,
        batch_size: Callable[[], int],
        text_field: str | None,
    ) -> Iterator[VectorBatch]:
        coll = self._coll(collection)
        after = cursor
        while True:
            limit = max(1, int(batch_size()))
            res = coll.query.fetch_objects(
                limit=limit, after=after,
                include_vector=[self.vector_name] if self.vector_name else True,
            )
            objs = list(res.objects)
            if not objs:
                return
            ids, vecs, texts, payloads = [], [], [], []
            for o in objs:
                v = _vector_of(o, self.vector_name)
                if v is None:
                    continue
                ids.append(str(o.uuid))
                vecs.append(v)
                props = dict(o.properties or {})
                payloads.append(props)
                texts.append(str(props[text_field]) if text_field and props.get(text_field)
                             else None)
            last = str(objs[-1].uuid)
            nxt = last if len(objs) >= limit else None
            yield VectorBatch(
                ids=ids,
                vectors=np.asarray(vecs, dtype=np.float32).reshape(len(ids), -1),
                texts=texts,
                payloads=payloads,
                next_cursor=nxt,
            )
            if nxt is None:
                return
            after = nxt

    def ensure_collection(self, name: str, dim: int) -> None:
        if self.exists(name):
            have = self.dim(name)
            if have is not None and have != dim:
                raise ValueError(
                    f"target collection {name!r} exists with dim {have}, need {dim}")
            return
        from weaviate.classes.config import Configure, VectorDistances

        self._client.collections.create(
            class_name(name),
            vector_config=Configure.Vectors.self_provided(
                vector_index_config=Configure.VectorIndex.hnsw(
                    distance_metric=VectorDistances.COSINE),
            ),
        )

    def upsert(self, collection: str, batch: VectorBatch) -> None:
        coll = self._coll(collection)
        payloads = batch.payloads or [{} for _ in batch.ids]
        with coll.batch.fixed_size(batch_size=max(1, len(batch.ids))) as b:
            for oid, vec, props in zip(batch.ids, batch.vectors, payloads):
                b.add_object(properties=props, uuid=oid, vector=vec.tolist())
        failed = getattr(coll.batch, "failed_objects", None) or []
        if failed:
            raise RuntimeError(f"weaviate rejected {len(failed)} objects: "
                               f"{getattr(failed[0], 'message', failed[0])}")

    def fetch(self, collection: str, ids: list[str]) -> dict[str, np.ndarray]:
        coll = self._coll(collection)
        out = {}
        for oid in ids:
            o = coll.query.fetch_object_by_id(oid, include_vector=True)
            if o is None:
                continue
            v = _vector_of(o, self.vector_name)
            if v is not None:
                out[str(o.uuid)] = np.asarray(v, dtype=np.float32)
        return out

    def fetch_payload(self, collection: str, point: str) -> dict | None:
        o = self._coll(collection).query.fetch_object_by_id(point)
        return dict(o.properties or {}) if o is not None else None

    def delete_collection(self, name: str) -> None:
        if self.exists(name):
            self._client.collections.delete(class_name(name))

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass

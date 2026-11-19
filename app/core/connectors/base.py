"""Vector-store connector contract.

Real implementations live in `services/connectors/` (Qdrant, Weaviate) and are
reached only through the unified facade `services/connectors/translate_conn.py`.

Iteration is *cursor-based*, not batch-index-based: the job dock can double or
halve the batch size mid-run, so "batch 37" means nothing across a restart. The
cursor is an opaque JSON-safe value (a Qdrant scroll offset, a Weaviate `after`
UUID) persisted on the job row after every committed batch.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import numpy as np


@dataclass
class VectorBatch:
    ids: list[str]
    vectors: np.ndarray            # shape (len(ids), dim), float32
    texts: list[str | None] | None = None
    payloads: list[dict] | None = None
    next_cursor: Any = None        # cursor to resume *after* this batch; None = end


@dataclass
class CollectionInfo:
    name: str
    count: int
    dim: int | None
    extra: dict = field(default_factory=dict)


@runtime_checkable
class VectorStoreConnector(Protocol):
    def ping(self) -> bool: ...

    def list_collections(self) -> list[CollectionInfo]: ...

    def count(self, collection: str) -> int: ...

    def dim(self, collection: str) -> int | None: ...

    def sample_payloads(self, collection: str, field: str, n: int = 200) -> list[str]: ...

    def iter_batches(
        self,
        collection: str,
        *,
        cursor: Any,
        batch_size: Callable[[], int],
        text_field: str | None,
    ) -> Iterator[VectorBatch]: ...

    def ensure_collection(self, name: str, dim: int) -> None: ...

    def upsert(self, collection: str, batch: VectorBatch) -> None: ...

    def fetch(self, collection: str, ids: list[str]) -> dict[str, np.ndarray]: ...

    def fetch_payload(self, collection: str, point: str) -> dict | None: ...

    def delete_collection(self, name: str) -> None: ...

    def close(self) -> None: ...

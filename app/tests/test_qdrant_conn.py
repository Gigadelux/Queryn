import numpy as np
import pytest

from core.connectors.base import VectorBatch
from services.connectors.qdrant_conn import QdrantConn
from tests.conftest import unit


@pytest.fixture
def q():
    c = QdrantConn(":memory:")
    c.ensure_collection("src", 4)
    c.upsert("src", VectorBatch(ids=[str(i) for i in range(25)], vectors=unit(25, 4),
                                payloads=[{"text": f"doc {i}"} for i in range(25)]))
    yield c
    c.close()


def test_inspection(q):
    assert q.ping()
    assert q.count("src") == 25 and q.dim("src") == 4
    (info,) = q.list_collections()
    assert (info.name, info.count, info.dim) == ("src", 25, 4)
    assert len(q.sample_payloads("src", "text", 10)) == 10


def test_scroll_cursor_resume_covers_everything_once(q):
    seen, cursor = [], None
    # read two pages, "crash", then resume from the stored cursor with a new size
    gen = q.iter_batches("src", cursor=None, batch_size=lambda: 7, text_field="text")
    for _ in range(2):
        b = next(gen)
        seen += b.ids
        cursor = b.next_cursor
    for b in q.iter_batches("src", cursor=cursor, batch_size=lambda: 4, text_field="text"):
        seen += b.ids
    assert sorted(seen, key=int) == [str(i) for i in range(25)]
    assert len(seen) == len(set(seen))


def test_upsert_is_idempotent(q):
    q.ensure_collection("dst", 3)
    batch = VectorBatch(ids=["1", "2"], vectors=unit(2, 3), payloads=[{}, {}])
    q.upsert("dst", batch)
    q.upsert("dst", batch)
    assert q.count("dst") == 2
    got = q.fetch("dst", ["1", "2"])
    assert np.allclose(got["1"], batch.vectors[0], atol=1e-6)


def test_ensure_collection_dim_mismatch(q):
    with pytest.raises(ValueError):
        q.ensure_collection("src", 8)


def test_uuid_ids(q):
    import uuid

    q.ensure_collection("u", 2)
    uid = str(uuid.uuid4())
    q.upsert("u", VectorBatch(ids=[uid], vectors=unit(1, 2)))
    assert uid in q.fetch("u", [uid])

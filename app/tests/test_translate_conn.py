import pytest

from services.connectors import translate_conn as tc
from services.connectors.qdrant_conn import QdrantConn
from tests.conftest import unit
from tests.fakes import FakeVectorStore


def _seed(backend, n=10):
    backend.ensure_collection("src", 4)
    backend.upsert("src", tc.VectorBatch(ids=[str(i) for i in range(n)], vectors=unit(n, 4),
                                         payloads=[{"text": f"t{i}"} for i in range(n)]))


@pytest.mark.parametrize("make", [FakeVectorStore, lambda: QdrantConn(":memory:")],
                         ids=["fake", "qdrant"])
def test_same_contract_on_every_backend(make):
    store = tc.TranslateConn(make(), sleep=lambda s: None)
    _seed(store.backend)
    assert store.count("src") == 10 and store.dim("src") == 4
    sizes = iter([3, 5, 100])
    ids = [i for b in store.iter_batches("src", cursor=None, batch_size=lambda: next(sizes),
                                         text_field="text") for i in b.ids]
    assert sorted(ids, key=int) == [str(i) for i in range(10)]


def test_transient_errors_are_retried():
    fake = FakeVectorStore()
    _seed(fake)
    fake.fail_next = 2
    store = tc.TranslateConn(fake, attempts=3, sleep=lambda s: None)
    assert store.count("src") == 10


def test_persistent_outage_raises_unavailable():
    fake = FakeVectorStore()
    _seed(fake)
    fake.fail_next = 99
    store = tc.TranslateConn(fake, attempts=3, sleep=lambda s: None)
    with pytest.raises(tc.StoreUnavailable):
        store.count("src")


def test_config_errors_are_not_retried():
    fake = FakeVectorStore()
    store = tc.TranslateConn(fake, attempts=5, sleep=lambda s: None)
    with pytest.raises(tc.StoreError):
        store.count("missing")                     # KeyError → StoreError, 1 call
    assert fake.calls.count("count") == 1


def test_from_connection_dispatch(fake_store, qdrant_mem):
    conn, fake = fake_store
    assert tc.TranslateConn.from_connection(conn).backend is fake
    qconn, qbackend = qdrant_mem
    assert tc.TranslateConn.from_connection(qconn).backend is qbackend


def test_embedder_for_rejects_other_kinds(registry):
    from core.models import Provider

    with pytest.raises(tc.ProviderFatal):
        tc.embedder_for(Provider(id="x", kind="azure", nickname="n", base_url="", secret_ref=""))


def test_cosine_rows():
    a = unit(5, 6)
    assert pytest.approx(tc.cosine_rows(a, a).tolist(), abs=1e-5) == [1.0] * 5

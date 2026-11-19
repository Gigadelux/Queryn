"""WeaviateConn against a mocked client boundary (+ an opt-in live test)."""

import os
import uuid
from types import SimpleNamespace

import numpy as np
import pytest

from core.connectors.base import VectorBatch
from services.connectors.weaviate_conn import WeaviateConn, class_name
from tests.conftest import unit


class _Query:
    def __init__(self, store):
        self.store = store

    def fetch_objects(self, limit=None, after=None, include_vector=False, return_properties=None):
        ids = sorted(self.store)
        if after is not None:
            ids = [i for i in ids if i > after]
        objs = [SimpleNamespace(uuid=i, properties=self.store[i][1],
                                vector={"default": self.store[i][0]}) for i in ids[:limit]]
        return SimpleNamespace(objects=objs)

    def fetch_object_by_id(self, oid, include_vector=False):
        if oid not in self.store:
            return None
        return SimpleNamespace(uuid=oid, vector={"default": self.store[oid][0]},
                               properties=self.store[oid][1])


class _Batch:
    def __init__(self, store):
        self.store = store
        self.failed_objects = []

    def fixed_size(self, batch_size):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def add_object(self, properties, uuid, vector):
        self.store[str(uuid)] = (vector, properties)


class _Coll:
    def __init__(self):
        self.store = {}
        self.query = _Query(self.store)
        self.batch = _Batch(self.store)
        self.aggregate = SimpleNamespace(
            over_all=lambda total_count: SimpleNamespace(total_count=len(self.store)))


class FakeWeaviateClient:
    def __init__(self):
        self.colls = {}
        self.collections = self

    def is_ready(self):
        return True

    def exists(self, name):
        return name in self.colls

    def get(self, name):
        return self.colls.setdefault(name, _Coll())

    def create(self, name, **kw):
        self.colls[name] = _Coll()

    def delete(self, name):
        self.colls.pop(name, None)

    def list_all(self, simple=True):
        return {n: None for n in self.colls}

    def close(self):
        pass


@pytest.fixture
def w():
    conn = WeaviateConn("http://x", client=FakeWeaviateClient())
    conn.ensure_collection("docs", 4)
    ids = [str(uuid.UUID(int=i)) for i in range(1, 12)]
    conn.upsert("docs", VectorBatch(ids=ids, vectors=unit(11, 4),
                                    payloads=[{"text": f"t{i}"} for i in range(11)]))
    return conn


def test_class_name_normalisation():
    assert class_name("docs__bge-m3") == "Docs__bge_m3"
    assert class_name("1abc")[0].isupper()


def test_counts_and_dim(w):
    assert w.ping() and w.count("docs") == 11 and w.dim("docs") == 4
    assert [c.name for c in w.list_collections()] == ["Docs"]


def test_cursor_iteration_and_resume(w):
    gen = w.iter_batches("docs", cursor=None, batch_size=lambda: 4, text_field="text")
    first = next(gen)
    assert len(first.ids) == 4 and first.texts[0] == "t0"
    rest = [i for b in w.iter_batches("docs", cursor=first.next_cursor,
                                      batch_size=lambda: 3, text_field="text") for i in b.ids]
    assert len(first.ids) + len(rest) == 11 and not set(first.ids) & set(rest)


def test_fetch_and_upsert_idempotent(w):
    oid = str(uuid.UUID(int=1))
    before = w.count("docs")
    w.upsert("docs", VectorBatch(ids=[oid], vectors=unit(1, 4, seed=9), payloads=[{}]))
    assert w.count("docs") == before
    assert np.allclose(w.fetch("docs", [oid])[oid], unit(1, 4, seed=9)[0])


@pytest.mark.integration
@pytest.mark.skipif(not os.environ.get("QUERYN_TEST_WEAVIATE_URL"),
                    reason="set QUERYN_TEST_WEAVIATE_URL to run against a live Weaviate")
def test_live_weaviate_roundtrip():
    conn = WeaviateConn(os.environ["QUERYN_TEST_WEAVIATE_URL"])
    name = "QuerynTest_" + uuid.uuid4().hex[:6]
    try:
        conn.ensure_collection(name, 3)
        ids = [str(uuid.uuid4()) for _ in range(5)]
        conn.upsert(name, VectorBatch(ids=ids, vectors=unit(5, 3), payloads=[{}] * 5))
        assert conn.count(name) == 5
    finally:
        conn.delete_collection(name)
        conn.close()


# The exact 422 a Weaviate Cloud sandbox returned for the client's default hnsw.
_SANDBOX_422 = ("Collection may not have been created properly.! Unexpected status code: 422, "
                "with response body: {'allowed': ['hfresh'], 'error': None, 'errorCode': "
                "'CONFIG_NOT_ALLOWED', 'message': 'hnsw is not allowed for vector_index_type. "
                "Allowed values: hfresh. If you have not explicitly set vectorIndexType=hnsw, your "
                "client version is out of date — please update to the latest.', 'restriction': "
                "'vector_index_type', 'value': 'hnsw'}.")


def test_allowed_index_types_parsed_from_sandbox_error():
    from services.connectors.weaviate_conn import _allowed_index_types

    assert _allowed_index_types(Exception(_SANDBOX_422)) == ["hfresh"]
    assert _allowed_index_types(Exception("some other failure")) == []


def test_collection_creation_falls_back_to_allowed_index():
    class OnlyHfresh(FakeWeaviateClient):
        def __init__(self):
            super().__init__()
            self.attempts = []

        def create(self, name, vector_config=None, **kw):
            index = vector_config._to_dict()["vectorIndexType"]
            self.attempts.append(index)
            if index != "hfresh":
                raise RuntimeError(_SANDBOX_422)
            super().create(name)

    client = OnlyHfresh()
    WeaviateConn("http://x", client=client).ensure_collection("docs__bge-m3", 4)
    assert client.attempts == ["hnsw", "hfresh"] and "Docs__bge_m3" in client.colls


def test_unrelated_creation_errors_still_raise():
    class Broken(FakeWeaviateClient):
        def create(self, name, **kw):
            raise RuntimeError("401 unauthorized")

    with pytest.raises(RuntimeError, match="401"):
        WeaviateConn("http://x", client=Broken()).ensure_collection("docs", 4)


def test_bare_cloud_host_uses_weaviate_cloud(monkeypatch):
    """Regression: a Weaviate Cloud host saved without https:// was dialled as
    plain http on :8080 / gRPC :50051."""
    import weaviate

    from services.connectors.weaviate_conn import normalize_url

    host = "c3veug6fuercixk3iw26nqqiyga.c0.eu-central-1.aws.weaviate.cloud"
    assert normalize_url(host) == f"https://{host}"
    assert normalize_url("localhost:8080") == "http://localhost:8080"
    calls = {}
    monkeypatch.setattr(weaviate, "connect_to_weaviate_cloud",
                        lambda cluster_url, auth_credentials: calls.update(url=cluster_url) or FakeWeaviateClient())
    monkeypatch.setattr(weaviate, "connect_to_custom",
                        lambda **kw: pytest.fail("cloud host must not use connect_to_custom"))
    WeaviateConn(host, "key")
    assert calls["url"] == f"https://{host}"


def test_missing_client_library_is_a_clear_setup_error(monkeypatch, registry):
    import builtins

    from core import connections
    from services.connectors import translate_conn as tc

    real_import = builtins.__import__

    def no_weaviate(name, *a, **kw):
        if name == "weaviate" or name.startswith("weaviate."):
            raise ImportError("No module named 'weaviate'")
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", no_weaviate)
    conn = connections.create(kind="weaviate", nickname="cloud", url="x.weaviate.cloud")
    with pytest.raises(tc.StoreError, match="isn't installed in the Python running Queryn"):
        tc.TranslateConn.from_connection(conn)

"""End-to-end migration runs on real in-memory Qdrant and the fake store."""

import json

import numpy as np
import pytest

from core.models import Control, JobMode, JobStatus
from core.progress import tail
from services.connectors import translate_conn as tc
from services.migrator import Migrator
from tests.conftest import unit
from tests.fakes import text_vector

SRC_MODEL = "openai/text-embedding-3-small"
TGT_MODEL = "baai/bge-m3"
N = 137


def _seed(backend, n=N, dim=6):
    backend.ensure_collection("docs", dim)
    backend.upsert("docs", tc.VectorBatch(
        ids=[str(i) for i in range(n)], vectors=unit(n, dim, seed=1),
        payloads=[{"text": f"chunk number {i}", "k": i} for i in range(n)]))


def _job(registry, conn, provider=None, mode=JobMode.ADAPTER, pair="te3-small_to_bge-m3",
         batch=16):
    return registry.create_job(
        source_model=SRC_MODEL, target_model=TGT_MODEL, rows_total=0,
        adapter_pair_id=pair if mode is JobMode.ADAPTER else None, mode=mode,
        connection_id=conn.id, provider_id=provider.id if provider else None,
        source_collection="docs", target_collection="docs__bge_m3", text_field="text",
        batch_size=batch)


@pytest.fixture
def migrator(registry, settings):
    return Migrator(registry, settings, sleep=lambda s: None)


def test_adapter_job_on_qdrant(migrator, registry, qdrant_mem, provider, installed_adapter,
                               pricing_cache):
    conn, q = qdrant_mem
    p, emb = provider
    _seed(q)
    _, w = installed_adapter
    job = _job(registry, conn, p)
    done = migrator.run_job_blocking(job.id)

    assert done.status is JobStatus.DONE, done.error
    assert done.rows_total == N and done.rows_done == N
    assert q.count("docs__bge_m3") == N
    # vectors are the real adapter output, payloads were carried across
    src = q.fetch("docs", ["5"])["5"]
    expect = src @ w
    expect /= np.linalg.norm(expect)
    assert np.allclose(q.fetch("docs__bge_m3", ["5"])["5"], expect, atol=1e-5)
    # validation really re-embedded a sample through the provider
    assert done.cos_sample is not None and emb.calls >= 1
    assert done.cost_usd > 0
    assert tail(job.id)[-1].phase == "done"


def test_crash_mid_job_resumes_from_cursor_without_dupes(migrator, registry, fake_store,
                                                         installed_adapter):
    conn, store = fake_store
    _seed(store)
    job = _job(registry, conn, batch=10)

    # Simulate a hard crash after 4 committed batches: stop reading by failing.
    store.fail_on = {"read"}
    calls = {"n": 0}
    real_iter = store.iter_batches

    def crashing_iter(*a, **kw):
        calls["n"] += 1
        if calls["n"] > 4:
            raise KeyboardInterrupt("power cut")
        return real_iter(*a, **kw)

    store.iter_batches = crashing_iter
    with pytest.raises(KeyboardInterrupt):
        migrator.run_job_blocking(job.id)
    mid = registry.get(job.id)
    assert mid.batches_done == 4 and mid.rows_done == 40 and json.loads(mid.cursor) == 40

    # restart: orphan sweep → interrupted → resume
    store.iter_batches = real_iter
    assert registry.mark_orphans_interrupted() == [job.id]
    registry.set_batch_size(job.id, 32)            # dock changed the size meanwhile
    done = migrator.run_job_blocking(job.id)
    assert done.status is JobStatus.DONE, done.error
    assert done.rows_done == N
    assert len(store.colls["docs__bge_m3"]) == N    # nothing lost, nothing duplicated


def test_store_outage_pauses_then_resumes(migrator, registry, fake_store, installed_adapter):
    conn, store = fake_store
    _seed(store)
    job = _job(registry, conn, batch=20)
    store.fail_on = {"upsert"}
    calls = {"n": 0}
    real_upsert = store.upsert

    def flaky(collection, batch):
        calls["n"] += 1
        if calls["n"] >= 3:
            store.fail_next = 99          # the store goes down for good after 2 batches
        return real_upsert(collection, batch)

    store.upsert = flaky
    paused = migrator.run_job_blocking(job.id)
    assert paused.status is JobStatus.PAUSED
    assert "unavailable" in (paused.error or "")
    assert paused.rows_done == 40           # 2 committed batches survived

    store.fail_next = 0                     # store is back
    store.upsert = real_upsert
    done = migrator.run_job_blocking(job.id)
    assert done.status is JobStatus.DONE and len(store.colls["docs__bge_m3"]) == N


def test_reembed_job_and_provider_outage(migrator, registry, fake_store, provider,
                                         pricing_cache):
    conn, store = fake_store
    p, emb = provider
    _seed(store)
    job = _job(registry, conn, p, mode=JobMode.REEMBED, batch=50)
    emb.fail_next = 1
    paused = migrator.run_job_blocking(job.id)
    assert paused.status is JobStatus.PAUSED          # provider down → pause, not fail

    done = migrator.run_job_blocking(job.id)
    assert done.status is JobStatus.DONE, done.error
    got = store.colls["docs__bge_m3"]["3"][0]
    assert np.allclose(got, text_vector("chunk number 3", 8, TGT_MODEL), atol=1e-6)
    assert done.cost_usd > 0


def test_pause_and_stop_controls_honoured(migrator, registry, fake_store, installed_adapter):
    conn, store = fake_store
    _seed(store)
    job = _job(registry, conn, batch=10)
    real_upsert = store.upsert

    def pause_after_first(collection, batch):
        real_upsert(collection, batch)
        registry.set_control(job.id, Control.PAUSE)

    store.upsert = pause_after_first
    paused = migrator.run_job_blocking(job.id)
    assert paused.status is JobStatus.PAUSED and paused.rows_done == 10

    def stop_after(collection, batch):
        real_upsert(collection, batch)
        registry.set_control(job.id, Control.STOP)

    store.upsert = stop_after
    stopped = migrator.run_job_blocking(job.id)
    assert stopped.status is JobStatus.CANCELLED and stopped.rows_done == 20


def test_missing_adapter_fails_cleanly(migrator, registry, fake_store):
    conn, store = fake_store
    _seed(store)
    job = _job(registry, conn)
    done = migrator.run_job_blocking(job.id)
    assert done.status is JobStatus.FAILED and "not downloaded" in done.error


def test_dim_mismatch_fails(migrator, registry, fake_store, installed_adapter):
    conn, store = fake_store
    _seed(store, dim=5)
    done = migrator.run_job_blocking(_job(registry, conn).id)
    assert done.status is JobStatus.FAILED and "expects 6" in done.error


def test_deprecated_target_model_still_completes(migrator, registry, qdrant_mem, provider,
                                                 installed_adapter, pricing_cache):
    """The provider no longer serves the target model (deprecated adapter): every
    vector is still translated and written, and only the optional check is skipped."""
    conn, q = qdrant_mem
    p, emb = provider
    _seed(q)

    def gone(texts, model_id):
        raise tc.ProviderFatal(f"OpenRouter 404 for {model_id}: model not found")

    emb.embed = gone
    done = migrator.run_job_blocking(_job(registry, conn, p).id)
    assert done.status is JobStatus.DONE, done.error
    assert done.rows_done == N and q.count("docs__bge_m3") == N
    assert done.cos_sample is None
    assert any("skipped cosine validation" in e.message for e in tail(done.id))

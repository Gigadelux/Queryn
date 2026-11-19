"""Store at its collection limit → pause with a blocker → user confirms →
replace the source collection's vectors in place, safely and resumably."""

import numpy as np
import pytest

from core.models import Control, JobMode, JobStatus
from services.connectors import translate_conn as tc
from services.job_control import JobControl, JobControlError
from services.migrator import BLOCKER_COLLECTION_LIMIT, Migrator
from tests.conftest import unit
from tests.fakes import COLLECTION_LIMIT_429, FakeVectorStore

N = 50


def test_exact_429_is_detected_and_not_retried():
    fake = FakeVectorStore()
    fake.max_collections = 0
    store = tc.TranslateConn(fake, attempts=5, sleep=lambda s: None)
    assert tc.is_collection_limit(Exception(COLLECTION_LIMIT_429))
    with pytest.raises(tc.CollectionLimitReached):
        store.ensure_collection("x", 4)
    assert fake.calls.count("ensure") == 1          # a quota isn't retried like an outage


@pytest.fixture
def limited(fake_store, installed_adapter):
    conn, store = fake_store
    store.add("docs", unit(N, 6, seed=3),
              payloads=[{"text": f"row {i}", "n": i} for i in range(N)],
              ids=[str(i) for i in range(N)])
    store.max_collections = 1                        # only "docs" fits
    return conn, store


def _job(registry, conn, mode=JobMode.ADAPTER, provider=None, batch=8):
    return registry.create_job(
        source_model="openai/text-embedding-3-small", target_model="baai/bge-m3",
        rows_total=N, adapter_pair_id="te3-small_to_bge-m3" if mode is JobMode.ADAPTER else None,
        mode=mode, connection_id=conn.id, provider_id=provider.id if provider else None,
        source_collection="docs", target_collection="docs__bge_m3", text_field="text",
        batch_size=batch)


@pytest.fixture
def migrator(registry, settings):
    return Migrator(registry, settings, sleep=lambda s: None)


def _blocked(migrator, registry, conn, **kw):
    job = _job(registry, conn, **kw)
    done = migrator.run_job_blocking(job.id)
    assert done.status is JobStatus.PAUSED and done.blocker == BLOCKER_COLLECTION_LIMIT
    return done


def test_limit_pauses_with_blocker_and_nothing_written(migrator, registry, limited):
    conn, store = limited
    job = _blocked(migrator, registry, conn)
    assert "collection limit" in job.error and set(store.colls) == {"docs"}
    assert store.dims["docs"] == 6                   # source untouched


def test_replace_in_place_end_to_end(migrator, registry, limited, installed_adapter, settings):
    conn, store = limited
    _, w = installed_adapter
    job = _blocked(migrator, registry, conn)
    original = {i: v.copy() for i, (v, _) in store.colls["docs"].items()}

    JobControl(registry).replace_in_place(job.id)
    queued = registry.get(job.id)
    assert queued.status is JobStatus.QUEUED and queued.replace_source
    assert queued.target_collection == "docs" and queued.blocker is None

    done = migrator.run_job_blocking(job.id)
    assert done.status is JobStatus.DONE, done.error
    assert set(store.colls) == {"docs"} and store.dims["docs"] == 8      # 6-d → 8-d
    assert len(store.colls["docs"]) == N
    for i in ("0", "17", "49"):
        vec, payload = store.colls["docs"][i]
        expect = original[i] @ w
        expect /= np.linalg.norm(expect)
        assert np.allclose(vec, expect, atol=1e-5)                    # real adapter output
        assert payload == {"text": f"row {i}", "n": int(i)}            # payload kept
    assert not (settings.job_dir(job.id) / "spool").exists()         # local copy cleaned up


def test_crash_during_write_back_resumes_from_local_copy(migrator, registry, limited, settings):
    conn, store = limited
    job = _blocked(migrator, registry, conn)
    JobControl(registry).replace_in_place(job.id)

    real_upsert = store.upsert
    calls = {"n": 0}

    def crash(collection, batch):
        calls["n"] += 1
        if calls["n"] == 3:                          # collection already dropped + 2 batches back
            raise KeyboardInterrupt("power cut")
        return real_upsert(collection, batch)

    store.upsert = crash
    with pytest.raises(KeyboardInterrupt):
        migrator.run_job_blocking(job.id)
    assert len(store.colls["docs"]) < N              # half-written right now
    assert any((settings.job_dir(job.id) / "spool").iterdir())

    store.upsert = real_upsert
    registry.mark_orphans_interrupted()
    done = migrator.run_job_blocking(job.id)
    assert done.status is JobStatus.DONE, done.error
    assert len(store.colls["docs"]) == N and store.dims["docs"] == 8   # nothing lost


def test_stop_during_write_back_becomes_pause(migrator, registry, limited):
    conn, store = limited
    job = _blocked(migrator, registry, conn)
    JobControl(registry).replace_in_place(job.id)
    real_upsert = store.upsert

    def stop_after_first(collection, batch):
        real_upsert(collection, batch)
        registry.set_control(job.id, Control.STOP)

    store.upsert = stop_after_first
    paused = migrator.run_job_blocking(job.id)
    assert paused.status is JobStatus.PAUSED            # not cancelled half-written
    store.upsert = real_upsert
    registry.requeue(job.id)
    assert migrator.run_job_blocking(job.id).status is JobStatus.DONE
    assert len(store.colls["docs"]) == N


def test_reembed_rows_without_text_abort_before_anything_is_deleted(migrator, registry, limited,
                                                                    provider):
    conn, store = limited
    p, _ = provider
    store.colls["docs"]["7"] = (store.colls["docs"]["7"][0], {"n": 7})   # no text
    job = _blocked(migrator, registry, conn, mode=JobMode.REEMBED, provider=p)
    JobControl(registry).replace_in_place(job.id)
    done = migrator.run_job_blocking(job.id)
    assert done.status is JobStatus.FAILED and "would delete them" in done.error
    assert store.dims["docs"] == 6 and len(store.colls["docs"]) == N    # untouched


def test_source_changed_during_translation_blocks_the_swap(migrator, registry, limited):
    conn, store = limited
    job = _blocked(migrator, registry, conn)
    JobControl(registry).replace_in_place(job.id)
    real_read = store.iter_batches

    def grow_after_last_page(*a, **kw):
        # another client inserts a row right after the last page was read
        for batch in real_read(*a, **kw):
            if batch.next_cursor is None and "999" not in store.colls["docs"]:
                store.colls["docs"]["999"] = (unit(1, 6)[0], {"text": "new"})
            yield batch

    store.iter_batches = grow_after_last_page
    done = migrator.run_job_blocking(job.id)
    assert done.status is JobStatus.FAILED and "changed while it was being translated" in done.error
    assert store.dims["docs"] == 6                     # nothing replaced


def test_replace_only_offered_when_blocked(registry, limited):
    conn, _ = limited
    job = _job(registry, conn)
    with pytest.raises(JobControlError):
        JobControl(registry).replace_in_place(job.id)


def test_job_page_cta_and_confirm_dialog(registry, limited, migrator):
    from fastapi.testclient import TestClient

    from main import create_app

    conn, store = limited
    job = _blocked(migrator, registry, conn)
    with TestClient(create_app(start_runner=False)) as client:
        page = client.get(f"/jobs/{job.id}").text
        assert "Your vector store is at its collection limit" in page
        assert f'data-modal-src="/jobs/{job.id}/_replace_confirm"' in page
        dialog = client.get(f"/jobs/{job.id}/_replace_confirm").text
        assert "Are you sure?" in dialog and "Yes, replace the vectors" in dialog
        assert "Cancel" in dialog and "you lose" in dialog
        r = client.post(f"/jobs/{job.id}/replace_in_place", headers={"HX-Request": "true"})
        assert r.headers["HX-Redirect"] == f"/jobs/{job.id}"
        assert registry.get(job.id).replace_source
        again = client.post(f"/jobs/{job.id}/replace_in_place", headers={"HX-Request": "true"})
        assert again.status_code == 409


def test_drift_on_a_full_store_explains_the_limit(fake_store, provider, pricing_cache):
    from controllers import drift_controller

    conn, store = fake_store
    store.add("only", unit(2, 6))
    store.max_collections = 1
    out = drift_controller.run(provider[0].id, "baai/bge-m3", conn.id)
    assert "at its collection limit" in out["error"] and "another vector store" in out["error"]

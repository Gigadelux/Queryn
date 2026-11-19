"""Settings import (merge) + batch-size limits in a real run."""

import io
import sqlite3
import zipfile

import pytest

from core.models import JobMode, JobStatus
from services import data_admin
from services.connectors import translate_conn as tc
from services.migrator import Migrator
from tests.conftest import unit


def _job(registry, **kw):
    base = dict(source_model="a/x", target_model="b/y", rows_total=10, adapter_pair_id=None)
    return registry.create_job(**{**base, **kw})


def test_export_then_import_into_fresh_install(registry, settings, provider, tmp_path,
                                               monkeypatch):
    p, _ = provider
    done = _job(registry)
    registry.mark_finished(done.id, JobStatus.DONE)
    live = _job(registry)                                # queued
    settings.job_dir(done.id).mkdir(parents=True)
    settings.progress_path(done.id).write_text('{"x": 1}\n')
    blob = data_admin.export_zip()

    # a second, empty install
    from core import config, registry as reg_mod
    monkeypatch.setenv("QUERYN_DATA_DIR", str(tmp_path / "other"))
    config.get_settings.cache_clear()
    reg_mod.get_registry.cache_clear()
    from core.registry import get_registry
    other = get_registry()
    assert other.is_empty()

    out = data_admin.import_zip(blob)
    assert out["jobs"] == 2 and out["providers"] == 1 and out["progress_feeds"] == 1
    assert other.get(done.id).status is JobStatus.DONE
    imported_live = other.get(live.id)
    assert imported_live.status is JobStatus.PAUSED          # nothing auto-starts
    from core import providers
    (imp,) = providers.load()
    assert imp.nickname == p.nickname and not imp.key_present   # keys never travel

    again = data_admin.import_zip(blob)                     # idempotent merge
    assert again["jobs"] == 0 and again["jobs_skipped"] == 2


def test_import_ignores_secrets_and_path_tricks(registry, settings):
    blob = data_admin.export_zip()
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as src, zipfile.ZipFile(buf, "w") as dst:
        for i in src.infolist():
            dst.writestr(i, src.read(i))
        dst.writestr("secrets.json", '{"QUERYN_SECRET_PROVIDER_X": "sk-or-stolen"}')
        dst.writestr("jobs/../../evil/progress.jsonl", "pwned")
        dst.writestr("../escape.txt", "pwned")
    data_admin.import_zip(buf.getvalue())
    assert not settings.secrets_path.exists()
    assert not (settings.data_dir.parent / "escape.txt").exists()
    assert not (settings.data_dir.parent / "evil").exists()


@pytest.mark.parametrize("payload, msg", [
    (b"", "choose"), (b"not a zip", "isn't a zip"),
])
def test_import_rejects_bad_files(registry, payload, msg):
    with pytest.raises(data_admin.DataAdminError, match=msg):
        data_admin.import_zip(payload)


def test_import_requires_queryn_db(registry):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("hello.txt", "hi")
    with pytest.raises(data_admin.DataAdminError, match="queryn.db"):
        data_admin.import_zip(buf.getvalue())


def test_import_upgrades_old_v1_export(registry, tmp_path):
    from core.registry import _V1

    old = tmp_path / "old.db"
    conn = sqlite3.connect(old)
    conn.executescript(_V1)
    conn.execute("INSERT INTO jobs (id, source_model, target_model, rows_total, status, phase,"
                 " created_at) VALUES ('abc123','a','b',5,'done','done','2026-01-01T00:00:00+00:00')")
    conn.commit()
    conn.close()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(old, "queryn.db")
    assert data_admin.import_zip(buf.getvalue())["jobs"] == 1
    assert registry.get("abc123").mode is JobMode.ADAPTER


def test_runner_clamps_batch_to_half_the_rows(registry, settings, fake_store, installed_adapter):
    conn, store = fake_store
    store.add("docs", unit(40, 6), payloads=[{"text": "t"}] * 40)
    job = registry.create_job(source_model="openai/text-embedding-3-small",
                              target_model="baai/bge-m3", rows_total=0,
                              adapter_pair_id="te3-small_to_bge-m3", mode=JobMode.ADAPTER,
                              connection_id=conn.id, source_collection="docs",
                              target_collection="out", batch_size=4096)
    done = Migrator(registry, settings, sleep=lambda s: None).run_job_blocking(job.id)
    assert done.status is JobStatus.DONE
    assert done.batch_size == 20 and done.batches_done == 2   # 40 rows → max 20 per batch


def test_single_vector_collection_rejected(registry, fake_store, provider):
    from controllers import jobs_controller

    conn, store = fake_store
    store.add("one", unit(1, 6))
    with pytest.raises(jobs_controller.JobInputError, match="at least 2"):
        jobs_controller.create_job({
            "connection_id": conn.id, "source_collection": "one", "mode": "reembed",
            "provider_id": provider[0].id, "text_field": "text",
            "source_model": "a/x", "target_model": "b/y"})

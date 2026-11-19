import json
import sqlite3

from core.models import Control, JobStatus, Phase
from core.registry import SCHEMA_VERSION, Registry


def test_fresh_db_is_v2(registry):
    assert registry.schema_version() == SCHEMA_VERSION
    assert registry.is_empty()


def test_v1_database_upgrades_in_place(settings):
    # build a v1-shaped DB by hand, with one job in it
    from core.registry import _V1

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path)
    conn.executescript(_V1)
    conn.execute("INSERT INTO jobs (id, source_model, target_model, rows_total, status, phase,"
                 " created_at) VALUES ('old1','a','b',10,'done','done','2026-01-01T00:00:00+00:00')")
    conn.commit()
    conn.close()

    reg = Registry(settings)
    assert reg.schema_version() == SCHEMA_VERSION
    job = reg.get("old1")
    assert job.mode.value == "adapter" and job.batch_size == 256 and job.cursor is None


def test_commit_batch_is_the_checkpoint(registry):
    job = registry.create_job(source_model="a", target_model="b", rows_total=100,
                              adapter_pair_id=None)
    registry.commit_batch(job.id, rows_done=40, cursor={"after": "x"}, batches_done=2,
                          cost_usd=0.5, phase=Phase.WRITING)
    j = registry.get(job.id)
    assert (j.rows_done, j.batches_done, j.cost_usd) == (40, 2, 0.5)
    assert json.loads(j.cursor) == {"after": "x"}


def test_orphan_sweep_and_requeue(registry):
    job = registry.create_job(source_model="a", target_model="b", rows_total=1,
                              adapter_pair_id=None)
    claimed = registry.claim_next_queued()
    assert claimed.id == job.id and claimed.status is JobStatus.RUNNING
    assert registry.mark_orphans_interrupted() == [job.id]
    assert registry.requeue(job.id)
    assert registry.get(job.id).status is JobStatus.QUEUED


def test_serial_claim(registry):
    for _ in range(2):
        registry.create_job(source_model="a", target_model="b", rows_total=1,
                            adapter_pair_id=None)
    assert registry.claim_next_queued() is not None
    assert registry.claim_next_queued() is None      # one running at a time


def test_control_and_delete(registry):
    job = registry.create_job(source_model="a", target_model="b", rows_total=1,
                              adapter_pair_id=None)
    registry.set_control(job.id, Control.PAUSE)
    registry.set_batch_size(job.id, 512)
    assert registry.get_control(job.id) == (Control.PAUSE, 512)
    assert registry.delete_job(job.id)
    assert registry.try_get(job.id) is None

import pytest

from core.models import Control, JobStatus
from services.job_control import JobControl, JobControlError


@pytest.fixture
def jc(registry):
    return JobControl(registry)


def _job(registry, **kw):
    return registry.create_job(source_model="a", target_model="b", rows_total=10,
                               adapter_pair_id=None, **kw)


def test_batch_bounds_min_two_max_half_total(settings):
    from services.job_control import batch_bounds, clamp_batch

    assert batch_bounds(10_000, settings) == (2, 5_000)
    assert batch_bounds(3, settings) == (2, 2)          # tiny job: still at least 2
    assert batch_bounds(0, settings) == (2, settings.uncounted_max_batch_size)
    assert clamp_batch(1, 100, settings) == 2
    assert clamp_batch(999, 100, settings) == 50


def test_faster_slower_clamped(jc, registry):
    job = _job(registry, batch_size=256)               # rows_total = 10 → range 2…5
    st = jc.state(job.id)
    assert (st.min_batch, st.max_batch, st.batch_size) == (2, 5, 5)
    assert not st.can_faster
    assert jc.slower(job.id).batch_size == 2           # 5 → 2 (÷2 floors, min 2)
    st = jc.state(job.id)
    assert not st.can_slower and st.can_faster
    assert jc.faster(job.id).batch_size == 4
    assert jc.faster(job.id).batch_size == 5           # capped at half the job


def test_large_job_doubles_until_half(jc, registry):
    job = registry.create_job(source_model="a", target_model="b", rows_total=3000,
                              adapter_pair_id=None, batch_size=256)
    sizes = [jc.faster(job.id).batch_size for _ in range(4)]
    assert sizes == [512, 1024, 1500, 1500]


def test_pause_resume_running_job(jc, registry):
    job = _job(registry)
    registry.claim_next_queued()
    jc.pause(job.id)
    assert registry.get_control(job.id)[0] is Control.PAUSE
    jc.resume(job.id)                         # before the runner honoured it → just undo
    assert registry.get_control(job.id)[0] is Control.RUN
    assert registry.get(job.id).status is JobStatus.RUNNING


def test_pause_queued_then_resume_requeues(jc, registry):
    job = _job(registry)
    jc.toggle(job.id)
    assert registry.get(job.id).status is JobStatus.PAUSED
    jc.toggle(job.id)
    assert registry.get(job.id).status is JobStatus.QUEUED


def test_stop(jc, registry):
    queued = _job(registry)
    jc.stop(queued.id)
    assert registry.get(queued.id).status is JobStatus.CANCELLED
    running = _job(registry)
    registry.claim_next_queued()
    jc.stop(running.id)
    assert registry.get_control(running.id)[0] is Control.STOP


def test_delete_only_when_finished(jc, registry, settings):
    job = _job(registry)
    with pytest.raises(JobControlError):
        jc.delete(job.id)
    jc.stop(job.id)
    settings.job_dir(job.id).mkdir(parents=True)
    jc.delete(job.id)
    assert registry.try_get(job.id) is None and not settings.job_dir(job.id).exists()


def test_unknown_action(jc, registry):
    with pytest.raises(JobControlError):
        jc.apply(_job(registry).id, "rewind")

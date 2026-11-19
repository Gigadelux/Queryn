"""JobControl — the media-dock controls for a migration job.

    ⏮ slower   halve the batch size        ⏭ faster  double the batch size
    ⏯ toggle   pause ↔ resume              ⏹ stop    cancel the job
    🗑 delete   only for finished / cancelled / failed jobs

The controls are *requests* written to the job's row (`control`, `batch_size`);
the runner thread reads them before every batch, so they take effect on the next
batch without any shared in-process state — they'd work the same from a CLI
in another process. jobs_controller is the only caller from the web layer.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass

from core.config import Settings, get_settings
from core.models import Control, JobStatus
from core.registry import Registry, get_registry


class JobControlError(ValueError):
    pass


def batch_bounds(rows_total: int, settings: Settings | None = None) -> tuple[int, int]:
    """(min, max) rows per batch for a job: min 2 vectors, max half the job's
    total rows, so every job has at least two batches and a checkpoint between
    them. Before the source is counted (rows_total <= 0) the max falls back to
    `uncounted_max_batch_size`."""
    s = settings or get_settings()
    lo = s.min_batch_size
    hi = rows_total // 2 if rows_total > 0 else s.uncounted_max_batch_size
    return lo, max(lo, hi)


def clamp_batch(size: int, rows_total: int, settings: Settings | None = None) -> int:
    lo, hi = batch_bounds(rows_total, settings)
    return max(lo, min(hi, int(size)))


@dataclass
class ControlState:
    """What the dock should render for one job."""
    job_id: str
    status: str
    batch_size: int
    min_batch: int
    max_batch: int
    can_pause: bool
    can_resume: bool
    can_stop: bool
    can_faster: bool
    can_slower: bool
    can_delete: bool


class JobControl:
    def __init__(self, registry: Registry | None = None, settings: Settings | None = None):
        self.registry = registry or get_registry()
        self.settings = settings or get_settings()

    # ---- read (runner side) ------------------------------------------------

    def control(self, job_id: str) -> Control:
        return self.registry.get_control(job_id)[0]

    def batch_size(self, job_id: str) -> int:
        job = self.registry.get(job_id)
        return clamp_batch(job.batch_size, job.rows_total, self.settings)

    def state(self, job_id: str) -> ControlState:
        job = self.registry.get(job_id)
        st = job.status
        lo, hi = batch_bounds(job.rows_total, self.settings)
        size = clamp_batch(job.batch_size, job.rows_total, self.settings)
        adjustable = not st.is_terminal
        return ControlState(
            job_id=job_id,
            status=st.value,
            batch_size=size,
            min_batch=lo,
            max_batch=hi,
            can_pause=st in (JobStatus.RUNNING, JobStatus.QUEUED),
            can_resume=st.is_resumable,
            can_stop=st in (JobStatus.RUNNING, JobStatus.QUEUED, JobStatus.PAUSED,
                            JobStatus.INTERRUPTED),
            can_faster=adjustable and size < hi,
            can_slower=adjustable and size > lo,
            can_delete=st.is_deletable,
        )

    # ---- actions (dock side) -----------------------------------------------

    def pause(self, job_id: str) -> ControlState:
        job = self.registry.get(job_id)
        if job.status is JobStatus.RUNNING:
            self.registry.set_control(job_id, Control.PAUSE)   # runner pauses after this batch
        elif job.status is JobStatus.QUEUED:
            self.registry.mark_paused(job_id)
        else:
            raise JobControlError(f"cannot pause a {job.status.value} job")
        return self.state(job_id)

    def resume(self, job_id: str) -> ControlState:
        job = self.registry.get(job_id)
        if job.status is JobStatus.RUNNING and job.control is Control.PAUSE:
            self.registry.set_control(job_id, Control.RUN)     # pause not yet honoured — undo it
        elif not self.registry.requeue(job_id):
            raise JobControlError(f"cannot resume a {job.status.value} job")
        return self.state(job_id)

    def toggle(self, job_id: str) -> ControlState:
        job = self.registry.get(job_id)
        if job.status in (JobStatus.RUNNING, JobStatus.QUEUED) and job.control is not Control.PAUSE:
            return self.pause(job_id)
        return self.resume(job_id)

    def stop(self, job_id: str) -> ControlState:
        job = self.registry.get(job_id)
        if job.status is JobStatus.RUNNING:
            self.registry.set_control(job_id, Control.STOP)
        elif job.status in (JobStatus.QUEUED, JobStatus.PAUSED, JobStatus.INTERRUPTED):
            self.registry.update(job_id, control=Control.STOP)
            self.registry.mark_finished(job_id, JobStatus.CANCELLED)
        else:
            raise JobControlError(f"cannot stop a {job.status.value} job")
        return self.state(job_id)

    def faster(self, job_id: str) -> ControlState:
        return self._resize(job_id, 2.0)

    def slower(self, job_id: str) -> ControlState:
        return self._resize(job_id, 0.5)

    def _resize(self, job_id: str, factor: float) -> ControlState:
        job = self.registry.get(job_id)
        if job.status.is_terminal:
            raise JobControlError("job is finished")
        current = clamp_batch(job.batch_size, job.rows_total, self.settings)
        self.registry.set_batch_size(
            job_id, clamp_batch(int(current * factor), job.rows_total, self.settings))
        return self.state(job_id)

    def delete(self, job_id: str) -> None:
        job = self.registry.get(job_id)
        if not job.status.is_deletable:
            raise JobControlError(f"cannot delete a {job.status.value} job — stop it first")
        self.registry.delete_job(job_id)
        shutil.rmtree(self.settings.job_dir(job_id), ignore_errors=True)

    def replace_in_place(self, job_id: str) -> None:
        """User confirmed: the store can't hold another collection, so overwrite the
        source collection with the translated vectors (see Migrator._replace_in_place).
        Only offered for jobs paused on the store's collection limit."""
        from services.migrator import BLOCKER_COLLECTION_LIMIT

        job = self.registry.get(job_id)
        if job.blocker != BLOCKER_COLLECTION_LIMIT or job.status is not JobStatus.PAUSED:
            raise JobControlError("in-place replacement is only offered when the store's "
                                  "collection limit stopped the job")
        self.registry.update(job_id, replace_source=1, target_collection=job.source_collection,
                             cursor=None, batches_done=0, rows_done=0, cos_sample=None)
        self.registry.requeue(job_id)

    def apply(self, job_id: str, action: str) -> ControlState | None:
        actions = {
            "pause": self.pause, "resume": self.resume, "toggle": self.toggle,
            "stop": self.stop, "faster": self.faster, "slower": self.slower,
        }
        if action == "delete":
            self.delete(job_id)
            return None
        if action not in actions:
            raise JobControlError(f"unknown action {action!r}")
        return actions[action](job_id)

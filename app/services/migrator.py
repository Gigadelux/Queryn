"""The migration orchestrator — real data, batched, crash-resistant.

One job runs at a time (decision §6). A background asyncio task claims the oldest
queued job and runs it on a worker thread:

    reading      open source/target through translate_conn, check dims, adapter
    translating  per batch: ONNX adapter (adapter mode) | provider re-embed (reembed)
    writing      idempotent upsert into the target collection (same ids)
    validating   re-embed a sample of the source text with the target model and
                 measure real cosine vs the translated vectors (adapter mode)

Crash/outage discipline:
  * after *every* batch the resume point (store cursor) and progress are
    committed in one SQLite transaction — a crash loses at most the batch in
    flight, and replaying it is harmless (upserts keyed on the same ids)
  * store/provider calls retry with exponential backoff; if a dependency stays
    down the job goes to PAUSED (resumable), not FAILED
  * the job dock's pause/stop/×2/÷2 are read from the row before every batch
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import threading
import time
from datetime import datetime, timezone

import numpy as np

from core import connections as connections_store
from core import providers as providers_store
from core.adapters.onnx import AdapterLoadError
from core.config import Settings, get_settings
from core.models import Control, Job, JobMode, JobStatus, Phase, ProgressEvent
from core.progress import ProgressWriter
from core.registry import Registry, get_registry
from services import pricing
from services.connectors import translate_conn as tc
from services.job_control import JobControl, clamp_batch


BLOCKER_COLLECTION_LIMIT = "collection_limit"


def _replace_stage(job: Job) -> str | None:
    try:
        st = json.loads(job.cursor) if job.cursor else None
    except ValueError:
        return None
    return st.get("stage") if isinstance(st, dict) else None


class _Halt(Exception):
    def __init__(self, status: JobStatus, reason: str | None = None) -> None:
        super().__init__(reason or status.value)
        self.status = status
        self.reason = reason


class _Fail(Exception):
    pass


class Migrator:
    def __init__(self, registry: Registry | None = None, settings: Settings | None = None,
                 *, sleep=None) -> None:
        self.settings = settings or get_settings()
        self.registry = registry or get_registry()
        self.control = JobControl(self.registry, self.settings)
        self._task: asyncio.Task | None = None
        self._halt = threading.Event()          # server shutting down
        self._sleep = sleep or (lambda s: self._halt.wait(s))

    # ---- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._halt.clear()
            self._task = asyncio.create_task(self._loop(), name="queryn-migrator")

    async def stop(self) -> None:
        self._halt.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=15)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()

    def request_cancel(self, job_id: str) -> None:
        """Back-compat: same as the dock's ⏹."""
        self.control.stop(job_id)

    async def _loop(self) -> None:
        while not self._halt.is_set():
            job = self.registry.claim_next_queued()
            if job is None:
                await asyncio.to_thread(self._halt.wait, 1.0)
                continue
            await asyncio.to_thread(self._run_job, job)

    # ---- one job ---------------------------------------------------------

    def run_job_blocking(self, job_id: str) -> Job:
        """Synchronous entry point (tests, a future CLI `queryn migrate`)."""
        job = self.registry.get(job_id)
        if job.status in (JobStatus.QUEUED,) or job.status.is_resumable:
            self.registry.update(job_id, status=JobStatus.RUNNING, control=Control.RUN,
                                 error=None, finished_at=None)
            if job.started_at is None:
                self.registry.mark_started(job_id)
            job = self.registry.get(job_id)
        self._run_job(job)
        return self.registry.get(job_id)

    def _run_job(self, job: Job) -> None:
        reg = self.registry
        writer = ProgressWriter(job.id)
        state = {"rows_done": job.rows_done, "cost": job.cost_usd,
                 "cos": job.cos_sample, "phase": Phase.READING}
        window: list[tuple[float, int]] = []
        store: tc.TranslateConn | None = None

        def emit(phase: Phase, batch_index: int, msg: str = "", *, force: bool = False) -> None:
            now = time.monotonic()
            window.append((now, state["rows_done"]))
            del window[:-12]
            rate = 0.0
            if len(window) >= 2 and window[-1][0] > window[0][0]:
                rate = (window[-1][1] - window[0][1]) / (window[-1][0] - window[0][0])
            total = reg.get(job.id).rows_total
            eta = (total - state["rows_done"]) / rate if rate > 0 else None
            writer.emit(ProgressEvent(
                job_id=job.id,
                ts=datetime.now(timezone.utc).isoformat(),
                phase=phase.value,
                rows_done=state["rows_done"],
                rows_total=total,
                batch_index=batch_index,
                rate_s=round(rate, 1),
                cost_usd=round(state["cost"], 6),
                eta_s=round(eta, 1) if eta is not None else None,
                cos_sample=round(state["cos"], 4) if state["cos"] is not None else None,
                message=msg,
                batch_size=self.control.batch_size(job.id),
            ), force=force)

        def checkpoint_controls() -> None:
            if self._halt.is_set():
                raise _Halt(JobStatus.INTERRUPTED, "engine shutting down")
            ctl = self.control.control(job.id)
            if ctl is Control.STOP:
                raise _Halt(JobStatus.CANCELLED)
            if ctl is Control.PAUSE:
                raise _Halt(JobStatus.PAUSED)

        try:
            # -- reading -------------------------------------------------------
            conn = connections_store.get(job.connection_id or "")
            if conn is None:
                raise _Fail("vector-store connection not found (was it deleted?)")
            store = tc.TranslateConn.from_connection(conn, sleep=self._sleep,
                                                     should_abort=self._halt.is_set)
            provider = providers_store.get(job.provider_id) if job.provider_id else None
            embedder = (tc.embedder_for(provider, should_abort=self._halt.is_set)
                        if provider and provider.key_present else None)

            if not store.exists(job.source_collection):
                raise _Fail(f"source collection {job.source_collection!r} not found")
            src_dim = store.dim(job.source_collection)

            adapter = None
            out_dim: int | None = None
            if job.mode is JobMode.ADAPTER:
                if not job.adapter_pair_id:
                    raise _Fail("no adapter for this model pair — use re-embed")
                try:
                    adapter = tc.adapter_for(job.adapter_pair_id)
                except AdapterLoadError as exc:
                    raise _Fail(f"adapter {job.adapter_pair_id} is not downloaded ({exc})")
                # An in-place replacement past its swap has already rewritten the source
                # with target-size vectors; it only writes back from the local copy now.
                swapped = job.replace_source and _replace_stage(job) in ("swap", "write", "done")
                if src_dim is not None and src_dim != adapter.in_dim and not swapped:
                    raise _Fail(f"source vectors are dim {src_dim}, adapter "
                                f"{adapter.pair_id} expects {adapter.in_dim}")
                out_dim = adapter.out_dim
            else:
                if embedder is None:
                    raise _Fail("re-embed needs a provider with an API key")

            if job.replace_source:
                # Store refused a new collection: translate everything to a local
                # copy, then swap the source collection for the translated one.
                b = self._replace_in_place(job, store, adapter, embedder, src_dim, state,
                                           emit, checkpoint_controls)
            else:
                resuming = job.batches_done > 0
                cursor = json.loads(job.cursor) if job.cursor else None
                spine_done = resuming and cursor is None

                if not resuming:
                    total = store.count(job.source_collection)
                    if total == 0:
                        raise _Fail(f"source collection {job.source_collection!r} is empty")
                    # Batch limits depend on the total: min 2 vectors, max half the rows.
                    reg.update(job.id, rows_total=total, phase=Phase.READING,
                               batch_size=clamp_batch(reg.get(job.id).batch_size, total,
                                                      self.settings))
                    emit(Phase.READING, 0,
                         f"{job.source_collection} · {total:,} vectors · dim {src_dim} · "
                         f"{job.mode.value}", force=True)
                else:
                    emit(Phase.READING, job.batches_done,
                         f"resuming after batch {job.batches_done} · {job.rows_done:,} rows done",
                         force=True)
                if out_dim is not None:
                    store.ensure_collection(job.target_collection, out_dim)

                # -- translating + writing (spine) ---------------------------------
                b = job.batches_done
                skipped = 0
                while not spine_done:
                    checkpoint_controls()
                    size = self.control.batch_size(job.id)
                    batch = store.read_page(job.source_collection, cursor=cursor,
                                            batch_size=size, text_field=job.text_field or None)
                    if batch is None or not batch.ids:
                        break

                    n_read = len(batch.ids)
                    state["phase"] = Phase.TRANSLATING
                    if adapter is not None:
                        vectors = adapter.translate(batch.vectors)
                    else:
                        keep = [i for i, t in enumerate(batch.texts or []) if t]
                        skipped += len(batch.ids) - len(keep)
                        if keep:
                            res = embedder.embed([batch.texts[i] for i in keep], job.target_model)
                            state["cost"] += (res.cost_usd if res.cost_usd is not None else
                                              pricing.cost_for_tokens(job.target_model,
                                                                      res.prompt_tokens) or 0.0)
                            if out_dim is None:
                                out_dim = int(res.vectors.shape[1])
                                store.ensure_collection(job.target_collection, out_dim)
                        batch.ids = [batch.ids[i] for i in keep]
                        batch.payloads = [batch.payloads[i] for i in keep] if batch.payloads else None
                        vectors = res.vectors if keep else np.zeros((0, out_dim or 1), np.float32)

                    state["phase"] = Phase.WRITING
                    if batch.ids:
                        batch.vectors = vectors
                        store.upsert(job.target_collection, batch)

                    b += 1
                    state["rows_done"] += n_read      # skipped (text-less) rows count as processed
                    cursor = batch.next_cursor
                    reg.commit_batch(job.id, rows_done=state["rows_done"], cursor=cursor,
                                     batches_done=b, cost_usd=state["cost"],
                                     phase=Phase.WRITING)
                    emit(Phase.WRITING if b % 2 else Phase.TRANSLATING, b,
                         f"batch {b} · {len(batch.ids)} rows · size {size}")
                    if cursor is None:
                        break

                total = reg.get(job.id).rows_total
                if state["rows_done"] < total and state["rows_done"] > 0:
                    # the source shrank while we ran, or rows had no vector — reconcile
                    reg.update(job.id, rows_total=state["rows_done"])
                if skipped:
                    emit(Phase.WRITING, b, f"{skipped:,} rows had no '{job.text_field}' text "
                                           "and were skipped", force=True)

            # -- validating -----------------------------------------------------
            checkpoint_controls()
            reg.update(job.id, phase=Phase.VALIDATING)
            state["phase"] = Phase.VALIDATING
            if job.mode is JobMode.ADAPTER:
                self._validate(job, store, embedder, state, emit)
            else:
                emit(Phase.VALIDATING, b, "re-embedded with the target model — no "
                                          "translation error to measure", force=True)

            emit(Phase.DONE, b, f"migration complete → {job.target_collection}"
                                + (" (replaced in place)" if job.replace_source else ""),
                 force=True)
            reg.update(job.id, cos_sample=state["cos"], cost_usd=state["cost"])
            reg.mark_finished(job.id, JobStatus.DONE)
            if job.replace_source:
                shutil.rmtree(self._spool_dir(job.id), ignore_errors=True)

        except _Halt as h:
            if h.status is JobStatus.PAUSED:
                reg.mark_paused(job.id, None)
                emit(state["phase"], -1, "paused — resume to continue from the last batch",
                     force=True)
            else:
                emit(state["phase"], -1, f"stopped · {h.status.value}", force=True)
                reg.mark_finished(job.id, h.status)
        except tc.CollectionLimitReached as exc:
            msg = ("The vector store won't create another collection: its plan's collection "
                   f"limit is reached ({exc}). Free a collection and resume, or replace the "
                   "source collection's vectors in place.")
            emit(state["phase"], -1, "paused · the store's collection limit is reached",
                 force=True)
            reg.mark_paused(job.id, msg)
            reg.update(job.id, blocker=BLOCKER_COLLECTION_LIMIT)
        except (tc.StoreUnavailable, tc.ProviderUnavailable) as exc:
            msg = f"dependency unavailable — paused, resume when it's back ({exc})"
            emit(state["phase"], -1, msg, force=True)
            reg.mark_paused(job.id, msg)
        except (_Fail, tc.StoreError, tc.ProviderFatal, ValueError) as exc:
            emit(state["phase"], -1, f"error · {exc}", force=True)
            reg.mark_finished(job.id, JobStatus.FAILED, error=str(exc))
        except Exception as exc:  # noqa: BLE001 — surface any runner failure on the row
            emit(state["phase"], -1, f"error · {exc!r}", force=True)
            reg.mark_finished(job.id, JobStatus.FAILED, error=repr(exc))
        finally:
            writer.close()
            if store is not None:
                store.close()

    # ---- in-place replacement (store at its collection limit) ----------------------

    def _spool_dir(self, job_id: str):
        return self.settings.job_dir(job_id) / "spool"

    def _replace_in_place(self, job: Job, store: tc.TranslateConn, adapter, embedder,
                          src_dim, state, emit, controls) -> int:
        """Replace the source collection's vectors with translated ones, safely.

            spool  read the source page by page, translate, save each batch to
                   jobs/<id>/spool/NNNNNN.npz. The store is not touched yet.
            swap   check nothing changed, drop the collection, recreate it for the
                   new dimension (Weaviate keeps its property schema)
            write  upsert every spooled batch back (same ids, same payloads)

        The stage + position live in the job's cursor and are committed after every
        step, so a crash at any point resumes from the local copy and nothing is lost.
        Rows without text in re-embed mode abort *before* the swap: replacing would
        otherwise delete them."""
        reg = self.registry
        name = job.source_collection
        spool = self._spool_dir(job.id)
        spool.mkdir(parents=True, exist_ok=True)
        st = json.loads(job.cursor) if job.cursor else None
        if not isinstance(st, dict) or "stage" not in st:
            total = store.count(name)
            if total == 0:
                raise _Fail(f"source collection {name!r} is empty")
            reg.update(job.id, rows_total=total, phase=Phase.READING,
                       batch_size=clamp_batch(reg.get(job.id).batch_size, total, self.settings))
            st = {"stage": "spool", "cursor": None, "files": 0, "rows": 0, "next": 0,
                  "dim": None, "src_dim": src_dim}
            state["rows_done"] = 0
            emit(Phase.READING, 0, f"replacing {name} in place · {total:,} vectors · "
                                   "translating to a local copy first", force=True)
        else:
            emit(Phase.READING, int(st.get("files", 0)),
                 f"resuming in-place replacement · stage {st['stage']}", force=True)
        total = reg.get(job.id).rows_total

        def commit(phase: Phase) -> None:
            reg.commit_batch(job.id, rows_done=state["rows_done"], cursor=st,
                             batches_done=int(st["files"]), cost_usd=state["cost"], phase=phase)

        # -- 1. spool ----------------------------------------------------------
        while st["stage"] == "spool":
            controls()
            size = self.control.batch_size(job.id)
            batch = store.read_page(name, cursor=st["cursor"], batch_size=size,
                                    text_field=job.text_field or None)
            if batch is None or not batch.ids:
                st["stage"] = "swap"
                commit(Phase.TRANSLATING)
                break
            state["phase"] = Phase.TRANSLATING
            if adapter is not None:
                vectors = adapter.translate(batch.vectors)
            else:
                missing = sum(1 for t in (batch.texts or []) if not t)
                if missing or not batch.texts:
                    raise _Fail(f"{missing or len(batch.ids)} rows have no '{job.text_field}' "
                                "text to re-embed. Replacing the collection would delete them, "
                                "so nothing was changed.")
                res = embedder.embed(list(batch.texts), job.target_model)
                state["cost"] += (res.cost_usd if res.cost_usd is not None else
                                  pricing.cost_for_tokens(job.target_model,
                                                          res.prompt_tokens) or 0.0)
                vectors = res.vectors
            vectors = np.asarray(vectors, dtype=np.float32)
            st["dim"] = st["dim"] or int(vectors.shape[1])
            k = int(st["files"])
            tmp = spool / f"{k:06d}.tmp.npz"
            np.savez(tmp, ids=np.array([str(i) for i in batch.ids]), vectors=vectors,
                     payloads=np.array(json.dumps(batch.payloads or [{}] * len(batch.ids),
                                                  default=str)))
            os.replace(tmp, spool / f"{k:06d}.npz")
            st["files"] = k + 1
            st["rows"] = int(st["rows"]) + len(batch.ids)
            st["cursor"] = batch.next_cursor
            state["rows_done"] = st["rows"]
            if batch.next_cursor is None:
                st["stage"] = "swap"
            commit(Phase.TRANSLATING)
            emit(Phase.TRANSLATING, k + 1, f"translated {st['rows']:,}/{total:,} to a local "
                                           "copy · the store is unchanged so far")

        # -- 2. swap ---------------------------------------------------------------
        if st["stage"] == "swap":
            controls()
            if store.exists(name) and store.dim(name) == st.get("src_dim"):
                now = store.count(name)          # still the original collection
                if now != st["rows"]:
                    raise _Fail(f"{name} changed while it was being translated ({now:,} rows "
                                f"now, {st['rows']:,} translated). Nothing was replaced; "
                                "resume or start the job again.")
            state["phase"] = Phase.WRITING
            emit(Phase.WRITING, int(st["files"]), f"replacing {name}: dropping the old vectors "
                                                  f"and recreating it for {st['dim']}-d vectors",
                 force=True)
            store.replace_collection(name, int(st["dim"]))
            st["stage"] = "write"
            st["next"] = 0
            commit(Phase.WRITING)

        # -- 3. write back ---------------------------------------------------------
        while st["stage"] == "write":
            k = int(st["next"])
            if k >= int(st["files"]):
                st["stage"] = "done"
                commit(Phase.WRITING)
                break
            if self._halt.is_set():
                raise _Halt(JobStatus.INTERRUPTED, "engine shutting down")
            ctl = self.control.control(job.id)
            if ctl is not Control.RUN:
                # The collection is half-written: stopping now would leave it that way.
                # A stop becomes a pause; resuming finishes from the local copy.
                reg.set_control(job.id, Control.PAUSE)
                raise _Halt(JobStatus.PAUSED)
            with np.load(spool / f"{k:06d}.npz") as data:
                batch = tc.VectorBatch(ids=[str(i) for i in data["ids"]],
                                       vectors=data["vectors"],
                                       payloads=json.loads(str(data["payloads"])))
            store.upsert(name, batch)
            st["next"] = k + 1
            commit(Phase.WRITING)
            emit(Phase.WRITING, k + 1, f"writing back {k + 1}/{st['files']} batches into {name}")
        return int(st["files"])


    def _validate(self, job: Job, store: tc.TranslateConn, embedder, state, emit) -> None:
        if embedder is None:
            emit(Phase.VALIDATING, -1, "no provider key — skipped cosine validation", force=True)
            return
        if not job.text_field:
            emit(Phase.VALIDATING, -1, "no text field — skipped cosine validation", force=True)
            return
        sample = store.read_page(job.source_collection, cursor=None,
                                 batch_size=self.settings.validate_sample,
                                 text_field=job.text_field)
        if sample is None:
            return
        pairs = [(i, t) for i, t in zip(sample.ids, sample.texts or []) if t]
        if not pairs:
            emit(Phase.VALIDATING, -1, f"no '{job.text_field}' text found — skipped "
                                       "validation", force=True)
            return
        translated = store.fetch(job.target_collection, [i for i, _ in pairs])
        pairs = [(i, t) for i, t in pairs if i in translated]
        if not pairs:
            return
        try:
            res = embedder.embed([t for _, t in pairs], job.target_model)
        except tc.ProviderError as exc:
            # Every vector is already written. The check is optional, so a target model
            # the provider no longer serves (a deprecated adapter) or a provider outage
            # at this point must not fail or pause a finished migration.
            emit(Phase.VALIDATING, -1, f"skipped cosine validation: {job.target_model} "
                                       f"couldn't be embedded by the provider ({exc})", force=True)
            return
        state["cost"] += (res.cost_usd if res.cost_usd is not None else
                          pricing.cost_for_tokens(job.target_model, res.prompt_tokens) or 0.0)
        cos = tc.cosine_rows(np.stack([translated[i] for i, _ in pairs]), res.vectors)
        state["cos"] = float(np.mean(cos))
        emit(Phase.VALIDATING, -1,
             f"sampled cosine vs real re-embed · {state['cos']:.4f} (n={len(pairs)}, "
             f"min {float(np.min(cos)):.4f})", force=True)

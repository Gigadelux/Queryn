"""Job routes: new-job wizard fragments, create, dock controls, delete, live
progress (SSE stream + polling fragment fallback)."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse

from controllers import jobs_controller
from endpoints.v1.view import is_htmx, render
from services.job_control import JobControlError

router = APIRouter()


# ---- new-job wizard (modal) ------------------------------------------------

@router.get("/jobs/_new", response_class=HTMLResponse)
def new_job_modal(request: Request):
    return render(request, "_new_job_modal.html", jobs_controller.new_job_context())


@router.get("/jobs/_new/collections", response_class=HTMLResponse)
def new_job_collections(request: Request, connection_id: str = ""):
    return render(request, "_collections_select.html",
                  jobs_controller.collections_context(connection_id))


@router.get("/jobs/_new/preview", response_class=HTMLResponse)
def new_job_preview(request: Request, connection_id: str = "", source_collection: str = "",
                    source_model: str = "", target_model: str = "", mode: str = "adapter",
                    text_field: str = "text"):
    ctx = jobs_controller.preview(connection_id=connection_id, collection=source_collection,
                                  source_model=source_model, target_model=target_model,
                                  mode=mode, text_field=text_field)
    return render(request, "_preview.html", {"p": ctx})


@router.post("/jobs")
async def create_job(request: Request):
    form = {k: str(v) for k, v in (await request.form()).items()}
    drift_check = form.get("drift_check") == "on" and bool(form.get("provider_id"))
    try:
        job = jobs_controller.create_job(form, hold=drift_check)
    except (jobs_controller.JobInputError, ValueError) as exc:
        return render(request, "_form_error.html", {"error": str(exc)}, status_code=422,
                      headers={"HX-Retarget": "#new-job-error", "HX-Reswap": "innerHTML"})
    if drift_check:
        # Optional pre-flight: drift-test the target model while the job is held.
        from controllers import drift_controller
        from core.models import JobStatus, ProgressEvent, utcnow
        from core.progress import ProgressWriter

        res = await asyncio.to_thread(drift_controller.run, job.provider_id, job.target_model,
                                      job.connection_id)
        msg = (f"drift check · {res['run'].verdict}" if not res.get("error")
               else f"drift check failed · {res['error']}")
        with ProgressWriter(job.id) as w:
            w.emit(ProgressEvent(job_id=job.id, ts=utcnow().isoformat(), phase="queued",
                                 rows_done=0, rows_total=0, batch_index=0, rate_s=0,
                                 cost_usd=0, eta_s=None, cos_sample=None, message=msg),
                   force=True)
        jobs_controller.registry().update(job.id, status=JobStatus.QUEUED)
    url = f"/jobs/{job.id}"
    if is_htmx(request):
        return HTMLResponse("", headers={"HX-Redirect": url})
    return RedirectResponse(url, status_code=303)


# ---- dock -------------------------------------------------------------

@router.post("/jobs/{job_id}/control/{action}", response_class=HTMLResponse)
def job_control(request: Request, job_id: str, action: str):
    if jobs_controller.registry().try_get(job_id) is None:
        return HTMLResponse("", status_code=404)
    error = None
    try:
        if action == "delete":
            jobs_controller.control().delete(job_id)
            if is_htmx(request):
                return HTMLResponse("", headers={"HX-Redirect": "/"})
            return RedirectResponse("/", status_code=303)
        jobs_controller.control().apply(job_id, action)
    except JobControlError as exc:
        error = str(exc)
    if not is_htmx(request):
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    ctx = jobs_controller.dock_context(job_id)
    ctx["dock_error"] = error
    return render(request, "_job_dock.html", ctx)


# Back-compat aliases for the old buttons / scripts.
@router.post("/jobs/{job_id}/cancel")
def cancel_job(request: Request, job_id: str):
    return job_control(request, job_id, "stop")


@router.post("/jobs/{job_id}/resume")
def resume_job(request: Request, job_id: str):
    return job_control(request, job_id, "resume")


@router.get("/jobs/{job_id}/_replace_confirm", response_class=HTMLResponse)
def replace_confirm(request: Request, job_id: str):
    ctx = jobs_controller.detail_context(job_id)
    if ctx is None:
        return HTMLResponse("", status_code=404)
    return render(request, "_replace_confirm.html", ctx)


@router.post("/jobs/{job_id}/replace_in_place")
def replace_in_place(request: Request, job_id: str):
    """Confirmed from the "Are you sure?" dialog."""
    if jobs_controller.registry().try_get(job_id) is None:
        return HTMLResponse("", status_code=404)
    try:
        jobs_controller.control().replace_in_place(job_id)
    except JobControlError as exc:
        return render(request, "_form_error.html", {"error": str(exc)}, status_code=409)
    if is_htmx(request):
        return HTMLResponse("", headers={"HX-Redirect": f"/jobs/{job_id}"})
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


@router.get("/jobs/{job_id}/dock", response_class=HTMLResponse)
def job_dock(request: Request, job_id: str):
    if jobs_controller.registry().try_get(job_id) is None:
        return HTMLResponse("", status_code=404)
    return render(request, "_job_dock.html", jobs_controller.dock_context(job_id))


# ---- live progress ------------------------------------------------------

@router.get("/jobs/{job_id}/progress", response_class=HTMLResponse)
def job_progress_fragment(request: Request, job_id: str):
    if jobs_controller.registry().try_get(job_id) is None:
        return HTMLResponse("", status_code=404)
    return render(request, "_progress.html",
                  {"p": jobs_controller.progress_fragment_context(job_id)})


@router.get("/jobs/{job_id}/stream")
async def job_stream(request: Request, job_id: str, interval: float = 0.5):
    """Server-sent events: a `progress` JSON event whenever something changed,
    then `end` once the job is finished. The page updates the bar in place."""
    if jobs_controller.registry().try_get(job_id) is None:
        return HTMLResponse("", status_code=404)

    async def events():
        last = None
        idle = 0
        while True:
            if await request.is_disconnected():
                return
            payload = await asyncio.to_thread(jobs_controller.stream_payload, job_id)
            data = json.dumps(payload)
            if data != last:
                yield f"event: progress\ndata: {data}\n\n"
                last = data
                idle = 0
            else:
                idle += 1
                if idle % 30 == 0:
                    yield ": keep-alive\n\n"
            if payload["status"] in ("done", "failed", "cancelled", "interrupted"):
                yield f"event: end\ndata: {json.dumps({'status': payload['status']})}\n\n"
                return
            await asyncio.sleep(max(0.1, interval))

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/jobs/_rows", response_class=HTMLResponse)
def job_rows_fragment(request: Request):
    return render(request, "_job_rows.html", jobs_controller.rows_context())

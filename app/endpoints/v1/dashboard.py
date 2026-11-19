"""Full-page routes."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from controllers import (
    adapters_controller,
    connections_controller,
    drift_controller,
    jobs_controller,
    providers_controller,
    settings_controller,
    setup_controller,
)
from endpoints.v1.view import render

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    if setup_controller.needs_setup() and request.query_params.get("skip_setup") != "1":
        return RedirectResponse("/setup", status_code=303)
    return render(request, "dashboard.html", jobs_controller.list_context())


@router.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request, step: int = 1):
    return render(request, "setup.html", setup_controller.context(step))


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_detail(request: Request, job_id: str):
    ctx = jobs_controller.detail_context(job_id)
    if ctx is None:
        return render(request, "not_found.html", {"what": f"job {job_id}"}, status_code=404)
    return render(request, "job_detail.html", ctx)


@router.get("/adapters", response_class=HTMLResponse)
def adapters_page(request: Request):
    return render(request, "adapters.html", adapters_controller.list_context())


@router.get("/providers", response_class=HTMLResponse)
def providers_page(request: Request):
    return render(request, "providers.html", providers_controller.list_context(
        next=request.query_params.get("next")))


@router.get("/connections", response_class=HTMLResponse)
def connections_page(request: Request):
    return render(request, "connections.html", connections_controller.list_context())


@router.get("/drift", response_class=HTMLResponse)
def drift_page(request: Request):
    return render(request, "drift.html", drift_controller.page_context())


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    return render(request, "settings.html", settings_controller.context())

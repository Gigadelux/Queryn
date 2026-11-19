"""Drift test routes."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from controllers import drift_controller
from endpoints.v1.view import render

router = APIRouter()


@router.get("/drift/_confirm", response_class=HTMLResponse)
def drift_confirm(request: Request, provider_id: str = "", model_id: str = "",
                  connection_id: str = ""):
    return render(request, "_drift_confirm.html",
                  drift_controller.confirm_context(provider_id, model_id, connection_id))


@router.post("/drift/run", response_class=HTMLResponse)
async def drift_run(request: Request):
    f = {k: str(v) for k, v in (await request.form()).items()}
    ctx = await asyncio.to_thread(drift_controller.run, f.get("provider_id", ""),
                                  f.get("model_id", ""), f.get("connection_id", ""))
    return render(request, "_drift_result.html", ctx,
                  headers={"HX-Trigger": "drift-history"})


@router.get("/drift/_history", response_class=HTMLResponse)
def drift_history(request: Request):
    return render(request, "_drift_tables.html", drift_controller.page_context())

"""Adapter catalog routes: selective download from the HF Hub, removal."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from controllers import adapters_controller
from endpoints.v1.view import is_htmx, render

router = APIRouter()


@router.post("/adapters/download", response_class=HTMLResponse)
async def download_adapters(request: Request):
    form = await request.form()
    pair_ids = [str(v) for v in form.getlist("pair_id")]
    ctx = await asyncio.to_thread(adapters_controller.download, pair_ids)
    if form.get("compact"):
        # inline download from the new-job preview: a one-line result
        ok = not ctx.get("error")
        return render(request, "_check_result.html", {
            "ok": ok,
            "message": "Downloaded. Change any field to refresh the estimate." if ok
                       else ctx["error"],
        })
    nxt = form.get("next")
    if nxt and not ctx.get("error"):
        if is_htmx(request):
            return HTMLResponse("", headers={"HX-Redirect": str(nxt)})
        return RedirectResponse(str(nxt), status_code=303)
    if is_htmx(request):
        return render(request, "_adapters_table.html", ctx)
    return render(request, "adapters.html", ctx)


@router.post("/adapters/refresh", response_class=HTMLResponse)
async def refresh_catalog(request: Request):
    ctx = await asyncio.to_thread(adapters_controller.refresh)
    nxt = (await request.form()).get("next")
    if nxt:
        return RedirectResponse(str(nxt), status_code=303)
    return render(request, "adapters.html", ctx)


@router.post("/adapters/{pair_id}/remove", response_class=HTMLResponse)
def remove_adapter(request: Request, pair_id: str):
    ctx = adapters_controller.remove(pair_id)
    if is_htmx(request):
        return render(request, "_adapters_table.html", ctx)
    return RedirectResponse("/adapters", status_code=303)

"""Vector-store connection routes (Qdrant / Weaviate)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from controllers import connections_controller
from endpoints.v1.view import is_htmx, render

router = APIRouter()


async def _form(request: Request) -> dict:
    return {k: str(v) for k, v in (await request.form()).items()}


@router.post("/connections/_test", response_class=HTMLResponse)
async def test_connection(request: Request):
    f = await _form(request)
    res = await asyncio.to_thread(connections_controller.test, f.get("kind", ""),
                                  f.get("url", ""), f.get("api_key", ""))
    return render(request, "_check_result.html", res)


@router.post("/connections", response_class=HTMLResponse)
async def create_connection(request: Request):
    f = await _form(request)
    ctx = connections_controller.create(f)
    nxt = f.get("next")
    if nxt and not ctx.get("error"):
        if is_htmx(request):
            return HTMLResponse("", headers={"HX-Redirect": nxt})
        return RedirectResponse(nxt, status_code=303)
    if is_htmx(request):
        return render(request, "_connections_list.html", ctx)
    return render(request, "connections.html", ctx, status_code=422 if ctx.get("error") else 200)


@router.post("/connections/{connection_id}/delete", response_class=HTMLResponse)
def delete_connection(request: Request, connection_id: str):
    ctx = connections_controller.delete(connection_id)
    if is_htmx(request):
        return render(request, "_connections_list.html", ctx)
    return RedirectResponse("/connections", status_code=303)

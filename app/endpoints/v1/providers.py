"""Provider-account routes (BYOK)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from controllers import providers_controller
from endpoints.v1.view import is_htmx, render

router = APIRouter()


async def _form(request: Request) -> dict:
    return {k: str(v) for k, v in (await request.form()).items()}


def _respond(request: Request, ctx: dict, next_url: str | None):
    if next_url and not ctx.get("error"):
        if is_htmx(request):
            return HTMLResponse("", headers={"HX-Redirect": next_url})
        return RedirectResponse(next_url, status_code=303)
    if is_htmx(request):
        return render(request, "_providers_list.html", ctx)
    return render(request, "providers.html", ctx, status_code=422 if ctx.get("error") else 200)


@router.post("/providers", response_class=HTMLResponse)
async def create_provider(request: Request):
    form = await _form(request)
    return _respond(request, providers_controller.create(form), form.get("next"))


@router.post("/providers/{provider_id}", response_class=HTMLResponse)
async def update_provider(request: Request, provider_id: str):
    return _respond(request, providers_controller.update(provider_id, await _form(request)), None)


@router.post("/providers/{provider_id}/delete", response_class=HTMLResponse)
def delete_provider(request: Request, provider_id: str):
    return _respond(request, providers_controller.delete(provider_id), None)


@router.post("/providers/{provider_id}/check", response_class=HTMLResponse)
def check_provider(request: Request, provider_id: str):
    return render(request, "_check_result.html", providers_controller.check(provider_id))

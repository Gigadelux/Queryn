"""Settings routes: export and delete local data."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from controllers import settings_controller
from core.models import utcnow
from endpoints.v1.view import render
from services import data_admin

router = APIRouter()


@router.get("/settings/export")
def export_data():
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    return Response(
        data_admin.export_zip(), media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="queryn-export-{stamp}.zip"'},
    )


@router.post("/settings/import", response_class=HTMLResponse)
async def import_data(request: Request):
    form = await request.form()
    upload = form.get("file")
    data = await upload.read() if hasattr(upload, "read") else b""
    ctx = settings_controller.import_data(data)
    return render(request, "settings.html", ctx,
                  status_code=422 if ctx.get("import_error") else 200)


@router.post("/settings/delete", response_class=HTMLResponse)
async def delete_data(request: Request):
    form = await request.form()
    ctx = settings_controller.delete([str(s) for s in form.getlist("scope")],
                                     str(form.get("confirm", "")))
    return render(request, "settings.html", ctx, status_code=422 if ctx.get("error") else 200)

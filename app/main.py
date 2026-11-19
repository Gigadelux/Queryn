"""Queryn engine — `queryn serve`.

FastAPI process that renders the Jinja2 + HTMX dashboard and hosts the migration
job API. One serial background runner (`services.migrator.Migrator`) drains the
queue. Run it with:

    uv run uvicorn main:app --reload

State lives under `QUERYN_DATA_DIR` (default `app/data`). On first boot (no jobs,
no connections) the dashboard sends you to /setup.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from core import __version__
from core.config import get_settings
from core.registry import get_registry
from endpoints.v1.router import api_router
from services import hub_catalog
from services.migrator import Migrator

log = logging.getLogger("queryn")
_STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    registry = get_registry()

    # Crash recovery: jobs that were mid-flight when the process died resume from
    # the cursor committed with their last batch.
    orphaned = registry.mark_orphans_interrupted()
    for job_id in orphaned:
        registry.requeue(job_id)
    if orphaned:
        log.warning("resuming %d interrupted job(s): %s", len(orphaned), orphaned)

    migrator = Migrator(registry=registry, settings=settings)
    migrator.start()
    # Warm the live adapter catalog from the HF Hub in the background, so the
    # first Adapters page load doesn't wait on ~50 config.json downloads.
    warmup = asyncio.create_task(asyncio.to_thread(hub_catalog.warm), name="hub-catalog-warmup")
    app.state.settings = settings
    app.state.registry = registry
    app.state.migrator = migrator
    log.info("queryn %s serving · data_dir=%s", __version__, settings.data_dir)
    try:
        yield
    finally:
        warmup.cancel()
        await migrator.stop()


def create_app(*, start_runner: bool = True) -> FastAPI:
    app = FastAPI(title="Queryn Engine", version=__version__,
                  lifespan=lifespan if start_runner else None)
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
    app.include_router(api_router)

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"status": "ok", "version": __version__}

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)

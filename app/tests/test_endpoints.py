"""HTTP-level tests: pages, HTMX fragments, the dock, SSE, settings."""

import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from core.models import JobMode, JobStatus
from services.connectors import translate_conn as tc
from tests.conftest import unit

HX = {"HX-Request": "true"}


@pytest.fixture
def client(registry):
    from main import create_app

    with TestClient(create_app(start_runner=False)) as c:
        yield c


def _seed_docs(store, n=30, dim=6):
    store.add("docs", unit(n, dim), payloads=[{"text": f"row {i}"} for i in range(n)])


# ---- first run -------------------------------------------------------------

def test_empty_registry_redirects_to_setup(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/setup"
    assert client.get("/?skip_setup=1").status_code == 200
    for step in (1, 2, 3, 4):
        assert client.get(f"/setup?step={step}").status_code == 200


def test_setup_step3_lists_adapters_unticked(client):
    html = client.get("/setup?step=3").text
    assert 'name="pair_id"' in html and "checked" not in html.split("<tbody")[1].split("</tbody>")[0]


def test_dashboard_after_connection(client, fake_store):
    assert client.get("/", follow_redirects=False).status_code == 200


# ---- providers / connections -------------------------------------------------

def test_create_provider_redirects_and_masks_key(client):
    r = client.post("/providers", data={"kind": "openrouter", "nickname": "acct",
                                        "api_key": "sk-or-v1-0123456789abcdef", "next": "/drift"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/drift"
    page = client.get("/providers").text
    assert "acct" in page and "cdef" in page and "0123456789abcdef" not in page
    assert "Request another provider" in page and "mailto:" in page


def test_provider_errors_are_shown(client):
    r = client.post("/providers", data={"nickname": "", "api_key": ""})
    assert r.status_code == 422 and "required" in r.text


def test_connection_test_endpoint(client, monkeypatch):
    from tests.fakes import FakeVectorStore

    fake = FakeVectorStore()
    _seed_docs(fake)
    monkeypatch.setattr(tc.TranslateConn, "from_connection",
                        classmethod(lambda cls, conn, api_key=None, **kw: cls(fake, **kw)))
    r = client.post("/connections/_test", data={"kind": "qdrant", "url": "http://x"})
    assert "Connected" in r.text and "docs" in r.text


def test_create_and_remove_connection(client):
    r = client.post("/connections", data={"kind": "weaviate", "nickname": "w1",
                                          "url": "http://localhost:8080"}, headers=HX)
    assert "w1" in r.text
    from core import connections

    (c,) = connections.load()
    r = client.post(f"/connections/{c.id}/delete", headers=HX)
    assert "w1" not in r.text


# ---- new job wizard ----------------------------------------------------------

def test_new_job_modal_states(client, fake_store):
    assert "No provider found" in client.get("/jobs/_new").text
    from core import providers

    providers.create(nickname="acct", api_key="sk-or-v1-abcdefghijk")
    html = client.get("/jobs/_new").text
    assert "Queue migration" in html and "Re-embed the text" in html and "drift test" in html


def test_new_job_modal_without_store(client, provider):
    assert "No vector store connected" in client.get("/jobs/_new").text


def test_collections_and_preview_fragments(client, fake_store, provider, pricing_cache,
                                           installed_adapter):
    conn, store = fake_store
    _seed_docs(store)
    assert "docs" in client.get(f"/jobs/_new/collections?connection_id={conn.id}").text
    html = client.get("/jobs/_new/preview", params={
        "connection_id": conn.id, "source_collection": "docs",
        "source_model": "openai/text-embedding-3-small", "target_model": "baai/bge-m3",
        "mode": "adapter", "text_field": "text"}).text
    assert "te3-small_to_bge-m3" in html and "docs__bge_m3" in html and "tokens/row" in html


def test_preview_offers_download_when_missing(client, fake_store, pricing_cache):
    conn, store = fake_store
    _seed_docs(store, dim=1536)
    html = client.get("/jobs/_new/preview", params={
        "connection_id": conn.id, "source_collection": "docs",
        "source_model": "openai/text-embedding-ada-002", "target_model": "baai/bge-m3",
        "mode": "adapter"}).text
    assert "Download adapter" in html


def test_create_job_validation_and_success(client, fake_store, provider, installed_adapter):
    conn, store = fake_store
    _seed_docs(store)
    p, _ = provider
    base = {"connection_id": conn.id, "source_collection": "docs", "provider_id": p.id,
            "source_model": "openai/text-embedding-3-small", "target_model": "baai/bge-m3",
            "mode": "adapter", "text_field": "text"}
    bad = client.post("/jobs", data={**base, "target_model": base["source_model"]}, headers=HX)
    assert bad.status_code == 422 and "different models" in bad.text
    ok = client.post("/jobs", data=base, headers=HX)
    assert ok.headers["HX-Redirect"].startswith("/jobs/")
    job_id = ok.headers["HX-Redirect"].rsplit("/", 1)[1]
    from core.registry import get_registry

    job = get_registry().get(job_id)
    assert job.mode is JobMode.ADAPTER and job.target_collection == "docs__bge_m3"


# ---- job page, dock, SSE ----------------------------------------------------

@pytest.fixture
def job(registry, fake_store):
    conn, _ = fake_store
    return registry.create_job(source_model="a/x", target_model="b/y", rows_total=10_000,
                               adapter_pair_id=None, mode=JobMode.REEMBED,
                               connection_id=conn.id, source_collection="docs",
                               target_collection="docs2")


def test_job_page_has_dock(client, job):
    html = client.get(f"/jobs/{job.id}").text
    for label in ("Halve the batch size", "Pause", "Stop the job", "Double the batch size"):
        assert label in html
    assert 'data-live="1"' in html          # queued job is watched (the old bar bug)


def test_dock_actions(client, job, registry):
    r = client.post(f"/jobs/{job.id}/control/faster", headers=HX)
    assert "512" in r.text
    client.post(f"/jobs/{job.id}/control/slower", headers=HX)
    client.post(f"/jobs/{job.id}/control/slower", headers=HX)
    assert registry.get(job.id).batch_size == 128
    r = client.post(f"/jobs/{job.id}/control/pause", headers=HX)
    assert registry.get(job.id).status is JobStatus.PAUSED and 'aria-label="Resume"' in r.text
    client.post(f"/jobs/{job.id}/control/resume", headers=HX)
    assert registry.get(job.id).status is JobStatus.QUEUED
    r = client.post(f"/jobs/{job.id}/control/delete", headers=HX)
    assert "stop it first" in r.text           # not deletable while live
    client.post(f"/jobs/{job.id}/control/stop", headers=HX)
    r = client.post(f"/jobs/{job.id}/control/delete", headers=HX)
    assert r.headers.get("HX-Redirect") == "/" and registry.try_get(job.id) is None


def test_sse_stream_ends_for_finished_job(client, job, registry):
    registry.mark_finished(job.id, JobStatus.DONE)
    with client.stream("GET", f"/jobs/{job.id}/stream") as r:
        body = "".join(r.iter_text())
    assert "event: progress" in body and "event: end" in body and '"status": "done"' in body


def test_progress_fragment(client, job):
    assert 'id="progress"' in client.get(f"/jobs/{job.id}/progress").text


# ---- drift --------------------------------------------------------------

def test_drift_page_states(client):
    assert "No provider found" in client.get("/drift").text


def test_drift_confirm_and_run(client, qdrant_mem, provider, pricing_cache):
    conn, _ = qdrant_mem
    p, _ = provider
    q = {"provider_id": p.id, "model_id": "openai/text-embedding-3-small",
         "connection_id": conn.id}
    confirm = client.get("/drift/_confirm", params=q).text
    assert "Continue and pay" in confirm and "upstream host" in confirm and "Cancel" in confirm
    first = client.post("/drift/run", data=q).text
    assert "Footprint saved" in first
    second = client.post("/drift/run", data=q).text
    assert "Stable" in second
    assert "openai/text-embedding-3-small" in client.get("/drift").text


# ---- settings -----------------------------------------------------------

def test_export_has_no_secrets(client, provider, job):
    r = client.get("/settings/export")
    assert r.headers["content-type"] == "application/zip"
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()
    assert "queryn.db" in names and "providers.json" in names and "secrets.json" not in names
    for n in names:
        assert b"sk-or-v1-test-key-1234" not in zf.read(n)


def test_delete_requires_confirmation(client, job, registry):
    r = client.post("/settings/delete", data={"scope": "jobs", "confirm": "nope"})
    assert r.status_code == 422 and registry.try_get(job.id) is not None
    r = client.post("/settings/delete", data={"scope": "all", "confirm": "delete"})
    assert r.status_code == 200 and registry.is_empty()
    assert client.get("/", follow_redirects=False).headers["location"] == "/setup"


def test_report_cta_everywhere(client, fake_store):
    for path in ("/?skip_setup=1", "/settings", "/adapters"):
        assert "mailto:mirco.delux@gmail.com" in client.get(path).text


# ---- v0.2.1 additions ---------------------------------------------------------

def test_assets_are_cache_busted(client, fake_store):
    html = client.get("/settings").text
    assert "/static/queryn.css?v=" in html and "/static/queryn.js?v=" in html


def test_settings_import_roundtrip(client, job, registry):
    blob = client.get("/settings/export").content
    r = client.post("/settings/import", files={"file": ("e.zip", blob, "application/zip")})
    assert r.status_code == 200 and "already existed" in r.text
    bad = client.post("/settings/import", files={"file": ("e.zip", b"nope", "application/zip")})
    assert bad.status_code == 422 and "isn&#39;t a zip" in bad.text


def test_adapter_picker_has_search_toolbar(client):
    html = client.get("/adapters").text
    assert 'class="picker-bar"' in html and 'type="search"' in html
    assert html.index('class="picker-bar"') < html.index('<table')     # toolbar on top
    assert 'data-q="ada-002_to_bge-m3' in html
    step3 = client.get("/setup?step=3").text
    assert 'class="picker-bar"' in step3 and 'name="next" value="/setup?step=4"' in step3


def test_drift_page_shows_footprint_dates(client, qdrant_mem, provider, pricing_cache):
    conn, _ = qdrant_mem
    p, _ = provider
    q = {"provider_id": p.id, "model_id": "openai/text-embedding-3-small",
         "connection_id": conn.id}
    assert "No footprint yet" in client.get("/drift/_confirm", params=q).text
    client.post("/drift/run", data=q)
    confirm = client.get("/drift/_confirm", params=q).text
    assert "Compares with the footprint from" in confirm and "UTC" in confirm
    second = client.post("/drift/run", data=q).text
    assert "Compared with" in second and "new footprint" in second
    page = client.get("/drift").text
    assert "Saved footprints" in page and "Compared with footprint from" in page


def test_dock_shows_batch_range(client, job):
    html = client.get(f"/jobs/{job.id}").text
    assert "rows per batch · 2–5,000" in html

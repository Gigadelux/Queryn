"""Live adapter catalog from the HF Hub, with list_repos / fetch_config faked."""

import copy
import hashlib
import json
import shutil

import pytest

from core import catalog
from services import adapter_store, hub_catalog
from tests.conftest import FIXTURES
from tests.fakes import make_onnx_adapter

EXAMPLE = json.loads((FIXTURES / "adapter_config.example.json").read_text())
NS = "QuerynAi/queryn-adapter-"


def cfg_for(pair: str, *, cos: float = 0.9, sha256: str | None = None) -> dict:
    src, tgt = pair.split("_to_")
    c = copy.deepcopy(EXAMPLE)
    c.update(pair_id=pair, source_model=src, target_model=tgt, best_test_cos=cos)
    if sha256:
        c["files"]["model.onnx"]["sha256"] = sha256
    return c


class FakeHub:
    """repo_id -> (sha, config). Records which configs were downloaded."""

    def __init__(self, repos: dict[str, tuple[str, dict]]):
        self.repos = repos
        self.fetched: list[tuple[str, str]] = []
        self.down = False

    def list_repos(self):
        if self.down:
            raise ConnectionError("hub unreachable")
        return [{"repo_id": r, "sha": sha, "last_modified": "2026-08-30T20:57:55+00:00"}
                for r, (sha, _) in self.repos.items()]

    def fetch_config(self, repo_id, sha):
        self.fetched.append((repo_id, sha))
        got_sha, cfg = self.repos[repo_id]
        assert sha == got_sha, "config must be fetched at the listed revision"
        return cfg


@pytest.fixture
def hub(monkeypatch, registry):
    fh = FakeHub({
        NS + "ada-002_to_bge-m3": ("rev1", cfg_for("ada-002_to_bge-m3", cos=0.866832)),
        NS + "te3-small_to_bge-m3": ("revA", cfg_for("te3-small_to_bge-m3", cos=0.87)),
        NS + "bge-m3_to_newmodel": ("revN", cfg_for("bge-m3_to_newmodel", cos=0.95)),
    })
    monkeypatch.setattr(hub_catalog, "list_repos", fh.list_repos)
    monkeypatch.setattr(hub_catalog, "fetch_config", fh.fetch_config)
    return fh


def test_parse_config_maps_every_field():
    e = hub_catalog.parse_config(EXAMPLE, NS + "ada-002_to_bge-m3", "rev1")
    assert (e["pair_id"], e["source_model"], e["target_model"]) == (
        "ada-002_to_bge-m3", "ada-002", "bge-m3")
    assert (e["in_dim"], e["out_dim"], e["architecture"], e["best_epoch"]) == (1536, 1024, "linear", 15)
    assert e["best_test_cos"] == 0.866832 and e["opset"] == 17
    assert e["files"]["model.onnx"]["sha256"].startswith("4c31f44df29b")
    assert e["converted_at"] == "2026-08-30T20:45:22+00:00" and e["revision"] == "rev1"


@pytest.mark.parametrize("mutate, msg", [
    (lambda c: c.pop("io"), "missing"),
    (lambda c: c["files"].pop("model.onnx"), "sha256"),
    (lambda c: c.update(pair_id="other_to_thing"), "repo name"),
])
def test_bad_configs_rejected(mutate, msg):
    c = copy.deepcopy(EXAMPLE)
    mutate(c)
    with pytest.raises(hub_catalog.ConfigError, match=msg):
        hub_catalog.parse_config(c, NS + "ada-002_to_bge-m3", "rev1")


def test_catalog_comes_from_the_hub(hub):
    meta = catalog.catalog_meta()
    assert meta["source"] == "hub" and not meta["stale"] and meta["pair_count"] == 3
    new = catalog.manifest_entry("bge-m3_to_newmodel")       # not in any local manifest
    assert new is not None and new.source == "hub" and new.revision == "revN"
    a = catalog.pick_adapter_by_ids("openai/text-embedding-ada-002", "baai/bge-m3")
    assert a.best_test_cos == 0.866832 and a.repo_id == NS + "ada-002_to_bge-m3"
    assert catalog.model_dim("bge-m3") == 1024


def test_refresh_is_incremental_by_revision(hub, settings):
    hub_catalog.snapshot(force=True)
    assert len(hub.fetched) == 3                             # cold: every config
    hub.fetched.clear()
    hub_catalog.snapshot(force=True)
    assert hub.fetched == []                                 # warm: nothing changed
    hub.repos[NS + "te3-small_to_bge-m3"] = ("revB", cfg_for("te3-small_to_bge-m3", cos=0.91))
    del hub.repos[NS + "bge-m3_to_newmodel"]
    snap = hub_catalog.snapshot(force=True)
    assert hub.fetched == [(NS + "te3-small_to_bge-m3", "revB")]
    assert set(snap["entries"]) == {"ada-002_to_bge-m3", "te3-small_to_bge-m3"}
    assert snap["entries"]["te3-small_to_bge-m3"]["best_test_cos"] == 0.91
    assert json.loads(settings.hub_catalog_path.read_text())["entries"]["te3-small_to_bge-m3"]["revision"] == "revB"


def test_ttl_cache_avoids_network(hub):
    hub_catalog.snapshot()
    hub.down = True                                          # would raise if listed again
    hub_catalog.reset_memo()                                 # forces a read from disk
    assert hub_catalog.snapshot()["stale"] is False


def test_broken_repo_is_skipped_not_fatal(hub):
    bad = cfg_for("ada-002_to_me5-large")
    bad.pop("io")
    hub.repos[NS + "ada-002_to_me5-large"] = ("revX", bad)
    snap = hub_catalog.snapshot(force=True)
    assert "ada-002_to_me5-large" not in snap["entries"] and len(snap["entries"]) == 3
    assert snap["errors"][0]["repo_id"] == NS + "ada-002_to_me5-large"
    assert catalog.catalog_meta()["skipped"]


def test_offline_serves_stale_cache_then_bundled(hub, settings, monkeypatch):
    hub_catalog.snapshot(force=True)
    hub.down = True
    snap = hub_catalog.snapshot(force=True)
    assert snap["stale"] and "unreachable" in snap["error"] and len(snap["entries"]) == 3
    catalog.reset()
    # still within the TTL: the cached Hub list keeps serving (not the bundled one)
    assert catalog.catalog_meta()["source"] == "hub"
    assert catalog.manifest_entry("bge-m3_to_newmodel") is not None

    # past the TTL and still unreachable: served, but flagged stale
    data = json.loads(settings.hub_catalog_path.read_text())
    data["fetched_at"] -= 7 * 3600
    settings.hub_catalog_path.write_text(json.dumps(data))
    hub_catalog.reset_memo()
    catalog.reset()
    meta = catalog.catalog_meta()
    assert meta["source"] == "hub" and meta["stale"] and "unreachable" in meta["error"]

    settings.hub_catalog_path.unlink()
    hub_catalog.reset_memo()
    catalog.reset()
    assert hub_catalog.snapshot(force=True) is None
    meta = catalog.catalog_meta()
    assert meta["source"] in ("local", "bundled") and meta["pair_count"] >= 40


def test_install_pinned_to_revision_and_update_detection(hub, tmp_path, settings):
    pair = "ada-002_to_bge-m3"
    built = tmp_path / "built"
    make_onnx_adapter(built, pair, 6, 4)
    digest = hashlib.sha256((built / "model.onnx").read_bytes()).hexdigest()
    shipped = cfg_for(pair, sha256=digest)
    (built / "config.json").write_text(json.dumps(shipped))
    hub.repos[NS + pair] = ("rev1", shipped)
    calls = []

    def fetch(repo, filename, dest, revision=None):
        calls.append((repo, filename, revision))
        shutil.copyfile(built / filename, dest / filename)
        return dest / filename

    (res,) = adapter_store.download([pair], fetch=fetch)
    assert res.ok, res.message
    assert {c[2] for c in calls} == {"rev1"}                 # pinned to the catalog revision
    a = catalog.pick_adapter("ada-002", "bge-m3")
    assert a.installed and a.installed_revision == "rev1" and not a.update_available

    hub.repos[NS + pair] = ("rev2", shipped)                 # new commit on the Hub
    hub_catalog.snapshot(force=True)
    a = catalog.pick_adapter("ada-002", "bge-m3")
    assert a.update_available


def test_install_rejects_config_that_disagrees_with_model(hub, tmp_path):
    pair = "ada-002_to_bge-m3"
    built = tmp_path / "built"
    make_onnx_adapter(built, pair, 6, 4)
    digest = hashlib.sha256((built / "model.onnx").read_bytes()).hexdigest()
    hub.repos[NS + pair] = ("rev1", cfg_for(pair, sha256=digest))
    (built / "config.json").write_text(json.dumps(cfg_for(pair, sha256="f" * 64)))

    def fetch(repo, filename, dest, revision=None):
        shutil.copyfile(built / filename, dest / filename)
        return dest / filename

    (res,) = adapter_store.download([pair], fetch=fetch)
    assert not res.ok and "its own config.json" in res.message


def test_adapters_page_shows_hub_source_and_refresh(hub):
    from fastapi.testclient import TestClient

    from main import create_app

    with TestClient(create_app(start_runner=False)) as client:
        html = client.get("/adapters").text
        assert "Catalog from Hugging Face" in html and "3 adapters" in html
        assert "bge-m3_to_newmodel" in html and 'action="/adapters/refresh"' in html
        hub.repos[NS + "ada-002_to_te3-small"] = ("revZ", cfg_for("ada-002_to_te3-small"))
        r = client.post("/adapters/refresh")
        assert "Catalog refreshed: 4 adapters, 1 changed" in r.text
        hub.down = True
        r = client.post("/adapters/refresh")
        assert "Couldn&#39;t reach Hugging Face" in r.text and "ada-002_to_te3-small" in r.text


def test_offline_env_never_calls_hub(monkeypatch, registry):
    from core import config

    monkeypatch.setenv("QUERYN_OFFLINE", "1")
    config.get_settings.cache_clear()

    def boom():
        raise AssertionError("network used in offline mode")

    monkeypatch.setattr(hub_catalog, "list_repos", boom)
    assert hub_catalog.snapshot(force=True) is None
    assert catalog.catalog_meta()["source"] in ("local", "bundled")


def test_fresh_install_is_not_flagged_as_update_in_html(hub, tmp_path):
    """Regression: a row dict key named `update` resolved to dict.update in Jinja."""
    from fastapi.testclient import TestClient

    from main import create_app
    from core.models import utcnow
    from core.registry import get_registry

    with get_registry().conn() as conn:
        conn.execute("INSERT INTO adapters_installed VALUES (?,?,?,?,?)",
                     ("ada-002_to_bge-m3", "rev1", "x", "/tmp/x", utcnow().isoformat()))
    with TestClient(create_app(start_runner=False)) as client:
        html = client.get("/adapters").text
    assert "update available" not in html and "downloaded</span>" in html
    assert "checked just now" in html                       # epoch fetched_at is formatted


def test_date_filters_accept_epoch_and_iso():
    from endpoints.v1.view import fmt_ago, fmt_date

    assert fmt_date(0) == "1 Jan 1970, 00:00 UTC"
    assert fmt_date("2026-08-30T20:45:22+00:00") == "30 Aug 2026, 20:45 UTC"
    assert fmt_ago(0).endswith("years ago")


# ---- deprecated tag -----------------------------------------------------------

def test_deprecated_models_rule():
    from core.models import AdapterInfo

    def info(src, tgt):
        return AdapterInfo(pair_id=f"{src}_to_{tgt}", source_model=src, target_model=tgt,
                           in_dim=1, out_dim=1, architecture="linear", best_test_cos=0.9)

    live = {"openai/text-embedding-3-small", "baai/bge-m3"}
    assert catalog.deprecated_models(info("te3-small", "bge-m3"), live) == []
    assert catalog.deprecated_models(info("te3-small", "nemotron-1b-free"), live) == ["nemotron-1b-free"]
    assert catalog.deprecated_models(info("ada-002", "me5-large"), live) == ["ada-002", "me5-large"]
    # local model: never deprecated; unknown list (offline): nothing flagged
    assert catalog.deprecated_models(info("fastembed-bge-small", "bge-m3"), live) == []
    assert catalog.deprecated_models(info("ada-002", "me5-large"), set()) == []
    # either alias counts (nemotron has a ':free' id too)
    assert catalog.deprecated_models(info("nemotron-1b-free", "bge-m3"),
                                     live | {"nvidia/llama-nemotron-embed-vl-1b-v2:free"}) == []


def test_adapters_page_tags_deprecated_with_explanation(hub, pricing_cache):
    """Fixture model list has te3-small, ada-002, bge-m3, qwen3-8b, pplx, but not
    multilingual-e5-large and not the old nemotron-vl → pairs using those are tagged."""
    from fastapi.testclient import TestClient

    from main import create_app

    hub.repos[NS + "ada-002_to_me5-large"] = ("revM", cfg_for("ada-002_to_me5-large"))
    hub_catalog.snapshot(force=True)
    with TestClient(create_app(start_runner=False)) as client:
        html = client.get("/adapters").text
    row = html.split('data-q="ada-002_to_me5-large')[1].split("</tr>")[0]
    assert "badge-deprecated" in row and "OpenRouter no longer lists me5-large" in row
    assert "This adapter still works" in row and "deprecated" in row.split('"')[0]  # searchable
    ok = html.split('data-q="ada-002_to_bge-m3')[1].split("</tr>")[0]
    assert "badge-deprecated" not in ok


def test_no_deprecated_tags_when_model_list_unknown(hub):
    from fastapi.testclient import TestClient

    from main import create_app

    with TestClient(create_app(start_runner=False)) as client:
        assert "badge-deprecated" not in client.get("/adapters").text


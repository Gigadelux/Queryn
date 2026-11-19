import json
import time

import httpx
import respx

from services import pricing
from tests.conftest import FIXTURES

BASE = "https://openrouter.ai/api/v1"


def _mock_ok():
    respx.get(f"{BASE}/models").mock(return_value=httpx.Response(
        200, json=json.loads((FIXTURES / "openrouter_models.json").read_text())))
    respx.get(f"{BASE}/embeddings/models").mock(return_value=httpx.Response(
        200, json=json.loads((FIXTURES / "openrouter_embeddings_models.json").read_text())))


@respx.mock
def test_fetch_parses_both_endpoints(settings):
    _mock_ok()
    snap = pricing.snapshot(force=True)
    assert not snap["stale"]
    emb = {m.id for m in pricing.list_embedding_models()}
    assert "openai/text-embedding-3-small" in emb
    # /models only carries chat models — none of them are embedders
    assert all(m["is_embedding"] for k, m in snap["models"].items() if k in emb)
    assert pricing.price_per_token("openai/text-embedding-3-small") == 2e-8
    assert pricing.get("openai/text-embedding-3-small").price_per_mtok == 0.02
    assert settings.pricing_cache_path.exists()


@respx.mock
def test_cache_is_used_within_ttl(settings):
    _mock_ok()
    pricing.snapshot(force=True)
    pricing.reset_memo()
    route = respx.get(f"{BASE}/models")
    pricing.snapshot()
    assert route.call_count == 1            # still the first call — served from disk cache


@respx.mock
def test_offline_falls_back_to_stale_cache(settings):
    _mock_ok()
    pricing.snapshot(force=True)
    data = json.loads(settings.pricing_cache_path.read_text())
    data["fetched_at"] = time.time() - 10 * 24 * 3600
    settings.pricing_cache_path.write_text(json.dumps(data))
    pricing.reset_memo()
    respx.get(f"{BASE}/models").mock(side_effect=httpx.ConnectError("down"))
    snap = pricing.snapshot()
    assert snap["stale"] and snap["models"]


@respx.mock
def test_offline_without_cache_is_empty_not_crash(settings):
    respx.get(f"{BASE}/models").mock(side_effect=httpx.ConnectError("down"))
    snap = pricing.snapshot()
    assert snap["stale"] and snap["models"] == {}
    assert pricing.price_per_token("x") is None


def test_free_model_price_is_zero(pricing_cache):
    assert pricing.price_per_token("nvidia/nemotron-3-embed-1b:free") == 0.0

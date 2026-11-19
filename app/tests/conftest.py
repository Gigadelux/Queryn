"""Shared fixtures. Every test gets a fresh QUERYN_DATA_DIR and fresh caches, so
nothing touches app/data or the network."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

FIXTURES = Path(__file__).parent / "data"


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch, request):
    monkeypatch.setenv("QUERYN_DATA_DIR", str(tmp_path / "data"))
    # No test touches the HF Hub; only test_hub_catalog.py opts back in (with fakes).
    if not request.node.module.__name__.endswith("test_hub_catalog"):
        monkeypatch.setenv("QUERYN_OFFLINE", "1")
    else:
        monkeypatch.delenv("QUERYN_OFFLINE", raising=False)
    from core import catalog, config, registry
    from services import hub_catalog, pricing
    from services.connectors import translate_conn

    config.get_settings.cache_clear()
    registry.get_registry.cache_clear()
    pricing.reset_memo()
    hub_catalog.reset_memo()
    catalog.reset()
    translate_conn.clear_backends()
    translate_conn.clear_embedders()
    yield tmp_path / "data"
    hub_catalog.reset_memo()
    catalog.reset()
    translate_conn.clear_backends()
    translate_conn.clear_embedders()
    pricing.reset_memo()
    config.get_settings.cache_clear()
    registry.get_registry.cache_clear()


@pytest.fixture(autouse=True)
def no_network_pricing(request, monkeypatch):
    """Only test_pricing.py may exercise the real fetch path (under respx)."""
    if request.node.module.__name__.endswith("test_pricing"):
        return
    import httpx

    from services import pricing

    def offline(client=None):
        raise httpx.ConnectError("network disabled in tests")

    monkeypatch.setattr(pricing, "_fetch", offline)


@pytest.fixture
def settings(data_dir):
    from core.config import get_settings

    return get_settings()


@pytest.fixture
def registry(settings):
    from core.registry import get_registry

    return get_registry()


@pytest.fixture
def pricing_cache(settings):
    """Seed the pricing cache from the recorded OpenRouter responses (no network)."""
    import time

    from services import pricing

    models = pricing._parse(json.loads((FIXTURES / "openrouter_models.json").read_text()),
                            embedding=False)
    models.update(pricing._parse(
        json.loads((FIXTURES / "openrouter_embeddings_models.json").read_text()),
        embedding=True))
    settings.pricing_cache_path.write_text(json.dumps({"fetched_at": time.time(),
                                                       "models": models}))
    pricing.reset_memo()
    return models


@pytest.fixture
def fake_store(registry):
    """A FakeVectorStore registered as a saved connection."""
    from core import connections
    from services.connectors import translate_conn
    from tests.fakes import FakeVectorStore

    conn = connections.create(kind="qdrant", nickname="local-fake", url="http://fake")
    store = FakeVectorStore()
    translate_conn.register_backend(conn.id, store)
    return conn, store


@pytest.fixture
def qdrant_mem(registry):
    """A real in-memory Qdrant registered as a saved connection."""
    from core import connections
    from services.connectors import translate_conn
    from services.connectors.qdrant_conn import QdrantConn

    conn = connections.create(kind="qdrant", nickname="qdrant-mem", url="http://mem")
    backend = QdrantConn(":memory:")
    translate_conn.register_backend(conn.id, backend)
    return conn, backend


@pytest.fixture
def provider(registry):
    from core import providers
    from services.connectors import translate_conn
    from tests.fakes import FakeEmbedder

    p = providers.create(nickname="my-openrouter", api_key="sk-or-v1-test-key-1234")
    emb = FakeEmbedder(dim=8)
    translate_conn.register_embedder(p.id, emb)
    return p, emb


@pytest.fixture
def installed_adapter(settings, registry):
    """A real tiny ONNX adapter for te3-small → bge-m3 dims shrunk to 6 → 8."""
    from core.models import utcnow
    from tests.fakes import make_onnx_adapter

    pair = "te3-small_to_bge-m3"
    w = make_onnx_adapter(settings.adapter_dir(pair), pair, 6, 8)
    with registry.conn() as conn:
        conn.execute("INSERT INTO adapters_installed VALUES (?,?,?,?,?)",
                     (pair, "v1", "test", str(settings.adapter_dir(pair)),
                      utcnow().isoformat()))
    return pair, w


def unit(n: int, d: int, seed: int = 0) -> np.ndarray:
    v = np.random.default_rng(seed).standard_normal((n, d)).astype(np.float32)
    return v / np.linalg.norm(v, axis=1, keepdims=True)

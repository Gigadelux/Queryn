"""Model names are accepted leniently (adapter name, any case, no org prefix) and
stored as exact provider ids. Offline: uses the bundled catalog."""

import pytest

from core import catalog



@pytest.mark.parametrize("name", ["BAAI/bge-small-en-v1.5", "baai/bge-small-en-v1.5",
                                  "fastembed-bge-small", "FastEmbed-BGE-Small", "bge-small-en-v1.5"])
def test_fastembed_found_by_any_name(name):
    """Regression: only the exact, case-sensitive id matched, so the name the
    Adapters page shows (fastembed-bge-small) found no adapter."""
    a = catalog.pick_adapter_by_ids(name, "BAAI/bge-m3")
    assert a is not None and a.pair_id == "fastembed-bge-small_to_bge-m3"
    assert catalog.canonical_model_id(name) == "BAAI/bge-small-en-v1.5"


def test_canonical_ids():
    assert catalog.canonical_model_id("bge-m3") == "baai/bge-m3"
    assert catalog.canonical_model_id("text-embedding-3-small") == "openai/text-embedding-3-small"
    assert catalog.canonical_model_id("mistralai/mistral-embed-2312") == "mistralai/mistral-embed-2312"
    assert catalog.canonical_model_id("nvidia/llama-nemotron-embed-vl-1b-v2:free").endswith(":free")
    assert catalog.adapter_key("nope") is None


def test_job_created_with_adapter_name_stores_exact_ids(fake_store, provider, installed_adapter):
    from controllers import jobs_controller
    from tests.conftest import unit

    conn, store = fake_store
    store.add("docs", unit(20, 6), payloads=[{"text": "t"}] * 20)
    job = jobs_controller.create_job({
        "connection_id": conn.id, "source_collection": "docs", "mode": "adapter",
        "provider_id": provider[0].id, "text_field": "text",
        "source_model": "te3-small", "target_model": "BAAI/bge-m3"})
    assert (job.source_model, job.target_model) == ("openai/text-embedding-3-small", "baai/bge-m3")
    assert job.adapter_pair_id == "te3-small_to_bge-m3"

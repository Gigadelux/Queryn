import numpy as np
import pytest

from data.drift_corpus import CHUNKS, TOPICS
from services import drift


def test_corpus_shape():
    assert len(CHUNKS) == 100 and len(TOPICS) == 10
    assert len({c["id"] for c in CHUNKS}) == 100


def test_first_run_saves_footprint_in_users_vector_db(qdrant_mem, provider, pricing_cache):
    conn, q = qdrant_mem
    p, _ = provider
    run, report = drift.run(p, "baai/bge-m3", conn)
    assert run.kind == "footprint" and run.verdict == "footprint saved" and report is None
    coll = drift.collection_for("baai/bge-m3")
    assert coll == "queryn_drift__baai_bge_m3"
    assert q.count(coll) == 100


def test_second_run_compares_and_is_stable(qdrant_mem, provider, pricing_cache):
    conn, q = qdrant_mem
    p, _ = provider
    drift.run(p, "baai/bge-m3", conn)
    run, report = drift.run(p, "baai/bge-m3", conn)
    assert run.kind == "test" and run.verdict == "stable"
    assert report.mean_cos == pytest.approx(1.0, abs=1e-5)
    assert set(report.per_topic) == set(TOPICS)
    assert [r.kind for r in drift.history()] == ["test", "footprint"]


def test_drift_detected(fake_store, provider, pricing_cache):
    conn, _ = fake_store
    p, emb = provider
    drift.run(p, "baai/bge-m3", conn)
    emb.drift = 0.5
    run, report = drift.run(p, "baai/bge-m3", conn)
    assert run.verdict == "drifted" and report.min_cos < 0.99


def test_footprints_are_per_provider_account(fake_store, provider, pricing_cache, registry):
    from core import providers
    from services.connectors import translate_conn as tc
    from tests.fakes import FakeEmbedder

    conn, _ = fake_store
    p1, _ = provider
    drift.run(p1, "m/x", conn)
    p2 = providers.create(nickname="second", api_key="sk-or-v1-other-12345")
    tc.register_embedder(p2.id, FakeEmbedder(dim=8))
    run, _ = drift.run(p2, "m/x", conn)
    assert run.kind == "footprint"                 # p2 has no footprint of its own yet


def test_verdict_thresholds():
    assert drift.verdict_for(1.0, 0.99995) == "stable"
    assert drift.verdict_for(0.995, 0.97) == "minor drift"
    assert drift.verdict_for(0.9, 0.5) == "drifted"


def test_compare_dim_change():
    old = {c["id"]: np.ones(4, np.float32) for c in CHUNKS}
    new = {c["id"]: np.ones(8, np.float32) for c in CHUNKS}
    assert drift.compare(old, new).verdict.startswith("drifted")


def test_estimate_uses_live_price(pricing_cache):
    est = drift.estimate("openai/text-embedding-3-small")
    assert est["priced"] and est["cost_usd"] == pytest.approx(est["tokens"] * 2e-8)
    assert not drift.estimate("unknown/model")["priced"]


def test_footprints_are_dated(fake_store, provider, pricing_cache):
    conn, store = fake_store
    p, _ = provider
    first, _ = drift.run(p, "m/x", conn)
    assert first.baseline_ts is None
    payload = store.fetch_payload(drift.collection_for("m/x"),
                                  drift.point_id(p.id, "m/x", CHUNKS[0]["id"]))
    assert payload["ts"] == first.ts and payload["footprint_date"] == first.ts[:10]
    second, _ = drift.run(p, "m/x", conn)
    assert second.baseline_ts == first.ts           # compared against the dated footprint
    assert drift.history()[0].baseline_ts == first.ts
    (fp,) = drift.footprints()
    assert fp["ts"] == second.ts and fp["runs"] == 2 and fp["last_verdict"] == "stable"

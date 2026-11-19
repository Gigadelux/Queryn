import pytest

from services import estimator
from services.connectors import translate_conn as tc
from tests.conftest import unit


def test_estimate_from_real_read_and_live_price(fake_store, pricing_cache):
    conn, store = fake_store
    store.add("docs", unit(50, 1536),
              payloads=[{"text": "x" * 400} for _ in range(50)])   # ≈100 tokens/row
    est = estimator.estimate(conn=tc.TranslateConn(store), collection="docs",
                             text_field="text", source_model="openai/text-embedding-3-small",
                             target_model="baai/bge-m3", mode="adapter")
    assert est.rows == 50 and est.in_dim == 1536 and est.has_adapter
    assert est.tokens_per_row == pytest.approx(100, rel=0.01)
    assert est.priced and est.price_per_mtok == pytest.approx(0.01)
    assert est.est_reembed_cost_usd == pytest.approx(50 * 100 * 1e-8, rel=0.01)
    assert est.est_cost_usd <= est.est_reembed_cost_usd     # adapter = validation sample only


def test_unpriced_model_is_flagged(registry):
    est = estimator.estimate_from_sample(source_model="a/b", target_model="c/d", rows=10,
                                         in_dim=4, sample_texts=[], mode="reembed")
    assert not est.priced and not est.has_adapter and est.est_cost_usd == 0

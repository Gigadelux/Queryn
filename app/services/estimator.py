"""Pre-flight estimate for a migration — from a real read of the source.

1. Count the source collection and read its dim through translate_conn.
2. Sample up to 200 payloads of the text field → measured tokens/row.
3. Price with the *live* OpenRouter rate of the target model (services/pricing).

Adapter path: the only provider spend is the validation sample (re-embed N rows
to measure real cosine); compute runs locally. Re-embed path: every row's text
goes through the provider. Both numbers are always shown, because the gap is
what justifies the adapter.
"""

from __future__ import annotations

from core import catalog
from core.config import get_settings
from core.models import Estimate
from services import pricing

_BYTES_PER_FLOAT = 4
_ADAPTER_ROWS_PER_S = 20_000.0      # onnxruntime CPU incl. store I/O, conservative
_REEMBED_ROWS_PER_S = 400.0         # provider-bound
_FALLBACK_TOKENS_PER_ROW = 220.0    # corpus mean from the training pipeline


def estimate_from_sample(
    *,
    source_model: str,
    target_model: str,
    rows: int,
    in_dim: int | None,
    sample_texts: list[str],
    mode: str = "adapter",
) -> Estimate:
    s = get_settings()
    adapter = catalog.pick_adapter_by_ids(source_model, target_model)
    out_dim = adapter.out_dim if adapter else (
        catalog.MODEL_ROSTER.get(catalog.adapter_key(target_model) or "", 0) or 0)
    in_dim = in_dim or (adapter.in_dim if adapter else 0)

    tokens_per_row = (pricing.estimate_tokens(sample_texts) / len(sample_texts)
                      if sample_texts else _FALLBACK_TOKENS_PER_ROW)
    price = pricing.price_per_token(target_model)
    priced = price is not None
    p = price or 0.0

    reembed_cost = rows * tokens_per_row * p
    validate_rows = min(rows, s.validate_sample)
    adapter_cost = validate_rows * tokens_per_row * p

    use_adapter = mode == "adapter" and adapter is not None
    return Estimate(
        rows=rows,
        source_model=source_model,
        target_model=target_model,
        in_dim=in_dim,
        out_dim=out_dim,
        has_adapter=adapter is not None,
        adapter_cos=adapter.best_test_cos if adapter else None,
        requests=(rows + s.batch_size - 1) // s.batch_size,
        read_bytes=rows * in_dim * _BYTES_PER_FLOAT,
        write_bytes=rows * out_dim * _BYTES_PER_FLOAT,
        est_cost_usd=round(adapter_cost if use_adapter else reembed_cost, 6),
        est_reembed_cost_usd=round(reembed_cost, 6),
        est_seconds=round(rows / (_ADAPTER_ROWS_PER_S if use_adapter else _REEMBED_ROWS_PER_S), 1),
        tokens_per_row=round(tokens_per_row, 1),
        price_per_mtok=None if price is None else price * 1_000_000,
        priced=priced,
        sampled_rows=len(sample_texts),
    )


def estimate(
    *,
    conn,                       # TranslateConn
    collection: str,
    text_field: str,
    source_model: str,
    target_model: str,
    mode: str = "adapter",
    rows: int | None = None,
) -> Estimate:
    total = rows if rows is not None else conn.count(collection)
    dim = conn.dim(collection)
    sample = conn.sample_payloads(collection, text_field, 200) if text_field else []
    return estimate_from_sample(
        source_model=source_model, target_model=target_model, rows=total,
        in_dim=dim, sample_texts=sample, mode=mode,
    )

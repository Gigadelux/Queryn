import httpx
import pytest
import respx

from services.connectors.openrouter_conn import (
    OpenRouterConn,
    ProviderFatal,
    ProviderUnavailable,
)

URL = "https://openrouter.ai/api/v1/embeddings"


def _ok(n, dim=3, tokens=10, cost=None):
    usage = {"prompt_tokens": tokens}
    if cost is not None:
        usage["cost"] = cost
    return httpx.Response(200, json={
        "data": [{"index": i, "embedding": [float(i)] * dim} for i in reversed(range(n))],
        "usage": usage,
    })


def conn(**kw):
    return OpenRouterConn("sk-or-test", sleep=lambda s: None, **kw)


@respx.mock
def test_embed_sorts_by_index_and_reads_usage():
    respx.post(URL).mock(return_value=_ok(3, tokens=42, cost=0.001))
    res = conn().embed(["a", "b", "c"], "m")
    assert res.vectors.shape == (3, 3)
    assert res.vectors[2][0] == 2.0
    assert res.prompt_tokens == 42 and res.cost_usd == 0.001


@respx.mock
def test_retries_then_succeeds():
    route = respx.post(URL).mock(side_effect=[
        httpx.Response(429, headers={"Retry-After": "0"}),
        httpx.Response(503),
        httpx.ConnectError("boom"),
        _ok(1),
    ])
    assert conn().embed(["a"], "m").vectors.shape == (1, 3)
    assert route.call_count == 4


@respx.mock
def test_exhausted_retries_is_unavailable():
    respx.post(URL).mock(return_value=httpx.Response(503))
    with pytest.raises(ProviderUnavailable):
        conn(attempts=3).embed(["a"], "m")


@respx.mock
@pytest.mark.parametrize("code", [401, 402, 404])
def test_client_errors_are_fatal(code):
    respx.post(URL).mock(return_value=httpx.Response(code, json={"error": {"message": "x"}}))
    with pytest.raises(ProviderFatal):
        conn().embed(["a"], "m")


@respx.mock
def test_token_limit_on_200_truncates_and_retries():
    seen = []

    def handler(request):
        import json
        body = json.loads(request.content)
        seen.append(len(body["input"][0]))
        if len(seen) == 1:
            return httpx.Response(200, json={"error": {
                "message": "This model's maximum context length is 512 tokens, "
                           "however you requested 2000 tokens"}})
        return _ok(1)

    respx.post(URL).mock(side_effect=handler)
    conn().embed(["x" * 8000], "m")
    assert len(seen) == 2 and seen[1] < seen[0]


@respx.mock
def test_still_over_limit_after_three_truncations_is_fatal():
    respx.post(URL).mock(return_value=httpx.Response(200, json={"error": {
        "message": "maximum input length is 100 tokens"}}))
    with pytest.raises(ProviderFatal):
        conn().embed(["x" * 5000], "m")


def test_missing_key_is_fatal():
    with pytest.raises(ProviderFatal):
        OpenRouterConn("")

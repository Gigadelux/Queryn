"""OpenRouter embeddings client.

Ported from `Adapters/pipelines/embedding_pipeline.py::embed_openrouter`, which
survived embedding 349k rows × 7 models:

* 429 / 5xx / network errors → exponential backoff with jitter (Retry-After honoured)
* 402 (credits) and other 4xx → `ProviderFatal`, not retried
* HTTP 200 with `{"error": …}` and no `data` (OpenRouter's token-limit shape) →
  parse requested/limit from the message, proportionally truncate every text,
  retry up to 3 times
* retries exhausted → `ProviderUnavailable`, which the migrator turns into PAUSED
  (resume later) instead of FAILED

Only this file knows OpenRouter's wire format.
"""

from __future__ import annotations

import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx
import numpy as np


class ProviderError(RuntimeError):
    pass


class ProviderUnavailable(ProviderError):
    """Transient: rate limits, 5xx, network. Retries exhausted — pause and resume later."""


class ProviderFatal(ProviderError):
    """Non-retryable: bad key, no credits, unknown model, still over the token limit."""


@dataclass
class EmbedResult:
    vectors: np.ndarray           # (n, dim) float32
    prompt_tokens: int            # from `usage`, or a chars/4 estimate if absent
    cost_usd: float | None        # from `usage.cost` when OpenRouter reports it


_TOKEN_PHRASES = (
    "max_tokens_per_request",
    "maximum context length",
    "maximum request size",
    "maximum input length",
    "Input total size exceeds",
    "exceeds maximum allowed token size",
)


def _truncate_to_token_budget(texts: list[str], requested: int, budget: int) -> list[str]:
    ratio = (budget / max(1, requested)) * 0.85
    return [t[: max(50, int(len(t) * ratio))] for t in texts]


def _parse_token_error(err_msg: str) -> tuple[int, int] | None:
    if not any(p in err_msg for p in _TOKEN_PHRASES):
        return None
    m_req = re.search(r"Requested (\d+) tokens", err_msg)
    m_ctx = re.search(r"you requested (\d+) tokens", err_msg)
    m_got = re.search(r"got (\d+)", err_msg)
    m_input_exc = re.search(r"Input length (\d+) exceeds", err_msg)
    m_limit = re.search(r"maximum context length is (\d+)", err_msg)
    m_req_size = re.search(r"maximum request size is (\d+) tokens", err_msg)
    m_input_len = re.search(r"maximum input length is (\d+) tokens", err_msg)
    m_max_is = re.search(r"maximum is (\d+)", err_msg)
    m_max_tok = re.search(r"maximum allowed token size (\d+)", err_msg)

    req = m_req or m_ctx or m_got or m_input_exc
    per_text = m_limit or m_input_len or m_max_tok
    requested = (int(req.group(1)) if req
                 else int(per_text.group(1)) + 500 if per_text
                 else 310_000)
    budget = (int(m_limit.group(1)) - 100 if m_limit
              else int(m_input_len.group(1)) - 100 if m_input_len
              else int(m_max_tok.group(1)) - 100 if m_max_tok
              else int(m_req_size.group(1)) - 10_000 if m_req_size
              else int(m_max_is.group(1)) - 10_000 if m_max_is
              else 290_000)
    return requested, max(1, budget)


class OpenRouterConn:
    def __init__(
        self,
        api_key: str,
        base_url: str = "https://openrouter.ai/api/v1",
        *,
        attempts: int = 5,
        backoff_base_s: float = 1.0,
        backoff_max_s: float = 60.0,
        timeout_s: float = 120.0,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        should_abort: Callable[[], bool] | None = None,
    ) -> None:
        if not api_key:
            raise ProviderFatal("no API key configured for this provider")
        self.base_url = base_url.rstrip("/")
        self._key = api_key
        self.attempts = attempts
        self._base = backoff_base_s
        self._max = backoff_max_s
        self._client = client or httpx.Client(timeout=timeout_s)
        self._own_client = client is None
        self._sleep = sleep
        self._abort = should_abort or (lambda: False)

    # ---- helpers ----------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/queryn/queryn",
            "X-Title": "Queryn engine",
        }

    def _backoff(self, attempt: int) -> float:
        wait = min(self._max, self._base * (2 ** attempt))
        return wait * (0.5 + random.random() / 2)

    # ---- API ----------------------------------------------------------------

    def check_key(self) -> bool:
        """Cheap auth check (GET /key). True if OpenRouter accepts the key."""
        try:
            r = self._client.get(f"{self.base_url}/key", headers=self._headers(), timeout=15)
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    def embed(self, texts: list[str], model_id: str, *, _trunc: int = 0) -> EmbedResult:
        if not texts:
            return EmbedResult(np.zeros((0, 0), dtype=np.float32), 0, 0.0)
        texts = [t if (t and t.strip()) else " " for t in texts]
        payload = {"model": model_id, "input": texts, "encoding_format": "float"}
        url = f"{self.base_url}/embeddings"
        last: str = ""

        for attempt in range(self.attempts):
            if self._abort():
                raise ProviderUnavailable("aborted")
            try:
                r = self._client.post(url, headers=self._headers(), json=payload)
            except (httpx.TimeoutException, httpx.NetworkError,
                    httpx.RemoteProtocolError) as exc:
                last = f"network error: {exc}"
                self._sleep(self._backoff(attempt))
                continue

            if r.status_code == 429:
                last = "429 rate limited"
                retry_after = r.headers.get("Retry-After")
                try:
                    wait = float(retry_after) if retry_after else self._backoff(attempt)
                except ValueError:
                    wait = self._backoff(attempt)
                self._sleep(min(wait, self._max))
                continue
            if r.status_code >= 500:
                last = f"{r.status_code} server error"
                self._sleep(self._backoff(attempt))
                continue
            if r.status_code in (401, 403):
                raise ProviderFatal(f"OpenRouter rejected the API key ({r.status_code})")
            if r.status_code == 402:
                raise ProviderFatal("OpenRouter credits exhausted (402)")
            if 400 <= r.status_code < 500:
                raise ProviderFatal(f"OpenRouter {r.status_code} for {model_id}: {r.text[:200]}")

            body = r.json()
            if "data" not in body:
                err_msg = str((body.get("error") or {}).get("message", ""))
                tok = _parse_token_error(err_msg)
                if tok is not None:
                    if _trunc >= 3:
                        raise ProviderFatal(
                            f"still over the token limit after {_trunc} truncations: "
                            f"{err_msg[:160]}")
                    requested, budget = tok
                    return self.embed(_truncate_to_token_budget(texts, requested, budget),
                                      model_id, _trunc=_trunc + 1)
                # Upstream hiccup reported as a 200 — treat as transient.
                last = f"provider error: {err_msg[:160] or body}"
                self._sleep(self._backoff(attempt))
                continue

            items = sorted(body["data"], key=lambda x: x["index"])
            vecs = np.asarray([it["embedding"] for it in items], dtype=np.float32)
            usage = body.get("usage") or {}
            tokens = int(usage.get("prompt_tokens") or usage.get("total_tokens")
                         or sum(len(t) for t in texts) // 4)
            cost = usage.get("cost")
            return EmbedResult(vecs, tokens, float(cost) if cost is not None else None)

        raise ProviderUnavailable(
            f"OpenRouter unavailable after {self.attempts} attempts ({last})")

    def close(self) -> None:
        if self._own_client:
            self._client.close()

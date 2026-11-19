"""Shared helpers for the `try/` populate scripts.

- load_env()      read try/.env (names from try/example.env); the real environment wins
- setting()       one value, or None when missing or still an example placeholder
- load_items()    data/rag_sample.csv → one point per row: the whole sample_question
- embed()         EMBED_MODEL decides: fastembed-bge-small (default) runs locally with
                  FastEmbed; any other model goes through OpenRouter (OPENROUTER_API_KEY)
- point_id()      deterministic UUID per row, so re-running a script upserts
                  the same points instead of duplicating them
"""

from __future__ import annotations

import csv
import os
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE / ".env"
EXAMPLE_ENV = HERE / "example.env"
CSV_PATH = HERE / "data" / "rag_sample.csv"
LOCAL_QDRANT_PATH = HERE / "data" / "qdrant_local"

DEFAULT_COLLECTION = "queryn_try"
# EMBED_MODEL takes a Queryn model name (the names the adapters use) or an exact
# OpenRouter model id. The default, fastembed-bge-small, runs locally with FastEmbed:
# no key, no cost. Vectors from any of these models can later be migrated by the
# engine with a trained adapter (e.g. fastembed-bge-small_to_bge-m3).
DEFAULT_EMBED_MODEL = "fastembed-bge-small"
FASTEMBED_MODEL = "BAAI/bge-small-en-v1.5"          # what fastembed-bge-small is
LOCAL_MODELS = {"fastembed-bge-small": FASTEMBED_MODEL, FASTEMBED_MODEL: FASTEMBED_MODEL}
# Queryn model name → exact OpenRouter id (same table as the engine's catalog).
OPENROUTER_MODELS = {
    "ada-002": "openai/text-embedding-ada-002",
    "te3-small": "openai/text-embedding-3-small",
    "qwen3-emb-8b": "qwen/qwen3-embedding-8b",
    "bge-m3": "baai/bge-m3",
    "me5-large": "intfloat/multilingual-e5-large",
    "pplx-embed-1": "perplexity/pplx-embed-v1-0.6b",
    "nemotron-1b-free": "nvidia/llama-nemotron-embed-vl-1b-v2:free",
}
OPENROUTER_URL = "https://openrouter.ai/api/v1/embeddings"

_NS = uuid.UUID("2b6f0d55-4c1e-4f0e-9a51-7a5e1c0ffee1")


def _parse_env_file(path: Path) -> dict[str, str]:
    """Tolerant .env parser: `KEY=value`, `KEY = value`, quotes, comments."""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].strip()
        out[key] = value
    return out


_ENV: dict[str, str] | None = None
_PLACEHOLDERS: dict[str, str] | None = None


def load_env() -> dict[str, str]:
    global _ENV, _PLACEHOLDERS
    if _ENV is None:
        _ENV = _parse_env_file(ENV_FILE)
        _PLACEHOLDERS = _parse_env_file(EXAMPLE_ENV)
    return _ENV


# Only connection settings can be "placeholders": their example.env values are fake
# (example_url, example_api_key, sk-...), so a .env copied without editing must fall
# back to the local database. Choices like EMBED_MODEL or POPULATING_COLLECTION are
# real values even when they match example.env, and are always honoured.
_PLACEHOLDER_CHECKED = {"WEAVIATE_API_KEY", "WEAVIATE_DB_URL", "QDRANT_API_KEY",
                        "QDRANT_URL", "OPENROUTER_API_KEY"}


def setting(name: str) -> str | None:
    """Real env var > try/.env. Missing or empty → None. For connection settings,
    a value still equal to its example.env placeholder also counts as missing."""
    env = load_env()
    value = (os.environ.get(name) or env.get(name) or "").strip()
    if not value:
        return None
    if (name in _PLACEHOLDER_CHECKED and _PLACEHOLDERS
            and _PLACEHOLDERS.get(name) == value):
        return None
    return value


def collection_name() -> str:
    return setting("POPULATING_COLLECTION") or DEFAULT_COLLECTION


def env_source() -> str:
    return "try/.env" if ENV_FILE.exists() else "no try/.env file"


# ---- data -----------------------------------------------------------------

def load_items(path: Path = CSV_PATH) -> list[dict]:
    """One point per CSV row. Only `sample_question` is embedded, whole (no
    chunking); it goes in the `text` field, which is what Queryn's new-migration
    form expects by default. Topic and ground-truth answer ride along as payload."""
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    def clean(value: str) -> str:
        # the CSV wraps every question/answer in a literal pair of quotes
        v = (value or "").strip()
        return v[1:-1].strip() if len(v) >= 2 and v[0] == v[-1] == '"' else v

    items = []
    for i, row in enumerate(rows):
        qid = f"q{i:03d}"
        items.append({
            "id": point_id(qid),
            "question_id": qid,
            "text": clean(row["sample_question"]),
            "topic": clean(row["ki_topic"]),
            "ground_truth": clean(row["sample_ground_truth"]),
            "row_index": i,
            "embedding_model": embed_model()["model_id"],
            "embedding_model_key": embed_model()["key"],
            "source": "kaggle:dkhundley/sample-rag-knowledge-item-dataset (MIT)",
        })
    return items


def point_id(key: str) -> str:
    return str(uuid.uuid5(_NS, key))


# ---- embeddings -------------------------------------------------------------

class EmbedConfigError(SystemExit):
    pass


def embed_model() -> dict:
    """Resolve EMBED_MODEL → {key, model_id, provider}. Unset/placeholder → default."""
    raw = setting("EMBED_MODEL") or DEFAULT_EMBED_MODEL
    if raw in LOCAL_MODELS:
        return {"key": "fastembed-bge-small", "model_id": LOCAL_MODELS[raw],
                "provider": "fastembed (local)"}
    if raw in OPENROUTER_MODELS:
        return {"key": raw, "model_id": OPENROUTER_MODELS[raw], "provider": "OpenRouter"}
    if "/" in raw:                                   # an exact OpenRouter id
        key = next((k for k, v in OPENROUTER_MODELS.items() if v == raw), raw)
        return {"key": key, "model_id": raw, "provider": "OpenRouter"}
    known = ", ".join(["fastembed-bge-small", *OPENROUTER_MODELS])
    raise EmbedConfigError(f"✗ EMBED_MODEL={raw!r} isn't a known model. Use one of: {known}, "
                           "or an exact OpenRouter id like openai/text-embedding-3-small.")


def embed(texts: list[str]) -> list[list[float]]:
    """Embed every text whole, in one call (FastEmbed locally, else OpenRouter)."""
    m = embed_model()
    if m["provider"].startswith("fastembed"):
        from fastembed import TextEmbedding

        model = TextEmbedding(model_name=m["model_id"])   # ~70 MB, downloaded once
        return [v.tolist() for v in model.embed(texts)]
    return _embed_openrouter(texts, m["model_id"])


def _embed_openrouter(texts: list[str], model_id: str) -> list[list[float]]:
    import time

    import httpx

    key = setting("OPENROUTER_API_KEY")
    if not key:
        raise EmbedConfigError(
            f"✗ EMBED_MODEL uses OpenRouter ({model_id}) but OPENROUTER_API_KEY isn't set "
            "in try/.env. Add the key, or set EMBED_MODEL = fastembed-bge-small to embed locally.")
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
               "X-Title": "Queryn try/"}
    payload = {"model": model_id, "input": texts, "encoding_format": "float"}
    last = ""
    for attempt in range(5):
        try:
            r = httpx.post(OPENROUTER_URL, headers=headers, json=payload, timeout=120)
        except httpx.HTTPError as exc:
            last = str(exc)
        else:
            if r.status_code in (401, 403):
                raise EmbedConfigError("✗ OpenRouter rejected OPENROUTER_API_KEY.")
            if r.status_code == 402:
                raise EmbedConfigError("✗ OpenRouter: no credits left on this key (402).")
            if 400 <= r.status_code < 500 and r.status_code != 429:
                raise EmbedConfigError(f"✗ OpenRouter {r.status_code} for {model_id}: {r.text[:200]}")
            if r.status_code == 200:
                body = r.json()
                if "data" in body:
                    rows = sorted(body["data"], key=lambda d: d["index"])
                    return [row["embedding"] for row in rows]
                last = str((body.get("error") or {}).get("message", body))[:200]
            else:
                last = f"HTTP {r.status_code}"
        time.sleep(min(30, 2 ** attempt))
    raise EmbedConfigError(f"✗ OpenRouter embedding failed after 5 attempts: {last}")


def summary(store: str, where: str, collection: str, items: list[dict], dim: int) -> str:
    m = embed_model()
    return (f"\n✓ {store}: {len(items)} questions (one vector each) "
            f"→ collection '{collection}' at {where}\n"
            f"  vectors: {m['key']} = {m['model_id']} via {m['provider']} ({dim}-d), "
            f"text field: 'text'")

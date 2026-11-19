# Queryn engine (`app/`)

The local migration engine: move a vector collection from one embedding model's
space into another's, either by **translating** the stored vectors with a trained
adapter (runs locally, no re-embedding) or by **re-embedding** the stored text
through your provider.

## Run it

```bash
cd app
uv sync
uv run uvicorn main:app --reload      # http://127.0.0.1:8000
```

On first boot the dashboard sends you to **/setup**:

1. **Vector store**: connect your Qdrant (`http://localhost:6333`) or Weaviate
   (`http://localhost:8080`). For local experiments without Docker, Qdrant also
   accepts `file:///absolute/path` (embedded, one process at a time).
2. **Provider**: an OpenRouter account (nickname + API key). It supplies live
   model ids and prices, re-embeds text, and checks migration quality.
3. **Adapters**: the list is built live from each
   `huggingface.co/QuerynAi/queryn-adapter-<pair>` repo's `config.json` (cached 6 h,
   with a Refresh button). Search it and tick only the pairs you need. The toolbar with the
   Download button stays at the top while you scroll. Each download is pinned to the
   listed revision and its sha256 is verified.

Then use **New migration**: pick the store and collection, the exact model ids, the
method (adapter or re-embed), and optionally a drift check first. Job pages
stream live progress and have a dock: ⏮ halves the batch, ⏯ pauses or resumes, ⏹
stops, ⏭ doubles the batch. Batch size always stays between 2 vectors and half the
job's total rows.

**Drift test** saves a dated footprint of your provider's model, and every later run
says which footprint date it compared with. **Settings** exports, imports (merges)
and deletes local data.

## Test it

```bash
uv run pytest                         # unit + HTTP tests, no network, no Docker
uv run pytest -m integration          # needs QUERYN_TEST_WEAVIATE_URL (live Weaviate)
```

## Layout

| Path | What |
|---|---|
| `main.py` | app factory + lifespan (orphan sweep → requeue interrupted jobs → start runner) |
| `core/` | domain types + persistence: `registry.py` (SQLite v2), `secrets.py`, `providers.py`, `connections.py`, `catalog.py`, `progress.py`, `adapters/onnx.py` |
| `services/connectors/` | `translate_conn.py` (the single facade) over `qdrant_conn.py`, `weaviate_conn.py`, `openrouter_conn.py` |
| `services/` | `migrator.py`, `job_control.py`, `estimator.py`, `pricing.py`, `adapter_store.py`, `drift.py`, `data_admin.py` |
| `controllers/`, `endpoints/v1/` | view logic + thin routers |
| `templates/`, `static/` | Jinja2 + HTMX + Alpine + `queryn.js` (SSE progress, modal); no build step |
| `data/` | bundled `manifest.sample.json` + `drift_corpus.py`; runtime state (gitignored) |
| `tests/` | pytest; `fakes.py` holds the in-memory store / embedder / tiny ONNX adapter |

Architecture: [`../docs/architecture.md`](../docs/architecture.md). Every route:
[`../docs/engine-endpoints.md`](../docs/engine-endpoints.md).

## State

| State | Where |
|---|---|
| jobs (incl. resume cursor), providers, stores, adapters, drift history | `data/queryn.db` (SQLite, WAL) |
| live progress | `data/jobs/<id>/progress.jsonl` |
| API keys | `data/secrets.json` (0600, never exported) |
| downloaded adapters | `data/adapters/<pair_id>/` |
| OpenRouter prices | `data/pricing_cache.json` (6 h) |
| adapter catalog (from HF `config.json`s) | `data/hub_catalog.json` (6 h, per-repo revision) |

Settings → **Delete data → Everything** resets to first-run setup. Settings →
**Import data** merges an export zip back in (keys are never part of an export).

## Environment

| Var | Default | Effect |
|---|---|---|
| `QUERYN_DATA_DIR` | `app/data` | where runtime state lives (point it at a volume; in Docker use `/data`) |
| `QUERYN_SECRET_<KIND>_<ID>` | — | overrides a stored key, e.g. for injecting keys in a container |
| `QUERYN_OFFLINE` | unset | `1` = never call the HF Hub; use the cached or bundled adapter catalog (airgapped installs) |

## Not built yet

The `queryn` CLI, the Dockerfile (a tutorial is in `../temp/DOCKERPLAN_TUTORIAL.md`,
which is local and gitignored), connectors beyond Qdrant/Weaviate, providers beyond
OpenRouter, and the RAG advisor. See `../docs/CHANGELOG.md`.

# Queryn — project architecture

## What Queryn is

Queryn is an **embedding translation and enrichment engine**. Given a text chunk
and its embedding produced by model A, it returns the equivalent embedding in
model B's space — without re-embedding the source corpus. Embedding spaces from
different models are geometrically incompatible, so migrating a vector store
between models normally means a full, expensive re-embed. Queryn replaces that
with a small learned transform per model pair.

It ships as a **local, credentialed program** run against a customer's own
infrastructure — not a hosted API.

---

## Repository layout

The repo is two halves with a clean handoff between them:

```
queryn/
├── Adapters/        Part 1 — dataset construction + per-pair mapper training
│                    Produces the trained checkpoints and the distributables.
├── app/             Part 2 — the engine: the local program customers run.
├── docs/            Deep docs (this file, endpoint reference, ADR log, changelog)
├── LICENSE          Apache 2.0
└── README.md
```

The handoff artifact is the **adapter set**: `Adapters/` trains mappers and
exports them as ONNX + `manifest.json`; `app/` consumes that manifest and runs
the ONNX at migration time. Neither half imports the other — they meet at the
manifest / the Hugging Face repos.

---

## The three product layers

| Layer | What | Where |
|---|---|---|
| **Layer 0 — Translation core** | One transform per directed model pair. Two single-hidden-layer architectures are trained and compared per pair — a **linear** projection and a **deep** compressed-latent MLP (`Linear → GELU → Linear`) — and the better one on held-out cosine is kept. | `Adapters/architectures/`, `Adapters/pipelines/v1_adapter_model_training.py` |
| **Layer 1 — Regex enrichment** | Deterministic per-chunk signals (code detection, URL / identifier / path patterns) → a `RETRIEVAL_HINT` of `"BM25"` or `"vector"`. Auditable, no LLM cost. | computed in `Adapters/dataset_generator.py`; consumed by the engine at migration time (planned) |
| **Layer 2 — Domain adapters** | Per-customer mappers fine-tuned on the customer's own corpus, distributed as private Hugging Face repos. Phase 2. | not built |

Paper basis: **Vec2Vec** (arXiv:2306.12689) for the nonlinear-through-latent
case, **mini-vec2vec** (arXiv:2510.02348) for "a linear map is often enough". v1
results: linear wins 39 / 49 pairs.

---

## Part 1 — the Adapters pipeline (`Adapters/`)

A sequence of directly-run Python scripts (no build system, no test suite). Each
stage writes a durable artifact the next stage reads.

```
5 raw Kaggle datasets                     raw_datasets/
        │  dataset_generator.py           merge, dedup, tag domain, compute Layer-1 signals
        ▼
unified_dataset.parquet                   349,674 rows × 14 cols
        │  embedding_pipeline.py           embed every row with 8 models (OpenRouter + local ONNX)
        │                                  resumable, atomic 96-row shards, checkpointed
        ▼
data/embeddings/{model}.parquet  +  embeddings.parquet   (ID + one fixed_size_list<float> col per model)
        │  dataset_splitting.py            80 / 20 train / test
        ▼
data/splits/{train,test}.parquet
        │  pipelines/v1_adapter_model_training.py
        │                                  per pair: train linear + deep, keep the better, best-epoch checkpoint
        ▼
models/v1/{src}_to_{tgt}.pt                49 directed pairs
        │  ptConverter.py                  .pt → model.onnx (opset 17, dynamic batch, L2-norm baked in)
        │                                        + model.safetensors + config.json + manifest.json (sha256 per file)
        ▼
models/exported/v1/                        ← the handoff to the engine
        │
        ├── hf_upload.py                    one HF model repo per pair + a collection  (QuerynAi/…)
        └── kaggle_upload.py                one Kaggle dataset: text/ (raw corpora) + embeddings/
```

Embedding models covered (key · dim): `ada-002` 1536, `te3-small` 1536,
`qwen3-emb-8b` 4096, `bge-m3` 1024, `me5-large` 1024, `pplx-embed-1` 1024,
`nemotron-1b-free` 2048, `fastembed-bge-small` 384.

Design properties carried throughout: **atomic writes** (`file.tmp` →
`os.replace`), **append-only** progress, **resumability** from a checkpoint keyed
on a stable sort — the engine inherits all three.

Full detail: [`Adapters.md`](Adapters.md).

---

## Part 2 — the engine (`app/`)

> **Status: real data (v0.2.2).** Real Qdrant and Weaviate connectors, real
> OpenRouter embeddings and live pricing, and real ONNX adapters downloaded
> on demand from the Hugging Face Hub. The mocks survive only as test doubles in
> `app/tests/fakes.py`. Rationale for the earlier decisions is in
> [`engine-design-decisions.md`](engine-design-decisions.md) (not committed).

### Shape

- **`queryn-core`**: a library of domain types, persistence, connectors, adapter
  inference and orchestration.
- **`queryn serve`**: a FastAPI process that renders a Jinja2 + HTMX dashboard
  and hosts the job API (`uvicorn main:app`).
- **`queryn` CLI**: `migrate` / `estimate` / `adapters pull`. Not built yet. It will be a
  thin `typer` wrapper over the same core (`Migrator.run_job_blocking()` exists for it).

### Module map

```
app/
├── main.py                 create_app() + lifespan (orphan sweep → requeue → start runner)
│
├── core/                   domain types + persistence; no framework imports
│   ├── config.py           Settings: DATA_DIR, paths, runner/retry tuning, HF namespace
│   ├── models.py           Job, Provider, Connection, DriftRun, ProgressEvent, Estimate;
│   │                       JobStatus (incl. PAUSED) / Phase / JobMode / Control enums
│   ├── registry.py         SQLite v3 (WAL): jobs (+ resume cursor), providers, connections,
│   │                       adapters_installed, drift_runs (+ baseline_ts); migrate_schema()
│   │                       upgrades any older DB, including imported exports
│   ├── secrets.py          pasted API keys → data/secrets.json (0600); env var overrides
│   ├── providers.py        provider *accounts* (nickname + key ref); OpenRouter only for now
│   ├── connections.py      Qdrant / Weaviate connections the user administers
│   ├── progress.py         append-only progress.jsonl writer (rate-limited) + tail readers
│   ├── catalog.py          catalog (Hub → local export → bundled) + installed state;
│   │                       MODEL_ALIASES exact id → adapter key
│   ├── connectors/base.py  VectorStoreConnector Protocol (cursor-based) + VectorBatch
│   └── adapters/onnx.py    OnnxAdapterRunner (onnxruntime, IO names from config.json)
│
├── services/
│   ├── connectors/
│   │   ├── translate_conn.py   THE facade: TranslateConn (retry + outage classification),
│   │   │                       embedder_for(provider), adapter_for(pair), cosine_rows
│   │   ├── qdrant_conn.py      scroll cursor · idempotent upsert · :memory: / file:// / http(s)
│   │   ├── weaviate_conn.py    fetch_objects(after=uuid) cursor · batch upsert by uuid
│   │   └── openrouter_conn.py  /embeddings with backoff + token-limit truncation
│   ├── pricing.py          live OpenRouter /models + /embeddings/models, 6 h cache
│   ├── estimator.py        sample-based estimate (reads the source, live price)
│   ├── migrator.py         serial runner; per-batch checkpoint; outage → PAUSED
│   ├── job_control.py      the dock: pause / resume / stop / ×2 / ÷2 / delete;
│   │                       batch_bounds(): min 2 vectors, max half the job's rows
│   ├── hub_catalog.py      live catalog from each HF repo's config.json (cached, incremental)
│   ├── adapter_store.py    selective HF download pinned to revision → sha256 check → atomic install
│   ├── drift.py            drift test (static corpus, footprints in the user's store)
│   └── data_admin.py       Settings: export zip (no secrets) / merge import / scoped delete
│
├── controllers/            view logic: jobs, providers, connections, adapters, setup,
│                           drift, settings
├── endpoints/v1/           thin FastAPI routers + view.py (render, mailto CTA)
├── helpers/                atomic writes, sparkline SVG, humanizers
├── templates/ static/      Jinja2 + HTMX + Alpine + queryn.js (SSE progress, modal)
├── data/                   bundled: manifest.sample.json, drift_corpus.py (10 × 10 texts)
│                           runtime (gitignored): queryn.db, secrets.json, adapters/, jobs/
└── tests/                  pytest; fakes.py holds the old mocks as test doubles
```

Dependency direction is one-way: `endpoints → controllers → services → core →
helpers`. Everything that touches the outside world goes through
`services/connectors/translate_conn.py`.

### Request lifecycle and live updates

```
HTTP request → endpoints/v1/* → controllers/* → view.render() → Jinja2 → page or fragment
```

Live progress uses **server-sent events**. `GET /jobs/{id}/stream` pushes a compact
JSON payload whenever the job row or feed changes, and `static/queryn.js` updates
the bar in place, so the CSS width transition animates. If SSE fails, the client
falls back to HTMX polling of `/jobs/{id}/progress`. The old bar only polled when
the job was `running` at page load, so a *queued* job never updated. Every live
state (queued / running / paused) is watched now.

### The serial runner and job state machine

```
claim_next_queued() ──none──► wait 1 s
        │
        ▼ worker thread
reading      open store via TranslateConn, check dims / adapter, ensure target collection
spine        loop: check dock control (pause/stop) → read_page(cursor, batch_size)
                   → adapter.translate() | provider.embed() → upsert (same ids)
                   → registry.commit_batch(rows, cursor, batches, cost)  ← one transaction
                   → progress event
validating   re-embed N=64 source texts with the target model; cosine vs translated
done
```

```
queued ──► running ──► done
   ▲          ├──► paused       (dock ⏯, or store/provider down after retries) ──► resume ──┐
   │          ├──► cancelled    (dock ⏹)                                                    │
   │          ├──► failed       (bad config: missing collection / adapter, dim mismatch)    │
   │          └──► interrupted  (process died) ── auto-requeued on next boot ──────────────┤
   └────────────────────────────────────────────────────────────────────────────────────────┘
```

Batch size can change mid-run (dock ⏮ ÷2 / ⏭ ×2), always within **2 … half the
job's rows**, so every job has at least two batches with a checkpoint between them.
The source is counted when the job is created, so the limit applies from batch one.
Because the size changes, resuming is **cursor-based**:
the store's own cursor (Qdrant scroll offset, Weaviate `after` UUID) is committed
with every batch. A crash loses at most the batch in flight, and replaying it
is idempotent because upserts reuse the source IDs.

### State model

| State | Store |
|---|---|
| Jobs incl. resume cursor, providers, connections, installed adapters, drift history | **SQLite** `data/queryn.db` (WAL, schema v3) |
| Live progress feed | **append-only** `data/jobs/{id}/progress.jsonl` |
| API keys | **`data/secrets.json`** (0600, never exported); env var with the same ref wins |
| Prices / model list | `data/pricing_cache.json` (6 h TTL, stale copy served offline) |
| Adapters | `data/adapters/<pair_id>/` (model.onnx + config.json) |
| Adapter catalog | `data/hub_catalog.json` (6 h TTL, per-repo revision; stale copy served offline) |

### Adapters, pricing, drift

- **Adapter catalog, live from the Hub** (`services/hub_catalog.py`): list the
  `QuerynAi/queryn-adapter-*` repos (1 request, with each repo's commit sha), then read
  every repo's `config.json` at that sha (pair, models, `io.input_dim/output_dim`,
  architecture, `best_test_cos`, `files.model.onnx.sha256/bytes`, `provenance.converted_at`).
  The result is cached in `data/hub_catalog.json` for 6 h and refreshed **incrementally**: only
  repos whose sha changed are re-read (cold ≈ 3 s for 49 repos, warm ≈ 0.2 s, 0 downloads).
  A broken `config.json` skips that repo and never breaks the catalog. When the Hub is unreachable,
  the stale cache is served; with no cache at all, the fallback is the local export, then the
  bundled `manifest.sample.json`. `QUERYN_OFFLINE=1` never calls the Hub. The startup
  lifespan warms the cache in the background.
- **Adapters** are downloaded **only when selected** (setup step 3, the Adapters page,
  or inline in the new-job modal), **pinned to the catalog's revision**. The `model.onnx`
  sha256 must match both the catalog entry and the downloaded `config.json`, then the
  install is an atomic rename. The installed revision is recorded, so the page shows
  **update available** when the Hub moves ahead. Runtime is `onnxruntime` only.
- **Pricing** comes from OpenRouter. `/api/v1/models` lists chat models only; embedding
  models and their prices are at `/api/v1/embeddings/models`, and the engine merges both.
  The estimator samples up to 200 payloads from the source collection to measure tokens per row.
- **Drift test** embeds a frozen 100-text corpus (10 topics) through the user's
  provider and compares it with the last **dated footprint** (cosine per text and per topic,
  with a verdict). It stores the new footprint in the user's own store (`queryn_drift__<model>`,
  payload `ts` + `footprint_date`). Each run records the date of the footprint it was compared
  with (`drift_runs.baseline_ts`), and the page lists the saved footprints with their dates.
- **Settings import** merges an export zip: older schemas are upgraded first, existing ids
  are kept, imported unfinished jobs arrive paused, and keys never travel.

Full endpoint reference: [`engine-endpoints.md`](engine-endpoints.md).

---

## End-to-end data flow

```
raw corpora ─► unified_dataset.parquet ─► per-model embeddings ─► train linear+deep per pair
                                                                        │ keep better
                                                                        ▼
                                                          models/v1/*.pt ─► ptConverter.py
                                                                        │
                                                    models/exported/v1/  ─►  hf_upload.py ─► HF repos + collection
                                                       (onnx + manifest)          │
                                                                                  ▼
                    ┌──────────────────────  the engine  ──────────────────────────────────┐
                    │  selected adapters → /data/adapters/      (verify sha256 vs manifest) │
                    │                                                                       │
customer source  ───┤  TranslateConn.read_page() ─► OnnxAdapterRunner.translate() ─► upsert │──►  customer target
vector store        │        (source space)              (onnx)                (same ids)   │     vector store
                    │                                                          (target space)│     (translated)
                    │  progress.jsonl  ·  queryn.db row (incl. cursor)  per batch              │
                    └───────────────────────────────────────────────────────────────────────┘
```

---

## Deployment model (planned)

One Docker image, two entrypoints (decision §8):

- `CMD` = `queryn serve` — dashboard + job API, long-lived.
- `docker run queryn migrate --config job.yaml` — headless one-shot for CI / cron.

Multi-stage build, slim base, `onnxruntime` only (no torch). `docker-compose.yml`
with a one-shot `migrate` service and a long-running `dashboard` service sharing a
`/data` volume. `queryn.db` must live on the mounted volume — not the container
overlay fs, not NFS/SMB (SQLite locking).

---

## Conventions

- **Atomic writes everywhere**: `file.tmp` → `fsync` → `os.replace(file)`
  (`helpers/atomic.py`). A crash mid-write leaves only a `.tmp` that readers
  ignore.
- **Append-only** for anything high-frequency (`progress.jsonl`). Readers
  tolerate a torn final line.
- **Cursor-based resume**: the store's own cursor is committed with every batch,
  so a resume is exact even after the batch size changed mid-run.
- **No frontend build step**: Jinja2 + HTMX + one vendored Alpine file + vendored
  fonts. The container image has no Node stage and no `node_modules`.
- **Secrets stay in one file**: pasted keys live only in `data/secrets.json`
  (0600), never in SQLite, logs or exports. Env vars override it.
- **Serial jobs**: throughput comes from bounded concurrent provider requests
  *within* a job, not from running jobs in parallel.

---

## Where to read more

| Doc | Contents |
|---|---|
| [`README.md`](../README.md) | project overview, the Adapters pipeline in depth, results |
| [`Adapters.md`](Adapters.md) | dataset construction, architecture research, training on other datasets |
| [`engine-endpoints.md`](engine-endpoints.md) | every HTTP route the engine serves |
| [`engine-design-decisions.md`](engine-design-decisions.md) | ADR-style rationale for the engine (not committed) |
| [`CHANGELOG.md`](CHANGELOG.md) | shipped work + the ordered engine roadmap |
| [`app/README.md`](../app/README.md) | how to run and test the engine |

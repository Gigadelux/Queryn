# try/: sample data for Queryn

Two small scripts that fill a **Qdrant** or **Weaviate** collection with the sample
questions of a real RAG dataset, so you can try a Queryn migration end to end.

By default the questions are embedded **locally** with `fastembed-bge-small`
(`BAAI/bge-small-en-v1.5` via FastEmbed, 384-d, no key, no cost). Set `EMBED_MODEL`
to embed with another model through OpenRouter instead (see below).

## Setup

```bash
cd try
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r requirements.txt
cp example.env .env        # optional: fill in only the stores you have
```

## Choosing the embedding model

| `EMBED_MODEL` | Runs on | Needs |
|---|---|---|
| unset, or `fastembed-bge-small` (default) | your machine (FastEmbed, ~70 MB download once) | nothing |
| a Queryn model name: `te3-small`, `ada-002`, `bge-m3`, `me5-large`, `qwen3-emb-8b`, `pplx-embed-1`, `nemotron-1b-free` | OpenRouter | `OPENROUTER_API_KEY` |
| any exact OpenRouter id, e.g. `openai/text-embedding-3-small` | OpenRouter | `OPENROUTER_API_KEY` |

The vector size comes from the model's output, so it's never hard-coded. All 10 questions are sent
in one request; OpenRouter bills it like any embedding call. If the collection already
holds vectors of another size (from a different model), the script stops and tells you
to use `--recreate` or another `POPULATING_COLLECTION`. Each point records the model in
`embedding_model` (exact id) and `embedding_model_key` (Queryn name).

## Where the data goes

Settings are read from `try/.env`, using the names in `example.env`. Real environment
variables win over the file. A variable that's missing, empty, or still set to its
example value counts as **not set**, and the script falls back to a local database.

| Script | Uses when set | Local fallback |
|---|---|---|
| `populate_qdrant.py` | `QDRANT_URL` (+ `QDRANT_API_KEY`) | on-disk Qdrant at `try/data/qdrant_local`, no server or Docker needed |
| `populate_weaviate.py` | `WEAVIATE_DB_URL` (+ `WEAVIATE_API_KEY`); `*.weaviate.cloud` URLs use Weaviate Cloud | Weaviate at `http://localhost:8080`. The Weaviate client has no file-only mode, so start one: `docker run -d -p 8080:8080 -p 50051:50051 cr.weaviate.io/semitechnologies/weaviate:latest` |

`POPULATING_COLLECTION` sets the collection name (default `queryn_try`; Weaviate
capitalises it to `Queryn_try`).

Weaviate collections use the `hnsw` index with cosine distance. Some clusters (e.g.
Weaviate Cloud sandboxes) only allow other index types and reject `hnsw` with
`422 CONFIG_NOT_ALLOWED`. In that case the script retries with an index type the
cluster allows (such as `hfresh`), still with cosine distance. Queryn's own Weaviate
connector does the same when it creates migration target collections.

```bash
.venv/bin/python populate_qdrant.py              # upsert; re-running doesn't duplicate
.venv/bin/python populate_weaviate.py
.venv/bin/python populate_qdrant.py --recreate   # drop and rebuild the collection
```

## What gets written

Only the `sample_question` column of `data/rag_sample.csv` is embedded. Each question is
embedded **whole**, with no chunking: one row, one question, one vector, for **10 points**.

| Field | |
|---|---|
| vector | the question, embedded with `EMBED_MODEL` (default `fastembed-bge-small`, 384-d), cosine |
| `text` | the question. This is the field Queryn's new-migration form expects by default |
| `topic`, `ground_truth` | the row's knowledge-item topic and ground-truth answer (payload only, not embedded) |
| `question_id`, `row_index`, `embedding_model`, `embedding_model_key`, `source` | bookkeeping |

Point IDs are deterministic (UUIDv5 of `q000`, `q001`, …), so re-runs update the same
points. If a collection still holds data from an earlier format, use `--recreate`.

## Try a migration

1. Populate a store with one of the scripts. For the local Qdrant, run it **before**
   starting the engine, because local mode allows one process at a time.
2. In Queryn → **Vector stores**, add the store with the URL the script prints. For the
   local Qdrant that's `file://…/try/data/qdrant_local`.
3. **Adapters** → download `fastembed-bge-small_to_bge-m3` (or another
   `fastembed-bge-small_to_*` pair).
4. **New migration**: collection `queryn_try`, source model `BAAI/bge-small-en-v1.5`
   (or the exact id of the `EMBED_MODEL` you used), target `baai/bge-m3`, method
   *Translate with an adapter*. The result lands in `queryn_try__bge_m3` next to the source.

## Data source and license

`data/rag_sample.csv` is the **Sample RAG Knowledge Item Dataset** by **David Hundley**,
published on Kaggle under the **MIT License**:
<https://www.kaggle.com/datasets/dkhundley/sample-rag-knowledge-item-dataset>

It has 10 synthetic IT-helpdesk knowledge articles (topic, markdown text, a sample
question and its ground-truth answer). It's a focused subset of the author's larger
[Synthetic IT-Related Knowledge Items](https://www.kaggle.com/datasets/dkhundley/synthetic-it-related-knowledge-items)
dataset (100 articles). Both were generated with the author's notebook
[generate-synthetic-ki-dataset](https://www.kaggle.com/code/dkhundley/generate-synthetic-ki-dataset).
The articles are synthetic and don't describe any real company. Credit for the data goes
to its author; this folder only re-embeds and stores it.

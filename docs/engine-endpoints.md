# Queryn Engine — HTTP endpoints

Every route served by `queryn serve` (`uvicorn main:app`, `app/`). Routers live in
`app/endpoints/v1/` and call controllers in `app/controllers/`; pages and
fragments are server-rendered Jinja2. "HX" marks routes that answer differently
to HTMX requests (`HX-Request: true`): they return a fragment, or an
`HX-Redirect` header instead of a 303.

Literal routes (`/jobs/_new`, `/jobs/_rows`, `/jobs/{id}/stream`, …) are
registered before the page route `/jobs/{job_id}` (see `router.py`).

## Pages

| Route | What |
|---|---|
| `GET /` | Migrations list + "New migration" button. **Redirects to `/setup`** while the registry is empty (no jobs, no stores); `?skip_setup=1` bypasses that. |
| `GET /setup?step=1..4` | First-run wizard: vector store → provider → choose adapters (same searchable picker, none pre-ticked) → done. |
| `GET /jobs/{job_id}` | Job detail: live progress card + media dock. 404 page if unknown. |
| `GET /drift` | Drift test: run form, verdict legend, history. Shows "No provider found" / "No vector store connected" states. |
| `GET /adapters` | Catalog **read live from each HF repo's `config.json`** (source line: "Catalog from Hugging Face · N adapters · checked …", or the stale/bundled fallback, plus a Refresh button), with a sticky top toolbar (search, All / Not downloaded / Downloaded filter, "Select shown", Download N), installed state, model-card links. Filtering is client-side. A **deprecated** tag marks pairs whose source or target model is no longer in OpenRouter's live `/embeddings/models` list (local models are never flagged; nothing is flagged when the list is unknown). Its `?` tooltip, a native `title` with a help cursor plus a screen-reader copy, explains that the adapter still works and only the model is deprecated. Typing "deprecated" in the search filters to them. |
| `GET /providers[?next=…]` | Provider accounts (nickname, masked key) + add form + request-a-provider mailto. |
| `GET /connections` | Qdrant / Weaviate connections + add / test form. |
| `GET /settings` | Export, import (merge) and delete local data. |

## New-migration wizard (modal fragments)

| Route | What |
|---|---|
| `GET /jobs/_new` | Modal body. No store → connect prompt; no usable provider → `_no_provider.html` with a button to `/providers?next=/`; otherwise the form. |
| `GET /jobs/_new/collections?connection_id=` | `<select>` of the store's collections (count, dim). Drift-footprint collections are hidden. |
| `GET /jobs/_new/preview?connection_id&source_collection&source_model&target_model&mode&text_field` | Estimate from a real read of the source plus the live OpenRouter price: rows, dims, tokens/row, time, this job's cost vs a full re-embed, adapter status (with an inline **Download adapter** button). |
| `POST /jobs` (HX) | Validates and creates the job (form: `connection_id, source_collection, provider_id, source_model, target_model, mode=adapter\|reembed, text_field, target_collection?, drift_check?`). On a validation error it returns 422 and retargets `#new-job-error`. With `drift_check=on` the job is held paused, the drift test runs, and then the job is queued. |

## Job controls (the dock)

| Route | What |
|---|---|
| `POST /jobs/{id}/control/{action}` (HX) | `action` ∈ `pause · resume · toggle · stop · faster (×2) · slower (÷2) · delete`, through `JobControl`. Returns the re-rendered dock; `delete` redirects to `/` and only works for done/cancelled/failed/interrupted jobs. **Batch-size range:** min 2 vectors, max half the job's total rows (`services/job_control.batch_bounds`). The dock shows the range, and ×2 / ÷2 clamp to it. Before the source is counted, the max is 4096. |
| `GET /jobs/{id}/_replace_confirm` | "Are you sure?" dialog for in-place replacement (shown when the store hit its collection limit). |
| `POST /jobs/{id}/replace_in_place` (HX) | Confirmed: overwrite the source collection with the translated vectors (local copy → drop/recreate → write back, resumable). 409 unless the job is paused on `collection_limit`. |
| `GET /jobs/{id}/dock` | Dock fragment (refreshed by the client when the status changes). |
| `POST /jobs/{id}/cancel`, `POST /jobs/{id}/resume` | Back-compat aliases for `stop` / `resume`. |

## Live progress

| Route | What |
|---|---|
| `GET /jobs/{id}/stream` | **SSE.** `event: progress` with JSON `{status, phase, pct, rows_done, rows_total, rate, eta, cost, cos, message, batch_size, steps[]}` whenever something changes (checked every 0.5 s), keep-alive comments, then `event: end` on a terminal status. |
| `GET /jobs/{id}/progress` | `_progress.html` fragment: the polling fallback, and the final render after `end`. |
| `GET /jobs/_rows` | Job table body. Self-polls every 2 s while any job is queued, running or paused. |

## Providers & vector stores

| Route | What |
|---|---|
| `POST /providers` (HX) | Create `{kind=openrouter, nickname, api_key, next?}`. The key goes to `secrets.json`. 303 to `next` when given. |
| `POST /providers/{id}` (HX) | Update nickname and/or replace the key. |
| `POST /providers/{id}/delete` (HX) | Remove the provider and its stored key. |
| `POST /providers/{id}/check` | Calls OpenRouter `GET /key` and returns an ok/err line. |
| `POST /connections/_test` | Try `{kind, url, api_key}` **without saving**; lists the collections found. |
| `POST /connections` (HX) | Save a connection (`next?` → 303). |
| `POST /connections/{id}/delete` (HX) | Forget a connection; nothing in the store is touched. |

## Adapters

| Route | What |
|---|---|
| `POST /adapters/download` (HX) | Form `pair_id` (repeatable), `next?`, `compact?`. Downloads **only** those pairs from `QuerynAi/queryn-adapter-<pair_id>` **at the catalog's revision**, checks the sha256 against both the catalog and the downloaded `config.json`, and installs atomically. Ticking an adapter marked "update available" reinstalls it at the new revision. `compact=1` returns a one-line result (used by the new-job preview). |
| `POST /adapters/refresh` | Force a catalog refresh from the Hub (`hub_catalog.snapshot(force=True)`): re-lists the repos and re-reads only the `config.json` files whose revision changed. Form `next?` redirects back (used by setup step 3). If the Hub is unreachable, it keeps the last list and says so. |
| `POST /adapters/{pair_id}/remove` (HX) | Uninstall. |

## Drift test

| Route | What |
|---|---|
| `GET /drift/_confirm?provider_id&model_id&connection_id` | Cost-disclaimer modal: whether a footprint exists and **its date**, tokens, live price, estimated cost, the "same model can differ between upstream hosts" note, and Continue / Cancel. |
| `POST /drift/run` | Runs the test. The first run returns "Footprint saved" with its date. Later runs return "compared with <footprint date> → new footprint <date>", a verdict (stable / minor drift / drifted), per-topic cosine and the most-changed texts. Sends `HX-Trigger: drift-history`. |
| `GET /drift/_history` | Saved-footprints table (latest dated footprint per provider × model) and run history (each run with the footprint date it compared with). |

## Settings

| Route | What |
|---|---|
| `GET /settings/export` | Zip: `queryn.db` (online `sqlite3.backup`), `jobs/*/progress.jsonl`, `providers.json`, `connections.json`, `drift_runs.json`, `README.txt`. **No keys.** |
| `POST /settings/import` | Multipart `file` = an export zip. **Merges** into local data: existing ids are kept (INSERT OR IGNORE), an older export's schema is upgraded first, imported unfinished jobs arrive **paused**, and keys are never imported. Only `queryn.db` and `jobs/<id>/progress.jsonl` are read; other members (e.g. `secrets.json`, path-traversal names) are ignored. 422 on a bad file. |
| `POST /settings/delete` | Form `scope` (repeatable: `jobs, drift, adapters, accounts, all`) + `confirm=delete`. Returns 422 without the confirmation. |

## Operational

| Route | What |
|---|---|
| `GET /healthz` | `{"status":"ok","version":…}` (also the Docker healthcheck). |
| `GET /docs`, `/redoc`, `/openapi.json` | FastAPI's generated docs. |
| `GET /static/*` | CSS, `queryn.js`, logo, vendored htmx / Alpine / fonts. Templates link CSS/JS through `asset()`, which appends `?v=<mtime>` so browsers never mix new markup with a cached stylesheet. |

The sidebar's **Report a bug or idea** link and the provider-request links are
`mailto:` links built by `endpoints/v1/view.py::mailto()`. Their subject and body are
prefilled with the engine version and the current page.

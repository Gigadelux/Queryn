# 📊 Queryn — Metrics

Every number here was measured on the repo's own artifacts. Measurements date from **2026-11-30 / 2026-12-01** unless a section says otherwise. Speed comes first because it is the point of Queryn: **a model migration without a re-embedding job.**

> **Test machine:** Apple M5 (10 cores, 16 GB RAM), macOS, CPU only, onnxruntime 1.24.4. The vector store was Qdrant (latest Docker image) on the same machine. API numbers are from OpenRouter on 2026-12-01.

---

## ⚡ 1. Speed

### 1.1 Headline numbers

| | Re-embedding through the API | Queryn adapter |
|---|---|---|
| **1M vectors, model-to-model compute** | 6 h – 48 h one request at a time (≈ 0.6 – 5 h with 10 parallel requests) | **1.1 s – 16.9 s** (median **4.3 s**) |
| **1M vectors, full migration in the engine** (read store → translate → write store → validate) | the same hours, plus store I/O | **≈ 5.6 min** (100k measured in 33.8 s) |
| **Latency** | 0.4 – 3.4 s per request of 20 texts (network round-trip) | **0.009 – 0.43 ms** per vector |
| **Needs the original text** | yes, every row | no (only 64 rows, for the quality check) |
| **API cost per 1M vectors** | $0.73 – $18.33 | **≈ $0.0001** (a fixed 64-row quality check, whatever the size) |

**Speed-up for `fastembed-bge-small → me5-large`:**
- **Pure translation:** about **95,000×** faster than re-embedding with `me5-large` one request at a time (37.1 h → 1.4 s).
- **End to end in the engine:** about **400×** faster (37.1 h → ≈ 5.6 min). Against 10 parallel API requests it is still about **40×** faster.

### 1.2 Full engine migration (end to end)

This is a real run in the Queryn engine v0.2.2: a Qdrant collection of **100,000 × 384-d** vectors with about 850-character text payloads, translated by `fastembed-bge-small_to_me5-large` into a new 1024-d collection.

| Batch size | Wall time for 100k | Throughput | Projected 1M | API cost | Sampled cos (64 rows, re-embedded) |
|---|---:|---:|---:|---:|---:|
| 256 (default) | **33.8 s** | **≈ 2,950 vectors/s** | **≈ 5.6 min** | $0.000126 | 0.879 |
| 1,024 | 37.3 s for 87.5k | ≈ 2,350–2,560 vectors/s | ≈ 6.5 min | $0.000126 | 0.879 |

- **The bottleneck is the vector store, not the adapter.** The adapter alone does about 700,000 vectors/s; the engine run is limited by Qdrant reads and writes. Larger batches did not help.
- **Known limit:** a batch of 4,096 rows with 1024-d vectors and long text payloads produced a single 92 MB Qdrant request, over Qdrant's 32 MB limit, and the job paused. Keep batches ≤ 1,024 for large vectors with text payloads.

### 1.3 Re-embedding through the API (measured)

These are 40 real texts (`try/data/rag_sample.csv`: titles, documents, questions and answers, about 854 characters on average), sent in requests of 20 texts. The table uses the mean of the two requests.

| Model | Price per 1M tokens | Tokens per text | Seconds per request of 20 | Texts/s, one request at a time | **1M vectors, one at a time** | ≈ with 10 parallel | **API cost per 1M vectors** | at 512 tokens/text |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `openai/text-embedding-ada-002` | $0.10 | 183 | 1.25 | 16 | **17.3 h** | 1.7 h | **$18.33** | $51.20 |
| `openai/text-embedding-3-small` | $0.02 | 183 | 0.69 | 29 | **9.5 h** | 57 min | **$3.67** | $10.24 |
| `qwen/qwen3-embedding-8b` | $0.01 | 185 | 3.44 | 6 | **47.8 h** | 4.8 h | **$1.85** | $5.12 |
| `baai/bge-m3` | $0.01 | 203 | 1.89 | 11 | **26.3 h** | 2.6 h | **$2.03** | $5.12 |
| `intfloat/multilingual-e5-large` | $0.01 | 203 | 2.67 | 7.5 | **37.1 h** | 3.7 h | **$2.03** | $5.12 (512 is its max) |
| `perplexity/pplx-embed-v1-0.6b` | $0.004 | 184 | 0.44 | 46 | **6.0 h** | 36 min | **$0.73** | $2.05 |
| `BAAI/bge-small-en-v1.5` (local FastEmbed, CPU) | $0 | — | — | 19.5 | **14.2 h** | — | $0 | $0 |

- **Prices and token counts** come from OpenRouter's live `/embeddings/models` list and the `usage` field of each response.
- **The parallel column** assumes linear scaling with 10 concurrent requests. Rate limits can lower it.
- **The first request** to `qwen3` and `ada-002` was noticeably slower (5.4 s and 1.8 s, a cold start).

### 1.4 Adapter inference, all 49 pairs (CPU)

The method: 32,768 random vectors per pair, batches of 4,096, the median of 3 runs after 2 warm-up runs, and the median of 100 single-vector calls. **All 49 pairs in a row, at 1M vectors each: ≈ 4.2 min.**

| Group | Vectors/s | 1M vectors | One vector |
|---|---:|---:|---:|
| Into or out of `fastembed-bge-small` (384-d) | 470k – 900k | **1.1 – 2.1 s** | ≈ 0.01 ms |
| Mid-size (1024 – 1536-d on both sides) | 200k – 470k | **2.1 – 5 s** | 0.02 – 0.12 ms |
| Into or out of `qwen3-emb-8b` (4096-d) or `nemotron` (2048-d) | 59k – 200k | **5 – 17 s** | 0.1 – 0.43 ms |

The large-matrix pairs (17 – 34 MB, which don't fit in cache) are **memory-bandwidth bound and vary between runs**. An earlier, noisier sweep measured up to 120 s per 1M for `qwen3 → me5-large`; on a quiet machine it is 9 s.

<details>
<summary><b>Full table: 49 pairs, sorted by time per 1M vectors</b></summary>

| Pair | Arch | Dims | ONNX size | Vectors/s | 1M vectors | 1 vector | Held-out cos | Training time |
|---|---|---|---|---:|---:|---:|---:|---:|
| `fastembed-bge-small_to_pplx-embed-1` | deep | 384→1024 | 1.1 MB | 897,279 | **1.1 s** | 0.011 ms | 0.642 | 2.9 min |
| `bge-m3_to_fastembed-bge-small` | linear | 1024→384 | 1.6 MB | 887,717 | **1.1 s** | 0.009 ms | 0.878 | 2.7 min |
| `me5-large_to_fastembed-bge-small` | linear | 1024→384 | 1.6 MB | 880,097 | **1.1 s** | 0.010 ms | 0.899 | 2.7 min |
| `pplx-embed-1_to_fastembed-bge-small` | linear | 1024→384 | 1.6 MB | 878,294 | **1.1 s** | 0.011 ms | 0.904 | 2.6 min |
| `fastembed-bge-small_to_bge-m3` | deep | 384→1024 | 1.1 MB | 864,738 | **1.2 s** | 0.010 ms | 0.794 | 2.9 min |
| `fastembed-bge-small_to_me5-large` | linear | 384→1024 | 1.6 MB | 704,824 | **1.4 s** | 0.010 ms | 0.920 | 2.9 min |
| `fastembed-bge-small_to_te3-small` | deep | 384→1536 | 1.5 MB | 671,808 | **1.5 s** | 0.012 ms | 0.720 | 4.0 min |
| `te3-small_to_fastembed-bge-small` | linear | 1536→384 | 2.4 MB | 621,962 | **1.6 s** | 0.015 ms | 0.914 | 3.2 min |
| `fastembed-bge-small_to_nemotron-1b-free` | deep | 384→2048 | 1.9 MB | 495,175 | **2.0 s** | 0.015 ms | 0.553 | 4.8 min |
| `ada-002_to_fastembed-bge-small` | linear | 1536→384 | 2.4 MB | 487,084 | **2.1 s** | 0.011 ms | 0.904 | 3.3 min |
| `nemotron-1b-free_to_fastembed-bge-small` | linear | 2048→384 | 3.1 MB | 419,904 | **2.4 s** | 0.020 ms | 0.915 | 4.0 min |
| `pplx-embed-1_to_me5-large` | linear | 1024→1024 | 4.2 MB | 373,700 | **2.7 s** | 0.039 ms | 0.943 | 4.4 min |
| `me5-large_to_pplx-embed-1` | linear | 1024→1024 | 4.2 MB | 372,318 | **2.7 s** | 0.023 ms | 0.710 | 4.7 min |
| `bge-m3_to_pplx-embed-1` | deep | 1024→1024 | 4.2 MB | 372,021 | **2.7 s** | 0.028 ms | 0.708 | 5.8 min |
| `pplx-embed-1_to_bge-m3` | linear | 1024→1024 | 4.2 MB | 365,783 | **2.7 s** | 0.030 ms | 0.864 | 4.4 min |
| `me5-large_to_bge-m3` | linear | 1024→1024 | 4.2 MB | 364,529 | **2.7 s** | 0.029 ms | 0.892 | 4.9 min |
| `bge-m3_to_me5-large` | linear | 1024→1024 | 4.2 MB | 343,212 | **2.9 s** | 0.023 ms | 0.946 | 5.1 min |
| `ada-002_to_bge-m3` | linear | 1536→1024 | 6.3 MB | 271,584 | **3.7 s** | 0.054 ms | 0.867 | 5.7 min |
| `te3-small_to_bge-m3` | linear | 1536→1024 | 6.3 MB | 270,244 | **3.7 s** | 0.046 ms | 0.870 | 5.7 min |
| `me5-large_to_te3-small` | linear | 1024→1536 | 6.3 MB | 268,613 | **3.7 s** | 0.047 ms | 0.778 | 5.9 min |
| `pplx-embed-1_to_te3-small` | linear | 1024→1536 | 6.3 MB | 268,199 | **3.7 s** | 0.051 ms | 0.827 | 6.0 min |
| `ada-002_to_pplx-embed-1` | linear | 1536→1024 | 6.3 MB | 267,780 | **3.7 s** | 0.053 ms | 0.767 | 5.5 min |
| `ada-002_to_me5-large` | linear | 1536→1024 | 6.3 MB | 246,913 | **4.1 s** | 0.053 ms | 0.943 | 5.7 min |
| `te3-small_to_me5-large` | linear | 1536→1024 | 6.3 MB | 237,923 | **4.2 s** | 0.041 ms | 0.946 | 5.7 min |
| `te3-small_to_pplx-embed-1` | linear | 1536→1024 | 6.3 MB | 232,902 | **4.3 s** | 0.037 ms | 0.778 | 5.7 min |
| `bge-m3_to_te3-small` | deep | 1024→1536 | 5.3 MB | 231,376 | **4.3 s** | 0.040 ms | 0.780 | 6.3 min |
| `nemotron-1b-free_to_me5-large` | linear | 2048→1024 | 8.4 MB | 213,115 | **4.7 s** | 0.093 ms | 0.950 | 7.2 min |
| `fastembed-bge-small_to_qwen3-emb-8b` | linear | 384→4096 | 6.3 MB | 213,088 | **4.7 s** | 0.049 ms | 0.701 | 8.9 min |
| `pplx-embed-1_to_nemotron-1b-free` | linear | 1024→2048 | 8.4 MB | 211,164 | **4.7 s** | 0.130 ms | 0.703 | 7.0 min |
| `nemotron-1b-free_to_pplx-embed-1` | linear | 2048→1024 | 8.4 MB | 209,318 | **4.8 s** | 0.108 ms | 0.788 | 7.1 min |
| `nemotron-1b-free_to_bge-m3` | linear | 2048→1024 | 8.4 MB | 207,325 | **4.8 s** | 0.090 ms | 0.876 | 7.2 min |
| `me5-large_to_nemotron-1b-free` | deep | 1024→2048 | 6.3 MB | 206,226 | **4.8 s** | 0.048 ms | 0.644 | 7.4 min |
| `qwen3-emb-8b_to_fastembed-bge-small` | linear | 4096→384 | 6.3 MB | 200,772 | **5.0 s** | 0.053 ms | 0.933 | 6.6 min |
| `ada-002_to_te3-small` | linear | 1536→1536 | 9.4 MB | 198,153 | **5.0 s** | 0.119 ms | 0.872 | 7.2 min |
| `bge-m3_to_nemotron-1b-free` | deep | 1024→2048 | 6.3 MB | 197,084 | **5.1 s** | 0.065 ms | 0.635 | 7.7 min |
| `ada-002_to_nemotron-1b-free` | linear | 1536→2048 | 12.6 MB | 158,596 | **6.3 s** | 0.159 ms | 0.727 | 10.0 min |
| `te3-small_to_nemotron-1b-free` | linear | 1536→2048 | 12.6 MB | 152,544 | **6.6 s** | 0.245 ms | 0.737 | 10.2 min |
| `nemotron-1b-free_to_te3-small` | linear | 2048→1536 | 12.6 MB | 152,298 | **6.6 s** | 0.161 ms | 0.854 | 9.1 min |
| `me5-large_to_qwen3-emb-8b` | deep | 1024→4096 | 10.5 MB | 137,823 | **7.3 s** | 0.132 ms | 0.742 | 13.7 min |
| `bge-m3_to_qwen3-emb-8b` | deep | 1024→4096 | 10.5 MB | 131,516 | **7.6 s** | 0.133 ms | 0.745 | 14.7 min |
| `qwen3-emb-8b_to_pplx-embed-1` | linear | 4096→1024 | 16.8 MB | 118,487 | **8.4 s** | 0.210 ms | 0.839 | 11.7 min |
| `pplx-embed-1_to_qwen3-emb-8b` | linear | 1024→4096 | 16.8 MB | 113,535 | **8.8 s** | 0.210 ms | 0.797 | 13.3 min |
| `qwen3-emb-8b_to_me5-large` | linear | 4096→1024 | 16.8 MB | 111,532 | **9.0 s** | 0.210 ms | 0.954 | 11.7 min |
| `qwen3-emb-8b_to_bge-m3` | linear | 4096→1024 | 16.8 MB | 106,964 | **9.3 s** | 0.209 ms | 0.886 | 12.2 min |
| `ada-002_to_qwen3-emb-8b` | linear | 1536→4096 | 25.2 MB | 78,712 | **12.7 s** | 0.311 ms | 0.798 | 16.8 min |
| `qwen3-emb-8b_to_te3-small` | linear | 4096→1536 | 25.2 MB | 77,446 | **12.9 s** | 0.310 ms | 0.881 | 16.9 min |
| `te3-small_to_qwen3-emb-8b` | linear | 1536→4096 | 25.2 MB | 76,979 | **13.0 s** | 0.313 ms | 0.812 | 18.4 min |
| `qwen3-emb-8b_to_nemotron-1b-free` | linear | 4096→2048 | 33.6 MB | 60,994 | **16.4 s** | 0.410 ms | 0.817 | 21.3 min |
| `nemotron-1b-free_to_qwen3-emb-8b` | linear | 2048→4096 | 33.6 MB | 59,073 | **16.9 s** | 0.431 ms | 0.842 | 23.9 min |

</details>

---

## 🎯 2. Quality

### 2.1 Held-out test set (v1, 49 pairs)

These scores are the cosine similarity between each translated vector and the real target-model vector (1.0 means identical), measured on the 20% test split (about 70k rows).

| Metric | Value |
|---|---|
| Mean cos, all 49 pairs | **0.820** |
| Median cos | **0.839** |
| Best pair | `qwen3-emb-8b → me5-large` **0.954** |
| Best target model | `me5-large`: every source ≥ 0.90, mean **0.943** |
| Weakest target model | `nemotron-1b-free`: mean 0.688 (deprecated by its provider) |
| Worst pair | `fastembed-bge-small → nemotron-1b-free` 0.553 |
| Linear vs deep architecture | linear won **39 / 49** pairs (80%), deep won 10 |
| v0 → v1 improvement (49 shared pairs) | **+0.064** mean cos (largest gain: `pplx-embed-1 → qwen3-emb-8b` 0.413 → 0.797) |

### 2.2 Real-text check (outside the training data)

These are the same 40 texts as in §1.3, which are IT-support documents and come from a different kind of text than the training corpus. Each source embedding was translated with the adapter and compared with the target model's real embedding of the same text.

The retrieval column checks whether each translated question still finds its correct document as the closest of the 10 real target-model documents. The real target-model questions are shown for comparison.

| Adapter | Held-out cos | **Real-text cos** | Retrieval top-1 (translated vs real) |
|---|---:|---:|---|
| `bge-m3 → me5-large` | 0.946 | **0.913** | 10/10 vs 10/10 |
| `ada-002 → me5-large` | 0.943 | 0.905 | 9/10 vs 10/10 |
| `te3-small → me5-large` | 0.946 | 0.899 | 10/10 vs 10/10 |
| `qwen3-emb-8b → me5-large` | 0.954 | 0.892 | 10/10 vs 10/10 |
| `pplx-embed-1 → me5-large` | 0.943 | 0.892 | 9/10 vs 10/10 |
| `fastembed-bge-small → me5-large` | 0.920 | 0.881 | 8/10 vs 10/10 |
| `qwen3-emb-8b → fastembed-bge-small` | 0.933 | 0.801 | 9/10 vs 9/10 |
| `me5-large → bge-m3` | 0.892 | 0.799 | 10/10 vs 10/10 |
| `ada-002 → bge-m3` | 0.867 | 0.787 | 9/10 vs 10/10 |
| `te3-small → bge-m3` | 0.870 | 0.775 | 9/10 vs 10/10 |
| `ada-002 → te3-small` | 0.872 | 0.729 | 9/10 vs 10/10 |
| `qwen3-emb-8b → te3-small` | 0.881 | 0.700 | 9/10 vs 10/10 |
| `te3-small → qwen3-emb-8b` | 0.812 | 0.588 | 9/10 vs 10/10 |

- **Pairs into `me5-large` hold up best on new kinds of text:** 0.88 – 0.91.
- **Pairs into `te3-small` and `qwen3` drop the most** (by 0.15 – 0.22). That is the gap the Layer 2 domain adapters, fine-tuned on each customer's documents, are meant to close.
- **Sample size:** 40 texts, so cos is reliable to about ±0.02. With only 10 questions, the retrieval column is a rough sanity check, not a benchmark.
- **The engine's own sampled cos** for `fastembed → me5-large` in §1.2 was **0.879**, consistent with the 0.881 here.

---

## 🏋️ 3. Training

| | v0 | v1 |
|---|---|---|
| Pairs | 56 | 49 (`ada-002` dropped as a target) |
| Architectures per pair | deep only | linear **and** deep, the better one kept |
| Device / epochs / batch | Apple GPU (MPS) / 15 / — | Apple GPU (MPS) / 15 / 128 |
| Total training time | 413.5 min | **388 min** (≈ 6.5 h, both architectures) |
| Per pair (both architectures) | — | **2.6 min** (`pplx → bge-small`) – **23.9 min** (`nemotron → qwen3`) |
| Training rows | 80% of 349,674 ≈ 279.7k | same |

**Estimate for 1M training rows:** time grows roughly in proportion to rows, about 3.6×. That gives **≈ 9 – 86 min per pair and ≈ 23 h for all 49** with both architectures, or about half that training only the winning one.

---

## 📦 4. Data & artifacts

| | |
|---|---|
| Training corpus | **349,674 rows**: arXiv 287,421 · Australian case law 24,951 · SQuAD 20,233 · PubMed 11,893 · markets news 5,176 |
| Retrieval hints (Layer 1) | 24% `BM25` / 76% `vector` |
| Embedding models | 8 (7 through OpenRouter + 1 local FastEmbed); about $14 to embed the whole corpus with all of them |
| Deprecated models (2026-12-01) | `nemotron-1b-free` (no longer listed by OpenRouter). Its 12 adapters still work. |
| Adapters | **49** ONNX (opset 17) + safetensors, **1.1 – 33.6 MB** each, **437 MB** total |
| Distribution | one Hugging Face repo per pair (`QuerynAi/queryn-adapter-<pair>`), sha256-pinned |

**Storage per 1M vectors (float32):**

| Dims | Size |
|---:|---:|
| 4096 | 16.4 GB |
| 2048 | 8.2 GB |
| 1536 | 6.1 GB |
| 1024 | 4.1 GB |
| 384 | 1.5 GB |

---

## 🧪 5. Engine

| | |
|---|---|
| Version | v0.2.2 |
| Tests | **151 passed** (`cd app && uv run pytest`, no network, no Docker) |
| Stores | Qdrant, Weaviate |
| Providers | OpenRouter |
| Quality check per migration | 64 rows re-embedded and compared (cos) |
| Batch size | 256 to start; the job dock doubles or halves it at runtime (min 2, max half the job's rows) |

---

## 🔁 Reproduce

- **Adapter speed:** load each `Adapters/models/exported/v1/<pair>/model.onnx` with `onnxruntime` (CPUExecutionProvider) and time batches of 4,096 random float32 vectors.
- **API numbers:** send the 40 texts from `try/data/rag_sample.csv` (each cut to 1,800 characters) to `POST https://openrouter.ai/api/v1/embeddings` in requests of 20, and read `usage` from the response.
- **Engine run:** create a Qdrant collection with 100k vectors and a `text` payload, run the engine (`cd app && uv run uvicorn main:app`), and start an **adapter** migration. Timings come from `data/jobs/<id>/progress.jsonl`.
- **Training numbers:** `Adapters/reports/v0|v1/training_report.json`.

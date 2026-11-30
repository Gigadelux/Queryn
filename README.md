<p align="center">
  <img src="app/assets/queryn-logo.png" alt="Queryn logo" width="110">
</p>

<h1 align="center">Queryn ⚡</h1>

<p align="center">
  <b>Switch embedding models in seconds, not days.</b><br>
  Translate the vectors you already have into another model's space. No re-embedding job.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache%202.0-blue.svg" alt="License: Apache 2.0"></a>
  <img src="https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12">
  <a href="https://huggingface.co/QuerynAi"><img src="https://img.shields.io/badge/%F0%9F%A4%97%20adapters-49%20pairs-ffcc4d" alt="49 adapters on Hugging Face"></a>
  <img src="https://img.shields.io/badge/tests-151%20passing-brightgreen" alt="151 tests passing">
  <img src="https://img.shields.io/badge/engine-v0.2.2-black" alt="engine v0.2.2">
</p>

<p align="center">
  <img src="docs/assets/migration-demo.gif" alt="A 100,000-vector Qdrant collection migrated from bge-small to multilingual-e5-large in about 34 seconds" width="900"><br>
  <sub>▶️ Real run, sped up 2.5×: a <b>100,000-vector</b> demo collection in Qdrant moved from <code>bge-small-en-v1.5</code> to <code>multilingual-e5-large</code> in <b>33.8 s</b>, quality check included.</sub>
</p>

---

## 🏎️ The numbers

<table align="center">
  <tr>
    <td align="center"><h3>⚡ 1.4 s</h3>to translate <b>1M vectors</b><br><sub>bge-small → me5-large, laptop CPU</sub></td>
    <td align="center"><h3>⏱️ 37 h → 6 min</h3>full 1M migration<br><sub>re-embedding vs Queryn, end to end</sub></td>
    <td align="center"><h3>🚀 ~95,000×</h3>faster than the API<br><sub>pure translation vs re-embedding</sub></td>
    <td align="center"><h3>🎯 0.954</h3>best cosine fidelity<br><sub>qwen3-8b → me5-large</sub></td>
  </tr>
</table>

Changing embedding models usually means pushing **every row of text** back through the new model: hours or days of API calls, rate limits and retries. Queryn instead learns the map **between** the two embedding spaces once. Your existing vectors are then translated at the speed of a matrix multiply. 🧮

### ⏳ 1M vectors: re-embed vs translate

| Target model | 🐢 Re-embed via API (one request at a time) | ⚡ Queryn adapter | 🔥 Speed-up |
|---|---:|---:|---:|
| `multilingual-e5-large` | 37.1 h | **1.4 – 9.0 s** | ~15,000 – 95,000× |
| `text-embedding-3-small` | 9.5 h | **5.0 s** (from ada-002) | ~6,800× |
| `bge-m3` | 26.3 h | **1.2 – 9.3 s** | ~10,000 – 79,000× |
| `qwen3-embedding-8b` | 47.8 h | **4.7 – 16.9 s** | ~10,000 – 36,000× |
| **All 49 model pairs, back to back** | — | **≈ 4.2 min** | |

- 🧱 **The full migration speed** (reading the vector store, translating, writing back, checking quality) is **≈ 2,950 vectors/s** in the engine. The vector store is the bottleneck, not the adapter. That makes 1M vectors **≈ 6 minutes**, against **~37 hours** of re-embedding, or still ~40× faster than re-embedding with 10 parallel requests.
- 💸 **API cost** of an adapter migration is a fixed ~$0.0001 (a 64-row quality check), against $0.73 – $18 per 1M vectors to re-embed.
- 📊 Methodology, all 49 pairs, training times and quality on real-world text: **[docs/metrics.md](docs/metrics.md)**.

---

## 📸 Take a look

<table>
  <tr>
    <td width="50%"><img src="docs/assets/new-migration.png" alt="New migration dialog with live estimate"><br><sub>🧭 <b>New migration</b>: pick a collection and two models, and get a live estimate (time, cost, adapter quality) before you start.</sub></td>
    <td width="50%"><img src="docs/assets/job-done.png" alt="Finished migration job with progress, cost and sampled cosine"><br><sub>✅ <b>Job view</b>: live progress over SSE, a pause/resume/stop dock, adjustable batch size, and a quality check on a sample.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/adapters.png" alt="Adapter catalog read live from Hugging Face"><br><sub>🧩 <b>Adapter catalog</b>: 49 pairs read live from Hugging Face. Download only what you need, sha256-verified.</sub></td>
    <td width="50%"><img src="docs/assets/drift.png" alt="Drift test page"><br><sub>📡 <b>Drift test</b>: find out whether your provider's model quietly changed since your last dated footprint.</sub></td>
  </tr>
</table>

---

## ✨ What you get

- ⚡ **Adapter migrations**: translate a whole Qdrant or Weaviate collection into another model's space, using 1 – 34 MB ONNX adapters on plain CPU.
- 🔁 **Re-embed mode** for any pair that doesn't have an adapter yet.
- 🛟 **Crash-proof jobs**: every batch commits its cursor. Kill the process and it resumes exactly where it stopped, and an outage pauses the job instead of failing it.
- 🎛️ **Live job dock**: pause, resume, stop, and ×2 / ÷2 the batch size while the job runs.
- 💰 **Pre-flight estimates** from a real read of your collection and live provider prices.
- 📡 **Drift test**: checks whether a hosted embedding model has drifted since your last run.
- 🧩 **49 adapters** across 8 models, with a new pair appearing automatically when it's published on Hugging Face.

### 🧠 Supported models

| | Model | Dims |
|---|---|---:|
| 🟢 | `openai/text-embedding-3-small` | 1536 |
| 🟢 | `openai/text-embedding-ada-002` (source) | 1536 |
| 🟣 | `qwen/qwen3-embedding-8b` | 4096 |
| 🔵 | `baai/bge-m3` | 1024 |
| 🔵 | `intfloat/multilingual-e5-large` | 1024 |
| 🟠 | `perplexity/pplx-embed-v1-0.6b` | 1024 |
| ⚪ | `BAAI/bge-small-en-v1.5` (local FastEmbed) | 384 |
| ⚠️ | `nvidia/llama-nemotron-embed-vl-1b-v2` (deprecated by its provider; adapters still work) | 2048 |

---

## 🚀 Quickstart

```bash
git clone <this-repo> && cd queryn/app
uv sync
uv run uvicorn main:app      # 👉 http://127.0.0.1:8000, a setup wizard guides you
```

1. 🗄️ Connect a **Qdrant** or **Weaviate** instance.
2. 🔑 Add an **OpenRouter** key (used for the quality check and for re-embed mode).
3. 🧩 Download the adapters you need.
4. ⚡ Click **New migration** and watch it go.

No vector store with data yet? `try/` fills one with a sample RAG dataset in a single command. See [`try/README.md`](try/README.md).

---

## 🗺️ How it works

```
 existing vectors (model A) ──► ONNX adapter (A → B) ──► new collection (model B)
        Qdrant / Weaviate          linear or 1-hidden-layer MLP       next to the source
                                   trained on 349,674 paired texts
```

Each model pair has its own small mapper, trained on the same 349,674 texts embedded by both models. Two architectures compete for every pair, and the linear one wins 80% of the time. The full story (datasets, architectures, papers, pipelines) is in **[docs/professional_readme.md](docs/professional_readme.md)**.

---

## 📚 Docs

| | |
|---|---|
| 📊 [Metrics](docs/metrics.md) | Speed, cost, quality and training numbers, with methodology |
| 📘 [Technical README](docs/professional_readme.md) | The full project description: datasets, pipelines, architectures, results |
| 🏗️ [Architecture](docs/architecture.md) | A map of the whole project |
| 🔌 [Engine endpoints](docs/engine-endpoints.md) | Every engine route |
| 🧪 [Adapters](docs/Adapters.md) | Training your own adapters on other datasets |
| 🗓️ [Changelog & roadmap](docs/CHANGELOG.md) | What shipped and what's next |

## 🤝 Contributing

Issues and PRs are very welcome! 🙌 Good first places to look: new provider connectors, new adapter pairs, and the weakest pairs in [docs/metrics.md](docs/metrics.md).

## 📄 License

Apache 2.0. See [`LICENSE`](LICENSE).

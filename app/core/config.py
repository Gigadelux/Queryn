"""Runtime configuration and on-disk layout.

State is split by concern (see docs/engine-design-decisions.md §3):

    data/
      queryn.db                 SQLite: jobs (incl. resume cursor), providers,
                                connections, installed adapters, drift runs (WAL)
      secrets.json              pasted API keys, chmod 0600, never exported
      pricing_cache.json        cached OpenRouter /models (prices), 6 h TTL
      hub_catalog.json          adapter catalog built from the HF Hub config.json files, 6 h TTL
      adapters/<pair_id>/       downloaded ONNX adapters (model.onnx + config.json)
      jobs/<job_id>/
        progress.jsonl          append-only live progress feed

Everything is under DATA_DIR, which defaults to `app/data` and is overridable
with QUERYN_DATA_DIR so a container can point it at a mounted volume.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

_APP_DIR = Path(__file__).resolve().parent.parent  # .../app
_REPO_ROOT = _APP_DIR.parent


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    app_dir: Path = _APP_DIR
    repo_root: Path = _REPO_ROOT

    # Runner tuning.
    batch_size: int = 256               # starting batch size; the job dock doubles/halves it
    min_batch_size: int = 2             # a batch is never smaller than 2 vectors
    # The max is half the job's total rows (see services/job_control.batch_bounds).
    # This cap applies only while the source hasn't been counted yet.
    uncounted_max_batch_size: int = 4096
    max_concurrent_jobs: int = 1        # decision §6 — serial
    retry_attempts: int = 5             # per provider / store call before pausing the job
    retry_base_s: float = 1.0
    retry_max_s: float = 60.0
    validate_sample: int = 64           # rows re-embedded to measure translated-vs-real cosine

    # Pricing / model list from OpenRouter.
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    pricing_ttl_s: int = 6 * 3600

    # Adapters on the Hugging Face Hub (one repo per directed pair). The catalog is
    # built live from each repo's config.json (services/hub_catalog.py).
    hf_namespace: str = "QuerynAi"
    hf_repo_prefix: str = "queryn-adapter-"
    hub_catalog_ttl_s: int = 6 * 3600
    offline: bool = False               # QUERYN_OFFLINE=1: never call the Hub

    # Contact for the "report a bug / feature / provider" CTAs.
    report_email: str = "mirco.delux@gmail.com"

    # Where the real exported manifest lives, if this checkout has it.
    real_manifest: Path = field(
        default_factory=lambda: _REPO_ROOT
        / "Adapters" / "models" / "exported" / "v1" / "manifest.json"
    )
    bundled_manifest: Path = field(
        default_factory=lambda: _APP_DIR / "data" / "manifest.sample.json"
    )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "queryn.db"

    @property
    def secrets_path(self) -> Path:
        return self.data_dir / "secrets.json"

    @property
    def pricing_cache_path(self) -> Path:
        return self.data_dir / "pricing_cache.json"

    @property
    def hub_catalog_path(self) -> Path:
        return self.data_dir / "hub_catalog.json"

    @property
    def hf_cache_dir(self) -> Path:
        return self.data_dir / ".hf_cache"

    @property
    def adapters_dir(self) -> Path:
        return self.data_dir / "adapters"

    @property
    def jobs_dir(self) -> Path:
        return self.data_dir / "jobs"

    def adapter_dir(self, pair_id: str) -> Path:
        return self.adapters_dir / pair_id

    def job_dir(self, job_id: str) -> Path:
        return self.jobs_dir / job_id

    def progress_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "progress.jsonl"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.adapters_dir.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    data_dir = Path(
        os.environ.get("QUERYN_DATA_DIR", str(_APP_DIR / "data"))
    ).expanduser().resolve()
    settings = Settings(
        data_dir=data_dir,
        offline=os.environ.get("QUERYN_OFFLINE", "").strip().lower() in {"1", "true", "yes"},
    )
    settings.ensure_dirs()
    return settings

"""Domain types shared across the engine. Plain dataclasses + enums, no framework
imports — these travel through the registry, the runner, and the templates.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"                 # user pause, or provider/store outage — resumable
    DONE = "done"
    FAILED = "failed"
    INTERRUPTED = "interrupted"       # process died with the job mid-flight
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in {JobStatus.DONE, JobStatus.FAILED, JobStatus.CANCELLED}

    @property
    def is_resumable(self) -> bool:
        return self in {JobStatus.INTERRUPTED, JobStatus.FAILED, JobStatus.PAUSED}

    @property
    def is_live(self) -> bool:
        """States the UI should keep watching."""
        return self in {JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.PAUSED}

    @property
    def is_deletable(self) -> bool:
        return self in {JobStatus.DONE, JobStatus.CANCELLED, JobStatus.FAILED,
                        JobStatus.INTERRUPTED}


class Phase(str, Enum):
    QUEUED = "queued"
    READING = "reading"              # opening source collection, preparing target
    TRANSLATING = "translating"      # adapter inference / re-embedding, source -> target
    WRITING = "writing"              # upserting translated vectors into the target collection
    VALIDATING = "validating"        # sampled cosine vs a real re-embed of the same text
    DONE = "done"

    @classmethod
    def ordered(cls) -> list["Phase"]:
        return [cls.READING, cls.TRANSLATING, cls.WRITING, cls.VALIDATING]


class JobMode(str, Enum):
    ADAPTER = "adapter"              # translate stored vectors with a trained ONNX adapter
    REEMBED = "reembed"              # re-embed the stored text through the provider


class Control(str, Enum):
    RUN = "run"
    PAUSE = "pause"
    STOP = "stop"


@dataclass
class AdapterInfo:
    pair_id: str
    source_model: str
    target_model: str
    in_dim: int
    out_dim: int
    architecture: str               # "linear" | "deep"
    best_test_cos: float
    source: str = "bundled"         # "hub" | "local" | "bundled"
    installed: bool = False
    files: dict = field(default_factory=dict)   # name -> {sha256, bytes}
    repo_id: str | None = None      # e.g. "QuerynAi/queryn-adapter-ada-002_to_bge-m3"
    revision: str | None = None     # Hub commit sha the entry was read from
    best_epoch: int | None = None
    opset: int | None = None
    converted_at: str | None = None
    installed_revision: str | None = None

    @property
    def update_available(self) -> bool:
        """Installed from an older Hub commit than the one the catalog lists."""
        return bool(self.installed and self.revision and self.installed_revision
                    and self.installed_revision != self.revision)


@dataclass
class Provider:
    """An embedding provider account (BYOK). Only OpenRouter for now."""
    id: str
    kind: str                       # "openrouter"
    nickname: str
    base_url: str
    secret_ref: str                 # key into secrets.json / env var name override
    created_at: str = ""
    key_present: bool = False       # derived at read time; never the value
    key_masked: str = ""


@dataclass
class Connection:
    """A vector store the user administers (Qdrant / Weaviate)."""
    id: str
    kind: str                       # "qdrant" | "weaviate"
    nickname: str
    url: str
    secret_ref: str = ""
    created_at: str = ""
    key_present: bool = False
    key_masked: str = ""


@dataclass
class Estimate:
    rows: int
    source_model: str
    target_model: str
    in_dim: int
    out_dim: int
    has_adapter: bool
    adapter_cos: float | None
    requests: int
    read_bytes: int
    write_bytes: int
    est_cost_usd: float             # the chosen path (adapter: validation sample only)
    est_reembed_cost_usd: float     # what a full re-embed would cost instead
    est_seconds: float
    tokens_per_row: float = 0.0     # measured from a sample of the source payloads
    price_per_mtok: float | None = None   # live OpenRouter price of the target model
    priced: bool = False            # False when the live price could not be fetched
    sampled_rows: int = 0


@dataclass
class ProgressEvent:
    job_id: str
    ts: str
    phase: str
    rows_done: int
    rows_total: int
    batch_index: int
    rate_s: float                   # rows/second, windowed
    cost_usd: float                 # cumulative
    eta_s: float | None
    cos_sample: float | None        # rolling sampled cosine during validating
    message: str = ""
    batch_size: int = 0

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, line: str) -> "ProgressEvent":
        data = json.loads(line)
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class Job:
    id: str
    source_model: str               # exact provider model id, e.g. "openai/text-embedding-3-small"
    target_model: str
    rows_total: int
    adapter_pair_id: str | None
    mode: JobMode = JobMode.ADAPTER
    connection_id: str | None = None
    provider_id: str | None = None
    source_collection: str = ""
    target_collection: str = ""
    text_field: str = "text"
    batch_size: int = 256
    cursor: str | None = None       # JSON-encoded store cursor of the next unread row
    batches_done: int = 0
    control: Control = Control.RUN
    retries: int = 0
    blocker: str | None = None      # e.g. "collection_limit": why a paused job can't go on
    replace_source: bool = False    # user confirmed: overwrite the source collection in place
    status: JobStatus = JobStatus.QUEUED
    phase: Phase = Phase.QUEUED
    rows_done: int = 0
    cost_usd: float = 0.0
    cos_sample: float | None = None
    error: str | None = None
    created_at: datetime = field(default_factory=utcnow)
    started_at: datetime | None = None
    finished_at: datetime | None = None

    @property
    def pct(self) -> float:
        if not self.rows_total:
            return 0.0
        return min(100.0, round(100.0 * self.rows_done / self.rows_total, 1))

    @property
    def duration_s(self) -> float | None:
        if not self.started_at:
            return None
        end = self.finished_at or utcnow()
        return (end - self.started_at).total_seconds()


@dataclass
class DriftRun:
    id: str
    provider_id: str
    model_id: str
    connection_id: str
    kind: str                       # "footprint" | "test"
    mean_cos: float | None
    min_cos: float | None
    per_topic: dict
    cost_usd: float
    verdict: str
    ts: str                         # when this run happened (= the new footprint's date)
    baseline_ts: str | None = None  # date of the footprint this run was compared with

"""Live adapter catalog built from the Hugging Face Hub.

Every directed pair is a public repo `QuerynAi/queryn-adapter-<pair_id>` whose
`config.json` (written by Adapters/ptConverter.py) describes it completely:

    pair_id, source_model, target_model, architecture, best_epoch, best_test_cos,
    io.input_dim / io.output_dim, onnx.opset, provenance.converted_at,
    files["model.onnx"] = {sha256, bytes}

Refresh is incremental and pinned to revisions:

    1 request    list_models(author, search=prefix, expand=[sha, lastModified])
    N requests   config.json — only for repos that are new or whose sha changed,
                 downloaded at exactly that sha, 8 in parallel

The result is cached in `data/hub_catalog.json` (TTL `hub_catalog_ttl_s`).
When the Hub is unreachable the stale cache is served (`stale=True`); with no
cache at all `snapshot()` returns None and core/catalog.py falls back to the
local/bundled manifest. `QUERYN_OFFLINE=1` never touches the network.

Same cache/stale discipline as services/pricing.py.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from core.config import get_settings
from helpers.atomic import write_json_atomic

log = logging.getLogger("queryn.hub_catalog")

_LOCK = threading.Lock()
_MEMO: dict | None = None


class ConfigError(ValueError):
    pass


# ---- network (patched in tests) ---------------------------------------------

def list_repos() -> list[dict]:
    """[{repo_id, sha, last_modified}] for every adapter repo in the namespace."""
    from huggingface_hub import HfApi

    s = get_settings()
    prefix = f"{s.hf_namespace}/{s.hf_repo_prefix}"
    out = []
    for m in HfApi().list_models(author=s.hf_namespace, search=s.hf_repo_prefix,
                                 expand=["sha", "lastModified"]):
        if not m.id.startswith(prefix):
            continue
        lm = getattr(m, "last_modified", None)
        out.append({"repo_id": m.id, "sha": m.sha,
                    "last_modified": lm.isoformat() if lm else None})
    return out


def fetch_config(repo_id: str, sha: str | None) -> dict:
    from huggingface_hub import hf_hub_download

    path = hf_hub_download(repo_id, "config.json", revision=sha,
                           cache_dir=str(get_settings().hf_cache_dir))
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


# ---- parsing ---------------------------------------------------------------

def parse_config(cfg: dict, repo_id: str, sha: str | None) -> dict:
    """Map one repo's config.json to a catalog entry. Raises ConfigError."""
    if not isinstance(cfg, dict):
        raise ConfigError("config.json is not an object")
    io = cfg.get("io") or {}
    try:
        entry = {
            "pair_id": str(cfg["pair_id"]),
            "source_model": str(cfg["source_model"]),
            "target_model": str(cfg["target_model"]),
            "architecture": str(cfg.get("architecture", "unknown")),
            "best_test_cos": float(cfg["best_test_cos"]),
            "best_epoch": cfg.get("best_epoch"),
            "in_dim": int(io["input_dim"]),
            "out_dim": int(io["output_dim"]),
            "opset": (cfg.get("onnx") or {}).get("opset"),
            "converted_at": (cfg.get("provenance") or {}).get("converted_at"),
            "files": cfg.get("files") or {},
            "repo_id": repo_id,
            "revision": sha,
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError(f"missing or invalid field: {exc}") from exc
    onnx_sha = (entry["files"].get("model.onnx") or {}).get("sha256")
    if not onnx_sha:
        raise ConfigError("files['model.onnx'].sha256 missing")
    expected_repo = f"{get_settings().hf_namespace}/{get_settings().hf_repo_prefix}{entry['pair_id']}"
    if repo_id != expected_repo:
        raise ConfigError(f"pair_id {entry['pair_id']!r} doesn't match repo name")
    return entry


# ---- cache + refresh -------------------------------------------------------

def _load_cache() -> dict | None:
    path = get_settings().hub_catalog_path
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) and "entries" in data else None
    except (ValueError, OSError):
        return None


def refresh(previous: dict | None) -> dict:
    """Rebuild from the Hub, reusing entries whose revision didn't change."""
    repos = list_repos()
    prev_entries: dict[str, dict] = (previous or {}).get("entries", {})
    by_repo_prev = {e["repo_id"]: e for e in prev_entries.values() if e.get("repo_id")}

    entries: dict[str, dict] = {}
    to_fetch: list[dict] = []
    for r in repos:
        old = by_repo_prev.get(r["repo_id"])
        if old and r["sha"] and old.get("revision") == r["sha"]:
            entries[old["pair_id"]] = old
        else:
            to_fetch.append(r)

    errors: list[dict] = []

    def work(r: dict) -> tuple[dict, dict | None, str | None]:
        try:
            return r, parse_config(fetch_config(r["repo_id"], r["sha"]), r["repo_id"], r["sha"]), None
        except Exception as exc:  # noqa: BLE001 — one bad repo never breaks the catalog
            return r, None, str(exc)

    if to_fetch:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for r, entry, err in pool.map(work, to_fetch):
                if entry is not None:
                    entry["last_modified"] = r.get("last_modified")
                    entries[entry["pair_id"]] = entry
                else:
                    errors.append({"repo_id": r["repo_id"], "error": err})
                    log.warning("skipped %s: %s", r["repo_id"], err)

    return {
        "fetched_at": time.time(),
        "source": "hub",
        "repo_count": len(repos),
        "fetched_configs": len(to_fetch),
        "entries": entries,
        "errors": errors,
    }


def snapshot(*, force: bool = False) -> dict | None:
    """Cached catalog, refreshed when older than the TTL (or when forced).
    Adds `stale` / `error`. None = no Hub data at all (use the fallback)."""
    global _MEMO
    s = get_settings()
    with _LOCK:
        cached = _MEMO or _load_cache()
        if s.offline:
            return {**cached, "stale": True, "error": "offline mode"} if cached else None
        fresh = cached and (time.time() - cached.get("fetched_at", 0)) < s.hub_catalog_ttl_s
        if fresh and not force:
            _MEMO = cached
            return {**cached, "stale": False, "error": None}
        try:
            snap = refresh(cached)
            if not snap["entries"] and cached:
                raise RuntimeError("the Hub returned no usable adapters")
        except Exception as exc:  # noqa: BLE001 — network, auth, rate limits, …
            log.warning("hub catalog refresh failed: %s", exc)
            if cached:
                _MEMO = cached
                return {**cached, "stale": True, "error": str(exc)}
            return None
        write_json_atomic(s.hub_catalog_path, snap)
        _MEMO = snap
        return {**snap, "stale": False, "error": None}


def reset_memo() -> None:
    global _MEMO
    _MEMO = None


def warm() -> Any:
    """Background warm-up at startup (never raises)."""
    try:
        return snapshot()
    except Exception:  # noqa: BLE001
        return None

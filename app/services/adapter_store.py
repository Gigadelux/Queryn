"""Download adapters from the Hugging Face Hub — only the ones the user picks.

Each directed pair is its own public repo, `QuerynAi/queryn-adapter-<pair_id>`,
holding `model.onnx` + `config.json` (+ `model.safetensors`, which the runtime
doesn't need and we don't fetch). Install is:

    hf_hub_download → data/adapters/.tmp-<pair>/   (pinned to the catalog's revision;
                                                 sha256 checked vs catalog + config.json)
    os.replace       → data/adapters/<pair>/         (atomic: never half-installed)
    INSERT           → adapters_installed

A failed checksum or download leaves nothing behind.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from core import catalog
from core.config import get_settings
from core.models import utcnow
from core.registry import get_registry

_FILES = ("model.onnx", "config.json")


class AdapterDownloadError(RuntimeError):
    pass


@dataclass
class InstallResult:
    pair_id: str
    ok: bool
    message: str


def repo_id(pair_id: str) -> str:
    s = get_settings()
    return f"{s.hf_namespace}/{s.hf_repo_prefix}{pair_id}"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _hf_fetch(repo: str, filename: str, dest_dir: Path, revision: str | None = None) -> Path:
    from huggingface_hub import hf_hub_download

    return Path(hf_hub_download(repo_id=repo, filename=filename, local_dir=str(dest_dir),
                                revision=revision))


def install(pair_id: str, *, fetch: Callable[..., Path] | None = None) -> InstallResult:
    """Install one pair at exactly the Hub revision the catalog was read from.

    The model.onnx checksum must match both the catalog entry and the `files`
    block of the config.json downloaded alongside it, so the weights, their
    checksum and the catalog all describe the same commit."""
    info = catalog.manifest_entry(pair_id)
    if info is None:
        return InstallResult(pair_id, False, "unknown adapter pair")
    s = get_settings()
    final = s.adapter_dir(pair_id)
    tmp = s.adapters_dir / f".tmp-{pair_id}"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    fetch = fetch or _hf_fetch
    repo = info.repo_id or repo_id(pair_id)
    try:
        for name in _FILES:
            got = fetch(repo, name, tmp, info.revision) if info.revision else fetch(repo, name, tmp)
            if got.resolve() != (tmp / name).resolve():
                shutil.copyfile(got, tmp / name)
        actual = _sha256(tmp / "model.onnx")
        expected = (info.files.get("model.onnx") or {}).get("sha256")
        if expected and actual != expected:
            raise AdapterDownloadError(
                f"checksum mismatch for {pair_id}/model.onnx (catalog expects "
                f"{expected[:12]}…, got {actual[:12]}…). Refresh the catalog and retry.")
        try:
            shipped = json.loads((tmp / "config.json").read_text())
        except (OSError, ValueError) as exc:
            raise AdapterDownloadError(f"{pair_id}: config.json is unreadable") from exc
        shipped_sha = ((shipped.get("files") or {}).get("model.onnx") or {}).get("sha256")
        if shipped_sha and shipped_sha != actual:
            raise AdapterDownloadError(
                f"{pair_id}: model.onnx doesn't match its own config.json "
                f"({shipped_sha[:12]}… vs {actual[:12]}…)")
        # drop HF's local-dir metadata cache, keep only the two runtime files
        shutil.rmtree(tmp / ".cache", ignore_errors=True)
        if final.exists():
            shutil.rmtree(final)
        os.replace(tmp, final)
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(tmp, ignore_errors=True)
        return InstallResult(pair_id, False, str(exc))

    with get_registry().conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO adapters_installed (pair_id, version, sha256, path, "
            "installed_at) VALUES (?,?,?,?,?)",
            (pair_id, info.revision or catalog.catalog_meta().get("version", "?"), actual,
             str(final), utcnow().isoformat()),
        )
    return InstallResult(pair_id, True, "installed")


def download(pair_ids: list[str], *, fetch=None,
             on_progress: Callable[[int, int, InstallResult], None] | None = None
             ) -> list[InstallResult]:
    """Install exactly the selected pairs (nothing else is fetched)."""
    results = []
    unique = list(dict.fromkeys(p for p in pair_ids if p))
    for i, pid in enumerate(unique, start=1):
        res = install(pid, fetch=fetch)
        results.append(res)
        if on_progress:
            on_progress(i, len(unique), res)
    return results


def uninstall(pair_id: str) -> None:
    shutil.rmtree(get_settings().adapter_dir(pair_id), ignore_errors=True)
    with get_registry().conn() as conn:
        conn.execute("DELETE FROM adapters_installed WHERE pair_id = ?", (pair_id,))


def uninstall_all() -> int:
    with get_registry().conn() as conn:
        ids = [r["pair_id"] for r in conn.execute("SELECT pair_id FROM adapters_installed")]
    for pid in ids:
        uninstall(pid)
    return len(ids)

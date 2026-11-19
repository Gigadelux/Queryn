"""Pasted API keys (`data/secrets.json`, chmod 0600).

Keys entered in the UI land here and nowhere else: never in SQLite, never in a
Settings export, never echoed back (only `mask()`ed). An environment variable
with the same name as the `ref` overrides the stored value, so a container can
inject keys with `-e` / a secrets file without touching the UI.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from core.config import get_settings

_LOCK = threading.Lock()


def _path() -> Path:
    return get_settings().secrets_path


def _read() -> dict[str, str]:
    path = _path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def _write(data: dict[str, str]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    # Create the temp file 0600 from the start so the key is never world-readable.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def ref_for(kind: str, obj_id: str) -> str:
    """Stable secret name, also usable as an env-var override, e.g.
    QUERYN_SECRET_PROVIDER_3F2A…"""
    return f"QUERYN_SECRET_{kind.upper()}_{obj_id.upper()}"


def get(ref: str) -> str | None:
    if not ref:
        return None
    env = os.environ.get(ref, "").strip()
    if env:
        return env
    value = _read().get(ref, "").strip()
    return value or None


def put(ref: str, value: str) -> None:
    value = (value or "").strip()
    with _LOCK:
        data = _read()
        if value:
            data[ref] = value
        else:
            data.pop(ref, None)
        _write(data)


def delete(ref: str) -> None:
    with _LOCK:
        data = _read()
        if data.pop(ref, None) is not None:
            _write(data)


def wipe() -> None:
    with _LOCK:
        path = _path()
        if path.exists():
            path.unlink()


def mask(value: str | None) -> str:
    if not value:
        return ""
    if len(value) <= 10:
        return "•" * len(value)
    head = value[:6] if value.startswith("sk-") else value[:3]
    return f"{head}…{value[-4:]}"

"""Vector-store connections the user administers — the `connections` table.

Qdrant and Weaviate for now. A connection is just *where* (URL) and *how to
authenticate* (an optional key, kept in `core.secrets`). Talking to the store
goes through `services/connectors/translate_conn.py`.
"""

from __future__ import annotations

from core import secrets
from core.models import Connection, utcnow
from core.registry import get_registry, new_id

SUPPORTED_KINDS = ("qdrant", "weaviate")
DEFAULT_URLS = {"qdrant": "http://localhost:6333", "weaviate": "http://localhost:8080"}


class ConnectionError_(ValueError):
    pass


def _hydrate(row) -> Connection:
    key = secrets.get(row["secret_ref"]) if row["secret_ref"] else None
    return Connection(
        id=row["id"],
        kind=row["kind"],
        nickname=row["nickname"],
        url=row["url"],
        secret_ref=row["secret_ref"],
        created_at=row["created_at"],
        key_present=bool(key),
        key_masked=secrets.mask(key),
    )


def load() -> list[Connection]:
    with get_registry().conn() as conn:
        rows = conn.execute("SELECT * FROM connections ORDER BY created_at").fetchall()
    return [_hydrate(r) for r in rows]


def get(connection_id: str) -> Connection | None:
    with get_registry().conn() as conn:
        row = conn.execute("SELECT * FROM connections WHERE id = ?",
                           (connection_id,)).fetchone()
    return _hydrate(row) if row else None


def api_key(connection: Connection) -> str | None:
    return secrets.get(connection.secret_ref) if connection.secret_ref else None


def create(*, kind: str, nickname: str, url: str, api_key: str = "") -> Connection:
    kind = (kind or "").strip().lower()
    if kind not in SUPPORTED_KINDS:
        raise ConnectionError_(f"unsupported vector store {kind!r}")
    nickname = (nickname or "").strip() or kind
    url = (url or "").strip().rstrip("/") or DEFAULT_URLS[kind]
    cid = new_id()
    ref = secrets.ref_for("connection", cid) if api_key.strip() else ""
    try:
        with get_registry().conn() as conn:
            conn.execute(
                "INSERT INTO connections (id, kind, nickname, url, secret_ref, created_at)"
                " VALUES (?,?,?,?,?,?)",
                (cid, kind, nickname, url, ref, utcnow().isoformat()),
            )
    except Exception as exc:
        raise ConnectionError_(f"a connection named {nickname!r} already exists") from exc
    if ref:
        secrets.put(ref, api_key)
    return get(cid)  # type: ignore[return-value]


def delete(connection_id: str) -> None:
    current = get(connection_id)
    if current is None:
        return
    with get_registry().conn() as conn:
        conn.execute("DELETE FROM connections WHERE id = ?", (connection_id,))
    if current.secret_ref:
        secrets.delete(current.secret_ref)

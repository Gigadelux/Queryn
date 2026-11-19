"""View logic for vector-store connections (Qdrant / Weaviate)."""

from __future__ import annotations

from core import connections as connections_store
from core.models import Connection
from services.connectors import translate_conn as tc


def list_context(**extra) -> dict:
    return {
        "connections": connections_store.load(),
        "kinds": connections_store.SUPPORTED_KINDS,
        "default_urls": connections_store.DEFAULT_URLS,
        **extra,
    }


def test(kind: str, url: str, api_key: str = "") -> dict:
    """Try a connection *before* saving it."""
    kind = (kind or "").lower()
    if kind not in connections_store.SUPPORTED_KINDS:
        return {"ok": False, "message": f"Unsupported store {kind!r}.", "collections": []}
    url = url.strip() or connections_store.DEFAULT_URLS[kind]
    probe = Connection(id="probe", kind=kind, nickname="probe", url=url)
    try:
        with tc.TranslateConn.from_connection(probe, api_key=api_key or None,
                                              attempts=1) as store:
            if not store.ping():
                return {"ok": False, "collections": [],
                        "message": f"No answer from {kind} at {url}. Is it running?"}
            cols = store.list_collections()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": f"Couldn't connect: {exc}", "collections": []}
    return {"ok": True, "collections": cols,
            "message": f"Connected. {len(cols)} collection(s) found."}


def create(form: dict) -> dict:
    try:
        c = connections_store.create(kind=form.get("kind", ""), nickname=form.get("nickname", ""),
                                     url=form.get("url", ""), api_key=form.get("api_key", ""))
    except connections_store.ConnectionError_ as exc:
        return list_context(error=str(exc))
    return list_context(saved=f"Added {c.nickname}.", created=c)


def delete(connection_id: str) -> dict:
    connections_store.delete(connection_id)
    return list_context(saved="Connection removed.")

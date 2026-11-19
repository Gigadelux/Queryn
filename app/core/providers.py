"""Embedding-provider accounts (BYOK) — the `providers` table.

A provider is an *account* (kind + nickname + base URL + key), not a model: the
models are listed live from the provider (`services/pricing.py`) and always
referenced by their exact id (e.g. "openai/text-embedding-3-small").

Only OpenRouter is accepted for now; anything else goes through the "request a
provider" CTA. The key is stored by `core.secrets`, never in SQLite.
"""

from __future__ import annotations

from core import secrets
from core.models import Provider, utcnow
from core.registry import get_registry, new_id

SUPPORTED_KINDS: dict[str, str] = {
    "openrouter": "https://openrouter.ai/api/v1",
}


class ProviderError(ValueError):
    pass


def _hydrate(row) -> Provider:
    key = secrets.get(row["secret_ref"])
    return Provider(
        id=row["id"],
        kind=row["kind"],
        nickname=row["nickname"],
        base_url=row["base_url"],
        secret_ref=row["secret_ref"],
        created_at=row["created_at"],
        key_present=bool(key),
        key_masked=secrets.mask(key),
    )


def load() -> list[Provider]:
    with get_registry().conn() as conn:
        rows = conn.execute("SELECT * FROM providers ORDER BY created_at").fetchall()
    return [_hydrate(r) for r in rows]


def get(provider_id: str) -> Provider | None:
    with get_registry().conn() as conn:
        row = conn.execute("SELECT * FROM providers WHERE id = ?", (provider_id,)).fetchone()
    return _hydrate(row) if row else None


def usable() -> list[Provider]:
    """Providers with a key — the only ones a job or drift test can use."""
    return [p for p in load() if p.key_present]


def api_key(provider: Provider) -> str | None:
    return secrets.get(provider.secret_ref)


def create(*, nickname: str, api_key: str, kind: str = "openrouter",
           base_url: str | None = None) -> Provider:
    nickname = (nickname or "").strip()
    if not nickname:
        raise ProviderError("nickname is required")
    if kind not in SUPPORTED_KINDS:
        raise ProviderError(f"provider kind {kind!r} is not supported yet")
    if not (api_key or "").strip():
        raise ProviderError("API key is required")
    pid = new_id()
    ref = secrets.ref_for("provider", pid)
    try:
        with get_registry().conn() as conn:
            conn.execute(
                "INSERT INTO providers (id, kind, nickname, base_url, secret_ref, created_at)"
                " VALUES (?,?,?,?,?,?)",
                (pid, kind, nickname, (base_url or SUPPORTED_KINDS[kind]).rstrip("/"),
                 ref, utcnow().isoformat()),
            )
    except Exception as exc:  # sqlite3.IntegrityError on duplicate nickname
        raise ProviderError(f"a provider named {nickname!r} already exists") from exc
    secrets.put(ref, api_key)
    return get(pid)  # type: ignore[return-value]


def update(provider_id: str, *, nickname: str | None = None, api_key: str | None = None,
           base_url: str | None = None) -> Provider:
    current = get(provider_id)
    if current is None:
        raise ProviderError("provider not found")
    fields: dict[str, str] = {}
    if nickname is not None and nickname.strip():
        fields["nickname"] = nickname.strip()
    if base_url is not None and base_url.strip():
        fields["base_url"] = base_url.strip().rstrip("/")
    if fields:
        cols = ", ".join(f"{k} = ?" for k in fields)
        try:
            with get_registry().conn() as conn:
                conn.execute(f"UPDATE providers SET {cols} WHERE id = ?",
                             [*fields.values(), provider_id])
        except Exception as exc:
            raise ProviderError("nickname already in use") from exc
    if api_key is not None and api_key.strip():
        secrets.put(current.secret_ref, api_key)
    return get(provider_id)  # type: ignore[return-value]


def delete(provider_id: str) -> None:
    current = get(provider_id)
    if current is None:
        return
    with get_registry().conn() as conn:
        conn.execute("DELETE FROM providers WHERE id = ?", (provider_id,))
    secrets.delete(current.secret_ref)

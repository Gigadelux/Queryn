"""View logic for the Providers page — provider *accounts* (nickname + key),
not models. Only OpenRouter for now; others via the request-a-provider CTA."""

from __future__ import annotations

from core import providers as providers_store
from services.connectors import translate_conn as tc


def list_context(**extra) -> dict:
    return {
        "providers": providers_store.load(),
        "kinds": list(providers_store.SUPPORTED_KINDS),
        **extra,
    }


def create(form: dict) -> dict:
    try:
        p = providers_store.create(
            nickname=form.get("nickname", ""),
            api_key=form.get("api_key", ""),
            kind=form.get("kind", "openrouter"),
        )
    except providers_store.ProviderError as exc:
        return list_context(error=str(exc), form=form)
    return list_context(saved=f"Added {p.nickname}.")


def update(provider_id: str, form: dict) -> dict:
    try:
        p = providers_store.update(provider_id, nickname=form.get("nickname"),
                                   api_key=form.get("api_key") or None)
    except providers_store.ProviderError as exc:
        return list_context(error=str(exc))
    return list_context(saved=f"Saved {p.nickname}.")


def delete(provider_id: str) -> dict:
    providers_store.delete(provider_id)
    return list_context(saved="Provider removed.")


def check(provider_id: str) -> dict:
    p = providers_store.get(provider_id)
    if p is None:
        return {"ok": False, "message": "Provider not found."}
    try:
        ok = tc.embedder_for(p).check_key()
    except tc.ProviderError as exc:
        return {"ok": False, "message": str(exc)}
    return {"ok": ok, "message": "OpenRouter accepted the key." if ok
            else "OpenRouter rejected the key, or couldn't be reached."}

"""First-run setup: shown while the registry is empty (no jobs, no connections).

    step 1  connect your Qdrant / Weaviate
    step 2  add an OpenRouter provider (optional for adapter-only migrations)
    step 3  pick which adapters to download (none are pre-selected)
    step 4  done
"""

from __future__ import annotations

from controllers import adapters_controller, connections_controller, providers_controller
from core import connections as connections_store
from core import providers as providers_store
from core.registry import get_registry

STEPS = ["Vector store", "Provider", "Adapters", "Done"]


def needs_setup() -> bool:
    return get_registry().is_empty()


def context(step: int, **extra) -> dict:
    step = max(1, min(len(STEPS), step))
    ctx = {
        "step": step,
        "steps": STEPS,
        "has_connection": bool(connections_store.load()),
        "has_provider": bool(providers_store.load()),
        **extra,
    }
    if step == 1:
        ctx.update(connections_controller.list_context())
    elif step == 2:
        ctx.update(providers_controller.list_context())
    elif step == 3:
        ctx.update(adapters_controller.list_context())
    return ctx

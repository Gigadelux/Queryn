"""Shared Jinja2 environment for the dashboard endpoints."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from fastapi import Request
from fastapi.templating import Jinja2Templates

from core import __version__
from core.config import get_settings

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent.parent / "templates"

templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))
templates.env.globals["app_version"] = __version__


def mailto(kind: str, page: str = "") -> str:
    """Prefilled report link. `kind`: bug | feature | provider."""
    subjects = {
        "bug": "[Queryn] Bug / feature report",
        "provider": "[Queryn] Provider request",
    }
    bodies = {
        "bug": "What happened:\n\nWhat I expected:\n\nSteps to reproduce:\n\n",
        "provider": "Provider I'd like to use (name + docs link):\n\nModels I need:\n\n",
    }
    body = bodies.get(kind, bodies["bug"]) + f"---\nQueryn engine v{__version__}\nPage: {page}\n"
    return (f"mailto:{get_settings().report_email}"
            f"?subject={quote(subjects.get(kind, subjects['bug']))}&body={quote(body)}")


templates.env.globals["mailto"] = mailto

_STATIC_DIR = _TEMPLATE_DIR.parent / "static"


def asset(path: str) -> str:
    """Versioned static URL (`?v=<mtime>`), so browsers fetch fresh CSS/JS after
    every change instead of rendering new markup with a cached stylesheet."""
    try:
        v = int((_STATIC_DIR / path).stat().st_mtime)
    except OSError:
        v = 0
    return f"/static/{path}?v={v}"


templates.env.globals["asset"] = asset


def _parse_ts(value):
    from datetime import datetime, timezone

    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):          # epoch seconds (e.g. cache fetched_at)
        return datetime.fromtimestamp(value, tz=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def fmt_date(value, with_time: bool = True) -> str:
    """'19 Nov 2026, 05:24 UTC' (or just the day)."""
    dt = _parse_ts(value)
    if dt is None:
        return "—"
    return dt.strftime("%-d %b %Y, %H:%M UTC" if with_time else "%-d %b %Y")


def fmt_ago(value) -> str:
    from datetime import datetime, timezone

    dt = _parse_ts(value)
    if dt is None:
        return ""
    secs = int((datetime.now(timezone.utc) - dt).total_seconds())
    if secs < 90:
        return "just now"
    for unit, size in (("year", 31_536_000), ("month", 2_592_000), ("day", 86_400),
                       ("hour", 3_600), ("minute", 60)):
        if secs >= size:
            n = secs // size
            return f"{n} {unit}{'s' if n > 1 else ''} ago"
    return "just now"


templates.env.filters["date"] = fmt_date
templates.env.filters["ago"] = fmt_ago


def render(request: Request, name: str, ctx: dict | None = None, *, status_code: int = 200,
           headers: dict | None = None):
    payload = {"nav": _nav_for(request.url.path), "page_path": request.url.path}
    if ctx:
        payload.update(ctx)
    return templates.TemplateResponse(
        request=request, name=name, context=payload, status_code=status_code,
        headers=headers,
    )


def is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _nav_for(path: str) -> str:
    for prefix in ("adapters", "providers", "connections", "drift", "settings", "setup"):
        if path.startswith(f"/{prefix}"):
            return prefix
    return "migrations"

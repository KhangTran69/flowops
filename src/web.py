"""Jinja2 rendering helpers for the server-rendered operator UI."""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def retirement_console_origin(environ: Mapping[str, str] | None = None) -> str | None:
    """Validate the opt-in, local-only legacy UI retirement rehearsal."""
    values = environ if environ is not None else os.environ
    enabled = values.get("FLOWOPS_LEGACY_UI_REHEARSAL", "0")
    if enabled == "0":
        return None
    if enabled != "1":
        raise ValueError("FLOWOPS_LEGACY_UI_REHEARSAL must be 0 or 1")
    if values.get("FLOWOPS_ENVIRONMENT", "development") != "development" or any(
        values.get(f"FLOWOPS_{adapter}_ADAPTER", "simulated") != "simulated"
        for adapter in ("ACTION", "AI", "AUTOMATION")
    ):
        raise ValueError("Legacy UI rehearsal requires simulated development")
    origin = values.get("FLOWOPS_LEGACY_UI_CONSOLE_ORIGIN", "http://127.0.0.1:8787")
    parsed = urlsplit(origin)
    if (
        any(char.isspace() for char in origin)
        or parsed.scheme not in {"http", "https"}
        or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or parsed.port == 0
    ):
        raise ValueError("Legacy UI rehearsal requires a loopback console origin")
    return f"{parsed.scheme}://{parsed.netloc}"


def workforce_retirement_console_origin(environ: Mapping[str, str] | None = None) -> str | None:
    """Require an explicitly configured local synthetic workforce console."""
    values = environ if environ is not None else os.environ
    enabled = values.get("FLOWOPS_LEGACY_WORKFORCE_UI_REHEARSAL", "0")
    if enabled == "0":
        return None
    if enabled != "1":
        raise ValueError("FLOWOPS_LEGACY_WORKFORCE_UI_REHEARSAL must be 0 or 1")
    origin = retirement_console_origin(values)
    if (
        not origin
        or values.get("FLOWOPS_COMMAND_CENTER_DEV") != "true"
        or values.get("FLOWOPS_COMMAND_CENTER_WORKFORCE_DEV") != "true"
        or values.get("DEV_USER_ROLE") != "admin"
    ):
        raise ValueError("Workforce rehearsal requires the local administrator preview")
    return origin


def legacy_ui_disabled(path: str) -> bool:
    if path == "/ui" or path.startswith("/ui/"):
        return retirement_console_origin() is not None
    if path == "/workforce/ui" or path.startswith("/workforce/ui/"):
        return workforce_retirement_console_origin() is not None
    return False


def operator_link(legacy_path: str, react_path: str) -> str:
    origin = (workforce_retirement_console_origin() if legacy_path == "/workforce/ui"
              else retirement_console_origin())
    return origin + react_path if origin else legacy_path


def render(
    request: Request,
    template: str,
    context: dict[str, Any] | None = None,
    *,
    status_code: int = 200,
) -> HTMLResponse:
    """Render one template with the request available to url_for and escapes."""
    values = {
        "request": request,
        "operator_link": operator_link,
        "actor": getattr(request.state, "actor", None),
        "csrf_token": getattr(request.state, "csrf_token", ""),
        "ui_auth_required": os.environ.get(
            "FLOWOPS_UI_AUTH_REQUIRED", "false"
        ).lower()
        == "true",
        **(context or {}),
    }
    return templates.TemplateResponse(
        request=request,
        name=template,
        context=values,
        status_code=status_code,
    )

"""CORS configuration helpers."""
from __future__ import annotations


def configured_cors_origins(config) -> list[str]:
    raw = getattr(getattr(config, "server", None), "cors_allowed_origins", []) or []
    return [str(origin).strip() for origin in raw if str(origin).strip()]

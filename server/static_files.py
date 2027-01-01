"""Safe static-file helpers for the bundled Web UI."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote


def resolve_spa_asset(root: Path, request_path: str) -> Path | None:
    root_resolved = root.resolve()
    decoded = unquote(str(request_path or "").lstrip("/\\"))
    candidate = (root_resolved / decoded).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError:
        return None
    if not candidate.exists() or not candidate.is_file():
        return None
    return candidate

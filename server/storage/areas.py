"""Community Edition local storage areas (file_transfer and client_logs)."""
from __future__ import annotations

import posixpath
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Callable

from .backend import StorageError


@dataclass(frozen=True)
class AreaDef:
    name: str
    base_dir: Callable[[], Path]
    externalizable: bool = False
    pin_patterns: tuple[str, ...] = ()
    exclude_prefixes: tuple[str, ...] = ()
    backup_exclude_prefixes: tuple[str, ...] | None = None


def _file_transfer_base() -> Path:
    from fastapi import HTTPException
    from server.routers import files

    try:
        return files._ensure_file_transfer_dirs()[0]
    except HTTPException as exc:
        raise StorageError(f"file_transfer area unavailable: {exc.detail}") from exc


def _client_logs_base() -> Path:
    from server.routers import clientlogs

    return clientlogs._get_storage_dir()


AREAS: dict[str, AreaDef] = {
    "file_transfer": AreaDef(
        "file_transfer",
        _file_transfer_base,
        exclude_prefixes=("bundles/", "remote_pull/"),
    ),
    "client_logs": AreaDef("client_logs", _client_logs_base),
}


def get_area(name: str) -> AreaDef:
    area = AREAS.get(str(name or ""))
    if area is None:
        raise StorageError(f"Unregistered storage area: {name}")
    return area


def backup_exclude_prefixes_of(area: str) -> tuple[str, ...]:
    spec = get_area(area)
    bp = getattr(spec, "backup_exclude_prefixes", None)
    if bp is not None:
        return bp
    return getattr(spec, "exclude_prefixes", ())


def safe_relpath(relpath: str) -> str:
    s = str(relpath or "").replace("\\", "/").strip()
    if not s or s.startswith("/") or PureWindowsPath(s).is_absolute():
        raise StorageError(f"Invalid object path: {relpath!r}")
    norm = posixpath.normpath(s)
    if norm.startswith("..") or "/../" in f"/{norm}/" or norm in (".", ".."):
        raise StorageError(f"Invalid object path: {relpath!r}")
    return norm


def local_path(area: str, relpath: str) -> Path:
    return get_area(area).base_dir() / Path(*safe_relpath(relpath).split("/"))


def is_transient_relpath(relpath: str) -> bool:
    name = str(relpath or "").rsplit("/", 1)[-1].lower()
    return (
        not name
        or name.endswith((".part", ".ccpart", ".tmp", ".copying"))
        or ".tmp-" in name
    )

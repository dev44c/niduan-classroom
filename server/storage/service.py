"""Local-only StorageService facade for Community Edition."""
from __future__ import annotations

import asyncio
import os
import shutil
import threading
from pathlib import Path
from typing import Optional

from . import areas
from .backend import LocalBackend, ObjectNotFound


class StorageService:
    """Community Edition local-disk storage facade."""

    def __init__(self) -> None:
        self.local = LocalBackend()
        self._local = self.local

    @property
    def mode(self) -> str:
        return "local"

    @property
    def read_preference(self) -> str:
        return "local"

    @property
    def serve_strategy(self) -> str:
        return "cache_local"

    def reconfigure(self, cfg=None) -> None:
        pass

    def webdav(self):
        return None

    def health_snapshot(self) -> dict:
        return {"mode": "local", "ok": True}

    def save_bytes_sync(self, area: str, relpath: str, data: bytes) -> None:
        rel = areas.safe_relpath(relpath)
        self.local.put_bytes(area, rel, data)

    def register_existing_sync(
        self,
        area: str,
        relpath: str,
        *,
        size: int | None = None,
        sha256: str = "",
    ) -> None:
        areas.safe_relpath(relpath)

    def commit_file_sync(
        self,
        area: str,
        relpath: str,
        src: Path,
        *,
        size: int | None = None,
        sha256: str = "",
    ) -> None:
        rel = areas.safe_relpath(relpath)
        dest = self.local.path_of(area, rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if Path(src).resolve() != dest.resolve():
            try:
                os.replace(src, dest)
            except OSError:
                shutil.copy2(src, dest)
                try:
                    Path(src).unlink(missing_ok=True)
                except OSError:
                    pass

    def exists_sync(self, area: str, relpath: str) -> bool:
        rel = areas.safe_relpath(relpath)
        return self.local.stat(area, rel) is not None

    def delete_sync(self, area: str, relpath: str) -> None:
        rel = areas.safe_relpath(relpath)
        self.local.delete(area, rel)

    def delete_prefix_sync(self, area: str, prefix: str) -> None:
        self.local.delete_prefix(area, prefix)

    def local_path_if_present_sync(self, area: str, relpath: str) -> Optional[Path]:
        rel = areas.safe_relpath(relpath)
        p = self.local.path_of(area, rel)
        return p if p.is_file() else None

    def find_relpath_sync(self, area: str, prefix: str) -> Optional[str]:
        norm = areas.safe_relpath(prefix.rstrip("/"))
        base = areas.get_area(area).base_dir()
        if not base.is_dir():
            return None
        cand_dir = base / Path(*norm.split("/"))
        if cand_dir.is_file():
            return norm
        parent = cand_dir.parent
        if parent.is_dir():
            for p in sorted(parent.glob(cand_dir.name + "*")):
                if p.is_file():
                    return p.relative_to(base).as_posix()
        return None

    async def save_bytes(self, area: str, relpath: str, data: bytes) -> None:
        await asyncio.to_thread(self.save_bytes_sync, area, relpath, data)

    async def delete(self, area: str, relpath: str) -> None:
        await asyncio.to_thread(self.delete_sync, area, relpath)

    async def delete_prefix(self, area: str, prefix: str) -> None:
        await asyncio.to_thread(self.delete_prefix_sync, area, prefix)

    async def find_relpath(self, area: str, prefix: str) -> Optional[str]:
        return await asyncio.to_thread(self.find_relpath_sync, area, prefix)

    async def exists(self, area: str, relpath: str) -> bool:
        return await asyncio.to_thread(self.exists_sync, area, relpath)

    async def ensure_local(self, area: str, relpath: str) -> Path:
        p = await asyncio.to_thread(self.local_path_if_present_sync, area, relpath)
        if p is None:
            raise ObjectNotFound(f"{area}/{relpath}")
        return p

    async def prefetch_verified(self, area: str, relpath: str) -> Path:
        return await self.ensure_local(area, relpath)

    async def resolve_direct_link(self, area: str, relpath: str) -> Optional[str]:
        return None

    async def read_bytes(self, area: str, relpath: str) -> bytes:
        rel = areas.safe_relpath(relpath)
        return await asyncio.to_thread(self.local.read_bytes, area, rel)


_lock = threading.Lock()
_instance: Optional[StorageService] = None


def get_storage() -> StorageService:
    global _instance
    if _instance is None:
        with _lock:
            if _instance is None:
                _instance = StorageService()
    return _instance


def reset_storage_for_tests() -> None:
    global _instance
    with _lock:
        _instance = None

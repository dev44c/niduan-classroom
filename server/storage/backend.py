"""Local filesystem backend for Community Edition."""
from __future__ import annotations

import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path


class StorageError(Exception):
    """Base storage error."""


class ObjectNotFound(StorageError):
    pass


class StorageUnavailable(StorageError):
    pass


class VerifyFailed(StorageError):
    pass


@dataclass(frozen=True)
class StatResult:
    size: int
    etag: str = ""
    mtime: float = 0.0


class LocalBackend:
    """Synchronous local file backend."""

    def path_of(self, area: str, relpath: str) -> Path:
        from . import areas

        return areas.local_path(area, relpath)

    def put_bytes(self, area: str, relpath: str, data: bytes) -> None:
        dest = self.path_of(area, relpath)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + f".tmp-{uuid.uuid4().hex[:8]}")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)

    def read_bytes(self, area: str, relpath: str) -> bytes:
        p = self.path_of(area, relpath)
        try:
            return p.read_bytes()
        except FileNotFoundError:
            raise ObjectNotFound(f"{area}/{relpath}")

    def stat(self, area: str, relpath: str) -> StatResult | None:
        p = self.path_of(area, relpath)
        try:
            st = p.stat()
        except OSError:
            return None
        return StatResult(size=int(st.st_size), mtime=float(st.st_mtime))

    def delete(self, area: str, relpath: str) -> None:
        self.path_of(area, relpath).unlink(missing_ok=True)

    def delete_prefix(self, area: str, prefix: str) -> None:
        from . import areas

        base = areas.get_area(area).base_dir()
        root = base / Path(*areas.safe_relpath(prefix.rstrip("/")).split("/"))
        if root.is_dir():
            shutil.rmtree(root, ignore_errors=True)
            return
        parent = root.parent
        if parent.is_dir():
            for p in parent.glob(root.name + "*"):
                if p.is_file():
                    p.unlink(missing_ok=True)

    def list_files(self, area: str) -> list[str]:
        from . import areas

        base = areas.get_area(area).base_dir()
        if not base.is_dir():
            return []
        out: list[str] = []
        for p in base.rglob("*"):
            if p.is_file():
                out.append(p.relative_to(base).as_posix())
        return sorted(out)

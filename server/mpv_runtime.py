"""mpv 播放器运行时托管（屏幕广播播放器用）。

mpv 二进制随服务端包发布到安装目录 ``tools/mpv/mpv-<version>.zip``。服务端
**就地查找并直接分发**（不复制、不重复占用磁盘），客户端按需下载、按 hash 缓存。

查找优先级（命中即用）：
1. ``{data_dir}/mpv_runtime/``  —— 运维可选覆盖位（手动放新版优先生效）
2. 安装目录 ``tools/mpv/``       —— 随服务端包发布的默认位置
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Optional

from .config import ensure_data_dir

_logger = logging.getLogger(__name__)
_hash_cache: dict[tuple, str] = {}  # (path, mtime, size) -> sha256


def _data_runtime_dir() -> Path:
    """运维覆盖位：{data_dir}/mpv_runtime/（只读查找，不创建）。"""
    return ensure_data_dir() / "mpv_runtime"


def _install_runtime_dir() -> Path:
    """随包发布位：安装目录 tools/mpv/。

    server/mpv_runtime.py -> parent(server/) -> parent(包根) / tools / mpv。
    开发与打包后布局一致，均指向 tools/mpv。
    """
    return Path(__file__).resolve().parent.parent / "tools" / "mpv"


def _candidate_runtime_dirs() -> list[Path]:
    """按优先级返回查找目录：data_dir 覆盖位 > 安装目录 tools/mpv。"""
    return [_data_runtime_dir(), _install_runtime_dir()]


def _newest_zip_in(d: Path) -> Optional[Path]:
    if not d.is_dir():
        return None
    zips = sorted(d.glob("mpv-*.zip"))
    return zips[-1] if zips else None


def _newest_zip() -> Optional[Path]:
    """在候选目录中按优先级找到 mpv-*.zip，命中即返回（不复制）。"""
    for d in _candidate_runtime_dirs():
        zf = _newest_zip_in(d)
        if zf:
            return zf
    return None


def _sha256_of(path: Path) -> str:
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key in _hash_cache:
        return _hash_cache[key]
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for blk in iter(lambda: fp.read(1024 * 1024), b""):
            h.update(blk)
    digest = h.hexdigest()
    _hash_cache[key] = digest
    return digest


def get_player_runtime() -> Optional[dict]:
    """返回 {hash, version, size, filename} 或 None（无 runtime）。hash 取 sha256 前 16 位。"""
    zf = _newest_zip()
    if not zf:
        return None
    digest = _sha256_of(zf)
    version = zf.stem[len("mpv-"):] if zf.stem.startswith("mpv-") else zf.stem
    return {
        "hash": digest[:16],
        "sha256": digest,
        "version": version,
        "size": zf.stat().st_size,
        "filename": zf.name,
    }


def get_runtime_zip_path() -> Optional[Path]:
    return _newest_zip()

"""客户端版本管理 —— 从已安装 manifest 读取版本号。

manifest 主文件位于客户端安装目录 (installed_manifest.json)，
同时在 ProgramData\\NetGuard 保留副本以兼容旧版。
读取时优先安装目录，写入时双写两处。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Dict, Optional

logger = logging.getLogger(__name__)

_INSTALL_DIR = Path(__file__).resolve().parent.parent
_PRIMARY_MANIFEST_PATH = _INSTALL_DIR / "installed_manifest.json"

_STATE_DIR = Path(os.getenv("PROGRAMDATA", "C:/ProgramData")) / "NetGuard"
_LEGACY_MANIFEST_PATH = _STATE_DIR / "installed_manifest.json"

# 向后兼容：旧代码可能 import CLIENT_VERSION
CLIENT_VERSION: str = "0.0.0"

# 缓存
_cached_manifest: Optional[dict] = None


def _compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _scan_current_files(base_dir: Path) -> Dict[str, str]:
    files: Dict[str, str] = {}
    scan_targets = [
        base_dir / "client",
        base_dir / "netguard",
        base_dir / "main_new.py",
        base_dir / "community_wire.py",
        base_dir / "frame_codec.py",
        base_dir / "guardian_task.py",
        base_dir / "requirements.txt",
        base_dir / "runtime_ref.json",
        base_dir / "tools",
        base_dir / "runtime",   # 私有 Python 运行时，纳入清单以支持自愈恢复
    ]
    for target in scan_targets:
        if not target.exists():
            continue
        if target.is_file():
            rel = target.relative_to(base_dir).as_posix()
            try:
                files[rel] = _compute_file_sha256(target)
            except OSError:
                pass
        elif target.is_dir():
            for fp in sorted(target.rglob("*")):
                if not fp.is_file() or "__pycache__" in fp.parts:
                    continue
                rel = fp.relative_to(base_dir).as_posix()
                try:
                    files[rel] = _compute_file_sha256(fp)
                except OSError:
                    pass
    return files


def get_installed_manifest() -> dict:
    global _cached_manifest
    if _cached_manifest is not None:
        return _cached_manifest

    # 优先读安装目录（与程序文件同步，UWF 还原后版本号跟着还原）
    for path in (_PRIMARY_MANIFEST_PATH, _LEGACY_MANIFEST_PATH):
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    _cached_manifest = json.load(f)
                return _cached_manifest
            except Exception as exc:
                logger.warning("Failed to load manifest from %s: %s", path, exc)

    from .config import BASE_DIR
    from datetime import datetime

    manifest = {
        "version": "0.0.0",
        "files": _scan_current_files(BASE_DIR),
        "installed_at": datetime.now().isoformat(timespec="seconds"),
    }
    save_installed_manifest(manifest)
    return manifest


def get_installed_version() -> str:
    manifest = get_installed_manifest()
    return manifest.get("version", "0.0.0")


def get_installed_file_hashes() -> Dict[str, str]:
    manifest = get_installed_manifest()
    return dict(manifest.get("files", {}))


def save_installed_manifest(manifest: dict) -> None:
    global _cached_manifest
    _cached_manifest = manifest
    payload = json.dumps(manifest, indent=2, ensure_ascii=False)

    # 双写：安装目录（主）+ ProgramData（兼容旧版）
    for path, label in [
        (_PRIMARY_MANIFEST_PATH, "install dir"),
        (_LEGACY_MANIFEST_PATH, "ProgramData"),
    ]:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(payload)
        except Exception as exc:
            logger.error("Failed to save manifest to %s (%s): %s", path, label, exc)


def invalidate_cache() -> None:
    global _cached_manifest, CLIENT_VERSION
    _cached_manifest = None
    CLIENT_VERSION = get_installed_version()


try:
    CLIENT_VERSION = get_installed_version()
except Exception:
    CLIENT_VERSION = "0.0.0"

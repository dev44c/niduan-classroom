"""服务端日志初始化（分 router 文件、带滚转）。

日志目录：{data_dir}/logs/
    ├── server-all.log         聚合（INFO+，10MB × 5）
    ├── server-errors.log      错误（ERROR+，5MB × 5）
    ├── uvicorn-access.log     HTTP 访问日志（5MB × 3）
    └── routers/
        ├── auth.log
        ├── devices.log
        ├── netguard.log
        ├── ...

使用方式：
    from server.logging_setup import setup_server_logging
    setup_server_logging()  # 在 server.app 模块级或 lifespan 最早处调用
"""
from __future__ import annotations

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterable, List, Optional

from .config import get_data_dir

_FORMATTER = logging.Formatter(
    fmt="%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

# 服务端路由 logger 名册（与 server/routers/*.py 保持一致；每个 router 一个文件）
ROUTER_LOGGERS: List[str] = [
    "server.routers.announce",
    "server.routers.audit",
    "server.routers.auth",
    "server.routers.backup",
    "server.routers.bookmarks",
    "server.routers.broadcast_input",
    "server.routers.class_session",
    "server.routers.classroom",
    "server.routers.clientlogs",
    "server.routers.devices",
    "server.routers.files",
    "server.routers.groups",
    "server.routers.message",
    "server.routers.netguard",
    "server.routers.notifications",
    "server.routers.remotedesktop",
    "server.routers.rollcall",
    "server.routers.screenbroadcast",
    "server.routers.screenbroadcast_runtime",
    "server.routers.screenbroadcast_webrtc",
    "server.routers.student_auth",
    "server.routers.students",
    "server.routers.sync_providers",
    "server.routers.sysctl",
    "server.routers.system",
    "server.routers.user_prefs",
    "server.routers.whiteboard",
    "server.routers.whiteboard_rooms",
]

# 非 router 但重要的子系统 logger
CORE_LOGGERS: List[str] = [
    "server.app",
    "server.auth",
    "server.config",
    "server.db",
    "server.license_guard",
    "server.websocket",
    "server.websocket.hub",
    "server.websocket.sync_registry",
]

_configured: bool = False
_configured_short_names: set[str] = set()


def _log_dir() -> Path:
    return get_data_dir() / "logs"


def _router_log_dir() -> Path:
    return _log_dir() / "routers"


def _short_name(logger_name: str) -> str:
    """server.routers.foo → foo; server.foo → foo_core"""
    if logger_name.startswith("server.routers."):
        return logger_name[len("server.routers."):].replace(".", "-") or "root"
    if logger_name.startswith("server."):
        return logger_name[len("server."):].replace(".", "-") or "root"
    return logger_name.replace(".", "-") or "root"


def _attach_rotating_file(
    logger_name: str, target_dir: Path, max_bytes: int, backup_count: int, level: int = logging.INFO
) -> None:
    short = _short_name(logger_name)
    key = f"{target_dir}:{short}"
    if key in _configured_short_names:
        return
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(
            str(target_dir / f"{short}.log"),
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        fh.setFormatter(_FORMATTER)
        fh.setLevel(level)
        logging.getLogger(logger_name).addHandler(fh)
        _configured_short_names.add(key)
    except Exception:
        pass


def setup_server_logging(extra_routers: Optional[Iterable[str]] = None) -> None:
    """入口：配置聚合 handler + 分 router 文件。幂等。"""
    global _configured
    if _configured:
        return

    log_dir = _log_dir()
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

    root = logging.getLogger()
    if root.level > logging.INFO or root.level == logging.NOTSET:
        root.setLevel(logging.INFO)

    # 1. 聚合 server-all.log (INFO+)
    try:
        fh = RotatingFileHandler(
            str(log_dir / "server-all.log"),
            maxBytes=10 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        fh.setFormatter(_FORMATTER)
        fh.setLevel(logging.INFO)
        fh._classroom_aggregate = True  # 标记避免重复挂载
        if not any(getattr(h, "_classroom_aggregate", False) for h in root.handlers):
            root.addHandler(fh)
    except Exception:
        pass

    # 2. 错误日志 server-errors.log (ERROR+)
    try:
        eh = RotatingFileHandler(
            str(log_dir / "server-errors.log"),
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        eh.setFormatter(_FORMATTER)
        eh.setLevel(logging.ERROR)
        eh._classroom_errors = True
        if not any(getattr(h, "_classroom_errors", False) for h in root.handlers):
            root.addHandler(eh)
    except Exception:
        pass

    # 3. 每个 router / 核心 logger 独立文件
    router_dir = _router_log_dir()
    names = list(ROUTER_LOGGERS)
    if extra_routers:
        for n in extra_routers:
            if n and n not in names:
                names.append(n)
    for n in names:
        _attach_rotating_file(n, router_dir, max_bytes=5 * 1024 * 1024, backup_count=3)
    for n in CORE_LOGGERS:
        _attach_rotating_file(n, router_dir, max_bytes=5 * 1024 * 1024, backup_count=3)

    # 4. Uvicorn access 日志单独落盘，避免刷屏
    try:
        access_log = logging.getLogger("uvicorn.access")
        ah = RotatingFileHandler(
            str(log_dir / "uvicorn-access.log"),
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        ah.setFormatter(_FORMATTER)
        ah.setLevel(logging.INFO)
        ah._classroom_access = True
        if not any(getattr(h, "_classroom_access", False) for h in access_log.handlers):
            access_log.addHandler(ah)
    except Exception:
        pass

    _configured = True

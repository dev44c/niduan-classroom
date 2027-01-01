"""启动期维护小工具(纯函数,便于单测)。

目前只含 __pycache__ 版本门控:平时 Python 自带 mtime 失效已能在 .py 变更后重编译,
每次开机全删 __pycache__ 纯属浪费(~1s 冷编译);真正需要清理的只有"更新替换了 .py、
可能残留陈旧 .pyc"这一种情况——用已安装版本号的变化来判定。
"""
from __future__ import annotations

import logging
from pathlib import Path

_logger = logging.getLogger("client.startup")


def should_wipe_pycache(current_version: str, state_file: Path) -> bool:
    """版本相对上次记录发生变化(或无记录/版本未知)→ True(应清理一次)。"""
    try:
        prev = state_file.read_text(encoding="utf-8").strip() if state_file.exists() else ""
    except Exception as exc:
        _logger.debug("read pycache wipe state failed: %s", exc)
        prev = ""
    if current_version and current_version == prev:
        return False
    return True


def record_pycache_wipe(current_version: str, state_file: Path) -> None:
    """记录本次已按该版本清理过。失败静默(不阻断启动)。"""
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(current_version or "", encoding="utf-8")
    except Exception as exc:
        _logger.debug("write pycache wipe state failed: %s", exc)

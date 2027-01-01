"""请求 watchdog (LocalSystem) 代发 Ctrl+Alt+Del (SAS)。

普通输入注入 (SendInput / Interception) 无法触发 Ctrl+Alt+Del —— 这是
Windows 的安全保留组合键，只有 SYSTEM 级进程调用 sas.dll 的 SendSAS 才能产生。
客户端主进程在此写一个标志文件，由 watchdog 服务 (LocalSystem) 轮询执行。

与 watchdog.py 约定同一路径：{PROGRAMDATA}/ClassroomControl/client/send_sas_request
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_LOG_DIR = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "ClassroomControl" / "client"
_SAS_REQUEST_FLAG = _LOG_DIR / "send_sas_request"
_SAS_DONE_FLAG = _LOG_DIR / "send_sas_done"


def _try_direct_sas() -> bool:
    """尝试本进程直接调用 SendSAS（主进程若以 SYSTEM 运行且策略允许则可成功）。"""
    try:
        import ctypes
        sas = ctypes.windll.LoadLibrary("sas.dll")
        sas.SendSAS(False)
        logger.info("直接 SendSAS 成功 (Ctrl+Alt+Del)")
        return True
    except Exception as exc:
        logger.debug("直接 SendSAS 失败（改由 watchdog 兜底）: %s", exc)
        return False


def request_sas() -> bool:
    """请求发送 SAS (Ctrl+Alt+Del)。

    双保险：① 本进程直接尝试 SendSAS；② 写标志文件交给 watchdog(LocalSystem) 兜底。
    约 1~2 秒内生效；若 watchdog 未运行且本进程无权限/策略未启用，则不会生效。
    """
    direct = _try_direct_sas()
    try:
        _LOG_DIR.mkdir(parents=True, exist_ok=True)
        _SAS_REQUEST_FLAG.write_text(
            json.dumps({"ts": time.time()}), encoding="utf-8"
        )
        logger.info("已请求 SAS (Ctrl+Alt+Del)%s", "（本进程已直接发出）" if direct else "，等待 watchdog 执行")
        return True
    except Exception as exc:
        logger.warning("request_sas 写标志失败: %s", exc)
        return direct

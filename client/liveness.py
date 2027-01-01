"""进程级活性心跳 — 供 watchdog 在进程外检测「进程活着但整体冻死」。

背景(2026-07-14 事故):客户端可能因跨线程 Tk/GIL 死锁等原因整个进程冻结——
所有 Python 线程停摆(含 main_new 的 GUI 假死哨兵自身),watchdog 按"进程存活"
判断不会拉起,设备在服务端持续离线直到人工重启。

方案:本模块起一个纯 stdlib 的 daemon 线程,每 HEARTBEAT_INTERVAL_S 秒把
{"pid", "ts"} 原子写入日志目录下的心跳文件。进程冻结 = 心跳文件 mtime 停滞,
watchdog 侧 LivenessMonitor(watchdog.py)双确认后先转储 minidump 取证再强杀,
由既有 respawn 逻辑重启。心跳线程也是 Python 线程,GIL 被扣死时它同样停摆——
这正是检测原理,不是缺陷。
"""
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Optional

_logger = logging.getLogger(__name__)

HEARTBEAT_FILENAME = "client_alive.hb"
HEARTBEAT_INTERVAL_S = 15.0


def default_heartbeat_path() -> Path:
    """心跳文件与客户端日志同目录({PROGRAMDATA}/ClassroomControl/client/)。"""
    from client.logging_setup import LOG_DIR
    return LOG_DIR / HEARTBEAT_FILENAME


# 最近一次写失败的原因(repr),供心跳线程的节流告警引用——write_heartbeat 自身
# 吞异常返回 False(best-effort 契约),没有这个旁路,日志只会有路径没有原因,
# 磁盘满/ACL 变更/杀软锁文件无从区分。
last_write_error: str = ""


def write_heartbeat(path: Path, pid: int, ts: Optional[float] = None) -> bool:
    """原子写一次心跳(tmp + os.replace)。best-effort:失败返回 False,绝不抛。

    tmp 文件名必须含写者 pid:固定名会被并发写者互踩(注销中残留的 user 客户端与
    新起的 headless 客户端可能同时写同一心跳路径,replace 竞态互删对方的 tmp)。
    """
    global last_write_error
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"pid": int(pid), "ts": float(ts if ts is not None else time.time())})
        tmp = path.with_name(f"{path.name}.{int(pid)}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp, path)
        return True
    except Exception as exc:
        last_write_error = repr(exc)
        return False


def start_liveness_heartbeat(path: Optional[Path] = None) -> Optional[threading.Thread]:
    """启动心跳 daemon 线程并立即写第一拍。失败只记日志,不影响客户端启动。"""
    try:
        hb_path = Path(path) if path is not None else default_heartbeat_path()
        pid = os.getpid()
        write_heartbeat(hb_path, pid)

        def _loop():
            fail_streak = 0
            while True:
                time.sleep(HEARTBEAT_INTERVAL_S)
                if write_heartbeat(hb_path, pid):
                    fail_streak = 0
                elif fail_streak < 3:
                    # 连续失败只告警前几次,避免磁盘满时刷屏。持续写失败在 watchdog
                    # 眼里与真冻结无法区分(会被转储+重启),所以必须带上原因方便定位。
                    fail_streak += 1
                    _logger.error("liveness heartbeat write failed (%s): %s",
                                  hb_path, last_write_error or "unknown")

        t = threading.Thread(target=_loop, name="liveness-heartbeat", daemon=True)
        t.start()
        _logger.info("liveness heartbeat started: %s (interval=%.0fs)", hb_path, HEARTBEAT_INTERVAL_S)
        return t
    except Exception as exc:
        _logger.warning("liveness heartbeat start failed: %s", exc)
        return None

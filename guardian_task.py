# Standalone 3rd-leg guardian for the classroom client.
# Launched by a SYSTEM scheduled task (every 1 min + at logon) and an
# HKLM Run key. Pure stdlib only: it must NOT import heavy client modules
# so it stays cheap enough to fire once a minute. It only ensures the watchdog service
# exists and is running; the service itself keeps main_new.py alive.
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
WATCHDOG_SCRIPT = BASE_DIR / "watchdog.py"
SERVICE_NAME = "ClassroomControlClient"

# Keep these two in sync with watchdog.py.
LOG_DIR = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "ClassroomControl" / "client"
PAUSE_FLAG = LOG_DIR / "watchdog_paused"
PAUSE_MAX_SEC = 300

_CREATE_NO_WINDOW = 0x08000000


def _python_exe() -> str:
    cand = BASE_DIR / "runtime" / "python.exe"
    if cand.exists():
        return str(cand)
    return sys.executable


def _run(argv: list) -> subprocess.CompletedProcess:
    return subprocess.run(
        argv, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=60, creationflags=_CREATE_NO_WINDOW,
    )


def _is_paused() -> bool:
    # Honor the updater's pause flag so the guardian never fights an update.
    try:
        if not PAUSE_FLAG.exists():
            return False
        return (time.time() - PAUSE_FLAG.stat().st_mtime) <= PAUSE_MAX_SEC
    except Exception:
        return False


def _service_state() -> str:
    # Returns: "missing" / "running" / "stopped" / "unknown".
    try:
        res = _run(["sc", "query", SERVICE_NAME])
    except Exception:
        return "unknown"
    if res.returncode == 1060:  # ERROR_SERVICE_DOES_NOT_EXIST
        return "missing"
    out = (res.stdout or "").upper()
    if "RUNNING" in out:
        return "running"
    if "STOPPED" in out or "STOP_PENDING" in out:
        return "stopped"
    return "unknown"


def ensure() -> str:
    if _is_paused():
        return "paused"
    state = _service_state()
    if state == "missing":
        try:
            _run([_python_exe(), str(WATCHDOG_SCRIPT), "--install"])
        except Exception:
            return "reinstall_failed"
        return "reinstalled"
    if state == "stopped":
        try:
            _run(["sc", "start", SERVICE_NAME])
        except Exception:
            return "start_failed"
        return "started"
    return state


if __name__ == "__main__":
    print(ensure())

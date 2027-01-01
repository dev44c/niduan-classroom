"""Entry point: python <BASE_DIR>/client/secure_agent/__main__.py [--log-dir <dir>]

Defensive boot logging: the agent is spawned by the watchdog with no stdout
(CREATE_NO_WINDOW, cross-session), so a crash BEFORE logging is configured
(import error, bad cwd, etc.) would be invisible. We therefore write a boot
marker + any startup traceback to a fallback file the moment the process runs,
so failures are diagnosable from the log dir even if `_log.setup` never ran.
"""
from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path


def _fallback_log(msg: str) -> None:
    """Best-effort early boot/crash record, written before normal logging exists."""
    try:
        d = (Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
             / "ClassroomControl" / "client" / "modules")
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "secure_agent_boot.log", "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass


def main() -> None:
    import argparse
    import signal
    import threading

    from client.secure_agent import _log, agent

    parser = argparse.ArgumentParser()
    parser.add_argument("--log-dir", default=None)
    args = parser.parse_args()

    _log.setup(args.log_dir)
    stop_event = threading.Event()

    def _stop(*_a):
        stop_event.set()

    try:
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
    except Exception:
        pass

    agent.run(stop_event)


if __name__ == "__main__":
    # Launched by script path (python <...>\client\secure_agent\__main__.py):
    # BASE_DIR (install root, parent of the `client` package) is NOT on sys.path.
    # Add it so `from client.secure_agent import ...` inside main() resolves.
    # Embedded/bundled Python does not add cwd to path, so `-m` is unreliable —
    # we launch by path. __file__ = BASE_DIR/client/secure_agent/__main__.py
    # → three dirnames up = BASE_DIR.
    _base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if _base not in sys.path:
        sys.path.insert(0, _base)
    _fallback_log(
        f"[boot] secure_agent starting pid={os.getpid()} base={_base} "
        f"exe={sys.executable} cwd={os.getcwd()}"
    )
    try:
        main()
        _fallback_log(f"[boot] secure_agent exited normally pid={os.getpid()}")
    except Exception:
        _fallback_log("[boot] secure_agent CRASHED:\n" + traceback.format_exc())
        raise

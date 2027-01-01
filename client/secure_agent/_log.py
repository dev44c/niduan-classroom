"""Standalone logging for the agent process (no dependency on client.*)."""
from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path


def setup(log_dir: str | None = None) -> None:
    base = Path(log_dir or (os.environ.get("PROGRAMDATA", r"C:\ProgramData")
                            + r"\ClassroomControl\client\modules"))
    base.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        base / "secure_agent.log", maxBytes=5 * 1024 * 1024, backupCount=3,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("secure_agent")
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    root.propagate = False

import json
import os
import time
from pathlib import Path
from .paths import control_dir


def read_state(root: Path) -> dict:
    try:
        return json.loads((control_dir(root) / 'status.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def write_state(root: Path, state: dict) -> None:
    folder = control_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    state = dict(state, updated_at=time.time())
    temp = folder / f'status.{os.getpid()}.tmp'
    temp.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
    os.replace(temp, folder / 'status.json')

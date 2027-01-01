"""服务端版本号解析。

优先级:
1. `<project_root>/server-release.json` 中的 `version` 字段
2. `<project_root>/packaging/windows/server-version.txt`
3. 回退 `client.version.CLIENT_VERSION` (非空且不为 `"0.0.0"`)
4. 最终兜底 `"0.0.0"`
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def get_server_version(project_root: Optional[Path] = None) -> str:
    """获取当前服务端版本号字符串。"""
    root = Path(project_root) if project_root is not None else _PROJECT_ROOT

    # 1. server-release.json -> version
    release_json = root / "server-release.json"
    if release_json.is_file():
        try:
            data = json.loads(release_json.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                ver = data.get("version")
                if isinstance(ver, str) and ver.strip():
                    return ver.strip()
        except Exception:
            pass

    # 2. packaging/windows/server-version.txt
    version_txt = root / "packaging" / "windows" / "server-version.txt"
    if version_txt.is_file():
        try:
            text = version_txt.read_text(encoding="utf-8").strip()
            if text:
                return text
        except Exception:
            pass

    # 3. 回退 client.version.CLIENT_VERSION
    try:
        from client.version import CLIENT_VERSION

        ver = str(CLIENT_VERSION or "").strip()
        if ver and ver != "0.0.0":
            return ver
    except Exception:
        pass

    return "0.0.0"

"""文件下发/作业回收的公共工具（不依赖 FastAPI，便于单元测试）。"""
from __future__ import annotations

import re
from pathlib import Path

_FILE_ID_RE = re.compile(r"^[a-f0-9]{32}$")


def sanitize_filename(name: str, *, fallback: str = "file") -> str:
    raw = str(name or "").strip().replace("\x00", "")
    base = Path(raw).name  # drop any path part
    base = base.strip().replace("\x00", "")
    base = base.replace("/", "_").replace("\\", "_")
    # Windows 不允许的字符
    base = re.sub(r'[<>:"|?*]', "_", base)
    base = re.sub(r"\s+", " ", base).strip()
    if base in ("", ".", ".."):
        base = fallback
    # 控制长度，避免异常
    if len(base) > 180:
        stem = Path(base).stem[:160]
        suffix = Path(base).suffix[:20]
        base = f"{stem}{suffix}" if suffix else stem
    return base or fallback


def sanitize_collection(name: str) -> str:
    raw = str(name or "").strip().replace("\x00", "")
    if not raw:
        raise ValueError("collection 不能为空")
    # 替换路径分隔符等危险字符
    value = raw.replace("/", "_").replace("\\", "_").replace("..", "_")
    value = value.replace(":", "_")
    value = re.sub(r"\s+", " ", value).strip()
    # 仅保留常见安全字符；其它字符替换为下划线（允许中文作为目录名）
    value = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff._ -]", "_", value)
    value = re.sub(r"_+", "_", value).strip("._- ")
    if not value:
        value = "collection"
    if len(value) > 64:
        value = value[:64].rstrip("._- ")
    if value in ("", ".", ".."):
        value = "collection"
    return value


def validate_file_id(file_id: str) -> str:
    value = str(file_id or "").strip().lower()
    if not _FILE_ID_RE.fullmatch(value):
        raise ValueError("file_id 不合法")
    return value



def rel_under(base: Path, p: Path) -> "str | None":
    """p 相对 base 的 POSIX rel。

    文本前缀不匹配时(junction/符号链接/8.3 短名导致 resolve 前后前缀不同)
    双方 resolve 后再试;仍不匹配返回 None(树外路径,调用方走本地兜底)。
    """
    try:
        return Path(p).relative_to(Path(base)).as_posix()
    except (ValueError, OSError):
        pass
    try:
        return Path(p).resolve().relative_to(Path(base).resolve()).as_posix()
    except (ValueError, OSError):
        return None

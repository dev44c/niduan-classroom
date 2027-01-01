"""活跃登录用户的 profile 目录解析。

客户端可能由 watchdog 通过 CreateProcessAsUserW(SYSTEM token) 在用户会话中拉起。
当 WTSQueryUserToken + CreateEnvironmentBlock 因任何原因失败时,子进程会继承
SYSTEM 环境,Path.home() / os.path.expanduser('~') 会指向
C:\\Windows\\System32\\config\\systemprofile,导致下发到桌面的文件落到 SYSTEM 账户。

本模块直接通过 WTSGetActiveConsoleSessionId + WTSQueryUserToken +
GetUserProfileDirectoryW 拿到当前登录用户的 profile,绕过环境变量。
"""
from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Optional

logger = logging.getLogger("client.user_paths")


def _query_active_user_profile() -> Optional[Path]:
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None

    try:
        kernel32 = ctypes.windll.kernel32
        wtsapi32 = ctypes.windll.wtsapi32
        userenv = ctypes.windll.userenv
    except Exception:
        return None

    try:
        session_id = kernel32.WTSGetActiveConsoleSessionId()
    except Exception:
        return None
    # 0xFFFFFFFF = 无活跃会话; 0 = Session 0(服务会话,无桌面用户)
    if session_id in (0, 0xFFFFFFFF):
        return None

    user_token = wintypes.HANDLE(0)
    try:
        if not wtsapi32.WTSQueryUserToken(wintypes.DWORD(session_id), ctypes.byref(user_token)):
            # 通常因为当前进程不是 SYSTEM 而被拒绝;此时 Path.home() 已经正确
            return None
    except Exception:
        return None

    try:
        userenv.GetUserProfileDirectoryW.argtypes = [
            wintypes.HANDLE,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        userenv.GetUserProfileDirectoryW.restype = wintypes.BOOL

        size = wintypes.DWORD(260)
        buf = ctypes.create_unicode_buffer(size.value)
        if not userenv.GetUserProfileDirectoryW(user_token, buf, ctypes.byref(size)):
            # 缓冲不够 → size 已被回填为所需长度,扩展再试一次
            buf = ctypes.create_unicode_buffer(size.value)
            if not userenv.GetUserProfileDirectoryW(user_token, buf, ctypes.byref(size)):
                return None
        profile = (buf.value or "").strip()
        if not profile:
            return None
        return Path(profile)
    except Exception:
        return None
    finally:
        try:
            kernel32.CloseHandle(user_token)
        except Exception:
            pass


@lru_cache(maxsize=1)
def _cached_active_user_profile() -> Optional[Path]:
    p = _query_active_user_profile()
    if p:
        logger.info("解析活跃用户 profile: %s", p)
    return p


def get_user_profile_dir() -> Path:
    """返回当前登录桌面用户的 profile 目录。

    优先通过 WTSQueryUserToken 拿活跃 console session 的用户 profile;
    若失败(已是用户身份运行 / 无人登录 / 非 Windows),回退到 Path.home()。

    结果按进程缓存:活跃用户在客户端进程生命周期内一般不变,而切换用户会
    触发 watchdog 重启 main 进程,缓存自然失效。
    """
    cached = _cached_active_user_profile()
    if cached:
        return cached
    return Path.home()


def get_user_special_dir(name: str) -> Path:
    """获取登录用户的常见子目录(Desktop / Documents / Downloads ...)。"""
    return get_user_profile_dir() / name


PORTABLE_PREFIX_MAP: dict[str, str] = {
    "~desktop": "Desktop",
    "~documents": "Documents",
    "~downloads": "Downloads",
    "~downloads_system": "Downloads",
    "~music": "Music",
    "~pictures": "Pictures",
    "~videos": "Videos",
    "~home": "",
    "~user": "",
}

_SPECIAL_DIR_TO_PREFIX: dict[str, str] = {
    "desktop": "~desktop",
    "documents": "~documents",
    "downloads": "~downloads",
    "music": "~music",
    "pictures": "~pictures",
    "videos": "~videos",
}


def expand_portable_path(raw: str, *, profile_dir: Optional[Path] = None) -> str:
    """将可移植逻辑路径（如 ``~desktop/课件/a.pdf``、``~home/foo``）展开为当前登录用户的实际路径。

    普通绝对路径原样返回；若可移植路径尾部包含 ``..`` 越界段则抛出 ``ValueError``。
    """
    text = str(raw or "").strip()
    if not text or not text.startswith("~"):
        return text

    norm = text.replace("\\", "/")
    if "/" in norm:
        head, tail = norm.split("/", 1)
    else:
        head, tail = norm, ""

    key = head.lower()
    if key not in PORTABLE_PREFIX_MAP:
        return text

    base = Path(profile_dir) if profile_dir is not None else get_user_profile_dir()
    sub = PORTABLE_PREFIX_MAP[key]
    if sub:
        base = base / sub

    parts = [seg for seg in tail.split("/") if seg and seg != "."]
    if any(seg == ".." for seg in parts):
        raise ValueError("Path traversal '..' is not allowed in portable path")

    result = base
    for seg in parts:
        result = result / seg
    return str(result)


def to_portable_path(path: Path | str, *, profile_dir: Optional[Path] = None) -> str:
    """若 ``path`` 位于当前登录用户 profile 目录下，返回跨机可移植路径（如 ``~desktop/课件``）；
    否则返回空字符串（表示非用户目录，应按原绝对路径处理）。
    """
    raw = str(path or "").strip()
    if not raw:
        return ""
    try:
        target = Path(raw).resolve()
        profile = (Path(profile_dir) if profile_dir is not None else get_user_profile_dir()).resolve()
    except Exception:
        return ""

    t_parts = target.parts
    p_parts = profile.parts
    if len(t_parts) < len(p_parts):
        return ""

    if os.name == "nt":
        match = all(a.casefold() == b.casefold() for a, b in zip(t_parts[: len(p_parts)], p_parts))
    else:
        match = t_parts[: len(p_parts)] == p_parts
    if not match:
        return ""

    rel = t_parts[len(p_parts) :]
    if not rel:
        return "~home"

    first_lower = rel[0].lower()
    if first_lower in _SPECIAL_DIR_TO_PREFIX:
        prefix = _SPECIAL_DIR_TO_PREFIX[first_lower]
        rest = rel[1:]
        return f"{prefix}/{'/'.join(rest)}" if rest else prefix
    return f"~home/{'/'.join(rel)}"

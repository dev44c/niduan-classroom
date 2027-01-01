"""客户端平台能力探测与上报。

方案 A 的公共入口:各模块与 status_report 通过这里获知本机 OS / 显示服务器 /
权限 / 能力,以决定启用哪些平台实现。Wayland 下抓屏与全局输入锁不可用(需用户
授权的 portal,监控场景不可接受),故在此标 false。绝不因探测失败而抛。
"""
from __future__ import annotations

import os
import sys


def detect_os() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return "other"


def detect_display_server() -> str:
    """返回 x11 / wayland / none。仅 Linux 有意义;Windows 归 none。"""
    if detect_os() != "linux":
        return "none"
    stype = (os.environ.get("XDG_SESSION_TYPE") or "").strip().lower()
    if stype == "wayland" or os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if stype == "x11" or os.environ.get("DISPLAY"):
        return "x11"
    return "none"


def is_root() -> bool:
    try:
        return hasattr(os, "geteuid") and os.geteuid() == 0
    except Exception:
        return False


def capabilities() -> dict:
    osname = detect_os()
    disp = detect_display_server()
    if osname == "windows":
        return {
            "os": "windows", "display_server": "none", "is_root": True,
            "can_screen_capture": True, "can_input_lock": True, "can_net_control": True,
        }
    if osname == "linux":
        x11 = disp == "x11"
        return {
            "os": "linux", "display_server": disp, "is_root": is_root(),
            "can_screen_capture": x11, "can_input_lock": x11, "can_net_control": is_root(),
        }
    return {
        "os": osname, "display_server": disp, "is_root": is_root(),
        "can_screen_capture": False, "can_input_lock": False, "can_net_control": False,
    }

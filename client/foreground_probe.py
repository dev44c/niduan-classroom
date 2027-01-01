"""前台窗口采集（状态上报用）。

提供 get_foreground_status()，返回当前前台窗口所属的进程名 + 窗口标题，
供 connector 周期性 status_report 上报（module="foreground"）。教师端仪表盘
据此显示"学生现在开着什么程序"。

设计要点：
- 纯被动采集，调用即取一次快照（provider 每 status_report_interval 秒被调一次），
  不另起线程，开销极小。
- 全程 try/except 兜底：任何失败返回空 dict，绝不影响上报循环或其它模块。
- 仅 Windows 有意义；非 Windows / 取不到窗口时返回 {}（服务端据此不更新）。
"""

from __future__ import annotations

import logging

_log = logging.getLogger("client.foreground")

# psutil 用于把 PID 映射成进程名（项目已依赖，process_policy 也用）。
try:
    import psutil  # type: ignore
except Exception:  # pragma: no cover - psutil 理论上必装
    psutil = None  # type: ignore


def _get_foreground_window_raw() -> tuple[str, str]:
    """返回 (process_name, window_title)，取不到则各为空串。仅 Windows 可用。"""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "", ""

    # 窗口标题
    title = ""
    try:
        length = user32.GetWindowTextLengthW(hwnd)
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value or ""
    except Exception:
        title = ""

    # 进程名
    pid = wintypes.DWORD(0)
    try:
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    except Exception:
        return "", title

    proc_name = ""
    pid_val = int(pid.value or 0)
    if pid_val > 0:
        if psutil is not None:
            try:
                proc_name = psutil.Process(pid_val).name() or ""
            except Exception:
                proc_name = ""
        if not proc_name:
            # 退化路径：不依赖 psutil，用 QueryFullProcessImageNameW 取 exe 路径
            try:
                PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid_val)
                if h:
                    try:
                        size = wintypes.DWORD(260)
                        buf = ctypes.create_unicode_buffer(size.value)
                        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                            full = buf.value or ""
                            proc_name = full.replace("\\", "/").rsplit("/", 1)[-1]
                    finally:
                        kernel32.CloseHandle(h)
            except Exception:
                proc_name = ""

    return proc_name, title


def get_foreground_status() -> dict:
    """status provider：返回前台窗口快照。取不到任何信息时返回 {}。"""
    try:
        proc_name, title = _get_foreground_window_raw()
    except Exception as e:  # 非 Windows / 调用失败
        _log.debug("foreground probe failed: %s", e)
        return {}

    if not proc_name and not title:
        return {}

    # 标题可能很长（甚至含敏感内容），截断到合理长度。
    if len(title) > 256:
        title = title[:256]

    return {
        "process_name": proc_name,
        "window_title": title,
    }

"""快速进程枚举（Win32 API，替代慢速的 tasklist + wmic 子进程）。

动机
----
旧实现 ``list_processes_detailed`` 用 ``tasklist /v``(2-5s) + ``wmic process``(3-8s，常超时)
两个子进程，单次刷新要 3-8 秒，终止进程后再刷新又一次，体感"特别卡"。

本模块用 ctypes 直调 Win32 API：
- 进程列表 + 名称：``CreateToolhelp32Snapshot`` 一次快照（~1ms）。
- 完整路径：``QueryFullProcessImageNameW``（只需 PROCESS_QUERY_LIMITED_INFORMATION，
  不需提权，比 wmic 快几个数量级）。
- 内存：``GetProcessMemoryInfo``（best-effort）。
- 窗口标题 + 前台判定：一次 ``EnumWindows`` 遍历（Alt-Tab 同款启发式）。

整体耗时从 3-8s 降到 ~100-200ms。任一步失败由调用方回退到旧的 tasklist/wmic 路径。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Dict, List, Set, Tuple

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
GW_OWNER = 4
DWMWA_CLOAKED = 14


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _k32():
    k = ctypes.windll.kernel32
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def enum_app_windows() -> Tuple[Set[int], Dict[int, str]]:
    """一次 EnumWindows 遍历，返回 (前台应用 PID 集合, PID→窗口标题)。

    前台判定与系统 Alt-Tab/任务栏一致：可见 + 顶层无属主(或 APPWINDOW) + 非工具窗口
    + 非 DWM cloaked + 非零尺寸。标题取该进程第一个命中的应用窗口标题。
    """
    visible: Set[int] = set()
    titles: Dict[int, str] = {}
    user32 = ctypes.windll.user32
    _get_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW

    def _is_cloaked(hwnd) -> bool:
        try:
            cloaked = ctypes.c_int(0)
            ctypes.windll.dwmapi.DwmGetWindowAttribute(
                hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
            )
            return cloaked.value != 0
        except Exception:
            return False

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        exstyle = int(_get_long(hwnd, GWL_EXSTYLE))
        is_app = bool(exstyle & WS_EX_APPWINDOW)
        if (exstyle & WS_EX_TOOLWINDOW) and not is_app:
            return True
        if not is_app and user32.GetWindow(hwnd, GW_OWNER):
            return True
        if _is_cloaked(hwnd):
            return True
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        if rect.right - rect.left <= 0 or rect.bottom - rect.top <= 0:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value:
            visible.add(pid.value)
            if pid.value not in titles:
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    if buf.value:
                        titles[pid.value] = buf.value
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return visible, titles


def _query_full_path(k, pid: int) -> Tuple[str, int]:
    """返回 (exe 完整路径, 工作集字节数)。失败返回 ("", 0)。仅需 LIMITED 信息，不提权。"""
    h = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return "", 0
    path = ""
    mem = 0
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            path = buf.value
        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        if ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(counters), counters.cb):
            mem = int(counters.WorkingSetSize)
    except Exception:
        pass
    finally:
        k.CloseHandle(h)
    return path, mem


def _fmt_mem(num_bytes: int) -> str:
    if num_bytes <= 0:
        return ""
    mb = num_bytes / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.1f} GB"
    return f"{mb:.1f} MB"


def enum_processes_fast(want_path: bool = True) -> List[dict]:
    """快速枚举所有进程。返回 [{name, pid, window_title, exe_path, mem_usage, session_id, visible}]。

    失败抛异常，由调用方回退到旧实现。``want_path=False`` 时跳过 per-process OpenProcess
    （只要 name/pid/title/session），更快——用于只需进程名的场景（如守护黑名单）。
    """
    k = _k32()
    visible, titles = enum_app_windows()

    snapshot = k.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == wintypes.HANDLE(-1).value:
        raise OSError("CreateToolhelp32Snapshot failed")

    rows: List[dict] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not k.Process32FirstW(snapshot, ctypes.byref(entry)):
            raise OSError("Process32FirstW failed")
        while True:
            pid = int(entry.th32ProcessID)
            name = str(entry.szExeFile)
            exe_path = ""
            mem_bytes = 0
            if want_path and pid > 4:
                exe_path, mem_bytes = _query_full_path(k, pid)
            # 会话 id：0 = 服务/系统会话；≥1 = 交互用户会话
            session_id = wintypes.DWORD(0)
            try:
                k.ProcessIdToSessionId(pid, ctypes.byref(session_id))
            except Exception:
                pass
            rows.append({
                "name": name,
                "pid": pid,
                "window_title": titles.get(pid, ""),
                "exe_path": exe_path,
                "mem_usage": _fmt_mem(mem_bytes),
                "status": "",
                "session_id": int(session_id.value),
                "visible": pid in visible,
            })
            if not k.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        k.CloseHandle(snapshot)
    return rows


def terminate_pid(pid: int) -> bool:
    """用 Win32 ``TerminateProcess`` 终止进程（无子进程开销，比 taskkill 快）。成功返回 True。"""
    PROCESS_TERMINATE = 0x0001
    k = _k32()
    h = k.OpenProcess(PROCESS_TERMINATE, False, int(pid))
    if not h:
        return False
    try:
        return bool(k.TerminateProcess(h, 1))
    finally:
        k.CloseHandle(h)

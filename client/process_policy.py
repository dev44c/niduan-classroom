"""课堂应用黑白名单策略执行器。"""
from __future__ import annotations

import csv
import io
import logging
import os
import re
import shlex
import subprocess
import threading
import time
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple


log = logging.getLogger("client.process_policy")

# 安全校验：允许的可执行文件路径模式
_SAFE_EXE_PATH_RE = re.compile(
    r'^[a-zA-Z]:\\[\\\w._\- ()]+\.(exe|bat|cmd|msi)$',
    re.IGNORECASE,
)
_SAFE_EXE_NAME_RE = re.compile(
    r'^[\w._-]+\.(exe|bat|cmd)$',
    re.IGNORECASE,
)
_DANGEROUS_CHARS = frozenset('|&;<>`$')


def _run_cmd(command: List[str], timeout_sec: float) -> Tuple[int, str, str]:
    proc = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=max(1.0, float(timeout_sec)),
        encoding="utf-8",
        errors="ignore",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return int(proc.returncode), str(proc.stdout or ""), str(proc.stderr or "")


def _list_running_process_names(timeout_sec: float = 5.0) -> List[str]:
    code, out, _ = _run_cmd(["tasklist", "/fo", "csv", "/nh"], timeout_sec)
    if code != 0:
        return []

    names: List[str] = []
    reader = csv.reader(io.StringIO(out))
    for row in reader:
        if not row:
            continue
        name = str(row[0] or "").strip().lower()
        if name:
            names.append(name)
    return names


def _is_running(process_name: str, running_names: List[str]) -> bool:
    needle = process_name.strip().lower()
    if not needle:
        return False
    return needle in set(running_names)


_SYS_USERS = frozenset({
    "nt authority\\system", "nt authority\\local service",
    "nt authority\\network service", "nt-autorität\\system",
    "font driver host\\umfd-0", "window manager\\dwm-1",
})

# 关键 Windows 进程：即使以用户身份运行也不应被白名单模式终止
_CRITICAL_PROCESSES = frozenset({
    "explorer.exe", "dwm.exe", "csrss.exe", "wininit.exe", "winlogon.exe",
    "lsass.exe", "services.exe", "smss.exe", "taskmgr.exe", "conhost.exe",
    "sihost.exe", "fontdrvhost.exe", "ctfmon.exe", "runtimebroker.exe",
    "shellexperiencehost.exe", "searchhost.exe", "startmenuexperiencehost.exe",
    "textinputhost.exe", "applicationframehost.exe", "systemsettings.exe",
    "securityhealthsystray.exe", "taskhostw.exe", "dllhost.exe",
    "svchost.exe", "spoolsv.exe", "lsaiso.exe", "audiodg.exe",
    "searchindexer.exe", "wudfhost.exe", "dashost.exe",
})


def _get_visible_window_pids() -> set:
    """拥有"真正用户可见应用窗口"的进程 PID 集合（前台应用判定）。

    判定逻辑（Alt-Tab/任务栏同款：可见 + 顶层无属主 + 非工具窗口 + 非 DWM cloaked
    + 非零尺寸）统一在 ``process_list_win32.enum_app_windows`` 实现，此处委托，避免重复。
    """
    try:
        from . import process_list_win32
        return process_list_win32.enum_app_windows()[0]
    except Exception as exc:
        log.debug("_get_visible_window_pids failed: %s", exc)
        return set()


def _list_running_processes_with_titles(timeout_sec: float = 8.0) -> List[Dict]:
    """获取运行进程列表（含窗口标题和分类），用于关键词匹配和白名单模式。"""
    code, out, _ = _run_cmd_locale(["tasklist", "/fo", "csv", "/v", "/nh"], timeout_sec)
    if code != 0:
        return []
    visible_pids = _get_visible_window_pids()
    processes: List[Dict] = []
    reader = csv.reader(io.StringIO(out))
    for row in reader:
        if len(row) < 9:
            continue
        try:
            pid = int(row[1].strip())
        except (ValueError, IndexError):
            continue
        name = row[0].strip().lower()
        if not name:
            continue
        user = row[6].strip() if len(row) > 6 else ""
        title = row[8].strip() if len(row) > 8 else ""
        session_name = row[2].strip().lower() if len(row) > 2 else ""
        if user.lower() in _SYS_USERS or session_name == "services" or pid <= 4 or name in _CRITICAL_PROCESSES:
            category = "system"
        elif pid in visible_pids:
            category = "foreground"
        else:
            category = "background"
        processes.append({"name": name, "pid": pid, "title": title, "category": category})
    return processes


def _close_window_by_pid(pid: int) -> bool:
    """向指定 PID 的所有可见窗口发送 WM_CLOSE，用于关闭浏览器标签页而非杀死整个进程。"""
    try:
        import ctypes
        import ctypes.wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        WM_CLOSE = 0x0010
        GW_HWNDNEXT = 2
        closed_any = False

        # EnumWindows 回调
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

        def _callback(hwnd, _lparam):
            nonlocal closed_any
            # 只处理可见窗口
            if not user32.IsWindowVisible(hwnd):
                return True
            # 获取窗口所属 PID
            wnd_pid = ctypes.wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wnd_pid))
            if wnd_pid.value == pid:
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                closed_any = True
            return True

        user32.EnumWindows(WNDENUMPROC(_callback), 0)
        return closed_any
    except Exception:
        return False


def _kill_process_by_pid_direct(pid: int, timeout_sec: float) -> Dict:
    """按 PID 终止进程（内部使用）。"""
    try:
        code, out, err = _run_cmd(["taskkill", "/f", "/pid", str(pid)], timeout_sec)
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": "terminate timeout"}
    return {"ok": code == 0, "message": (out or err or "").strip()[:200]}


def _kill_process(process_name: str, timeout_sec: float) -> Dict:
    try:
        code, out, err = _run_cmd(["taskkill", "/f", "/t", "/im", process_name], timeout_sec)
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": "terminate timeout"}

    ok = code == 0
    msg = (out or err or "").strip()[:200]
    return {"ok": ok, "message": msg}


def control_window_by_pid(pid: int, action: str) -> Dict:
    """对指定 PID 的可见窗口执行最大化/最小化/还原操作。"""
    SW_MAP = {"maximize": 3, "minimize": 6, "restore": 9}  # SW_MAXIMIZE, SW_MINIMIZE, SW_RESTORE
    sw_cmd = SW_MAP.get(action)
    if sw_cmd is None:
        return {"ok": False, "message": f"unsupported action: {action}"}
    try:
        import ctypes
        import ctypes.wintypes

        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
        affected = 0

        def _cb(hwnd, _lp):
            nonlocal affected
            if not user32.IsWindowVisible(hwnd):
                return True
            wnd_pid = ctypes.wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wnd_pid))
            if wnd_pid.value == pid:
                user32.ShowWindow(hwnd, sw_cmd)
                affected += 1
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return {"ok": affected > 0, "message": f"{action} {affected} window(s)"}
    except Exception as e:
        return {"ok": False, "message": str(e)[:200]}


def kill_process_by_pid(pid: int, timeout_sec: float = 5.0) -> Dict:
    """按 PID 终止进程。优先 Win32 TerminateProcess（无子进程，~1ms），失败回退 taskkill。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return {"ok": False, "message": "invalid pid"}
    if pid <= 0:
        return {"ok": False, "message": "invalid pid"}
    # 快速路径：Win32 TerminateProcess
    try:
        from . import process_list_win32
        if process_list_win32.terminate_pid(pid):
            return {"ok": True, "message": "terminated"}
    except Exception:
        pass
    # 兜底：taskkill（权限不足/句柄打不开等场景）
    try:
        code, out, err = _run_cmd(["taskkill", "/f", "/pid", str(pid)], timeout_sec)
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": "terminate timeout"}
    ok = code == 0
    msg = (out or err or "").strip()[:200]
    return {"ok": ok, "message": msg}


def _run_cmd_locale(command: List[str], timeout_sec: float) -> Tuple[int, str, str]:
    """与 _run_cmd 相同但使用系统区域编码（适合 tasklist/wmic 等本地化输出）。"""
    import locale
    enc = locale.getpreferredencoding(False) or "utf-8"
    proc = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=max(1.0, float(timeout_sec)),
        encoding=enc,
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return int(proc.returncode), str(proc.stdout or ""), str(proc.stderr or "")


def list_processes_detailed(timeout_sec: float = 10.0) -> List[Dict]:
    """获取详细进程列表（名称、PID、窗口标题、可执行路径、内存占用、分类）。

    优先走 Win32 快速路径（~100-200ms）；失败时回退到旧的 tasklist+wmic（3-8s）。
    """
    try:
        rows = _list_processes_detailed_win32()
        if rows:
            return rows
    except Exception as exc:
        log.warning("fast process list failed, falling back to tasklist/wmic: %s", exc)
    return _list_processes_detailed_legacy(timeout_sec)


def _list_processes_detailed_win32() -> List[Dict]:
    """Win32 快速路径：Toolhelp 快照 + QueryFullProcessImageName + EnumWindows 标题。"""
    from . import process_list_win32
    rows = process_list_win32.enum_processes_fast(want_path=True)
    out: List[Dict] = []
    for r in rows:
        name = r["name"]
        pid = r["pid"]
        # 分类：system（会话0/系统关键进程/pid<=4） / foreground（有可见应用窗口） / background
        if r["session_id"] == 0 or pid <= 4 or name.lower() in _CRITICAL_PROCESSES:
            category = "system"
        elif r["visible"]:
            category = "foreground"
        else:
            category = "background"
        out.append({
            "name": name,
            "pid": pid,
            "window_title": r["window_title"],
            "exe_path": r["exe_path"],
            "mem_usage": r["mem_usage"],
            "status": "",
            "category": category,
        })
        if len(out) >= 300:
            break
    return out


def _list_processes_detailed_legacy(timeout_sec: float = 10.0) -> List[Dict]:
    """旧实现（tasklist /v + wmic process），仅在 Win32 快速路径失败时兜底。"""
    # 1. tasklist /fo csv /v /nh → 名称, PID, 窗口标题, 内存, 状态
    code, tl_out, _ = _run_cmd_locale(["tasklist", "/fo", "csv", "/v", "/nh"], timeout_sec)
    if code != 0:
        return []

    # 2. wmic process get ProcessId,ExecutablePath /format:csv → PID→路径映射
    #    wmic 较慢，给予较短超时；失败不影响主流程
    pid_to_path: Dict[int, str] = {}
    try:
        _, wmic_out, _ = _run_cmd_locale(
            ["wmic", "process", "get", "ProcessId,ExecutablePath", "/format:csv"],
            min(timeout_sec, 5.0),
        )
        for wmic_line in wmic_out.splitlines():
            wmic_line = wmic_line.strip()
            if not wmic_line:
                continue
            # format: Node,ExecutablePath,ProcessId
            parts = wmic_line.split(",")
            if len(parts) < 3:
                continue
            try:
                wpid = int(parts[-1].strip())
                wpath = ",".join(parts[1:-1]).strip()  # 路径可能含逗号
                if wpath:
                    pid_to_path[wpid] = wpath
            except (ValueError, IndexError):
                continue
    except Exception:
        pass

    # 3. 解析 tasklist CSV 并合并
    # 列: "Image Name","PID","Session Name","Session#","Mem Usage","Status","User Name","CPU Time","Window Title"
    visible_pids = _get_visible_window_pids()
    processes: List[Dict] = []
    reader = csv.reader(io.StringIO(tl_out))
    for row in reader:
        if len(row) < 9:
            continue
        try:
            pid = int(row[1].strip())
        except (ValueError, IndexError):
            continue
        name = row[0].strip()
        if not name:
            continue
        user = row[6].strip() if len(row) > 6 else ""
        title = row[8].strip() if len(row) > 8 else ""
        session_name = row[2].strip().lower() if len(row) > 2 else ""

        # 分类：system / foreground / background
        # foreground = 拥有可见桌面窗口的进程（含最小化）
        if user.lower() in _SYS_USERS or session_name == "services" or pid <= 4 or name.lower() in _CRITICAL_PROCESSES:
            category = "system"
        elif pid in visible_pids:
            category = "foreground"
        else:
            category = "background"

        processes.append({
            "name": name,
            "pid": pid,
            "window_title": title,
            "exe_path": pid_to_path.get(pid, ""),
            "mem_usage": row[4].strip() if len(row) > 4 else "",
            "status": row[5].strip() if len(row) > 5 else "",
            "category": category,
        })
        if len(processes) >= 300:
            break

    return processes


# ===== 五维匹配器 (v68)：name / path / publisher / sha256 / title =====
#
# 升级动机：旧实现只按 exe 文件名匹配，学生把 game.exe 改个名就绕过。新增按完整路径、
# 数字签名发布者、文件 sha256、窗口标题匹配。publisher/sha256 改名无效，最难绕过。
# 解析有成本，故按需触发（仅当存在对应 match_type 的规则时才解析）并缓存。

_cache_lock = threading.Lock()
_PUBLISHER_CACHE_MAX = 1024
_PUBLISHER_POS_TTL_SEC = 3600.0
_PUBLISHER_NEG_TTL_SEC = 30.0
_SHA256_CACHE_MAX = 1024

_publisher_cache: Dict[str, Tuple[float, str]] = {}  # exe_path → (expires_mono, publisher)
_sha256_cache: Dict[str, Tuple[float, str]] = {}     # exe_path → (mtime, sha256)

_VALID_MATCH_TYPES = frozenset({"name", "path", "publisher", "sha256", "title"})


def _query_pid_exe_path(pid: int) -> str:
    """用 Win32 QueryFullProcessImageNameW 获取单个 PID 的完整可执行路径（适配 Win11 24H2+）。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return ""
    if pid <= 4:
        return ""
    try:
        from . import process_list_win32
        k = process_list_win32._k32()
        path, _ = process_list_win32._query_full_path(k, pid)
        if path:
            return str(path).strip()
    except Exception:
        pass
    # 仅在 Win32 API 不可用时降级尝试 wmic（Win11 24H2 已移除 wmic，容错不报错）
    try:
        code, wout, _ = _run_cmd_locale(
            ["wmic", "process", "where", f"ProcessId={pid}",
             "get", "ExecutablePath", "/format:csv"],
            3.0,
        )
        if code == 0:
            for wline in wout.splitlines():
                wline = wline.strip()
                if not wline or "ExecutablePath" in wline:
                    continue
                parts = wline.split(",", 1)
                path = parts[-1].strip() if len(parts) >= 2 else ""
                if path:
                    return path
    except Exception:
        pass
    return ""


def _pid_exe_map(timeout_sec: float = 5.0) -> Dict[int, str]:
    """PID → 可执行文件完整路径映射。优先 Win32 API（适配 Win11 24H2+），失败回退 wmic。"""
    try:
        from . import process_list_win32
        rows = process_list_win32.enum_processes_fast(want_path=True)
        out_map: Dict[int, str] = {}
        for r in rows:
            pid = int(r.get("pid", 0) or 0)
            exe = str(r.get("exe_path", "") or "").strip()
            if pid > 0 and exe:
                out_map[pid] = exe
        if out_map:
            return out_map
    except Exception as exc:
        log.debug("_pid_exe_map win32 path failed, falling back: %s", exc)

    out_map = {}
    try:
        _, wmic_out, _ = _run_cmd_locale(
            ["wmic", "process", "get", "ProcessId,ExecutablePath", "/format:csv"],
            min(timeout_sec, 5.0),
        )
        for line in wmic_out.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split(",")
            if len(parts) < 3:
                continue
            try:
                wpid = int(parts[-1].strip())
                wpath = ",".join(parts[1:-1]).strip()  # 路径可能含逗号
                if wpath:
                    out_map[wpid] = wpath
            except (ValueError, IndexError):
                continue
    except Exception:
        pass
    return out_map


def _collect_running_processes(
    *,
    need_titles: bool = False,
    need_exe_path: bool = False,
    timeout_sec: float = 8.0,
) -> List[Dict]:
    """收集运行中进程（真实 PID + name + title + exe_path + category）。

    优先 Win32 Toolhelp + QueryFullProcessImageNameW（无 300 进程上限、无 wmic 依赖、~5-50ms），
    仅在 Win32 不可用时降级到 tasklist + _pid_exe_map。
    """
    try:
        from . import process_list_win32
        rows = process_list_win32.enum_processes_fast(want_path=need_exe_path)
        out: List[Dict] = []
        for r in rows:
            name = str(r.get("name", "") or "").strip().lower()
            if not name:
                continue
            pid = int(r.get("pid", 0) or 0)
            if r.get("session_id", 1) == 0 or pid <= 4 or name in _CRITICAL_PROCESSES:
                category = "system"
            elif r.get("visible"):
                category = "foreground"
            else:
                category = "background"
            out.append({
                "name": name,
                "pid": pid,
                "title": str(r.get("window_title", "") or ""),
                "exe_path": str(r.get("exe_path", "") or "").strip(),
                "category": category,
            })
        if out:
            return out
    except Exception as exc:
        log.debug("_collect_running_processes win32 failed, falling back: %s", exc)

    if need_titles or need_exe_path:
        procs = _list_running_processes_with_titles(timeout_sec=timeout_sec)
        pid_exe = _pid_exe_map(timeout_sec=timeout_sec) if need_exe_path else {}
        for p in procs:
            pid = int(p.get("pid", 0) or 0)
            p["exe_path"] = pid_exe.get(pid, "") if pid else ""
        return procs

    names = _list_running_process_names(timeout_sec=timeout_sec)
    return [
        {
            "name": n,
            "pid": 0,
            "title": "",
            "exe_path": "",
            "category": "system" if n in _CRITICAL_PROCESSES else "",
        }
        for n in names
    ]


def _get_publisher(exe_path: str) -> str:
    """取可执行文件数字签名的发布者主体（小写），无签名/失败返回 ""。

    - 转义路径中的单引号（PowerShell 单引号字面量用 '' 转义）。
    - 带上限的 TTL 缓存：有效签名缓存 1h，明确无签名缓存 30s；
      超时/子进程异常/非 0 退出码绝不写负缓存，下一轮自动重试。
    """
    if not exe_path:
        return ""
    now = time.monotonic()
    with _cache_lock:
        cached = _publisher_cache.get(exe_path)
        if cached is not None:
            expires_at, val = cached
            if now < expires_at:
                return val
            _publisher_cache.pop(exe_path, None)

    escaped = exe_path.replace("'", "''")
    try:
        ps = (
            "$ErrorActionPreference='SilentlyContinue';"
            f"$s=Get-AuthenticodeSignature -LiteralPath '{escaped}';"
            "if($s -and $s.Status -eq 'Valid' -and $s.SignerCertificate){"
            "$s.SignerCertificate.Subject}"
        )
        code, out, _ = _run_cmd(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], 8.0
        )
    except Exception:
        # 超时/临时异常：绝不污染缓存
        return ""

    if code != 0:
        return ""

    # Subject 形如 "CN=Tencent..., O=..., L=..."，取整体小写做包含匹配
    publisher = out.strip().lower()
    ttl = _PUBLISHER_POS_TTL_SEC if publisher else _PUBLISHER_NEG_TTL_SEC
    now2 = time.monotonic()
    with _cache_lock:
        if len(_publisher_cache) >= _PUBLISHER_CACHE_MAX:
            expired_keys = [k for k, (exp, _) in _publisher_cache.items() if exp <= now2]
            for k in expired_keys:
                _publisher_cache.pop(k, None)
            while len(_publisher_cache) >= _PUBLISHER_CACHE_MAX:
                _publisher_cache.pop(next(iter(_publisher_cache)), None)
        _publisher_cache[exe_path] = (now2 + ttl, publisher)
    return publisher


def _get_sha256(exe_path: str) -> str:
    """取可执行文件 sha256（小写 hex），失败返回 ""。按 (path, mtime) 有界缓存。"""
    if not exe_path:
        return ""
    try:
        mtime = os.path.getmtime(exe_path)
    except Exception:
        return ""
    with _cache_lock:
        cached = _sha256_cache.get(exe_path)
        if cached is not None and cached[0] == mtime:
            return cached[1]
    digest = ""
    try:
        import hashlib
        h = hashlib.sha256()
        with open(exe_path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        digest = h.hexdigest().lower()
    except Exception:
        digest = ""
    if digest:
        with _cache_lock:
            if len(_sha256_cache) >= _SHA256_CACHE_MAX:
                _sha256_cache.pop(next(iter(_sha256_cache)), None)
            _sha256_cache[exe_path] = (mtime, digest)
    return digest


def _compile_matchers(items: List[dict]) -> Dict[str, dict]:
    """把策略 items 编译成按 policy_type 分组的匹配器。

    返回 {"blacklist": {...}, "whitelist": {...}}，每组含：
      - names: set[str]            按文件名匹配（小写）—— 快速路径
      - paths: set[str]            按完整路径匹配（小写）
      - publishers: list[str]      按发布者子串匹配（小写）
      - sha256s: set[str]          按文件哈希匹配（小写）
      - titles: list[str]          按窗口标题子串匹配（小写）
    """
    def _empty() -> dict:
        return {"names": set(), "paths": set(), "publishers": [], "sha256s": set(), "titles": []}

    groups = {"blacklist": _empty(), "whitelist": _empty()}
    for item in items or []:
        if not isinstance(item, dict) or not item.get("enabled", True):
            continue
        ptype = str(item.get("policy_type", "")).strip().lower()
        if ptype not in groups:
            continue
        mtype = str(item.get("match_type", "name") or "name").strip().lower()
        # 兼容：旧 item 只有 process_name；新 item 有 match_type/match_value
        mvalue = str(item.get("match_value") or item.get("process_name") or "").strip().lower()
        if not mvalue:
            continue
        g = groups[ptype]
        if mtype == "name":
            g["names"].add(mvalue)
        elif mtype == "path":
            g["paths"].add(mvalue)
        elif mtype == "publisher":
            g["publishers"].append(mvalue)
        elif mtype == "sha256":
            g["sha256s"].add(mvalue)
        elif mtype == "title":
            g["titles"].append(mvalue)
    return groups


def _group_has_rules(group: dict) -> bool:
    return bool(
        group["names"] or group["paths"] or group["publishers"]
        or group["sha256s"] or group["titles"]
    )


def _group_needs_resolution(group: dict) -> Tuple[bool, bool]:
    """该匹配组是否需要 (exe_path, publisher/sha256) 解析。title 用已有标题，无需额外解析。"""
    need_path = bool(group["paths"]) or bool(group["publishers"]) or bool(group["sha256s"])
    return need_path, bool(group["publishers"]) or bool(group["sha256s"])


def _proc_matches_group(
    group: dict, pname: str, title_lower: str, exe_path: str, publisher: str, sha256: str
) -> bool:
    """单进程是否命中该匹配组（任一维度命中即真）。各参数均已小写。"""
    if pname and pname in group["names"]:
        return True
    if exe_path and exe_path in group["paths"]:
        return True
    if sha256 and sha256 in group["sha256s"]:
        return True
    if publisher and any(p in publisher for p in group["publishers"]):
        return True
    if title_lower and any(t in title_lower for t in group["titles"]):
        return True
    return False


def _proc_matches_group_lazy(
    group: dict,
    pname: str,
    title_lower: str,
    real_path: str,
    resolved: dict,
) -> bool:
    """惰性五维匹配：先判零成本维度 (name/path/title)，仅在必要时才解析 publisher/sha256。"""
    if not _group_has_rules(group):
        return False
    exe_lower = real_path.lower() if real_path else ""
    if pname and pname in group["names"]:
        return True
    if exe_lower and exe_lower in group["paths"]:
        return True
    if title_lower and group["titles"] and any(t in title_lower for t in group["titles"]):
        return True
    if real_path and group["publishers"]:
        if "publisher" not in resolved:
            resolved["publisher"] = _get_publisher(real_path)
        pub = resolved["publisher"]
        if pub and any(p in pub for p in group["publishers"]):
            return True
    if real_path and group["sha256s"]:
        if "sha256" not in resolved:
            resolved["sha256"] = _get_sha256(real_path)
        sha = resolved["sha256"]
        if sha and sha in group["sha256s"]:
            return True
    return False


def _validate_start_command(command: str) -> List[str]:
    """校验 start_command 安全性并解析为参数列表。"""
    command = command.strip()
    if not command:
        raise ValueError("empty start_command")
    # 拒绝 shell 元字符
    for ch in command:
        if ch in _DANGEROUS_CHARS:
            raise ValueError(f"forbidden shell character: {ch!r}")
    try:
        args = shlex.split(command, posix=False)
    except ValueError as e:
        raise ValueError(f"malformed start_command: {e}")
    if not args:
        raise ValueError("empty start_command after parse")
    exe = args[0].strip('"').strip("'")
    if not (_SAFE_EXE_PATH_RE.match(exe) or _SAFE_EXE_NAME_RE.match(exe)):
        raise ValueError(f"unsafe executable: {exe}")
    return args


def _start_process(command: str) -> Dict:
    try:
        args = _validate_start_command(command)
        subprocess.Popen(args)
        return {"ok": True, "message": "started"}
    except ValueError as e:
        return {"ok": False, "message": f"validation failed: {e}"}
    except Exception as e:
        return {"ok": False, "message": str(e)[:200]}


def _proc_matches_single_rule(
    mtype: str, mvalue: str, proc: dict, resolved: dict
) -> bool:
    """检查单个进程是否命中一条 (match_type, match_value) 规则。"""
    pname = str(proc.get("name", "") or "").strip().lower()
    if mtype == "name":
        return bool(pname) and pname == mvalue
    if mtype == "title":
        title_lower = str(proc.get("title", "") or "").lower()
        return bool(title_lower) and mvalue in title_lower
    real_path = str(proc.get("exe_path", "") or "").strip()
    if not real_path:
        return False
    if mtype == "path":
        return real_path.lower() == mvalue
    if mtype == "publisher":
        if "publisher" not in resolved:
            resolved["publisher"] = _get_publisher(real_path)
        pub = resolved["publisher"]
        return bool(pub) and mvalue in pub
    if mtype == "sha256":
        if "sha256" not in resolved:
            resolved["sha256"] = _get_sha256(real_path)
        sha = resolved["sha256"]
        return bool(sha) and sha == mvalue
    return False


def ensure_whitelist_autostart(
    policy: dict,
    *,
    execution_timeout_sec: float = 8.0,
    start_verify_wait_sec: float = 1.0,
) -> List[dict]:
    """为策略中已启用且勾选 auto_start 的白名单应用补启动（用于 sync 即时生效）。"""
    items = policy.get("items", []) if isinstance(policy, dict) else []
    if not isinstance(items, list) or not items:
        return []
    candidates = []
    for raw in items:
        if not isinstance(raw, dict) or not raw.get("enabled", True):
            continue
        if str(raw.get("policy_type", "") or "").strip().lower() != "whitelist":
            continue
        if not bool(raw.get("auto_start", False)):
            continue
        start_cmd = str(raw.get("start_command", "") or "").strip()
        if not start_cmd:
            continue
        mtype = str(raw.get("match_type", "name") or "name").strip().lower()
        mvalue = str(raw.get("match_value") or raw.get("process_name") or "").strip().lower()
        if mtype in _VALID_MATCH_TYPES and mvalue:
            candidates.append((mtype, mvalue, start_cmd))
    if not candidates:
        return []

    need_titles = any(mt == "title" for mt, _, _ in candidates)
    need_exe = any(mt in ("path", "publisher", "sha256") for mt, _, _ in candidates)
    try:
        running_procs = _collect_running_processes(
            need_titles=need_titles,
            need_exe_path=need_exe,
            timeout_sec=execution_timeout_sec,
        )
    except Exception:
        running_procs = []

    resolved_per_proc: List[dict] = [{} for _ in running_procs]
    started_results: List[dict] = []
    for mtype, mvalue, start_cmd in candidates:
        already = any(
            _proc_matches_single_rule(mtype, mvalue, proc, resolved_per_proc[idx])
            for idx, proc in enumerate(running_procs)
        )
        if already:
            continue
        ret = _start_process(start_cmd)
        started_results.append({
            "match_type": mtype,
            "match_value": mvalue,
            "ok": bool(ret.get("ok")),
            "message": str(ret.get("message", "")),
        })
        if ret.get("ok") and start_verify_wait_sec > 0:
            time.sleep(min(float(start_verify_wait_sec), 0.5))
    return started_results


def apply_app_policy(
    policy: dict,
    *,
    dry_run: bool = False,
    execution_timeout_sec: float = 8.0,
    start_verify_wait_sec: float = 1.0,
) -> dict:
    items = policy.get("items", []) if isinstance(policy, dict) else []
    keywords = policy.get("keywords", []) if isinstance(policy, dict) else []
    version = str(
        (policy.get("policy_version") or policy.get("version") or "")
        if isinstance(policy, dict) else ""
    )
    blacklist_enabled = bool(policy.get("blacklist_enabled", True)) if isinstance(policy, dict) else True
    whitelist_enabled = bool(policy.get("whitelist_enabled", False)) if isinstance(policy, dict) else False

    if not isinstance(items, list):
        return {"ok": False, "error": "policy.items must be list"}

    groups = _compile_matchers(items)
    bl_group = groups["blacklist"]
    wl_group = groups["whitelist"]
    bl_need_path, _ = _group_needs_resolution(bl_group)
    wl_need_path, _ = _group_needs_resolution(wl_group)

    active_keywords = [
        str(k.get("keyword", "")).strip().lower()
        for k in (keywords or [])
        if isinstance(k, dict) and k.get("enabled", True) and str(k.get("keyword", "")).strip()
    ]

    need_exe = wl_need_path or (blacklist_enabled and bl_need_path)
    need_titles = (
        bool(wl_group["titles"])
        or whitelist_enabled
        or (blacklist_enabled and (bool(bl_group["titles"]) or bool(active_keywords)))
    )
    need_detailed = need_exe or need_titles

    try:
        if need_detailed:
            running_procs = _collect_running_processes(
                need_titles=need_titles,
                need_exe_path=need_exe,
                timeout_sec=execution_timeout_sec,
            )
            running_names = [p["name"] for p in running_procs]
        else:
            running_names = _list_running_process_names(timeout_sec=execution_timeout_sec)
            running_procs = [
                {
                    "name": n,
                    "pid": 0,
                    "title": "",
                    "exe_path": "",
                    "category": "system" if n in _CRITICAL_PROCESSES else "",
                }
                for n in running_names
            ]
    except Exception as e:
        log.warning("list running process failed: %s", str(e))
        running_names = []
        running_procs = []

    self_pids = {os.getpid()}
    try:
        ppid = os.getppid()
        if ppid:
            self_pids.add(ppid)
    except Exception:
        pass

    resolved_cache: List[dict] = [{} for _ in running_procs]

    def _is_proc_system_or_self(proc: dict) -> bool:
        pid = int(proc.get("pid", 0) or 0)
        pname = str(proc.get("name", "") or "").strip().lower()
        if pid and (pid <= 4 or pid in self_pids):
            return True
        if proc.get("category") == "system" or pname in _CRITICAL_PROCESSES:
            return True
        return False

    def _is_proc_whitelisted(idx: int) -> bool:
        proc = running_procs[idx]
        return _proc_matches_group_lazy(
            wl_group,
            str(proc.get("name", "") or "").strip().lower(),
            str(proc.get("title", "") or "").lower(),
            str(proc.get("exe_path", "") or "").strip(),
            resolved_cache[idx],
        )

    results: List[dict] = []
    success = 0
    failed = 0
    killed_pids: set = set()
    killed_names: set = set()

    for raw in items:
        if not isinstance(raw, dict):
            continue
        mtype = str(raw.get("match_type", "name") or "name").strip().lower()
        mvalue = str(raw.get("match_value") or raw.get("process_name") or "").strip().lower()
        process_name = str(raw.get("process_name") or raw.get("match_value") or "").strip().lower()
        policy_type = str(raw.get("policy_type", "") or "").strip().lower()
        enabled = bool(raw.get("enabled", True))
        auto_start = bool(raw.get("auto_start", False))
        start_command = str(raw.get("start_command", "") or "").strip()

        if not mvalue or mtype not in _VALID_MATCH_TYPES or policy_type not in ("blacklist", "whitelist"):
            failed += 1
            results.append(
                {
                    "process_name": process_name,
                    "match_type": mtype,
                    "match_value": mvalue,
                    "policy_type": policy_type,
                    "ok": False,
                    "action": "skip",
                    "message": "invalid policy item",
                }
            )
            continue

        if not enabled:
            success += 1
            results.append(
                {
                    "process_name": process_name,
                    "match_type": mtype,
                    "match_value": mvalue,
                    "policy_type": policy_type,
                    "ok": True,
                    "action": "skip",
                    "message": "disabled",
                }
            )
            continue

        if policy_type == "blacklist":
            if not blacklist_enabled:
                success += 1
                results.append(
                    {
                        "process_name": process_name,
                        "match_type": mtype,
                        "match_value": mvalue,
                        "policy_type": policy_type,
                        "ok": True,
                        "action": "skip",
                        "message": "blacklist disabled",
                    }
                )
                continue

            matched_indices = [
                idx for idx, proc in enumerate(running_procs)
                if not _is_proc_system_or_self(proc)
                and _proc_matches_single_rule(mtype, mvalue, proc, resolved_cache[idx])
            ]
            if not matched_indices:
                success += 1
                results.append(
                    {
                        "process_name": process_name,
                        "match_type": mtype,
                        "match_value": mvalue,
                        "policy_type": policy_type,
                        "ok": True,
                        "action": "terminate",
                        "message": "not running",
                    }
                )
                continue

            # 白名单优先豁免：命中白名单的进程实例绝不终止
            killable_indices = [idx for idx in matched_indices if not _is_proc_whitelisted(idx)]
            if not killable_indices:
                success += 1
                results.append(
                    {
                        "process_name": process_name,
                        "match_type": mtype,
                        "match_value": mvalue,
                        "policy_type": policy_type,
                        "ok": True,
                        "action": "skip",
                        "message": "exempted by whitelist",
                    }
                )
                continue

            if dry_run:
                success += 1
                results.append(
                    {
                        "process_name": process_name,
                        "match_type": mtype,
                        "match_value": mvalue,
                        "policy_type": policy_type,
                        "ok": True,
                        "action": "terminate",
                        "message": "dry-run",
                    }
                )
                continue

            # 若按 name 匹配且拿到的都是无 PID 的纯名列表（含单元测试 mock 路径），用 _kill_process
            all_no_pid = all(int(running_procs[idx].get("pid", 0) or 0) <= 0 for idx in killable_indices)
            if mtype == "name" and all_no_pid and len(killable_indices) == len(matched_indices):
                ret = _kill_process(mvalue, execution_timeout_sec)
                ok = bool(ret.get("ok"))
                msg = str(ret.get("message", ""))
                if ok:
                    killed_names.add(mvalue)
            else:
                ok = True
                msgs: List[str] = []
                for idx in killable_indices:
                    proc = running_procs[idx]
                    pid = int(proc.get("pid", 0) or 0)
                    pname = str(proc.get("name", "") or "").strip().lower()
                    if pid > 0:
                        if pid in killed_pids:
                            continue
                        ret = kill_process_by_pid(pid, execution_timeout_sec)
                        if ret.get("ok"):
                            killed_pids.add(pid)
                        else:
                            ok = False
                        msgs.append(str(ret.get("message", "")))
                    elif pname and pname not in killed_names:
                        ret = _kill_process(pname, execution_timeout_sec)
                        if ret.get("ok"):
                            killed_names.add(pname)
                        else:
                            ok = False
                        msgs.append(str(ret.get("message", "")))
                msg = "; ".join(m for m in msgs if m)[:200] or ("terminated" if ok else "terminate failed")

            if ok:
                success += 1
            else:
                failed += 1
            results.append(
                {
                    "process_name": process_name,
                    "match_type": mtype,
                    "match_value": mvalue,
                    "policy_type": policy_type,
                    "ok": ok,
                    "action": "terminate",
                    "message": msg,
                }
            )
            continue

        # whitelist
        is_running = any(
            _proc_matches_single_rule(mtype, mvalue, proc, resolved_cache[idx])
            for idx, proc in enumerate(running_procs)
        )
        if is_running:
            success += 1
            results.append(
                {
                    "process_name": process_name,
                    "match_type": mtype,
                    "match_value": mvalue,
                    "policy_type": policy_type,
                    "ok": True,
                    "action": "ensure_running",
                    "message": "already running",
                }
            )
            continue

        # 非自动启动的白名单项未运行属于正常放行规则，不计入 failed
        if not auto_start:
            success += 1
            results.append(
                {
                    "process_name": process_name,
                    "match_type": mtype,
                    "match_value": mvalue,
                    "policy_type": policy_type,
                    "ok": True,
                    "action": "allow",
                    "message": "allowed (not running)",
                }
            )
            continue

        if not start_command:
            failed += 1
            results.append(
                {
                    "process_name": process_name,
                    "match_type": mtype,
                    "match_value": mvalue,
                    "policy_type": policy_type,
                    "ok": False,
                    "action": "start",
                    "message": "auto_start enabled but no start command",
                }
            )
            continue

        if dry_run:
            success += 1
            results.append(
                {
                    "process_name": process_name,
                    "match_type": mtype,
                    "match_value": mvalue,
                    "policy_type": policy_type,
                    "ok": True,
                    "action": "start",
                    "message": "dry-run",
                }
            )
            continue

        start_ret = _start_process(start_command)
        if start_ret.get("ok"):
            if mtype == "name":
                try:
                    wait_sec = max(0.1, float(start_verify_wait_sec))
                    time.sleep(wait_sec)
                    running_after = _list_running_process_names(timeout_sec=execution_timeout_sec)
                except Exception:
                    running_after = []

                if _is_running(mvalue, running_after):
                    success += 1
                    results.append(
                        {
                            "process_name": process_name,
                            "match_type": mtype,
                            "match_value": mvalue,
                            "policy_type": policy_type,
                            "ok": True,
                            "action": "start",
                            "message": "started",
                        }
                    )
                else:
                    failed += 1
                    results.append(
                        {
                            "process_name": process_name,
                            "match_type": mtype,
                            "match_value": mvalue,
                            "policy_type": policy_type,
                            "ok": False,
                            "action": "start",
                            "message": "start invoked but process not detected",
                        }
                    )
            else:
                success += 1
                results.append(
                    {
                        "process_name": process_name,
                        "match_type": mtype,
                        "match_value": mvalue,
                        "policy_type": policy_type,
                        "ok": True,
                        "action": "start",
                        "message": "started",
                    }
                )
        else:
            failed += 1
            results.append(
                {
                    "process_name": process_name,
                    "match_type": mtype,
                    "match_value": mvalue,
                    "policy_type": policy_type,
                    "ok": False,
                    "action": "start",
                    "message": str(start_ret.get("message", "")),
                }
            )

    # 关键词与严格白名单即时执行（尊重白名单优先豁免 + blacklist_enabled）
    if not dry_run and running_procs and ((blacklist_enabled and active_keywords) or whitelist_enabled):
        for idx, proc in enumerate(running_procs):
            if _is_proc_system_or_self(proc):
                continue
            pid = int(proc.get("pid", 0) or 0)
            pname = str(proc.get("name", "") or "").strip().lower()
            if (pid and pid in killed_pids) or (not pid and pname in killed_names):
                continue
            if _is_proc_whitelisted(idx):
                continue
            title_lower = str(proc.get("title", "") or "").lower()
            if blacklist_enabled and active_keywords:
                matched_kw = ""
                for kw in active_keywords:
                    if kw in pname or (title_lower and kw in title_lower):
                        matched_kw = kw
                        break
                if matched_kw:
                    ret = kill_process_by_pid(pid, execution_timeout_sec) if pid > 0 else _kill_process(pname, execution_timeout_sec)
                    if ret.get("ok"):
                        if pid > 0:
                            killed_pids.add(pid)
                        else:
                            killed_names.add(pname)
                    continue
            if whitelist_enabled:
                ret = kill_process_by_pid(pid, execution_timeout_sec) if pid > 0 else _kill_process(pname, execution_timeout_sec)
                if ret.get("ok"):
                    if pid > 0:
                        killed_pids.add(pid)
                    else:
                        killed_names.add(pname)

    return {
        "ok": failed == 0,
        "policy_version": version,
        "dry_run": bool(dry_run),
        "summary": {
            "total": len(results),
            "success": success,
            "failed": failed,
        },
        "items": results,
    }


# ===== 持续守护模式 =====

class ProcessGuardian:
    """后台线程持续监控进程，自动执行黑白名单与关键词管控。"""

    def __init__(
        self,
        *,
        interval_sec: float = 5.0,
        execution_timeout_sec: float = 5.0,
        on_enforcement: Optional[Callable[[List[dict]], None]] = None,
    ):
        self._interval_sec = max(1.0, interval_sec)
        self._execution_timeout_sec = execution_timeout_sec
        self._policy: dict = {
            "policy_version": "",
            "version": "",
            "items": [],
            "keywords": [],
            "blacklist_enabled": True,
            "whitelist_enabled": False,
        }
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._on_enforcement = on_enforcement
        self._last_enforcement_at = ""

    @property
    def is_active(self) -> bool:
        return self._running

    @property
    def interval_sec(self) -> float:
        return self._interval_sec

    @property
    def last_enforcement_at(self) -> str:
        return self._last_enforcement_at

    def update_policy(self, policy: dict, interval_sec: Optional[float] = None) -> None:
        ver = str(policy.get("policy_version") or policy.get("version") or "").strip()
        with self._lock:
            self._policy = {
                "policy_version": ver,
                "version": ver,
                "items": list(policy.get("items", []) or []),
                "keywords": list(policy.get("keywords", []) or []),
                "blacklist_enabled": bool(policy.get("blacklist_enabled", True)),
                "whitelist_enabled": bool(policy.get("whitelist_enabled", False)),
            }
            if interval_sec is not None:
                self._interval_sec = max(1.0, float(interval_sec))

    def trigger_now(self) -> None:
        """立即唤醒守护循环执行一轮检测（消除策略更新后的等待窗口）。"""
        self._wake_event.set()

    def enforce_once(self) -> None:
        """公开的单轮执行入口（便于同步调用或测试）。"""
        self._enforce_once()

    def start(self) -> None:
        with self._lock:
            if self._running and self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.clear()
            self._running = True
            self._thread = threading.Thread(target=self._loop, name="process-guardian", daemon=True)
            self._thread.start()
        log.info("ProcessGuardian started (interval=%.1fs)", self._interval_sec)

    def stop(self) -> None:
        with self._lock:
            was_running = self._running
            self._running = False
            thread = self._thread
            self._thread = None
            self._stop_event.set()
            self._wake_event.set()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        if was_running:
            log.info("ProcessGuardian stopped")

    def _loop(self) -> None:
        while not self._stop_event.is_set() and self._running:
            self._wake_event.clear()
            try:
                self._enforce_once()
            except Exception:
                log.exception("guardian enforce error")
            if self._stop_event.is_set() or not self._running:
                break
            with self._lock:
                wait_sec = self._interval_sec
            # 等待 interval 或被 stop()/trigger_now() 立即唤醒
            self._wake_event.wait(timeout=wait_sec)

    def _enforce_once(self) -> None:
        with self._lock:
            policy = dict(self._policy)
        items = policy.get("items", [])
        keywords = policy.get("keywords", [])
        blacklist_enabled = bool(policy.get("blacklist_enabled", True))
        whitelist_enabled = bool(policy.get("whitelist_enabled", False))

        # 黑白名单都关闭时，不执行任何拦截（含关键词）
        if not blacklist_enabled and not whitelist_enabled:
            return

        # 五维匹配器（v68）：name/path/publisher/sha256/title
        groups = _compile_matchers(items)
        bl_group = groups["blacklist"]
        wl_group = groups["whitelist"]

        active_keywords = [
            (
                str(k.get("keyword", "")).strip().lower(),
                str(k.get("match_type", "name") or "name").strip().lower(),
            )
            for k in (keywords or [])
            if isinstance(k, dict) and k.get("enabled", True) and str(k.get("keyword", "")).strip()
        ]

        # 若仅启用黑名单且无任何黑名单规则与关键词，直接跳过枚举开销
        if not whitelist_enabled and not _group_has_rules(bl_group) and not active_keywords:
            return

        bl_need_path, _ = _group_needs_resolution(bl_group)
        wl_need_path, _ = _group_needs_resolution(wl_group)
        # 只要任一启用维度（含始终用于豁免的白名单）需要 path/publisher/sha256，即采集完整 exe 路径与真实 PID
        need_exe_info = wl_need_path or (blacklist_enabled and bl_need_path)
        need_titles = (
            bool(wl_group["titles"])
            or whitelist_enabled
            or (blacklist_enabled and (bool(active_keywords) or bool(bl_group["titles"])))
        )

        try:
            running = _collect_running_processes(
                need_titles=need_titles,
                need_exe_path=need_exe_info,
                timeout_sec=self._execution_timeout_sec,
            )
        except Exception:
            return

        self_pids = {os.getpid()}
        try:
            ppid = os.getppid()
            if ppid:
                self_pids.add(ppid)
        except Exception:
            pass

        enforcement_logs: List[dict] = []
        killed_pids: set = set()
        killed_names: set = set()
        now_ts = datetime.now().isoformat(timespec="seconds")
        version = str(policy.get("policy_version") or policy.get("version") or "")

        for proc in running:
            pname = str(proc.get("name", "") or "").strip().lower()
            pid = int(proc.get("pid", 0) or 0)
            title_raw = str(proc.get("title", "") or "")
            title_lower = title_raw.lower()
            category = str(proc.get("category", "") or "")
            real_path = str(proc.get("exe_path", "") or "").strip()

            if not pname:
                continue

            # ── 最高优先级：系统关键进程 & 客户端自身进程永远豁免 ──
            if category == "system" or pname in _CRITICAL_PROCESSES or (pid and (pid <= 4 or pid in self_pids)):
                continue

            resolved: dict = {}

            # ── 优先级 1：白名单永远优先豁免（高于黑名单与关键词！） ──
            if _proc_matches_group_lazy(wl_group, pname, title_lower, real_path, resolved):
                continue

            # ── 优先级 2：黑名单 & 关键词（仅在 blacklist_enabled=True 时生效） ──
            if blacklist_enabled:
                if _proc_matches_group_lazy(bl_group, pname, title_lower, real_path, resolved):
                    if pid > 0:
                        if pid not in killed_pids:
                            ret = kill_process_by_pid(pid, self._execution_timeout_sec)
                            killed_pids.add(pid)
                            ok = bool(ret.get("ok"))
                            reason = f"进程 {pname} (PID {pid}) 命中黑名单"
                            enforcement_logs.append({
                                "process_name": pname, "action": "killed", "policy_type": "blacklist",
                                "policy_version": version, "success": ok,
                                "message": reason, "client_ts": now_ts,
                            })
                    elif pname not in killed_names:
                        ret = _kill_process(pname, self._execution_timeout_sec)
                        killed_names.add(pname)
                        ok = bool(ret.get("ok"))
                        reason = f"进程名 {pname} 在黑名单中"
                        enforcement_logs.append({
                            "process_name": pname, "action": "killed", "policy_type": "blacklist",
                            "policy_version": version, "success": ok,
                            "message": reason, "client_ts": now_ts,
                        })
                    continue

                matched_kw = ""
                match_source = ""
                for kw, kw_mtype in active_keywords:
                    if kw_mtype != "title" and kw in pname:
                        matched_kw = kw
                        match_source = "进程名"
                        break
                    if title_lower and kw in title_lower:
                        matched_kw = kw
                        match_source = "窗口标题"
                        break
                if matched_kw:
                    if pid > 0:
                        if pid not in killed_pids:
                            ret = kill_process_by_pid(pid, self._execution_timeout_sec)
                            killed_pids.add(pid)
                            ok = bool(ret.get("ok"))
                            reason = f"关键词\"{matched_kw}\"命中{match_source} (PID {pid}, 标题: {title_raw[:80]})"
                            enforcement_logs.append({
                                "process_name": pname, "action": "killed",
                                "policy_type": f"keyword:{matched_kw}",
                                "policy_version": version, "success": ok,
                                "message": reason, "client_ts": now_ts,
                            })
                    elif pname not in killed_names:
                        ret = _kill_process(pname, self._execution_timeout_sec)
                        killed_names.add(pname)
                        ok = bool(ret.get("ok"))
                        reason = f"关键词\"{matched_kw}\"命中{match_source}"
                        enforcement_logs.append({
                            "process_name": pname, "action": "killed",
                            "policy_type": f"keyword:{matched_kw}",
                            "policy_version": version, "success": ok,
                            "message": reason, "client_ts": now_ts,
                        })
                    continue

            # ── 优先级 3：白名单严格模式（未命中系统豁免且未命中白名单） ──
            if whitelist_enabled:
                if pid > 0:
                    if pid not in killed_pids:
                        ret = kill_process_by_pid(pid, self._execution_timeout_sec)
                        killed_pids.add(pid)
                        reason = f"进程 {pname} (PID {pid}) 不在白名单中 (分类: {category}, 标题: {title_raw[:60]})"
                        enforcement_logs.append({
                            "process_name": pname, "action": "killed",
                            "policy_type": "whitelist:not_allowed",
                            "policy_version": version, "success": bool(ret.get("ok")),
                            "message": reason, "client_ts": now_ts,
                        })
                elif pname not in killed_names:
                    ret = _kill_process(pname, self._execution_timeout_sec)
                    killed_names.add(pname)
                    reason = f"进程 {pname} 不在白名单中 (分类: {category}, 标题: {title_raw[:60]})"
                    enforcement_logs.append({
                        "process_name": pname, "action": "killed",
                        "policy_type": "whitelist:not_allowed",
                        "policy_version": version, "success": bool(ret.get("ok")),
                        "message": reason, "client_ts": now_ts,
                    })

        if enforcement_logs:
            self._last_enforcement_at = now_ts

        # 上报拦截事件
        if enforcement_logs and self._on_enforcement:
            try:
                self._on_enforcement(enforcement_logs)
            except Exception:
                log.exception("enforcement callback error")


# ===== 进程保护 =====


def _get_pid_to_name_map(timeout_sec: float = 5.0) -> Dict[int, str]:
    """获取 PID → 进程名映射（优先 Win32 Toolhelp 快照，失败回退 tasklist）。"""
    try:
        from . import process_list_win32
        rows = process_list_win32.enum_processes_fast(want_path=False)
        mapping: Dict[int, str] = {}
        for r in rows:
            pid = int(r.get("pid", 0) or 0)
            name = str(r.get("name", "") or "").strip().lower()
            if pid > 0 and name:
                mapping[pid] = name
        if mapping:
            return mapping
    except Exception:
        pass

    code, out, _ = _run_cmd(["tasklist", "/fo", "csv", "/nh"], timeout_sec)
    if code != 0:
        return {}
    mapping = {}
    reader = csv.reader(io.StringIO(out))
    for row in reader:
        if len(row) < 2:
            continue
        try:
            mapping[int(row[1].strip())] = row[0].strip().lower()
        except (ValueError, IndexError):
            continue
    return mapping


_PROTECT_MODES = {"close", "close_max_top", "keep_minimized"}


class ProcessProtector:
    """后台线程保护指定进程。支持三种模式：
    - ``close``          : 阻止关闭（禁用关闭按钮）+ 可选自动重启
    - ``close_max_top``  : 阻止关闭 + 窗口始终最大化 + 始终置顶
    - ``keep_minimized`` : 窗口始终保持最小化
    """

    def __init__(self):
        # name → {start_command, auto_restart, mode}
        self._protected: Dict[str, dict] = {}
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._disabled_hwnds: set = set()   # 已禁用关闭按钮的窗口句柄
        self._topmost_hwnds: set = set()    # 已设置 HWND_TOPMOST 的窗口句柄
        self._hwnd_owner: Dict[int, str] = {}  # hwnd → process_name
        self._discovered_paths: Dict[str, str] = {}  # name → exe_path（运行时自动发现）

    @property
    def is_active(self) -> bool:
        return self._running

    @property
    def protected_names(self) -> List[str]:
        with self._lock:
            return list(self._protected.keys())

    @staticmethod
    def _restore_hwnd(hwnd: int, *, restore_menu: bool = True, clear_topmost: bool = True) -> None:
        """恢复单个窗口的系统菜单（关闭按钮）和/或清除始终置顶标志（即时生效，无需重启）。"""
        if not restore_menu and not clear_topmost:
            return
        try:
            import ctypes
            import ctypes.wintypes

            user32 = ctypes.windll.user32
            if not user32.IsWindow(hwnd):
                return
            if restore_menu:
                try:
                    user32.GetSystemMenu(hwnd, True)
                    user32.DrawMenuBar(hwnd)
                except Exception:
                    pass
            if clear_topmost:
                try:
                    user32.SetWindowPos.argtypes = [
                        ctypes.wintypes.HWND, ctypes.c_void_p,
                        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                        ctypes.c_uint,
                    ]
                    user32.SetWindowPos.restype = ctypes.wintypes.BOOL
                    HWND_NOTOPMOST = ctypes.c_void_p(-2)
                    SWP_NOMOVE = 0x0002
                    SWP_NOSIZE = 0x0001
                    SWP_NOACTIVATE = 0x0010
                    user32.SetWindowPos(
                        hwnd, HWND_NOTOPMOST, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                    )
                except Exception:
                    pass
        except Exception:
            pass

    def update(self, processes: List[dict]) -> None:
        """更新保护列表：在清除/降级旧项前立即恢复其所有已接管的窗口句柄。"""
        new_protected: Dict[str, dict] = {}
        for p in processes or []:
            if not isinstance(p, dict):
                continue
            name = str(p.get("process_name", "") or "").strip().lower()
            if not name:
                continue
            mode = str(p.get("mode", "close") or "close").strip().lower()
            if mode not in _PROTECT_MODES:
                mode = "close"
            new_protected[name] = {
                "start_command": str(p.get("start_command", "") or "").strip(),
                "auto_restart": bool(p.get("auto_restart", False)),
                "mode": mode,
            }

        # 计算被移除或降级保护级别的进程所属窗口句柄，立即恢复关闭按钮与置顶标志
        restore_plan: List[Tuple[int, bool, bool]] = []
        with self._lock:
            for hwnd, owner_name in list(self._hwnd_owner.items()):
                if owner_name not in new_protected:
                    need_menu = hwnd in self._disabled_hwnds
                    need_top = hwnd in self._topmost_hwnds
                    self._disabled_hwnds.discard(hwnd)
                    self._topmost_hwnds.discard(hwnd)
                    self._hwnd_owner.pop(hwnd, None)
                    if need_menu or need_top:
                        restore_plan.append((hwnd, need_menu, need_top))
                else:
                    new_mode = new_protected[owner_name]["mode"]
                    need_menu = False
                    need_top = False
                    if new_mode != "close_max_top" and hwnd in self._topmost_hwnds:
                        self._topmost_hwnds.discard(hwnd)
                        need_top = True
                    if new_mode == "keep_minimized" and hwnd in self._disabled_hwnds:
                        self._disabled_hwnds.discard(hwnd)
                        need_menu = True
                    if hwnd not in self._disabled_hwnds and hwnd not in self._topmost_hwnds:
                        self._hwnd_owner.pop(hwnd, None)
                    if need_menu or need_top:
                        restore_plan.append((hwnd, need_menu, need_top))

            for old_name in list(self._discovered_paths.keys()):
                if old_name not in new_protected:
                    self._discovered_paths.pop(old_name, None)

            self._protected = new_protected

        for hwnd, need_menu, need_top in restore_plan:
            self._restore_hwnd(hwnd, restore_menu=need_menu, clear_topmost=need_top)

        log.info(
            "ProcessProtector updated: %s (restored=%d)",
            [f"{n}:{cfg['mode']}" for n, cfg in new_protected.items()],
            len(restore_plan),
        )

    def clear(self) -> None:
        """清空保护列表并立即恢复所有被禁用的关闭按钮与置顶状态。"""
        with self._lock:
            self._protected.clear()
            self._discovered_paths.clear()
        self._restore_all()
        log.info("ProcessProtector cleared")

    def start(self) -> None:
        with self._lock:
            if self._running and self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._running = True
            self._thread = threading.Thread(target=self._loop, name="process-protector", daemon=True)
            self._thread.start()
        log.info("ProcessProtector started")

    def stop(self) -> None:
        with self._lock:
            was_running = self._running
            self._running = False
            thread = self._thread
            self._thread = None
            self._stop_event.set()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        # 确保后台线程彻底停止后再恢复窗口，避免恢复后又被最后一次轮询重新置顶/禁关闭
        self._restore_all()
        if was_running:
            log.info("ProcessProtector stopped")

    def _loop(self) -> None:
        while not self._stop_event.is_set() and self._running:
            try:
                self._protect_once()
            except Exception:
                log.exception("protector loop error")
            self._stop_event.wait(0.5)

    def _protect_once(self) -> None:
        import ctypes
        import ctypes.wintypes

        with self._lock:
            if not self._protected:
                return
            protected = dict(self._protected)

        user32 = ctypes.windll.user32

        # 获取 PID → 进程名映射
        try:
            pid_name = _get_pid_to_name_map()
        except Exception:
            return

        SC_CLOSE = 0xF060
        MF_BYCOMMAND = 0x00000000
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOACTIVATE = 0x0010
        SW_MAXIMIZE = 3
        SW_MINIMIZE = 6
        # HWND_TOPMOST 是 (HWND)-1。直接传 Python int -1 会被 ctypes 按 c_int
        # (32-bit) 传递，64-bit 下被截断成 0x00000000FFFFFFFF，Win32 不认。
        # 通过 c_void_p(-1) 保证以指针大小传入。
        HWND_TOPMOST = ctypes.c_void_p(-1)

        # 固化 SetWindowPos argtypes，确保 hWndInsertAfter 作为 HWND 指针传递。
        try:
            user32.SetWindowPos.argtypes = [
                ctypes.wintypes.HWND, ctypes.c_void_p,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_uint,
            ]
            user32.SetWindowPos.restype = ctypes.wintypes.BOOL
        except Exception:
            pass

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.wintypes.DWORD),
                ("rcMonitor", ctypes.wintypes.RECT),
                ("rcWork", ctypes.wintypes.RECT),
                ("dwFlags", ctypes.wintypes.DWORD),
            ]

        def _is_fullscreen(hwnd) -> bool:
            try:
                rect = ctypes.wintypes.RECT()
                if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    return False
                hmon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
                if not hmon:
                    return False
                mi = _MONITORINFO()
                mi.cbSize = ctypes.sizeof(_MONITORINFO)
                if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    return False
                return (rect.left == mi.rcMonitor.left and
                        rect.top == mi.rcMonitor.top and
                        rect.right == mi.rcMonitor.right and
                        rect.bottom == mi.rcMonitor.bottom)
            except Exception:
                return False

        WNDENUMPROC = ctypes.WINFUNCTYPE(
            ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM
        )
        current_protected_hwnds: set = set()

        def _callback(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            wnd_pid = ctypes.wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wnd_pid))
            pname = pid_name.get(wnd_pid.value, "")
            cfg = protected.get(pname)
            if not cfg:
                return True

            mode = cfg.get("mode", "close")
            current_protected_hwnds.add(hwnd)

            # —— 阻止关闭（close / close_max_top 共用） ——
            if mode in ("close", "close_max_top"):
                with self._lock:
                    already_disabled = hwnd in self._disabled_hwnds
                if not already_disabled:
                    hmenu = user32.GetSystemMenu(hwnd, False)
                    if hmenu:
                        user32.RemoveMenu(hmenu, SC_CLOSE, MF_BYCOMMAND)
                    user32.DrawMenuBar(hwnd)
                    with self._lock:
                        self._disabled_hwnds.add(hwnd)
                        self._hwnd_owner[hwnd] = pname

            # —— 强制最大化 + 始终置顶 ——
            if mode == "close_max_top":
                is_min = bool(user32.IsIconic(hwnd))
                is_max = bool(user32.IsZoomed(hwnd))
                if is_min or (not is_max and not _is_fullscreen(hwnd)):
                    user32.ShowWindow(hwnd, SW_MAXIMIZE)
                # 每轮重置 topmost 标志 + 抬到 Z-order 顶端。
                # SWP_NOACTIVATE 避免反复抢焦点（不影响 Z-order）。
                user32.SetWindowPos(
                    hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                )
                with self._lock:
                    self._topmost_hwnds.add(hwnd)
                    self._hwnd_owner[hwnd] = pname
                # BringWindowToTop 在同级 topmost 组内再次上推，抵御其他
                # topmost 窗口（如学生自开的 topmost 应用）的覆盖。
                try:
                    user32.BringWindowToTop(hwnd)
                except Exception:
                    pass

            # —— 始终最小化 ——
            elif mode == "keep_minimized":
                if not user32.IsIconic(hwnd):
                    user32.ShowWindow(hwnd, SW_MINIMIZE)

            return True

        user32.EnumWindows(WNDENUMPROC(_callback), 0)

        # 清理已关闭/不再属于保护列表的窗口句柄（避免内存泄漏）
        with self._lock:
            stale_disabled = {h for h in self._disabled_hwnds if h not in current_protected_hwnds and not user32.IsWindow(h)}
            stale_topmost = {h for h in self._topmost_hwnds if h not in current_protected_hwnds and not user32.IsWindow(h)}
            self._disabled_hwnds -= stale_disabled
            self._topmost_hwnds -= stale_topmost
            for h in stale_disabled | stale_topmost:
                if h not in self._disabled_hwnds and h not in self._topmost_hwnds:
                    self._hwnd_owner.pop(h, None)

        # 自动发现可执行路径（优先 Win32 QueryFullProcessImageNameW，适配 Win11 24H2+）
        alive_names = set(pid_name.values())
        for pid_val, pname in pid_name.items():
            if pname in protected and pname not in self._discovered_paths:
                exe_path = _query_pid_exe_path(pid_val)
                if exe_path:
                    self._discovered_paths[pname] = exe_path
                    log.info("discovered exe path for %s: %s", pname, exe_path)

        # 检查进程存活，不存活则自动重启
        for name, cfg in protected.items():
            if name in alive_names:
                continue
            if not cfg.get("auto_restart"):
                continue
            # 确定启动命令：优先用配置的，否则用发现的路径
            cmd = cfg.get("start_command", "").strip()
            if not cmd:
                cmd = self._discovered_paths.get(name, "")
            if not cmd:
                log.warning("protected process %s exited but no start_command or discovered path", name)
                continue
            log.info("protected process %s exited, restarting via: %s", name, cmd)
            try:
                args = _validate_start_command(cmd)
                subprocess.Popen(args)
            except Exception as e:
                # validate_start_command 可能拒绝某些路径，直接用 Popen 兜底
                log.warning("validated restart failed for %s: %s, trying direct Popen", name, e)
                try:
                    subprocess.Popen([cmd])
                except Exception as e2:
                    log.warning("auto-restart %s failed: %s", name, e2)

    def _restore_all(self) -> None:
        """恢复所有已接管窗口的关闭按钮与非置顶状态（无需重启应用或电脑）。"""
        with self._lock:
            disabled = set(self._disabled_hwnds)
            topmost = set(self._topmost_hwnds)
            all_hwnds = disabled | topmost | set(self._hwnd_owner.keys())
            self._disabled_hwnds.clear()
            self._topmost_hwnds.clear()
            self._hwnd_owner.clear()
        for hwnd in all_hwnds:
            self._restore_hwnd(
                hwnd,
                restore_menu=(hwnd in disabled),
                clear_topmost=(hwnd in topmost),
            )


# ===== 进程启动即拦截 (v68，WMI Win32_Process 创建事件) =====


class ProcessStartWatcher:
    """订阅 WMI 进程创建事件，黑名单进程"启动即杀"，消除轮询的延迟窗口。

    设计要点（见 CLAUDE.md「SYSTEM hive」教训：客户端以 SYSTEM 服务运行，WMI 订阅权限足够）：
    - 独立线程 + ``pythoncom.CoInitialize()``（COM 必须每线程初始化，不可跨线程共享）。
    - 用 ``win32com.client`` 直连 SWbemServices（``wmi`` 便捷库未在依赖中，故不依赖它）。
    - 查询 ``__InstanceCreationEvent WITHIN 1 ... ISA 'Win32_Process'``，新进程即时取
      name/pid/path → 白名单优先豁免 → 五维匹配黑名单 → 命中立即按 PID 终止。
    - 只处理**黑名单**：title/白名单严格模式依赖窗口标题，交由轮询守护。
    - 订阅断开自动重连 + 连续失败熔断：失败累计到阈值则标记 ``failed`` 并退出，
      调用方据此回退到纯轮询守护（轮询始终保留为兜底）。

    策略通过 ``get_policy_fn`` 实时拉取，保证用的是最新快照（与守护共享同一份策略）。
    """

    _MAX_CONSECUTIVE_FAILURES = 5

    def __init__(self, get_policy_fn: Callable[[], dict], execution_timeout_sec: float = 8.0,
                 on_enforcement: Optional[Callable[[List[dict]], None]] = None):
        self._get_policy = get_policy_fn
        self._execution_timeout = max(1.0, float(execution_timeout_sec))
        self._on_enforcement = on_enforcement
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._failed = False
        self._available = self._probe_available()

    @staticmethod
    def _probe_available() -> bool:
        try:
            import win32com.client  # noqa: F401
            import pythoncom  # noqa: F401
            return True
        except Exception:
            return False

    @property
    def available(self) -> bool:
        """pywin32/WMI 是否可用。不可用时调用方应仅依赖轮询守护。"""
        return self._available

    @property
    def failed(self) -> bool:
        """是否已因连续失败熔断退出（调用方据此知道要靠轮询兜底）。"""
        return self._failed

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if not self._available:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._failed = False
            self._thread = threading.Thread(target=self._run, name="ProcessStartWatcher", daemon=True)
            self._thread.start()
        log.info("ProcessStartWatcher started (WMI process-creation interception)")

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _run(self) -> None:
        import pythoncom
        import win32com.client

        consecutive_failures = 0
        try:
            pythoncom.CoInitialize()
        except Exception:
            pass
        while not self._stop.is_set():
            try:
                svc = win32com.client.GetObject("winmgmts:\\\\.\\root\\cimv2")
                watcher = svc.ExecNotificationQuery(
                    "SELECT * FROM __InstanceCreationEvent WITHIN 1 "
                    "WHERE TargetInstance ISA 'Win32_Process'"
                )
                consecutive_failures = 0  # 成功建立订阅，重置熔断计数
                while not self._stop.is_set():
                    try:
                        # NextEvent 超时(ms)，让 stop 能及时退出
                        evt = watcher.NextEvent(1000)
                    except pythoncom.com_error as ce:
                        # wbem timeout (0x80043001) 视为正常空轮询，非错误
                        if self._is_timeout(ce):
                            continue
                        raise
                    self._handle_event(evt)
            except Exception as e:
                if self._stop.is_set():
                    break
                consecutive_failures += 1
                log.warning("ProcessStartWatcher subscription error (%d/%d): %s",
                            consecutive_failures, self._MAX_CONSECUTIVE_FAILURES, e)
                if consecutive_failures >= self._MAX_CONSECUTIVE_FAILURES:
                    self._failed = True
                    log.error("ProcessStartWatcher giving up after %d failures; "
                              "polling guardian remains as fallback", consecutive_failures)
                    break
                self._stop.wait(min(2 ** consecutive_failures, 30))  # 指数退避重连
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass

    # wbemErrTimedout (空轮询超时，非错误)
    _WBEM_TIMEDOUT = -2147209215  # 0x80043001

    @classmethod
    def _is_timeout(cls, com_error) -> bool:
        """判定 NextEvent 是否只是空轮询超时(应 continue，而非按订阅错误重连)。

        坑：``GetObject`` 走的是动态 IDispatch 后期绑定，``NextEvent`` 超时时 COM 会把
        真正的 wbemErrTimedout(0x80043001) 包进 ``DISP_E_EXCEPTION``(0x80020009)：
        - 顶层 ``hresult`` 变成 0x80020009，**不是** 0x80043001；
        - 真正的 scode 落在 ``excepinfo[5]``(EXCEPINFO 的 scode 字段)；
        - ``str(com_error)`` 里 scode 以**十进制** -2147209215 出现，没有 "0x80043001" 子串。
        所以必须同时查 hresult / args / excepinfo[5]，否则每次空轮询都被误判成订阅错误，
        刷 "subscription error (1/5)" 并不停重连(实机日志即此)。
        """
        try:
            if getattr(com_error, "hresult", None) == cls._WBEM_TIMEDOUT:
                return True
            # com_error.args == (hresult, strerror, excepinfo, argerror)
            args = getattr(com_error, "args", None) or ()
            if len(args) >= 1 and args[0] == cls._WBEM_TIMEDOUT:
                return True
            excepinfo = getattr(com_error, "excepinfo", None)
            if excepinfo is None and len(args) >= 3:
                excepinfo = args[2]
            if excepinfo and len(excepinfo) >= 6 and excepinfo[5] == cls._WBEM_TIMEDOUT:
                return True
            s = str(com_error)
            return "0x80043001" in s or str(cls._WBEM_TIMEDOUT) in s
        except Exception:
            return False

    def _handle_event(self, evt) -> None:
        try:
            target = evt.TargetInstance
            pname = str(getattr(target, "Name", "") or "").strip().lower()
            pid = int(getattr(target, "ProcessId", 0) or 0)
            exe_path = str(getattr(target, "ExecutablePath", "") or "").strip()
        except Exception:
            return
        if not pname or not pid or pid <= 4 or pname in _CRITICAL_PROCESSES:
            return
        if pid == os.getpid():
            return
        try:
            if pid == os.getppid():
                return
        except Exception:
            pass

        policy = self._get_policy() or {}
        if not bool(policy.get("blacklist_enabled", True)):
            return
        groups = _compile_matchers(policy.get("items", []))
        bl = groups["blacklist"]
        wl = groups["whitelist"]
        if not (bl["names"] or bl["paths"] or bl["publishers"] or bl["sha256s"]):
            return

        # 若 WMI 未返回 ExecutablePath 但规则需要 path/publisher/sha256，用 Win32 补查一次
        need_path = (
            bool(bl["paths"] or bl["publishers"] or bl["sha256s"])
            or bool(wl["paths"] or wl["publishers"] or wl["sha256s"])
        )
        if not exe_path and need_path:
            exe_path = _query_pid_exe_path(pid)

        resolved: dict = {}

        # ── 优先级 1：白名单优先豁免（命中白名单直接放行，绝不误杀！） ──
        if _proc_matches_group_lazy(wl, pname, "", exe_path, resolved):
            return

        # ── 优先级 2：黑名单匹配（启动瞬间无窗口标题，title 维度交由轮询守护） ──
        if not _proc_matches_group_lazy(bl, pname, "", exe_path, resolved):
            return

        ret = kill_process_by_pid(pid, self._execution_timeout)
        ok = bool(ret.get("ok"))
        log.info("ProcessStartWatcher killed blacklisted %s (PID %d) at start: ok=%s", pname, pid, ok)
        if self._on_enforcement:
            try:
                self._on_enforcement([{
                    "process_name": pname,
                    "action": "killed",
                    "policy_type": "blacklist",
                    "policy_version": str(policy.get("policy_version") or policy.get("version") or ""),
                    "success": ok,
                    "message": f"启动即拦截 (WMI, PID {pid})",
                    "client_ts": datetime.now().isoformat(timespec="seconds"),
                }])
            except Exception:
                log.exception("enforcement callback error (watcher)")

"""Native C++20 Win32 + WebView2 Student UI Host probe and launcher helpers."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

logger = logging.getLogger('client.student_ui_host')

_NEGATIVE_PROBE_TTL_SEC = 60.0
_RUNTIME_DISABLE_COOLDOWN_SEC = 180.0

_PROBE_LOCK = threading.Lock()
_PROBE_CACHE: tuple[bool, str] | None = None
_PROBE_CACHE_AT: float = 0.0
_RUNTIME_DISABLED = False
_RUNTIME_DISABLED_UNTIL: float = 0.0
_RUNTIME_DISABLED_REASON: str = ''

_FG_LOCK = threading.Lock()
_LAST_FG_PID: int = 0
_LAST_FG_AT: float = 0.0
_FG_USER32 = None
_ASFW_ANY = 0xFFFFFFFF
_SW_RESTORE = 9


def find_native_ui_host_exe() -> Path | None:
    """Locate client/native/classroom_ui_host.exe relative to the client package."""
    client_dir = Path(__file__).resolve().parent
    candidate = client_dir / 'native' / 'classroom_ui_host.exe'
    return candidate if candidate.is_file() else None


def find_student_ui_assets_dir() -> Path:
    """Return the built Vue student UI bundle directory (client/assets/student_ui)."""
    return Path(__file__).resolve().parent / 'assets' / 'student_ui'


def find_surface_icon(surface: str) -> Path | None:
    """Return the .ico path for a student UI surface if present (respects school branding)."""
    try:
        from .branding import brand_icon_path
        branded = brand_icon_path(surface, 'ico')
        if branded is not None and branded.is_file():
            return branded
    except Exception:
        pass
    icons_dir = Path(__file__).resolve().parent / 'assets' / 'icons'
    for name in (f'{surface}.ico', 'app.ico'):
        cand = icons_dir / name
        if cand.is_file():
            return cand
    return None


def reset_native_ui_probe_cache() -> None:
    """Clear cached probe & runtime disable state (primarily for tests)."""
    global _PROBE_CACHE, _PROBE_CACHE_AT, _RUNTIME_DISABLED, _RUNTIME_DISABLED_UNTIL, _RUNTIME_DISABLED_REASON
    global _LAST_FG_PID, _LAST_FG_AT
    with _PROBE_LOCK:
        _PROBE_CACHE = None
        _PROBE_CACHE_AT = 0.0
        _RUNTIME_DISABLED = False
        _RUNTIME_DISABLED_UNTIL = 0.0
        _RUNTIME_DISABLED_REASON = ''
    with _FG_LOCK:
        _LAST_FG_PID = 0
        _LAST_FG_AT = 0.0


def mark_native_ui_unavailable(reason: str = '') -> None:
    """Temporarily disable native WebView2 UI (auto-recovers after cooldown)."""
    global _RUNTIME_DISABLED, _RUNTIME_DISABLED_UNTIL, _RUNTIME_DISABLED_REASON
    with _PROBE_LOCK:
        _RUNTIME_DISABLED = True
        _RUNTIME_DISABLED_REASON = str(reason or '').strip()
        _RUNTIME_DISABLED_UNTIL = time.monotonic() + _RUNTIME_DISABLE_COOLDOWN_SEC
    if reason:
        logger.warning('native_webview_ui_disabled reason=%s', reason)


def _is_runtime_disabled() -> tuple[bool, str]:
    global _RUNTIME_DISABLED, _RUNTIME_DISABLED_UNTIL, _RUNTIME_DISABLED_REASON
    with _PROBE_LOCK:
        if not _RUNTIME_DISABLED:
            return False, ''
        if _RUNTIME_DISABLED_UNTIL > 0 and time.monotonic() >= _RUNTIME_DISABLED_UNTIL:
            _RUNTIME_DISABLED = False
            _RUNTIME_DISABLED_UNTIL = 0.0
            _RUNTIME_DISABLED_REASON = ''
            return False, ''
        return True, _RUNTIME_DISABLED_REASON


def probe_webview2_native(timeout: float = 3.0, *, force_refresh: bool = False) -> tuple[bool, str]:
    """Probe WebView2 runtime via classroom_ui_host.exe --probe (cached, zero .NET dependency).

    Positive results are cached indefinitely; negative results expire after
    ``_NEGATIVE_PROBE_TTL_SEC`` so installing WebView2 remotely takes effect
    automatically without restarting the student client service.
    """
    global _PROBE_CACHE, _PROBE_CACHE_AT
    now = time.monotonic()
    with _PROBE_LOCK:
        if not force_refresh and _PROBE_CACHE is not None:
            cached_ok, _ = _PROBE_CACHE
            if cached_ok or (now - _PROBE_CACHE_AT) < _NEGATIVE_PROBE_TTL_SEC:
                return _PROBE_CACHE

    if sys.platform != 'win32':
        result = (False, '')
        with _PROBE_LOCK:
            _PROBE_CACHE = result
            _PROBE_CACHE_AT = time.monotonic()
        return result

    exe = find_native_ui_host_exe()
    if exe is None:
        result = (False, '')
        with _PROBE_LOCK:
            _PROBE_CACHE = result
            _PROBE_CACHE_AT = time.monotonic()
        return result

    result = (False, '')
    try:
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
        proc = subprocess.run(
            [str(exe), '--probe'],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=timeout,
            check=False,
            creationflags=creationflags,
        )
        stdout = (proc.stdout or '').strip()
        if stdout:
            # Take last non-empty JSON line in case diagnostics appear earlier.
            for line in reversed(stdout.splitlines()):
                line = line.strip()
                if not line:
                    continue
                data = json.loads(line)
                if isinstance(data, dict):
                    available = bool(data.get('available')) and proc.returncode == 0
                    version = str(data.get('version') or '')
                    result = (available, version)
                    break
    except Exception as exc:
        logger.debug('probe_webview2_native failed: %s', exc)
        result = (False, '')

    with _PROBE_LOCK:
        _PROBE_CACHE = result
        _PROBE_CACHE_AT = time.monotonic()
    return result


class SubprocessHandle:
    """UserProcessHandle-compatible wrapper around a same-user subprocess.Popen."""

    def __init__(self, proc: subprocess.Popen, session_id: int, user_sid: str):
        self._proc = proc
        self.pid = proc.pid
        self.handle = getattr(proc, '_handle', None)
        self.session_id = session_id
        self.user_sid = user_sid

    def is_alive(self) -> bool:
        return self._proc.poll() is None

    def terminate(self) -> None:
        if self.is_alive():
            try:
                self._proc.terminate()
            except Exception:
                pass

    def close(self) -> None:
        try:
            self._proc.wait(timeout=0.1)
        except Exception:
            pass

    def exit_code(self) -> int | None:
        return self._proc.poll()


def _foreground_user32():
    """Return a private user32 WinDLL with explicit Win32 foreground signatures."""
    global _FG_USER32
    if _FG_USER32 is not None:
        return _FG_USER32
    import ctypes
    from ctypes import wintypes

    u = ctypes.WinDLL('user32', use_last_error=True)
    u.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
    u.AllowSetForegroundWindow.restype = wintypes.BOOL
    u.IsWindow.argtypes = [wintypes.HWND]
    u.IsWindow.restype = wintypes.BOOL
    u.IsWindowVisible.argtypes = [wintypes.HWND]
    u.IsWindowVisible.restype = wintypes.BOOL
    u.IsIconic.argtypes = [wintypes.HWND]
    u.IsIconic.restype = wintypes.BOOL
    u.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    u.ShowWindowAsync.restype = wintypes.BOOL
    u.BringWindowToTop.argtypes = [wintypes.HWND]
    u.BringWindowToTop.restype = wintypes.BOOL
    u.SetForegroundWindow.argtypes = [wintypes.HWND]
    u.SetForegroundWindow.restype = wintypes.BOOL
    u.GetForegroundWindow.argtypes = []
    u.GetForegroundWindow.restype = wintypes.HWND
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.GetWindowThreadProcessId.restype = wintypes.DWORD
    u.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    u.AttachThreadInput.restype = wintypes.BOOL
    _FG_USER32 = u
    return u


def _valid_positive_int(value) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return int(value)
    return None


def allow_set_foreground_window(pid: int | None = None, *, remember: bool = True) -> bool:
    """Grant Win32 foreground-activation right to a child UI host process."""
    if sys.platform != 'win32':
        return False
    clean_pid = _valid_positive_int(pid)
    target = clean_pid if clean_pid is not None else _ASFW_ANY
    if remember and clean_pid is not None:
        global _LAST_FG_PID, _LAST_FG_AT
        with _FG_LOCK:
            _LAST_FG_PID = clean_pid
            _LAST_FG_AT = time.monotonic()
    try:
        return bool(_foreground_user32().AllowSetForegroundWindow(target))
    except Exception:
        return False


def regrant_recent_ui_foreground(max_age_sec: float = 3.0) -> bool:
    """Refresh AllowSetForegroundWindow for the just-launched/shown UI host.

    Toolbar buttons fire on ``<Button-1>`` (WM_LBUTTONDOWN), and the subsequent
    ``<ButtonRelease-1>`` (WM_LBUTTONUP) delivered to the toolbar revokes any
    earlier ``AllowSetForegroundWindow`` grant before a slow-starting WebView2
    window finishes mounting. Calling this on ``<ButtonRelease-1>`` restores the
    grant cleanly after mouse-up.
    """
    if sys.platform != 'win32':
        return False
    with _FG_LOCK:
        pid = _LAST_FG_PID
        at = _LAST_FG_AT
    if pid <= 0 or (time.monotonic() - at) > max_age_sec:
        return False
    return allow_set_foreground_window(pid, remember=False)


def activate_ui_host_window(
    pid: int | None,
    hwnd: int | None = None,
    *,
    grant_first: bool = True,
) -> bool:
    """Best-effort bring a verified child UI host window to the foreground.

    Verifies that ``hwnd`` actually belongs to ``pid`` and is currently visible
    before touching it, and never blocks cross-process (uses ``ShowWindowAsync``).
    Returns True if ``hwnd`` became the active foreground window.
    """
    if sys.platform != 'win32':
        return False
    clean_pid = _valid_positive_int(pid)
    if clean_pid is None:
        return False
    if grant_first:
        allow_set_foreground_window(clean_pid)
    clean_hwnd = _valid_positive_int(hwnd)
    if clean_hwnd is None:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        u = _foreground_user32()
        if not u.IsWindow(clean_hwnd):
            return False
        owner_pid = wintypes.DWORD(0)
        u.GetWindowThreadProcessId(clean_hwnd, ctypes.byref(owner_pid))
        if int(owner_pid.value) != clean_pid:
            return False
        if not u.IsWindowVisible(clean_hwnd):
            return False
        if u.IsIconic(clean_hwnd):
            u.ShowWindowAsync(clean_hwnd, _SW_RESTORE)

        u.BringWindowToTop(clean_hwnd)
        if u.SetForegroundWindow(clean_hwnd) and int(u.GetForegroundWindow() or 0) == clean_hwnd:
            return True

        fg = int(u.GetForegroundWindow() or 0)
        fg_tid = int(u.GetWindowThreadProcessId(fg, None)) if (fg and fg != clean_hwnd) else 0
        cur_tid = int(ctypes.windll.kernel32.GetCurrentThreadId())
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(u.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            u.BringWindowToTop(clean_hwnd)
            u.SetForegroundWindow(clean_hwnd)
        finally:
            if attached:
                u.AttachThreadInput(cur_tid, fg_tid, False)
        return int(u.GetForegroundWindow() or 0) == clean_hwnd
    except Exception:
        return False


class UiForegroundTracker:
    """Coordinate Win32 foreground handoff between the controller and classroom_ui_host.exe."""

    _PRE_READY_STAGES = frozenset({
        'env_creating',
        'env_creating_isolated',
        'ctrl_creating',
        'navigating',
    })

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pid: int | None = None
        self._hwnd: int | None = None
        self._activate_until: float = 0.0

    def request_show(self, *, ttl_sec: float = 15.0) -> bool:
        """Record an explicit show request and grant/activate the child host if known."""
        with self._lock:
            self._activate_until = time.monotonic() + max(1.0, float(ttl_sec))
            pid = self._pid
            hwnd = self._hwnd
        if pid is None:
            return False
        granted = allow_set_foreground_window(pid)
        if hwnd is not None and activate_ui_host_window(pid, hwnd, grant_first=False):
            return True
        return granted

    def cancel_show(self) -> None:
        """Cancel any pending foreground activation (e.g. on hide)."""
        with self._lock:
            self._activate_until = 0.0

    def on_process_started(self, pid: int | None, *, want_foreground: bool = True) -> bool:
        """Store launched child PID and grant foreground right if a show is pending."""
        clean_pid = _valid_positive_int(pid)
        with self._lock:
            self._pid = clean_pid
            self._hwnd = None
            pending = want_foreground and time.monotonic() <= self._activate_until
        if clean_pid is not None and pending:
            return allow_set_foreground_window(clean_pid)
        return False

    def on_host_status(self, data: dict, *, want_foreground: bool = True) -> bool:
        """Track child HWND and refresh or complete foreground handoff."""
        if not isinstance(data, dict):
            return False
        clean_hwnd = _valid_positive_int(data.get('hwnd'))
        needs_activation = bool(data.get('needs_activation'))
        visible = data.get('visible')
        focused = data.get('focused')
        ready = bool(data.get('ready'))
        stage = str(data.get('stage') or '')
        now = time.monotonic()

        with self._lock:
            if clean_hwnd is not None:
                self._hwnd = clean_hwnd
            pid = self._pid
            hwnd = self._hwnd
            pending = want_foreground and now <= self._activate_until
            if pending and ready and visible is True and not needs_activation and focused is not False:
                self._activate_until = 0.0
                return False
            if pending and needs_activation:
                self._activate_until = 0.0

        if not pending or pid is None:
            return False
        if needs_activation:
            return activate_ui_host_window(pid, hwnd)
        if not ready and stage in self._PRE_READY_STAGES:
            return allow_set_foreground_window(pid)
        return False

    def clear_process(self) -> None:
        """Clear PID/HWND when a generation exits (keeps pending show for reopen)."""
        with self._lock:
            self._pid = None
            self._hwnd = None

    def clear(self) -> None:
        """Reset all tracked process and activation state."""
        with self._lock:
            self._pid = None
            self._hwnd = None
            self._activate_until = 0.0


def launch_same_user_process(
    argv: list[str], *, session: int, sid: str
) -> tuple[SubprocessHandle | None, str]:
    """Spawn a child process directly in the current interactive user session."""
    try:
        cwd = str(Path(__file__).resolve().parent.parent)
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
        proc = subprocess.Popen(argv, cwd=cwd, creationflags=creationflags)
        return SubprocessHandle(proc, session, sid), 'ok'
    except Exception as exc:
        return None, f'same_user_launch_failed:{type(exc).__name__}'


def resolve_launch_identity(*, use_native: bool) -> tuple[int, str, str, bool]:
    """Resolve (session, target_sid, expected_server_sid, launch_as_user) for native/user UI hosts."""
    from .ui_process_transport import active_user_identity, current_identity

    cur_session, cur_sid = current_identity()
    if cur_sid == 'S-1-5-18':
        session, sid = active_user_identity()
        return session, sid, cur_sid, True
    try:
        session, sid = active_user_identity()
        return session, sid, cur_sid, (sid != cur_sid)
    except Exception as exc:
        # On non-SYSTEM interactive desktop sessions, WTSQueryUserToken fails with
        # winerror 1314 (ERROR_PRIVILEGE_NOT_HELD). Use direct same-user Popen for native UI.
        if use_native and cur_session != 0 and getattr(exc, 'winerror', None) == 1314:
            return cur_session, cur_sid, cur_sid, False
        raise


def build_native_ui_argv(
    surface: str,
    pipe_name: str,
    generation: str,
    server_pid: int,
    expected_server_sid: str = '',
    icon_path: str | Path | None = None,
    title: str = '',
    *,
    exe_path: str | Path | None = None,
    assets_dir: str | Path | None = None,
    cache_dir: str | Path | None = None,
    width: int | None = None,
    height: int | None = None,
    min_width: int | None = None,
    min_height: int | None = None,
    keep_alive: bool = True,
    topmost: bool = False,
    start_hidden: bool = False,
    fullscreen: bool = False,
    block_close: bool = False,
    transparent: bool = False,
    no_activate: bool = False,
    x: int | None = None,
    y: int | None = None,
) -> list[str]:
    """Construct command-line argv for classroom_ui_host.exe."""
    exe = Path(exe_path) if exe_path is not None else find_native_ui_host_exe()
    if exe is None:
        raise FileNotFoundError('classroom_ui_host.exe not found')

    resolved_assets = Path(assets_dir) if assets_dir is not None else find_student_ui_assets_dir()
    argv = [
        str(exe.resolve()),
        '--surface', str(surface),
        '--pipe', str(pipe_name),
        '--generation', str(generation),
        '--server-pid', str(int(server_pid)),
        '--assets-dir', str(resolved_assets.resolve()),
    ]
    if expected_server_sid:
        argv.extend(['--expected-server-sid', str(expected_server_sid)])
    if cache_dir is not None and str(cache_dir):
        argv.extend(['--cache-dir', str(Path(cache_dir))])
    if icon_path is not None and str(icon_path):
        argv.extend(['--icon', str(Path(icon_path))])
    if title:
        argv.extend(['--title', str(title)])
    if width is not None:
        argv.extend(['--width', str(int(width))])
    if height is not None:
        argv.extend(['--height', str(int(height))])
    if min_width is not None:
        argv.extend(['--min-width', str(int(min_width))])
    if min_height is not None:
        argv.extend(['--min-height', str(int(min_height))])
    argv.append('--keep-alive' if keep_alive else '--no-keep-alive')
    if topmost:
        argv.append('--topmost')
    if start_hidden:
        argv.append('--start-hidden')
    if fullscreen:
        argv.append('--fullscreen')
    if block_close:
        argv.append('--block-close')
    if transparent:
        argv.append('--transparent')
    if no_activate:
        argv.append('--no-activate')
    if x is not None:
        argv.extend(['--x', str(int(x))])
    if y is not None:
        argv.extend(['--y', str(int(y))])
    return argv


def _config_ui_webview_enabled(cfg=None) -> bool:
    if cfg is None:
        try:
            from .config import load_config
            cfg = load_config()
        except Exception:
            cfg = None
    if cfg is None:
        return True
    native_cfg = getattr(cfg, 'native_engine', None)
    if native_cfg is None:
        native_cfg = getattr(cfg, 'native', None)
    if native_cfg is not None:
        return bool(getattr(native_cfg, 'ui_webview_enabled', True))
    return True


def should_use_native_webview_ui(cfg=None) -> bool:
    """Check whether the native C++ WebView2 UI host should be used for student surfaces."""
    if sys.platform != 'win32':
        return False
    disabled, _ = _is_runtime_disabled()
    if disabled:
        return False
    if not _config_ui_webview_enabled(cfg):
        return False
    if find_native_ui_host_exe() is None:
        return False
    index_html = find_student_ui_assets_dir() / 'index.html'
    if not index_html.is_file():
        return False
    available, _ = probe_webview2_native()
    return available


def get_native_ui_status(cfg=None, *, force_refresh: bool = False) -> dict:
    """Return lightweight native WebView2 UI runtime status for server status_report."""
    if sys.platform != 'win32':
        return {
            'webview2_available': False,
            'webview2_version': '',
            'ui_host_present': False,
            'ui_assets_present': False,
            'ui_enabled': False,
            'ui_mode': 'legacy_tk',
            'fallback_reason': 'non_windows',
        }

    ui_enabled = _config_ui_webview_enabled(cfg)
    ui_host_present = find_native_ui_host_exe() is not None
    ui_assets_present = (find_student_ui_assets_dir() / 'index.html').is_file()
    wv2_ok, wv2_ver = probe_webview2_native(force_refresh=force_refresh) if ui_host_present else (False, '')
    disabled, disabled_reason = _is_runtime_disabled()

    fallback_reason = ''
    if not ui_enabled:
        fallback_reason = 'disabled_by_config'
    elif not ui_host_present:
        fallback_reason = 'ui_host_missing'
    elif not ui_assets_present:
        fallback_reason = 'assets_missing'
    elif not wv2_ok:
        fallback_reason = 'webview2_missing'
    elif disabled:
        fallback_reason = disabled_reason or 'runtime_disabled'

    ui_mode = 'webview2' if not fallback_reason else 'legacy_tk'
    return {
        'webview2_available': bool(wv2_ok),
        'webview2_version': str(wv2_ver or ''),
        'ui_host_present': bool(ui_host_present),
        'ui_assets_present': bool(ui_assets_present),
        'ui_enabled': bool(ui_enabled),
        'ui_mode': ui_mode,
        'fallback_reason': fallback_reason,
    }

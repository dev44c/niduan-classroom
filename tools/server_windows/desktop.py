from __future__ import annotations
import ctypes
import ipaddress
import json
import os
from pathlib import Path
import queue
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import webbrowser

from .paths import config, control_dir
from .state import read_state


def management_url(value: dict) -> str:
    server = value.get('server', {})
    port = int(server.get('port', 8080))
    if not 1 <= port <= 65535:
        raise ValueError('服务端端口必须在 1–65535 之间')
    host = str(server.get('host') or '127.0.0.1')
    if host in ('0.0.0.0', '::'):
        host = '127.0.0.1' if host == '0.0.0.0' else '::1'
    if host != 'localhost':
        ipaddress.ip_address(host)  # no URI/script injection through the configuration
    if ':' in host:
        host = '[' + host + ']'
    scheme = 'https' if server.get('ssl_certfile') and server.get('ssl_keyfile') else 'http'
    return f'{scheme}://{host}:{port}'


def notification_event(previous: dict, current: dict) -> dict | None:
    status = current.get('status')
    if status not in ('ready', 'failed'):
        return None
    if previous.get('status') == status and (status == 'failed' or previous.get('instance') == current.get('instance')):
        return None
    return {'title': '拟端电子教室服务端', 'body': '服务端已启动' if status == 'ready' else '服务端启动失败，请查看诊断日志。'}


def _probe_http_ready(url: str, timeout: float = 1.0) -> bool:
    context = ssl._create_unverified_context()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=context),
    )
    try:
        with opener.open(url + '/api/system/restart-status', timeout=timeout) as response:
            data = json.loads(response.read(16384))
        return data.get('ok') is True and bool(data.get('instance_id'))
    except (OSError, ValueError):
        return False


def is_server_ready(root: Path, url: str | None = None) -> bool:
    from .supervisor import probe, verified_process
    target_url = url or management_url(config(root))
    state = read_state(root)
    if verified_process(state.get('pid', 0), state.get('created', 0)) and probe(root, state['pid'], state['launched']):
        return True
    return _probe_http_ready(target_url, timeout=1.0)


def _is_supervisor_starting(root: Path) -> bool:
    from .supervisor import verified_process
    state = read_state(root)
    return (
        state.get('status') == 'starting'
        and verified_process(state.get('supervisor_pid', 0), state.get('supervisor_created', 0)) is not None
    )


def _request_trigger_start(root: Path) -> tuple[str, str]:
    """Ensure server startup is triggered. Returns ('ok'|'cancelled'|'error', detail)."""
    if _is_supervisor_starting(root):
        return ('ok', '')
    if os.name != 'nt' or ctypes.windll.shell32.IsUserAnAdmin():
        try:
            from .install import trigger_server_start
            trigger_server_start(root)
            return ('ok', '')
        except Exception as exc:
            return ('error', str(exc))
    import win32api
    import win32com.shell.shell as shell
    import win32con
    import win32event
    import win32process
    logs = Path(tempfile.gettempdir()) / 'ClassroomControl-Setup'
    logs.mkdir(parents=True, exist_ok=True)
    log_file = logs / f'desktop-start-{os.getpid()}.log'
    script = root / 'tools/server_manage.py'
    params = subprocess.list2cmdline([str(script), 'trigger-start', '--root', str(root), '--log', str(log_file)])
    python_exe = root / 'runtime/pythonw.exe'
    if not python_exe.is_file():
        python_exe = Path(sys.executable)
    try:
        info = shell.ShellExecuteEx(
            fMask=0x40,
            lpVerb='runas',
            lpFile=str(python_exe),
            lpParameters=params,
            nShow=win32con.SW_HIDE,
        )
    except Exception as exc:
        if getattr(exc, 'winerror', None) == 1223:
            return ('cancelled', '')
        return ('error', f'无法请求管理员权限启动服务端：{exc}')
    handle = info['hProcess']
    try:
        win32event.WaitForSingleObject(handle, 30000)
        code = win32process.GetExitCodeProcess(handle)
    finally:
        win32api.CloseHandle(handle)
    if code != 0:
        detail = ''
        if log_file.is_file():
            lines = [ln.strip() for ln in log_file.read_text(encoding='utf-8', errors='replace').splitlines() if ln.strip()]
            if lines:
                detail = lines[-1]
        return ('error', detail or f'启动服务端失败（退出码 {code}）')
    return ('ok', '')


def _apply_dark_titlebar(win) -> None:
    if os.name != 'nt':
        return
    def _on_map(_event=None):
        try:
            hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
            value = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
        except Exception:
            pass
    try:
        win.bind('<Map>', _on_map, add='+')
    except Exception:
        pass


def _show_message_box(title: str, message: str, error: bool = True) -> None:
    if os.name == 'nt':
        flags = 0x10 if error else 0x40
        ctypes.windll.user32.MessageBoxW(None, message, title, flags)


def _start_and_open_with_ui(root: Path, url: str, timeout: float = 90.0) -> None:
    BG = '#101522'
    BG_CARD = '#1a2234'
    FG = '#e7ecf6'
    FG_DIM = '#9aa6be'
    ACCENT = '#5865f2'
    ACCENT_HOVER = '#4752c4'
    ERROR_COLOR = '#ff7b7b'

    try:
        import tkinter as tk
        from tkinter import ttk
    except Exception:
        status, detail = _request_trigger_start(root)
        if status == 'cancelled':
            return
        if status == 'error':
            _show_message_box('教师端', detail)
            return
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if is_server_ready(root, url):
                webbrowser.open(url)
                return
            time.sleep(0.3)
        _show_message_box('教师端', '服务端启动超时，请查看诊断日志。')
        return

    try:
        if os.name == 'nt':
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    try:
        import customtkinter as ctk
        use_ctk = True
        try:
            ctk.set_appearance_mode('dark')
            ctk.set_default_color_theme('dark-blue')
        except Exception:
            pass
    except Exception:
        ctk = None
        use_ctk = False

    tk_root = tk.Tk()
    tk_root.withdraw()

    if use_ctk:
        win = ctk.CTkToplevel(tk_root, fg_color=BG)
    else:
        win = tk.Toplevel(tk_root)
        win.configure(bg=BG)
    win.withdraw()

    icon_path = root / 'tools/server_windows/assets/server.ico'
    if icon_path.is_file():
        try:
            win.wm_iconbitmap(str(icon_path))
        except Exception:
            pass
    _apply_dark_titlebar(win)
    win.title('教师端')
    win.resizable(False, False)

    events: queue.Queue[tuple[str, str]] = queue.Queue()
    stop_flag = threading.Event()
    started_mono = time.monotonic()
    opened_browser = False

    def _close_all():
        stop_flag.set()
        try:
            win.destroy()
        except Exception:
            pass
        try:
            tk_root.destroy()
        except Exception:
            pass

    win.protocol('WM_DELETE_WINDOW', _close_all)

    def _open_logs():
        log_path = control_dir(root) / 'server.log'
        if log_path.is_file() and os.name == 'nt':
            os.startfile(log_path)

    if use_ctk:
        card = ctk.CTkFrame(win, fg_color=BG_CARD, corner_radius=12)
        card.pack(fill='both', expand=True, padx=20, pady=18)
        title_lbl = ctk.CTkLabel(
            card, text='正在启动服务端…', text_color=FG,
            font=ctk.CTkFont(family='Microsoft YaHei UI', size=18, weight='bold'),
            anchor='w',
        )
        title_lbl.pack(fill='x', padx=18, pady=(16, 4))
        desc_lbl = ctk.CTkLabel(
            card, text='检测到服务端尚未运行，正在为您启动，完成后将自动进入教师端。',
            text_color=FG_DIM, wraplength=380, justify='left', anchor='w',
            font=ctk.CTkFont(family='Microsoft YaHei UI', size=12),
        )
        desc_lbl.pack(fill='x', padx=18, pady=(0, 14))
        progress = ctk.CTkProgressBar(card, mode='indeterminate', progress_color=ACCENT, height=8, corner_radius=4)
        progress.pack(fill='x', padx=18, pady=(0, 10))
        progress.start()
        meta_lbl = ctk.CTkLabel(
            card, text='正在连接本地服务…', text_color=FG_DIM, anchor='w',
            font=ctk.CTkFont(family='Microsoft YaHei UI', size=11),
        )
        meta_lbl.pack(fill='x', padx=18, pady=(0, 12))
        btn_row = ctk.CTkFrame(card, fg_color='transparent')
        log_btn = ctk.CTkButton(
            btn_row, text='查看日志', width=104, height=34, corner_radius=8,
            fg_color='#212a3d', hover_color='#2b3750', text_color=FG,
            font=ctk.CTkFont(family='Microsoft YaHei UI', size=12),
            command=_open_logs,
        )
        close_btn = ctk.CTkButton(
            btn_row, text='关闭', width=96, height=34, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color='#ffffff',
            font=ctk.CTkFont(family='Microsoft YaHei UI', size=12, weight='bold'),
            command=_close_all,
        )
    else:
        card = tk.Frame(win, bg=BG_CARD, padx=18, pady=16)
        card.pack(fill='both', expand=True, padx=18, pady=16)
        title_lbl = tk.Label(card, text='正在启动服务端…', bg=BG_CARD, fg=FG,
                             font=('Microsoft YaHei UI', 14, 'bold'), anchor='w')
        title_lbl.pack(fill='x', pady=(0, 6))
        desc_lbl = tk.Label(card, text='检测到服务端尚未运行，正在为您启动，完成后将自动进入教师端。',
                            bg=BG_CARD, fg=FG_DIM, wraplength=380, justify='left', anchor='w',
                            font=('Microsoft YaHei UI', 10))
        desc_lbl.pack(fill='x', pady=(0, 12))
        progress = ttk.Progressbar(card, mode='indeterminate')
        progress.pack(fill='x', pady=(0, 10))
        progress.start(12)
        meta_lbl = tk.Label(card, text='正在连接本地服务…', bg=BG_CARD, fg=FG_DIM,
                            font=('Microsoft YaHei UI', 9), anchor='w')
        meta_lbl.pack(fill='x', pady=(0, 8))
        btn_row = tk.Frame(card, bg=BG_CARD)
        log_btn = tk.Button(btn_row, text='查看日志', width=10, bg='#212a3d', fg=FG,
                            relief='flat', command=_open_logs)
        close_btn = tk.Button(btn_row, text='关闭', width=10, bg=ACCENT, fg='#ffffff',
                              relief='flat', command=_close_all)

    def _center_window(logical_w: int, logical_h: int):
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        wscale = win._get_window_scaling() if use_ctk and hasattr(win, '_get_window_scaling') else 1.0
        phys_w = int(logical_w * wscale)
        phys_h = int(logical_h * wscale)
        x = max(0, (sw - phys_w) // 2)
        y = max(0, (sh - phys_h) // 2)
        win.geometry(f'{logical_w}x{logical_h}+{x}+{y}')

    _center_window(436, 196)
    win.deiconify()
    win.lift()

    def _worker():
        since = time.time()
        status, detail = _request_trigger_start(root)
        if stop_flag.is_set():
            return
        if status == 'cancelled':
            events.put(('cancelled', ''))
            return
        if status == 'error':
            events.put(('error', detail))
            return
        deadline = time.monotonic() + timeout
        while not stop_flag.is_set() and time.monotonic() < deadline:
            if is_server_ready(root, url):
                events.put(('ready', ''))
                return
            state = read_state(root)
            if state.get('updated_at', 0) >= since - 1.0 and state.get('status') == 'failed':
                events.put(('error', state.get('message') or '服务端启动失败，请查看诊断日志。'))
                return
            stop_flag.wait(0.25)
        if not stop_flag.is_set():
            events.put(('error', '服务端启动超时，请查看诊断日志。'))

    threading.Thread(target=_worker, daemon=True).start()

    def _poll():
        nonlocal opened_browser
        if stop_flag.is_set():
            return
        try:
            while True:
                kind, payload = events.get_nowait()
                if kind == 'ready':
                    opened_browser = True
                    _close_all()
                    return
                if kind == 'cancelled':
                    _close_all()
                    return
                if kind == 'error':
                    try:
                        progress.stop()
                        progress.pack_forget()
                    except Exception:
                        pass
                    if use_ctk:
                        title_lbl.configure(text='服务端启动失败', text_color=ERROR_COLOR)
                        desc_lbl.configure(text=payload, text_color=FG)
                        meta_lbl.configure(text='')
                    else:
                        title_lbl.configure(text='服务端启动失败', fg=ERROR_COLOR)
                        desc_lbl.configure(text=payload, fg=FG)
                        meta_lbl.configure(text='')
                    if (control_dir(root) / 'server.log').is_file():
                        log_btn.pack(side='right', padx=(8, 0))
                    close_btn.pack(side='right')
                    btn_row.pack(fill='x', padx=18 if use_ctk else 0, pady=(4, 12 if use_ctk else 4))
                    _center_window(436, 224)
                    return
        except queue.Empty:
            pass
        elapsed = int(time.monotonic() - started_mono)
        hint = f'正在等待服务端就绪（已用 {elapsed} 秒）…' if elapsed >= 1 else '正在连接本地服务…'
        try:
            meta_lbl.configure(text=hint)
            win.after(120, _poll)
        except Exception:
            pass

    win.after(100, _poll)
    tk_root.mainloop()
    if opened_browser:
        webbrowser.open(url)


def open_desktop(root: Path) -> None:
    cfg = config(root)
    url = management_url(cfg)
    if is_server_ready(root, url):
        webbrowser.open(url)
        return
    _start_and_open_with_ui(root, url)

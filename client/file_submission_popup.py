"""学生文件提交弹窗。

学生端收到文件提交命令后，弹出 GUI 窗口供学生选择文件并提交。
"""
from __future__ import annotations

from .branding import brand_window_title

import logging
import os
import queue
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, List, Dict, Any

from .ui_utils import apply_window_icon, prepare_window_hidden

_log = logging.getLogger("client.file_submission_popup")


def _parse_iso_datetime(value: str) -> Optional[datetime]:
    """把服务端下发的 ISO 时间转换成本地时区的 datetime。

    服务端统一用 UTC (带 +00:00 或 Z 后缀)。缺少时区信息的历史数据按 UTC 解读。
    """
    from datetime import timezone
    s = str(value or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        return dt.astimezone()  # 转到系统本地时区
    except Exception:
        return dt


@dataclass
class _SelectedFile:
    path: str
    name: str
    size: int


@dataclass
class _PopupState:
    session_id: str = ""
    title: str = ""
    selected_files: List[_SelectedFile] = field(default_factory=list)
    submitted: bool = False
    submitting: bool = False
    closed: bool = False


class FileSubmissionPopupController:
    """基于 Tk 的文件提交弹窗。所有 Tk 操作都在 UI 线程执行。"""

    def __init__(self, *, enabled: bool = True, topmost: bool = True):
        self._enabled = bool(enabled)
        self._topmost = bool(topmost)

        self._lock = threading.Lock()
        self._state = _PopupState()
        self._last_error = ""
        self._ui_thread: Optional[threading.Thread] = None
        self._ui_ready = threading.Event()
        self._commands: "queue.Queue[tuple[str, dict]]" = queue.Queue()

    def enabled(self) -> bool:
        return self._enabled

    def show_submission_dialog(
        self,
        *,
        session_id: str,
        title: str,
        allowed_extensions: List[str],
        max_files: int,
        expires_at: str,
        submit_fn: Callable[[str, List[Dict[str, Any]]], dict],
        max_file_bytes: int = 0,
    ) -> dict:
        """显示文件提交弹窗。

        Args:
            session_id: 会话 ID
            title: 弹窗标题
            allowed_extensions: 允许的文件扩展名列表（如 [".docx", ".pdf"]），空列表表示允许全部
            max_files: 最大文件数
            expires_at: 截止时间（ISO 格式）
            submit_fn: 提交回调函数，接收 (session_id, files) 参数
            max_file_bytes: 单文件大小上限（字节，0 表示不限）

        Returns:
            {"ok": True} 或 {"ok": False, "error": "..."}
        """
        _log.info("show_submission_dialog called: session_id=%s, title=%s", session_id, title)

        if not self._enabled:
            _log.warning("popup is disabled")
            return {"ok": False, "error": "file submission popup is disabled by config"}

        sid = str(session_id or "").strip()
        if not sid:
            _log.warning("invalid session_id")
            return {"ok": False, "error": "invalid session_id"}

        if not callable(submit_fn):
            _log.warning("submit_fn not callable")
            return {"ok": False, "error": "submit_fn must be callable"}

        # 幂等：同一会话已在展示中（瞬时重连 / 自动还原重复下发）→ 不重建 show 命令，
        # 否则会清空学生已选但未提交的文件。进程重启后是新控制器，_state 为空，不会命中此分支，
        # 因此重启场景仍能正常重新弹出（"自动还原"）。
        with self._lock:
            same_active = (
                self._state.session_id == sid
                and not self._state.closed
                and self._ui_thread is not None
                and self._ui_thread.is_alive()
            )
            already_submitted = same_active and self._state.submitted
        if same_active:
            _log.info("提交弹窗已在展示中 session=%s，跳过重复弹出", sid)
            return {"ok": True, "already_active": True, "submitted": already_submitted}

        _log.info("ensuring UI thread...")
        if not self._ensure_ui_thread():
            with self._lock:
                le = str(self._last_error or "").strip()
            err = "cannot initialize file submission popup UI"
            if le:
                err = f"{err}: {le}"
            _log.error("UI thread failed: %s", err)
            return {"ok": False, "error": err}

        _log.info("UI thread ready, sending show command...")
        payload = {
            "session_id": sid,
            "title": str(title or "文件提交").strip(),
            "allowed_extensions": [str(x or "").strip().lower() for x in (allowed_extensions or [])],
            "max_files": max(1, int(max_files or 10)),
            "expires_at": str(expires_at or "").strip(),
            "max_file_bytes": max(0, int(max_file_bytes or 0)),
            "submit_fn": submit_fn,
        }

        with self._lock:
            self._state = _PopupState(session_id=sid, title=payload["title"])

        self._commands.put(("show", payload))
        _log.info("show command sent successfully")
        return {"ok": True}

    def close(self, *, session_id: str = "", reason: str = "") -> None:
        """关闭弹窗。"""
        if not self._enabled:
            return
        if self._ui_thread and self._ui_thread.is_alive():
            self._commands.put(("close", {"session_id": str(session_id or "").strip(), "reason": str(reason or "").strip()}))

    def notify_approved(self, *, session_id: str) -> None:
        """通知提交已被批准。"""
        if self._ui_thread and self._ui_thread.is_alive():
            self._commands.put(("approved", {"session_id": str(session_id or "").strip()}))

    def notify_rejected(self, *, session_id: str, reason: str = "") -> None:
        """通知提交被拒绝。"""
        if self._ui_thread and self._ui_thread.is_alive():
            self._commands.put(("rejected", {"session_id": str(session_id or "").strip(), "reason": str(reason or "").strip()}))

    def _ensure_ui_thread(self) -> bool:
        if self._ui_thread and self._ui_thread.is_alive():
            return True

        self._ui_ready.clear()
        self._ui_thread = threading.Thread(target=self._ui_loop, name="file-submission-ui", daemon=True)
        self._ui_thread.start()
        self._ui_ready.wait(timeout=2.0)
        return self._ui_thread.is_alive()

    def _ui_loop(self) -> None:
        try:
            import tkinter as tk
            from tkinter import ttk, filedialog, font as tkfont, messagebox
        except Exception as e:
            with self._lock:
                self._last_error = f"tkinter import failed: {e}"
            _log.warning("tkinter import failed: %s", str(e))
            self._ui_ready.set()
            return

        try:
            import customtkinter as ctk  # type: ignore
            _USE_CTK = True
            # ⚠ 必须在创建第一个 CTk 窗口前设置进程 DPI 感知，否则在高 DPI 屏会双重缩放、
            # 窗口跑到屏幕外（见 memory/feedback_ctk_dpi_geometry.md）。进程级、幂等。
            try:
                import ctypes
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                pass
            try:
                ctk.set_appearance_mode("dark")
                ctk.set_default_color_theme("dark-blue")
            except Exception:
                pass
        except ImportError:
            ctk = None  # type: ignore
            _USE_CTK = False

        try:
            root = tk.Tk()
            root.withdraw()
            root.title(brand_window_title('文件提交（后台窗口）'))
            apply_window_icon(root, "file-upload")

            if _USE_CTK:
                win = ctk.CTkToplevel(root, fg_color="#101522")
            else:
                win = tk.Toplevel(root)
                win.configure(bg="#101522")
            prepare_window_hidden(win)
            apply_window_icon(win, "file-upload")
            win.title(brand_window_title("文件提交"))
            win.resizable(True, True)
            win.geometry("560x480")
            try:
                win.attributes("-topmost", bool(self._topmost))
            except Exception:
                pass

            # 阻止学生关闭窗口：拦截窗口管理器发来的关闭事件（[X] / Alt+F4 / 系统菜单）
            def _block_close():
                try:
                    messagebox.showinfo(
                        "无法关闭",
                        "此窗口由教师发起，请完成或等待教师关闭后再操作。",
                        parent=win,
                    )
                except Exception:
                    pass
            try:
                win.protocol("WM_DELETE_WINDOW", _block_close)
            except Exception:
                pass

            # 状态变量
            current_payload: Dict[str, Any] = {}
            selected_files: List[_SelectedFile] = []
            expiry_holder: List[Optional[datetime]] = [None]  # 当前会话截止时间（本地时区）

            # Header
            if _USE_CTK:
                header = ctk.CTkLabel(
                    win, text="文件提交",
                    text_color="#e7ecf6",
                    font=ctk.CTkFont(family="Microsoft YaHei UI", size=20, weight="bold"),
                    anchor="w",
                )
                header.pack(padx=22, pady=(20, 4), anchor="w", fill="x")

                sub = ctk.CTkLabel(
                    win, text="", text_color="#9aa6be",
                    font=ctk.CTkFont(family="Microsoft YaHei UI", size=12),
                    anchor="w",
                )
                sub.pack(padx=22, pady=(0, 4), anchor="w", fill="x")

                hint_label = ctk.CTkLabel(
                    win, text="", text_color="#67b7e2",
                    font=ctk.CTkFont(family="Microsoft YaHei UI", size=11),
                    anchor="w",
                )
                hint_label.pack(padx=22, pady=(0, 12), anchor="w", fill="x")
            else:
                header = tk.Label(
                    win, text="文件提交",
                    fg="#e7ecf6", bg="#101522",
                    font=tkfont.Font(size=18, weight="bold"),
                )
                header.pack(padx=18, pady=(16, 6), anchor="w")

                sub = tk.Label(
                    win, text="", fg="#9aa6be", bg="#101522",
                    font=tkfont.Font(size=11),
                )
                sub.pack(padx=18, pady=(0, 6), anchor="w")

                hint_label = tk.Label(
                    win, text="", fg="#67b7e2", bg="#101522",
                    font=tkfont.Font(size=10),
                )
                hint_label.pack(padx=18, pady=(0, 10), anchor="w")

            # 文件列表框 (内嵌 tk.Listbox 因为 ctk 没等价控件)
            if _USE_CTK:
                list_frame = ctk.CTkFrame(win, fg_color="#1a2035", corner_radius=10)
            else:
                list_frame = tk.Frame(win, bg="#1a2035")
            list_frame.pack(padx=22, pady=(0, 10), fill="both", expand=True)

            # 尝试启用拖拽支持。只认 windnd（tkinterdnd2 需要把根节点换成 TkinterDnD.Tk，
            # 这里不改根节点，故不启用——避免标注"可拖拽"却实际无效的误导）。
            _dnd_enabled = False
            try:
                import windnd  # type: ignore
                _dnd_enabled = True
            except Exception:
                windnd = None  # type: ignore
                _log.info("windnd 不可用，拖拽上传已禁用")

            list_label_text = "已选择的文件（可拖拽文件到此窗口）：" if _dnd_enabled else "已选择的文件："
            if _USE_CTK:
                list_label = ctk.CTkLabel(
                    list_frame, text=list_label_text,
                    text_color="#dbe4ff",
                    font=ctk.CTkFont(family="Microsoft YaHei UI", size=12),
                    anchor="w",
                )
                list_label.pack(padx=12, pady=(12, 6), anchor="w", fill="x")
            else:
                list_label = tk.Label(
                    list_frame, text=list_label_text,
                    fg="#dbe4ff", bg="#1a2035",
                    font=tkfont.Font(size=11),
                )
                list_label.pack(padx=10, pady=(10, 5), anchor="w")

            # 使用 Listbox 显示文件
            file_listbox = tk.Listbox(
                list_frame,
                bg="#1a2035",
                fg="#e7ecf6",
                selectbackground="#2d4a7c",
                selectforeground="#ffffff",
                font=tkfont.Font(size=10),
                height=8,
            )
            file_listbox.pack(padx=10, pady=(0, 10), fill="both", expand=True)

            # 按钮区域
            if _USE_CTK:
                btn_frame = ctk.CTkFrame(win, fg_color="transparent")
            else:
                btn_frame = tk.Frame(win, bg="#101522")
            btn_frame.pack(padx=22, pady=(0, 10), fill="x")

            def _format_size(size: int) -> str:
                if size < 1024:
                    return f"{size} B"
                elif size < 1024 * 1024:
                    return f"{size / 1024:.1f} KB"
                else:
                    return f"{size / (1024 * 1024):.1f} MB"

            def _refresh_list():
                file_listbox.delete(0, tk.END)
                for f in selected_files:
                    file_listbox.insert(tk.END, f"{f.name} ({_format_size(f.size)})")

            def _append_paths(paths_iter):
                """把一批文件路径加入 selected_files，做校验与去重。返回 (added, skipped_msgs)"""
                if not current_payload:
                    return 0, []
                max_files = current_payload.get("max_files", 10)
                allowed_exts = current_payload.get("allowed_extensions", [])
                max_file_bytes = int(current_payload.get("max_file_bytes", 0) or 0)
                added = 0
                skipped: List[str] = []
                for path in paths_iter:
                    try:
                        p = Path(str(path or "").strip('"').strip())
                    except Exception:
                        continue
                    if not p.exists() or not p.is_file():
                        continue

                    if len(selected_files) >= max_files:
                        skipped.append(f"超出数量上限 {max_files}")
                        break

                    if allowed_exts:
                        ext = p.suffix.lower()
                        if ext not in allowed_exts:
                            skipped.append(f"{p.name}: 不允许的类型 {ext}")
                            continue

                    if any(f.path == str(p) for f in selected_files):
                        continue

                    try:
                        fsize = p.stat().st_size
                    except Exception as exc:
                        skipped.append(f"{p.name}: 无法读取大小 ({exc})")
                        continue

                    if max_file_bytes > 0 and fsize > max_file_bytes:
                        skipped.append(
                            f"{p.name}: 超过单文件上限 {_format_size(max_file_bytes)}"
                            f"（该文件 {_format_size(fsize)}）"
                        )
                        continue

                    selected_files.append(_SelectedFile(
                        path=str(p),
                        name=p.name,
                        size=fsize,
                    ))
                    added += 1
                return added, skipped

            def _add_files():
                if not current_payload:
                    return
                allowed_exts = current_payload.get("allowed_extensions", [])

                filetypes = [("所有文件", "*.*")]
                if allowed_exts:
                    ext_pattern = " ".join(f"*{ext}" for ext in allowed_exts)
                    filetypes = [(f"允许的文件 ({', '.join(allowed_exts)})", ext_pattern), ("所有文件", "*.*")]

                # 关键：临时关掉 -topmost 以免文件对话框被主窗口遮住，
                # 并把 parent=win 传给 filedialog, 这样 Windows 会把它定位为子窗口层级。
                was_topmost = self._topmost
                try:
                    win.attributes("-topmost", False)
                except Exception:
                    pass
                try:
                    paths = filedialog.askopenfilenames(
                        parent=win,
                        title="选择文件",
                        filetypes=filetypes,
                    )
                finally:
                    if was_topmost:
                        try:
                            win.attributes("-topmost", True)
                        except Exception:
                            pass
                    try:
                        win.lift()
                        win.focus_force()
                    except Exception:
                        pass

                if not paths:
                    return

                added, skipped = _append_paths(paths)
                if skipped:
                    try:
                        messagebox.showwarning("提示", "以下文件被忽略：\n" + "\n".join(skipped[:10]), parent=win)
                    except Exception:
                        pass
                _refresh_list()

            def _remove_selected():
                selection = file_listbox.curselection()
                if not selection:
                    return
                for idx in reversed(selection):
                    if 0 <= idx < len(selected_files):
                        selected_files.pop(idx)
                _refresh_list()

            def _clear_all():
                selected_files.clear()
                _refresh_list()

            if _USE_CTK:
                add_btn = ctk.CTkButton(
                    btn_frame, text="添加文件",
                    fg_color="#3d5afe", hover_color="#5c6bc0", text_color="#ffffff",
                    corner_radius=8, font=ctk.CTkFont(family="Microsoft YaHei UI", size=12),
                    width=104, height=34, command=_add_files,
                )
                add_btn.pack(side="left", padx=(0, 8))

                remove_btn = ctk.CTkButton(
                    btn_frame, text="移除选中",
                    fg_color="#455a64", hover_color="#607d8b", text_color="#ffffff",
                    corner_radius=8, font=ctk.CTkFont(family="Microsoft YaHei UI", size=12),
                    width=88, height=34, command=_remove_selected,
                )
                remove_btn.pack(side="left", padx=(0, 8))

                clear_btn = ctk.CTkButton(
                    btn_frame, text="清空",
                    fg_color="#455a64", hover_color="#607d8b", text_color="#ffffff",
                    corner_radius=8, font=ctk.CTkFont(family="Microsoft YaHei UI", size=12),
                    width=64, height=34, command=_clear_all,
                )
                clear_btn.pack(side="left")
            else:
                add_btn = tk.Button(
                    btn_frame, text="添加文件",
                    bg="#3d5afe", fg="#ffffff",
                    activebackground="#5c6bc0", activeforeground="#ffffff",
                    font=tkfont.Font(size=10), relief="flat", cursor="hand2",
                    command=_add_files,
                )
                add_btn.pack(side="left", padx=(0, 8))

                remove_btn = tk.Button(
                    btn_frame, text="移除选中",
                    bg="#455a64", fg="#ffffff",
                    activebackground="#607d8b", activeforeground="#ffffff",
                    font=tkfont.Font(size=10), relief="flat", cursor="hand2",
                    command=_remove_selected,
                )
                remove_btn.pack(side="left", padx=(0, 8))

                clear_btn = tk.Button(
                    btn_frame, text="清空",
                    bg="#455a64", fg="#ffffff",
                    activebackground="#607d8b", activeforeground="#ffffff",
                    font=tkfont.Font(size=10), relief="flat", cursor="hand2",
                    command=_clear_all,
                )
                clear_btn.pack(side="left")

            # 状态标签
            if _USE_CTK:
                status_label = ctk.CTkLabel(
                    win, text="", text_color="#9aa6be",
                    font=ctk.CTkFont(family="Microsoft YaHei UI", size=12),
                    anchor="w",
                )
                status_label.pack(padx=22, pady=(0, 8), anchor="w", fill="x")
            else:
                status_label = tk.Label(
                    win, text="", fg="#9aa6be", bg="#101522",
                    font=tkfont.Font(size=11),
                )
                status_label.pack(padx=18, pady=(0, 8), anchor="w")

            # 底部按钮
            def _set_status(text: str, color: str = "#9aa6be"):
                """统一更新 status_label, 适配 tk/ctk 选项空间不同。"""
                try:
                    if _USE_CTK:
                        status_label.configure(text=text, text_color=color)
                    else:
                        status_label.configure(text=text, fg=color)
                except Exception:
                    pass

            if _USE_CTK:
                footer = ctk.CTkFrame(win, fg_color="transparent")
            else:
                footer = tk.Frame(win, bg="#101522")
            footer.pack(padx=22, pady=(0, 18), fill="x")

            def _do_submit():
                if not current_payload:
                    return

                # 截止时间复检：过期则禁止提交
                exp = expiry_holder[0]
                if exp is not None:
                    try:
                        if datetime.now(exp.tzinfo) >= exp:
                            _set_status("提交已截止", "#f44336")
                            submit_btn.configure(state="disabled")
                            return
                    except Exception:
                        pass

                # 提交前复检：剔除已不存在的文件（学生可能在选择后删/移动了文件）
                missing = [f for f in selected_files if not Path(f.path).exists()]
                if missing:
                    for f in missing:
                        try:
                            selected_files.remove(f)
                        except ValueError:
                            pass
                    _refresh_list()
                    try:
                        messagebox.showwarning(
                            "提示",
                            "以下文件已不存在，已从列表移除：\n" + "\n".join(f.name for f in missing[:10]),
                            parent=win,
                        )
                    except Exception:
                        pass

                if not selected_files:
                    try:
                        messagebox.showwarning("提示", "请选择要提交的文件", parent=win)
                    except Exception:
                        pass
                    return

                submit_fn = current_payload.get("submit_fn")
                if not callable(submit_fn):
                    return

                session_id = current_payload.get("session_id", "")
                files_data = [
                    {"path": f.path, "name": f.name, "size": f.size}
                    for f in selected_files
                ]

                _set_status("正在提交...", "#ffc107")
                submit_btn.configure(state="disabled")

                def _submit_thread():
                    try:
                        result = submit_fn(session_id, files_data)
                        if result.get("ok"):
                            win.after(0, lambda: _set_status("已提交，等待审批...", "#4caf50"))
                            with self._lock:
                                self._state.submitted = True
                                # 保存选中的文件列表，供上传时使用
                                self._state.selected_files = list(selected_files)
                        else:
                            err = result.get("error", "提交失败")
                            win.after(0, lambda: _set_status(f"提交失败: {err}", "#f44336"))
                            win.after(0, lambda: submit_btn.configure(state="normal"))
                    except Exception as e:
                        _log.error("submit error: %s", str(e))
                        win.after(0, lambda: _set_status(f"提交出错: {e}", "#f44336"))
                        win.after(0, lambda: submit_btn.configure(state="normal"))

                threading.Thread(target=_submit_thread, daemon=True).start()

            # 底部说明：提示学生此窗口由教师控制
            if _USE_CTK:
                close_hint = ctk.CTkLabel(
                    footer, text="等教师关闭会话后自动消失",
                    text_color="#6b7591",
                    font=ctk.CTkFont(family="Microsoft YaHei UI", size=11),
                )
                close_hint.pack(side="left", padx=(0, 8), anchor="w")

                submit_btn = ctk.CTkButton(
                    footer, text="提交",
                    fg_color="#4caf50", hover_color="#66bb6a", text_color="#ffffff",
                    corner_radius=10,
                    font=ctk.CTkFont(family="Microsoft YaHei UI", size=14, weight="bold"),
                    width=120, height=40,
                    command=_do_submit,
                )
                submit_btn.pack(side="right")
            else:
                close_hint = tk.Label(
                    footer, text="等教师关闭会话后自动消失",
                    fg="#6b7591", bg="#101522",
                    font=tkfont.Font(size=10),
                )
                close_hint.pack(side="left", padx=(0, 8), anchor="w")

                submit_btn = tk.Button(
                    footer, text="提交",
                    bg="#4caf50", fg="#ffffff",
                    activebackground="#66bb6a", activeforeground="#ffffff",
                    font=tkfont.Font(size=12, weight="bold"),
                    relief="flat", cursor="hand2",
                    width=10, command=_do_submit,
                )
                submit_btn.pack(side="right")

            # 拖拽支持：回调需要稍后再挂，因为此时窗口是 withdraw 状态，HWND 还没真正分配
            _dnd_hooked = [False]

            def _handle_dropped_paths(paths_list: List[str]) -> None:
                try:
                    added, skipped = _append_paths(paths_list)
                    _refresh_list()
                    if skipped:
                        try:
                            messagebox.showwarning(
                                "提示",
                                "以下文件被忽略：\n" + "\n".join(skipped[:10]),
                                parent=win,
                            )
                        except Exception:
                            pass
                except Exception as exc:
                    _log.warning("drop handling failed: %s", exc)

            def _on_drop(files_any):
                """windnd 回调，可能在非 UI 线程触发 → 用 win.after 切回 UI 线程。"""
                try:
                    paths_list: List[str] = []
                    for b in files_any or []:
                        if isinstance(b, (bytes, bytearray)):
                            s = None
                            for enc in ("utf-8", "gbk", "mbcs", "cp936"):
                                try:
                                    s = b.decode(enc)
                                    break
                                except Exception:
                                    continue
                            if s is None:
                                s = b.decode("utf-8", errors="replace")
                        else:
                            s = str(b)
                        s = s.strip().strip('"').strip("'")
                        if s:
                            paths_list.append(s)
                    _log.info("drag-drop received: %d path(s)", len(paths_list))
                    if paths_list:
                        win.after(0, _handle_dropped_paths, paths_list)
                except Exception as exc:
                    _log.warning("_on_drop parse error: %s", exc)

            def _allow_drop_messages(hwnd):
                """放行 UIPI 消息过滤。客户端以管理员权限运行时，Windows 默认会拦截来自
                普通权限 Explorer 的 WM_DROPFILES/WM_COPYDATA/WM_COPYGLOBALDATA（拖拽即失效）。
                ChangeWindowMessageFilterEx 显式放行这几个消息，是"以管理员运行时拖拽不工作"的根因修复。"""
                try:
                    import ctypes
                    from ctypes import wintypes
                    WM_DROPFILES = 0x0233
                    WM_COPYDATA = 0x004A
                    WM_COPYGLOBALDATA = 0x0049
                    MSGFLT_ALLOW = 1
                    user32 = ctypes.windll.user32
                    user32.ChangeWindowMessageFilterEx.argtypes = [
                        wintypes.HWND, wintypes.UINT, wintypes.DWORD, ctypes.c_void_p,
                    ]
                    user32.ChangeWindowMessageFilterEx.restype = wintypes.BOOL
                    for msg in (WM_DROPFILES, WM_COPYDATA, WM_COPYGLOBALDATA):
                        user32.ChangeWindowMessageFilterEx(hwnd, msg, MSGFLT_ALLOW, None)
                except Exception as exc:
                    _log.debug("ChangeWindowMessageFilterEx failed: %s", exc)

            def _ensure_dnd_hook():
                if _dnd_hooked[0] or not _dnd_enabled or windnd is None:
                    return
                try:
                    # 强制 tkinter 分配真正的 HWND
                    win.update_idletasks()
                    hwnd = win.winfo_id()
                    windnd.hook_dropfiles(win, func=_on_drop)
                    # 管理员权限下必须放行拖拽相关消息，否则 hook 已挂但消息收不到
                    _allow_drop_messages(hwnd)
                    _dnd_hooked[0] = True
                    _log.info("windnd drag-drop hooked on HWND=%s", hwnd)
                except Exception as exc:
                    _log.info("windnd hook failed: %s", exc)

            self._ui_ready.set()

            def _poll_commands():
                try:
                    while True:
                        cmd, data = self._commands.get_nowait()
                        if cmd == "show":
                            current_payload.clear()
                            current_payload.update(data)
                            selected_files.clear()
                            _refresh_list()

                            title = data.get("title", "文件提交")
                            allowed_exts = data.get("allowed_extensions", [])
                            max_files = data.get("max_files", 10)
                            expires_at = data.get("expires_at", "")

                            header.configure(text=title)
                            sub.configure(text=f"会话ID: {data.get('session_id', '')}")

                            hints = []
                            if allowed_exts:
                                hints.append(f"允许类型: {', '.join(allowed_exts)}")
                            else:
                                hints.append("允许类型: 全部")
                            hints.append(f"最多 {max_files} 个文件")
                            max_file_bytes = int(data.get("max_file_bytes", 0) or 0)
                            if max_file_bytes > 0:
                                hints.append(f"单文件上限: {_format_size(max_file_bytes)}")
                            expiry_holder[0] = _parse_iso_datetime(expires_at) if expires_at else None
                            if expiry_holder[0]:
                                hints.append(f"截止: {expiry_holder[0].strftime('%H:%M')}")
                            hint_label.configure(text=" | ".join(hints))

                            _set_status("", "#9aa6be")
                            submit_btn.configure(state="normal")

                            win.deiconify()
                            win.lift()
                            win.focus_force()
                            # 窗口真正可见后挂拖拽 hook（此时 HWND 已经分配好）
                            _ensure_dnd_hook()

                        elif cmd == "close":
                            win.withdraw()
                            selected_files.clear()
                            _refresh_list()
                            _set_status("")
                            current_payload.clear()

                        elif cmd == "approved":
                            _set_status("提交已被批准！正在上传...", "#4caf50")

                        elif cmd == "rejected":
                            reason = data.get("reason", "")
                            msg = "提交被拒绝"
                            if reason:
                                msg += f": {reason}"
                            _set_status(msg, "#f44336")
                            submit_btn.configure(state="normal")

                        elif cmd == "upload_progress":
                            msg = data.get("message", "正在上传...")
                            _set_status(msg, "#2196f3")

                        elif cmd == "upload_failed":
                            error = data.get("error", "上传失败")
                            _set_status(f"上传失败: {error}", "#f44336")
                            submit_btn.configure(state="normal")

                        elif cmd == "upload_complete":
                            success = data.get("success", False)
                            uploaded = data.get("uploaded", 0)
                            failed = data.get("failed", 0)
                            if success:
                                _set_status(f"上传成功！共 {uploaded} 个文件", "#4caf50")
                            else:
                                msg = data.get("message", f"上传完成，成功 {uploaded} 个，失败 {failed} 个")
                                _set_status(msg, "#ff9800")

                except queue.Empty:
                    pass
                except Exception as e:
                    _log.error("poll_commands error: %s", str(e))

                # 截止时间到达后禁用提交按钮（只触发一次）
                try:
                    exp = expiry_holder[0]
                    if exp is not None and current_payload:
                        if datetime.now(exp.tzinfo) >= exp:
                            with self._lock:
                                already_submitted = self._state.submitted
                            if not already_submitted:
                                submit_btn.configure(state="disabled")
                                _set_status("提交已截止", "#f44336")
                            expiry_holder[0] = None
                except Exception:
                    pass

                root.after(100, _poll_commands)

            _poll_commands()
            root.mainloop()

        except Exception as e:
            with self._lock:
                self._last_error = str(e)
            _log.error("ui_loop error: %s", str(e))
            self._ui_ready.set()


# 全局实例
_popup_controller: Optional[FileSubmissionPopupController] = None


def get_popup_controller(*, enabled: bool = True, topmost: bool = True) -> FileSubmissionPopupController:
    """获取全局弹窗控制器实例。"""
    global _popup_controller
    if _popup_controller is None:
        _popup_controller = FileSubmissionPopupController(enabled=enabled, topmost=topmost)
    return _popup_controller

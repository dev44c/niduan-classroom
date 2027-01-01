"""课堂互动弹窗（点名/抢答/投票/随堂小测）。

目标：学生端在收到互动命令后，弹出独立 GUI 窗口供学生一键响应，避免暴露本地 Web UI。
"""
from __future__ import annotations

from .branding import brand_window_title

import hashlib
import hmac
import io
import logging
import queue
import ssl
import threading
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional, List

from .ui_utils import apply_window_icon, prepare_window_hidden, show_window_ready

_log = logging.getLogger("client.interaction_popup")

# 与 file_download 等客户端 HTTP 客户端保持一致：服务器通常使用自签名证书,
# 校验证书会直接失败(CERTIFICATE_VERIFY_FAILED), 因此此处关闭验证。
_QUIZ_IMAGE_SSL_CTX = ssl._create_unverified_context()


def _fetch_quiz_image(
    asset_base: str,
    file_id: str,
    max_width: int = 480,
    max_height: int = 320,
    master=None,
    return_original: bool = False,
):
    """从 /api/exam/assets/{file_id} 拉图并缩放。

    默认返回缩略 PhotoImage(或 None)。``return_original=True`` 时返回
    ``(photo, pil_original)``,便于外层在"点击放大"时基于原图重新生成一张大图。

    **必须**在 UI 线程内调用,且传入当前 Tk root/Toplevel 作为 ``master``,
    否则 ``ImageTk.PhotoImage`` 会创建到 ``tkinter._default_root`` 上,
    与 UI 线程里的 Tk 解释器不是同一个,后续 Label 使用时报
    ``image "pyimageN" doesn't exist``。
    """
    try:
        from PIL import Image, ImageTk
    except Exception as e:
        _log.warning("quiz image: Pillow (PIL) import failed: %s", e)
        return (None, None) if return_original else None
    base = str(asset_base or "").strip().rstrip("/")
    fid = str(file_id or "").strip()
    if not base:
        _log.warning("quiz image: asset_base is empty (file_id=%s)", fid)
        return (None, None) if return_original else None
    if not fid:
        return (None, None) if return_original else None
    url = f"{base}/api/exam/assets/{fid}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "classroom-client/quiz"})
        ctx = _QUIZ_IMAGE_SSL_CTX if url.lower().startswith("https://") else None
        with urllib.request.urlopen(req, timeout=5.0, context=ctx) as resp:
            data = resp.read()
        original = Image.open(io.BytesIO(data))
        original.load()  # 确保完全读入,之后 thumbnail 会修改对象
        if return_original:
            # 复制一份给原图用(thumbnail 会原地修改)
            thumb = original.copy()
            thumb.thumbnail((max_width, max_height))
            photo = (
                ImageTk.PhotoImage(thumb, master=master)
                if master is not None
                else ImageTk.PhotoImage(thumb)
            )
            _log.info("quiz image loaded: %s (%d bytes, original=%dx%d)", url, len(data), original.width, original.height)
            return photo, original
        original.thumbnail((max_width, max_height))
        _log.info("quiz image loaded: %s (%d bytes)", url, len(data))
        return ImageTk.PhotoImage(original, master=master) if master is not None else ImageTk.PhotoImage(original)
    except Exception as e:
        _log.warning("quiz image load failed (%s): %s", url, e)
        return (None, None) if return_original else None

def _parse_iso_datetime(value: str) -> Optional[datetime]:
    s = str(value or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


# 不同互动类型的滚动区目标宽度（逻辑像素，customtkinter 会按 DPI 再缩放）。
# 签到/点名/抢答这类组件很少的弹窗用窄宽度，避免没几个控件却撑出一个大窗。
_OPTIONS_WIDTH_BY_TYPE = {
    "checkin": 380,
    "checkout": 380,
    "rollcall": 340,
    "quick_answer": 380,
    "poll": 460,
    "poll_results": 520,
    "quick_quiz": 600,
    "quick_quiz_results": 600,
    "random_pick": 560,
    "number_bomb": 560,
}
_OPTIONS_WIDTH_DEFAULT = 460


def _checkin_error_message(error) -> str:
    text = str(error or "").strip()
    lower = text.lower()
    if "timeout" in lower or "timed out" in lower:
        return "签到确认超时，请检查网络后重试；已完成的签到不会重复记录"
    if any(word in lower for word in ("connect", "network", "socket", "connector", "连接")):
        return "与签到服务器的连接中断，请等待网络恢复后重试"
    if text and any("\u4e00" <= char <= "\u9fff" for char in text) and not any(
        word in lower for word in ("traceback", "exception", "error:")
    ):
        return text
    return "服务器暂时无法确认签到，请稍后重试或联系教师"


@dataclass
class _PopupState:
    session_id: int = 0
    session_type: str = ""
    responded: bool = False
    submitting: bool = False
    ended: bool = False
    origin: str = ""


class InteractionPopupController:
    """基于 Tk 的轻量弹窗。所有 Tk 操作都在 UI 线程执行。"""

    def __init__(self, *, enabled: bool = True, topmost: bool = True, auto_close_sec: float = 0.0, unlock_token: str = ""):
        self._enabled = bool(enabled)
        self._topmost = bool(topmost)
        self._unlock_token = str(unlock_token or "").strip()
        try:
            self._auto_close_sec = max(0.0, float(auto_close_sec or 0.0))
        except Exception:
            self._auto_close_sec = 0.0

        self._lock = threading.Lock()
        self._state = _PopupState()
        self._last_error = ""
        self._ui_thread: Optional[threading.Thread] = None
        self._ui_ready = threading.Event()
        self._ui_start_lock = threading.Lock()
        self._commands: "queue.Queue[tuple[str, dict]]" = queue.Queue()
        self._native_ctrl = None
        self._native_fallback_event = threading.Event()
        self._shutdown_event = threading.Event()

    def enabled(self) -> bool:
        return self._enabled

    def is_active(self, session_id: int, session_type: str, origin: str = "") -> bool:
        with self._lock:
            active = bool(self._ui_thread and self._ui_thread.is_alive()
                          and self._state.session_id == session_id
                          and self._state.session_type == session_type
                          and self._state.origin == origin
                          and not self._state.ended)
        if not active:
            return False
        ctrl = getattr(self, "_native_ctrl", None)
        if ctrl is not None and hasattr(ctrl, "is_native_disabled") and ctrl.is_native_disabled():
            return False
        return True

    def show_rollcall(
        self,
        *,
        session_id: int,
        title: str,
        expires_at: str,
        submit_fn: Callable[[str, int], dict],
    ) -> dict:
        return self._show(
            session_type="rollcall",
            session_id=session_id,
            title=title,
            question="",
            options=[],
            expires_at=expires_at,
            submit_fn=submit_fn,
        )

    def show_quick_answer(
        self,
        *,
        session_id: int,
        question: str,
        expires_at: str,
        submit_fn: Callable[[str, int], dict],
    ) -> dict:
        return self._show(
            session_type="quick_answer",
            session_id=session_id,
            title="",
            question=question,
            options=[],
            expires_at=expires_at,
            submit_fn=submit_fn,
        )

    def show_poll(
        self,
        *,
        session_id: int,
        question: str,
        options: List[str],
        expires_at: str,
        submit_fn: Callable[[str, int], dict],
    ) -> dict:
        return self._show(
            session_type="poll",
            session_id=session_id,
            title="",
            question=question,
            options=list(options or []),
            expires_at=expires_at,
            submit_fn=submit_fn,
        )

    def show_poll_results(
        self,
        *,
        session_id: int,
        question: str,
        options: List[str],
        poll_counts: List[int],
        response_count: int,
        target_count: int,
        expires_at: str,
        closed_at: str = "",
        status: str = "closed",
    ) -> dict:
        if not self._enabled:
            return {"ok": False, "error": "interaction popup is disabled by config"}

        try:
            sid = int(session_id)
        except Exception:
            return {"ok": False, "error": "session_id must be int"}
        if sid <= 0:
            return {"ok": False, "error": "invalid session_id"}

        if not self._ensure_ui_thread():
            with self._lock:
                le = str(self._last_error or "").strip()
            err = "cannot initialize interaction popup UI"
            if le:
                err = f"{err}: {le}"
            return {"ok": False, "error": err}

        def _readonly_submit(_action: str, _idx: int) -> dict:
            return {"ok": False, "error": "readonly"}

        payload = {
            "session_type": "poll_results",
            "session_id": sid,
            "title": "",
            "question": str(question or "").strip(),
            "options": [str(x or "").strip() for x in (options or [])],
            "poll_counts": list(poll_counts or []),
            "response_count": int(response_count or 0),
            "target_count": int(target_count or 0),
            "expires_at": str(expires_at or "").strip(),
            "closed_at": str(closed_at or "").strip(),
            "status": str(status or "").strip(),
            "submit_fn": _readonly_submit,
        }

        with self._lock:
            self._state = _PopupState(session_id=sid, session_type="poll_results", responded=False, submitting=False, ended=True)

        self._commands.put(("show", payload))
        return {"ok": True}

    def show_random_pick(
        self,
        *,
        session_id: int,
        title: str,
        candidates: list,
        picked: list,
        expires_at: str,
        my_device_id: str = "",
        draw_no: int = 0,
        draw_id: str = "",
        sync_reveal: bool = False,
        skip_animation: bool = False,
        asset_base: str = "",
    ) -> dict:
        """随机选人弹窗：头像轮盘滚动 → 揭晓被选中的学生。

        skip_animation=True 时跳过滚动直接揭晓（教师端发起时勾选了"直接揭晓"）。
        asset_base 非空时后台下载学生商城头像并显示；失败/未装备回退首字圆形。
        动画时间轴与教师端 WebUI 一致（同起跑、同节奏揭晓）。
        """
        if not self._enabled:
            return {"ok": False, "error": "interaction popup is disabled by config"}

        try:
            sid = int(session_id)
        except Exception:
            return {"ok": False, "error": "session_id must be int"}
        if sid <= 0:
            return {"ok": False, "error": "invalid session_id"}

        if not self._ensure_ui_thread():
            with self._lock:
                le = str(self._last_error or "").strip()
            err = "cannot initialize interaction popup UI"
            if le:
                err = f"{err}: {le}"
            return {"ok": False, "error": err}

        draw_key = (sid, draw_no, draw_id, tuple(str(p.get("id", "")) for p in picked if isinstance(p, dict)))
        # 幂等检查
        with self._lock:
            if getattr(self, "_random_pick_draw", None) == draw_key:
                return {"ok": True, "already_showing": True}

        def _readonly_submit(_action: str, _idx: int) -> dict:
            return {"ok": False, "error": "readonly"}

        # 判断自己是否被选中
        my_id = str(my_device_id or "").strip()
        i_am_picked = False
        if my_id:
            for p in (picked or []):
                pid = str(p.get("id", "") if isinstance(p, dict) else p).strip()
                if pid == my_id:
                    i_am_picked = True
                    break

        payload = {
            "session_type": "random_pick",
            "session_id": sid,
            "title": str(title or "").strip(),
            "question": "",
            "options": [],
            "candidates": list(candidates or []),
            "picked": list(picked or []),
            "i_am_picked": i_am_picked,
            "draw_no": draw_no,
            "draw_id": draw_id,
            "sync_reveal": bool(sync_reveal),
            "skip_animation": bool(skip_animation),
            "asset_base": str(asset_base or "").strip(),
            "expires_at": str(expires_at or "").strip(),
            "submit_fn": _readonly_submit,
        }

        with self._lock:
            self._random_pick_draw = draw_key
            self._state = _PopupState(session_id=sid, session_type="random_pick", responded=False, submitting=False, ended=True)

        self._commands.put(("show", payload))
        return {"ok": True}

    def reveal_random_pick(self, *, session_id: int, draw_no: int = 0, revealed_count: int = 0, draw_id: str = "") -> None:
        """教师端手动跳过抽选动画时调用：学生端立即打断滚动、直接揭晓。

        会话不匹配 / 弹窗未在显示时静默忽略。线程安全（命令队列投递）。
        """
        if not self._enabled:
            return
        if self._ensure_ui_thread():
            self._commands.put(("reveal_pick", {"session_id": int(session_id or 0), "draw_no": draw_no, "draw_id":draw_id, "revealed_count": revealed_count}))

    def show_number_bomb(self, *, payload: dict, submit_fn: Callable[[int, int], dict]) -> dict:
        if not self._enabled:
            return {"ok": False, "error": "interaction popup is disabled by config"}
        try:
            sid = int((payload or {}).get("session_id") or 0)
        except Exception:
            return {"ok": False, "error": "session_id must be int"}
        if sid <= 0:
            return {"ok": False, "error": "invalid session_id"}
        if not self._ensure_ui_thread():
            with self._lock:
                le = str(self._last_error or "").strip()
            err = "cannot initialize interaction popup UI"
            if le:
                err = f"{err}: {le}"
            return {"ok": False, "error": err}

        full_payload = dict(payload or {})
        full_payload["session_type"] = "number_bomb"
        full_payload["session_id"] = sid
        full_payload["submit_fn"] = submit_fn
        is_end = bool(full_payload.get("exploded")) or bool(full_payload.get("ended")) or str(full_payload.get("status", "") or "").lower() == "closed"

        with self._lock:
            self._state = _PopupState(
                session_id=sid,
                session_type="number_bomb",
                origin=str(full_payload.get("origin", "") or ""),
                responded=False,
                submitting=False,
                ended=is_end,
            )

        self._commands.put(("show", full_payload))
        return {"ok": True}

    def update_number_bomb(self, *, payload: dict) -> bool:
        if not self._enabled:
            return False
        try:
            sid = int((payload or {}).get("session_id") or 0)
        except Exception:
            return False
        if sid <= 0:
            return False
        with self._lock:
            if self._state.session_type != "number_bomb" or self._state.session_id != sid:
                return False
        self._commands.put(("update_number_bomb", dict(payload)))
        return True

    def show_quick_quiz(
        self,
        *,
        session_id: int,
        title: str,
        question_type: str,
        stem: str,
        stem_images: list,
        options: list,
        expires_at: str,
        submit_fn: Callable[[list], dict],
        asset_base_fn: Optional[Callable[[], str]] = None,
    ) -> dict:
        """随堂小测答题弹窗。submit_fn(selected_indices) -> dict"""
        _log.info(
            "show_quick_quiz called: session_id=%s enabled=%s question_type=%s options_count=%d",
            session_id, self._enabled, question_type, len(options or []),
        )
        if not self._enabled:
            _log.warning("quick_quiz popup disabled by config (enabled=False)")
            return {"ok": False, "error": "interaction popup is disabled by config"}
        try:
            sid = int(session_id)
        except Exception:
            return {"ok": False, "error": "session_id must be int"}
        if sid <= 0:
            return {"ok": False, "error": "invalid session_id"}
        if not callable(submit_fn):
            return {"ok": False, "error": "submit_fn must be callable"}

        with self._lock:
            if self._state.session_id == sid and not self._state.ended:
                _log.info("quick_quiz already showing session=%s, skipping", sid)
                return {"ok": True, "already_showing": True}

        if not self._ensure_ui_thread():
            with self._lock:
                le = str(self._last_error or "").strip()
            err = "cannot initialize interaction popup UI"
            if le:
                err = f"{err}: {le}"
            _log.error("quick_quiz popup UI init failed: %s", err)
            return {"ok": False, "error": err}

        payload = {
            "session_type": "quick_quiz",
            "session_id": sid,
            "title": str(title or "").strip(),
            "question_type": str(question_type or "single").strip(),
            "stem": str(stem or "").strip(),
            "stem_images": list(stem_images or []),
            "quiz_options": list(options or []),
            "options": [],
            "expires_at": str(expires_at or "").strip(),
            "submit_fn": submit_fn,
            "asset_base_fn": asset_base_fn,
        }

        with self._lock:
            self._state = _PopupState(session_id=sid, session_type="quick_quiz", responded=False, submitting=False)

        self._commands.put(("show", payload))
        _log.info("quick_quiz show payload queued: session=%s", sid)
        return {"ok": True}

    def show_quick_quiz_results(
        self,
        *,
        session_id: int,
        question_type: str,
        stem: str,
        stem_images: list,
        options: list,
        correct_answer: list,
        my_selected: list,
        my_correct: bool,
        analysis: str = "",
        accuracy: float = 0.0,
        correct_count: int = 0,
        response_count: int = 0,
        target_count: int = 0,
        asset_base_fn: Optional[Callable[[], str]] = None,
    ) -> dict:
        if not self._enabled:
            return {"ok": False, "error": "interaction popup is disabled by config"}
        try:
            sid = int(session_id)
        except Exception:
            return {"ok": False, "error": "session_id must be int"}
        if sid <= 0:
            return {"ok": False, "error": "invalid session_id"}

        if not self._ensure_ui_thread():
            with self._lock:
                le = str(self._last_error or "").strip()
            err = "cannot initialize interaction popup UI"
            if le:
                err = f"{err}: {le}"
            return {"ok": False, "error": err}

        def _readonly_submit(_selected):
            return {"ok": False, "error": "readonly"}

        payload = {
            "session_type": "quick_quiz_results",
            "session_id": sid,
            "title": "",
            "question_type": str(question_type or "single").strip(),
            "stem": str(stem or "").strip(),
            "stem_images": list(stem_images or []),
            "quiz_options": list(options or []),
            "correct_answer": list(correct_answer or []),
            "my_selected": list(my_selected or []),
            "my_correct": bool(my_correct),
            "analysis": str(analysis or "").strip(),
            "accuracy": float(accuracy or 0.0),
            "correct_count": int(correct_count or 0),
            "response_count": int(response_count or 0),
            "target_count": int(target_count or 0),
            "options": [],
            "expires_at": "",
            "submit_fn": _readonly_submit,
            "asset_base_fn": asset_base_fn,
        }

        with self._lock:
            self._state = _PopupState(session_id=sid, session_type="quick_quiz_results", responded=False, submitting=False, ended=True)

        self._commands.put(("show", payload))
        return {"ok": True}

    def show_checkin(
        self,
        *,
        session_id: int,
        title: str,
        class_name: str = "",
        expires_at: str,
        submit_fn: Callable[[str, str], dict],
        require_password: bool = True,
        checkin_mode: str = "",
        started_at: str = "",
        late_after_min: int = 0,
        force_checkin: bool = False,
        force_topmost_interval_sec: int = 3,
        force_emergency_hash: str = "",
        origin: str = "",
    ) -> dict:
        """签到弹窗：学号 +（无密码 / 个人密码 / 教师口令 / 九宫格手势）。"""
        mode = str(checkin_mode or ("password" if require_password else "none")).strip().lower()
        return self._show(
            session_type="checkin",
            session_id=session_id,
            title=title,
            question=class_name,
            options=[],
            expires_at=expires_at,
            submit_fn=submit_fn,
            extra={
                "require_password": mode == "password",
                "checkin_mode": mode,
                "started_at": str(started_at or ""),
                "late_after_min": max(0, int(late_after_min or 0)),
                "force_checkin": bool(force_checkin),
                "force_topmost_interval_sec": max(1, min(30, int(force_topmost_interval_sec or 3))),
                "force_emergency_hash": str(force_emergency_hash or "").strip(),
                "origin": origin,
            },
        )

    def show_checkout(
        self,
        *,
        session_id: int,
        title: str,
        class_name: str = "",
        expires_at: str,
        checkout_mode: str = "button",
        student_id: str = "",
        student_name: str = "",
        submit_fn: Callable[[str], dict],
        force_checkin: bool = False,
        force_topmost_interval_sec: int = 3,
        force_emergency_hash: str = "",
        origin: str = "",
    ) -> dict:
        """签退弹窗：一键按钮 / 个人密码 / 教师口令 / 九宫格手势。"""
        mode = str(checkout_mode or "button").strip().lower()
        return self._show(
            session_type="checkout",
            session_id=session_id,
            title=title,
            question=class_name,
            options=[],
            expires_at=expires_at,
            submit_fn=submit_fn,
            extra={
                "checkout_mode": mode,
                "student_id": str(student_id or ""),
                "student_name": str(student_name or ""),
                "force_checkin": bool(force_checkin),
                "force_topmost_interval_sec": max(1, min(30, int(force_topmost_interval_sec or 3))),
                "force_emergency_hash": str(force_emergency_hash or "").strip(),
                "origin": origin,
            },
        )

    def cancel_force(self, *, session_id: int = 0, allow_close: bool = True, reason: str = "") -> None:
        if not self._enabled:
            return
        if self._ui_thread and self._ui_thread.is_alive():
            self._commands.put(("cancel_force", {
                "session_id": int(session_id or 0),
                "allow_close": bool(allow_close),
                "reason": str(reason or "").strip(),
            }))

    def close(self, *, session_id: int = 0, reason: str = "", session_type: str = "", origin: str = "") -> None:
        if not self._enabled:
            return
        if self._ui_thread and self._ui_thread.is_alive():
            self._commands.put(("close", {"session_id": int(session_id or 0), "reason": str(reason or "").strip(),
                                         "session_type": session_type, "origin": origin}))

    def reveal(self, *, session_id: int, session_type: str, origin: str = "") -> None:
        """Raise an existing window without clearing the student's input."""
        if self.is_active(session_id, session_type, origin):
            self._commands.put(("reveal", {"session_id": session_id, "session_type": session_type, "origin": origin}))

    def update_session_meta(
        self,
        *,
        session_id: int,
        title: str = "",
        class_name: str = "",
        expires_at: str = "",
        checkin_mode: str = "",
        require_password: bool | None = None,
    ) -> None:
        """更新正在显示的签到弹窗的截止时间/标题/班级/验证模式（不重新弹窗）。"""
        if not self._enabled:
            return
        if self._ui_thread and self._ui_thread.is_alive():
            self._commands.put((
                "update_meta",
                {
                    "session_id": int(session_id or 0),
                    "title": str(title or ""),
                    "class_name": str(class_name or ""),
                    "expires_at": str(expires_at or ""),
                    "checkin_mode": str(checkin_mode or ""),
                    "require_password": require_password,
                },
            ))

    def _show(
        self,
        *,
        session_type: str,
        session_id: int,
        title: str,
        question: str,
        options: List[str],
        expires_at: str,
        submit_fn: Callable[[str, int], dict],
        extra: dict | None = None,
    ) -> dict:
        if not self._enabled:
            return {"ok": False, "error": "interaction popup is disabled by config"}

        try:
            sid = int(session_id)
        except Exception:
            return {"ok": False, "error": "session_id must be int"}
        if sid <= 0:
            return {"ok": False, "error": "invalid session_id"}

        if not callable(submit_fn):
            return {"ok": False, "error": "submit_fn must be callable"}

        # Different interaction tables can allocate the same numeric ID.
        origin = str((extra or {}).get("origin", ""))
        if self.is_active(sid, session_type, origin):
            return {"ok": True, "already_showing": True}

        if not self._ensure_ui_thread():
            with self._lock:
                le = str(self._last_error or "").strip()
            err = "cannot initialize interaction popup UI"
            if le:
                err = f"{err}: {le}"
            return {"ok": False, "error": err}

        payload = {
            "session_type": str(session_type or "").strip(),
            "session_id": sid,
            "title": str(title or "").strip(),
            "question": str(question or "").strip(),
            "options": [str(x or "").strip() for x in (options or [])],
            "expires_at": str(expires_at or "").strip(),
            "submit_fn": submit_fn,
        }
        if isinstance(extra, dict):
            payload.update(extra)

        with self._lock:
            self._state = _PopupState(session_id=sid, session_type=payload["session_type"], responded=False, submitting=False, origin=origin)

        self._commands.put(("show", payload))
        return {"ok": True}

    def shutdown(self) -> None:
        """Stop background UI thread / native WebView2 host process cleanly."""
        ev = getattr(self, "_shutdown_event", None)
        if ev is not None:
            ev.set()
        ctrl = getattr(self, "_native_ctrl", None)
        if ctrl is not None:
            try:
                ctrl.close()
            except Exception:
                pass
        try:
            self._commands.put(("__shutdown__", {}))
        except Exception:
            pass

    def _should_use_native(self) -> bool:
        fb = getattr(self, "_native_fallback_event", None)
        if fb is not None and fb.is_set():
            return False
        try:
            from .interaction_ui_process import should_use_native_interaction
            return bool(should_use_native_interaction())
        except Exception:
            return False

    def _ensure_ui_thread(self) -> bool:
        with self._ui_start_lock:
            if not self._ui_thread or not self._ui_thread.is_alive():
                self._ui_ready.clear()
                self._last_error = ""
                target = self._native_ui_loop if self._should_use_native() else self._ui_loop
                self._ui_thread = threading.Thread(target=target, name="classroom-interaction-ui", daemon=True)
                self._ui_thread.start()
            ready = self._ui_ready.wait(timeout=2.0)
            return bool(ready and self._ui_thread.is_alive() and not self._last_error)

    def _native_ui_loop(self) -> None:
        """Command pump for native WebView2 host; seamlessly falls back to legacy Tk `_ui_loop`."""
        try:
            from .interaction_ui_process import InteractionUserProcessController
        except Exception as exc:
            _log.warning("interaction native controller import failed, falling back to Tk: %s", exc)
            self._ui_loop()
            return

        fb_event = getattr(self, "_native_fallback_event", None)
        if fb_event is None:
            fb_event = threading.Event()
            self._native_fallback_event = fb_event
        stop_event = getattr(self, "_shutdown_event", None)
        if stop_event is None:
            stop_event = threading.Event()
            self._shutdown_event = stop_event

        def _on_fallback(reason: str = "") -> None:
            _log.warning("interaction popup switching to legacy Tk fallback: %s", reason or "native_unavailable")
            fb_event.set()

        native_ctrl = InteractionUserProcessController(
            controller=self,
            topmost=self._topmost,
            auto_close_sec=self._auto_close_sec,
            unlock_token=self._unlock_token,
            on_fallback=_on_fallback,
        )
        self._native_ctrl = native_ctrl
        self._ui_ready.set()

        replay_buffer: list[tuple[str, dict]] = []
        fallback_triggered = False

        try:
            while not stop_event.is_set():
                if fb_event.is_set():
                    fallback_triggered = True
                    break
                try:
                    op, payload = self._commands.get(timeout=0.1)
                except queue.Empty:
                    continue

                if op == "__shutdown__":
                    break
                if op == "show":
                    replay_buffer = [("show", payload)]
                    if not native_ctrl.show(payload):
                        fb_event.set()
                        fallback_triggered = True
                        break
                elif op == "close":
                    replay_buffer = []
                    native_ctrl.close_session(
                        session_id=int(payload.get("session_id") or 0),
                        reason=str(payload.get("reason") or ""),
                        session_type=str(payload.get("session_type") or ""),
                        origin=str(payload.get("origin") or ""),
                    )
                elif op == "reveal":
                    native_ctrl.reveal(
                        session_id=int(payload.get("session_id") or 0),
                        session_type=str(payload.get("session_type") or ""),
                        origin=str(payload.get("origin") or ""),
                    )
                elif op == "reveal_pick":
                    if not native_ctrl._ready_event.is_set():
                        replay_buffer.append(("reveal_pick", payload))
                    native_ctrl.reveal_random_pick(
                        session_id=int(payload.get("session_id") or 0),
                        draw_no=int(payload.get("draw_no") or 0),
                        revealed_count=int(payload.get("revealed_count") or 0),
                        draw_id=str(payload.get("draw_id") or ""),
                    )
                elif op == "update_meta":
                    if replay_buffer:
                        replay_buffer.append(("update_meta", payload))
                    native_ctrl.update_session_meta(
                        session_id=int(payload.get("session_id") or 0),
                        title=str(payload.get("title") or ""),
                        class_name=str(payload.get("class_name") or ""),
                        expires_at=str(payload.get("expires_at") or ""),
                        checkin_mode=str(payload.get("checkin_mode") or ""),
                        require_password=payload.get("require_password"),
                    )
                elif op == "update_number_bomb":
                    if replay_buffer and replay_buffer[0][0] == "show":
                        base_pl = replay_buffer[0][1]
                        if (base_pl.get("session_type") == "number_bomb"
                                and int(base_pl.get("session_id") or 0) == int(payload.get("session_id") or 0)):
                            merged = dict(base_pl)
                            merged.update(payload)
                            merged["session_type"] = "number_bomb"
                            merged["submit_fn"] = base_pl.get("submit_fn")
                            replay_buffer[0] = ("show", merged)
                    native_ctrl.update_number_bomb(payload)
                elif op == "cancel_force":
                    native_ctrl.cancel_force(
                        session_id=int(payload.get("session_id") or 0),
                        allow_close=bool(payload.get("allow_close", True)),
                        reason=str(payload.get("reason") or ""),
                    )
        finally:
            try:
                native_ctrl.close()
            except Exception:
                pass
            if self._native_ctrl is native_ctrl:
                self._native_ctrl = None

        if fallback_triggered and not stop_event.is_set():
            tail: list[tuple[str, dict]] = []
            while True:
                try:
                    tail.append(self._commands.get_nowait())
                except queue.Empty:
                    break
            for item in replay_buffer + tail:
                if item[0] != "__shutdown__":
                    self._commands.put(item)
            self._ui_loop()

    def _ui_loop(self) -> None:
        try:
            import tkinter as tk
            from tkinter import font as tkfont
        except Exception as e:
            with self._lock:
                self._last_error = f"tkinter import failed: {e}"
            _log.warning("tkinter import failed: %s", str(e))
            self._ui_ready.set()
            return

        # customtkinter 是必装依赖 (requirements.txt) — 失败时记日志并禁用弹窗
        try:
            import customtkinter as ctk  # noqa: F401
        except ImportError:
            with self._lock:
                self._last_error = "customtkinter not installed"
            _log.warning("customtkinter not installed; interaction popup disabled. "
                         "run 'pip install customtkinter' on this client.")
            self._ui_ready.set()
            return

        # 进程级 DPI 感知:之前默认按 96 DPI 渲染,高分屏看着挤又糊。
        # 失败静默(可能其他窗口已设过 / 非 Windows / 接口不可用)。
        try:
            import ctypes  # type: ignore
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass

        # customtkinter 全局主题:深色 + 蓝色调,与积分详情窗口风格一致
        try:
            ctk.set_appearance_mode("dark")
            ctk.set_default_color_theme("dark-blue")
        except Exception:
            pass

        # 配色 (CTk 用 fg_color/text_color,但保留 tk hex 字符串)
        BG = "#101522"
        BG_CARD = "#1a2234"
        FG = "#e7ecf6"
        FG_DIM = "#9aa6be"
        QUESTION_FG = "#dbe4ff"
        OK_COLOR = "#39d98a"
        WARN_COLOR = "#ffbf66"
        ERROR_COLOR = "#ff7b7b"
        REWARD_BG = "#1f3a2d"
        REWARD_HOVER = "#2a4a39"
        REWARD_FG = "#d9ffe9"
        INFO_BG = "#1e3a5f"
        INFO_HOVER = "#274a7a"
        INFO_FG = "#dbe8ff"
        OPT_BG = "#212a3d"
        OPT_HOVER = "#2b3750"
        CLOSE_BG = "#2a2f3a"
        CLOSE_HOVER = "#3a4252"
        ENTRY_BG = "#1e2636"

        # 统一字体:不指定 family 时 Tk 在中文 Windows 上回退到宋体,笔画细而密。
        # 整个客户端的其它窗口都用 Microsoft YaHei UI,这里跟上。
        _UI_FAMILY = "Microsoft YaHei UI"

        def _uifont(size: int, weight: str = "normal"):
            """tk 版字体 — 给 image zoom 工具栏 / image label 这种仍用 tk 的地方用。"""
            try:
                return tkfont.Font(family=_UI_FAMILY, size=int(size), weight=weight)
            except Exception:
                return tkfont.Font(size=int(size), weight=weight)

        def _ctkfont(size: int, weight: str = "normal"):
            try:
                return ctk.CTkFont(family=_UI_FAMILY, size=int(size), weight=weight)
            except Exception:
                return _uifont(size, weight)

        try:
            root = tk.Tk()
            root.withdraw()
            root.title(brand_window_title('课堂互动（后台窗口）'))
            apply_window_icon(root, "interaction")

            win = ctk.CTkToplevel(root, fg_color=BG)
            prepare_window_hidden(win)
            apply_window_icon(win, "interaction")
            win.title(brand_window_title("课堂互动"))
            # 允许垂直缩放:随堂小测可能带图片 / 选项多
            win.resizable(False, True)
            try:
                win.attributes("-topmost", bool(self._topmost))
            except Exception:
                pass

            header = ctk.CTkLabel(
                win, text="课堂互动", text_color=FG,
                font=_ctkfont(20, "bold"), anchor="w",
            )
            header.pack(padx=24, pady=(20, 4), anchor="w", fill="x")

            sub = ctk.CTkLabel(
                win, text="", text_color=FG_DIM,
                font=_ctkfont(11), anchor="w",
            )
            sub.pack(padx=24, pady=(0, 12), anchor="w", fill="x")

            question_label = ctk.CTkLabel(
                win, text="", text_color=QUESTION_FG,
                font=_ctkfont(15), anchor="w", justify="left",
                wraplength=620,
            )
            question_label.pack(padx=24, pady=(0, 14), anchor="w", fill="x")

            # 滚动选项区:CTkScrollableFrame 内置滚动条 + mousewheel,免自制
            options_frame = ctk.CTkScrollableFrame(
                win, fg_color="transparent",
                scrollbar_button_color="#26303f",
                scrollbar_button_hover_color="#3a4a66",
                width=620, height=480,
            )
            options_frame.pack(padx=20, pady=(0, 12), fill="both", expand=True)

            status_label = ctk.CTkLabel(
                win, text="", text_color=FG_DIM,
                font=_ctkfont(12), anchor="w",
            )
            status_label.pack(padx=24, pady=(0, 8), anchor="w", fill="x")

            footer = ctk.CTkFrame(win, fg_color="transparent")
            footer.pack(padx=24, pady=(0, 18), fill="x")

            close_btn = ctk.CTkButton(
                footer, text="关闭", state="disabled",
                fg_color=CLOSE_BG, hover_color=CLOSE_HOVER, text_color=FG,
                corner_radius=8, font=_ctkfont(12),
                width=96, height=34,
            )
            close_btn.pack(side="right")

            # 可变状态
            current = {"session_id": 0, "submit_fn": None, "buttons": [], "expires_dt": None, "expires_at": "", "options": []}

            def _set_status(text: str, *, color: str = FG_DIM) -> None:
                try:
                    status_label.configure(text=text, text_color=color)
                except Exception:
                    pass

            def _clear_buttons() -> None:
                for child in list(options_frame.winfo_children()):
                    try:
                        child.destroy()
                    except Exception:
                        pass
                current["buttons"] = []
                # 重置滚动位置 — CTkScrollableFrame 暴露内置 canvas 做这个
                try:
                    options_frame._parent_canvas.yview_moveto(0.0)
                except Exception:
                    pass

            # ── 随机选人头像：后台线程下载 → UI 线程转 PhotoImage ──
            # ponytail: 每 session 一组小图内存缓存，换会话整体清空，不设上限
            avatar_photos: dict = {}
            avatar_pending: set = set()
            asset_base_holder = [""]
            pick_ctrl: dict = {"reveal_now": None}
            pending_pick_reveals: dict = {}

            def _download_avatar(fid: str, base: str, generation: int) -> None:
                if not base:
                    return
                url = f"{base}/api/points-shop/assets/{fid}"
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "classroom-client/pick"})
                    ctx = _QUIZ_IMAGE_SSL_CTX if url.lower().startswith("https://") else None
                    with urllib.request.urlopen(req, timeout=5.0, context=ctx) as resp:
                        data = resp.read()
                    self._commands.put(("avatar_bytes", {"file_id": fid, "data": data, "generation": generation}))
                except Exception as e:
                    _log.warning("pick avatar download failed (%s): %s", url, e)

            def _download_avatar_batch(fids: list, base: str, generation: int) -> None:
                for fid in fids:
                    if pick_ctrl.get("generation") != generation:
                        return
                    _download_avatar(fid, base, generation)

            def _store_avatar(payload: dict) -> None:
                if payload.get("generation") != pick_ctrl.get("generation"):
                    return
                fid = str(payload.get("file_id", "") or "")
                data = payload.get("data") or b""
                if not fid or not data:
                    return
                try:
                    from PIL import Image, ImageOps
                    img = Image.open(io.BytesIO(data))
                    img.load()
                    img = ImageOps.fit(img.convert("RGBA"), (192, 192))
                    avatar_photos[fid] = ctk.CTkImage(light_image=img, dark_image=img, size=(96, 96))
                    avatar_pending.discard(fid)
                    refresh = pick_ctrl.get("refresh_avatar")
                    if callable(refresh):
                        refresh()
                except Exception:
                    _log.debug("pick avatar decode failed: %s", fid, exc_info=True)

            _AVATAR_PALETTE = [
                "#f43f5e", "#8b5cf6", "#0ea5e9", "#10b981",
                "#f59e0b", "#ec4899", "#6366f1", "#14b8a6",
            ]

            def _avatar_fallback_color(name: str) -> str:
                h = 0
                for ch in name or "":
                    h = (h * 31 + ord(ch)) & 0xFFFFFFFF
                return _AVATAR_PALETTE[h % len(_AVATAR_PALETTE)]

            def _open_image_zoom(pil_original) -> None:
                """点击图片弹出可缩放的查看窗口。

                支持滚轮缩放(以鼠标为中心)、左键拖拽平移、工具栏按钮、键盘
                快捷键 (+/-/0/1, Esc)。初次打开按窗口大小自适应,后续操作完全
                由用户控制。
                """
                if pil_original is None:
                    return
                try:
                    from PIL import Image as _Image, ImageTk as _ImageTk
                except Exception:
                    return
                try:
                    ow = int(getattr(pil_original, "width", 0) or 0)
                    oh = int(getattr(pil_original, "height", 0) or 0)
                    if ow <= 0 or oh <= 0:
                        return

                    zoom = tk.Toplevel(root)
                    apply_window_icon(zoom, "image-view")
                    zoom.title(brand_window_title("查看图片"))
                    zoom.configure(bg="#05080f")
                    try:
                        zoom.attributes("-topmost", bool(self._topmost))
                    except Exception:
                        pass

                    sw = int(zoom.winfo_screenwidth() or 1200)
                    sh = int(zoom.winfo_screenheight() or 800)
                    ww = min(max(720, int(sw * 0.8)), max(720, sw - 80))
                    wh = min(max(540, int(sh * 0.8)), max(540, sh - 100))
                    x = max(0, (sw - ww) // 2)
                    y = max(0, (sh - wh) // 2)
                    zoom.geometry(f"{ww}x{wh}+{x}+{y}")
                    zoom.minsize(480, 360)

                    # 顶部工具栏(深色,固定高度)
                    toolbar = tk.Frame(zoom, bg="#0c1220", height=46)
                    toolbar.pack(side="top", fill="x")
                    toolbar.pack_propagate(False)

                    # 画布区
                    canvas = tk.Canvas(
                        zoom, bg="#05080f",
                        highlightthickness=0, borderwidth=0, cursor="fleur",
                    )
                    canvas.pack(side="top", fill="both", expand=True)

                    zstate = {
                        "scale": 1.0,
                        "min_scale": 0.05,
                        "max_scale": 16.0,
                        "img_x": ww // 2,
                        "img_y": (wh - 46) // 2,
                        "image_id": None,
                        "photo": None,
                        "drag_origin": None,
                        "fit_done": False,
                        "render_after": None,
                    }

                    info_label = tk.Label(
                        toolbar, text="", bg="#0c1220", fg="#9aa6be",
                        font=_uifont(11),
                    )
                    info_label.pack(side="right", padx=14)

                    def _update_info():
                        pct = int(round(zstate["scale"] * 100))
                        info_label.config(
                            text=f"{ow}×{oh}   {pct}%   滚轮缩放 · 拖拽平移 · +/- 缩放 · 0 适合 · 1 原图 · Esc 关闭"
                        )

                    def _do_render():
                        zstate["render_after"] = None
                        scale = zstate["scale"]
                        nw = max(1, int(round(ow * scale)))
                        nh = max(1, int(round(oh * scale)))
                        try:
                            if scale < 1.0:
                                resample = _Image.LANCZOS
                            elif scale <= 1.001:
                                resample = _Image.NEAREST
                            else:
                                resample = _Image.BILINEAR
                            img = pil_original.resize((nw, nh), resample=resample)
                            photo = _ImageTk.PhotoImage(img, master=zoom)
                        except Exception as exc:
                            _log.warning("image zoom render failed scale=%.3f: %s", scale, exc)
                            return
                        zstate["photo"] = photo
                        if zstate["image_id"] is None:
                            zstate["image_id"] = canvas.create_image(
                                zstate["img_x"], zstate["img_y"],
                                anchor="center", image=photo,
                            )
                        else:
                            canvas.itemconfigure(zstate["image_id"], image=photo)
                            canvas.coords(
                                zstate["image_id"],
                                zstate["img_x"], zstate["img_y"],
                            )
                        _update_info()

                    def _schedule_render():
                        # 滚轮连续触发时合并到下一帧,避免每次都重采样大图
                        if zstate.get("render_after"):
                            return
                        try:
                            zstate["render_after"] = zoom.after(15, _do_render)
                        except Exception:
                            _do_render()

                    def _fit_to_window():
                        cw = max(1, canvas.winfo_width())
                        ch = max(1, canvas.winfo_height())
                        fit = min(cw / ow, ch / oh, 1.0)
                        if fit <= 0:
                            fit = 1.0
                        zstate["scale"] = fit
                        zstate["img_x"] = cw // 2
                        zstate["img_y"] = ch // 2
                        _do_render()

                    def _reset_actual():
                        cw = max(1, canvas.winfo_width())
                        ch = max(1, canvas.winfo_height())
                        zstate["scale"] = 1.0
                        zstate["img_x"] = cw // 2
                        zstate["img_y"] = ch // 2
                        _do_render()

                    def _apply_zoom(new_scale, anchor_x=None, anchor_y=None):
                        new_scale = max(
                            zstate["min_scale"],
                            min(zstate["max_scale"], float(new_scale)),
                        )
                        old_scale = zstate["scale"]
                        if abs(new_scale - old_scale) / max(old_scale, 1e-6) < 0.005:
                            return
                        cw = canvas.winfo_width()
                        ch = canvas.winfo_height()
                        if anchor_x is None:
                            anchor_x = cw // 2
                        if anchor_y is None:
                            anchor_y = ch // 2
                        ratio = new_scale / old_scale
                        dx = zstate["img_x"] - anchor_x
                        dy = zstate["img_y"] - anchor_y
                        zstate["img_x"] = int(round(anchor_x + dx * ratio))
                        zstate["img_y"] = int(round(anchor_y + dy * ratio))
                        zstate["scale"] = new_scale
                        _schedule_render()

                    def _on_mousewheel(event):
                        delta = getattr(event, "delta", 0)
                        if not delta:
                            n = getattr(event, "num", 0)
                            if n == 4:
                                delta = 120
                            elif n == 5:
                                delta = -120
                        if not delta:
                            return "break"
                        step = 1.2 if delta > 0 else (1.0 / 1.2)
                        _apply_zoom(zstate["scale"] * step, event.x, event.y)
                        return "break"

                    def _on_press(event):
                        zstate["drag_origin"] = (
                            event.x, event.y,
                            zstate["img_x"], zstate["img_y"],
                        )

                    def _on_motion(event):
                        origin = zstate.get("drag_origin")
                        if not origin:
                            return
                        x0, y0, ix, iy = origin
                        zstate["img_x"] = ix + (event.x - x0)
                        zstate["img_y"] = iy + (event.y - y0)
                        if zstate["image_id"] is not None:
                            canvas.coords(
                                zstate["image_id"],
                                zstate["img_x"], zstate["img_y"],
                            )

                    def _on_release(_event):
                        zstate["drag_origin"] = None

                    def _on_canvas_configure(_event):
                        # 第一次得到真实尺寸时按窗口适配,后续 resize 不再自动重设
                        if not zstate["fit_done"]:
                            zstate["fit_done"] = True
                            _fit_to_window()

                    def _make_btn(parent, text, cmd):
                        # ctk 已在 _ui_loop 顶部 import 过(必装),这里复用
                        try:
                            b = ctk.CTkButton(
                                parent, text=text, command=cmd,
                                fg_color="#1a2030", hover_color="#2b3750",
                                text_color="#e7ecf6",
                                corner_radius=8,
                                font=ctk.CTkFont(family="Microsoft YaHei UI", size=11),
                                height=30,
                            )
                        except Exception:
                            b = tk.Button(
                                parent, text=text, command=cmd,
                                bg="#1a2030", fg="#e7ecf6",
                                activebackground="#2b3750", activeforeground="#e7ecf6",
                                relief="flat", borderwidth=0,
                                font=_uifont(11),
                                padx=12, pady=5, cursor="hand2",
                            )
                        return b

                    _make_btn(toolbar, "− 缩小",
                              lambda: _apply_zoom(zstate["scale"] / 1.25)
                              ).pack(side="left", padx=(10, 3), pady=8)
                    _make_btn(toolbar, "+ 放大",
                              lambda: _apply_zoom(zstate["scale"] * 1.25)
                              ).pack(side="left", padx=3, pady=8)
                    _make_btn(toolbar, "适合窗口", _fit_to_window
                              ).pack(side="left", padx=3, pady=8)
                    _make_btn(toolbar, "1:1 原图", _reset_actual
                              ).pack(side="left", padx=3, pady=8)
                    _make_btn(toolbar, "关闭", lambda: zoom.destroy()
                              ).pack(side="left", padx=3, pady=8)

                    canvas.bind("<MouseWheel>", _on_mousewheel)
                    canvas.bind("<Button-4>", _on_mousewheel)
                    canvas.bind("<Button-5>", _on_mousewheel)
                    canvas.bind("<ButtonPress-1>", _on_press)
                    canvas.bind("<B1-Motion>", _on_motion)
                    canvas.bind("<ButtonRelease-1>", _on_release)
                    canvas.bind("<Double-Button-1>", lambda _e: _fit_to_window())
                    canvas.bind("<Configure>", _on_canvas_configure)
                    zoom.bind("<Escape>", lambda _e: zoom.destroy())
                    zoom.bind("<plus>", lambda _e: _apply_zoom(zstate["scale"] * 1.25))
                    zoom.bind("<equal>", lambda _e: _apply_zoom(zstate["scale"] * 1.25))
                    zoom.bind("<KP_Add>", lambda _e: _apply_zoom(zstate["scale"] * 1.25))
                    zoom.bind("<minus>", lambda _e: _apply_zoom(zstate["scale"] / 1.25))
                    zoom.bind("<KP_Subtract>", lambda _e: _apply_zoom(zstate["scale"] / 1.25))
                    zoom.bind("<Key-0>", lambda _e: _fit_to_window())
                    zoom.bind("<Key-1>", lambda _e: _reset_actual())

                    _update_info()
                    zoom.focus_force()
                except Exception as exc:
                    _log.warning("image zoom open failed: %s", exc)

            def _bind_image_click(label_widget, pil_original) -> None:
                if pil_original is None:
                    return
                try:
                    label_widget.config(cursor="hand2")
                    label_widget.bind("<Button-1>", lambda _e, p=pil_original: _open_image_zoom(p))
                except Exception:
                    pass

            def _bind_dynamic_wraplength(widget, *, padding: int = 30) -> None:
                """让 widget 的 wraplength 跟随实际宽度变化,避免长文本被横向裁掉。

                tk.Button/Label 的 ``wraplength`` 是写死像素值,如果窗口比预设值窄,
                文本就会超出可视区域(显示不完整),所以在 ``<Configure>`` 时根据实际
                宽度重新设一次。
                """
                def _on_resize(event, w=widget, pad=padding):
                    try:
                        new_wrap = max(120, int(event.width) - int(pad))
                        if int(w.cget("wraplength") or 0) != new_wrap:
                            w.configure(wraplength=new_wrap)
                    except Exception:
                        pass
                try:
                    widget.bind("<Configure>", _on_resize)
                except Exception:
                    pass

            def _disable_buttons(disabled: bool) -> None:
                for b in current.get("buttons") or []:
                    try:
                        b.configure(state=("disabled" if disabled else "normal"))
                    except Exception:
                        pass

            def _stop_force_mode(*, allow_close: bool = False, reason: str = "") -> None:
                was_forced = bool(current.get("force_fullscreen"))
                current["force_fullscreen"] = False
                if allow_close:
                    current["force_released"] = True
                if was_forced:
                    try:
                        win.attributes("-fullscreen", False)
                        win.attributes("-topmost", False if allow_close else bool(self._topmost))
                    except Exception:
                        pass
                    _center_window()
                if reason:
                    _set_status(reason, color=WARN_COLOR)
                _refresh_close_state()

            def _close_window() -> None:
                with self._lock:
                    self._state.ended = True
                current["force_fullscreen"] = False
                current["force_released"] = False
                try:
                    win.attributes("-fullscreen", False)
                except Exception:
                    pass
                pick_ctrl["generation"] = pick_ctrl.get("generation", 0) + 1
                pick_ctrl["refresh_avatar"] = None
                try:
                    win.withdraw()
                except Exception:
                    pass

            def _schedule_window_close(delay_ms: int) -> None:
                generation = pick_ctrl.get("generation")
                def _close_if_current():
                    if pick_ctrl.get("generation") == generation:
                        _close_window()
                win.after(delay_ms, _close_if_current)

            def _is_close_allowed() -> bool:
                if current.get("force_released"):
                    return True
                with self._lock:
                    if current.get("session_type") == "number_bomb":
                        return bool(self._state.ended and (not self._state.submitting))
                    return bool((self._state.responded or self._state.ended) and (not self._state.submitting))

            def _refresh_close_state() -> None:
                try:
                    close_btn.configure(state=("normal" if _is_close_allowed() else "disabled"))
                except Exception:
                    pass

            def _try_close() -> None:
                if _is_close_allowed():
                    _close_window()
                    return
                _set_status("请先完成响应（或等待活动结束）", color=WARN_COLOR)

            close_btn.configure(command=_try_close)

            def _autosize_options() -> None:
                """把滚动区高度收缩到实际内容高度（带上限），避免简单弹窗撑出大窗。

                CTkScrollableFrame 是固定视口高度的容器、不会自适应内容；这里在
                渲染完成后量一次内容的物理高度，换算回逻辑像素再 ``configure(height=)``。
                """
                try:
                    win.update_idletasks()
                except Exception:
                    pass
                content_phys = 0
                try:
                    bbox = options_frame._parent_canvas.bbox("all")
                    if bbox:
                        content_phys = int(bbox[3]) - int(bbox[1])
                except Exception:
                    content_phys = 0
                if content_phys <= 0:
                    try:
                        content_phys = int(options_frame.winfo_reqheight() or 0)
                    except Exception:
                        content_phys = 0
                if content_phys <= 0:
                    return
                # 物理像素 → 逻辑像素（CTk configure(height=) 内部会再乘 widget_scaling）
                try:
                    content_logical = float(options_frame._reverse_widget_scaling(content_phys))
                except Exception:
                    content_logical = float(content_phys)
                # 视口高度上限：屏幕逻辑高度扣掉头部/底部后封顶，内容更高则出现滚动条
                max_h = 560
                try:
                    sh_phys = int(win.winfo_screenheight() or 1000)
                    sh_logical = float(options_frame._reverse_widget_scaling(sh_phys))
                    max_h = max(160, min(560, int(sh_logical - 280)))
                except Exception:
                    max_h = 560
                h = max(40, min(int(content_logical) + 4, max_h))
                try:
                    options_frame.configure(height=h)
                    # CTkScrollbar 默认 200(逻辑)高，会顶住 parent_frame 不让它收缩，
                    # 必须把滚动条高度也同步收下来，否则简单弹窗仍被撑高。
                    options_frame._scrollbar.configure(height=h)
                except Exception:
                    pass

            def _center_window() -> None:
                try:
                    _autosize_options()
                    win.update_idletasks()
                    # winfo_req*/winfo_screen* 都是物理像素；而 CTkToplevel.geometry()
                    # 还会把 WxH 按 window_scaling 再放大一次（X/Y 不缩放）。所以这里
                    # WxH 必须先除回逻辑像素，否则高分屏上窗口会被二次放大成 2~3 倍。
                    reqw = int(win.winfo_reqwidth() or 560)
                    reqh = int(win.winfo_reqheight() or 240)
                    sw = int(win.winfo_screenwidth() or 0)
                    sh = int(win.winfo_screenheight() or 0)
                    if sw <= 0 or sh <= 0:
                        return
                    maxw = max(320, sw - 80)
                    maxh = max(240, sh - 120)
                    ww = min(reqw, maxw)
                    wh = min(reqh, maxh)
                    x = max(0, int((sw - ww) / 2))
                    y = max(0, int((sh - wh) / 3))
                    try:
                        wscale = float(win._get_window_scaling() or 1.0)
                    except Exception:
                        wscale = 1.0
                    if wscale <= 0:
                        wscale = 1.0
                    win.geometry(f"{int(ww / wscale)}x{int(wh / wscale)}+{x}+{y}")
                except Exception:
                    pass

            def _focus_window() -> None:
                try:
                    if current.get("force_fullscreen"):
                        try:
                            win.attributes("-fullscreen", True)
                            win.attributes("-topmost", True)
                        except Exception:
                            pass
                        show_window_ready(win)
                        win.lift()
                        win.focus_force()
                    else:
                        try:
                            win.attributes("-fullscreen", False)
                        except Exception:
                            pass
                        _center_window()
                        try:
                            win.attributes("-topmost", bool(self._topmost))
                        except Exception:
                            pass
                        show_window_ready(win)
                        win.lift()
                        win.focus_force()
                except Exception:
                    pass

            def _enforce_force_topmost() -> None:
                try:
                    if current.get("force_fullscreen"):
                        with self._lock:
                            still_active = not self._state.responded and not self._state.ended
                        if still_active:
                            try:
                                if str(win.state()) == "iconic":
                                    win.deiconify()
                                win.attributes("-fullscreen", True)
                                win.attributes("-topmost", True)
                                win.lift()
                                win.focus_force()
                            except Exception:
                                pass
                finally:
                    interval_ms = max(1000, min(30000, int(current.get("force_interval_sec", 3) or 3) * 1000))
                    root.after(interval_ms, _enforce_force_topmost)

            def _open_emergency_unlock(_event=None) -> None:
                if not current.get("force_fullscreen"):
                    return
                dlg = ctk.CTkToplevel(win, fg_color=BG_CARD)
                dlg.title("应急解除强制模式")
                dlg.geometry("340x170")
                try:
                    dlg.attributes("-topmost", True)
                    dlg.transient(win)
                    dlg.grab_set()
                except Exception:
                    pass
                ctk.CTkLabel(dlg, text="输入本地应急解锁口令以退出全屏", text_color=FG, font=_ctkfont(13, "bold")).pack(pady=(16, 8), padx=16)
                code_entry = ctk.CTkEntry(dlg, show="*", fg_color=ENTRY_BG, text_color=FG, height=34)
                code_entry.pack(fill="x", padx=16, pady=(0, 8))
                err_lbl = ctk.CTkLabel(dlg, text="", text_color=ERROR_COLOR, font=_ctkfont(11))
                err_lbl.pack(pady=(0, 4))

                def _verify():
                    code = code_entry.get().strip()
                    sid_now = int(current.get("session_id") or 0)
                    em_hash = str(current.get("force_emergency_hash") or "").strip()
                    matched = False
                    if self._unlock_token and hmac.compare_digest(code.encode("utf-8"), self._unlock_token.encode("utf-8")):
                        matched = True
                    elif em_hash and code:
                        cand = hashlib.sha256(f"fc:{sid_now}:{code}".encode("utf-8")).hexdigest()
                        if hmac.compare_digest(cand.encode("utf-8"), em_hash.encode("utf-8")):
                            matched = True
                    if matched:
                        try:
                            dlg.destroy()
                        except Exception:
                            pass
                        _stop_force_mode(allow_close=True, reason="已通过应急口令解除强制模式")
                    else:
                        err_lbl.configure(text="应急口令不正确")

                ctk.CTkButton(dlg, text="确认解除", command=_verify, fg_color=INFO_BG, hover_color=INFO_HOVER, height=34).pack(fill="x", padx=16, pady=(4, 12))
                code_entry.bind("<Return>", lambda _e: _verify())
                code_entry.focus_set()

            try:
                win.bind("<Control-Alt-Shift-U>", _open_emergency_unlock)
                win.bind("<Control-Alt-Shift-u>", _open_emergency_unlock)
            except Exception:
                pass

            def _build_tk_pattern_pad(parent):
                """在 Tk 兜底窗口内构建 3x3 九宫格手势绘制组件，返回 get_pattern / clear 函数。"""
                _mids = {
                    (1, 3): 2, (3, 1): 2, (4, 6): 5, (6, 4): 5, (7, 9): 8, (9, 7): 8,
                    (1, 7): 4, (7, 1): 4, (2, 8): 5, (8, 2): 5, (3, 9): 6, (9, 3): 6,
                    (1, 9): 5, (9, 1): 5, (3, 7): 5, (7, 3): 5,
                }
                size = 216
                canvas = tk.Canvas(parent, width=size, height=size, bg=ENTRY_BG, highlightthickness=1, highlightbackground="#2b3750")
                canvas.pack(pady=(4, 4))
                hint = ctk.CTkLabel(parent, text="按住鼠标拖动连接至少 4 个点", text_color=FG_DIM, font=_ctkfont(11))
                hint.pack(pady=(0, 4))
                coords = {}
                for idx in range(9):
                    r, c = divmod(idx, 3)
                    coords[idx + 1] = (36 + c * 72, 36 + r * 72)
                selected: list[int] = []
                dragging = [False]
                cur_pt = [None]

                def _redraw():
                    canvas.delete("all")
                    for i in range(len(selected) - 1):
                        x1, y1 = coords[selected[i]]
                        x2, y2 = coords[selected[i + 1]]
                        canvas.create_line(x1, y1, x2, y2, fill="#5865f2", width=4, capstyle="round")
                    if dragging[0] and selected and cur_pt[0]:
                        x1, y1 = coords[selected[-1]]
                        canvas.create_line(x1, y1, cur_pt[0][0], cur_pt[0][1], fill="#8ea1e1", width=2, dash=(4, 4))
                    for node, (cx, cy) in coords.items():
                        active = node in selected
                        canvas.create_oval(cx - 18, cy - 18, cx + 18, cy + 18,
                                           fill=("#2b3750" if active else "#161d2b"),
                                           outline=("#5865f2" if active else "#3c4b68"), width=2)
                        canvas.create_oval(cx - 6, cy - 6, cx + 6, cy + 6,
                                           fill=("#7289da" if active else "#6c7a96"), outline="")
                        if active:
                            canvas.create_text(cx, cy - 24, text=str(selected.index(node) + 1), fill="#a5b4fc", font=("Microsoft YaHei UI", 9, "bold"))
                    hint.configure(text=(f"已连 {len(selected)} 个点" if selected else "按住鼠标拖动连接至少 4 个点"))

                def _hit(x, y):
                    for node, (cx, cy) in coords.items():
                        if (x - cx) ** 2 + (y - cy) ** 2 <= 24 ** 2:
                            return node
                    return None

                def _add(node):
                    if node is None or node in selected:
                        return
                    if selected:
                        mid = _mids.get((selected[-1], node))
                        if mid and mid not in selected:
                            selected.append(mid)
                    selected.append(node)

                def _on_down(ev):
                    selected.clear()
                    dragging[0] = True
                    cur_pt[0] = (ev.x, ev.y)
                    _add(_hit(ev.x, ev.y))
                    _redraw()

                def _on_move(ev):
                    if not dragging[0]:
                        return
                    cur_pt[0] = (ev.x, ev.y)
                    _add(_hit(ev.x, ev.y))
                    _redraw()

                def _on_up(_ev):
                    dragging[0] = False
                    cur_pt[0] = None
                    _redraw()

                canvas.bind("<ButtonPress-1>", _on_down)
                canvas.bind("<B1-Motion>", _on_move)
                canvas.bind("<ButtonRelease-1>", _on_up)
                _redraw()

                def _clear():
                    selected.clear()
                    _redraw()

                ctk.CTkButton(parent, text="清除重画", command=_clear, fg_color=OPT_BG, hover_color=OPT_HOVER, height=28, width=100, font=_ctkfont(12)).pack(pady=(0, 6))
                return lambda: "-".join(str(n) for n in selected)

            def _submit_async(action: str, option_index: int) -> None:
                submit_fn = current.get("submit_fn")
                sid = int(current.get("session_id") or 0)
                if not callable(submit_fn) or sid <= 0:
                    _set_status("无法提交：连接未就绪", color="#ff7b7b")
                    _disable_buttons(False)
                    return

                def _work():
                    res = {}
                    try:
                        res = submit_fn(action, int(option_index))
                    except Exception as e:
                        res = {"ok": False, "error": str(e)}
                    self._commands.put(("submit_done", {"session_id": sid, "action": action, "option_index": int(option_index), "res": res}))

                threading.Thread(target=_work, name="interaction-submit", daemon=True).start()

            def _on_click(action: str, option_index: int) -> None:
                with self._lock:
                    if self._state.submitting or self._state.responded or self._state.ended:
                        return
                    self._state.submitting = True

                _disable_buttons(True)
                _set_status("提交中...", color="#9aa6be")
                _submit_async(action, option_index)

            def _mark_ended(reason: str) -> None:
                with self._lock:
                    if self._state.responded or self._state.ended:
                        return
                    self._state.ended = True
                    self._state.submitting = False

                _disable_buttons(True)
                _refresh_close_state()

                if reason == "expired":
                    _set_status("活动已结束，可关闭", color="#ffbf66")
                elif reason == "closed":
                    _set_status("老师已结束本次活动，可关闭", color="#ffbf66")
                else:
                    _set_status("活动已结束，可关闭", color="#ffbf66")

            def _render(payload: dict) -> None:
                pick_ctrl["generation"] = pick_ctrl.get("generation", 0) + 1
                generation = pick_ctrl["generation"]
                pick_ctrl["reveal_now"] = None
                pick_ctrl["refresh_avatar"] = None
                def _pick_after(delay, callback):
                    def guarded():
                        if pick_ctrl.get("generation") == generation:
                            callback()
                    win.after(max(0, int(delay)), guarded)
                stype = str(payload.get("session_type", "") or "")
                sid = int(payload.get("session_id") or 0)
                title = str(payload.get("title", "") or "")
                question = str(payload.get("question", "") or "")
                opts = payload.get("options") or []
                expires_at = str(payload.get("expires_at", "") or "")
                submit_fn = payload.get("submit_fn")
                poll_counts = payload.get("poll_counts") or []
                response_count = payload.get("response_count", 0)
                target_count = payload.get("target_count", 0)
                closed_at = str(payload.get("closed_at", "") or "")
                status_text = str(payload.get("status", "") or "")

                current["session_id"] = sid
                current["session_type"] = stype
                current["origin"] = str(payload.get("origin", ""))
                current["draw_no"] = payload.get("draw_no", 0)
                current["draw_id"] = payload.get("draw_id", "")
                current["submit_fn"] = submit_fn
                current["expires_at"] = expires_at
                current["expires_dt"] = _parse_iso_datetime(expires_at)
                current["expire_close_scheduled"] = False
                current["force_fullscreen"] = bool(payload.get("force_checkin", False))
                current["force_interval_sec"] = max(1, min(30, int(payload.get("force_topmost_interval_sec", 3) or 3)))
                current["force_emergency_hash"] = str(payload.get("force_emergency_hash") or "").strip()
                current["force_released"] = False
                # A queued close may have ended the previous window after the
                # producer staged this show. Install the rendered state here too.
                with self._lock:
                    self._state = _PopupState(
                        session_id=sid, session_type=stype,
                        origin=current["origin"],
                        ended=stype in ("poll_results", "quick_quiz_results", "random_pick"),
                    )

                _clear_buttons()
                current["options"] = opts if isinstance(opts, list) else []

                # 按互动类型收窄滚动区 + 同步问题标签换行宽度，简单弹窗不再过宽
                target_w = _OPTIONS_WIDTH_BY_TYPE.get(stype, _OPTIONS_WIDTH_DEFAULT)
                try:
                    options_frame.configure(width=target_w)
                    question_label.configure(wraplength=max(240, target_w))
                except Exception:
                    pass

                if stype == "checkin":
                    require_password = bool(payload.get("require_password", True))
                    checkin_mode = str(payload.get("checkin_mode") or ("password" if require_password else "none")).strip().lower()
                    if checkin_mode not in ("none", "password", "passcode", "gesture"):
                        checkin_mode = "password" if require_password else "none"
                    header.configure(text="课堂签到（强制模式）" if current.get("force_fullscreen") else "课堂签到")
                    _mode_prompts = {
                        "none": "请输入学号完成签到",
                        "password": "请输入学号和密码完成签到",
                        "passcode": "请输入学号和教师口令完成签到",
                        "gesture": "请输入学号并绘制九宫格图案完成签到",
                    }
                    question_label.configure(text=title or _mode_prompts[checkin_mode])
                    if question:
                        sub.configure(text=f"班级：{question}")

                    id_frame = ctk.CTkFrame(options_frame, fg_color="transparent")
                    id_frame.pack(fill="x", pady=(4, 6))
                    ctk.CTkLabel(id_frame, text="学号", text_color=FG_DIM,
                                 font=_ctkfont(13), width=56, anchor="w").pack(side="left")
                    id_entry = ctk.CTkEntry(
                        id_frame, font=_ctkfont(15),
                        fg_color=ENTRY_BG, border_color="#2b3750", border_width=1,
                        text_color=FG, corner_radius=8, height=36,
                    )
                    id_entry.pack(side="left", fill="x", expand=True, padx=(8, 0))

                    cred_entry = None
                    get_gesture = None
                    if checkin_mode in ("password", "passcode"):
                        pw_frame = ctk.CTkFrame(options_frame, fg_color="transparent")
                        pw_frame.pack(fill="x", pady=(2, 10))
                        ctk.CTkLabel(
                            pw_frame, text=("密码" if checkin_mode == "password" else "口令"),
                            text_color=FG_DIM, font=_ctkfont(13), width=56, anchor="w",
                        ).pack(side="left")
                        cred_entry = ctk.CTkEntry(
                            pw_frame, font=_ctkfont(15),
                            show=("*" if checkin_mode == "password" else ""),
                            fg_color=ENTRY_BG, border_color="#2b3750", border_width=1,
                            text_color=FG, corner_radius=8, height=36,
                        )
                        cred_entry.pack(side="left", fill="x", expand=True, padx=(8, 0))
                    elif checkin_mode == "gesture":
                        get_gesture = _build_tk_pattern_pad(options_frame)

                    def _do_checkin():
                        student_id = id_entry.get().strip()
                        if checkin_mode == "gesture" and callable(get_gesture):
                            credential = get_gesture()
                        elif cred_entry is not None:
                            credential = cred_entry.get().strip()
                        else:
                            credential = ""
                        if not student_id:
                            _set_status("请输入学号", color="#ffbf66")
                            return
                        if checkin_mode == "password" and not credential:
                            _set_status("请输入密码", color="#ffbf66")
                            return
                        if checkin_mode == "passcode" and not credential:
                            _set_status("请输入签到口令", color="#ffbf66")
                            return
                        if checkin_mode == "gesture" and len([x for x in credential.split("-") if x]) < 4:
                            _set_status("请至少连接 4 个点完成九宫格手势", color="#ffbf66")
                            return
                        with self._lock:
                            if self._state.submitting or self._state.responded or self._state.ended:
                                return
                            self._state.submitting = True
                        _disable_buttons(True)
                        _set_status("签到中...", color="#9aa6be")

                        def _work():
                            res = {}
                            try:
                                res = submit_fn(student_id, credential)
                            except Exception as e:
                                res = {"ok": False, "error": str(e)}
                            self._commands.put(("submit_done", {"session_id": sid, "origin": payload.get("origin", ""), "action": "checkin_request", "option_index": -1, "res": res}))
                        threading.Thread(target=_work, name="checkin-submit", daemon=True).start()

                    checkin_btn = ctk.CTkButton(
                        options_frame, text="签到", command=_do_checkin,
                        fg_color=REWARD_BG, hover_color=REWARD_HOVER, text_color=REWARD_FG,
                        corner_radius=10, font=_ctkfont(15, "bold"),
                        height=48,
                    )
                    checkin_btn.pack(fill="x", pady=(6, 2))
                    current["buttons"].append(checkin_btn)
                    id_entry.focus_set()

                elif stype == "checkout":
                    checkout_mode = str(payload.get("checkout_mode") or "button").strip().lower()
                    if checkout_mode not in ("button", "password", "passcode", "gesture"):
                        checkout_mode = "button"
                    stu_name = str(payload.get("student_name") or "").strip()
                    stu_id = str(payload.get("student_id") or "").strip()
                    header.configure(text="课堂签退（强制模式）" if current.get("force_fullscreen") else "课堂签退")
                    who_label = f"{stu_name}（{stu_id}）" if stu_name and stu_id else (stu_name or stu_id)
                    question_label.configure(text=f"{who_label} · 请完成签退" if who_label else (title or "请完成本节课签退"))
                    if question:
                        sub.configure(text=f"班级：{question}")

                    co_entry = None
                    co_gesture = None
                    if checkout_mode in ("password", "passcode"):
                        row_f = ctk.CTkFrame(options_frame, fg_color="transparent")
                        row_f.pack(fill="x", pady=(6, 10))
                        ctk.CTkLabel(
                            row_f, text=("密码" if checkout_mode == "password" else "口令"),
                            text_color=FG_DIM, font=_ctkfont(13), width=56, anchor="w",
                        ).pack(side="left")
                        co_entry = ctk.CTkEntry(
                            row_f, font=_ctkfont(15),
                            show=("*" if checkout_mode == "password" else ""),
                            fg_color=ENTRY_BG, border_color="#2b3750", border_width=1,
                            text_color=FG, corner_radius=8, height=36,
                        )
                        co_entry.pack(side="left", fill="x", expand=True, padx=(8, 0))
                    elif checkout_mode == "gesture":
                        co_gesture = _build_tk_pattern_pad(options_frame)

                    def _do_checkout():
                        if checkout_mode == "gesture" and callable(co_gesture):
                            credential = co_gesture()
                        elif co_entry is not None:
                            credential = co_entry.get().strip()
                        else:
                            credential = ""
                        if checkout_mode == "password" and not credential:
                            _set_status("请输入密码", color="#ffbf66")
                            return
                        if checkout_mode == "passcode" and not credential:
                            _set_status("请输入签退口令", color="#ffbf66")
                            return
                        if checkout_mode == "gesture" and len([x for x in credential.split("-") if x]) < 4:
                            _set_status("请至少连接 4 个点完成九宫格手势", color="#ffbf66")
                            return
                        with self._lock:
                            if self._state.submitting or self._state.responded or self._state.ended:
                                return
                            self._state.submitting = True
                        _disable_buttons(True)
                        _set_status("签退中...", color="#9aa6be")

                        def _work():
                            res = {}
                            try:
                                res = submit_fn(credential)
                            except Exception as e:
                                res = {"ok": False, "error": str(e)}
                            self._commands.put(("submit_done", {"session_id": sid, "origin": payload.get("origin", ""), "action": "checkout_request", "option_index": -1, "res": res}))
                        threading.Thread(target=_work, name="checkout-submit", daemon=True).start()

                    co_btn = ctk.CTkButton(
                        options_frame, text="确认签退", command=_do_checkout,
                        fg_color=INFO_BG, hover_color=INFO_HOVER, text_color=INFO_FG,
                        corner_radius=10, font=_ctkfont(15, "bold"),
                        height=48,
                    )
                    co_btn.pack(fill="x", pady=(6, 2))
                    current["buttons"].append(co_btn)
                    if co_entry is not None:
                        co_entry.focus_set()

                elif stype == "rollcall":
                    header.configure(text="点名")
                    question_label.configure(text=title or "请点击'签到'完成点名")
                    btn = ctk.CTkButton(
                        options_frame, text="签到",
                        command=lambda: _on_click("rollcall_checkin", -1),
                        fg_color=REWARD_BG, hover_color=REWARD_HOVER, text_color=REWARD_FG,
                        corner_radius=10, font=_ctkfont(15, "bold"),
                        height=48,
                    )
                    btn.pack(fill="x", pady=(2, 2))
                    current["buttons"].append(btn)

                elif stype == "quick_answer":
                    header.configure(text="抢答")
                    question_label.configure(text=question or "请点击'抢答'进行响应")
                    btn = ctk.CTkButton(
                        options_frame, text="抢答",
                        command=lambda: _on_click("quick_answer_buzz", -1),
                        fg_color=INFO_BG, hover_color=INFO_HOVER, text_color=INFO_FG,
                        corner_radius=10, font=_ctkfont(15, "bold"),
                        height=48,
                    )
                    btn.pack(fill="x", pady=(2, 2))
                    current["buttons"].append(btn)

                elif stype == "poll_results":
                    header.configure(text="投票结果")
                    question_label.configure(text=question or "投票结果")

                    counts = poll_counts if isinstance(poll_counts, list) else []
                    try:
                        total_votes = int(response_count or 0)
                    except Exception:
                        total_votes = 0
                    if total_votes <= 0:
                        try:
                            total_votes = sum(int(x or 0) for x in counts)
                        except Exception:
                            total_votes = 0
                    if total_votes <= 0:
                        total_votes = 1

                    if not isinstance(opts, list) or not opts:
                        _set_status("投票选项为空", color=ERROR_COLOR)
                    else:
                        for idx, opt in enumerate(opts):
                            text = str(opt or "").strip() or f"选项 {idx + 1}"
                            try:
                                c = int(counts[idx]) if idx < len(counts) else 0
                            except Exception:
                                c = 0
                            p = int(round((c / float(total_votes)) * 100.0))
                            fraction = max(0.0, min(1.0, c / float(total_votes)))

                            # 每个选项一张卡:文字行 + 进度条 + 票数百分比
                            card = ctk.CTkFrame(options_frame, fg_color=BG_CARD, corner_radius=8)
                            card.pack(fill="x", pady=(0, 8))

                            top_row = ctk.CTkFrame(card, fg_color="transparent")
                            top_row.pack(fill="x", padx=14, pady=(10, 4))
                            ctk.CTkLabel(
                                top_row, text=text, text_color=FG,
                                font=_ctkfont(13, "bold"), anchor="w", justify="left",
                            ).pack(side="left", fill="x", expand=True)
                            ctk.CTkLabel(
                                top_row, text=f"{c} 票  ·  {p}%",
                                text_color=FG_DIM, font=_ctkfont(12), anchor="e",
                            ).pack(side="right")

                            bar = ctk.CTkProgressBar(
                                card, fg_color="#2a3349", progress_color=INFO_BG,
                                height=8, corner_radius=4,
                            )
                            bar.set(fraction)
                            bar.pack(fill="x", padx=14, pady=(0, 12))

                    with self._lock:
                        self._state.ended = True
                        self._state.submitting = False
                        self._state.responded = False

                    sub.configure(text=f"session_id={sid}  状态={status_text or '-'}  关闭={closed_at or '-'}")
                    _disable_buttons(True)
                    _refresh_close_state()
                    _set_status(
                        f"结果已公布：{int(response_count or 0)}/{int(target_count or 0) or '-'} 已投票（可关闭）",
                        color=OK_COLOR,
                    )
                    _focus_window()
                    return

                elif stype == "poll":
                    header.configure(text="投票")
                    question_label.configure(text=question or "请选择一个选项完成投票")
                    if not isinstance(opts, list) or not opts:
                        _set_status("投票选项为空", color=ERROR_COLOR)
                    else:
                        for idx, opt in enumerate(opts):
                            text = str(opt or "").strip() or f"选项 {idx + 1}"
                            btn = ctk.CTkButton(
                                options_frame, text=text,
                                command=lambda i=idx: _on_click("poll_vote", int(i)),
                                fg_color=OPT_BG, hover_color=OPT_HOVER, text_color=FG,
                                corner_radius=10, font=_ctkfont(13),
                                height=46, anchor="w",
                            )
                            btn.pack(fill="x", pady=(0, 6))
                            current["buttons"].append(btn)

                elif stype in ("quick_quiz", "quick_quiz_results"):
                    qtype = str(payload.get("question_type", "single") or "single")
                    stem_text = str(payload.get("stem", "") or "")
                    stem_imgs = payload.get("stem_images") or []
                    quiz_opts = payload.get("quiz_options") or []
                    asset_base_fn = payload.get("asset_base_fn")
                    asset_base = ""
                    if callable(asset_base_fn):
                        try:
                            asset_base = str(asset_base_fn() or "")
                        except Exception:
                            asset_base = ""

                    if stype == "quick_quiz":
                        header.configure(text="随堂小测")
                    else:
                        header.configure(text="小测结果")

                    # 题型标签
                    type_label_text = {"single": "单选题", "multiple": "多选题", "judge": "判断题"}.get(qtype, "题目")
                    qtitle = stem_text or "请作答"
                    question_label.configure(text=f"[{type_label_text}] {qtitle}")

                    # 持有图片引用避免 GC
                    _imgs = []

                    # 题干图片
                    for fid in stem_imgs[:3]:
                        photo, pil_orig = _fetch_quiz_image(
                            asset_base, str(fid or ""),
                            max_width=520, max_height=280,
                            master=root, return_original=True,
                        )
                        if photo is not None:
                            lbl = tk.Label(options_frame, image=photo, bg=BG, borderwidth=0)
                            lbl.image = photo  # prevent GC
                            lbl.pack(pady=(2, 6))
                            _imgs.append(photo)
                            _bind_image_click(lbl, pil_orig)

                    correct_set = set()
                    my_selected_set = set()
                    if stype == "quick_quiz_results":
                        correct_set = {int(x) for x in (payload.get("correct_answer") or []) if isinstance(x, (int, float))}
                        my_selected_set = {int(x) for x in (payload.get("my_selected") or []) if isinstance(x, (int, float))}

                    # 选项
                    is_multi = (qtype == "multiple")
                    letters = "ABCDEFGH"

                    # 用可变状态容器(不是 tk.Variable) 避免 Tcl 变量被 GC
                    quiz_state = {
                        "selected_idx": -1,  # 单选/判断的当前选中
                        "selected_set": set(),  # 多选的选中集合
                        "option_buttons": {},  # idx -> Button widget
                    }
                    current["_quiz_state"] = quiz_state

                    def _style_option_btn(btn, selected: bool):
                        # fg_color 对 CTkButton 与 CTkFrame(内联选项卡)都可用;
                        # hover_color/text_color 仅 CTkButton 有,单独 try 避免 Frame 报错吞掉整次配置
                        try:
                            btn.configure(fg_color=INFO_BG if selected else OPT_BG)
                        except Exception:
                            pass
                        try:
                            btn.configure(hover_color=INFO_HOVER if selected else OPT_HOVER,
                                          text_color=INFO_FG if selected else FG)
                        except Exception:
                            pass

                    def _pick_option(idx: int):
                        if stype != "quick_quiz":
                            return
                        with self._lock:
                            if self._state.submitting or self._state.responded or self._state.ended:
                                return
                        if is_multi:
                            s = quiz_state["selected_set"]
                            if idx in s:
                                s.discard(idx)
                            else:
                                s.add(idx)
                            for i, b in quiz_state["option_buttons"].items():
                                _style_option_btn(b, i in s)
                        else:
                            quiz_state["selected_idx"] = idx
                            for i, b in quiz_state["option_buttons"].items():
                                _style_option_btn(b, i == idx)

                    for idx, opt in enumerate(quiz_opts):
                        text = ""
                        imgs = []
                        if isinstance(opt, dict):
                            text = str(opt.get("text", "") or "").strip()
                            imgs = opt.get("images") or []
                        else:
                            text = str(opt or "").strip()
                        letter = letters[idx] if idx < len(letters) else str(idx + 1)

                        # 结果模式下按对错着色
                        row_fg = OPT_BG
                        text_color_opt = FG
                        hint = ""
                        if stype == "quick_quiz_results":
                            is_correct_opt = idx in correct_set
                            is_mine = idx in my_selected_set
                            if is_correct_opt and is_mine:
                                row_fg = "#1f3a2d"
                                text_color_opt = "#a7f0c0"
                                hint = "  ✓ 正确答案（你选的）"
                            elif is_correct_opt:
                                row_fg = "#1f3a2d"
                                text_color_opt = "#a7f0c0"
                                hint = "  ✓ 正确答案"
                            elif is_mine:
                                row_fg = "#3a1f1f"
                                text_color_opt = "#ffb5b5"
                                hint = "  ✗ 你的选择"

                        # 选项含图文内联令牌(图A 或 图B、图C)→ 按顺序内联排开
                        content_inline = opt.get("content") if isinstance(opt, dict) else None
                        if (isinstance(content_inline, list)
                                and any(isinstance(s, dict) and s.get("t") == "img" and s.get("v")
                                        for s in content_inline)):
                            clickable = (stype == "quick_quiz")
                            card = ctk.CTkFrame(
                                options_frame, fg_color=(OPT_BG if clickable else row_fg), corner_radius=10)
                            card.pack(fill="x", padx=2, pady=(0, 6))
                            inner = ctk.CTkFrame(card, fg_color="transparent")
                            inner.pack(fill="x", padx=12, pady=8)
                            mk = ctk.CTkLabel(
                                inner, text=f"{letter}.", width=24, anchor="nw",
                                text_color=(FG if clickable else text_color_opt), font=_ctkfont(13))
                            mk.pack(side="left", anchor="n")
                            flow = ctk.CTkFrame(inner, fg_color="transparent")
                            flow.pack(side="left", fill="x", expand=True, padx=(4, 0))
                            targets = [card, inner, flow, mk]
                            for seg in content_inline:
                                if not isinstance(seg, dict):
                                    continue
                                st = seg.get("t")
                                sv = str(seg.get("v") or "")
                                if st == "text" and sv:
                                    tl = ctk.CTkLabel(
                                        flow, text=sv, anchor="w", justify="left",
                                        text_color=(FG if clickable else text_color_opt), font=_ctkfont(13))
                                    tl.pack(side="left")
                                    targets.append(tl)
                                elif st == "img" and sv:
                                    photo, pil_orig = _fetch_quiz_image(
                                        asset_base, sv, max_width=200, max_height=150,
                                        master=root, return_original=True)
                                    if photo is not None:
                                        il = tk.Label(flow, image=photo,
                                                      bg=(OPT_BG if clickable else row_fg), borderwidth=0)
                                        il.image = photo
                                        il.pack(side="left", padx=3, pady=2)
                                        _imgs.append(photo)
                                        if clickable:
                                            targets.append(il)
                                        else:
                                            _bind_image_click(il, pil_orig)
                            if hint and stype == "quick_quiz_results":
                                ctk.CTkLabel(card, text=hint.strip(), text_color=text_color_opt,
                                             font=_ctkfont(11), anchor="w").pack(fill="x", padx=12, pady=(0, 6))
                            if clickable:
                                for w in targets:
                                    try:
                                        w.bind("<Button-1>", lambda _e, i=idx: _pick_option(int(i)))
                                    except Exception:
                                        pass
                                quiz_state["option_buttons"][idx] = card
                                current["buttons"].append(card)
                            continue

                        if stype == "quick_quiz":
                            # 可点选项:整张 CTkButton,圆角 + hover
                            btn = ctk.CTkButton(
                                options_frame,
                                text=f"{letter}. {text or '（见图片）'}",
                                fg_color=OPT_BG, hover_color=OPT_HOVER, text_color=FG,
                                corner_radius=10, font=_ctkfont(13),
                                anchor="w", height=44,
                                command=lambda i=idx: _pick_option(int(i)),
                            )
                            btn.pack(fill="x", padx=2, pady=(0, 6))
                            quiz_state["option_buttons"][idx] = btn
                            current["buttons"].append(btn)
                            row = options_frame  # 选项图片直接挂到外面
                        else:
                            # 结果模式:卡片样式不可点
                            card = ctk.CTkFrame(options_frame, fg_color=row_fg, corner_radius=10)
                            card.pack(fill="x", padx=2, pady=(0, 6))
                            ctk.CTkLabel(
                                card, text=f"{letter}. {text or '（见图片）'}{hint}",
                                text_color=text_color_opt,
                                font=_ctkfont(13), anchor="w", justify="left",
                                wraplength=560,
                            ).pack(fill="x", padx=12, pady=8)
                            row = card

                        # 选项图片 (tk.Label 直接嵌进 ctk 容器)
                        for fid in (imgs or [])[:2]:
                            photo, pil_orig = _fetch_quiz_image(
                                asset_base, str(fid or ""),
                                max_width=360, max_height=180,
                                master=root, return_original=True,
                            )
                            if photo is not None:
                                img_lbl = tk.Label(row, image=photo,
                                                   bg=row_fg if stype == "quick_quiz_results" else BG,
                                                   borderwidth=0)
                                img_lbl.image = photo
                                img_lbl.pack(padx=8, pady=(2, 6))
                                _imgs.append(photo)
                                _bind_image_click(img_lbl, pil_orig)

                    # keep images in current to prevent GC
                    current["_quiz_imgs"] = _imgs

                    if stype == "quick_quiz":
                        def _submit_quiz_with(selected_list: list) -> None:
                            with self._lock:
                                if self._state.submitting or self._state.responded or self._state.ended:
                                    return
                                self._state.submitting = True
                            _disable_buttons(True)
                            _set_status("提交中...", color="#9aa6be")

                            def _work():
                                res = {}
                                try:
                                    res = submit_fn(list(selected_list))
                                except Exception as e:
                                    res = {"ok": False, "error": str(e)}
                                self._commands.put(("submit_done", {
                                    "session_id": sid,
                                    "action": "quiz_submit",
                                    "option_index": int(selected_list[0]) if selected_list else -1,
                                    "selected": list(selected_list),
                                    "res": res,
                                }))
                            threading.Thread(target=_work, name="quiz-submit", daemon=True).start()

                        def _on_submit_click():
                            if is_multi:
                                sel = sorted(quiz_state["selected_set"])
                                if not sel:
                                    _set_status("请至少选择一个选项", color="#ffbf66")
                                    return
                            else:
                                iv = int(quiz_state["selected_idx"])
                                if iv < 0:
                                    _set_status("请选择一个答案", color="#ffbf66")
                                    return
                                sel = [iv]
                            _submit_quiz_with(sel)

                        submit_btn = ctk.CTkButton(
                            options_frame, text="提交答案",
                            fg_color=INFO_BG, hover_color=INFO_HOVER, text_color=INFO_FG,
                            corner_radius=10, font=_ctkfont(14, "bold"),
                            height=48,
                            command=_on_submit_click,
                        )
                        submit_btn.pack(fill="x", pady=(14, 4))
                        current["buttons"].append(submit_btn)

                        sub.configure(text=f"session_id={sid}  截止={expires_at or '-'}")
                        expired = False
                        if current.get("expires_dt"):
                            try:
                                exp_dt = current["expires_dt"]
                                now_dt = datetime.now(tz=exp_dt.tzinfo) if exp_dt.tzinfo else datetime.now()
                                expired = now_dt >= exp_dt
                            except Exception:
                                expired = False
                        if expired:
                            _mark_ended("expired")
                        else:
                            tip = "请选择答案并点击'提交答案'（可多选）" if is_multi else "请选择答案并点击'提交答案'"
                            _set_status(tip, color=FG_DIM)
                            _disable_buttons(False)
                            _refresh_close_state()
                        _focus_window()
                    else:
                        # results 模式
                        analysis = str(payload.get("analysis", "") or "")
                        accuracy = float(payload.get("accuracy", 0.0) or 0.0)
                        cc = int(payload.get("correct_count", 0) or 0)
                        rc = int(payload.get("response_count", 0) or 0)
                        my_correct = bool(payload.get("my_correct", False))
                        my_selected = payload.get("my_selected") or []
                        if my_selected:
                            summary = f"你的选择：{'、'.join(letters[i] if i < len(letters) else str(i + 1) for i in my_selected)}  "
                            summary += "✓ 正确" if my_correct else "✗ 错误"
                        else:
                            summary = "你未作答"
                        summary += f"    班级准确率：{accuracy:.1f}% ({cc}/{rc})"

                        if analysis:
                            ctk.CTkLabel(
                                options_frame,
                                text=f"解析：{analysis}",
                                text_color=FG_DIM, font=_ctkfont(12),
                                wraplength=600, justify="left", anchor="w",
                            ).pack(fill="x", padx=6, pady=(10, 6))

                        with self._lock:
                            self._state.ended = True
                            self._state.submitting = False
                            self._state.responded = False

                        sub.configure(text=summary)
                        _disable_buttons(True)
                        _refresh_close_state()
                        _set_status(
                            "恭喜答对！（可关闭）" if my_correct else "本题答错（可关闭）",
                            color=OK_COLOR if my_correct else WARN_COLOR,
                        )
                        _focus_window()
                    return

                elif stype == "random_pick":
                    header.configure(text="随 机 选 人")
                    question_label.configure(text="")

                    i_am_picked = bool(payload.get("i_am_picked", False))
                    skip_animation = bool(payload.get("skip_animation", False))

                    def _norm_list(raw):
                        out = []
                        for c in raw or []:
                            if isinstance(c, dict):
                                out.append({
                                    "id": str(c.get("id", "") or ""),
                                    "name": str(c.get("name", c.get("id", "?")) or "?"),
                                    "avatar_file_id": str(c.get("avatar_file_id", "") or ""),
                                })
                            else:
                                out.append({"id": "", "name": str(c or "?"), "avatar_file_id": ""})
                        return out

                    cands = _norm_list(payload.get("candidates"))
                    picked = _norm_list(payload.get("picked"))
                    if not cands:
                        cands = [{"id": "", "name": "--", "avatar_file_id": ""}]
                    if not picked:
                        picked = [cands[0]]
                    picked_names = [p["name"] for p in picked]

                    # Reuse decoded avatars; bounded downloads keep large classes responsive.
                    base = str(payload.get("asset_base", "") or "").strip()
                    if base != asset_base_holder[0] or len(avatar_photos) > 128:
                        avatar_photos.clear()
                    avatar_pending.clear()
                    asset_base_holder[0] = base
                    fids = list(dict.fromkeys(c["avatar_file_id"] for c in picked + cands
                                             if c["avatar_file_id"] and c["avatar_file_id"] not in avatar_photos))[:64]
                    avatar_pending.update(fids)
                    for offset in range(min(4, len(fids))):
                        threading.Thread(target=_download_avatar_batch,
                                         args=(fids[offset::4], base, generation), daemon=True).start()

                    # 头像（96×96 圆形）+ 大号姓名 + 结果行
                    avatar_label = ctk.CTkLabel(
                        options_frame, text="", width=96, height=96,
                        corner_radius=48, fg_color="#212a3d",
                    )
                    avatar_label.pack(pady=(24, 8))
                    roll_label = ctk.CTkLabel(
                        options_frame, text="", text_color="#ffd700",
                        font=_ctkfont(38, "bold"), anchor="center",
                    )
                    roll_label.pack(fill="x", pady=(0, 6))
                    result_label = ctk.CTkLabel(
                        options_frame, text="", text_color="#ffd700",
                        font=_ctkfont(18, "bold"), anchor="center",
                    )
                    result_label.pack(fill="x", pady=(0, 18))

                    sub.configure(text=title or "")
                    _set_status("正在抽选...", color="#ffd700")

                    with self._lock:
                        self._state.ended = False
                        self._state.submitting = False
                        self._state.responded = False

                    _disable_buttons(True)
                    _refresh_close_state()

                    # 强制窗口尺寸，确保足够大（头像行比纯文字版高一截）
                    try:
                        sw = int(win.winfo_screenwidth() or 800)
                        sh = int(win.winfo_screenheight() or 600)
                        ww, wh = 560, 460
                        x = max(0, (sw - ww) // 2)
                        y = max(0, (sh - wh) // 3)
                        win.geometry(f"{ww}x{wh}+{x}+{y}")
                    except Exception:
                        pass
                    try:
                        win.deiconify()
                        win.attributes("-topmost", bool(self._topmost))
                        win.lift()
                        win.focus_force()
                    except Exception:
                        pass

                    displayed = [cands[0]]
                    def _show_cand(c: dict, update_name: bool = True) -> None:
                        """头像 + 姓名展示一个候选/获奖者。"""
                        try:
                            displayed[0] = c
                            fid = c["avatar_file_id"]
                            photo = avatar_photos.get(fid) if fid else None
                            if photo is not None:
                                avatar_label.configure(image=photo, text="", fg_color="transparent")
                            else:
                                avatar_label.configure(
                                    image=None, fg_color=_avatar_fallback_color(c["name"]),
                                    text=(c["name"] or "?").strip()[:1] or "?",
                                    text_color="#e7ecf6", font=_ctkfont(34, "bold"),
                                )
                            if update_name:
                                roll_label.configure(text=c["name"])
                        except Exception:
                            pass

                    pick_ctrl["refresh_avatar"] = lambda: _show_cand(displayed[0], update_name=False)

                    def _finish_pick() -> None:
                        try:
                            _show_cand(picked[0])
                            roll_label.configure(text="、".join(picked_names), text_color="#e7ecf6")
                            if i_am_picked:
                                result_label.configure(text="恭喜你被选中！", text_color="#ffd700")
                            else:
                                result_label.configure(text="")
                        except Exception:
                            pass
                        _set_status("选人完成（可关闭）", color=OK_COLOR)
                        with self._lock:
                            self._state.ended = True
                        _refresh_close_state()
                        # 10 秒后自动关闭
                        try:
                            _pick_after(10000, _close_window)
                        except Exception:
                            pass

                    # Each draw owns its timers. WebUI reveal notifications are authoritative
                    # when sync_reveal is enabled; older servers keep the local timeline.
                    phase = [0]
                    revealed = [0]
                    finished = [False]
                    durations = [4200, 2600, 2200, 2000, 2000]
                    synced = bool(payload.get("sync_reveal", False))

                    def _reveal_now(count=0) -> None:
                        count = min(len(picked), max(0, int(count or len(picked))))
                        if finished[0] or count <= revealed[0]:
                            return
                        phase[0] += 1
                        revealed[0] = count
                        _show_cand(picked[count - 1])
                        if count >= len(picked):
                            finished[0] = True
                            pick_ctrl["reveal_now"] = None
                            _finish_pick()
                        else:
                            token = phase[0]
                            _pick_after(1250, lambda: _roll(count) if phase[0] == token else None)

                    def _roll(index) -> None:
                        phase[0] += 1
                        token = phase[0]
                        started = time.monotonic()
                        frames = [0]
                        duration = durations[min(index, len(durations) - 1)]
                        def tick():
                            if finished[0] or phase[0] != token:
                                return
                            elapsed = (time.monotonic() - started) * 1000
                            if not synced and elapsed >= duration:
                                _reveal_now(index + 1)
                                return
                            _show_cand(cands[frames[0] % len(cands)])
                            frames[0] += 1
                            _pick_after(min(160, 50 + elapsed / 40), tick)
                        tick()

                    pick_ctrl["reveal_now"] = _reveal_now
                    if skip_animation:
                        _reveal_now()
                    else:
                        _roll(0)
                        if synced:
                            # Teacher disconnected/closed the page: do not leave an endless popup.
                            total = sum(durations[:len(picked)]) + 1250 * max(0, len(picked) - 1)
                            _pick_after(total + 10000, _close_window)
                    early = pending_pick_reveals.pop(payload.get('draw_id', ''), None)
                    if early and early[0] > time.monotonic():
                        _reveal_now(early[1])
                    return

                elif stype == "number_bomb":
                    header.configure(text="数 字 炸 弹")
                    nb_title = str(payload.get("title") or "").strip()
                    question_label.configure(text=nb_title or "选择安全数字，避开隐藏炸弹")

                    nb_range_lbl = ctk.CTkLabel(
                        options_frame, text="", text_color="#60a5fa",
                        font=_ctkfont(28, "bold"), anchor="center",
                    )
                    nb_range_lbl.pack(fill="x", pady=(6, 4))

                    nb_turn_lbl = ctk.CTkLabel(
                        options_frame, text="", text_color=FG,
                        font=_ctkfont(14, "bold"), anchor="center",
                    )
                    nb_turn_lbl.pack(fill="x", pady=(0, 8))

                    nb_grid = ctk.CTkFrame(options_frame, fg_color="transparent")
                    nb_grid.pack(fill="x", pady=(2, 8))

                    nb_log_lbl = ctk.CTkLabel(
                        options_frame, text="", text_color=FG_DIM,
                        font=_ctkfont(12), anchor="center", wraplength=480,
                    )
                    nb_log_lbl.pack(fill="x", pady=(4, 4))

                    current["nb_widgets"] = {
                        "range": nb_range_lbl,
                        "turn": nb_turn_lbl,
                        "grid": nb_grid,
                        "log": nb_log_lbl,
                    }

                    def _render_nb_state(nb_pl: dict) -> None:
                        widgets = current.get("nb_widgets") or {}
                        if not widgets:
                            return
                        lo = int(nb_pl.get("current_low", nb_pl.get("min_val", 1)))
                        hi = int(nb_pl.get("current_high", nb_pl.get("max_val", 100)))
                        round_no = int(nb_pl.get("round_no", 1) or 1)
                        turn_no = int(nb_pl.get("turn_no", 1) or 1)
                        cur_did = str(nb_pl.get("current_device_id") or "")
                        cur_name = str(nb_pl.get("current_name") or cur_did or "--")
                        is_mine = bool(nb_pl.get("is_my_turn", False))
                        is_exp = bool(nb_pl.get("exploded", False))
                        is_end = is_exp or bool(nb_pl.get("ended", False)) or str(nb_pl.get("status", "")).lower() == "closed"
                        choices = list(nb_pl.get("current_choices") or [])
                        last_mv = nb_pl.get("last_move") if isinstance(nb_pl.get("last_move"), dict) else None

                        current["nb_turn_no"] = turn_no
                        current["nb_is_my_turn"] = is_mine and not is_end
                        current["buttons"] = []

                        for w in list(widgets["grid"].winfo_children()):
                            try:
                                w.destroy()
                            except Exception:
                                pass

                        if is_end:
                            bomb_num = nb_pl.get("exploded_number") if nb_pl.get("exploded_number") is not None else nb_pl.get("bomb")
                            exp_name = str(nb_pl.get("exploded_name") or "")
                            widgets["range"].configure(
                                text=f"💥 炸弹：{bomb_num}" if bomb_num is not None else "游戏结束",
                                text_color="#f87171",
                            )
                            widgets["turn"].configure(
                                text=f"中雷者：{exp_name}" if exp_name else "老师已结束本局",
                                text_color="#fca5a5" if is_exp else FG_DIM,
                            )
                            with self._lock:
                                self._state.ended = True
                                self._state.submitting = False
                            _set_status("游戏已结束，可关闭", color="#ffbf66")
                            _refresh_close_state()
                        else:
                            danger = str(nb_pl.get("danger_level") or "normal")
                            r_color = "#f87171" if danger in ("critical", "final") else ("#fbbf24" if danger == "warning" else "#60a5fa")
                            widgets["range"].configure(text=f"{lo}  ~  {hi}", text_color=r_color)
                            if is_mine:
                                widgets["turn"].configure(text=f"第 {round_no} 轮 · 轮到你拆弹！请点击安全数字", text_color="#34d399")
                                _set_status("轮到你了！请选择一个数字", color="#39d98a")
                            else:
                                off_tip = "（已离线，等待替选）" if nb_pl.get("current_player_offline") else ""
                                widgets["turn"].configure(text=f"第 {round_no} 轮 · {cur_name} 思考中{off_tip}", text_color=FG)
                                _set_status(f"观战中：等待 {cur_name} 出牌...", color=FG_DIM)

                            cols = 3 if len(choices) <= 6 else 4
                            for c_idx in range(cols):
                                widgets["grid"].grid_columnconfigure(c_idx, weight=1)
                            for i, num in enumerate(choices):
                                def _pick_cb(n=int(num), t=turn_no):
                                    with self._lock:
                                        if self._state.submitting or self._state.ended:
                                            return
                                        self._state.submitting = True
                                    _disable_buttons(True)
                                    _set_status(f"已选 {n}，提交中...", color="#9aa6be")
                                    _fn = current.get("submit_fn")
                                    _sid = int(current.get("session_id") or 0)
                                    def _w():
                                        try:
                                            r = _fn(int(n), int(t)) if callable(_fn) else {"ok": False, "error": "连接未就绪"}
                                        except Exception as exc:
                                            r = {"ok": False, "error": str(exc)}
                                        self._commands.put(("submit_done", {"session_id": _sid, "action": "number_bomb_pick", "option_index": int(n), "turn_no": int(t), "res": r}))
                                    threading.Thread(target=_w, name="nb-submit", daemon=True).start()

                                btn = ctk.CTkButton(
                                    widgets["grid"],
                                    text=str(num),
                                    command=_pick_cb,
                                    state=("normal" if is_mine else "disabled"),
                                    fg_color=(INFO_BG if is_mine else BG_CARD),
                                    hover_color=(INFO_HOVER if is_mine else BG_CARD),
                                    text_color=(INFO_FG if is_mine else FG_DIM),
                                    corner_radius=10,
                                    font=_ctkfont(18, "bold"),
                                    height=48,
                                )
                                btn.grid(row=i // cols, column=i % cols, padx=5, pady=5, sticky="ew")
                                current["buttons"].append(btn)

                        if last_mv:
                            mv_name = str(last_mv.get("name") or "")
                            mv_num = last_mv.get("number")
                            mv_res = "💥 引爆！" if last_mv.get("result") == "boom" else f"安全 → {last_mv.get('low_after')}~{last_mv.get('high_after')}"
                            widgets["log"].configure(text=f"上一步：{mv_name} 选了 {mv_num}（{mv_res}）")
                        else:
                            widgets["log"].configure(text="游戏开始！避开隐藏炸弹")

                        sub.configure(text=f"第 {round_no} 轮 · 第 {turn_no} 步")
                        _refresh_close_state()

                    current["nb_render_fn"] = _render_nb_state
                    _render_nb_state(payload)
                    _focus_window()
                    return

                else:
                    header.configure(text="课堂互动")
                    question_label.configure(text="未知互动类型")

                sub.configure(text=f"session_id={sid}  截止={expires_at or '-'}")
                expired = False
                if current.get("expires_dt"):
                    try:
                        exp_dt = current["expires_dt"]
                        now_dt = datetime.now(tz=exp_dt.tzinfo) if exp_dt.tzinfo else datetime.now()
                        expired = now_dt >= exp_dt
                    except Exception:
                        expired = False

                if expired:
                    _mark_ended("expired")
                else:
                    _set_status("请尽快完成响应（完成后可关闭）", color="#9aa6be")
                    _disable_buttons(False)
                    _refresh_close_state()
                _focus_window()

            def _handle_submit_done(payload: dict) -> None:
                sid = int(payload.get("session_id") or 0)
                if sid <= 0 or int(current.get("session_id") or 0) != sid:
                    return
                if payload.get("action") == "checkin_request":
                    if (current.get("session_type") != "checkin"
                            or current.get("origin", "") != payload.get("origin", "")):
                        return
                    with self._lock:
                        if self._state.ended:
                            return

                res = payload.get("res") or {}
                ok = bool(isinstance(res, dict) and res.get("ok", False))
                act = str(payload.get("action") or "")

                if act == "number_bomb_pick":
                    with self._lock:
                        self._state.submitting = False
                    if not ok:
                        err = str(res.get("error") or "提交失败") if isinstance(res, dict) else "提交失败"
                        _set_status(err, color="#ff7b7b")
                        if current.get("nb_is_my_turn") and current.get("nb_turn_no") == payload.get("turn_no"):
                            _disable_buttons(False)
                    else:
                        _set_status("已出牌，等待公布结果...", color="#9aa6be")
                    _refresh_close_state()
                    return

                with self._lock:
                    self._state.submitting = False
                    if ok:
                        self._state.responded = True

                if not ok:
                    err = "提交失败"
                    if isinstance(res, dict) and res.get("error"):
                        err = str(res.get("error"))
                    if payload.get("action") == "checkin_request":
                        _log.warning("checkin confirmation failed: %s", err)
                        err = _checkin_error_message(err)
                    _set_status(err, color="#ff7b7b")
                    _disable_buttons(False)
                    _refresh_close_state()
                    return

                # res 可能是 module.respond_interaction 的返回：{ ok, response }
                is_winner = False
                try:
                    resp = res.get("response") if isinstance(res, dict) else None
                    if isinstance(resp, dict):
                        is_winner = bool(resp.get("is_winner", False))
                except Exception:
                    is_winner = False

                act = str(payload.get("action") or "")
                if act == "checkin_request":
                    _stop_force_mode(allow_close=False)
                    student_name = ""
                    is_late = False
                    if isinstance(res, dict):
                        student_name = str(res.get("student_name", "") or "")
                        is_late = bool(res.get("is_late", False))
                    msg = str(res.get("message", "") or "") if isinstance(res, dict) else ""
                    late_tag = "（已迟到）" if is_late else ""
                    _set_status(
                        f"签到成功：{student_name}{late_tag}（可关闭）" if student_name else f"{msg or '签到成功'}（可关闭）",
                        color=WARN_COLOR if is_late else "#39d98a",
                    )
                    _disable_buttons(True)
                    _refresh_close_state()
                    delay_ms = int(self._auto_close_sec * 1000) if (self._auto_close_sec and self._auto_close_sec > 0) else 3000
                    try:
                        _schedule_window_close(delay_ms)
                    except Exception:
                        pass
                    return
                elif act == "checkout_request":
                    _stop_force_mode(allow_close=False)
                    msg = str(res.get("message", "") or "") if isinstance(res, dict) else ""
                    _set_status(f"{msg or '签退成功'}（可关闭）", color="#39d98a")
                    _disable_buttons(True)
                    _refresh_close_state()
                    delay_ms = int(self._auto_close_sec * 1000) if (self._auto_close_sec and self._auto_close_sec > 0) else 3000
                    try:
                        _schedule_window_close(delay_ms)
                    except Exception:
                        pass
                    return
                elif act == "quick_answer_buzz":
                    _set_status(
                        "你是胜者，可关闭" if is_winner else "已提交，等待结果（可关闭）",
                        color="#39d98a" if is_winner else "#9aa6be",
                    )
                elif act == "rollcall_checkin":
                    _set_status("签到成功，可关闭", color="#39d98a")
                elif act == "poll_vote":
                    label = "已投票"
                    try:
                        idx = int(payload.get("option_index") or -1)
                        opts = current.get("options") or []
                        if isinstance(opts, list) and 0 <= idx < len(opts):
                            text = str(opts[idx] or "").strip() or f"选项 {idx + 1}"
                            label = f"已投票：{text}"
                        elif idx >= 0:
                            label = f"已投票：选项 {idx + 1}"
                    except Exception:
                        label = "已投票"
                    _set_status(f"{label}（可关闭）", color="#39d98a")
                else:
                    _set_status("已提交（可关闭）", color="#39d98a")

                _disable_buttons(True)
                _refresh_close_state()

                if self._auto_close_sec and self._auto_close_sec > 0:
                    try:
                        _schedule_window_close(int(self._auto_close_sec * 1000))
                    except Exception:
                        pass

            last_expiry_check = 0.0

            def _apply_meta_update(payload: dict) -> None:
                """教师改了课堂信息 → 刷新当前弹窗的倒计时基准与标题/班级文案。"""
                sid = int(payload.get("session_id") or 0)
                cur_sid = int(current.get("session_id") or 0)
                if cur_sid <= 0 or (sid > 0 and sid != cur_sid):
                    return
                new_expires = str(payload.get("expires_at", "") or "").strip()
                current["expires_at"] = new_expires
                current["expires_dt"] = _parse_iso_datetime(new_expires)
                new_title = str(payload.get("title", "") or "").strip()
                new_class = str(payload.get("class_name", "") or "").strip()
                # 签到弹窗：question_label 承载标题，sub 承载「班级：xxx」。
                # 只在新值非空时覆盖，避免把有用的默认提示文案清空。
                if new_title:
                    try:
                        question_label.configure(text=new_title)
                    except Exception:
                        pass
                if new_class:
                    try:
                        sub.configure(text=f"班级：{new_class}")
                    except Exception:
                        pass
                _log.info(
                    "popup meta updated: session=%s expires_at=%s",
                    cur_sid, new_expires,
                )

            def _check_expired() -> None:
                nonlocal last_expiry_check
                now = time.time()
                if (now - last_expiry_check) < 0.4:
                    return
                last_expiry_check = now

                sid = int(current.get("session_id") or 0)
                if sid <= 0:
                    return
                if str(current.get("session_type", "") or "") in ("random_pick", "number_bomb"):
                    return

                exp_dt = current.get("expires_dt")
                if not exp_dt:
                    return

                # 提交中先不动；其余状态（含已响应/已结束）仍需走到点判断，
                # 以便抢答活动到点后让胜者/落败者的窗口都能主动消失。
                with self._lock:
                    if self._state.submitting:
                        return

                try:
                    now_dt = datetime.now(tz=exp_dt.tzinfo) if exp_dt.tzinfo else datetime.now()
                except Exception:
                    return
                if now_dt < exp_dt:
                    return

                # 活动已到点：未响应/未结束的窗口标记为「活动已结束」。
                _mark_ended("expired")

                # 抢答：活动结束后窗口主动消失（而不是停留等学生手动关），
                # 让所有同学的弹窗在倒计时结束的同一时刻自动收起。胜者/落败者
                # 都适用——短暂停留 1.5s 让学生看到结束态后再收起。
                if str(current.get("session_type", "") or "") == "quick_answer" and not current.get("expire_close_scheduled"):
                    current["expire_close_scheduled"] = True
                    try:
                        _schedule_window_close(1500)
                    except Exception:
                        _close_window()

            def _poll_commands():
                try:
                    while True:
                        op, payload = self._commands.get_nowait()
                        if op == "show":
                            try:
                                _log.info(
                                    "popup render start: session=%s type=%s",
                                    payload.get("session_id"), payload.get("session_type"),
                                )
                                _render(payload)
                                _log.info(
                                    "popup render done: session=%s type=%s",
                                    payload.get("session_id"), payload.get("session_type"),
                                )
                            except Exception as render_err:
                                _log.exception(
                                    "popup render failed: session=%s type=%s err=%s",
                                    payload.get("session_id"), payload.get("session_type"), render_err,
                                )
                                with self._lock:
                                    self._state.ended = True
                                try:
                                    _set_status(f"弹窗渲染失败: {render_err}", color="#ff7b7b")
                                except Exception:
                                    pass
                        elif op == "close":
                            sid = int(payload.get("session_id") or 0)
                            cur = int(current.get("session_id") or 0)
                            matches_type = not payload.get("session_type") or payload["session_type"] == current.get("session_type")
                            matches_origin = not payload.get("origin") or payload["origin"] == current.get("origin")
                            if (sid <= 0 or sid == cur) and matches_type and matches_origin:
                                _close_window()
                        elif op == "reveal":
                            if all(current.get(key) == payload.get(key) for key in ("session_id", "session_type", "origin")):
                                _focus_window()
                        elif op == "avatar_bytes":
                            _store_avatar(payload)
                        elif op == "reveal_pick":
                            draw_id = payload.get('draw_id', '')
                            if isinstance(draw_id, str) and 0 < len(draw_id) <= 80:
                                now = time.monotonic()
                                for key in list(pending_pick_reveals):
                                    if pending_pick_reveals[key][0] <= now:
                                        pending_pick_reveals.pop(key)
                                previous = pending_pick_reveals.get(draw_id, (0, 0))[1]
                                count = max(previous, min(5, max(0, int(payload.get('revealed_count') or 0))))
                                if count:
                                    pending_pick_reveals[draw_id] = (now + 60, count)
                                while len(pending_pick_reveals) > 32:
                                    pending_pick_reveals.pop(next(iter(pending_pick_reveals)))
                            sid = int(payload.get("session_id") or 0)
                            cur = int(current.get("session_id") or 0)
                            if sid > 0 and sid == cur and str(current.get("session_type") or "") == "random_pick":
                                draw_no = payload.get("draw_no", 0)
                                if draw_no and draw_no != current.get("draw_no", 0):
                                    continue
                                if current.get('draw_id') and payload.get('draw_id') != current['draw_id']:
                                    continue
                                fn = pick_ctrl.get("reveal_now")
                                if callable(fn):
                                    try:
                                        fn(payload.get("revealed_count", 0))
                                    except Exception:
                                        pass
                        elif op == "submit_done":
                            _handle_submit_done(payload)
                        elif op == "update_meta":
                            _apply_meta_update(payload)
                        elif op == "update_number_bomb":
                            sid = int(payload.get("session_id") or 0)
                            cur = int(current.get("session_id") or 0)
                            if sid > 0 and sid == cur and str(current.get("session_type") or "") == "number_bomb":
                                fn = current.get("nb_render_fn")
                                if callable(fn):
                                    fn(payload)
                        elif op == "cancel_force":
                            sid = int(payload.get("session_id") or 0)
                            cur = int(current.get("session_id") or 0)
                            if sid <= 0 or sid == cur:
                                _stop_force_mode(
                                    allow_close=bool(payload.get("allow_close", True)),
                                    reason=str(payload.get("reason") or ""),
                                )
                except queue.Empty:
                    pass
                _check_expired()
                root.after(80, _poll_commands)

            def _on_close_btn():
                # 默认禁止关闭：仅在已响应或活动结束后允许关闭/隐藏窗口
                _try_close()

            win.protocol("WM_DELETE_WINDOW", _on_close_btn)

            self._ui_ready.set()
            root.after(80, _poll_commands)
            root.after(3000, _enforce_force_topmost)
            root.mainloop()
        except Exception as e:
            with self._lock:
                self._last_error = str(e)
            _log.exception("interaction popup UI loop failed: %s", str(e))
            self._ui_ready.set()
            return

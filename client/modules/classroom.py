"""课堂控制客户端模块。"""
from __future__ import annotations

import logging
import threading
from typing import List, Optional
from urllib.parse import urlparse

from .base import BaseClientModule
from ..classroom_lock import ClassroomLockController
from ..classroom_identity import ClassroomIdentityStore
from ..config import load_config, get_device_id
from ..desktop_lock import DesktopLockController
from ..input_lock import HotkeyBlockController, InputLockController
from ..interaction_popup import InteractionPopupController
from ..process_policy import (
    apply_app_policy,
    ensure_whitelist_autostart,
    ProcessGuardian,
    ProcessProtector,
    ProcessStartWatcher,
    list_processes_detailed,
    kill_process_by_pid,
    control_window_by_pid,
    _kill_process,
)
from ..app_policy_store import load_policy, save_policy


def _http_base_from_ws_url(ws_url: str) -> str:
    p = urlparse(str(ws_url or "").strip())
    scheme = "https" if (p.scheme or "").lower() == "wss" else "http"
    return f"{scheme}://{p.netloc}" if p.netloc else ""


def _apply_lock_sound_linkage(payload: dict) -> None:
    """锁屏声音锁定联动:payload.lock_sound 为真 → 叠加静音覆盖层,否则揭除。

    失败仅告警,不阻断锁屏/解锁(降级为无声音锁定)。懒 import 避免启动引入。
    """
    log = logging.getLogger("client.classroom")
    try:
        from .sysctl import SysctlClientModule
        if payload.get("lock_sound"):
            res = SysctlClientModule.set_lock_mute_override()
        else:
            res = SysctlClientModule.clear_lock_mute_override()
        if not (isinstance(res, dict) and res.get("ok")):
            log.warning("锁屏声音锁定联动失败: %s", res)
    except Exception:
        log.warning("锁屏声音锁定联动异常", exc_info=True)


class ClassroomClientModule(BaseClientModule):
    module_name = "classroom"

    def __init__(self):
        self._log = logging.getLogger("client.classroom")
        cfg = load_config()
        lock_cfg = cfg.classroom_lock
        process_cfg = cfg.classroom_process_policy
        interaction_cfg = getattr(cfg, "classroom_interaction", None)

        self._unlock_token = (lock_cfg.unlock_token or "").strip()
        self._controller = ClassroomLockController(
            enabled=bool(lock_cfg.enabled),
            topmost=bool(lock_cfg.topmost),
            default_message=(lock_cfg.overlay_message or "").strip(),
        )
        self._input_lock = InputLockController()
        self._desktop_lock = DesktopLockController()
        self._hotkey_block = HotkeyBlockController()

        self._process_policy_enabled = bool(process_cfg.enabled)
        self._policy_execution_timeout_sec = max(1.0, float(process_cfg.execution_timeout_sec or 8))
        self._policy_start_verify_wait_sec = max(0.1, float(process_cfg.start_verify_wait_sec or 1.0))
        self._policy_max_items = max(1, int(process_cfg.max_items or 200))
        self._app_policy = {
            "policy_version": "",
            "version": "",
            "items": [],
            "keywords": [],
            "blacklist_enabled": True,
            "whitelist_enabled": False,
        }

        # 守护模式
        self._guardian_default_enabled = bool(getattr(process_cfg, "guardian_enabled", False))
        self._guardian_default_interval = max(1.0, float(getattr(process_cfg, "guardian_interval_sec", 5.0) or 5.0))
        self._enforcement_log_batch: list = []
        self._enforcement_lock = threading.Lock()
        self._guardian = ProcessGuardian(
            interval_sec=self._guardian_default_interval,
            execution_timeout_sec=self._policy_execution_timeout_sec,
            on_enforcement=self._on_enforcement,
        )
        self._protector = ProcessProtector()

        # 进程启动即拦截（WMI 事件）：与守护共用同一份策略快照，消除轮询延迟窗口。
        # 不可用(无 pywin32)或熔断时，轮询守护始终作为兜底。
        self._start_watcher = ProcessStartWatcher(
            get_policy_fn=lambda: dict(self._app_policy),
            execution_timeout_sec=self._policy_execution_timeout_sec,
            on_enforcement=self._on_enforcement,
        )

        # 冷启动恢复：只要磁盘快照有版本号即恢复（含仅关键词/空白名单严格模式/停用态），
        # 并且仅在 blacklist_enabled 或 whitelist_enabled 开启时才启动守护。
        try:
            snapshot = load_policy()
            snap_ver = (
                str(snapshot.get("policy_version") or snapshot.get("version") or "").strip()
                if isinstance(snapshot, dict)
                else ""
            )
            if snap_ver:
                self._app_policy = snapshot
                bl_on = bool(snapshot.get("blacklist_enabled", True))
                wl_on = bool(snapshot.get("whitelist_enabled", False))
                if self._process_policy_enabled and (bl_on or wl_on):
                    self._update_guardian(self._app_policy, True)
                    self._log.info(
                        "restored app_policy snapshot from disk: version=%s items=%d keywords=%d bl=%s wl=%s",
                        snap_ver,
                        len(snapshot.get("items", []) or []),
                        len(snapshot.get("keywords", []) or []),
                        bl_on,
                        wl_on,
                    )
                else:
                    self._log.info(
                        "restored app_policy snapshot (inactive): version=%s bl=%s wl=%s",
                        snap_ver, bl_on, wl_on,
                    )
        except Exception:
            self._log.warning("restore app_policy snapshot failed (non-fatal)", exc_info=True)

        self._interaction_enabled = bool(getattr(interaction_cfg, "enabled", True)) if interaction_cfg is not None else True
        self._interaction_popup_enabled = bool(getattr(interaction_cfg, "popup_enabled", True)) if interaction_cfg is not None else True
        self._interaction_popup_topmost = bool(getattr(interaction_cfg, "popup_topmost", True)) if interaction_cfg is not None else True
        try:
            self._interaction_popup_auto_close_sec = float(getattr(interaction_cfg, "popup_auto_close_sec", 0.0) or 0.0) if interaction_cfg is not None else 0.0
        except Exception:
            self._interaction_popup_auto_close_sec = 0.0
        self._interaction_lock = threading.Lock()
        self._active_interaction = None  # dict | None
        # 签到弹窗的兜底自动关闭定时器。防御两类场景:
        # (1) 教师手动下课但学生机离线,关闭命令丢失;
        # (2) 服务端只靠 expires_at 被动过期 (_cs_auto_close_if_expired),
        #     从不广播 class_session_close, 弹窗会一直挂着。
        self._checkin_expiry_timer: Optional[threading.Timer] = None
        self._event_requester = None  # Callable[[dict, float], dict]
        # 学生身份回调：自签到成功时调用 (student_id, student_name)
        self._on_student_identified = None  # Callable[[str, str], None]
        # 签到 ack 回调：收到服务端响应后调用，ack dict 可能带 points_view 等
        self._on_checkin_ack = None  # Callable[[dict], None]

        self._interaction_popup = InteractionPopupController(
            enabled=bool(self._interaction_enabled and self._interaction_popup_enabled),
            topmost=bool(self._interaction_popup_topmost),
            auto_close_sec=float(self._interaction_popup_auto_close_sec),
            unlock_token=self._unlock_token,
        )

        self._cfg = cfg
        self._local_http_base: str = ""
        self._last_origin: str = ""
        self._identities = ClassroomIdentityStore()

    def set_identity_transport(self, hub):
        self._identities.current = hub.binding_is_current
        self._identities.same = hub.same_binding

    def get_status_for_origin(self, origin, binding):
        return self.get_status()

    def set_local_http_base(self, ws_url: str) -> None:
        self._local_http_base = _http_base_from_ws_url(ws_url) if ws_url else ""

    def _get_http_base(self, origin: str = "") -> str:
        if origin == "local" and self._local_http_base:
            return self._local_http_base
        return _http_base_from_ws_url(getattr(self._cfg.server, "url", ""))

    def _quiz_asset_base(self) -> str:
        """随堂小测图片基址：/api/exam/assets/{file_id}。使用最近一次命令的 origin。"""
        return self._get_http_base(self._last_origin)

    def set_event_requester(self, requester):
        """
        注入一个线程安全的同步请求函数（通常为 ServerConnector.request_sync）。
        requester(message: dict, timeout: float) -> dict
        """
        self._event_requester = requester

    def set_on_student_identified(self, callback) -> None:
        """注册学生身份确认回调。当学生通过签到弹窗自报学号并被服务端确认时调用。
        callback(student_id: str, student_name: str) -> None
        """
        self._on_student_identified = callback

    def set_on_checkin_ack(self, callback) -> None:
        """注册签到 ack 回调。收到服务端 ack（含 ok=True 与附带字段）后调用。
        callback(ack: dict) -> None
        """
        self._on_checkin_ack = callback

    def _on_enforcement(self, logs: list) -> None:
        """守护模式拦截回调：累积日志并批量上报。"""
        with self._enforcement_lock:
            self._enforcement_log_batch.extend(logs)
            # 有日志就立即上报（不再等 50 条），避免日志丢失
            batch = list(self._enforcement_log_batch)
            self._enforcement_log_batch.clear()
        if batch:
            self._send_enforcement_report(batch)

    def _send_enforcement_report(self, logs: list) -> None:
        if not self._event_requester or not logs:
            return
        try:
            self._event_requester(
                {"type": "event", "module": "classroom", "action": "enforcement_report", "data": {"logs": logs}},
                5.0,
            )
        except Exception:
            self._log.debug("enforcement report send failed")

    def flush_enforcement_logs(self) -> None:
        """Flush accumulated enforcement logs (called periodically from connector)."""
        with self._enforcement_lock:
            batch = list(self._enforcement_log_batch)
            self._enforcement_log_batch.clear()
        if batch:
            self._send_enforcement_report(batch)

    def _cancel_checkin_expiry_timer(self) -> None:
        """取消已挂起的签到过期兜底定时器 (必须在已持有 _interaction_lock 时调用)."""
        t = self._checkin_expiry_timer
        self._checkin_expiry_timer = None
        if t is not None:
            try:
                t.cancel()
            except Exception:
                pass

    def _schedule_checkin_expiry_timer(self, session_id: int, expires_at: str) -> None:
        """在 expires_at 之后若干秒自动关闭签到弹窗 (服务端下课命令丢失时的兜底)."""
        if not expires_at:
            return
        try:
            from datetime import datetime
            exp = datetime.fromisoformat(expires_at.strip())
        except Exception:
            self._log.debug("invalid expires_at for checkin timer: %r", expires_at)
            return
        # expires_at 之后留 30s 宽限,让服务端 _or_enqueue 的关闭命令先到
        delay = (exp - datetime.now()).total_seconds() + 30.0
        if delay <= 0:
            delay = 1.0
        scheduled_interaction = self._active_interaction

        def _fire():
            with self._interaction_lock:
                cur = self._active_interaction if isinstance(self._active_interaction, dict) else None
                cur_type = cur.get("type") if cur else ""
                if not (cur is scheduled_interaction and cur and cur_type in ("checkin", "checkout") and int(cur.get("session_id", 0) or 0) == session_id):
                    return  # 已被服务端显式关闭或切换到别的交互
                self._active_interaction = None
                self._checkin_expiry_timer = None
            try:
                self._interaction_popup.close(session_id=session_id, reason="课堂已结束",
                                              session_type=cur_type, origin=str(cur.get("origin", "")))
            except Exception:
                pass
            self._log.info("%s popup auto-closed on expiry fallback: session=%d", cur_type, session_id)

        t = threading.Timer(delay, _fire)
        t.daemon = True
        t.start()
        self._checkin_expiry_timer = t

    def _refresh_active_checkin_meta(
        self,
        session_id: int,
        title: str,
        class_name: str,
        expires_at: str,
        *,
        checkin_mode: str = "",
        require_password: bool | None = None,
    ) -> bool:
        """刷新进行中签到交互的截止时间/标题/班级/验证模式。

        两种场景走这里：
        - 教师在上课过程中改了上课/下课时间或切换了验证模式 → 服务端下发 ``class_session_update``；
        - 客户端重连后 sync provider 带新元数据重推 ``class_checkin_start``。

        据新 ``expires_at`` 重排「兜底过期定时器」，并通知签到弹窗刷新倒计时
        （若仍在显示该 session）。返回 True 表示确有匹配的活跃签到交互被更新。
        必须在「未持有 ``_interaction_lock``」时调用。
        """
        updated = False
        with self._interaction_lock:
            cur = self._active_interaction if isinstance(self._active_interaction, dict) else None
            if cur and cur.get("type") in ("checkin", "checkout") and int(cur.get("session_id", 0) or 0) == session_id:
                cur["title"] = title
                cur["class_name"] = class_name
                cur["expires_at"] = expires_at
                if checkin_mode:
                    cur["checkin_mode"] = checkin_mode
                self._cancel_checkin_expiry_timer()
                self._schedule_checkin_expiry_timer(session_id, expires_at)
                updated = True
        # 弹窗刷新是线程安全的队列操作，放在锁外执行
        try:
            self._interaction_popup.update_session_meta(
                session_id=session_id,
                title=title,
                class_name=class_name,
                expires_at=expires_at,
                checkin_mode=checkin_mode,
                require_password=require_password,
            )
        except Exception:
            self._log.debug("refresh checkin popup meta failed", exc_info=True)
        return updated

    def get_active_interaction(self) -> dict:
        with self._interaction_lock:
            if not isinstance(self._active_interaction, dict):
                return {"enabled": self._interaction_enabled, "active": False, "interaction": None}
            return {"enabled": self._interaction_enabled, "active": True, "interaction": dict(self._active_interaction)}

    def respond_interaction(self, *, session_id: int, action: str, option_index: int = -1, extra: Optional[dict] = None) -> dict:
        if not self._interaction_enabled:
            return {"ok": False, "error": "classroom interaction is disabled by config"}
        if not self._event_requester:
            return {"ok": False, "error": "not connected"}

        try:
            sid = int(session_id)
        except Exception:
            return {"ok": False, "error": "invalid session_id"}
        if sid <= 0:
            return {"ok": False, "error": "invalid session_id"}

        act = str(action or "").strip()
        if act not in ("rollcall_checkin", "quick_answer_buzz", "poll_vote", "quiz_submit", "number_bomb_pick"):
            return {"ok": False, "error": "unsupported action"}

        msg_origin = ""
        with self._interaction_lock:
            it = self._active_interaction if isinstance(self._active_interaction, dict) else None
            if not it or int(it.get("session_id", 0) or 0) != sid:
                return {"ok": False, "error": "no active interaction session"}
            if act != "number_bomb_pick" and bool(it.get("responded", False)):
                return {"ok": False, "error": "already responded"}

            itype = str(it.get("type", "") or "")
            if itype == "number_bomb" or act == "number_bomb_pick":
                if bool(it.get("ended", False)):
                    return {"ok": False, "error": "活动已结束"}
                ex = extra if isinstance(extra, dict) else {}
                try:
                    num = int(ex.get("number"))
                    turn_no = int(ex.get("turn_no") or it.get("turn_no") or 0)
                except Exception:
                    return {"ok": False, "error": "无效的出牌参数"}
                if turn_no <= 0:
                    return {"ok": False, "error": "无效的回合编号"}
                if it.get("last_submitted_turn_no") == turn_no:
                    return {"ok": False, "error": "本回合已提交，请等待结果"}
                msg_data = {"session_id": sid, "number": num, "turn_no": turn_no}
                msg_origin = str(it.get("origin") or "").strip()
                idx = -1
            elif itype == "poll":
                try:
                    idx = int(option_index)
                except Exception:
                    return {"ok": False, "error": "invalid option_index"}
                options = it.get("options", [])
                if not isinstance(options, list) or idx < 0 or idx >= len(options):
                    return {"ok": False, "error": "option_index out of range"}
                msg_data = {"session_id": sid, "option_index": idx}
            elif itype == "quick_quiz":
                ex = extra if isinstance(extra, dict) else {}
                selected_raw = ex.get("selected") if isinstance(ex.get("selected"), list) else []
                opt_count = len(it.get("options", []) or [])
                selected = sorted({int(v) for v in selected_raw if isinstance(v, (int, float)) and 0 <= int(v) < opt_count})
                qtype = str(it.get("question_type", "single") or "single")
                if qtype == "single" and len(selected) != 1:
                    return {"ok": False, "error": "请选择一个答案"}
                if qtype == "judge" and len(selected) != 1:
                    return {"ok": False, "error": "请选择一个答案"}
                if qtype == "multiple" and len(selected) < 1:
                    return {"ok": False, "error": "请至少选择一个答案"}
                idx = selected[0] if selected else -1
                msg_data = {"session_id": sid, "option_index": idx, "selected": selected}
            else:
                idx = -1
                msg_data = {"session_id": sid, "option_index": idx}

        msg = {
            "type": "event",
            "module": "classroom",
            "action": act,
            "data": msg_data,
        }
        if msg_origin:
            msg["__origin__"] = msg_origin
        res = self._event_requester(msg, 8.0)
        if not isinstance(res, dict) or not bool(res.get("ok", False)):
            err = "submit failed"
            if isinstance(res, dict) and res.get("error"):
                err = str(res.get("error"))
            return {"ok": False, "error": err}

        with self._interaction_lock:
            if isinstance(self._active_interaction, dict) and int(self._active_interaction.get("session_id", 0) or 0) == sid:
                if act == "number_bomb_pick":
                    self._active_interaction["last_submitted_turn_no"] = msg_data.get("turn_no")
                else:
                    self._active_interaction["responded"] = True
                    self._active_interaction["responded_action"] = act
                    self._active_interaction["responded_option_index"] = idx
                    if itype == "quick_quiz":
                        self._active_interaction["responded_selected"] = msg_data.get("selected", [])
        return {"ok": True, "response": res}

    def handle_command(self, action: str, data: dict) -> dict:
        payload = data if isinstance(data, dict) else {}
        origin = str(payload.get("__origin__", "") or "").strip()
        if origin:
            self._last_origin = origin

        if action in ('class_checkin_start','class_checkin_assigned','class_checkin_unbound','class_session_close','class_session_update') and 'identity_valid' in payload:
            if not self._identities.apply(origin, payload, allow_unbound_transition=action == 'class_checkin_start'):
                return {'ok':True, 'identity_rejected':True, 'message':'stale classroom identity'}

        if action == "poll_results_show":
            if not self._interaction_enabled:
                return {"ok": False, "error": "classroom interaction is disabled by config"}

            sid = payload.get("session_id")
            try:
                sid = int(sid)
            except Exception:
                return {"ok": False, "error": "session_id must be int"}
            if sid <= 0:
                return {"ok": False, "error": "invalid session_id"}

            question = str(payload.get("question", "") or "").strip()
            options = payload.get("options", [])
            poll_counts = payload.get("poll_counts", [])
            expires_at = str(payload.get("expires_at", "") or "").strip()
            closed_at = str(payload.get("closed_at", "") or "").strip()
            status = str(payload.get("status", "") or "").strip()
            try:
                response_count = int(payload.get("response_count", 0) or 0)
            except Exception:
                response_count = 0
            try:
                target_count = int(payload.get("target_count", 0) or 0)
            except Exception:
                target_count = 0

            if not isinstance(options, list):
                return {"ok": False, "error": "options must be list"}
            if not isinstance(poll_counts, list):
                return {"ok": False, "error": "poll_counts must be list"}

            popup_res = {"ok": True}
            try:
                popup_res = self._interaction_popup.show_poll_results(
                    session_id=sid,
                    question=question,
                    options=options,
                    poll_counts=poll_counts,
                    response_count=response_count,
                    target_count=target_count,
                    expires_at=expires_at,
                    closed_at=closed_at,
                    status=status or "closed",
                )
            except Exception as e:
                popup_res = {"ok": False, "error": str(e)}
                self._log.exception("poll results popup show failed: session_id=%s", sid)

            if not isinstance(popup_res, dict) or not bool(popup_res.get("ok", False)):
                err = "poll results popup show failed"
                if isinstance(popup_res, dict) and popup_res.get("error"):
                    err = str(popup_res.get("error"))
                self._log.warning("poll results popup show failed: session_id=%s err=%s", sid, err)
                return {"ok": False, "error": err, "session_id": sid}

            return {"ok": True, "message": "poll results shown", "session_id": sid}

        # ── 统一课堂签到 ──
        if action == "class_checkin_start":
            if not self._interaction_enabled:
                return {"ok": False, "error": "classroom interaction is disabled by config"}

            sid = payload.get("session_id")
            try:
                sid = int(sid)
            except Exception:
                return {"ok": False, "error": "session_id must be int"}
            if sid <= 0:
                return {"ok": False, "error": "invalid session_id"}

            title = str(payload.get("title", "") or "").strip()
            class_name = str(payload.get("class_name", "") or "").strip()
            started_at = str(payload.get("started_at", "") or "").strip()
            expires_at = str(payload.get("expires_at", "") or "").strip()
            # 旧服务端不带该字段 → 默认要求密码,保持向后兼容
            require_password = bool(payload.get("require_password", True))
            checkin_mode = str(payload.get("checkin_mode", "") or "").strip().lower()
            if checkin_mode not in ("none", "password", "passcode", "gesture"):
                checkin_mode = "password" if require_password else "none"
            late_after_min = max(0, int(payload.get("late_after_min", 0) or 0))
            force_checkin = bool(payload.get("force_checkin", False))
            force_topmost_interval_sec = max(1, min(30, int(payload.get("force_topmost_interval_sec", 3) or 3)))
            force_emergency_hash = str(payload.get("force_emergency_hash", "") or "").strip()
            origin = str(payload.get("__origin__", "") or "")

            already_active = False
            with self._interaction_lock:
                cur = self._active_interaction if isinstance(self._active_interaction, dict) else None
                if (cur and cur.get("type") == "checkin" and int(cur.get("session_id", 0) or 0) == sid
                        and cur.get("origin", "") == origin
                        and self._interaction_popup.is_active(sid, "checkin", origin)):
                    already_active = True
                else:
                    self._cancel_checkin_expiry_timer()
                    self._active_interaction = {
                        "type": "checkin",
                        "origin": origin,
                        "session_id": sid,
                        "title": title,
                        "class_name": class_name,
                        "expires_at": expires_at,
                        "checkin_mode": checkin_mode,
                        "force_checkin": force_checkin,
                        "responded": False,
                        "responded_action": "",
                        "responded_option_index": -1,
                    }
                    self._schedule_checkin_expiry_timer(sid, expires_at)
                staged_interaction = self._active_interaction

            if already_active:
                # 重连后 sync provider 会重推 class_checkin_start；若此期间教师改过
                # 上课/下课时间、验证方式或取消了强制签到，这里同步刷新。
                self._log.info("checkin already active for session=%d", sid)
                self._refresh_active_checkin_meta(
                    sid, title, class_name, expires_at,
                    checkin_mode=checkin_mode, require_password=require_password,
                )
                if not force_checkin:
                    try:
                        self._interaction_popup.cancel_force(session_id=sid, allow_close=False)
                    except Exception:
                        pass
                self._interaction_popup.reveal(session_id=sid, session_type="checkin", origin=origin)
                return {"ok": True, "message": "already active", "session_id": sid}

            popup_res = {"ok": True}
            try:
                def _submit_checkin(student_id: str, credential: str) -> dict:
                    if not self._event_requester:
                        return {"ok": False, "error": "not connected"}
                    def _request(action, data):
                        try:
                            return self._event_requester({
                                "type": "event",
                                "module": "classroom",
                                "action": action,
                                "__origin__": origin,
                                "data": {"session_id": sid, **data},
                            }, 8.0)
                        except Exception as exc:
                            return {"ok": False, "error": str(exc)}

                    res = _request("checkin_request", {
                        "student_id": student_id,
                        "password": credential,
                        "credential": credential,
                    })
                    if not isinstance(res, dict) or not res.get("ok"):
                        # The write may have committed before its acknowledgement was lost.
                        confirmed = _request("checkin_status", {})
                        if (isinstance(confirmed, dict) and confirmed.get("ok")
                                and confirmed.get("signed_in") and confirmed.get("student_id")
                                and confirmed.get("session_id") == sid):
                            res = confirmed
                    if isinstance(res, dict) and res.get('ok') and 'identity_valid' in res:
                        if not self._identities.apply(origin, res):
                            return {'ok':False, 'identity_rejected':True, 'error':'stale classroom identity'}
                    with self._interaction_lock:
                        active = self._active_interaction or {}
                        if (active.get("type") != "checkin" or active.get("session_id") != sid
                                or active.get("origin", "") != origin):
                            return {"ok": False, "error": "课堂已变更，请以当前签到窗口为准"}
                    # 签到成功 → 通知外部（公告/积分/商城/聊天/网盘）建立学生身份
                    try:
                        if isinstance(res, dict) and bool(res.get("ok", False)):
                            cb = self._on_student_identified
                            if cb:
                                s_id = str(res.get("student_id") or student_id).strip()
                                s_name = str(res.get("student_name", "") or "").strip()
                                self._last_checkin_class_name = str(res.get("class_name") or class_name or "").strip()
                                cb(s_id, s_name)
                    except Exception as _e:
                        self._log.debug("on_student_identified callback error: %s", _e)
                    # 签到 ack → 让外部（如 points 模块）消费附带的视图数据
                    try:
                        if isinstance(res, dict) and bool(res.get("ok", False)):
                            cb2 = self._on_checkin_ack
                            if cb2:
                                cb2(res)
                    except Exception as _e:
                        self._log.debug("on_checkin_ack callback error: %s", _e)
                    return res

                popup_res = self._interaction_popup.show_checkin(
                    session_id=sid,
                    title=title,
                    class_name=class_name,
                    expires_at=expires_at,
                    submit_fn=_submit_checkin,
                    require_password=require_password,
                    checkin_mode=checkin_mode,
                    started_at=started_at,
                    late_after_min=late_after_min,
                    force_checkin=force_checkin,
                    force_topmost_interval_sec=force_topmost_interval_sec,
                    force_emergency_hash=force_emergency_hash,
                    origin=origin,
                )
            except Exception as e:
                popup_res = {"ok": False, "error": str(e)}
                self._log.exception("checkin popup show failed: session_id=%s", sid)

            if not isinstance(popup_res, dict) or not bool(popup_res.get("ok", False)):
                err = "checkin popup show failed"
                if isinstance(popup_res, dict) and popup_res.get("error"):
                    err = str(popup_res.get("error"))
                self._log.warning("checkin popup show failed: session_id=%s err=%s", sid, err)
                with self._interaction_lock:
                    if self._active_interaction is staged_interaction:
                        self._active_interaction = None
                        self._cancel_checkin_expiry_timer()
                return {"ok": False, "error": err, "session_id": sid}
            return {"ok": True, "message": "checkin popup shown", "session_id": sid}

        if action == "class_session_update":
            # 教师在上课过程中修改了课堂信息（标题/班级/上课时间/下课时间）。
            # 仅刷新本地缓存的课堂截止时间与签到弹窗，不弹出任何新窗口——已签到
            # 学生对此无感，依赖签到的窗口也据新的下课时间正确失效。
            sid = payload.get("session_id")
            try:
                sid = int(sid)
            except Exception:
                return {"ok": False, "error": "session_id must be int"}
            if sid <= 0:
                return {"ok": False, "error": "invalid session_id"}

            title = str(payload.get("title", "") or "").strip()
            class_name = str(payload.get("class_name", "") or "").strip()
            expires_at = str(payload.get("expires_at", "") or "").strip()
            checkin_mode = str(payload.get("checkin_mode", "") or "").strip().lower()
            req_pw = payload.get("require_password") if "require_password" in payload else None
            updated = self._refresh_active_checkin_meta(
                sid, title, class_name, expires_at,
                checkin_mode=checkin_mode,
                require_password=(bool(req_pw) if req_pw is not None else None),
            )
            self._log.info(
                "class_session_update: session=%d expires_at=%s updated=%s",
                sid, expires_at or "-", updated,
            )
            return {"ok": True, "message": "class session updated", "session_id": sid, "updated": updated}

        if action == "class_checkin_force_cancel":
            # 教师远程取消强制签到/强制签退后门：立即退出全屏和定时置顶
            sid = payload.get("session_id")
            try:
                sid = int(sid)
            except Exception:
                sid = 0
            try:
                self._interaction_popup.cancel_force(
                    session_id=sid,
                    allow_close=True,
                    reason="教师已解除强制签到",
                )
            except Exception:
                self._log.debug("cancel_force failed", exc_info=True)
            self._log.info("force checkin cancelled remotely: session=%s", sid)
            return {"ok": True, "message": "force checkin cancelled", "session_id": sid}

        if action == "class_checkout_start":
            if not self._interaction_enabled:
                return {"ok": False, "error": "classroom interaction is disabled by config"}
            sid = payload.get("session_id")
            try:
                sid = int(sid)
            except Exception:
                return {"ok": False, "error": "session_id must be int"}
            if sid <= 0:
                return {"ok": False, "error": "invalid session_id"}

            title = str(payload.get("title", "") or "").strip()
            class_name = str(payload.get("class_name", "") or "").strip()
            expires_at = str(payload.get("expires_at", "") or "").strip()
            checkout_mode = str(payload.get("checkout_mode", "button") or "button").strip().lower()
            if checkout_mode not in ("button", "password", "passcode", "gesture"):
                checkout_mode = "button"
            student_id = str(payload.get("student_id", "") or "").strip()
            student_name = str(payload.get("student_name", "") or "").strip()
            force_checkin = bool(payload.get("force_checkin", False))
            force_topmost_interval_sec = max(1, min(30, int(payload.get("force_topmost_interval_sec", 3) or 3)))
            force_emergency_hash = str(payload.get("force_emergency_hash", "") or "").strip()
            origin = str(payload.get("__origin__", "") or "")

            already_active = False
            with self._interaction_lock:
                cur = self._active_interaction if isinstance(self._active_interaction, dict) else None
                if (cur and cur.get("type") == "checkout" and int(cur.get("session_id", 0) or 0) == sid
                        and cur.get("origin", "") == origin
                        and self._interaction_popup.is_active(sid, "checkout", origin)):
                    already_active = True
                else:
                    self._cancel_checkin_expiry_timer()
                    self._active_interaction = {
                        "type": "checkout",
                        "origin": origin,
                        "session_id": sid,
                        "title": title,
                        "class_name": class_name,
                        "expires_at": expires_at,
                        "checkout_mode": checkout_mode,
                        "responded": False,
                    }
                    self._schedule_checkin_expiry_timer(sid, expires_at)
                staged_interaction = self._active_interaction

            if already_active:
                self._refresh_active_checkin_meta(sid, title, class_name, expires_at)
                if not force_checkin:
                    try:
                        self._interaction_popup.cancel_force(session_id=sid, allow_close=False)
                    except Exception:
                        pass
                self._interaction_popup.reveal(session_id=sid, session_type="checkout", origin=origin)
                return {"ok": True, "message": "already active", "session_id": sid}

            popup_res = {"ok": True}
            try:
                def _submit_checkout(credential: str) -> dict:
                    if not self._event_requester:
                        return {"ok": False, "error": "not connected"}
                    try:
                        return self._event_requester({
                            "type": "event",
                            "module": "classroom",
                            "action": "checkout_request",
                            "__origin__": origin,
                            "data": {"session_id": sid, "credential": credential},
                        }, 8.0)
                    except Exception as exc:
                        return {"ok": False, "error": str(exc)}

                popup_res = self._interaction_popup.show_checkout(
                    session_id=sid,
                    title=title,
                    class_name=class_name,
                    expires_at=expires_at,
                    checkout_mode=checkout_mode,
                    student_id=student_id,
                    student_name=student_name,
                    submit_fn=_submit_checkout,
                    force_checkin=force_checkin,
                    force_topmost_interval_sec=force_topmost_interval_sec,
                    force_emergency_hash=force_emergency_hash,
                    origin=origin,
                )
            except Exception as e:
                popup_res = {"ok": False, "error": str(e)}
                self._log.exception("checkout popup show failed: session_id=%s", sid)

            if not isinstance(popup_res, dict) or not bool(popup_res.get("ok", False)):
                err = str(popup_res.get("error") if isinstance(popup_res, dict) else "") or "checkout popup show failed"
                with self._interaction_lock:
                    if self._active_interaction is staged_interaction:
                        self._active_interaction = None
                        self._cancel_checkin_expiry_timer()
                return {"ok": False, "error": err, "session_id": sid}
            return {"ok": True, "message": "checkout popup shown", "session_id": sid}

        if action in ("class_checkout_assigned", "class_checkout_close"):
            sid = payload.get("session_id")
            try:
                sid = int(sid)
            except Exception:
                sid = 0
            reason = str(payload.get("reason", "") or "").strip()
            if not reason:
                sname = str(payload.get("student_name", "") or "").strip()
                reason = f"签退已确认: {sname}" if action == "class_checkout_assigned" and sname else "签退已结束"
            origin = str(payload.get("__origin__", "") or "")
            with self._interaction_lock:
                cur = self._active_interaction if isinstance(self._active_interaction, dict) else None
                if (cur and cur.get("type") == "checkout" and cur.get("origin", "") == origin):
                    if sid == 0 or int(cur.get("session_id", 0) or 0) == sid:
                        self._active_interaction = None
                        self._cancel_checkin_expiry_timer()
            try:
                self._interaction_popup.close(session_id=sid, reason=reason, session_type="checkout", origin=origin)
            except Exception:
                pass
            return {"ok": True, "message": f"{action} received"}

        if action == "class_checkin_assigned":
            # 教师指定签到成功 → 关闭客户端签到弹窗
            sid = payload.get("session_id")
            try:
                sid = int(sid)
            except Exception:
                sid = 0
            student_name = str(payload.get("student_name", "") or "").strip()
            with self._interaction_lock:
                cur = self._active_interaction if isinstance(self._active_interaction, dict) else None
                if (cur and cur.get("type") == "checkin"
                        and cur.get("origin", "") == str(payload.get("__origin__", "") or "")):
                    if sid == 0 or int(cur.get("session_id", 0) or 0) == sid:
                        self._active_interaction = None
                        self._cancel_checkin_expiry_timer()
            try:
                self._interaction_popup.close(session_id=sid, reason=f"签到已确认: {student_name}",
                                              session_type="checkin", origin=str(payload.get("__origin__", "") or ""))
            except Exception:
                pass
            self._log.info("teacher assigned checkin: session=%s student=%s", sid, student_name)
            return {"ok": True, "message": "checkin assigned, popup closed"}

        if action == "class_session_close":
            sid = payload.get("session_id")
            try:
                sid = int(sid)
            except Exception:
                sid = 0
            origin = str(payload.get("__origin__", "") or "")
            with self._interaction_lock:
                cur = self._active_interaction if isinstance(self._active_interaction, dict) else None
                if (cur and cur.get("type") in ("checkin", "checkout")
                        and cur.get("origin", "") == origin):
                    if sid == 0 or int(cur.get("session_id", 0) or 0) == sid:
                        self._active_interaction = None
                        self._cancel_checkin_expiry_timer()
            for st in ("checkin", "checkout"):
                try:
                    self._interaction_popup.close(session_id=sid, session_type=st, origin=origin)
                except Exception:
                    pass
            return {"ok": True, "message": "class session close received"}

        if action == "class_checkin_unbound":
            # 教师解绑/移除本机学生的签到 → 学生登出。实际清退（还原壁纸/指针、
            # 关闭商城/积分窗口、清聊天与网盘身份）由 main_new._handle_command
            # 的 set_checkin_state(False) 扇出完成（与 class_session_close 同链路）。
            self._log.info("checkin unbound by teacher: session=%s student=%s",
                           payload.get("session_id"), payload.get("student_id", ""))
            return {"ok": True, "message": "checkin unbound, signout cleanup dispatched"}

        if action == "random_pick_start":
            if not self._interaction_enabled:
                return {"ok": False, "error": "classroom interaction is disabled by config"}

            sid = payload.get("session_id")
            try:
                sid = int(sid)
            except Exception:
                return {"ok": False, "error": "session_id must be int"}
            if sid <= 0:
                return {"ok": False, "error": "invalid session_id"}

            title = str(payload.get("title", "") or "").strip()
            candidates = payload.get("candidates", [])
            picked = payload.get("picked", [])
            expires_at = str(payload.get("expires_at", "") or "").strip()
            skip_animation = bool(payload.get("skip_animation", False))
            asset_base = self._get_http_base(origin)

            if not isinstance(candidates, list) or not isinstance(picked, list):
                return {"ok": False, "error": "candidates and picked must be lists"}

            with self._interaction_lock:
                cur = self._active_interaction if isinstance(self._active_interaction, dict) else None
                if (cur and cur.get("type") == "random_pick"
                        and int(cur.get("session_id", 0) or 0) == sid
                        and cur.get("draw_no", 0) == payload.get("draw_no", 0)
                        and cur.get("picked") == picked):
                    self._log.info("random_pick already active for session=%d, skipping", sid)
                    return {"ok": True, "message": "already active", "session_id": sid}
                self._active_interaction = {
                    "type": "random_pick",
                    "session_id": sid,
                    "draw_no": payload.get("draw_no", 0),
                    "title": title,
                    "candidates": candidates,
                    "picked": picked,
                    "expires_at": expires_at,
                    "responded": False,
                    "responded_action": "",
                    "responded_option_index": -1,
                }

            popup_res = {"ok": True}
            try:
                my_device_id = ""
                try:
                    my_device_id = get_device_id()
                except Exception:
                    pass
                popup_res = self._interaction_popup.show_random_pick(
                    session_id=sid,
                    title=title,
                    candidates=candidates,
                    picked=picked,
                    expires_at=expires_at,
                    my_device_id=my_device_id,
                    draw_no=payload.get("draw_no", 0),
                    sync_reveal=bool(payload.get("sync_reveal", False)),
                    draw_id=str(payload.get('draw_id') or ''),
                    skip_animation=skip_animation,
                    asset_base=asset_base,
                )
            except Exception as e:
                popup_res = {"ok": False, "error": str(e)}
                self._log.exception("random_pick popup show failed: session_id=%s", sid)

            if not isinstance(popup_res, dict) or not bool(popup_res.get("ok", False)):
                with self._interaction_lock:
                    self._active_interaction = None
                err = "random_pick popup show failed"
                if isinstance(popup_res, dict) and popup_res.get("error"):
                    err = str(popup_res.get("error"))
                self._log.warning("random_pick popup show failed: session_id=%s err=%s", sid, err)
                return {"ok": False, "error": err, "session_id": sid}
            return {"ok": True, "message": "random_pick started", "session_id": sid}

        if action == "random_pick_reveal":
            # 教师端手动跳过抽选动画 → 学生端立即中断滚动、直接揭晓选中者。
            sid = payload.get("session_id")
            try:
                sid = int(sid)
            except Exception:
                return {"ok": False, "error": "session_id must be int"}
            if sid <= 0:
                return {"ok": False, "error": "invalid session_id"}
            try:
                self._interaction_popup.reveal_random_pick(
                    session_id=sid, draw_no=payload.get("draw_no", 0),
                    revealed_count=payload.get("revealed_count", 0), draw_id=str(payload.get('draw_id') or ''))
            except Exception as e:
                self._log.warning("random_pick reveal failed: session_id=%s err=%s", sid, e)
                return {"ok": False, "error": str(e), "session_id": sid}
            return {"ok": True, "message": "random_pick revealed", "session_id": sid}

        if action == "quiz_start":
            if not self._interaction_enabled:
                return {"ok": False, "error": "classroom interaction is disabled by config"}

            sid = payload.get("session_id")
            try:
                sid = int(sid)
            except Exception:
                return {"ok": False, "error": "session_id must be int"}
            if sid <= 0:
                return {"ok": False, "error": "invalid session_id"}

            title = str(payload.get("title", "") or "").strip()
            qtype = str(payload.get("question_type", "single") or "single").strip()
            if qtype not in ("single", "multiple", "judge"):
                qtype = "single"
            stem = str(payload.get("stem", "") or "").strip()
            stem_images = payload.get("stem_images", []) or []
            options = payload.get("options", []) or []
            expires_at = str(payload.get("expires_at", "") or "").strip()
            started_at = str(payload.get("started_at", "") or "").strip()
            if not isinstance(options, list):
                return {"ok": False, "error": "options must be list"}
            if not isinstance(stem_images, list):
                stem_images = []

            with self._interaction_lock:
                cur = self._active_interaction if isinstance(self._active_interaction, dict) else None
                if cur and cur.get("type") == "quick_quiz" and int(cur.get("session_id", 0) or 0) == sid:
                    self._log.info("quiz already active for session=%d, skipping", sid)
                    return {"ok": True, "message": "already active", "session_id": sid}
                self._active_interaction = {
                    "type": "quick_quiz",
                    "session_id": sid,
                    "title": title,
                    "question_type": qtype,
                    "stem": stem,
                    "stem_images": list(stem_images),
                    "options": list(options),
                    "started_at": started_at,
                    "expires_at": expires_at,
                    "responded": False,
                    "responded_action": "",
                    "responded_option_index": -1,
                    "responded_selected": [],
                }

            self._log.info(
                "quiz_start dispatching popup: session=%s type=%s stem_len=%d options=%d stem_images=%d",
                sid, qtype, len(stem), len(options), len(stem_images),
            )
            popup_res = {"ok": True}
            try:
                def _submit_quiz(selected: list) -> dict:
                    return self.respond_interaction(
                        session_id=sid,
                        action="quiz_submit",
                        extra={"selected": list(selected or [])},
                    )

                popup_res = self._interaction_popup.show_quick_quiz(
                    session_id=sid,
                    title=title,
                    question_type=qtype,
                    stem=stem,
                    stem_images=list(stem_images),
                    options=list(options),
                    expires_at=expires_at,
                    submit_fn=_submit_quiz,
                    asset_base_fn=self._quiz_asset_base,
                )
            except Exception as e:
                popup_res = {"ok": False, "error": str(e)}
                self._log.exception("quiz popup show failed: session_id=%s", sid)

            self._log.info("quiz_start popup result: session=%s res=%s", sid, popup_res)
            if not isinstance(popup_res, dict) or not bool(popup_res.get("ok", False)):
                err = "quiz popup show failed"
                if isinstance(popup_res, dict) and popup_res.get("error"):
                    err = str(popup_res.get("error"))
                self._log.warning("quiz popup show failed: session_id=%s err=%s", sid, err)
                return {"ok": False, "error": err, "session_id": sid}
            return {"ok": True, "message": "quiz started", "session_id": sid}

        if action == "quiz_results_show":
            if not self._interaction_enabled:
                return {"ok": False, "error": "classroom interaction is disabled by config"}

            sid = payload.get("session_id")
            try:
                sid = int(sid)
            except Exception:
                return {"ok": False, "error": "session_id must be int"}
            if sid <= 0:
                return {"ok": False, "error": "invalid session_id"}

            popup_res = {"ok": True}
            try:
                popup_res = self._interaction_popup.show_quick_quiz_results(
                    session_id=sid,
                    question_type=str(payload.get("question_type", "single") or "single"),
                    stem=str(payload.get("stem", "") or ""),
                    stem_images=list(payload.get("stem_images", []) or []),
                    options=list(payload.get("options", []) or []),
                    correct_answer=list(payload.get("correct_answer", []) or []),
                    my_selected=list(payload.get("my_selected", []) or []),
                    my_correct=bool(payload.get("my_correct", False)),
                    analysis=str(payload.get("analysis", "") or ""),
                    accuracy=float(payload.get("accuracy", 0.0) or 0.0),
                    correct_count=int(payload.get("correct_count", 0) or 0),
                    response_count=int(payload.get("response_count", 0) or 0),
                    target_count=int(payload.get("target_count", 0) or 0),
                    asset_base_fn=self._quiz_asset_base,
                )
            except Exception as e:
                popup_res = {"ok": False, "error": str(e)}
                self._log.exception("quiz results popup show failed: session_id=%s", sid)

            if not isinstance(popup_res, dict) or not bool(popup_res.get("ok", False)):
                err = "quiz results popup show failed"
                if isinstance(popup_res, dict) and popup_res.get("error"):
                    err = str(popup_res.get("error"))
                return {"ok": False, "error": err, "session_id": sid}
            return {"ok": True, "message": "quiz results shown", "session_id": sid}

        if action in ("number_bomb_start", "number_bomb_state", "number_bomb_end"):
            if not self._interaction_enabled:
                return {"ok": False, "error": "classroom interaction is disabled by config"}

            sid = payload.get("session_id")
            try:
                sid = int(sid)
            except Exception:
                return {"ok": False, "error": "session_id must be int"}
            if sid <= 0:
                return {"ok": False, "error": "invalid session_id"}

            try:
                turn_no = int(payload.get("turn_no") or 0)
            except Exception:
                turn_no = 0
            is_end = (
                action == "number_bomb_end"
                or bool(payload.get("exploded"))
                or str(payload.get("status", "") or "").strip().lower() == "closed"
            )

            my_device_id = ""
            try:
                my_device_id = str(get_device_id() or "").strip()
            except Exception:
                my_device_id = ""
            if not my_device_id:
                my_device_id = str(payload.get("my_device_id", "") or "").strip()

            asset_base = self._get_http_base(origin)
            nb_payload = dict(payload)
            nb_payload["my_device_id"] = my_device_id
            nb_payload["is_my_turn"] = bool(
                not is_end
                and my_device_id
                and str(payload.get("current_device_id", "") or "").strip() == my_device_id
            )
            nb_payload["asset_base"] = asset_base
            nb_payload["origin"] = origin
            nb_payload["ended"] = is_end

            with self._interaction_lock:
                cur = self._active_interaction if isinstance(self._active_interaction, dict) else None
                same_session = bool(cur and cur.get("type") == "number_bomb" and int(cur.get("session_id", 0) or 0) == sid)
                cur_turn = int(cur.get("turn_no") or 0) if same_session else 0
                if same_session and cur.get("ended") and not is_end:
                    return {"ok": True, "message": "already ended", "session_id": sid}
                if same_session and not is_end and turn_no < cur_turn:
                    return {"ok": True, "message": "stale frame ignored", "session_id": sid}
                last_sub = cur.get("last_submitted_turn_no") if (same_session and turn_no == cur_turn) else None
                self._active_interaction = {
                    "type": "number_bomb",
                    "session_id": sid,
                    "origin": origin,
                    "turn_no": turn_no,
                    "ended": is_end,
                    "responded": False,
                    "last_submitted_turn_no": last_sub,
                    "current_player_offline": bool(payload.get("current_player_offline", False)),
                }

            def _submit_nb(number_val: int, tno: int) -> dict:
                return self.respond_interaction(
                    session_id=sid,
                    action="number_bomb_pick",
                    extra={"number": int(number_val), "turn_no": int(tno)},
                )

            updated = False
            if same_session:
                try:
                    updated = bool(self._interaction_popup.update_number_bomb(payload=nb_payload))
                except Exception:
                    updated = False

            if not updated:
                try:
                    popup_res = self._interaction_popup.show_number_bomb(
                        payload=nb_payload,
                        submit_fn=_submit_nb,
                    )
                except Exception as e:
                    popup_res = {"ok": False, "error": str(e)}
                    self._log.exception("number_bomb popup show failed: session_id=%s", sid)
                if not isinstance(popup_res, dict) or not bool(popup_res.get("ok", False)):
                    err = str((popup_res or {}).get("error") or "number_bomb popup show failed")
                    self._log.warning("number_bomb popup show failed: session_id=%s err=%s", sid, err)
                    return {"ok": False, "error": err, "session_id": sid}

            return {"ok": True, "message": f"number_bomb {action}", "session_id": sid}

        if action in ("rollcall_start", "quick_answer_start", "poll_start", "interaction_close"):
            if not self._interaction_enabled:
                return {"ok": False, "error": "classroom interaction is disabled by config"}

            if action == "interaction_close":
                sid = payload.get("session_id")
                try:
                    sid = int(sid)
                except Exception:
                    sid = 0
                with self._interaction_lock:
                    cur = self._active_interaction if isinstance(self._active_interaction, dict) else None
                    if cur and sid and int(cur.get("session_id", 0) or 0) == sid:
                        self._active_interaction = None
                try:
                    self._interaction_popup.close(session_id=sid)
                except Exception:
                    pass
                return {"ok": True, "message": "interaction closed"}

            sid = payload.get("session_id")
            try:
                sid = int(sid)
            except Exception:
                return {"ok": False, "error": "session_id must be int"}
            if sid <= 0:
                return {"ok": False, "error": "invalid session_id"}

            itype = "rollcall" if action == "rollcall_start" else "quick_answer" if action == "quick_answer_start" else "poll"
            title = str(payload.get("title", "") or "").strip()
            question = str(payload.get("question", "") or "").strip()
            expires_at = str(payload.get("expires_at", "") or "").strip()
            started_at = str(payload.get("started_at", "") or "").strip()
            options = payload.get("options", []) if itype == "poll" else []
            if itype == "poll" and not isinstance(options, list):
                return {"ok": False, "error": "options must be list"}

            with self._interaction_lock:
                cur = self._active_interaction if isinstance(self._active_interaction, dict) else None
                if cur and cur.get("type") == itype and int(cur.get("session_id", 0) or 0) == sid:
                    self._log.info("%s already active for session=%d, skipping", itype, sid)
                    return {"ok": True, "message": "already active", "session_id": sid, "type": itype}
                self._active_interaction = {
                    "type": itype,
                    "session_id": sid,
                    "title": title,
                    "question": question,
                    "options": options if isinstance(options, list) else [],
                    "started_at": started_at,
                    "expires_at": expires_at,
                    "responded": False,
                    "responded_action": "",
                    "responded_option_index": -1,
                }

            # 弹出独立 GUI 窗口让学生响应（避免暴露本地 Web UI）
            popup_res = {"ok": True}
            try:
                def _submit(act: str, idx: int) -> dict:
                    return self.respond_interaction(session_id=sid, action=act, option_index=idx)

                if itype == "rollcall":
                    popup_res = self._interaction_popup.show_rollcall(
                        session_id=sid,
                        title=title,
                        expires_at=expires_at,
                        submit_fn=_submit,
                    )
                elif itype == "quick_answer":
                    popup_res = self._interaction_popup.show_quick_answer(
                        session_id=sid,
                        question=question,
                        expires_at=expires_at,
                        submit_fn=_submit,
                    )
                else:
                    popup_res = self._interaction_popup.show_poll(
                        session_id=sid,
                        question=question,
                        options=options if isinstance(options, list) else [],
                        expires_at=expires_at,
                        submit_fn=_submit,
                    )
            except Exception as e:
                popup_res = {"ok": False, "error": str(e)}
                self._log.exception("interaction popup show failed: type=%s session_id=%s", itype, sid)

            if not isinstance(popup_res, dict) or not bool(popup_res.get("ok", False)):
                err = "interaction popup show failed"
                if isinstance(popup_res, dict) and popup_res.get("error"):
                    err = str(popup_res.get("error"))
                self._log.warning("interaction popup show failed: type=%s session_id=%s err=%s", itype, sid, err)
                return {"ok": False, "error": err, "session_id": sid, "type": itype}
            return {"ok": True, "message": "interaction started", "session_id": sid, "type": itype}

        if action == "lock_screen":
            message = payload.get("message", "")
            if not isinstance(message, str):
                return {"ok": False, "error": "message must be string"}
            bg_color = str(payload.get("bg_color", "") or "")
            text_color = str(payload.get("text_color", "") or "")
            title = str(payload.get("title", "") or "")
            result = self._controller.lock(message, bg_color=bg_color, text_color=text_color, title=title)
            # 封堵无障碍逃逸：锁屏期间禁用 Windows 锁屏/登录界面右下角"无障碍"按钮
            try:
                if isinstance(result, dict) and result.get("ok"):
                    from ..secure_lockdown import apply_lockdown
                    apply_lockdown("lock")
            except Exception:
                logging.getLogger(__name__).warning("应用无障碍逃逸锁定失败", exc_info=True)
            # 联动声音锁定(未勾声音的锁屏 → 揭除,覆盖"教师改设置后重新锁屏")
            if isinstance(result, dict) and result.get("ok"):
                _apply_lock_sound_linkage(payload)
            # 联动键鼠锁定
            lock_input = payload.get("lock_input", False)
            if lock_input and result.get("ok"):
                lock_kb = bool(payload.get("lock_keyboard", True))
                lock_ms = bool(payload.get("lock_mouse", True))
                il_res = self._input_lock.lock(keyboard=lock_kb, mouse=lock_ms)
                result["input_locked"] = il_res.get("ok", False)
            return result

        if action == "unlock_screen":
            if self._unlock_token:
                provided = payload.get("unlock_token", "")
                if not isinstance(provided, str) or provided.strip() != self._unlock_token:
                    return {"ok": False, "error": "invalid unlock token"}
            def cleanup():
                # 解锁时无条件释放键鼠
                self._input_lock.unlock()
                # 解锁时无条件揭除声音锁定(与释放键鼠同款)
                _apply_lock_sound_linkage({})
                # 解除无障碍逃逸锁定
                try:
                    from ..secure_lockdown import release_lockdown
                    release_lockdown("lock")
                except Exception:
                    logging.getLogger(__name__).warning("解除无障碍逃逸锁定失败", exc_info=True)
            return self._controller.unlock(cleanup=cleanup)

        if action == "lock_input":
            lock_kb = bool(payload.get("lock_keyboard", True))
            lock_ms = bool(payload.get("lock_mouse", True))
            return self._input_lock.lock(keyboard=lock_kb, mouse=lock_ms)

        if action == "unlock_input":
            return self._input_lock.unlock()

        if action == "lock_desktop":
            return self._desktop_lock.lock()

        if action == "unlock_desktop":
            return self._desktop_lock.unlock()

        if action == "block_hotkeys":
            return self._hotkey_block.lock()

        if action == "unblock_hotkeys":
            return self._hotkey_block.unlock()

        if action == "apply_app_policy":
            if not self._process_policy_enabled:
                return {"ok": False, "error": "classroom process policy is disabled by config"}
            policy = payload.get("policy", self._app_policy)
            if not isinstance(policy, dict):
                return {"ok": False, "error": "policy must be object"}

            items = policy.get("items", [])
            if not isinstance(items, list):
                return {"ok": False, "error": "policy.items must be list"}
            if len(items) > self._policy_max_items:
                return {"ok": False, "error": f"policy items exceed max_items={self._policy_max_items}"}

            # 同步更新本地策略存储（原子写盘），保持与 handle_sync 一致
            ver = str(policy.get("policy_version") or policy.get("version") or "").strip()
            self._app_policy = save_policy({
                "policy_version": ver,
                "version": ver,
                "items": items,
                "keywords": list(policy.get("keywords", []) or []),
                "blacklist_enabled": bool(policy.get("blacklist_enabled", True)),
                "whitelist_enabled": bool(policy.get("whitelist_enabled", False)),
            })

            dry_run = bool(payload.get("dry_run", False))
            self._log.info(
                "apply_app_policy: version=%s items=%d dry_run=%s",
                self._app_policy["version"], len(items), dry_run,
            )
            result = apply_app_policy(
                policy,
                dry_run=dry_run,
                execution_timeout_sec=self._policy_execution_timeout_sec,
                start_verify_wait_sec=self._policy_start_verify_wait_sec,
            )
            summary = result.get("summary", {})
            self._log.info(
                "apply_app_policy result: ok=%s total=%s success=%s failed=%s",
                result.get("ok"), summary.get("total"), summary.get("success"), summary.get("failed"),
            )
            for item in result.get("items", []):
                self._log.info(
                    "  %s [%s] -> %s: %s",
                    item.get("process_name"), item.get("policy_type"),
                    item.get("action"), item.get("message"),
                )

            # 如果随命令附带了守护模式设置，更新守护（同时尊重黑白名单启停开关）
            guardian_enabled = payload.get("guardian_enabled")
            if guardian_enabled is not None:
                self._update_guardian(self._app_policy, bool(guardian_enabled), payload.get("guardian_interval_sec"))

            return result

        if action == "set_guardian_mode":
            if not self._process_policy_enabled:
                return {"ok": False, "error": "classroom process policy is disabled by config"}
            enabled = bool(payload.get("enabled", False))
            interval = payload.get("interval_sec")
            self._update_guardian(self._app_policy, enabled, interval)
            return {"ok": True, "guardian_active": self._guardian.is_active}

        if action == "list_processes":
            try:
                timeout = max(1.0, float(payload.get("timeout_sec", 10)))
                processes = list_processes_detailed(timeout_sec=timeout)
                return {"ok": True, "processes": processes}
            except Exception as e:
                self._log.exception("list_processes failed")
                return {"ok": False, "error": str(e)[:200]}

        if action == "kill_process":
            pid = payload.get("pid")
            process_name = str(payload.get("process_name", "") or "").strip()
            timeout = max(1.0, float(payload.get("timeout_sec", 5)))
            if pid is not None:
                try:
                    result = kill_process_by_pid(int(pid), timeout_sec=timeout)
                except Exception as e:
                    return {"ok": False, "message": str(e)[:200]}
                return result
            if process_name:
                result = _kill_process(process_name, timeout)
                return result
            return {"ok": False, "error": "pid or process_name required"}

        if action == "control_window":
            pid = payload.get("pid")
            window_action = str(payload.get("window_action", "")).strip()
            if not pid or not window_action:
                return {"ok": False, "error": "pid and window_action required"}
            try:
                return control_window_by_pid(int(pid), window_action)
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        if action == "protect_processes":
            processes = payload.get("processes", [])
            if not isinstance(processes, list) or not processes:
                return {"ok": False, "error": "processes list required"}
            self._protector.update(processes)
            self._protector.start()
            self._log.info("protect_processes: %s", self._protector.protected_names)
            return {"ok": True, "protected": self._protector.protected_names}

        if action == "unprotect_processes":
            self._protector.clear()
            self._protector.stop()
            self._log.info("unprotect_processes: all cleared")
            return {"ok": True, "message": "all protections cleared"}

        return {"ok": False, "error": f"Unknown action: {action}"}

    def get_applied_version(self) -> str:
        """返回当前已生效的应用管控 policy_version，供 heartbeat_ack 差异自愈比对。"""
        return str(
            self._app_policy.get("policy_version")
            or self._app_policy.get("version")
            or ""
        ).strip()

    @staticmethod
    def _has_active_blacklist_rules(policy: dict) -> bool:
        """当前策略是否启用了黑名单且存在可由 WMI 启动拦截覆盖的黑名单规则。"""
        if not isinstance(policy, dict) or not bool(policy.get("blacklist_enabled", True)):
            return False
        for it in policy.get("items") or []:
            if not isinstance(it, dict) or not it.get("enabled", True):
                continue
            if str(it.get("policy_type", "") or "").strip().lower() != "blacklist":
                continue
            mtype = str(it.get("match_type", "name") or "name").strip().lower()
            mval = str(it.get("match_value") or it.get("process_name") or "").strip()
            if mval and mtype in ("name", "path", "publisher", "sha256"):
                return True
        return False

    def _trigger_immediate_enforcement(self, policy: dict) -> None:
        """策略变更后立即唤醒守护执行一轮检测，并后台执行白名单 auto_start（<1s 生效）。"""
        try:
            self._guardian.trigger_now()
        except Exception:
            pass

        has_autostart = any(
            isinstance(it, dict)
            and it.get("enabled", True)
            and str(it.get("policy_type", "") or "").strip().lower() == "whitelist"
            and bool(it.get("auto_start", False))
            and str(it.get("start_command", "") or "").strip()
            for it in (policy.get("items") or [])
        )
        if not has_autostart:
            return

        def _run_autostart() -> None:
            try:
                ensure_whitelist_autostart(
                    policy,
                    execution_timeout_sec=self._policy_execution_timeout_sec,
                    start_verify_wait_sec=self._policy_start_verify_wait_sec,
                )
            except Exception:
                self._log.warning("immediate whitelist auto_start failed (non-fatal)", exc_info=True)

        threading.Thread(
            target=_run_autostart,
            name="app-policy-autostart",
            daemon=True,
        ).start()

    def handle_sync(self, action: str, data: dict) -> dict:
        payload = data if isinstance(data, dict) else {}
        if action != "push":
            return {"ok": False, "error": f"sync not supported: {action}"}

        app_policy = payload.get("app_policy")
        if app_policy is None:
            return {"ok": True, "message": "no app_policy in payload"}
        if not isinstance(app_policy, dict):
            return {"ok": False, "error": "app_policy must be object"}

        items = app_policy.get("items", [])
        if not isinstance(items, list):
            return {"ok": False, "error": "app_policy.items must be list"}
        if len(items) > self._policy_max_items:
            return {"ok": False, "error": f"app_policy items exceed max_items={self._policy_max_items}"}

        incoming_version = str(app_policy.get("policy_version") or app_policy.get("version") or "").strip()
        current_version = self.get_applied_version()
        guardian_enabled = payload.get("guardian_enabled")
        guardian_interval = payload.get("guardian_interval_sec")

        # 声明式版本收敛：版本未变时跳过写盘与强制执行，但仍应用 guardian_enabled / guardian_interval_sec 变化
        if incoming_version and incoming_version == current_version:
            if not self._process_policy_enabled:
                self._update_guardian(self._app_policy, False, guardian_interval)
            elif guardian_enabled is not None:
                self._update_guardian(self._app_policy, bool(guardian_enabled), guardian_interval)
            elif guardian_interval is not None:
                self._guardian.update_policy(self._app_policy, interval_sec=float(guardian_interval))
            return {"ok": True, "message": "app policy unchanged", "policy_version": incoming_version}

        # 版本变化（或无版本）：原子写盘 + 更新内存（save_policy 已归一化结构）
        self._app_policy = save_policy({
            "policy_version": incoming_version,
            "version": incoming_version,
            "items": items,
            "keywords": list(app_policy.get("keywords", []) or []),
            "blacklist_enabled": bool(app_policy.get("blacklist_enabled", True)),
            "whitelist_enabled": bool(app_policy.get("whitelist_enabled", False)),
        })

        bl_on = bool(self._app_policy.get("blacklist_enabled", True))
        wl_on = bool(self._app_policy.get("whitelist_enabled", False))
        if not self._process_policy_enabled:
            self._update_guardian(self._app_policy, False, guardian_interval)
        elif guardian_enabled is not None:
            should_guard = bool(guardian_enabled) and (bl_on or wl_on)
            self._update_guardian(self._app_policy, should_guard, guardian_interval)
            if should_guard:
                self._trigger_immediate_enforcement(dict(self._app_policy))
        else:
            # 未显式传 guardian_enabled（老服务端/兼容路径）：若黑白名单均已关闭则立即停止守护
            if not (bl_on or wl_on):
                self._update_guardian(self._app_policy, False, guardian_interval)
            elif guardian_interval is not None:
                self._guardian.update_policy(self._app_policy, interval_sec=float(guardian_interval))
            else:
                self._guardian.update_policy(self._app_policy)

        return {"ok": True, "message": "app policy synced", "policy_version": self._app_policy["version"]}

    def _update_guardian(self, policy: dict, enabled: bool, interval_sec=None) -> None:
        """启动或停止守护模式（含 WMI 启动即拦截 watcher；仅在黑名单启用且有规则时运行 watcher）。"""
        bl_on = bool(policy.get("blacklist_enabled", True)) if isinstance(policy, dict) else False
        wl_on = bool(policy.get("whitelist_enabled", False)) if isinstance(policy, dict) else False
        should_guard = bool(enabled) and (bl_on or wl_on)

        if should_guard:
            iv = float(interval_sec) if interval_sec is not None else self._guardian_default_interval
            self._guardian.update_policy(policy, interval_sec=iv)
            self._guardian.start()
            # WMI watcher 仅在 blacklist_enabled 且存在可拦截黑名单规则时运行，否则立即停止
            try:
                if self._has_active_blacklist_rules(policy):
                    if self._start_watcher.available and not self._start_watcher.is_active:
                        self._start_watcher.start()
                else:
                    self._start_watcher.stop()
            except Exception:
                self._log.warning("start watcher update failed (non-fatal); polling guardian covers", exc_info=True)
            self._log.info("guardian mode enabled (interval=%.1fs, watcher=%s)",
                           iv, "on" if self._start_watcher.is_active else "off")
        else:
            iv = float(interval_sec) if interval_sec is not None else None
            self._guardian.update_policy(policy, interval_sec=iv)
            self._guardian.stop()
            try:
                self._start_watcher.stop()
            except Exception:
                pass
            self._log.info("guardian mode disabled")

    def get_status(self) -> dict:
        status = self._controller.get_status()
        status["process_policy_enabled"] = self._process_policy_enabled
        status["process_policy_version"] = str(self._app_policy.get("version", "") or "")
        status["process_policy_items"] = len(self._app_policy.get("items", []))
        status["guardian_active"] = self._guardian.is_active
        status["guardian_interval_sec"] = self._guardian.interval_sec
        status["guardian_last_enforcement_at"] = self._guardian.last_enforcement_at
        status["protector_active"] = self._protector.is_active
        status["protected_processes"] = self._protector.protected_names
        status["interaction_enabled"] = self._interaction_enabled
        with self._interaction_lock:
            status["interaction_active"] = bool(isinstance(self._active_interaction, dict))
            status["interaction_session_id"] = int(self._active_interaction.get("session_id", 0) or 0) if isinstance(self._active_interaction, dict) else 0
            status["interaction_type"] = str(self._active_interaction.get("type", "") or "") if isinstance(self._active_interaction, dict) else ""
        status["desktop_lock_active"] = self._desktop_lock.get_status().get("active", False)
        status["hotkey_block_active"] = self._hotkey_block.get_status().get("active", False)
        return status

    def get_config(self, tables: List[str] = None) -> dict:
        _ = tables
        return {
            "module": self.module_name,
            "app_policy": self._app_policy,
            "process_policy_enabled": self._process_policy_enabled,
            "max_items": self._policy_max_items,
            "guardian_active": self._guardian.is_active,
            "guardian_interval_sec": self._guardian.interval_sec,
        }

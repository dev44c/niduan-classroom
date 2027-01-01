"""Credential-free IPC broker for the native WebView2 Interaction Popup UI.

Bridges privileged `InteractionPopupController` callbacks (submit_fn, asset URLs)
to `classroom_ui_host.exe --surface interaction` over the bounded v1 Named Pipe
protocol (`ui_process_protocol`). Never leaks URLs, tokens, or callables to the UI.
"""
from __future__ import annotations

import base64
from datetime import datetime
import hashlib
import hmac
import io
import logging
import queue
import re
import ssl
import threading
import time
import urllib.request
import uuid

from .branding import brand_window_title
from .ui_process_protocol import CHUNK_SIZE, MAX_PENDING, message, reply_messages

logger = logging.getLogger("client.interaction_ui_broker")

MAX_CONCURRENT_DOWNLOADS = 12
TRANSFER_TTL_SEC = 60.0
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_CACHED_AVATAR_MAP = 256
_WORKER_THREADS = 10

_SSL_CTX = ssl._create_unverified_context()
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
_URL_RE = re.compile(r"(?:https?|wss?)://[^\s'\"<>]+", re.IGNORECASE)
_SECRET_RE = re.compile(
    r"(?:bearer\s+\S+|(?:token|secret|password|auth)\s*[=:]\s*\S+)",
    re.IGNORECASE,
)

_READONLY_TYPES = frozenset({"poll_results", "quick_quiz_results"})
_WINDOW_TITLES = {
    "rollcall": "课堂点名",
    "quick_answer": "课堂抢答",
    "poll": "课堂投票",
    "poll_results": "投票结果",
    "random_pick": "随机选人",
    "quick_quiz": "随堂小测",
    "quick_quiz_results": "小测解析",
    "checkin": "课堂签到",
    "checkout": "课堂签退",
}


def _parse_iso_datetime(value: str) -> datetime | None:
    s = str(value or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


def _remaining_ms(exp_dt: datetime | None) -> int | None:
    if exp_dt is None:
        return None
    try:
        now_dt = datetime.now(tz=exp_dt.tzinfo) if exp_dt.tzinfo else datetime.now()
        return int((exp_dt - now_dt).total_seconds() * 1000)
    except Exception:
        return None


def _scrub_error(raw: Exception | str | None, default: str = "提交失败") -> str:
    text = str(raw or "").strip()
    if not text:
        return default
    text = _URL_RE.sub("[redacted]", text)
    text = _SECRET_RE.sub("[redacted]", text)
    if len(text) > 200:
        text = text[:200] + "…"
    return text


def _friendly_checkin_error(error) -> str:
    try:
        from .interaction_popup import _checkin_error_message
        return _scrub_error(_checkin_error_message(error), default="服务器暂时无法确认签到，请稍后重试或联系教师")
    except Exception:
        return _scrub_error(error, default="服务器暂时无法确认签到，请稍后重试或联系教师")


def _default_fetch_url_bytes(url: str, timeout: float = 6.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "classroom-client/interaction-ui"})
    ctx = _SSL_CTX if url.lower().startswith("https://") else None
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        data = resp.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("image_too_large")
    return data


def default_bounds_for_session(session_type: str, payload: dict) -> tuple[int, int]:
    stype = str(session_type or "")
    if stype == "rollcall":
        return (440, 340)
    if stype == "quick_answer":
        return (480, 380)
    if stype == "poll":
        count = len(payload.get("options") or [])
        return (520, max(360, min(640, 300 + count * 56)))
    if stype == "poll_results":
        count = len(payload.get("options") or [])
        return (560, max(380, min(680, 320 + count * 68)))
    if stype == "random_pick":
        return (580, 520)
    if stype == "number_bomb":
        return (620, 560)
    if stype == "quick_quiz":
        return (660, 620)
    if stype == "quick_quiz_results":
        return (660, 660)
    if stype == "checkin":
        mode = str(payload.get("checkin_mode") or ("password" if payload.get("require_password", True) else "none")).strip().lower()
        if mode == "gesture":
            return (460, 580)
        if mode == "passcode":
            return (440, 440)
        if mode == "none":
            return (440, 360)
        return (440, 430)
    if stype == "checkout":
        mode = str(payload.get("checkout_mode") or "button").strip().lower()
        if mode == "gesture":
            return (460, 560)
        if mode in ("password", "passcode"):
            return (440, 420)
        return (440, 340)
    return (500, 420)


class InteractionResourceStore:
    """Bounded in-memory download store for avatar (`asset:`) and quiz (`quizimg:`) images."""

    def __init__(self, *, clock=time.monotonic, fetch_bytes_fn=None):
        self.clock = clock
        self._fetch_bytes = fetch_bytes_fn or _default_fetch_url_bytes
        self._lock = threading.RLock()
        self._resources: dict[str, tuple[str, str, str]] = {}  # rid -> (kind, base, raw_fid)
        self._avatar_order: list[str] = []
        self._transfers: dict[str, dict] = {}
        self._closed = False

    def register_avatar(self, raw_fid: str, asset_base: str) -> str:
        fid = str(raw_fid or "").strip()
        base = str(asset_base or "").strip().rstrip("/")
        if not fid or not base:
            return ""
        if _SAFE_ID_RE.fullmatch(fid) and ".." not in fid:
            rid = f"asset:{fid}"
        else:
            digest = hashlib.sha256(fid.encode("utf-8")).hexdigest()[:24]
            rid = f"asset:h_{digest}"
        with self._lock:
            self._resources[rid] = ("avatar", base, fid)
            if rid not in self._avatar_order:
                self._avatar_order.append(rid)
                while len(self._avatar_order) > MAX_CACHED_AVATAR_MAP:
                    old = self._avatar_order.pop(0)
                    self._resources.pop(old, None)
        return rid

    def register_quiz_image(self, generation: int, index: int, raw_fid: str, asset_base: str) -> str:
        fid = str(raw_fid or "").strip()
        base = str(asset_base or "").strip().rstrip("/")
        if not fid or not base:
            return ""
        rid = f"quizimg:{int(generation)}_{int(index)}"
        with self._lock:
            self._resources[rid] = ("quizimg", base, fid)
        return rid

    def clear_quiz_images(self) -> None:
        with self._lock:
            for rid in [k for k in self._resources if k.startswith("quizimg:")]:
                self._resources.pop(rid, None)
            quiz_tids = [tid for tid, tx in self._transfers.items() if tx.get("kind") == "quizimg"]
        for tid in quiz_tids:
            self.cancel(tid)

    def begin_download(self, resource_id: str) -> dict:
        if not isinstance(resource_id, str):
            return {"ok": False, "error": "invalid_resource_id"}
        rid = resource_id.strip()
        self.expire()
        with self._lock:
            if self._closed:
                return {"ok": False, "error": "store_closed"}
            entry = self._resources.get(rid)
            if entry is None:
                return {"ok": False, "error": "unknown_resource"}
            if len(self._transfers) >= MAX_CONCURRENT_DOWNLOADS:
                return {"ok": False, "error": "too_many_downloads"}
            kind, base, raw_fid = entry
            tid = uuid.uuid4().hex
            self._transfers[tid] = {
                "kind": kind,
                "stream": None,
                "offset": 0,
                "size": 0,
                "touched": self.clock(),
                "lock": threading.Lock(),
            }

        if kind == "avatar":
            url = f"{base}/api/points-shop/assets/{raw_fid}"
        else:
            url = f"{base}/api/exam/assets/{raw_fid}"

        try:
            data = self._fetch_bytes(url)
            if not isinstance(data, (bytes, bytearray)) or not data:
                self.cancel(tid)
                return {"ok": False, "error": "empty_resource"}
            if len(data) > MAX_IMAGE_BYTES:
                self.cancel(tid)
                return {"ok": False, "error": "image_too_large"}
            raw = bytes(data)
            with self._lock:
                tx = self._transfers.get(tid)
                if self._closed or tx is None:
                    return {"ok": False, "error": "transfer_cancelled"}
                tx["stream"] = io.BytesIO(raw)
                tx["size"] = len(raw)
                tx["touched"] = self.clock()
            return {"ok": True, "transfer_id": tid, "size": len(raw)}
        except Exception as exc:
            self.cancel(tid)
            logger.debug("interaction_res_fetch_failed rid=%s err=%s", rid, type(exc).__name__)
            return {"ok": False, "error": "resource_fetch_failed"}

    def read_download(self, transfer_id: str, offset: int) -> dict:
        with self._lock:
            tx = self._transfers.get(transfer_id)
        if tx is None:
            return {"ok": False, "error": "unknown_transfer"}
        with tx["lock"]:
            if tx["stream"] is None or type(offset) is not int or offset != tx["offset"]:
                return {"ok": False, "error": "invalid_offset"}
            chunk = tx["stream"].read(CHUNK_SIZE)
            tx["offset"] += len(chunk)
            tx["touched"] = self.clock()
            done = tx["offset"] >= tx["size"] or not chunk
        if done:
            self.cancel(transfer_id)
        return {
            "ok": True,
            "data": base64.b64encode(chunk).decode("ascii"),
            "eof": done,
        }

    def cancel(self, transfer_id: str) -> dict:
        with self._lock:
            tx = self._transfers.pop(transfer_id, None)
        if tx is not None:
            with tx["lock"]:
                if tx["stream"] is not None:
                    try:
                        tx["stream"].close()
                    except Exception:
                        pass
                    tx["stream"] = None
        return {"ok": True}

    def expire(self) -> None:
        now = self.clock()
        with self._lock:
            expired = [tid for tid, tx in self._transfers.items() if now - tx["touched"] >= TRANSFER_TTL_SEC]
        for tid in expired:
            self.cancel(tid)

    def cancel_all(self) -> None:
        with self._lock:
            ids = list(self._transfers)
        for tid in ids:
            self.cancel(tid)

    def reopen(self) -> None:
        with self._lock:
            self._closed = False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            ids = list(self._transfers)
        for tid in ids:
            self.cancel(tid)


class InteractionUiBroker:
    """Privileged backend broker for the Interaction Popup native WebView2 UI."""

    def __init__(
        self,
        *,
        controller=None,
        auto_close_sec: float = 0.0,
        topmost: bool = True,
        unlock_token: str = "",
        on_force_focus=None,
        clock=time.monotonic,
        fetch_bytes_fn=None,
    ):
        self.controller = controller
        self.auto_close_sec = max(0.0, float(auto_close_sec or 0.0))
        self.topmost = bool(topmost)
        self.unlock_token = str(unlock_token or "").strip()
        self._on_force_focus = on_force_focus
        self.clock = clock
        self._fetch_bytes_fn = fetch_bytes_fn
        self.resources = InteractionResourceStore(clock=clock, fetch_bytes_fn=fetch_bytes_fn)
        self.connection: _Connection | None = None

        self._lock = threading.RLock()
        self._generation = 0
        self._active: dict = {}
        self._current_public: dict | None = None
        self._pending_pick_reveals: dict[str, tuple[float, int]] = {}
        self._window_should_show = False
        self._force_timer: threading.Timer | None = None

    def _sync_controller_state(self, *, session_id: int | None = None, session_type: str | None = None,
                               origin: str | None = None, responded: bool | None = None,
                               submitting: bool | None = None, ended: bool | None = None) -> None:
        ctrl = self.controller
        if ctrl is None:
            return
        lock = getattr(ctrl, "_lock", None)
        state = getattr(ctrl, "_state", None)
        if lock is None or state is None:
            return
        with lock:
            if session_id is not None:
                state.session_id = session_id
            if session_type is not None:
                state.session_type = session_type
            if origin is not None:
                state.origin = origin
            if responded is not None:
                state.responded = responded
            if submitting is not None:
                state.submitting = submitting
            if ended is not None:
                state.ended = ended

    def _is_expired_locked(self) -> bool:
        exp_dt = self._active.get("expires_dt")
        if exp_dt is None:
            return False
        rem = _remaining_ms(exp_dt)
        return rem is not None and rem <= 0

    def _is_close_allowed_locked(self) -> bool:
        if not self._active:
            return True
        if self._active.get("submitting"):
            return False
        stype = str(self._active.get("session_type") or "")
        if stype in _READONLY_TYPES:
            return True
        if stype == "number_bomb":
            return bool(self._active.get("ended") or self._active.get("force_released"))
        if self._active.get("responded") or self._active.get("ended") or self._active.get("force_released"):
            return True
        if self._is_expired_locked():
            self._active["ended"] = True
            self._sync_controller_state(ended=True, submitting=False)
            return True
        return False

    def _stop_force_timer_locked(self) -> None:
        t = self._force_timer
        self._force_timer = None
        if t is not None:
            try:
                t.cancel()
            except Exception:
                pass

    def _schedule_force_topmost_locked(self, gen: int, interval_sec: int) -> None:
        self._stop_force_timer_locked()
        interval = max(1, min(30, int(interval_sec or 3)))

        def _tick():
            cb = None
            with self._lock:
                cur = self._active
                if (
                    not cur
                    or cur.get("generation") != gen
                    or not cur.get("force_fullscreen")
                    or cur.get("responded")
                    or cur.get("ended")
                    or not self._window_should_show
                ):
                    self._force_timer = None
                    return
                c = self.connection
                if c is not None and not c.closed.is_set():
                    cb = self._on_force_focus
                    c.enqueue([
                        message(c.generation, "event", 0, "set_topmost", {"value": True}),
                        message(c.generation, "event", 0, "set_fullscreen", {"value": True}),
                        message(c.generation, "event", 0, "show", {}),
                        message(c.generation, "event", 0, "focus", {}),
                    ])
                self._schedule_force_topmost_locked(gen, interval)
            if callable(cb):
                try:
                    cb()
                except Exception:
                    pass

        t = threading.Timer(float(interval), _tick)
        t.daemon = True
        self._force_timer = t
        t.start()

    def _sanitize_number_bomb_fields(self, payload: dict, *, asset_base: str = "", fallback_my_id: str = "") -> dict:
        min_val = int(payload.get("min_val", 1) or 1)
        max_val = int(payload.get("max_val", 100) or 100)
        current_low = int(payload.get("current_low", min_val))
        current_high = int(payload.get("current_high", max_val))
        choices_count = int(payload.get("choices_count", 6) or 6)
        round_no = int(payload.get("round_no", 1) or 1)
        turn_no = int(payload.get("turn_no", 1) or 1)
        turn_order = [str(x) for x in (payload.get("turn_order") or []) if str(x)]
        current_did = str(payload.get("current_device_id", "") or "").strip()
        my_did = str(payload.get("my_device_id", "") or fallback_my_id or "").strip()
        exploded = bool(payload.get("exploded", False))
        status_str = str(payload.get("status", "closed" if exploded else "active") or "").strip().lower()
        is_ended = exploded or status_str == "closed" or bool(payload.get("ended", False))
        is_my_turn = bool(
            not is_ended
            and ((my_did and current_did and my_did == current_did) or (not my_did and bool(payload.get("is_my_turn", False))))
        )

        base = str(asset_base or payload.get("asset_base", "") or "").strip()
        players_out: list[dict] = []
        avatar_by_id: dict[str, str] = {}
        for p in (payload.get("players") or []):
            if not isinstance(p, dict):
                continue
            pid = str(p.get("id", "") or "").strip()
            pname = str(p.get("name", pid or "?") or "?")
            raw_av = str(p.get("avatar_file_id", "") or "").strip()
            av_rid = str(p.get("avatar_resource_id", "") or "").strip()
            if not av_rid and raw_av:
                av_rid = self.resources.register_avatar(raw_av, base)
            avatar_by_id[pid] = av_rid
            players_out.append({
                "id": pid,
                "name": pname,
                "avatar_resource_id": av_rid,
                "picked_in_round": bool(p.get("picked_in_round", False)),
            })

        cur_av_rid = avatar_by_id.get(current_did, "")
        if not cur_av_rid and payload.get("current_avatar_file_id"):
            cur_av_rid = self.resources.register_avatar(str(payload.get("current_avatar_file_id") or ""), base)

        turn_expires_at = "" if is_ended else str(payload.get("turn_expires_at", "") or "").strip()
        raw_rem = payload.get("turn_remaining_ms")
        if is_ended:
            turn_rem_ms = 0
        elif isinstance(raw_rem, (int, float)) and not isinstance(raw_rem, bool):
            turn_rem_ms = max(0, int(raw_rem))
        elif turn_expires_at:
            turn_rem_ms = _remaining_ms(_parse_iso_datetime(turn_expires_at))
        else:
            turn_rem_ms = None

        moves_out: list[dict] = []
        for mv in (payload.get("moves") or [])[-50:]:
            if isinstance(mv, dict):
                moves_out.append({
                    "turn_no": int(mv.get("turn_no") or 0),
                    "round_no": int(mv.get("round_no") or 1),
                    "device_id": str(mv.get("device_id") or ""),
                    "name": str(mv.get("name") or ""),
                    "number": int(mv.get("number") or 0),
                    "result": str(mv.get("result") or "safe"),
                    "low_before": int(mv.get("low_before", min_val)),
                    "high_before": int(mv.get("high_before", max_val)),
                    "low_after": int(mv.get("low_after", current_low)),
                    "high_after": int(mv.get("high_after", current_high)),
                    "auto": bool(mv.get("auto", False)),
                    "auto_reason": str(mv.get("auto_reason") or ""),
                    "created_at": str(mv.get("created_at") or ""),
                })

        last_move = payload.get("last_move") if isinstance(payload.get("last_move"), dict) else (moves_out[-1] if moves_out else None)
        choices = [] if is_ended else [int(x) for x in (payload.get("current_choices") or []) if isinstance(x, (int, float)) and not isinstance(x, bool)]

        return {
            "title": str(payload.get("title", "") or "").strip(),
            "status": "closed" if is_ended else "active",
            "ended": is_ended,
            "allow_close": is_ended,
            "min_val": min_val,
            "max_val": max_val,
            "current_low": current_low,
            "current_high": current_high,
            "choices_count": choices_count,
            "round_no": round_no,
            "turn_no": turn_no,
            "turn_order": turn_order,
            "current_device_id": current_did,
            "current_name": str(payload.get("current_name") or current_did),
            "current_avatar_resource_id": cur_av_rid,
            "my_device_id": my_did,
            "is_my_turn": is_my_turn,
            "current_choices": choices,
            "turn_timeout_sec": int(payload.get("turn_timeout_sec", 12) or 12),
            "turn_expires_at": turn_expires_at,
            "turn_remaining_ms": turn_rem_ms,
            "current_player_offline": False if is_ended else bool(payload.get("current_player_offline", False)),
            "players": players_out,
            "moves": moves_out,
            "last_move": last_move,
            "danger_level": str(payload.get("danger_level") or "normal"),
            "is_final_trap": bool(payload.get("is_final_trap", current_low == current_high)),
            "enable_effects": bool(payload.get("enable_effects", True)),
            "exploded": exploded,
            "exploded_device_id": str(payload.get("exploded_device_id") or ""),
            "exploded_name": str(payload.get("exploded_name") or ""),
            "exploded_number": payload.get("exploded_number") if is_ended else None,
            "bomb": payload.get("bomb") if is_ended else None,
        }

    def _sanitize_session(self, payload: dict, generation: int) -> tuple[dict, dict]:
        stype = str(payload.get("session_type", "") or "").strip()
        sid = int(payload.get("session_id") or 0)
        origin = str(payload.get("origin", "") or "")
        title = str(payload.get("title", "") or "").strip()
        question = str(payload.get("question", "") or "").strip()
        expires_at = str(payload.get("expires_at", "") or "").strip()
        exp_dt = _parse_iso_datetime(expires_at)
        rem_ms = _remaining_ms(exp_dt)
        expired = rem_ms is not None and rem_ms <= 0

        self.resources.clear_quiz_images()

        ended = (stype in _READONLY_TYPES) or (expired and stype not in ("random_pick", "number_bomb"))
        public: dict = {
            "generation": generation,
            "session_id": sid,
            "session_type": stype,
            "title": title,
            "question": question,
            "expires_at": expires_at,
            "remaining_ms": rem_ms,
            "auto_close_sec": self.auto_close_sec,
            "ended": ended,
            "responded": False,
        }
        internal: dict = {
            "generation": generation,
            "session_id": sid,
            "session_type": stype,
            "origin": origin,
            "submit_fn": payload.get("submit_fn"),
            "expires_at": expires_at,
            "expires_dt": exp_dt,
            "responded": False,
            "submitting": False,
            "ended": ended,
            "expire_close_scheduled": False,
            "options": [],
            "question_type": "single",
            "require_password": True,
            "draw_no": 0,
            "draw_id": "",
            "sync_reveal": False,
            "picked_count": 0,
            "revealed_count": 0,
        }

        if stype == "poll":
            opts = [str(x or "").strip() for x in (payload.get("options") or [])]
            public["options"] = opts
            internal["options"] = opts
        elif stype == "poll_results":
            opts = [str(x or "").strip() for x in (payload.get("options") or [])]
            counts = [int(x or 0) for x in (payload.get("poll_counts") or [])]
            public["options"] = opts
            public["poll_counts"] = counts
            public["response_count"] = int(payload.get("response_count", 0) or 0)
            public["target_count"] = int(payload.get("target_count", 0) or 0)
            public["closed_at"] = str(payload.get("closed_at", "") or "").strip()
            public["status"] = str(payload.get("status", "") or "").strip()
            internal["options"] = opts
        elif stype == "random_pick":
            asset_base = str(payload.get("asset_base", "") or "").strip()

            def _norm_people(raw_list):
                out = []
                for item in (raw_list or []):
                    if isinstance(item, dict):
                        pid = str(item.get("id", "") or "")
                        name = str(item.get("name", pid or "?") or "?")
                        raw_av = str(item.get("avatar_file_id", "") or "")
                    else:
                        pid = ""
                        name = str(item or "?")
                        raw_av = ""
                    av_rid = self.resources.register_avatar(raw_av, asset_base) if raw_av else ""
                    out.append({"id": pid, "name": name, "avatar_resource_id": av_rid})
                return out

            cands = _norm_people(payload.get("candidates"))
            picked = _norm_people(payload.get("picked"))
            if not cands:
                cands = [{"id": "", "name": "--", "avatar_resource_id": ""}]
            if not picked:
                picked = [cands[0]]

            draw_id = str(payload.get("draw_id", "") or "")
            draw_no = int(payload.get("draw_no", 0) or 0)
            skip_anim = bool(payload.get("skip_animation", False))
            sync_reveal = bool(payload.get("sync_reveal", False))
            initial_revealed = 0
            if draw_id:
                early = self._pending_pick_reveals.pop(draw_id, None)
                if early and early[0] > self.clock():
                    initial_revealed = min(len(picked), max(0, int(early[1])))

            is_done = skip_anim or (initial_revealed >= len(picked) > 0)
            ended = is_done
            public["ended"] = ended
            internal["ended"] = ended
            internal["draw_no"] = draw_no
            internal["draw_id"] = draw_id
            internal["sync_reveal"] = sync_reveal
            internal["picked_count"] = len(picked)
            internal["revealed_count"] = len(picked) if skip_anim else initial_revealed

            public.update({
                "candidates": cands,
                "picked": picked,
                "i_am_picked": bool(payload.get("i_am_picked", False)),
                "draw_no": draw_no,
                "draw_id": draw_id,
                "sync_reveal": sync_reveal,
                "skip_animation": skip_anim,
                "initial_revealed_count": initial_revealed,
            })
        elif stype == "number_bomb":
            asset_base = str(payload.get("asset_base", "") or "").strip()
            nb_fields = self._sanitize_number_bomb_fields(payload, asset_base=asset_base)
            ended = bool(nb_fields["ended"])
            internal["ended"] = ended
            internal["turn_no"] = nb_fields["turn_no"]
            internal["submitted_turn_no"] = -1
            internal["current_choices"] = list(nb_fields["current_choices"])
            internal["is_my_turn"] = bool(nb_fields["is_my_turn"])
            internal["asset_base"] = asset_base
            internal["my_device_id"] = nb_fields["my_device_id"]
            public.update(nb_fields)
        elif stype in ("quick_quiz", "quick_quiz_results"):
            qtype = str(payload.get("question_type", "single") or "single").strip()
            if qtype not in ("single", "multiple", "judge"):
                qtype = "single"
            asset_base = ""
            asset_base_fn = payload.get("asset_base_fn")
            if callable(asset_base_fn):
                try:
                    asset_base = str(asset_base_fn() or "").strip()
                except Exception:
                    asset_base = ""
            elif payload.get("asset_base"):
                asset_base = str(payload.get("asset_base") or "").strip()

            img_idx = 0
            stem_images: list[str] = []
            for fid in (payload.get("stem_images") or [])[:6]:
                rid = self.resources.register_quiz_image(generation, img_idx, str(fid or ""), asset_base)
                img_idx += 1
                if rid:
                    stem_images.append(rid)

            sanitized_opts: list[dict] = []
            for opt in (payload.get("quiz_options") or []):
                if isinstance(opt, dict):
                    opt_text = str(opt.get("text", "") or "").strip()
                    opt_imgs: list[str] = []
                    for fid in (opt.get("images") or [])[:4]:
                        rid = self.resources.register_quiz_image(generation, img_idx, str(fid or ""), asset_base)
                        img_idx += 1
                        if rid:
                            opt_imgs.append(rid)
                    entry: dict = {"text": opt_text, "images": opt_imgs}
                    raw_content = opt.get("content")
                    if isinstance(raw_content, list):
                        segs = []
                        for seg in raw_content:
                            if not isinstance(seg, dict):
                                continue
                            st = seg.get("t")
                            sv = str(seg.get("v") or "")
                            if st == "text" and sv:
                                segs.append({"t": "text", "v": sv})
                            elif st == "img" and sv:
                                rid = self.resources.register_quiz_image(generation, img_idx, sv, asset_base)
                                img_idx += 1
                                if rid:
                                    segs.append({"t": "img", "resource_id": rid})
                        if segs:
                            entry["content"] = segs
                    sanitized_opts.append(entry)
                else:
                    sanitized_opts.append({"text": str(opt or "").strip(), "images": []})

            internal["question_type"] = qtype
            internal["options"] = sanitized_opts
            public.update({
                "question_type": qtype,
                "stem": str(payload.get("stem", "") or "").strip(),
                "stem_images": stem_images,
                "quiz_options": sanitized_opts,
            })
            if stype == "quick_quiz_results":
                public.update({
                    "correct_answer": [
                        int(x) for x in (payload.get("correct_answer") or []) if isinstance(x, (int, float))
                    ],
                    "my_selected": [
                        int(x) for x in (payload.get("my_selected") or []) if isinstance(x, (int, float))
                    ],
                    "my_correct": bool(payload.get("my_correct", False)),
                    "analysis": str(payload.get("analysis", "") or "").strip(),
                    "accuracy": float(payload.get("accuracy", 0.0) or 0.0),
                    "correct_count": int(payload.get("correct_count", 0) or 0),
                    "response_count": int(payload.get("response_count", 0) or 0),
                    "target_count": int(payload.get("target_count", 0) or 0),
                })
        elif stype == "checkin":
            req_pw = bool(payload.get("require_password", True))
            mode = str(payload.get("checkin_mode") or ("password" if req_pw else "none")).strip().lower()
            if mode not in ("none", "password", "passcode", "gesture"):
                mode = "password" if req_pw else "none"
            class_name = str(payload.get("class_name") or question or "").strip()
            force_fs = bool(payload.get("force_checkin", False)) and not ended
            force_interval = max(1, min(30, int(payload.get("force_topmost_interval_sec", 3) or 3)))
            em_hash = str(payload.get("force_emergency_hash") or "").strip()
            late_min = max(0, int(payload.get("late_after_min", 0) or 0))
            started_at = str(payload.get("started_at") or "").strip()
            internal["require_password"] = (mode == "password")
            internal["checkin_mode"] = mode
            internal["force_fullscreen"] = force_fs
            internal["force_interval_sec"] = force_interval
            internal["force_emergency_hash"] = em_hash
            internal["force_released"] = False
            public["class_name"] = class_name
            public["require_password"] = (mode == "password")
            public["checkin_mode"] = mode
            public["started_at"] = started_at
            public["late_after_min"] = late_min
            public["force_fullscreen"] = force_fs
            public["force_topmost_interval_sec"] = force_interval
            public["has_emergency_unlock"] = bool(em_hash or self.unlock_token)
        elif stype == "checkout":
            mode = str(payload.get("checkout_mode") or "button").strip().lower()
            if mode not in ("button", "password", "passcode", "gesture"):
                mode = "button"
            class_name = str(payload.get("class_name") or question or "").strip()
            force_fs = bool(payload.get("force_checkin", False)) and not ended
            force_interval = max(1, min(30, int(payload.get("force_topmost_interval_sec", 3) or 3)))
            em_hash = str(payload.get("force_emergency_hash") or "").strip()
            internal["checkout_mode"] = mode
            internal["force_fullscreen"] = force_fs
            internal["force_interval_sec"] = force_interval
            internal["force_emergency_hash"] = em_hash
            internal["force_released"] = False
            public["class_name"] = class_name
            public["checkout_mode"] = mode
            public["student_id"] = str(payload.get("student_id") or "").strip()
            public["student_name"] = str(payload.get("student_name") or "").strip()
            public["force_fullscreen"] = force_fs
            public["force_topmost_interval_sec"] = force_interval
            public["has_emergency_unlock"] = bool(em_hash or self.unlock_token)

        allow_close = ended or (stype in _READONLY_TYPES)
        public["allow_close"] = allow_close
        return public, internal

    def _emit_show_events_locked(self, public: dict) -> None:
        c = self.connection
        if c is None or c.closed.is_set():
            return
        stype = str(public.get("session_type") or "")
        win_title = brand_window_title(_WINDOW_TITLES.get(stype, "课堂互动"))
        w, h = default_bounds_for_session(stype, public)
        allow_close = bool(public.get("allow_close", False))
        force_fs = bool(public.get("force_fullscreen", False))
        if force_fs:
            c.enqueue([
                message(c.generation, "event", 0, "set_title", {"title": win_title}),
                message(c.generation, "event", 0, "set_block_close", {"value": True}),
                message(c.generation, "event", 0, "set_topmost", {"value": True}),
                message(c.generation, "event", 0, "set_fullscreen", {"value": True}),
                message(c.generation, "event", 0, "popup_show", public),
                message(c.generation, "event", 0, "show", {}),
                message(c.generation, "event", 0, "focus", {}),
            ])
            self._schedule_force_topmost_locked(
                int(public.get("generation") or 0),
                int(public.get("force_topmost_interval_sec") or 3),
            )
        else:
            self._stop_force_timer_locked()
            c.enqueue([
                message(c.generation, "event", 0, "set_fullscreen", {"value": False}),
                message(c.generation, "event", 0, "set_topmost", {"value": self.topmost}),
                message(c.generation, "event", 0, "set_title", {"title": win_title}),
                message(c.generation, "event", 0, "set_block_close", {"value": not allow_close}),
                message(c.generation, "event", 0, "set_bounds", {"width": w, "height": h, "center": True}),
                message(c.generation, "event", 0, "popup_show", public),
                message(c.generation, "event", 0, "show", {}),
            ])

    def show_session(self, payload: dict) -> dict:
        with self._lock:
            self._generation += 1
            gen = self._generation
            public, internal = self._sanitize_session(payload, gen)
            self._active = internal
            self._current_public = dict(public)
            self._window_should_show = True
            self._sync_controller_state(
                session_id=internal["session_id"],
                session_type=internal["session_type"],
                origin=internal["origin"],
                responded=False,
                submitting=False,
                ended=internal["ended"],
            )
            self._emit_show_events_locked(public)
            return dict(public)

    def close_session(self, *, session_id: int = 0, reason: str = "", session_type: str = "", origin: str = "") -> bool:
        with self._lock:
            cur = self._active
            sid = int(session_id or 0)
            cur_sid = int(cur.get("session_id") or 0)
            matches_sid = sid <= 0 or sid == cur_sid
            matches_type = not session_type or session_type == cur.get("session_type")
            matches_origin = not origin or origin == cur.get("origin", "")
            if not (matches_sid and matches_type and matches_origin):
                return False
            if cur:
                cur["ended"] = True
                cur["submitting"] = False
                cur["force_fullscreen"] = False
            self._stop_force_timer_locked()
            self._window_should_show = False
            self._current_public = None
            self._sync_controller_state(ended=True, submitting=False)
            c = self.connection
            if c is not None and not c.closed.is_set():
                c.enqueue([
                    message(c.generation, "event", 0, "popup_close", {
                        "session_id": sid or cur_sid,
                        "reason": str(reason or "").strip(),
                        "session_type": str(session_type or cur.get("session_type") or ""),
                        "origin": str(origin or cur.get("origin") or ""),
                    }),
                    message(c.generation, "event", 0, "set_fullscreen", {"value": False}),
                    message(c.generation, "event", 0, "set_topmost", {"value": self.topmost}),
                    message(c.generation, "event", 0, "set_block_close", {"value": False}),
                    message(c.generation, "event", 0, "hide", {}),
                ])
            return True

    def cancel_force(self, *, session_id: int = 0, allow_close: bool = True, reason: str = "") -> bool:
        with self._lock:
            cur = self._active
            cur_sid = int(cur.get("session_id") or 0)
            sid = int(session_id or 0)
            if not cur or cur_sid <= 0 or (sid > 0 and sid != cur_sid):
                return False
            self._stop_force_timer_locked()
            cur["force_fullscreen"] = False
            if allow_close:
                cur["force_released"] = True
            stype = str(cur.get("session_type") or "")
            w, h = default_bounds_for_session(stype, self._current_public or cur)
            if self._current_public is not None:
                self._current_public["force_fullscreen"] = False
                if allow_close:
                    self._current_public["allow_close"] = True
            c = self.connection
            if c is not None and not c.closed.is_set():
                batch = [
                    message(c.generation, "event", 0, "set_fullscreen", {"value": False}),
                    message(c.generation, "event", 0, "set_topmost", {"value": False}),
                    message(c.generation, "event", 0, "set_bounds", {"width": w, "height": h, "center": True}),
                    message(c.generation, "event", 0, "popup_force_cancel", {
                        "session_id": cur_sid,
                        "allow_close": bool(allow_close),
                        "reason": str(reason or "").strip(),
                    }),
                ]
                if allow_close:
                    batch.append(message(c.generation, "event", 0, "set_block_close", {"value": False}))
                c.enqueue(batch)
            return True

    def has_pending_visible_session(self) -> bool:
        with self._lock:
            return bool(
                self._window_should_show
                and self._current_public is not None
                and self._active
                and not self._active.get("ended")
            )

    def is_connected(self) -> bool:
        c = self.connection
        return c is not None and not c.closed.is_set()

    def reveal_session(self, *, session_id: int, session_type: str, origin: str = "") -> bool:
        with self._lock:
            cur = self._active
            if not cur or cur.get("ended"):
                return False
            if (cur.get("session_id") != int(session_id or 0)
                    or cur.get("session_type") != session_type
                    or cur.get("origin", "") != origin):
                return False
            self._window_should_show = True
            c = self.connection
            if c is not None and not c.closed.is_set():
                c.enqueue([
                    message(c.generation, "event", 0, "show", {}),
                    message(c.generation, "event", 0, "focus", {}),
                ])
            return True

    def reveal_random_pick(self, *, session_id: int, draw_no: int = 0, revealed_count: int = 0, draw_id: str = "") -> bool:
        with self._lock:
            now = self.clock()
            if isinstance(draw_id, str) and 0 < len(draw_id) <= 80:
                for key in list(self._pending_pick_reveals):
                    if self._pending_pick_reveals[key][0] <= now:
                        self._pending_pick_reveals.pop(key, None)
                prev = self._pending_pick_reveals.get(draw_id, (0.0, 0))[1]
                cnt = max(prev, min(5, max(0, int(revealed_count or 0))))
                if cnt:
                    self._pending_pick_reveals[draw_id] = (now + 60.0, cnt)
                while len(self._pending_pick_reveals) > 32:
                    self._pending_pick_reveals.pop(next(iter(self._pending_pick_reveals)), None)

            cur = self._active
            sid = int(session_id or 0)
            if not cur or sid <= 0 or cur.get("session_id") != sid or cur.get("session_type") != "random_pick":
                return False
            if draw_no and int(draw_no) != int(cur.get("draw_no") or 0):
                return False
            if cur.get("draw_id") and draw_id != cur.get("draw_id"):
                return False

            picked_count = int(cur.get("picked_count") or 0)
            target_count = picked_count if not revealed_count else min(picked_count, max(0, int(revealed_count)))
            if target_count > int(cur.get("revealed_count") or 0):
                cur["revealed_count"] = target_count
            finished = picked_count > 0 and cur["revealed_count"] >= picked_count
            if finished:
                cur["ended"] = True
                self._sync_controller_state(ended=True)
                if self._current_public is not None:
                    self._current_public["ended"] = True
                    self._current_public["allow_close"] = True

            c = self.connection
            if c is not None and not c.closed.is_set():
                batch = [
                    message(c.generation, "event", 0, "popup_reveal_pick", {
                        "session_id": sid,
                        "draw_no": int(draw_no or 0),
                        "draw_id": str(draw_id or ""),
                        "revealed_count": int(revealed_count or 0),
                    })
                ]
                if finished:
                    batch.append(message(c.generation, "event", 0, "set_block_close", {"value": False}))
                c.enqueue(batch)
            return True

    def update_number_bomb(self, payload: dict) -> bool:
        with self._lock:
            cur = self._active
            sid = int(payload.get("session_id") or 0)
            if not cur or sid <= 0 or cur.get("session_id") != sid or cur.get("session_type") != "number_bomb":
                return False
            try:
                new_turn = int(payload.get("turn_no") or 0)
            except Exception:
                new_turn = 0
            cur_turn = int(cur.get("turn_no") or 0)
            is_end = (
                bool(payload.get("exploded"))
                or str(payload.get("status", "") or "").strip().lower() == "closed"
                or bool(payload.get("ended", False))
            )
            if cur.get("ended") and not is_end:
                return False
            if not is_end and new_turn < cur_turn:
                return False

            nb_fields = self._sanitize_number_bomb_fields(
                payload,
                asset_base=str(payload.get("asset_base") or cur.get("asset_base") or ""),
                fallback_my_id=str(cur.get("my_device_id") or ""),
            )
            cur["submitting"] = False
            cur["turn_no"] = nb_fields["turn_no"]
            cur["current_choices"] = list(nb_fields["current_choices"])
            cur["is_my_turn"] = bool(nb_fields["is_my_turn"])
            cur["ended"] = bool(nb_fields["ended"])
            if nb_fields["turn_no"] != cur_turn:
                cur["submitted_turn_no"] = -1
            if self._current_public is not None:
                self._current_public.update(nb_fields)
            self._sync_controller_state(ended=bool(nb_fields["ended"]), submitting=False)

            c = self.connection
            if c is not None and not c.closed.is_set():
                batch = [
                    message(c.generation, "event", 0, "popup_number_bomb_update", {
                        "session_id": sid,
                        **nb_fields,
                    })
                ]
                if nb_fields["ended"]:
                    batch.append(message(c.generation, "event", 0, "set_block_close", {"value": False}))
                c.enqueue(batch)
            return True

    def update_session_meta(
        self,
        *,
        session_id: int,
        title: str = "",
        class_name: str = "",
        expires_at: str = "",
        checkin_mode: str = "",
        require_password: bool | None = None,
    ) -> bool:
        with self._lock:
            cur = self._active
            cur_sid = int(cur.get("session_id") or 0)
            sid = int(session_id or 0)
            if cur_sid <= 0 or (sid > 0 and sid != cur_sid):
                return False
            new_exp = str(expires_at or "").strip()
            exp_dt = _parse_iso_datetime(new_exp)
            rem_ms = _remaining_ms(exp_dt)
            cur["expires_at"] = new_exp
            cur["expires_dt"] = exp_dt
            new_title = str(title or "").strip()
            new_class = str(class_name or "").strip()
            new_mode = str(checkin_mode or "").strip().lower()
            if new_mode in ("none", "password", "passcode", "gesture"):
                cur["checkin_mode"] = new_mode
                cur["require_password"] = (new_mode == "password")
            elif require_password is not None:
                cur["require_password"] = bool(require_password)
            if self._current_public is not None:
                self._current_public["expires_at"] = new_exp
                self._current_public["remaining_ms"] = rem_ms
                if new_title:
                    self._current_public["title"] = new_title
                if new_class:
                    self._current_public["class_name"] = new_class
                if new_mode in ("none", "password", "passcode", "gesture"):
                    self._current_public["checkin_mode"] = new_mode
                    self._current_public["require_password"] = (new_mode == "password")
                elif require_password is not None:
                    self._current_public["require_password"] = bool(require_password)

            c = self.connection
            if c is not None and not c.closed.is_set():
                ev_payload: dict = {
                    "session_id": cur_sid,
                    "title": new_title,
                    "class_name": new_class,
                    "expires_at": new_exp,
                    "remaining_ms": rem_ms,
                }
                if new_mode in ("none", "password", "passcode", "gesture"):
                    ev_payload["checkin_mode"] = new_mode
                    ev_payload["require_password"] = (new_mode == "password")
                elif require_password is not None:
                    ev_payload["require_password"] = bool(require_password)
                c.enqueue([
                    message(c.generation, "event", 0, "popup_update_meta", ev_payload)
                ])
            return True

    def check_expiry(self) -> None:
        to_send: list[dict] = []
        schedule_qa_hide = False
        qa_gen = 0
        with self._lock:
            cur = self._active
            if not cur or not cur.get("session_id"):
                return
            if cur.get("submitting") or cur.get("session_type") in ("random_pick", "number_bomb"):
                return
            if not self._is_expired_locked():
                return

            newly_ended = not cur.get("ended") and not cur.get("responded")
            if newly_ended:
                cur["ended"] = True
                cur["submitting"] = False
                cur["force_fullscreen"] = False
                self._stop_force_timer_locked()
                self._sync_controller_state(ended=True, submitting=False)
                if self._current_public is not None:
                    self._current_public["ended"] = True
                    self._current_public["allow_close"] = True
                    self._current_public["force_fullscreen"] = False
                c = self.connection
                if c is not None and not c.closed.is_set():
                    to_send.append(message(c.generation, "event", 0, "set_fullscreen", {"value": False}))
                    to_send.append(message(c.generation, "event", 0, "set_topmost", {"value": self.topmost}))
                    to_send.append(message(c.generation, "event", 0, "set_block_close", {"value": False}))
                    to_send.append(message(c.generation, "event", 0, "popup_expired", {
                        "session_id": int(cur["session_id"]),
                        "session_type": str(cur["session_type"]),
                        "reason": "expired",
                    }))

            if cur.get("session_type") == "quick_answer" and not cur.get("expire_close_scheduled"):
                cur["expire_close_scheduled"] = True
                schedule_qa_hide = True
                qa_gen = int(cur["generation"])

            c = self.connection
            if to_send and c is not None and not c.closed.is_set():
                c.enqueue(to_send)

        if schedule_qa_hide:
            def _auto_hide_qa():
                with self._lock:
                    if self._active.get("generation") != qa_gen:
                        return
                    self._active["ended"] = True
                    self._window_should_show = False
                    self._current_public = None
                    self._sync_controller_state(ended=True)
                    c2 = self.connection
                    if c2 is not None and not c2.closed.is_set():
                        c2.enqueue([
                            message(c2.generation, "event", 0, "set_block_close", {"value": False}),
                            message(c2.generation, "event", 0, "hide", {}),
                        ])

            t = threading.Timer(1.5, _auto_hide_qa)
            t.daemon = True
            t.start()

    def _op_submit(self, payload: dict) -> dict:
        with self._lock:
            cur = self._active
            if not cur or not cur.get("session_id"):
                return {"ok": False, "error": "当前无进行中的互动"}
            req_sid = int(payload.get("session_id") or 0)
            if req_sid <= 0 or req_sid != int(cur["session_id"]):
                return {"ok": False, "error": "互动会话已切换"}
            stype = str(cur["session_type"] or "")
            if stype in _READONLY_TYPES or stype == "random_pick":
                return {"ok": False, "error": "readonly"}
            if cur.get("ended") or self._is_expired_locked():
                cur["ended"] = True
                self._sync_controller_state(ended=True)
                return {"ok": False, "error": "活动已结束", "allow_close": True}
            if cur.get("responded"):
                return {"ok": True, "already_responded": True, "allow_close": True}
            if cur.get("submitting"):
                return {"ok": False, "error": "正在提交中，请稍候"}

            submit_fn = cur.get("submit_fn")
            if not callable(submit_fn):
                return {"ok": False, "error": "无法提交：连接未就绪"}

            # Validate inputs before locking submitting=True
            call_args: tuple
            if stype == "rollcall":
                call_args = ("rollcall_checkin", -1)
            elif stype == "quick_answer":
                call_args = ("quick_answer_buzz", -1)
            elif stype == "poll":
                try:
                    opt_idx = int(payload.get("option_index", -1))
                except Exception:
                    return {"ok": False, "error": "无效的投票选项"}
                opts = cur.get("options") or []
                if opt_idx < 0 or opt_idx >= len(opts):
                    return {"ok": False, "error": "无效的投票选项"}
                call_args = ("poll_vote", opt_idx)
            elif stype == "quick_quiz":
                raw_sel = payload.get("selected")
                if not isinstance(raw_sel, list):
                    return {"ok": False, "error": "请选择答案"}
                opt_count = len(cur.get("options") or [])
                sel = sorted({int(v) for v in raw_sel if isinstance(v, (int, float)) and 0 <= int(v) < opt_count})
                qtype = str(cur.get("question_type") or "single")
                if qtype in ("single", "judge") and len(sel) != 1:
                    return {"ok": False, "error": "请选择一个答案"}
                if qtype == "multiple" and not sel:
                    return {"ok": False, "error": "请至少选择一个选项"}
                call_args = (sel,)
            elif stype == "checkin":
                student_id = str(payload.get("student_id") or "").strip()
                credential = str(payload.get("credential") if payload.get("credential") is not None else payload.get("password") or "").strip()
                mode = str(cur.get("checkin_mode") or ("password" if cur.get("require_password", True) else "none")).strip().lower()
                if not student_id:
                    return {"ok": False, "error": "请输入学号"}
                if mode == "password" and not credential:
                    return {"ok": False, "error": "请输入密码"}
                if mode == "passcode" and not credential:
                    return {"ok": False, "error": "请输入签到口令"}
                if mode == "gesture" and not credential:
                    return {"ok": False, "error": "请绘制九宫格手势图案"}
                call_args = (student_id, credential)
            elif stype == "checkout":
                credential = str(payload.get("credential") if payload.get("credential") is not None else payload.get("password") or "").strip()
                mode = str(cur.get("checkout_mode") or "button").strip().lower()
                if mode == "password" and not credential:
                    return {"ok": False, "error": "请输入密码"}
                if mode == "passcode" and not credential:
                    return {"ok": False, "error": "请输入签退口令"}
                if mode == "gesture" and not credential:
                    return {"ok": False, "error": "请绘制九宫格手势图案"}
                call_args = (credential,)
            elif stype == "number_bomb":
                if not cur.get("is_my_turn"):
                    return {"ok": False, "error": "当前不是你的回合"}
                try:
                    num = int(payload.get("number"))
                except Exception:
                    return {"ok": False, "error": "无效的数字"}
                cur_turn = int(cur.get("turn_no") or 0)
                try:
                    req_turn = int(payload.get("turn_no") or cur_turn)
                except Exception:
                    return {"ok": False, "error": "无效的回合"}
                if req_turn != cur_turn:
                    return {"ok": False, "error": "回合已切换，请查看最新状态"}
                if cur.get("submitted_turn_no") == cur_turn:
                    return {"ok": False, "error": "本回合已提交，请稍候"}
                if num not in (cur.get("current_choices") or []):
                    return {"ok": False, "error": "所选数字不在当前候选项中"}
                call_args = (num, cur_turn)
            else:
                return {"ok": False, "error": "不支持的互动类型"}

            gen = int(cur["generation"])
            cur["submitting"] = True
            self._sync_controller_state(submitting=True)

        # Invoke privileged submit_fn outside lock (on worker thread)
        try:
            raw_res = submit_fn(*call_args)
        except Exception as exc:
            raw_res = {"ok": False, "error": str(exc)}

        ok = isinstance(raw_res, dict) and bool(raw_res.get("ok", False))
        resp_obj = raw_res.get("response") if isinstance(raw_res, dict) and isinstance(raw_res.get("response"), dict) else {}

        if stype == "number_bomb":
            with self._lock:
                same_gen = self._active.get("generation") == gen
                if same_gen:
                    self._active["submitting"] = False
                    if ok:
                        self._active["submitted_turn_no"] = call_args[1]
                    self._sync_controller_state(submitting=False)
                allow_close = self._is_close_allowed_locked() if same_gen else True
            if not ok:
                raw_err = raw_res.get("error") if isinstance(raw_res, dict) else ""
                return {"ok": False, "error": _scrub_error(raw_err, default="提交失败"), "allow_close": allow_close}
            return {"ok": True, "allow_close": allow_close, "auto_close_sec": 0.0}

        with self._lock:
            same_gen = self._active.get("generation") == gen
            if same_gen:
                self._active["submitting"] = False
                if ok:
                    self._active["responded"] = True
                    was_forced = bool(self._active.get("force_fullscreen"))
                    self._active["force_fullscreen"] = False
                    self._stop_force_timer_locked()
                    if self._current_public is not None:
                        self._current_public["responded"] = True
                        self._current_public["allow_close"] = True
                        self._current_public["force_fullscreen"] = False
                else:
                    was_forced = False
                self._sync_controller_state(
                    submitting=False,
                    responded=(True if ok else None),
                )
            else:
                was_forced = False
            allow_close = self._is_close_allowed_locked() if same_gen else True
            if same_gen and ok:
                c = self.connection
                if c is not None and not c.closed.is_set():
                    batch = [message(c.generation, "event", 0, "set_block_close", {"value": False})]
                    if was_forced:
                        w, h = default_bounds_for_session(stype, self._current_public or self._active)
                        batch.extend([
                            message(c.generation, "event", 0, "set_fullscreen", {"value": False}),
                            message(c.generation, "event", 0, "set_topmost", {"value": self.topmost}),
                            message(c.generation, "event", 0, "set_bounds", {"width": w, "height": h, "center": True}),
                        ])
                    c.enqueue(batch)

        if not ok:
            raw_err = raw_res.get("error") if isinstance(raw_res, dict) else ""
            if stype == "checkin":
                logger.warning("checkin confirmation failed: %s", _scrub_error(raw_err))
                err_msg = _friendly_checkin_error(raw_err)
            else:
                err_msg = _scrub_error(raw_err, default="提交失败")
            return {"ok": False, "error": err_msg, "allow_close": allow_close}

        out: dict = {
            "ok": True,
            "allow_close": allow_close,
            "auto_close_sec": (self.auto_close_sec if self.auto_close_sec > 0 else (3.0 if stype in ("checkin", "checkout") else 0.0)),
        }
        is_winner = bool(resp_obj.get("is_winner", raw_res.get("is_winner", False)))
        if is_winner or stype == "quick_answer":
            out["is_winner"] = is_winner
        rank = resp_obj.get("rank", raw_res.get("rank"))
        if isinstance(rank, int) and not isinstance(rank, bool):
            out["rank"] = rank
        if resp_obj.get("already_responded") or raw_res.get("already_responded"):
            out["already_responded"] = True
        if stype in ("checkin", "checkout"):
            sname = str(raw_res.get("student_name") or "").strip()
            if sname:
                out["student_name"] = sname
            if stype == "checkin" and raw_res.get("is_late"):
                out["is_late"] = True
            if stype == "checkout" and raw_res.get("checked_out_at"):
                out["checked_out_at"] = str(raw_res.get("checked_out_at"))
        msg = raw_res.get("message") or resp_obj.get("message")
        if isinstance(msg, str) and msg.strip():
            out["message"] = _scrub_error(msg, default="")
        detail = raw_res.get("detail") or resp_obj.get("detail")
        if isinstance(detail, str) and detail.strip():
            out["detail"] = _scrub_error(detail, default="")
        return out

    def _op_dismiss(self, payload: dict) -> dict:
        with self._lock:
            cur = self._active
            req_sid = int(payload.get("session_id") or 0)
            cur_sid = int(cur.get("session_id") or 0)
            if req_sid > 0 and cur_sid > 0 and req_sid != cur_sid:
                return {"ok": True, "dismissed": False}
            if not self._is_close_allowed_locked():
                return {"ok": False, "dismissed": False, "error": "请先完成响应（或等待活动结束）"}
            if cur:
                cur["ended"] = True
                cur["submitting"] = False
                cur["force_fullscreen"] = False
            self._stop_force_timer_locked()
            self._window_should_show = False
            self._current_public = None
            self._sync_controller_state(ended=True, submitting=False)
            c = self.connection
            if c is not None and not c.closed.is_set():
                c.enqueue([
                    message(c.generation, "event", 0, "set_fullscreen", {"value": False}),
                    message(c.generation, "event", 0, "set_topmost", {"value": self.topmost}),
                    message(c.generation, "event", 0, "set_block_close", {"value": False}),
                    message(c.generation, "event", 0, "hide", {}),
                ])
            return {"ok": True, "dismissed": True}

    def _op_emergency_unlock(self, payload: dict) -> dict:
        code = str(payload.get("code") or "").strip()
        if not code:
            return {"ok": False, "error": "请输入应急解锁口令"}
        with self._lock:
            cur = self._active
            cur_sid = int(cur.get("session_id") or 0)
            if not cur or cur_sid <= 0:
                return {"ok": False, "error": "当前无强制窗口"}
            em_hash = str(cur.get("force_emergency_hash") or "").strip()
            local_tok = self.unlock_token
        matched = False
        if local_tok and hmac.compare_digest(code.encode("utf-8"), local_tok.encode("utf-8")):
            matched = True
        elif em_hash:
            cand = hashlib.sha256(f"fc:{cur_sid}:{code}".encode("utf-8")).hexdigest()
            if hmac.compare_digest(cand.encode("utf-8"), em_hash.encode("utf-8")):
                matched = True
        if not matched:
            return {"ok": False, "error": "应急解锁口令错误"}
        self.cancel_force(session_id=cur_sid, allow_close=True, reason="已通过本地应急口令解除强制模式")
        return {"ok": True, "allow_close": True}

    def _op_pick_animation_done(self, payload: dict) -> dict:
        with self._lock:
            cur = self._active
            req_sid = int(payload.get("session_id") or 0)
            if not cur or cur.get("session_type") != "random_pick":
                return {"ok": True, "allow_close": True}
            if req_sid > 0 and req_sid != int(cur.get("session_id") or 0):
                return {"ok": True, "allow_close": False}
            # When sync_reveal is active, only allow completion if teacher already revealed all or timeout occurred.
            if cur.get("sync_reveal") and not bool(payload.get("timed_out", False)):
                if int(cur.get("revealed_count") or 0) < int(cur.get("picked_count") or 1):
                    return {"ok": False, "allow_close": False, "error": "waiting_teacher_reveal"}
            cur["ended"] = True
            self._sync_controller_state(ended=True)
            if self._current_public is not None:
                self._current_public["ended"] = True
                self._current_public["allow_close"] = True
            c = self.connection
            if c is not None and not c.closed.is_set():
                c.enqueue([message(c.generation, "event", 0, "set_block_close", {"value": False})])
            return {"ok": True, "allow_close": True}

    def dispatch(self, op: str, payload: dict) -> dict:
        if not isinstance(payload, dict):
            return {"ok": False, "error": "invalid_payload"}
        if op == "submit":
            return self._op_submit(payload)
        if op == "dismiss":
            return self._op_dismiss(payload)
        if op == "emergency_unlock":
            return self._op_emergency_unlock(payload)
        if op == "pick_animation_done":
            return self._op_pick_animation_done(payload)
        if op == "get_state":
            with self._lock:
                pub = dict(self._current_public) if self._current_public else None
                if pub and self._active.get("expires_dt") is not None:
                    pub["remaining_ms"] = _remaining_ms(self._active["expires_dt"])
                return {"ok": True, "session": pub}
        if op == "file_begin_download":
            return self.resources.begin_download(str(payload.get("resource_id") or ""))
        if op == "file_read_download":
            return self.resources.read_download(
                str(payload.get("transfer_id") or ""),
                payload.get("offset", -1),
            )
        if op == "file_cancel":
            return self.resources.cancel(str(payload.get("transfer_id") or ""))
        return {"ok": False, "error": f"unsupported_op:{op}"}

    def on_host_status(self, payload: dict) -> None:
        if "visible" in payload and not bool(payload["visible"]):
            with self._lock:
                if self._active and self._is_close_allowed_locked():
                    self._active["ended"] = True
                    self._window_should_show = False
                    self._sync_controller_state(ended=True)

    def attach(self, channel, generation: str, *, on_event=None) -> None:
        self.detach()
        with self._lock:
            self.resources.reopen()
            conn = _Connection(self, channel, generation, on_event)
            self.connection = conn
            conn.start()
            if self._window_should_show and self._current_public is not None:
                self._emit_show_events_locked(self._current_public)

    def event(self, op: str, payload: dict) -> None:
        c = self.connection
        if c is not None and not c.closed.is_set():
            c.enqueue([message(c.generation, "event", 0, op, payload)])

    def detach(self) -> None:
        with self._lock:
            self._stop_force_timer_locked()
            c, self.connection = self.connection, None
        if c is not None:
            c.close()
        self.resources.cancel_all()


class _Connection:
    def __init__(self, broker: InteractionUiBroker, channel, generation: str, on_event):
        self.broker = broker
        self.channel = channel
        self.generation = generation
        self.on_event = on_event
        self.outgoing: queue.Queue = queue.Queue(MAX_PENDING * 4)
        self.jobs: queue.Queue = queue.Queue(MAX_PENDING)
        self.closed = threading.Event()
        self.visible = False
        self.ids: set[int] = set()
        self.id_lock = threading.Lock()

    def start(self) -> None:
        targets = [self.writer, self.reader, self.heartbeat] + [self.worker] * _WORKER_THREADS
        for target in targets:
            threading.Thread(target=target, daemon=True, name="interaction-ui-pipe").start()

    def enqueue(self, batch: list[dict]) -> None:
        if self.closed.is_set():
            return
        try:
            self.outgoing.put_nowait(batch)
        except queue.Full:
            self.close()

    def heartbeat(self) -> None:
        while not self.closed.wait(0.5):
            try:
                self.broker.resources.expire()
                self.broker.check_expiry()
            except Exception:
                self.close()

    def writer(self) -> None:
        try:
            while not self.closed.is_set():
                try:
                    batch = self.outgoing.get(timeout=0.2)
                except queue.Empty:
                    continue
                for item in batch:
                    self.channel.send(item)
        except Exception as exc:
            if not self.closed.is_set():
                logger.warning("interaction_ui_writer_closed type=%s code=%s", type(exc).__name__, getattr(exc, "winerror", None))
        finally:
            self.close()

    def reader(self) -> None:
        try:
            while not self.closed.is_set():
                try:
                    item = self.channel.receive(30)
                except TimeoutError:
                    continue
                if item["generation"] != self.generation:
                    raise ValueError("generation")
                if item["kind"] == "event" and item["op"] == "host_status":
                    payload = item["payload"]
                    if "visible" in payload:
                        self.visible = bool(payload["visible"])
                    self.broker.on_host_status(payload)
                    if self.on_event:
                        self.on_event(payload)
                elif item["kind"] == "request":
                    with self.id_lock:
                        if item["id"] in self.ids or len(self.ids) >= MAX_PENDING:
                            raise ValueError("duplicate_or_excess_request")
                        self.ids.add(item["id"])
                    self.jobs.put_nowait(item)
                else:
                    raise ValueError("unexpected_message")
        except Exception as exc:
            if not self.closed.is_set():
                logger.warning("interaction_ui_reader_closed type=%s code=%s", type(exc).__name__, getattr(exc, "winerror", None))
        finally:
            self.close()

    def worker(self) -> None:
        while not self.closed.is_set():
            try:
                item = self.jobs.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                if self.closed.is_set():
                    break
                result = self.broker.dispatch(item["op"], item["payload"])
            except Exception as exc:
                logger.warning("interaction_ui_worker_failed op=%s type=%s", item["op"], type(exc).__name__)
                result = {"ok": False, "error": "操作结果未确认，请重试"}
            if not self.closed.is_set():
                try:
                    self.enqueue(list(reply_messages(self.generation, item["id"], item["op"], result)))
                except Exception:
                    self.close()
            with self.id_lock:
                self.ids.discard(item["id"])

    def close(self) -> None:
        self.closed.set()
        try:
            self.channel.close()
        except Exception:
            pass

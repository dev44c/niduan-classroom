"""Classroom Number Bomb game engine and session manager."""
from __future__ import annotations

import asyncio
import json
import logging
import random
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from .db.aio import run_db
from .db.crud import (
    create_classroom_interaction_session,
    get_classroom_interaction_session,
    list_active_number_bomb_sessions,
    now_iso,
    now_iso_ms,
    update_number_bomb_session,
)

logger = logging.getLogger(__name__)

_MAX_MOVES_HISTORY = 200


def _json_loads_dict(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        val = json.loads(str(raw or "{}") or "{}")
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}


def _json_loads_list(raw: Any) -> list:
    if isinstance(raw, list):
        return raw
    try:
        val = json.loads(str(raw or "[]") or "[]")
        return val if isinstance(val, list) else []
    except Exception:
        return []


def validate_bomb_params(
    *,
    min_val: int = 1,
    max_val: int = 100,
    bomb: Optional[int] = None,
    choices_count: int = 6,
    turn_timeout_sec: int = 12,
    rng: Any = None,
) -> Tuple[int, int, int, bool, int, int]:
    """Validate and normalize Number Bomb game parameters.

    Returns (min_val, max_val, bomb, bomb_manual, choices_count, turn_timeout_sec).
    """
    try:
        lo = int(min_val)
        hi = int(max_val)
    except (TypeError, ValueError) as exc:
        raise ValueError("数字范围必须是有效整数") from exc

    if lo < 0 or hi > 9999 or lo >= hi:
        raise ValueError("数字范围必须在 0~9999 之间且最小值小于最大值")
    if hi - lo < 2:
        raise ValueError("数字范围至少需要包含 3 个数字")

    try:
        cnt = int(choices_count)
    except (TypeError, ValueError) as exc:
        raise ValueError("每次候选数字数量必须是整数") from exc
    if cnt < 2 or cnt > 12:
        raise ValueError("每次候选数字数量必须在 2~12 之间")

    try:
        timeout = int(turn_timeout_sec)
    except (TypeError, ValueError) as exc:
        raise ValueError("单回合倒计时必须是整数") from exc
    if timeout < 5 or timeout > 60:
        raise ValueError("单回合倒计时必须在 5~60 秒之间")

    r = rng or random
    if bomb is not None:
        try:
            bomb_val = int(bomb)
        except (TypeError, ValueError) as exc:
            raise ValueError("炸弹数字必须是有效整数") from exc
        if bomb_val < lo or bomb_val > hi:
            raise ValueError(f"炸弹数字必须在 {lo}~{hi} 之间")
        bomb_manual = True
    else:
        bomb_val = int(r.randint(lo, hi))
        bomb_manual = False

    return lo, hi, bomb_val, bomb_manual, cnt, timeout


def generate_choices(low: int, high: int, count: int, rng: Any = None) -> List[int]:
    """Sample up to `count` unique integers in [low, high], sorted ascending."""
    lo = int(low)
    hi = int(high)
    if hi < lo:
        return []
    span = hi - lo + 1
    k = max(1, min(int(count or 1), span))
    r = rng or random
    return sorted(r.sample(range(lo, hi + 1), k))


def shuffle_round_order(
    player_ids: List[str],
    *,
    last_device_id: str = "",
    rng: Any = None,
) -> List[str]:
    """Shuffle player order for a round, avoiding immediate back-to-back repeat across rounds."""
    clean = list(dict.fromkeys(str(p).strip() for p in (player_ids or []) if str(p).strip()))
    if not clean:
        return []
    r = rng or random
    order = list(clean)
    r.shuffle(order)
    if len(order) >= 2 and last_device_id and order[0] == last_device_id:
        swap_idx = r.randrange(1, len(order))
        order[0], order[swap_idx] = order[swap_idx], order[0]
    return order


def compute_danger_level(min_val: int, max_val: int, low: int, high: int) -> Tuple[str, bool]:
    """Compute visual danger level ('normal'|'warning'|'critical'|'final') and final-trap flag."""
    lo = int(low)
    hi = int(high)
    is_final_trap = (lo == hi)
    span = max(1, hi - lo + 1)
    total = max(1, int(max_val) - int(min_val) + 1)
    if is_final_trap:
        return "final", True
    if span <= 10 or (span / total) <= 0.12:
        return "critical", False
    if span <= 25 or (span / total) <= 0.25:
        return "warning", False
    return "normal", False


def _remaining_ms_from_iso(expires_at: str) -> Optional[int]:
    raw = str(expires_at or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
        return max(0, int((dt - datetime.now()).total_seconds() * 1000))
    except Exception:
        return None


def build_student_payload(
    session_id: int,
    title: str,
    status: str,
    extras: dict,
    *,
    my_device_id: str = "",
) -> dict:
    """Build client-facing payload for Number Bomb.

    Strictly redacts `bomb` while the session is still active.
    """
    ex = extras if isinstance(extras, dict) else {}
    min_val = int(ex.get("min_val", 1) or 1)
    max_val = int(ex.get("max_val", 100) or 100)
    current_low = int(ex.get("current_low", min_val))
    current_high = int(ex.get("current_high", max_val))
    choices_count = int(ex.get("choices_count", 6) or 6)
    turn_timeout_sec = int(ex.get("turn_timeout_sec", 12) or 12)
    round_no = int(ex.get("round_no", 1) or 1)
    turn_no = int(ex.get("turn_no", 1) or 1)
    turn_order = [str(x) for x in (ex.get("turn_order") or []) if str(x)]
    player_ids = [str(x) for x in (ex.get("player_ids") or turn_order) if str(x)]
    players_map = ex.get("players") if isinstance(ex.get("players"), dict) else {}

    current_did = str(ex.get("current_device_id", "") or "")
    cur_info = players_map.get(current_did) if isinstance(players_map.get(current_did), dict) else {}
    current_name = str(cur_info.get("name") or current_did)
    current_avatar = str(cur_info.get("avatar_file_id") or "")

    ordered_ids = list(dict.fromkeys(turn_order + player_ids))
    players_list: List[dict] = []
    for pid in ordered_ids:
        pinfo = players_map.get(pid) if isinstance(players_map.get(pid), dict) else {}
        players_list.append({
            "id": pid,
            "name": str(pinfo.get("name") or pid),
            "avatar_file_id": str(pinfo.get("avatar_file_id") or ""),
            "picked_in_round": bool(pinfo.get("picked_in_round", False)),
        })

    exploded = bool(ex.get("exploded", False))
    is_closed = (str(status or "").strip().lower() == "closed") or exploded
    bomb_val = ex.get("bomb") if is_closed else None

    turn_expires_at = str(ex.get("turn_expires_at", "") or "")
    rem_ms = 0 if is_closed else _remaining_ms_from_iso(turn_expires_at)

    danger_level, is_final_trap = compute_danger_level(min_val, max_val, current_low, current_high)
    moves = list(ex.get("moves") or [])
    last_move = ex.get("last_move")

    my_id = str(my_device_id or "").strip()
    is_my_turn = bool(not is_closed and my_id and current_did and my_id == current_did)

    return {
        "session_id": int(session_id),
        "title": str(title or ""),
        "status": "closed" if is_closed else "active",
        "min_val": min_val,
        "max_val": max_val,
        "current_low": current_low,
        "current_high": current_high,
        "choices_count": choices_count,
        "round_no": round_no,
        "turn_no": turn_no,
        "turn_order": turn_order,
        "current_device_id": current_did,
        "current_name": current_name,
        "current_avatar_file_id": current_avatar,
        "my_device_id": my_id,
        "is_my_turn": is_my_turn,
        "current_choices": [] if is_closed else [int(x) for x in (ex.get("current_choices") or [])],
        "turn_timeout_sec": turn_timeout_sec,
        "turn_expires_at": "" if is_closed else turn_expires_at,
        "turn_remaining_ms": rem_ms,
        "current_player_offline": False if is_closed else bool(ex.get("current_player_offline", False)),
        "players": players_list,
        "moves": moves,
        "last_move": last_move,
        "danger_level": str(ex.get("danger_level") or danger_level),
        "is_final_trap": bool(ex.get("is_final_trap", is_final_trap)),
        "enable_effects": bool(ex.get("enable_effects", True)),
        "exploded": exploded,
        "exploded_device_id": str(ex.get("exploded_device_id", "") or ""),
        "exploded_name": str(ex.get("exploded_name", "") or ""),
        "exploded_number": ex.get("exploded_number") if is_closed else None,
        "bomb": bomb_val,
    }


def _is_device_online(device_id: str) -> bool:
    try:
        from .websocket.hub import device_hub
        return device_hub.get_connection(device_id) is not None
    except Exception:
        return False


class NumberBombManager:
    """Manages per-session locks, turn timers, broadcasts, and state transitions."""

    def __init__(self, rng: Any = None) -> None:
        self._rng = rng or random
        self._locks: Dict[int, asyncio.Lock] = {}
        self._timers: Dict[int, asyncio.Task] = {}
        self._offline_grace_sec: float = 3.0
        self._all_offline_floor_sec: float = 2.0

    def _lock_for(self, session_id: int) -> asyncio.Lock:
        sid = int(session_id)
        lock = self._locks.get(sid)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[sid] = lock
        return lock

    def _cancel_timer_locked(self, session_id: int) -> None:
        sid = int(session_id)
        task = self._timers.pop(sid, None)
        if task is not None and not task.done():
            try:
                cur = asyncio.current_task()
            except RuntimeError:
                cur = None
            if task is not cur:
                task.cancel()

    def _compute_turn_delay(
        self,
        turn_timeout_sec: int,
        *,
        next_offline: bool,
        all_offline: bool,
        auto: bool,
    ) -> float:
        if next_offline:
            base = min(float(self._offline_grace_sec), float(turn_timeout_sec))
            if auto and all_offline:
                base = max(float(self._all_offline_floor_sec), base)
            return max(0.05, base)
        return max(0.05, float(turn_timeout_sec))

    def _schedule_timer_locked(
        self,
        session_id: int,
        expected_turn_no: int,
        delay_sec: float,
        auto_reason: str,
    ) -> None:
        sid = int(session_id)
        self._cancel_timer_locked(sid)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        task = asyncio.create_task(
            self._timer_worker(sid, int(expected_turn_no), float(delay_sec), auto_reason),
            name=f"number_bomb_timer_{sid}_{expected_turn_no}",
        )
        self._timers[sid] = task

    async def _timer_worker(
        self,
        session_id: int,
        expected_turn_no: int,
        delay_sec: float,
        auto_reason: str,
    ) -> None:
        try:
            await asyncio.sleep(max(0.05, delay_sec))
            await self.submit_pick(
                session_id,
                "",
                0,
                expected_turn_no=expected_turn_no,
                auto=True,
                auto_reason=auto_reason,
            )
        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception("number_bomb timer worker failed: session=%s turn=%s", session_id, expected_turn_no)

    async def _broadcast_to_players(self, player_ids: List[str], action: str, data: dict) -> Dict[str, bool]:
        from .websocket.hub import device_hub
        msg = {
            "type": "command",
            "module": "classroom",
            "action": action,
            "data": data,
        }
        results: Dict[str, bool] = {}
        for did in player_ids:
            try:
                results[did] = await device_hub.send_to_device(did, msg)
            except Exception as exc:
                logger.warning("number_bomb broadcast failed for %s: %s", did, exc)
                results[did] = False
        return results

    async def _notify_teacher(self, session_id: int) -> None:
        try:
            from .websocket.hub import device_hub
            await device_hub._notify_subscribers({
                "type": "classroom_interaction_update",
                "session_id": int(session_id),
                "session_type": "number_bomb",
            })
        except Exception as exc:
            logger.debug("number_bomb teacher notify failed: %s", exc)

    async def start_session(
        self,
        *,
        targets: List[str],
        group_ids: List[int],
        created_by: str,
        title: str = "",
        min_val: int = 1,
        max_val: int = 100,
        bomb: Optional[int] = None,
        choices_count: int = 6,
        turn_timeout_sec: int = 12,
        enable_effects: bool = True,
        player_meta: Optional[Dict[str, Dict[str, str]]] = None,
    ) -> dict:
        """Create and start a new Number Bomb session."""
        player_ids = list(dict.fromkeys(str(t).strip() for t in (targets or []) if str(t).strip()))
        if not player_ids:
            raise ValueError("没有在线的参与设备")

        lo, hi, bomb_val, bomb_manual, cnt, timeout = validate_bomb_params(
            min_val=min_val,
            max_val=max_val,
            bomb=bomb,
            choices_count=choices_count,
            turn_timeout_sec=turn_timeout_sec,
            rng=self._rng,
        )

        meta = player_meta or {}
        players_dict: Dict[str, dict] = {}
        for did in player_ids:
            info = meta.get(did) or {}
            players_dict[did] = {
                "id": did,
                "name": str(info.get("name") or did),
                "avatar_file_id": str(info.get("avatar_file_id") or ""),
                "picked_in_round": False,
            }

        turn_order = shuffle_round_order(player_ids, rng=self._rng)
        current_did = turn_order[0]
        choices = generate_choices(lo, hi, cnt, rng=self._rng)
        danger_level, is_final_trap = compute_danger_level(lo, hi, lo, hi)
        current_offline = not _is_device_online(current_did)
        all_offline = not any(_is_device_online(d) for d in player_ids)
        delay_sec = self._compute_turn_delay(
            timeout,
            next_offline=current_offline,
            all_offline=all_offline,
            auto=False,
        )
        turn_started_at = now_iso_ms()
        turn_expires_at = (datetime.now() + timedelta(seconds=delay_sec)).isoformat(timespec="milliseconds")

        extras = {
            "min_val": lo,
            "max_val": hi,
            "bomb": bomb_val,
            "bomb_manual": bomb_manual,
            "current_low": lo,
            "current_high": hi,
            "choices_count": cnt,
            "turn_timeout_sec": timeout,
            "enable_effects": bool(enable_effects),
            "round_no": 1,
            "turn_no": 1,
            "turn_index": 0,
            "player_ids": player_ids,
            "turn_order": turn_order,
            "current_device_id": current_did,
            "current_choices": choices,
            "turn_started_at": turn_started_at,
            "turn_expires_at": turn_expires_at,
            "current_player_offline": current_offline,
            "players": players_dict,
            "moves": [],
            "last_move": None,
            "danger_level": danger_level,
            "is_final_trap": is_final_trap,
            "exploded": False,
            "exploded_device_id": "",
            "exploded_name": "",
            "exploded_number": None,
            "bomb_revealed": False,
        }

        session = await run_db(
            create_classroom_interaction_session,
            session_type="number_bomb",
            title=str(title or "").strip(),
            question="",
            options=[],
            target_device_ids=player_ids,
            target_group_ids=list(group_ids or []),
            created_by=str(created_by or ""),
            duration_sec=0,
            extras=extras,
        )
        sid = int(session.id)

        payload = build_student_payload(sid, session.title, "active", extras)
        results = await self._broadcast_to_players(player_ids, "number_bomb_start", payload)

        lock = self._lock_for(sid)
        async with lock:
            auto_reason = "offline" if current_offline else "timeout"
            self._schedule_timer_locked(sid, 1, delay_sec, auto_reason)

        await self._notify_teacher(sid)
        return {"session": session, "extras": extras, "results": results}

    async def handle_student_pick(
        self,
        *,
        session_id: Any,
        device_id: str,
        number: Any,
        expected_turn_no: Any = None,
    ) -> dict:
        """Handle WS number_bomb_pick event from a student device."""
        try:
            sid = int(session_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": "invalid session_id"}
        if sid <= 0:
            return {"ok": False, "error": "invalid session_id"}

        try:
            picked = int(number)
        except (TypeError, ValueError):
            return {"ok": False, "error": "无效的数字"}

        tno: Optional[int] = None
        if expected_turn_no is not None:
            try:
                tno = int(expected_turn_no)
            except (TypeError, ValueError):
                return {"ok": False, "error": "invalid turn_no"}

        return await self.submit_pick(
            sid,
            str(device_id or "").strip(),
            picked,
            expected_turn_no=tno,
            auto=False,
        )

    async def force_pick(self, session_id: int) -> dict:
        """Teacher action: immediately pick a random choice for the current player."""
        return await self.submit_pick(
            int(session_id),
            "",
            0,
            expected_turn_no=None,
            auto=True,
            auto_reason="teacher",
            force_by_teacher=True,
        )

    async def submit_pick(
        self,
        session_id: int,
        device_id: str,
        number: int,
        *,
        expected_turn_no: Optional[int] = None,
        auto: bool = False,
        auto_reason: str = "",
        force_by_teacher: bool = False,
    ) -> dict:
        """Apply one turn pick (player, timeout/offline auto, or teacher force-pick)."""
        sid = int(session_id)
        lock = self._lock_for(sid)
        async with lock:
            srow = await run_db(get_classroom_interaction_session, sid)
            if srow is None or srow.session_type != "number_bomb":
                self._cancel_timer_locked(sid)
                return {"ok": False, "error": "数字炸弹活动不存在"}
            if srow.status != "active":
                self._cancel_timer_locked(sid)
                return {"ok": False, "error": "游戏已结束"}

            extras = _json_loads_dict(srow.extras_json)
            cur_turn = int(extras.get("turn_no") or 1)
            if expected_turn_no is not None and int(expected_turn_no) != cur_turn:
                return {
                    "ok": False,
                    "stale": True,
                    "turn_no": cur_turn,
                    "error": "回合已推进，请查看最新状态",
                }

            cur_did = str(extras.get("current_device_id") or "")
            choices = [int(x) for x in (extras.get("current_choices") or [])]
            if not cur_did:
                return {"ok": False, "error": "当前回合无有效玩家"}

            if not auto and not force_by_teacher:
                if device_id != cur_did:
                    return {"ok": False, "error": "当前不是你的回合"}
                try:
                    picked = int(number)
                except (TypeError, ValueError):
                    return {"ok": False, "error": "无效的数字"}
                if picked not in choices:
                    return {"ok": False, "error": "所选数字不在当前候选项中"}
            else:
                if not choices:
                    choices = generate_choices(
                        int(extras.get("current_low", 1)),
                        int(extras.get("current_high", 100)),
                        int(extras.get("choices_count", 6) or 6),
                        rng=self._rng,
                    )
                if force_by_teacher and number in choices and not auto:
                    picked = int(number)
                else:
                    picked = int(self._rng.choice(choices))

            self._cancel_timer_locked(sid)

            actor_id = cur_did
            players_raw = extras.get("players") if isinstance(extras.get("players"), dict) else {}
            players_copy: Dict[str, dict] = {
                str(k): dict(v) if isinstance(v, dict) else {"id": str(k), "name": str(k)}
                for k, v in players_raw.items()
            }
            if actor_id not in players_copy:
                players_copy[actor_id] = {"id": actor_id, "name": actor_id, "avatar_file_id": "", "picked_in_round": False}
            actor_name = str(players_copy[actor_id].get("name") or actor_id)

            bomb = int(extras["bomb"])
            min_val = int(extras.get("min_val", 1))
            max_val = int(extras.get("max_val", 100))
            low_before = int(extras.get("current_low", min_val))
            high_before = int(extras.get("current_high", max_val))
            cur_round = int(extras.get("round_no") or 1)

            hit = (picked == bomb)
            if hit:
                low_after = picked
                high_after = picked
                result_kind = "boom"
            elif picked < bomb:
                low_after = min(high_before, picked + 1)
                high_after = high_before
                result_kind = "safe"
            else:
                low_after = low_before
                high_after = max(low_before, picked - 1)
                result_kind = "safe"

            move = {
                "turn_no": cur_turn,
                "round_no": cur_round,
                "device_id": actor_id,
                "name": actor_name,
                "number": picked,
                "result": result_kind,
                "low_before": low_before,
                "high_before": high_before,
                "low_after": low_after,
                "high_after": high_after,
                "auto": bool(auto or force_by_teacher),
                "auto_reason": str(auto_reason or ("teacher" if force_by_teacher else "")),
                "created_at": now_iso_ms(),
            }
            moves = list(extras.get("moves") or [])
            moves.append(move)
            if len(moves) > _MAX_MOVES_HISTORY:
                moves = moves[-_MAX_MOVES_HISTORY:]

            players_copy[actor_id]["picked_in_round"] = True
            danger_level, is_final_trap = compute_danger_level(min_val, max_val, low_after, high_after)

            extras = dict(extras)
            extras["players"] = players_copy
            extras["moves"] = moves
            extras["last_move"] = move
            extras["current_low"] = low_after
            extras["current_high"] = high_after
            extras["danger_level"] = danger_level
            extras["is_final_trap"] = is_final_trap

            player_ids = [str(x) for x in (extras.get("player_ids") or list(players_copy.keys())) if str(x)]
            extras["player_ids"] = player_ids

            if hit:
                now_s = now_iso()
                extras["exploded"] = True
                extras["exploded_device_id"] = actor_id
                extras["exploded_name"] = actor_name
                extras["exploded_number"] = bomb
                extras["bomb_revealed"] = True
                extras["current_choices"] = []
                extras["turn_expires_at"] = ""
                extras["current_player_offline"] = False

                await run_db(
                    update_number_bomb_session,
                    sid,
                    extras=extras,
                    status="closed",
                    winner_device_id=actor_id,
                    winner_at=now_s,
                    closed_at=now_s,
                )
                payload = build_student_payload(sid, srow.title, "closed", extras)
                await self._broadcast_to_players(player_ids, "number_bomb_end", payload)
                await self._notify_teacher(sid)
                if not getattr(lock, "_waiters", None):
                    self._locks.pop(sid, None)
                return {
                    "ok": True,
                    "exploded": True,
                    "number": picked,
                    "turn_no": cur_turn,
                    "bomb": bomb,
                    "exploded_device_id": actor_id,
                }

            turn_order = [str(x) for x in (extras.get("turn_order") or player_ids) if str(x)]
            if not turn_order:
                turn_order = list(player_ids)
            next_idx = int(extras.get("turn_index") or 0) + 1
            next_round = cur_round
            if next_idx >= len(turn_order):
                next_round += 1
                next_idx = 0
                turn_order = shuffle_round_order(player_ids, last_device_id=actor_id, rng=self._rng)
                for pdict in players_copy.values():
                    pdict["picked_in_round"] = False

            next_did = turn_order[next_idx]
            next_turn_no = cur_turn + 1
            choices_cnt = int(extras.get("choices_count", 6) or 6)
            next_choices = generate_choices(low_after, high_after, choices_cnt, rng=self._rng)
            next_offline = not _is_device_online(next_did)
            all_offline = not any(_is_device_online(d) for d in player_ids)
            timeout_sec = int(extras.get("turn_timeout_sec", 12) or 12)
            delay_sec = self._compute_turn_delay(
                timeout_sec,
                next_offline=next_offline,
                all_offline=all_offline,
                auto=bool(auto),
            )
            turn_started_at = now_iso_ms()
            turn_expires_at = (datetime.now() + timedelta(seconds=delay_sec)).isoformat(timespec="milliseconds")

            extras["round_no"] = next_round
            extras["turn_no"] = next_turn_no
            extras["turn_index"] = next_idx
            extras["turn_order"] = turn_order
            extras["current_device_id"] = next_did
            extras["current_choices"] = next_choices
            extras["turn_started_at"] = turn_started_at
            extras["turn_expires_at"] = turn_expires_at
            extras["current_player_offline"] = next_offline

            await run_db(update_number_bomb_session, sid, extras=extras)
            payload = build_student_payload(sid, srow.title, "active", extras)
            await self._broadcast_to_players(player_ids, "number_bomb_state", payload)

            next_auto_reason = "offline" if next_offline else "timeout"
            self._schedule_timer_locked(sid, next_turn_no, delay_sec, next_auto_reason)
            await self._notify_teacher(sid)
            return {
                "ok": True,
                "exploded": False,
                "number": picked,
                "turn_no": cur_turn,
                "next_turn_no": next_turn_no,
            }

    async def get_sync_payload_for_device(self, device_id: str) -> Optional[dict]:
        """Return latest active Number Bomb payload for reconnect sync, refreshing offline grace if needed."""
        did = str(device_id or "").strip()
        if not did:
            return None
        sessions = await run_db(list_active_number_bomb_sessions)
        for s in sessions:
            extras = _json_loads_dict(s.extras_json)
            player_ids = [str(x) for x in (extras.get("player_ids") or _json_loads_list(s.target_device_ids_json)) if str(x)]
            if did not in player_ids:
                continue

            sid = int(s.id)
            if str(extras.get("current_device_id") or "") == did and bool(extras.get("current_player_offline")):
                lock = self._lock_for(sid)
                async with lock:
                    fresh = await run_db(get_classroom_interaction_session, sid)
                    if fresh is None or fresh.status != "active":
                        continue
                    fresh_extras = _json_loads_dict(fresh.extras_json)
                    if str(fresh_extras.get("current_device_id") or "") == did and bool(fresh_extras.get("current_player_offline")):
                        timeout_sec = int(fresh_extras.get("turn_timeout_sec", 12) or 12)
                        fresh_extras["current_player_offline"] = False
                        fresh_extras["turn_expires_at"] = (
                            datetime.now() + timedelta(seconds=timeout_sec)
                        ).isoformat(timespec="milliseconds")
                        await run_db(update_number_bomb_session, sid, extras=fresh_extras)
                        self._schedule_timer_locked(sid, int(fresh_extras.get("turn_no") or 1), float(timeout_sec), "timeout")
                        other_ids = [p for p in player_ids if p != did]
                        if other_ids:
                            await self._broadcast_to_players(
                                other_ids,
                                "number_bomb_state",
                                build_student_payload(sid, fresh.title, "active", fresh_extras),
                            )
                        await self._notify_teacher(sid)
                    return build_student_payload(sid, fresh.title, fresh.status, fresh_extras, my_device_id=did)

            return build_student_payload(sid, s.title, s.status, extras, my_device_id=did)
        return None

    async def cancel_session(self, session_id: int) -> None:
        sid = int(session_id)
        lock = self._locks.get(sid)
        if lock is not None:
            async with lock:
                self._cancel_timer_locked(sid)
                if not getattr(lock, "_waiters", None):
                    self._locks.pop(sid, None)
        else:
            self._cancel_timer_locked(sid)

    async def shutdown(self) -> None:
        for sid in list(self._timers.keys()):
            self._cancel_timer_locked(sid)
        self._timers.clear()
        self._locks.clear()


number_bomb_manager = NumberBombManager()

"""Check-in / check-out verification, gesture normalization, and force-mode helpers."""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Iterable

VALID_CHECKIN_MODES = ("none", "password", "passcode", "gesture")
VALID_CHECKOUT_MODES = ("button", "password", "passcode", "gesture")
VALID_CHECKOUT_TRIGGERS = ("manual", "auto")

# Standard 3x3 pattern-lock skipped midpoints (1..9 row-major):
#   1 2 3
#   4 5 6
#   7 8 9
_GESTURE_MIDPOINTS: dict[tuple[int, int], int] = {
    (1, 3): 2, (3, 1): 2,
    (4, 6): 5, (6, 4): 5,
    (7, 9): 8, (9, 7): 8,
    (1, 7): 4, (7, 1): 4,
    (2, 8): 5, (8, 2): 5,
    (3, 9): 6, (9, 3): 6,
    (1, 9): 5, (9, 1): 5,
    (3, 7): 5, (7, 3): 5,
}


def normalize_checkin_mode(mode: str | None, require_password: bool = True) -> str:
    raw = str(mode or "").strip().lower()
    if not raw:
        return "password" if require_password else "none"
    if raw not in VALID_CHECKIN_MODES:
        raise ValueError(f"不支持的签到验证方式: {raw}")
    return raw


def normalize_checkout_mode(mode: str | None) -> str:
    raw = str(mode or "").strip().lower() or "button"
    if raw not in VALID_CHECKOUT_MODES:
        raise ValueError(f"不支持的签退验证方式: {raw}")
    return raw


def normalize_checkout_trigger(trigger: str | None) -> str:
    raw = str(trigger or "").strip().lower() or "manual"
    if raw not in VALID_CHECKOUT_TRIGGERS:
        raise ValueError(f"不支持的签退触发方式: {raw}")
    return raw


def normalize_gesture_pattern(raw: str | Iterable[int] | None, *, min_nodes: int = 4) -> str:
    """Parse and canonicalize a 3x3 gesture pattern into '1-2-3-6-9'.

    Accepts '1-2-3-6-9', '1,2,3,6,9', '12369', or a list/tuple of ints 1..9.
    Expands unvisited standard skipped midpoints and rejects duplicate/invalid nodes.
    """
    tokens: list[int] = []
    if raw is None:
        raise ValueError("请绘制九宫格手势图案")
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ValueError("请绘制九宫格手势图案")
        if any(sep in text for sep in ("-", ",", " ", ";")):
            parts = [p for p in text.replace(",", "-").replace(" ", "-").replace(";", "-").split("-") if p]
        else:
            parts = list(text)
        for p in parts:
            if not p.isdigit():
                raise ValueError("九宫格图案格式无效")
            tokens.append(int(p))
    else:
        for item in raw:
            if isinstance(item, bool):
                raise ValueError("九宫格图案格式无效")
            try:
                tokens.append(int(item))
            except Exception as exc:
                raise ValueError("九宫格图案格式无效") from exc

    expanded: list[int] = []
    visited: set[int] = set()
    for node in tokens:
        if node < 1 or node > 9:
            raise ValueError("九宫格节点必须在 1-9 之间")
        if node in visited:
            raise ValueError("九宫格图案不能重复经过同一节点")
        if expanded:
            mid = _GESTURE_MIDPOINTS.get((expanded[-1], node))
            if mid is not None and mid not in visited:
                expanded.append(mid)
                visited.add(mid)
        expanded.append(node)
        visited.add(node)

    if len(expanded) < min_nodes:
        raise ValueError(f"九宫格图案至少需要连接 {min_nodes} 个点")
    if len(expanded) > 9:
        raise ValueError("九宫格图案最多 9 个点")
    return "-".join(str(n) for n in expanded)


def normalize_secret(mode: str, secret: str | Iterable[int] | None, *, required: bool = True) -> str:
    """Validate and normalize a mode-specific secret (passcode / gesture)."""
    m = str(mode or "").strip().lower()
    if m in ("none", "button", "password"):
        return ""
    if m == "passcode":
        text = str(secret or "").strip()
        if not text:
            if required:
                raise ValueError("请输入自定义口令/暗号")
            return ""
        if len(text) > 64:
            raise ValueError("口令长度不能超过 64 个字符")
        return text
    if m == "gesture":
        if not required and (secret is None or (isinstance(secret, str) and not secret.strip())):
            return ""
        return normalize_gesture_pattern(secret)
    raise ValueError(f"不支持的验证方式: {m}")


def verify_passcode(submitted: str, expected: str) -> bool:
    sub = str(submitted or "").strip().casefold()
    exp = str(expected or "").strip().casefold()
    if not sub or not exp:
        return False
    return hmac.compare_digest(sub.encode("utf-8"), exp.encode("utf-8"))


def verify_gesture(submitted: str | Iterable[int] | None, expected: str) -> bool:
    try:
        sub = normalize_gesture_pattern(submitted)
        exp = normalize_gesture_pattern(expected)
    except ValueError:
        return False
    return hmac.compare_digest(sub.encode("utf-8"), exp.encode("utf-8"))


def compute_emergency_hash(session_id: int, code: str) -> str:
    clean = str(code or "").strip()
    if not clean or int(session_id or 0) <= 0:
        return ""
    payload = f"fc:{int(session_id)}:{clean}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def session_checkin_mode(session: dict) -> str:
    raw = str(session.get("checkin_mode") or "").strip().lower()
    if raw in VALID_CHECKIN_MODES:
        return raw
    return "password" if bool(int(session.get("require_password", 1) or 0)) else "none"


def session_checkout_mode(session: dict) -> str:
    raw = str(session.get("checkout_mode") or "").strip().lower()
    if raw in VALID_CHECKOUT_MODES:
        return raw
    return "button"


def parse_exempt_device_ids(session: dict) -> set[str]:
    raw = session.get("force_exempt_device_ids_json", "[]")
    try:
        data = json.loads(raw or "[]")
        if isinstance(data, list):
            return {str(x).strip() for x in data if str(x or "").strip()}
    except Exception:
        pass
    return set()


def is_device_force_active(session: dict, device_id: str, *, for_checkout: bool = False) -> bool:
    flag_key = "checkout_force" if for_checkout else "force_checkin"
    if not bool(int(session.get(flag_key, 0) or 0)):
        return False
    did = str(device_id or "").strip()
    if did and did in parse_exempt_device_ids(session):
        return False
    return True


def build_checkin_command_data(session: dict, *, device_id: str = "") -> dict:
    """Build safe class_checkin_start payload (never includes plaintext secrets)."""
    sid = int(session.get("id", 0) or 0)
    mode = session_checkin_mode(session)
    force = is_device_force_active(session, device_id, for_checkout=False)
    interval = max(1, min(30, int(session.get("force_topmost_interval_sec", 3) or 3)))
    late_min = max(0, int(session.get("late_after_min", 0) or 0))
    emergency_hash = compute_emergency_hash(sid, str(session.get("force_emergency_code") or ""))
    return {
        "session_id": sid,
        "title": str(session.get("title", "") or ""),
        "class_name": str(session.get("class_name", "") or ""),
        "started_at": str(session.get("started_at", "") or session.get("created_at", "") or ""),
        "expires_at": str(session.get("expires_at", "") or ""),
        "require_password": mode == "password",
        "checkin_mode": mode,
        "late_after_min": late_min,
        "force_checkin": force,
        "force_topmost_interval_sec": interval,
        "force_emergency_hash": emergency_hash,
    }


def build_checkout_command_data(
    session: dict,
    *,
    device_id: str = "",
    student_id: str = "",
    student_name: str = "",
) -> dict:
    """Build safe class_checkout_start payload (never includes plaintext secrets)."""
    sid = int(session.get("id", 0) or 0)
    mode = session_checkout_mode(session)
    force = is_device_force_active(session, device_id, for_checkout=True)
    interval = max(1, min(30, int(session.get("force_topmost_interval_sec", 3) or 3)))
    emergency_hash = compute_emergency_hash(sid, str(session.get("force_emergency_code") or ""))
    return {
        "session_id": sid,
        "title": str(session.get("title", "") or ""),
        "class_name": str(session.get("class_name", "") or ""),
        "expires_at": str(session.get("expires_at", "") or ""),
        "checkout_mode": mode,
        "student_id": str(student_id or ""),
        "student_name": str(student_name or ""),
        "force_checkin": force,
        "force_topmost_interval_sec": interval,
        "force_emergency_hash": emergency_hash,
    }

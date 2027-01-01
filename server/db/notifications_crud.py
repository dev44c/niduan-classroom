"""管理端全局通知中心 7 天历史存储与按账号/权限/范围过滤查询。"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Optional

from .models import get_db

logger = logging.getLogger("server.notifications")

RETENTION_DAYS = 7
RETENTION_MS = RETENTION_DAYS * 24 * 60 * 60 * 1000
_PRUNE_INTERVAL_SEC = 600.0
_last_prune_mono = 0.0

_RESOURCE_LABELS = {
    "cpu": "CPU",
    "memory": "内存",
    "disk_space": "磁盘空间",
    "disk_io": "磁盘读写",
}

_SYNTHETIC_DEVICE_PREFIXES = (
    "system:",
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _clamp_str(val: Any, max_len: int) -> str:
    s = str(val or "").strip()
    return s[:max_len] if len(s) > max_len else s


def _json_dumps_safe(obj: Any, max_len: int) -> str:
    if obj is None:
        return ""
    try:
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        return ""
    if len(raw) > max_len:
        return ""
    return raw


def _json_loads_dict(raw: str) -> Optional[dict]:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _fmt_mb(mb: Any) -> str:
    try:
        v = float(mb or 0)
    except (TypeError, ValueError):
        v = 0.0
    if v >= 1024:
        return f"{v / 1024:.1f} GB"
    return f"{round(v)} MB"


def compose_resource_alert_title(device_name: str, resource: str, level: str) -> str:
    label = _RESOURCE_LABELS.get(resource, resource or "资源")
    suffix = "告急" if level == "critical" else "紧张"
    return f"{device_name} {label}{suffix}"


def compose_resource_alert_body(
    resource: str,
    level: str,
    metrics: Optional[dict] = None,
    top_processes: Optional[list] = None,
) -> str:
    m = metrics if isinstance(metrics, dict) else {}
    if resource == "cpu":
        head = f"CPU 占用 {m.get('usage_pct', '?')}%"
    elif resource == "memory":
        head = f"可用内存仅 {_fmt_mb(m.get('available_mb'))} / {_fmt_mb(m.get('total_mb'))}"
        if m.get("usage_pct") is not None:
            head += f"（已用 {m.get('usage_pct')}%）"
    elif resource == "disk_space":
        drive = f"({m['drive']})" if m.get("drive") else ""
        head = f"磁盘{drive}剩余仅 {m.get('free_gb', '?')} GB / {m.get('total_gb', '?')} GB"
    elif resource == "disk_io":
        head = f"磁盘读写 {m.get('total_mb_s', '?')} MB/s"
    else:
        head = "资源使用异常"

    procs = top_processes if isinstance(top_processes, list) else []
    if resource != "disk_space" and procs:
        parts = []
        for p in procs[:2]:
            if isinstance(p, dict) and p.get("name"):
                parts.append(f"{p['name']} ({p.get('value', '')}{p.get('unit', '')})")
        if parts:
            return f"{head} · 主要进程：{'、'.join(parts)}"
    return head


def prune_expired_notifications(now_ms: Optional[int] = None) -> int:
    """清理超过 7 天的通知记录及孤儿已读记录。"""
    ts = _now_ms() if now_ms is None else int(now_ms)
    cutoff_ms = ts - RETENTION_MS
    with get_db() as conn:
        cur = conn.execute(
            "DELETE FROM admin_notifications WHERE created_at_ms < ?",
            (cutoff_ms,),
        )
        conn.execute(
            "DELETE FROM admin_notification_reads "
            "WHERE notification_id NOT IN (SELECT id FROM admin_notifications)"
        )
        conn.commit()
        return int(cur.rowcount or 0)


def _maybe_prune(now_ms: int) -> None:
    global _last_prune_mono
    mono = time.monotonic()
    if mono - _last_prune_mono < _PRUNE_INTERVAL_SEC:
        return
    _last_prune_mono = mono
    try:
        prune_expired_notifications(now_ms)
    except Exception:
        logger.debug("prune_expired_notifications failed", exc_info=True)


def create_admin_notification(
    *,
    kind: str,
    severity: str = "info",
    title: str = "",
    body: str = "",
    device_id: str = "",
    device_name: str = "",
    event_id: Optional[int] = None,
    resource: str = "",
    target_username: str = "",
    admin_only: bool = False,
    required_feature: str = "",
    route: Optional[dict] = None,
    meta: Optional[dict] = None,
    created_at_ms: Optional[int] = None,
) -> dict:
    """写入一条管理端通知历史记录并返回入库结果。"""
    ts = _now_ms() if created_at_ms is None else int(created_at_ms)
    sev = severity if severity in ("info", "warning", "critical", "success") else "info"
    ev_id: Optional[int] = None
    if event_id is not None:
        try:
            iv = int(event_id)
            if iv > 0:
                ev_id = iv
        except (TypeError, ValueError):
            ev_id = None

    row_kind = _clamp_str(kind, 48)
    row_title = _clamp_str(title, 160)
    row_body = _clamp_str(body, 600)
    row_dev_id = _clamp_str(device_id, 128)
    row_dev_name = _clamp_str(device_name, 128)
    row_res = _clamp_str(resource, 48)
    row_target = _clamp_str(target_username, 128)
    row_feat = _clamp_str(required_feature, 160)
    route_json = _json_dumps_safe(route, 1024)
    meta_json = _json_dumps_safe(meta, 16384)

    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO admin_notifications (
                kind, severity, title, body,
                device_id, device_name, event_id, resource,
                target_username, admin_only, required_feature,
                route_json, meta_json, created_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row_kind, sev, row_title, row_body,
                row_dev_id, row_dev_name, ev_id, row_res,
                row_target, 1 if admin_only else 0, row_feat,
                route_json, meta_json, ts,
            ),
        )
        nid = int(cur.lastrowid or 0)
        conn.commit()

    _maybe_prune(ts)
    return {
        "id": nid,
        "kind": row_kind,
        "severity": sev,
        "title": row_title,
        "body": row_body,
        "device_id": row_dev_id,
        "device_name": row_dev_name,
        "event_id": ev_id,
        "resource": row_res,
        "route": route,
        "meta": meta,
        "created_at_ms": ts,
    }


def record_admin_notification_safe(**kwargs: Any) -> Optional[int]:
    """容错入库：写历史失败不阻断实时 WebSocket 广播。"""
    try:
        res = create_admin_notification(**kwargs)
        nid = int(res.get("id") or 0)
        return nid if nid > 0 else None
    except Exception:
        logger.debug("record_admin_notification_safe failed", exc_info=True)
        return None


def _effective_features_set_sync(current_user: dict) -> set[str]:
    """实时有效功能集（社区版单管理员模型）。"""
    from ..license_guard import effective_license_state

    role = str(current_user.get("role") or "").lower()
    if role != "admin":
        return set()
    state = effective_license_state()
    if not state.get("licensed") or state.get("maintenance_mode"):
        return set()
    return {str(f) for f in (state.get("effective_features") or []) if str(f)}


def _is_synthetic_device_id(device_id: str) -> bool:
    return any(device_id.startswith(p) for p in _SYNTHETIC_DEVICE_PREFIXES)


def list_admin_notifications_for_user(
    current_user: dict,
    *,
    days: int = RETENTION_DAYS,
    limit: int = 200,
    now_ms: Optional[int] = None,
) -> dict:
    """按当前用户身份、功能许可及个人清空水位返回近 7 天通知。"""
    clamped_days = max(1, min(RETENTION_DAYS, int(days or RETENTION_DAYS)))
    clamped_limit = max(1, min(300, int(limit or 200)))
    ts = _now_ms() if now_ms is None else int(now_ms)

    role = str(current_user.get("role") or "").lower()
    username = str(current_user.get("sub") or "").strip()
    raw_uid = current_user.get("user_id")
    if role != "admin" or raw_uid is None:
        return {
            "ok": True,
            "items": [],
            "retention_days": RETENTION_DAYS,
            "cleared_before_ms": 0,
        }
    uid = int(raw_uid)
    is_admin = True

    _maybe_prune(ts)
    retention_cutoff_ms = ts - clamped_days * 24 * 60 * 60 * 1000

    with get_db() as conn:
        st = conn.execute(
            "SELECT cleared_before_id, read_all_before_id, cleared_before_ms, read_all_before_ms "
            "FROM admin_notification_user_state WHERE user_id=?",
            (uid,),
        ).fetchone()
        cleared_before_id = int(st["cleared_before_id"] or 0) if st else 0
        read_all_before_id = int(st["read_all_before_id"] or 0) if st else 0
        cleared_before_ms = int(st["cleared_before_ms"] or 0) if st else 0
        read_all_before_ms = int(st["read_all_before_ms"] or 0) if st else 0

        read_rows = conn.execute(
            "SELECT notification_id FROM admin_notification_reads WHERE user_id=?",
            (uid,),
        ).fetchall()
        read_ids = {int(r["notification_id"]) for r in read_rows}

    effective_feats = _effective_features_set_sync(current_user)

    items: list[dict] = []
    batch_size = max(100, min(clamped_limit * 2, 250))
    max_batches = 24
    cursor_id: Optional[int] = None

    with get_db() as conn:
        for _ in range(max_batches):
            if len(items) >= clamped_limit:
                break
            where_parts = ["created_at_ms >= ?", "id > ?"]
            params: list[Any] = [retention_cutoff_ms, cleared_before_id]
            if cursor_id is not None:
                where_parts.append("id < ?")
                params.append(cursor_id)
            params.append(batch_size)
            sql = (
                "SELECT id, kind, severity, title, body, "
                "device_id, device_name, event_id, resource, "
                "target_username, admin_only, required_feature, "
                "route_json, meta_json, created_at_ms "
                f"FROM admin_notifications WHERE {' AND '.join(where_parts)} "
                "ORDER BY id DESC LIMIT ?"
            )
            rows = conn.execute(sql, params).fetchall()
            if not rows:
                break
            cursor_id = int(rows[-1]["id"])

            for r in rows:
                if len(items) >= clamped_limit:
                    break
                kind = str(r["kind"] or "")
                if int(r["admin_only"] or 0) and not is_admin:
                    continue

                req_feat_raw = str(r["required_feature"] or "").strip()
                if req_feat_raw:
                    req_keys = [k.strip() for k in req_feat_raw.split(",") if k.strip()]
                    if any(k not in effective_feats for k in req_keys):
                        continue

                meta = _json_loads_dict(str(r["meta_json"] or ""))
                route = _json_loads_dict(str(r["route_json"] or ""))
                target_user = str(r["target_username"] or "").strip()
                dev_id = str(r["device_id"] or "").strip()

                if target_user and target_user != username:
                    continue

                nid = int(r["id"])
                created_at_ms = int(r["created_at_ms"] or 0)
                is_read = (
                    (nid in read_ids)
                    or (read_all_before_id > 0 and nid <= read_all_before_id)
                    or (read_all_before_id == 0 and read_all_before_ms > 0 and created_at_ms <= read_all_before_ms)
                )

                items.append(
                    {
                        "id": nid,
                        "kind": kind,
                        "severity": str(r["severity"] or "info"),
                        "title": str(r["title"] or ""),
                        "body": str(r["body"] or ""),
                        "device_id": dev_id,
                        "device_name": str(r["device_name"] or ""),
                        "event_id": int(r["event_id"]) if r["event_id"] is not None else None,
                        "resource": str(r["resource"] or ""),
                        "route": route,
                        "meta": meta,
                        "created_at_ms": created_at_ms,
                        "read": is_read,
                    }
                )

            if len(rows) < batch_size:
                break

    items.sort(key=lambda x: (x["created_at_ms"], x["id"]), reverse=True)
    return {
        "ok": True,
        "items": items,
        "retention_days": RETENTION_DAYS,
        "cleared_before_id": cleared_before_id,
        "cleared_before_ms": cleared_before_ms,
    }


def mark_notification_read(user_id: int, notification_id: int, now_ms: Optional[int] = None) -> bool:
    """将单条通知标记为当前用户已读。"""
    return mark_notifications_read_batch(user_id, [notification_id], now_ms=now_ms) > 0


def mark_notifications_read_batch(
    user_id: int,
    notification_ids: list[int],
    now_ms: Optional[int] = None,
) -> int:
    """批量将多条通知标记为当前用户已读（仅记录真实存在的 ID）。"""
    clean_ids: list[int] = []
    seen: set[int] = set()
    for raw in notification_ids or []:
        try:
            nid = int(raw)
        except (TypeError, ValueError):
            continue
        if nid > 0 and nid not in seen:
            seen.add(nid)
            clean_ids.append(nid)
            if len(clean_ids) >= 200:
                break
    if not clean_ids:
        return 0
    ts = _now_ms() if now_ms is None else int(now_ms)
    uid = int(user_id)
    with get_db() as conn:
        ph = ",".join("?" * len(clean_ids))
        existing_rows = conn.execute(
            f"SELECT id FROM admin_notifications WHERE id IN ({ph})",
            clean_ids,
        ).fetchall()
        existing_ids = [int(r["id"]) for r in existing_rows]
        if not existing_ids:
            return 0
        conn.executemany(
            "INSERT OR IGNORE INTO admin_notification_reads(user_id, notification_id, read_at_ms) "
            "VALUES (?, ?, ?)",
            [(uid, nid, ts) for nid in existing_ids],
        )
        conn.commit()
    return len(existing_ids)


def mark_all_notifications_read(user_id: int, now_ms: Optional[int] = None) -> int:
    """将当前用户截止此刻的全部通知标记为已读（使用单调 ID 水位抗同毫秒与时钟回拨）。"""
    ts = _now_ms() if now_ms is None else int(now_ms)
    uid = int(user_id)
    with get_db() as conn:
        row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM admin_notifications").fetchone()
        max_id = int(row["max_id"] or 0) if row else 0
        conn.execute(
            """
            INSERT INTO admin_notification_user_state(
                user_id, cleared_before_id, read_all_before_id,
                cleared_before_ms, read_all_before_ms, updated_at_ms
            ) VALUES (?, 0, ?, 0, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                read_all_before_id = MAX(read_all_before_id, excluded.read_all_before_id),
                read_all_before_ms = MAX(read_all_before_ms, excluded.read_all_before_ms),
                updated_at_ms = excluded.updated_at_ms
            """,
            (uid, max_id, ts, ts),
        )
        conn.commit()
    return ts


def clear_user_notifications(user_id: int, now_ms: Optional[int] = None) -> int:
    """清空当前用户的历史通知视图（推进单调 ID 水位，不影响其他账号且不误吞同毫秒后续新通知）。"""
    ts = _now_ms() if now_ms is None else int(now_ms)
    uid = int(user_id)
    with get_db() as conn:
        row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM admin_notifications").fetchone()
        max_id = int(row["max_id"] or 0) if row else 0
        conn.execute(
            """
            INSERT INTO admin_notification_user_state(
                user_id, cleared_before_id, read_all_before_id,
                cleared_before_ms, read_all_before_ms, updated_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                cleared_before_id = MAX(cleared_before_id, excluded.cleared_before_id),
                read_all_before_id = MAX(read_all_before_id, excluded.read_all_before_id),
                cleared_before_ms = MAX(cleared_before_ms, excluded.cleared_before_ms),
                read_all_before_ms = MAX(read_all_before_ms, excluded.read_all_before_ms),
                updated_at_ms = excluded.updated_at_ms
            """,
            (uid, max_id, max_id, ts, ts, ts),
        )
        conn.execute("DELETE FROM admin_notification_reads WHERE user_id=?", (uid,))
        conn.commit()
    return ts

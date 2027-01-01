"""数据库操作"""


from datetime import datetime, timedelta, timezone


from typing import List, Optional, Dict, Any, TypedDict


import hashlib


from contextlib import nullcontext


import json


import logging


import sqlite3


import secrets


import time


import uuid


from pydantic import ValidationError


_logger = logging.getLogger("server.db.crud")


_SERVER_INSTANCE_ID_KEY = "ce_server_instance_id"


def _get_or_create_server_instance_id(conn: sqlite3.Connection) -> str:
    row = conn.execute(
        "SELECT value FROM classroom_app_policy_settings WHERE key=?",
        (_SERVER_INSTANCE_ID_KEY,),
    ).fetchone()
    if row and row[0]:
        return str(row[0])
    value = str(uuid.uuid4())
    conn.execute(
        "INSERT OR REPLACE INTO classroom_app_policy_settings(key,value,updated_at) VALUES(?,?,?)",
        (_SERVER_INSTANCE_ID_KEY, value, datetime.now(timezone.utc).isoformat()),
    )
    return value


from .models import (
    get_db,
    Device,
    User,
    SyncLog,
    AnnounceBatch,
    AnnounceReceipt,
    DeviceGroup,
    AuditLog,
    ClassroomAppPolicy,
    ClassroomInteractionSession,
    ClassroomInteractionResponse,
    AppPolicyTemplate,
    AppPolicySchedule,
    AppPolicyEnforcementLog,
    ClassroomAppPolicyKeyword,
)


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def now_iso_ms() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


_DEVICE_SELECT_SQL = """
SELECT
    d.id,
    d.name,
    d.ip,
    d.status,
    d.last_seen,
    d.created_at,
    d.group_id,
    COALESCE(g.name, d.group_name, '') AS group_name,
    d.os_info,
    d.extra,
    d.lan_ip,
    d.is_bigscreen,
    d.wol_targets
FROM devices d
LEFT JOIN device_groups g ON g.id = d.group_id
"""


def create_device(device_id: str, name: str, ip: str, os_info: str = "", group_name: str = "", lan_ip: str = "",
                  wol_targets: str = "") -> Device:
    with get_db() as conn:
        now = now_iso()
        group_id = None
        if isinstance(group_name, str) and group_name.strip():
            group_name = group_name.strip()
            row = conn.execute("SELECT id FROM device_groups WHERE name=?", (group_name,)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO device_groups(name, created_at, updated_at) VALUES(?,?,?)",
                    (group_name, now, now),
                )
                row = conn.execute("SELECT id FROM device_groups WHERE name=?", (group_name,)).fetchone()
            group_id = int(row["id"]) if row else None
        # lan_ip / wol_targets 为空时不要覆盖已有值（客户端可能临时取不到主网卡信息）
        conn.execute(
            """INSERT INTO devices (id, name, ip, status, last_seen, created_at, group_id, group_name, os_info, lan_ip, wol_targets)
               VALUES (?, ?, ?, 'online', ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                   name=excluded.name, ip=excluded.ip, status='online',
                   last_seen=excluded.last_seen, os_info=excluded.os_info,
                   lan_ip=CASE WHEN excluded.lan_ip != '' THEN excluded.lan_ip ELSE devices.lan_ip END,
                   wol_targets=CASE WHEN excluded.wol_targets != '' THEN excluded.wol_targets ELSE devices.wol_targets END""",
            (device_id, name, ip, now, now, group_id, group_name, os_info, lan_ip, wol_targets or "")
        )
        conn.commit()
        return get_device(device_id)


def get_device(device_id: str) -> Optional[Device]:
    with get_db() as conn:
        row = conn.execute(_DEVICE_SELECT_SQL + " WHERE d.id=?", (device_id,)).fetchone()
        if row:
            return Device(**dict(row))
        return None


def get_device_wol_rows(device_ids: Optional[List[str]] = None) -> List[dict]:
    """网络唤醒用:返回 [{id, is_bigscreen, wol_targets}]。device_ids=None 表示全部设备。"""
    with get_db() as conn:
        if device_ids is None:
            rows = conn.execute("SELECT id, is_bigscreen, wol_targets FROM devices").fetchall()
        else:
            ids = [str(d) for d in device_ids if str(d or "").strip()]
            rows = []
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                ph = ",".join("?" * len(chunk))
                rows.extend(conn.execute(
                    f"SELECT id, is_bigscreen, wol_targets FROM devices WHERE id IN ({ph})", chunk
                ).fetchall())
        return [
            {"id": r["id"], "is_bigscreen": int(r["is_bigscreen"] or 0), "wol_targets": r["wol_targets"] or ""}
            for r in rows
        ]


def get_all_devices() -> List[Device]:
    with get_db() as conn:
        rows = conn.execute(_DEVICE_SELECT_SQL + " ORDER BY d.status DESC, d.name ASC").fetchall()
        return [Device(**dict(row)) for row in rows]


def get_all_device_ids() -> List[str]:
    with get_db() as conn:
        rows = conn.execute("SELECT id FROM devices").fetchall()
        return [str(r["id"]) for r in rows]


def get_device_ids_by_group_ids(group_ids: List[int]) -> List[str]:
    if not group_ids:
        return []
    cleaned = []
    seen = set()
    for gid in group_ids:
        try:
            value = int(gid)
        except Exception:
            continue
        if value <= 0 or value in seen:
            continue
        seen.add(value)
        cleaned.append(value)
    if not cleaned:
        return []

    placeholders = ",".join(["?"] * len(cleaned))
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT id FROM devices WHERE group_id IN ({placeholders})",
            tuple(cleaned),
        ).fetchall()
        return [str(row["id"]) for row in rows]


def get_device_counts_by_group() -> dict:
    """一次聚合查出每个班级(device_group)的设备数, 免去逐班 N+1。

    返回 {group_id: count}; group_id 为 NULL 的设备不计入。
    """
    with get_db() as conn:
        rows = conn.execute(
            "SELECT group_id, COUNT(*) AS n FROM devices "
            "WHERE group_id IS NOT NULL GROUP BY group_id"
        ).fetchall()
        return {int(r["group_id"]): int(r["n"]) for r in rows}


def update_device_status(device_id: str, status: str):
    with get_db() as conn:
        now = now_iso()
        if status == "online":
            conn.execute("UPDATE devices SET status=?, last_seen=? WHERE id=?", (status, now, device_id))
        else:
            conn.execute("UPDATE devices SET status=? WHERE id=?", (status, device_id))
        conn.commit()


_DEVICE_CASCADE_TABLES: List[tuple] = [
    ("file_management_locks", "device_id"),        # 文件/文件夹锁
    ("pending_device_commands", "device_id"),      # 离线待下发命令队列
    ("file_dispatch_device_status", "device_id"),  # 文件下发的逐设备状态
    ("app_policy_compliance_snapshots", "device_id"),  # 应用管控合规快照
    ("sync_logs", "device_id"),                    # 同步日志
]


def _delete_device_with_conn(conn: sqlite3.Connection, device_id: str) -> None:
    """删除设备主记录及瞬时设备态；历史考勤绑定刻意保留。"""
    _advance_binding_revision(conn, device_id)
    for table, col in _DEVICE_CASCADE_TABLES:
        try:
            conn.execute(f"DELETE FROM {table} WHERE {col}=?", (device_id,))
        except sqlite3.OperationalError:
            # 旧库可能缺少该表，跳过即可（其余清理与设备主记录删除照常进行）
            pass
    # 三层管控策略的 device 层孤儿行一并清理
    for layer_table in (
        "file_intercept_rules",
        "file_intercept_exceptions",
        "file_control_enable_overrides",
        "classroom_app_policies",
        "classroom_app_policy_keywords",
        "app_policy_enable_overrides",
    ):
        try:
            conn.execute(
                f"DELETE FROM {layer_table} WHERE layer='device' AND target_id=?",
                (str(device_id),),
            )
        except sqlite3.OperationalError:
            pass
    conn.execute("DELETE FROM devices WHERE id=?", (device_id,))


def delete_device(device_id: str):
    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        _delete_device_with_conn(conn, device_id)
        conn.commit()


def find_device_identity_merge_candidate(
    device_name: str,
    *,
    exclude_device_id: str = "",
    require_offline: bool = False,
) -> Optional[str]:
    """按计算机名找「同一台设备换了 device_id」的可合并旧记录。

    机房计算机名通常就是座位号/资产名；换机或本地 device_id 文件丢失后，
    新客户端会以新 id 上线，但 name 不变。仅返回一条候选，调用方据此合并；
    require_offline=True 用于自动合并，避免把两台正在同时在线的同名真机误并。
    """
    name = str(device_name or "").strip().casefold()
    exclude = str(exclude_device_id or "").strip()
    if not name:
        return None
    sql = (
        "SELECT id FROM devices "
        "WHERE id<>? AND LOWER(TRIM(COALESCE(name,'')))=?"
    )
    params: list = [exclude, name]
    if require_offline:
        sql += " AND COALESCE(status,'')<>'online'"
    sql += (
        " ORDER BY CASE WHEN COALESCE(status,'')='online' THEN 0 ELSE 1 END, "
        "COALESCE(NULLIF(last_seen,''), created_at) DESC LIMIT 1"
    )
    with get_db() as conn:
        row = conn.execute(sql, tuple(params)).fetchone()
        return str(row["id"]) if row else None


def merge_device_identity(
    old_device_id: str,
    new_device_id: str,
    *,
    actor: str = "system",
    reason: str = "same hostname",
) -> dict:
    """把旧 device_id 的课堂考勤身份并入新 device_id，并移除旧设备记录。

    只重写课堂考勤链路（session_bindings + class_sessions 目标设备），并把旧设备的
    班级/大屏标记带给新设备；审计日志等历史仍保留原 device_id 作为发生时的证据。
    若活跃课堂里新旧设备分别绑定了不同学生，说明可能是两台同名真机，放弃合并。
    """
    old_id = str(old_device_id or "").strip()
    new_id = str(new_device_id or "").strip()
    if not old_id or not new_id:
        return {"ok": False, "error": "invalid device_id"}
    if old_id == new_id:
        return {"ok": True, "merged": False, "old_device_id": old_id, "new_device_id": new_id}

    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT * FROM devices WHERE id=?", (old_id,)).fetchone()
        if old is None:
            return {"ok": False, "error": "old device not found"}
        new = conn.execute("SELECT * FROM devices WHERE id=?", (new_id,)).fetchone()

        # 活跃课冲突 = 同名可能真是两台机器；不能为了消重把两个学生的现场状态合并。
        conflict = conn.execute(
            """
            SELECT bo.student_id AS old_student, bn.student_id AS new_student
            FROM session_bindings bo
            JOIN session_bindings bn
              ON bn.session_id=bo.session_id AND bn.device_id=?
            JOIN class_sessions cs ON cs.id=bo.session_id AND cs.status='active'
            WHERE bo.device_id=? AND bo.student_id<>bn.student_id
            LIMIT 1
            """,
            (new_id, old_id),
        ).fetchone()
        if conflict:
            return {
                "ok": False,
                "error": "active binding conflict",
                "old_student_id": str(conflict["old_student"] or ""),
                "new_student_id": str(conflict["new_student"] or ""),
            }

        high = conn.execute("SELECT MAX(revision) FROM classroom_binding_revisions WHERE device_id IN (?,?)",(old_id,new_id)).fetchone()[0] or 0
        old_revision = _advance_binding_revision(conn,old_id,floor=int(high))
        new_revision = _advance_binding_revision(conn,new_id,floor=old_revision)
        cur = conn.execute(
            """
            UPDATE session_bindings SET device_id=?
            WHERE device_id=? AND NOT EXISTS (
                SELECT 1 FROM session_bindings nb
                WHERE nb.session_id=session_bindings.session_id AND nb.device_id=?
            )
            """,
            (new_id, old_id, new_id),
        )
        moved_bindings = int(cur.rowcount or 0)

        moved_targets = 0
        target_rows = conn.execute(
            "SELECT id, target_device_ids_json FROM class_sessions "
            "WHERE target_device_ids_json LIKE '%' || ? || '%'",
            (old_id,),
        ).fetchall()
        for row in target_rows:
            ids = [new_id if str(x) == old_id else str(x)
                   for x in _json_loads_list(str(row["target_device_ids_json"] or "[]"))]
            deduped = list(dict.fromkeys(x for x in ids if x))
            if deduped != _json_loads_list(str(row["target_device_ids_json"] or "[]")):
                conn.execute(
                    "UPDATE class_sessions SET target_device_ids_json=? WHERE id=?",
                    (_json_dumps(deduped), int(row["id"])),
                )
                moved_targets += 1

        if new is not None:
            # 新记录已经存在：只补旧记录上的归属信息，避免换机后掉班。
            conn.execute(
                """
                UPDATE devices SET
                    group_id=COALESCE(group_id, ?),
                    group_name=CASE WHEN TRIM(COALESCE(group_name,''))='' THEN ? ELSE group_name END,
                    is_bigscreen=CASE WHEN COALESCE(?,0)=1 THEN 1 ELSE COALESCE(is_bigscreen,0) END
                WHERE id=?
                """,
                (old["group_id"], str(old["group_name"] or ""), int(old["is_bigscreen"] or 0), new_id),
            )
            _delete_device_with_conn(conn, old_id)
        else:
            conn.execute("UPDATE devices SET id=? WHERE id=?", (new_id, old_id))

        conn.execute("UPDATE devices SET classroom_binding_revision=? WHERE id=?",(new_revision,new_id))
        conn.execute("""UPDATE session_bindings SET binding_revision=? WHERE device_id=? AND unbound_at=''
            AND session_id IN (SELECT id FROM class_sessions WHERE status='active')""",(new_revision,new_id))
        now = now_iso()
        conn.execute(
            """
            INSERT INTO audit_logs(actor, action, result, device_id, client_ip, user_agent, detail, created_at)
            VALUES(?, 'devices.identity_merge', 'success', ?, '', '', ?, ?)
            """,
            (
                str(actor or "system")[:64],
                new_id,
                json.dumps({
                    "old_device_id": old_id,
                    "new_device_id": new_id,
                    "device_name": str(old["name"] or ""),
                    "reason": str(reason or ""),
                    "moved_bindings": moved_bindings,
                    "moved_targets": moved_targets,
                }, ensure_ascii=False)[:1000],
                now,
            ),
        )
        conn.commit()
        return {
            "ok": True,
            "merged": True,
            "old_device_id": old_id,
            "new_device_id": new_id,
            "moved_bindings": moved_bindings,
            "moved_targets": moved_targets,
        }


def merge_device_extra(device_id: str, patch: dict) -> bool:
    """
    合并 devices.extra(JSON 字符串) 字段。
    - patch 为浅合并（dict.update）
    - 兼容旧数据/脏数据：extra 非法时按空对象处理
    """
    if not device_id:
        return False
    if not isinstance(patch, dict):
        return False

    with get_db() as conn:
        row = conn.execute("SELECT extra FROM devices WHERE id=?", (device_id,)).fetchone()
        if row is None:
            return False

        base = {}
        raw = row["extra"] if isinstance(row, dict) else row[0]
        try:
            if raw:
                base = json.loads(raw) or {}
        except Exception:
            base = {}

        if not isinstance(base, dict):
            base = {}
        base.update(patch)

        conn.execute(
            "UPDATE devices SET extra=? WHERE id=?",
            (json.dumps(base, ensure_ascii=False), device_id),
        )
        conn.commit()
        return True


_bigscreen_cache: Optional[set] = None


def get_bigscreen_device_ids() -> set:
    """全部大屏设备 id 集合(缓存;set_device_bigscreen 写入后失效)。"""
    global _bigscreen_cache
    if _bigscreen_cache is None:
        with get_db() as conn:
            rows = conn.execute("SELECT id FROM devices WHERE is_bigscreen=1").fetchall()
        _bigscreen_cache = {str(r["id"]) for r in rows}
    return set(_bigscreen_cache)


def is_device_bigscreen(device_id: str) -> bool:
    return str(device_id or "") in get_bigscreen_device_ids()


def get_command_target_ids_by_group_ids(group_ids: List[int]) -> List[str]:
    """指令目标专用的 group→设备展开:排除大屏("范围展开排除,显式指定放行")。

    列表/分组管理/授权检查(scoping)请继续用 get_device_ids_by_group_ids。
    """
    ids = get_device_ids_by_group_ids(group_ids)
    bs = get_bigscreen_device_ids()
    return [i for i in ids if i not in bs]


def get_user_prefs(user_id: int) -> dict:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT pref_key, pref_value FROM user_prefs WHERE user_id=?",
            (int(user_id),),
        ).fetchall()
        return {str(r["pref_key"]): str(r["pref_value"]) for r in rows}


def set_user_pref(user_id: int, key: str, value: str) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO user_prefs(user_id, pref_key, pref_value, updated_at) "
            "VALUES(?,?,?,?) "
            "ON CONFLICT(user_id, pref_key) DO UPDATE SET "
            "pref_value=excluded.pref_value, updated_at=excluded.updated_at",
            (int(user_id), str(key), str(value), now_iso()),
        )
        conn.commit()


def set_devices_group(device_ids: List[str], group_id: Optional[int]) -> int:
    cleaned = []
    seen = set()
    for device_id in device_ids:
        if not isinstance(device_id, str):
            continue
        value = device_id.strip()
        if not value or value in seen:
            continue
        seen.add(value)
        cleaned.append(value)

    if not cleaned:
        return 0

    target_group_name = ""
    target_group_id = None
    if group_id is not None:
        group = get_group_by_id(group_id)
        if group is None:
            raise ValueError("group not found")
        target_group_id = group.id
        target_group_name = group.name

    placeholders = ",".join(["?"] * len(cleaned))
    with get_db() as conn:
        cur = conn.execute(
            f"UPDATE devices SET group_id=?, group_name=? WHERE id IN ({placeholders})",
            (target_group_id, target_group_name, *cleaned),
        )
        conn.commit()
        return int(cur.rowcount or 0)


def list_classroom_app_policies() -> List[ClassroomAppPolicy]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM classroom_app_policies ORDER BY policy_type ASC, process_name ASC"
        ).fetchall()
        return [ClassroomAppPolicy(**dict(row)) for row in rows]


def replace_classroom_app_policies(items: List[dict]) -> int:
    now = now_iso()
    normalized: List[tuple] = []
    seen = set()

    for item in items or []:
        if not isinstance(item, dict):
            continue
        process_name = str(item.get("process_name", "") or "").strip().lower()
        if not process_name or process_name in seen:
            continue
        policy_type = str(item.get("policy_type", "") or "").strip().lower()
        if policy_type not in ("blacklist", "whitelist"):
            continue
        seen.add(process_name)
        normalized.append(
            (
                "name",          # match_type — replace_* 只处理 name 类型（全局层）
                process_name,    # match_value
                process_name,    # process_name（回填，兼容老客户端）
                policy_type,
                1 if bool(item.get("enabled", True)) else 0,
                1 if bool(item.get("auto_start", False)) else 0,
                str(item.get("start_command", "") or "").strip(),
                now,
                now,
            )
        )

    with get_db() as conn:
        # 只重置全局 name 类型规则；分层(group/device)与高级匹配规则由分层 CRUD 管理，不在此清空
        conn.execute(
            "DELETE FROM classroom_app_policies WHERE layer='global' AND target_id='' AND match_type='name'"
        )
        if normalized:
            conn.executemany(
                """
                INSERT INTO classroom_app_policies(
                    match_type, match_value, process_name, policy_type,
                    enabled, auto_start, start_command, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?)
                """,
                normalized,
            )
        conn.commit()

    return len(normalized)


_APP_POLICY_MATCH_TYPES = ("name", "path", "publisher", "sha256", "title")


def list_app_policies(
    layer: Optional[str] = None,
    target_id: Optional[str] = None,
    created_by: Optional[str] = None,
) -> List[ClassroomAppPolicy]:
    """按层/作用域/创建者过滤策略规则。三参数均为 None 时返回全部。

    created_by 非 None 时叠加 ``WHERE created_by=?``（教师只看自己创建的规则；admin 传 None）。
    """
    clauses: List[str] = []
    params: List[Any] = []
    if layer is not None:
        clauses.append("layer=?"); params.append(layer)
    if target_id is not None:
        clauses.append("target_id=?"); params.append(target_id)
    if created_by is not None:
        clauses.append("created_by=?"); params.append(created_by)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT * FROM classroom_app_policies{where} ORDER BY policy_type ASC, match_value ASC",
            tuple(params),
        ).fetchall()
        return [ClassroomAppPolicy(**dict(r)) for r in rows]


def insert_app_policy(
    match_type: str,
    match_value: str,
    policy_type: str,
    layer: str = "global",
    target_id: str = "",
    enabled: bool = True,
    auto_start: bool = False,
    start_command: str = "",
    note: str = "",
    created_by: str = "",
) -> int:
    """插入一条分层规则，返回新行 id（冲突 UNIQUE(layer,target_id,match_type,match_value) 抛异常由上层处理）。

    process_name 在 match_type='name' 时回填 match_value，供老客户端读取。
    """
    mt = match_type if match_type in _APP_POLICY_MATCH_TYPES else "name"
    mv = str(match_value or "").strip()
    pn = mv if mt == "name" else ""
    now = now_iso()
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO classroom_app_policies(
                match_type, match_value, process_name, policy_type, layer, target_id,
                enabled, auto_start, start_command, note, created_by, created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (mt, mv, pn, policy_type, layer, str(target_id or ""),
             1 if enabled else 0, 1 if auto_start else 0,
             str(start_command or "").strip(), str(note or ""), created_by, now, now),
        )
        conn.commit()
        return int(cur.lastrowid)  # type: ignore[arg-type]


def update_app_policy(rule_id: int, created_by: Optional[str] = None, **fields: Any) -> bool:
    """更新规则。created_by 非 None 时叠加 ``AND created_by=?``（教师只能改自己的，他人行静默跳过）。"""
    allowed = {"match_type", "match_value", "policy_type", "enabled",
               "auto_start", "start_command", "note", "layer", "target_id"}
    updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not updates:
        return False
    if "enabled" in updates:
        updates["enabled"] = 1 if updates["enabled"] else 0
    if "auto_start" in updates:
        updates["auto_start"] = 1 if updates["auto_start"] else 0
    updates["updated_at"] = now_iso()
    with get_db() as conn:
        # 无论只改 match_value 还是切换 match_type，都把 process_name 与最新值同步，
        # 避免旧 process_name 残留导致客户端继续按旧进程名拦截。
        if "match_type" in updates or "match_value" in updates:
            cur_row = conn.execute(
                "SELECT match_type, match_value FROM classroom_app_policies WHERE id=?",
                (rule_id,),
            ).fetchone()
            if cur_row:
                eff_type = updates.get("match_type", cur_row["match_type"])
                eff_val = updates.get("match_value", cur_row["match_value"])
                updates["process_name"] = str(eff_val or "").strip() if eff_type == "name" else ""
        set_clause = ", ".join(f"{k}=?" for k in updates)
        params: List[Any] = list(updates.values()) + [rule_id]
        extra = ""
        if created_by is not None:
            extra = " AND created_by=?"; params.append(created_by)
        cur = conn.execute(
            f"UPDATE classroom_app_policies SET {set_clause} WHERE id=?{extra}", params
        )
        conn.commit()
        return (cur.rowcount or 0) > 0


def get_app_policy(rule_id: int) -> Optional[ClassroomAppPolicy]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM classroom_app_policies WHERE id=?", (int(rule_id),)
        ).fetchone()
        return ClassroomAppPolicy(**dict(row)) if row else None


def find_app_policy_dups(
    match_type: str, match_value: str, exclude_id: Optional[int] = None
) -> List[ClassroomAppPolicy]:
    """按 (match_type, match_value 忽略大小写) 找同身份规则。

    刻意不含 policy_type —— 同作用域「黑名单已有、又往白名单加」由此天然拦下,
    与表上 UNIQUE(layer,target_id,match_type,match_value) 的语义一致。
    """
    sql = ("SELECT * FROM classroom_app_policies "
           "WHERE match_type=? AND lower(match_value)=lower(?)")
    params: List[Any] = [match_type, str(match_value or "").strip()]
    if exclude_id is not None:
        sql += " AND id != ?"
        params.append(int(exclude_id))
    with get_db() as conn:
        return [ClassroomAppPolicy(**dict(r))
                for r in conn.execute(sql, tuple(params)).fetchall()]


def delete_app_policy(rule_id: int, created_by: Optional[str] = None) -> bool:
    params: List[Any] = [rule_id]
    extra = ""
    if created_by is not None:
        extra = " AND created_by=?"; params.append(created_by)
    with get_db() as conn:
        cur = conn.execute(
            f"DELETE FROM classroom_app_policies WHERE id=?{extra}", params
        )
        conn.commit()
        return (cur.rowcount or 0) > 0


_UNSET = object()


def resolve_app_policy_enabled_detail(device_id: str, group_id: Optional[int]) -> dict:
    """三层启用意图解析（含生效来源）：device > group > global。"""
    with get_db() as conn:
        def _resolve_one(col: str, default: bool) -> tuple[bool, str]:
            row = conn.execute(
                f"SELECT {col} FROM app_policy_enable_overrides WHERE layer='device' AND target_id=?",
                (str(device_id or ""),),
            ).fetchone()
            if row is not None and row[col] is not None:
                return bool(int(row[col])), "device"
            if group_id is not None:
                row = conn.execute(
                    f"SELECT {col} FROM app_policy_enable_overrides WHERE layer='group' AND target_id=?",
                    (str(int(group_id)),),
                ).fetchone()
                if row is not None and row[col] is not None:
                    return bool(int(row[col])), "group"
            row = conn.execute(
                f"SELECT {col} FROM app_policy_enable_overrides WHERE layer='global' AND target_id=''"
            ).fetchone()
            if row is not None and row[col] is not None:
                return bool(int(row[col])), "global"
            return default, "global"

        bl, bl_src = _resolve_one("blacklist_enabled", True)
        wl, wl_src = _resolve_one("whitelist_enabled", False)
    return {
        "blacklist_enabled": bl,
        "blacklist_source": bl_src,
        "whitelist_enabled": wl,
        "whitelist_source": wl_src,
    }


def resolve_app_policy_enabled(device_id: str, group_id: Optional[int]) -> tuple[bool, bool]:
    """三层启用意图解析 (blacklist, whitelist)：device > group > global，缺省回退上层。"""
    detail = resolve_app_policy_enabled_detail(device_id, group_id)
    return bool(detail["blacklist_enabled"]), bool(detail["whitelist_enabled"])


def get_app_policy_enable_overrides() -> dict:
    """列出所有三层应用管控开关覆盖及按设备解析后的生效值。"""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT layer, target_id, blacklist_enabled, whitelist_enabled, updated_at, updated_by "
            "FROM app_policy_enable_overrides"
        ).fetchall()
    global_state = {"blacklist_enabled": True, "whitelist_enabled": False}
    overrides: List[dict] = []
    override_map: Dict[tuple, dict] = {}
    for r in rows:
        layer = r["layer"]
        tid = str(r["target_id"] or "")
        bl = None if r["blacklist_enabled"] is None else bool(int(r["blacklist_enabled"]))
        wl = None if r["whitelist_enabled"] is None else bool(int(r["whitelist_enabled"]))
        if layer == "global" and tid == "":
            if bl is not None:
                global_state["blacklist_enabled"] = bl
            if wl is not None:
                global_state["whitelist_enabled"] = wl
        else:
            if bl is None and wl is None:
                continue
            item = {
                "layer": layer,
                "target_id": tid,
                "blacklist_enabled": bl,
                "whitelist_enabled": wl,
                "updated_at": r["updated_at"] or "",
                "updated_by": r["updated_by"] or "",
            }
            overrides.append(item)
            override_map[(layer, tid)] = item

    effective_by_device: Dict[str, dict] = {}
    for dev in get_all_devices():
        gid = getattr(dev, "group_id", None)
        d_ov = override_map.get(("device", dev.id))
        g_ov = override_map.get(("group", str(gid))) if gid is not None else None

        def _eff(key: str) -> tuple[bool, str]:
            if d_ov and d_ov[key] is not None:
                return bool(d_ov[key]), "device"
            if g_ov and g_ov[key] is not None:
                return bool(g_ov[key]), "group"
            return bool(global_state[key]), "global"

        bl_val, bl_src = _eff("blacklist_enabled")
        wl_val, wl_src = _eff("whitelist_enabled")
        effective_by_device[dev.id] = {
            "blacklist_enabled": bl_val,
            "blacklist_source": bl_src,
            "whitelist_enabled": wl_val,
            "whitelist_source": wl_src,
        }

    return {
        "global": global_state,
        "overrides": overrides,
        "effective_by_device": effective_by_device,
    }


def upsert_app_policy_enable_override(
    layer: str,
    target_id: str,
    blacklist_enabled: Any = _UNSET,
    whitelist_enabled: Any = _UNSET,
    actor: str = "",
) -> None:
    """写某层的启用意图。

    - 传 ``_UNSET``（默认不传）：保留原值不变；
    - 传 ``True`` / ``False``：写入显式开关值；
    - 传 ``None``：清除该开关（回退继承上层；对 global 回退默认 True/False）。
    当 group/device 层的两个开关均为 NULL 时自动删除该行。
    """
    now = now_iso()
    tid = "" if layer == "global" else str(target_id or "")
    with get_db() as conn:
        row = conn.execute(
            "SELECT blacklist_enabled, whitelist_enabled FROM app_policy_enable_overrides "
            "WHERE layer=? AND target_id=?",
            (layer, tid),
        ).fetchone()
        cur_bl = row["blacklist_enabled"] if row else (1 if layer == "global" else None)
        cur_wl = row["whitelist_enabled"] if row else (0 if layer == "global" else None)

        if blacklist_enabled is _UNSET:
            bl = cur_bl
        elif blacklist_enabled is None:
            bl = 1 if layer == "global" else None
        else:
            bl = 1 if blacklist_enabled else 0

        if whitelist_enabled is _UNSET:
            wl = cur_wl
        elif whitelist_enabled is None:
            wl = 0 if layer == "global" else None
        else:
            wl = 1 if whitelist_enabled else 0

        if layer != "global" and bl is None and wl is None:
            conn.execute(
                "DELETE FROM app_policy_enable_overrides WHERE layer=? AND target_id=?",
                (layer, tid),
            )
        else:
            conn.execute(
                "INSERT INTO app_policy_enable_overrides"
                "(layer, target_id, blacklist_enabled, whitelist_enabled, updated_at, updated_by) "
                "VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(layer, target_id) DO UPDATE SET "
                "blacklist_enabled=excluded.blacklist_enabled, whitelist_enabled=excluded.whitelist_enabled, "
                "updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                (layer, tid, bl, wl, now, actor),
            )
        conn.commit()


def reset_app_policy_enable_overrides(
    scope: str = "all",
    targets: Optional[List[dict]] = None,
) -> int:
    """批量清除分组/设备的单独开关覆盖，恢复为继承上层（永不删除 global 行）。"""
    with get_db() as conn:
        if targets:
            deleted = 0
            for item in targets:
                layer = str(item.get("layer") or "").strip()
                tid = str(item.get("target_id") or "").strip()
                if layer in ("group", "device") and tid:
                    cur = conn.execute(
                        "DELETE FROM app_policy_enable_overrides WHERE layer=? AND target_id=?",
                        (layer, tid),
                    )
                    deleted += int(cur.rowcount or 0)
            conn.commit()
            return deleted
        if scope == "groups":
            cur = conn.execute("DELETE FROM app_policy_enable_overrides WHERE layer='group'")
        elif scope == "devices":
            cur = conn.execute("DELETE FROM app_policy_enable_overrides WHERE layer='device'")
        else:
            cur = conn.execute("DELETE FROM app_policy_enable_overrides WHERE layer IN ('group', 'device')")
        conn.commit()
        return int(cur.rowcount or 0)


def list_app_policies_for_device(device_id: str, group_id: Optional[int]) -> List[ClassroomAppPolicy]:
    """合并某设备适用的三层规则 (global + 所属 group + device)，仅 enabled=1。每行带原始 layer 作 source。"""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM classroom_app_policies WHERE enabled=1 AND layer='global'"
        ).fetchall()
        out = [ClassroomAppPolicy(**dict(r)) for r in rows]
        if group_id is not None:
            rows = conn.execute(
                "SELECT * FROM classroom_app_policies WHERE enabled=1 AND layer='group' AND target_id=?",
                (str(int(group_id)),),
            ).fetchall()
            out.extend(ClassroomAppPolicy(**dict(r)) for r in rows)
        rows = conn.execute(
            "SELECT * FROM classroom_app_policies WHERE enabled=1 AND layer='device' AND target_id=?",
            (str(device_id or ""),),
        ).fetchall()
        out.extend(ClassroomAppPolicy(**dict(r)) for r in rows)
        return out


def list_app_policy_keywords_for_device(device_id: str, group_id: Optional[int]) -> List[ClassroomAppPolicyKeyword]:
    """合并某设备适用的三层关键词 (global + group + device)，仅 enabled=1。"""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM classroom_app_policy_keywords WHERE enabled=1 AND layer='global'"
        ).fetchall()
        out = [ClassroomAppPolicyKeyword(**dict(r)) for r in rows]
        if group_id is not None:
            rows = conn.execute(
                "SELECT * FROM classroom_app_policy_keywords WHERE enabled=1 AND layer='group' AND target_id=?",
                (str(int(group_id)),),
            ).fetchall()
            out.extend(ClassroomAppPolicyKeyword(**dict(r)) for r in rows)
        rows = conn.execute(
            "SELECT * FROM classroom_app_policy_keywords WHERE enabled=1 AND layer='device' AND target_id=?",
            (str(device_id or ""),),
        ).fetchall()
        out.extend(ClassroomAppPolicyKeyword(**dict(r)) for r in rows)
        return out


_INTERACTION_SESSION_TYPES = {"rollcall", "quick_answer", "poll", "random_pick", "quick_quiz", "number_bomb"}


_INTERACTION_ACTION_TYPES = {"rollcall_checkin", "quick_answer_buzz", "poll_vote", "quiz_submit"}


def _json_dumps(obj) -> str:
    try:
        return json.dumps(obj, ensure_ascii=False)
    except Exception:
        return "[]"


def _json_loads_list(raw: str) -> list:
    try:
        value = json.loads(raw or "[]")
        return value if isinstance(value, list) else []
    except Exception:
        return []


def _json_loads_dict(raw: str) -> dict:
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _active_binding_map(conn) -> Dict[str, dict]:
    """当前活跃课堂的 设备→学生 绑定（与调用方共用连接读取）。

    供课堂互动在发起/响应时对学生姓名做持久化快照——避免下课后活跃课堂关闭、
    实时绑定为空导致历史详情回退成计算机名。
    """
    try:
        srow = conn.execute(
            "SELECT id FROM class_sessions WHERE status='active' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not srow:
            return {}
        rows = conn.execute(
            "SELECT device_id, student_id, student_name, student_class "
            "FROM session_bindings WHERE session_id=? AND unbound_at=''",
            (int(srow["id"]),),
        ).fetchall()
        return {
            str(r["device_id"]): {
                "student_id": str(r["student_id"] or ""),
                "student_name": str(r["student_name"] or ""),
                "student_class": str(r["student_class"] or ""),
            }
            for r in rows
        }
    except Exception:
        return {}


def create_classroom_interaction_session(
    *,
    session_type: str,
    title: str = "",
    question: str = "",
    options: Optional[List[str]] = None,
    target_device_ids: Optional[List[str]] = None,
    target_group_ids: Optional[List[int]] = None,
    created_by: str = "",
    duration_sec: int = 0,
    extras: Optional[dict] = None,
    connection=None,
) -> ClassroomInteractionSession:
    stype = str(session_type or "").strip().lower()
    if stype not in _INTERACTION_SESSION_TYPES:
        raise ValueError("invalid session_type")

    safe_title = str(title or "").strip()
    safe_question = str(question or "").strip()

    opt_list: List[str] = []
    for item in options or []:
        if not isinstance(item, str):
            continue
        v = item.strip()
        if not v:
            continue
        opt_list.append(v)

    device_list: List[str] = []
    seen = set()
    for did in target_device_ids or []:
        if not isinstance(did, str):
            continue
        v = did.strip()
        if not v or len(v) > 64:
            continue
        if v in seen:
            continue
        seen.add(v)
        device_list.append(v)

    group_list: List[int] = []
    gseen = set()
    for gid in target_group_ids or []:
        try:
            iv = int(gid)
        except Exception:
            continue
        if iv <= 0 or iv in gseen:
            continue
        gseen.add(iv)
        group_list.append(iv)

    if not device_list:
        raise ValueError("target_device_ids is empty")

    now = now_iso_ms()
    expires_at = ""
    if duration_sec and int(duration_sec) > 0:
        from datetime import timedelta

        expires_at = (datetime.now() + timedelta(seconds=int(duration_sec))).isoformat(timespec="milliseconds")

    extras_json_text = _json_dumps(extras or {}) if extras is not None else "{}"

    # A random-pick round is one activity; options accumulates all its winners.
    pick_round = (extras or {}).get("pick_round") if stype == "random_pick" else None
    status = "active"
    closed_at = ""
    if pick_round:
        expires_at = ""  # The round lasts until every participant has been picked.
        if pick_round["picked_count"] >= pick_round["pool_count"]:
            status, closed_at = "closed", now

    with (nullcontext(connection) if connection is not None else get_db()) as conn:
        if pick_round:
            teaching_class_id = (extras or {}).get('teaching_class_id', 0)
            if teaching_class_id:
                from ..random_pick_public import validate_class
                if connection is None: conn.execute('BEGIN IMMEDIATE')
                try:
                    validate_class(conn, teaching_class_id, str(created_by or ''))
                except ValueError:
                    conn.rollback()
                    raise
            row = conn.execute(
                "SELECT * FROM classroom_interactions WHERE session_type='random_pick' "
                "AND created_by=? AND json_extract(extras_json, '$.pick_round_key')=? "
                "AND json_extract(extras_json, '$.pick_round.round_no')=? ORDER BY id DESC LIMIT 1",
                (str(created_by or ""), extras["pick_round_key"], pick_round["round_no"]),
            ).fetchone()
            if row is not None:
                previous = _json_loads_dict(row["extras_json"])
                # Preserve the round's names/avatars when a previous winner goes offline.
                for key in ("students", "picked_snapshot"):
                    previous[key] = {**(previous.get(key) or {}), **(extras.get(key) or {})}
                merged = {**previous, **extras}
                for key in ("students", "picked_snapshot"):
                    merged[key] = previous[key]
                conn.execute(
                    "UPDATE classroom_interactions SET options_json=?, extras_json=?, "
                    "status=?, closed_at=?, expires_at='' WHERE id=?",
                    (_json_dumps(opt_list), _json_dumps(merged), status, closed_at, row["id"]),
                )
                if connection is None: conn.commit()
                updated = conn.execute("SELECT * FROM classroom_interactions WHERE id=?", (row["id"],)).fetchone()
                return ClassroomInteractionSession(**dict(updated))
        if pick_round:
            # Starting a new round ends the previous activity in the same pool mode.
            conn.execute(
                "UPDATE classroom_interactions SET status='closed', closed_at=? "
                "WHERE session_type='random_pick' AND created_by=? AND status='active' "
                "AND json_extract(extras_json, '$.pick_round_key')=?",
                (now, str(created_by or ""), extras["pick_round_key"]),
            )
        # 发起时快照当前活跃课堂的学生绑定，使历史详情在下课后仍显示学生姓名
        binding_snapshot: Dict[str, dict] = {}
        bmap = _active_binding_map(conn)
        for did in device_list:
            b = bmap.get(did)
            if b and (b.get("student_name") or b.get("student_id")):
                binding_snapshot[did] = b

        cur = conn.execute(
            """
            INSERT INTO classroom_interactions(
                session_type, title, question, options_json, status,
                created_at, created_by, started_at, expires_at, closed_at,
                target_device_ids_json, target_group_ids_json,
                winner_device_id, winner_at, extras_json, target_bindings_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                stype,
                safe_title,
                safe_question,
                _json_dumps(opt_list),
                status,
                now,
                str(created_by or ""),
                now,
                expires_at,
                closed_at,
                _json_dumps(device_list),
                _json_dumps(group_list),
                "",
                "",
                extras_json_text,
                _json_dumps(binding_snapshot),
            ),
        )
        if connection is None: conn.commit()
        row = conn.execute("SELECT * FROM classroom_interactions WHERE id=?", (cur.lastrowid,)).fetchone()
        if row is None:
            raise RuntimeError("failed to create interaction session")
        return ClassroomInteractionSession(**dict(row))


def get_classroom_interaction_session(session_id: int) -> Optional[ClassroomInteractionSession]:
    try:
        sid = int(session_id)
    except Exception:
        return None
    if sid <= 0:
        return None

    with get_db() as conn:
        row = conn.execute("SELECT * FROM classroom_interactions WHERE id=?", (sid,)).fetchone()
        return ClassroomInteractionSession(**dict(row)) if row else None


def _bulk_close_expired_interaction_sessions(conn) -> int:
    """批量收尾已过期但仍标 active 的互动会话。

    过期收尾是惰性的：详情读取与学生提交各自逐条 auto-close，但教师在活动结束前
    退出页面后这两条路径都不会再被触碰，会话在历史列表里永远显示"进行中"。
    列表读取前先批量收尾一次。expires_at/now 均为 naive 本地 isoformat（零填充
    定长），字符串比较即时间比较。
    """
    try:
        cur = conn.execute(
            "UPDATE classroom_interactions SET status='closed', closed_at=? "
            "WHERE status<>'closed' AND expires_at<>'' AND expires_at<=?",
            (now_iso(), now_iso_ms()),
        )
        return int(cur.rowcount or 0)
    except Exception:
        return 0


def list_classroom_interaction_sessions(
    limit: int = 20,
    created_by: Optional[str] = None,
) -> List[ClassroomInteractionSession]:
    safe_limit = max(1, min(int(limit or 20), 2000))
    where = ""
    params: List[Any] = []
    if created_by is not None:
        where = " WHERE created_by=?"
        params.append(created_by)
    params.append(safe_limit)
    with get_db() as conn:
        _bulk_close_expired_interaction_sessions(conn)
        conn.commit()
        rows = conn.execute(
            f"SELECT * FROM classroom_interactions{where} ORDER BY id DESC LIMIT ?",
            tuple(params),
        ).fetchall()
        return [ClassroomInteractionSession(**dict(row)) for row in rows]


def list_quick_quiz_history(
    limit: int = 20,
    offset: int = 0,
    keyword: str = "",
) -> Dict[str, Any]:
    """List past quick_quiz sessions with full question content + response/correct stats.

    Each item contains everything needed to repost the quiz to a new class
    (stem, options, correct answers, images, analysis, duration_sec).
    """
    safe_limit = max(1, min(int(limit or 20), 100))
    safe_offset = max(0, int(offset or 0))
    kw = str(keyword or "").strip()

    where = ["session_type='quick_quiz'"]
    args: List[Any] = []
    if kw:
        where.append("(title LIKE ? OR question LIKE ?)")
        like = f"%{kw}%"
        args.extend([like, like])
    where_sql = " WHERE " + " AND ".join(where)

    def _parse_int_set(items: Any) -> set:
        out: set = set()
        if not isinstance(items, list):
            return out
        for x in items:
            if isinstance(x, bool):
                continue
            if isinstance(x, (int, float)):
                out.add(int(x))
            elif isinstance(x, str) and x.strip().lstrip("-").isdigit():
                out.add(int(x.strip()))
        return out

    def _duration_from(started_at: str, expires_at: str) -> int:
        try:
            if not started_at or not expires_at:
                return 0
            s = datetime.fromisoformat(started_at)
            e = datetime.fromisoformat(expires_at)
            d = int((e - s).total_seconds())
            return max(0, d)
        except Exception:
            return 0

    items: List[Dict[str, Any]] = []
    with get_db() as conn:
        total_row = conn.execute(
            f"SELECT COUNT(*) AS c FROM classroom_interactions{where_sql}", tuple(args)
        ).fetchone()
        total = int(total_row["c"]) if total_row else 0

        rows = conn.execute(
            f"SELECT * FROM classroom_interactions{where_sql} "
            f"ORDER BY id DESC LIMIT ? OFFSET ?",
            tuple(args) + (safe_limit, safe_offset),
        ).fetchall()

        for row in rows:
            sd = dict(row)
            sid = int(sd["id"])
            try:
                extras = json.loads(str(sd.get("extras_json", "") or "") or "{}")
                if not isinstance(extras, dict):
                    extras = {}
            except Exception:
                extras = {}
            try:
                target_ids = json.loads(str(sd.get("target_device_ids_json", "") or "") or "[]")
                if not isinstance(target_ids, list):
                    target_ids = []
            except Exception:
                target_ids = []
            try:
                target_groups = json.loads(str(sd.get("target_group_ids_json", "") or "") or "[]")
                if not isinstance(target_groups, list):
                    target_groups = []
            except Exception:
                target_groups = []

            response_row = conn.execute(
                "SELECT COUNT(*) AS c FROM classroom_interaction_responses WHERE session_id=?",
                (sid,),
            ).fetchone()
            response_count = int(response_row["c"]) if response_row else 0

            qtype = str(extras.get("question_type", "") or "")
            correct_set = _parse_int_set(extras.get("correct_answer"))
            correct_count = 0
            if response_count > 0 and qtype in ("single", "multiple", "judge") and correct_set:
                resp_rows = conn.execute(
                    "SELECT payload_json FROM classroom_interaction_responses WHERE session_id=?",
                    (sid,),
                ).fetchall()
                for rr in resp_rows:
                    try:
                        payload = json.loads(str(rr["payload_json"] or "") or "{}")
                    except Exception:
                        payload = {}
                    if not isinstance(payload, dict):
                        continue
                    selected_set = _parse_int_set(payload.get("selected"))
                    if qtype == "multiple":
                        is_correct = (selected_set == correct_set) and len(correct_set) > 0
                    else:
                        is_correct = (selected_set == correct_set) and len(correct_set) == 1
                    if is_correct:
                        correct_count += 1

            started_at = str(sd.get("started_at", "") or "")
            expires_at = str(sd.get("expires_at", "") or "")
            items.append({
                "id": sid,
                "title": str(sd.get("title", "") or ""),
                "question": str(sd.get("question", "") or ""),
                "status": str(sd.get("status", "") or ""),
                "created_at": str(sd.get("created_at", "") or ""),
                "created_by": str(sd.get("created_by", "") or ""),
                "started_at": started_at,
                "expires_at": expires_at,
                "closed_at": str(sd.get("closed_at", "") or ""),
                "target_count": len(target_ids),
                "target_group_ids": [int(x) for x in target_groups if isinstance(x, (int, float)) or (isinstance(x, str) and str(x).lstrip("-").isdigit())],
                "response_count": response_count,
                "correct_count": correct_count,
                "accuracy": round((correct_count / response_count) * 100, 1) if response_count > 0 else 0.0,
                "question_type": qtype,
                "stem": str(extras.get("stem", "") or ""),
                "stem_images": [str(x) for x in (extras.get("stem_images") or []) if isinstance(x, str)],
                "options": extras.get("options") or [],
                "correct_answer": sorted(correct_set),
                "analysis": str(extras.get("analysis", "") or ""),
                "source_question_id": extras.get("source_question_id"),
                "source_bank_id": extras.get("source_bank_id"),
                "duration_sec": _duration_from(started_at, expires_at),
            })
    return {"items": items, "total": total}


def update_classroom_interaction_extras(session_id: int, updates: dict) -> Optional[dict]:
    """Shallow-merge `updates` into the session's extras_json and persist.

    Returns the new extras dict, or None if the session does not exist.
    """
    try:
        sid = int(session_id)
    except Exception:
        return None
    if sid <= 0 or not isinstance(updates, dict):
        return None
    with get_db() as conn:
        row = conn.execute("SELECT extras_json FROM classroom_interactions WHERE id=?", (sid,)).fetchone()
        if row is None:
            return None
        try:
            current = json.loads(str(row["extras_json"] or "") or "{}")
            if not isinstance(current, dict):
                current = {}
        except Exception:
            current = {}
        current.update(updates)
        conn.execute(
            "UPDATE classroom_interactions SET extras_json=? WHERE id=?",
            (_json_dumps(current), sid),
        )
        conn.commit()
        return current


def update_number_bomb_session(
    session_id: int,
    *,
    extras: dict,
    status: Optional[str] = None,
    winner_device_id: Optional[str] = None,
    winner_at: Optional[str] = None,
    closed_at: Optional[str] = None,
) -> bool:
    """Atomically update a number_bomb session's extras_json and optional closing fields."""
    try:
        sid = int(session_id)
    except Exception:
        return False
    if sid <= 0 or not isinstance(extras, dict):
        return False

    sets = ["extras_json=?"]
    params: List[Any] = [_json_dumps(extras)]
    if status is not None:
        sets.append("status=?")
        params.append(str(status))
    if winner_device_id is not None:
        sets.append("winner_device_id=?")
        params.append(str(winner_device_id))
    if winner_at is not None:
        sets.append("winner_at=?")
        params.append(str(winner_at))
    if closed_at is not None:
        sets.append("closed_at=?")
        params.append(str(closed_at))
    params.append(sid)

    with get_db() as conn:
        cur = conn.execute(
            f"UPDATE classroom_interactions SET {', '.join(sets)} WHERE id=? AND session_type='number_bomb'",
            tuple(params),
        )
        conn.commit()
        return (cur.rowcount or 0) > 0


def list_active_number_bomb_sessions() -> List[ClassroomInteractionSession]:
    """Return active number_bomb sessions ordered newest-first."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM classroom_interactions WHERE session_type='number_bomb' AND status='active' ORDER BY id DESC"
        ).fetchall()
        return [ClassroomInteractionSession(**dict(r)) for r in rows]


def close_classroom_interaction_session(session_id: int) -> bool:
    try:
        sid = int(session_id)
    except Exception:
        return False
    if sid <= 0:
        return False

    now = now_iso()
    with get_db() as conn:
        cur = conn.execute(
            """
            UPDATE classroom_interactions
            SET status='closed', closed_at=?
            WHERE id=? AND status<>'closed'
            """,
            (now, sid),
        )
        conn.commit()
        return (cur.rowcount or 0) > 0


def _auto_close_session_if_expired(conn, session_row: dict) -> Optional[dict]:
    try:
        if str(session_row.get("status", "") or "") == "closed":
            return session_row
        expires_at = str(session_row.get("expires_at", "") or "").strip()
        if not expires_at:
            return session_row
        from datetime import datetime as _dt

        exp = _dt.fromisoformat(expires_at)
        if _dt.now() <= exp:
            return session_row
    except Exception:
        # 非法 expires_at 时不强制关闭，交由上层处理。
        return session_row

    now = now_iso()
    try:
        conn.execute(
            "UPDATE classroom_interactions SET status='closed', closed_at=? WHERE id=? AND status<>'closed'",
            (now, int(session_row["id"]),),
        )
        session_row["status"] = "closed"
        session_row["closed_at"] = now
        return session_row
    except Exception:
        return session_row


def _get_session_row_for_update(conn, session_id: int) -> Optional[dict]:
    row = conn.execute("SELECT * FROM classroom_interactions WHERE id=?", (session_id,)).fetchone()
    if row is None:
        return None
    return dict(row)


def record_classroom_interaction_event(
    *,
    session_id: int,
    device_id: str,
    action: str,
    option_index: int = -1,
    payload: Optional[dict] = None,
) -> dict:
    try:
        sid = int(session_id)
    except Exception:
        return {"ok": False, "error": "invalid session_id"}
    if sid <= 0:
        return {"ok": False, "error": "invalid session_id"}

    did = str(device_id or "").strip()
    if not did or len(did) > 64:
        return {"ok": False, "error": "invalid device_id"}

    act = str(action or "").strip()
    if act not in _INTERACTION_ACTION_TYPES:
        return {"ok": False, "error": "unsupported action"}

    now = now_iso_ms()
    with get_db() as conn:
        # 避免抢答并发竞争时 winner 写入不一致
        try:
            conn.execute("BEGIN IMMEDIATE")
        except Exception:
            pass

        session_row = _get_session_row_for_update(conn, sid)
        if session_row is None:
            conn.rollback()
            return {"ok": False, "error": "session not found"}

        session_row = _auto_close_session_if_expired(conn, session_row) or session_row
        if str(session_row.get("status", "") or "") != "active":
            conn.commit()
            return {"ok": False, "error": "session is closed"}

        targets = _json_loads_list(str(session_row.get("target_device_ids_json", "") or ""))
        if not targets:
            conn.commit()
            return {"ok": False, "error": "session targets not configured"}
        if did not in set(str(x) for x in targets):
            conn.commit()
            return {"ok": False, "error": "device not in session targets"}

        stype = str(session_row.get("session_type", "") or "")
        if stype == "rollcall" and act != "rollcall_checkin":
            conn.commit()
            return {"ok": False, "error": "action mismatch for rollcall"}
        if stype == "quick_answer" and act != "quick_answer_buzz":
            conn.commit()
            return {"ok": False, "error": "action mismatch for quick_answer"}
        if stype == "poll" and act != "poll_vote":
            conn.commit()
            return {"ok": False, "error": "action mismatch for poll"}
        if stype == "quick_quiz" and act != "quiz_submit":
            conn.commit()
            return {"ok": False, "error": "action mismatch for quick_quiz"}
        if stype == "random_pick":
            conn.commit()
            return {"ok": False, "error": "random_pick does not accept responses"}

        if stype == "poll":
            options = _json_loads_list(str(session_row.get("options_json", "") or ""))
            try:
                idx = int(option_index)
            except Exception:
                conn.commit()
                return {"ok": False, "error": "invalid option_index"}
            if idx < 0 or idx >= len(options):
                conn.commit()
                return {"ok": False, "error": "option_index out of range"}
        elif stype == "quick_quiz":
            extras_raw = str(session_row.get("extras_json", "") or "")
            try:
                extras_obj = json.loads(extras_raw) if extras_raw else {}
                if not isinstance(extras_obj, dict):
                    extras_obj = {}
            except Exception:
                extras_obj = {}
            quiz_options = extras_obj.get("options") or []
            opt_count = len(quiz_options) if isinstance(quiz_options, list) else 0
            qtype = str(extras_obj.get("question_type", "single") or "single")

            raw_selected = []
            if isinstance(payload, dict):
                val = payload.get("selected")
                if isinstance(val, list):
                    raw_selected = val
            cleaned: List[int] = []
            seen_idx = set()
            for v in raw_selected:
                try:
                    iv = int(v)
                except Exception:
                    continue
                if iv < 0 or iv >= opt_count or iv in seen_idx:
                    continue
                seen_idx.add(iv)
                cleaned.append(iv)
            cleaned.sort()

            if qtype in ("single", "judge"):
                if len(cleaned) != 1:
                    conn.commit()
                    return {"ok": False, "error": "请选择一个答案"}
            elif qtype == "multiple":
                if len(cleaned) < 1:
                    conn.commit()
                    return {"ok": False, "error": "请至少选择一个答案"}

            idx = cleaned[0] if cleaned else -1
            if not isinstance(payload, dict):
                payload = {}
            payload["selected"] = cleaned
        else:
            idx = -1

        payload_json = "{}"
        if isinstance(payload, dict) and payload:
            try:
                payload_json = json.dumps(payload, ensure_ascii=False)
            except Exception:
                payload_json = "{}"

        # 响应时快照当前学生绑定，固化到该行 + 增量合并进会话快照，
        # 使下课后历史详情仍显示学生姓名而非计算机名。
        binding = _active_binding_map(conn).get(did) or {}
        s_id = str(binding.get("student_id", "") or "")
        s_name = str(binding.get("student_name", "") or "")
        s_class = str(binding.get("student_class", "") or "")

        cur = conn.execute(
            """
            INSERT OR IGNORE INTO classroom_interaction_responses(
                session_id, device_id, action, option_index, payload_json, created_at,
                student_id, student_name, student_class
            ) VALUES(?,?,?,?,?,?,?,?,?)
            """,
            (sid, did, act, idx, payload_json, now, s_id, s_name, s_class),
        )
        inserted = (cur.rowcount or 0) > 0

        if s_name or s_id:
            tb = _json_loads_dict(str(session_row.get("target_bindings_json", "") or ""))
            tb[did] = {"student_id": s_id, "student_name": s_name, "student_class": s_class}
            conn.execute(
                "UPDATE classroom_interactions SET target_bindings_json=? WHERE id=?",
                (_json_dumps(tb), sid),
            )

        # 抢答：第一个写入的设备成为 winner
        is_winner = False
        winner_device_id = str(session_row.get("winner_device_id", "") or "").strip()
        if stype == "quick_answer":
            if winner_device_id and winner_device_id == did:
                is_winner = True
            elif inserted and not winner_device_id:
                ucur = conn.execute(
                    """
                    UPDATE classroom_interactions
                    SET winner_device_id=?, winner_at=?
                    WHERE id=? AND TRIM(COALESCE(winner_device_id, ''))=''
                    """,
                    (did, now, sid),
                )
                is_winner = (ucur.rowcount or 0) > 0

        conn.commit()

    return {"ok": True, "inserted": inserted, "is_winner": is_winner, "created_at": now}


def list_classroom_interaction_responses(session_id: int) -> List[ClassroomInteractionResponse]:
    try:
        sid = int(session_id)
    except Exception:
        return []
    if sid <= 0:
        return []

    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT
                r.id,
                r.session_id,
                r.device_id,
                r.action,
                r.option_index,
                r.payload_json,
                r.created_at,
                r.student_id,
                r.student_name,
                r.student_class,
                COALESCE(d.name, r.device_id) AS device_name,
                d.group_id AS group_id,
                COALESCE(g.name, d.group_name, '') AS group_name
            FROM classroom_interaction_responses r
            LEFT JOIN devices d ON d.id = r.device_id
            LEFT JOIN device_groups g ON g.id = d.group_id
            WHERE r.session_id=?
            ORDER BY r.created_at ASC, r.id ASC
            """,
            (sid,),
        ).fetchall()
        return [ClassroomInteractionResponse(**dict(row)) for row in rows]


def _get_devices_brief_by_ids(conn, device_ids: List[str]) -> Dict[str, dict]:
    cleaned: List[str] = []
    seen = set()
    for did in device_ids or []:
        if not isinstance(did, str):
            continue
        v = did.strip()
        if not v or v in seen:
            continue
        seen.add(v)
        cleaned.append(v)

    if not cleaned:
        return {}

    placeholders = ",".join(["?"] * len(cleaned))
    rows = conn.execute(
        f"""
        SELECT
            d.id,
            d.name,
            d.status,
            d.ip,
            d.group_id,
            COALESCE(g.name, d.group_name, '') AS group_name
        FROM devices d
        LEFT JOIN device_groups g ON g.id = d.group_id
        WHERE d.id IN ({placeholders})
        """,
        tuple(cleaned),
    ).fetchall()

    res: Dict[str, dict] = {}
    for row in rows:
        res[str(row["id"])] = {
            "id": str(row["id"]),
            "name": str(row["name"] or row["id"]),
            "status": str(row["status"] or ""),
            "ip": str(row["ip"] or ""),
            "group_id": int(row["group_id"]) if row["group_id"] is not None else None,
            "group_name": str(row["group_name"] or ""),
        }
    return res


def _safe_payload(raw: str) -> dict:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def get_classroom_interaction_detail(session_id: int) -> Optional[dict]:
    try:
        sid = int(session_id)
    except Exception:
        return None
    if sid <= 0:
        return None

    with get_db() as conn:
        row = conn.execute("SELECT * FROM classroom_interactions WHERE id=?", (sid,)).fetchone()
        if row is None:
            return None

        session_row = dict(row)
        session_row = _auto_close_session_if_expired(conn, session_row) or session_row
        conn.commit()

        options = _json_loads_list(str(session_row.get("options_json", "") or ""))
        target_device_ids = _json_loads_list(str(session_row.get("target_device_ids_json", "") or ""))
        target_group_ids = _json_loads_list(str(session_row.get("target_group_ids_json", "") or ""))

        devices_map = _get_devices_brief_by_ids(conn, [str(x) for x in target_device_ids])

        # 绑定映射：优先用发起/响应时固化的快照，回退到当前活跃课堂的实时绑定。
        # 快照保证下课后历史详情仍显示学生姓名，而非计算机名。
        snapshot_map = _json_loads_dict(str(session_row.get("target_bindings_json", "") or ""))
        try:
            binding_map = get_device_binding_map()
        except Exception:
            binding_map = {}

        def _bound_student_name(did: str) -> str:
            snap = snapshot_map.get(did) if isinstance(snapshot_map, dict) else None
            if isinstance(snap, dict):
                nm = str(snap.get("student_name", "") or "").strip()
                if nm:
                    return nm
            return str(((binding_map or {}).get(did) or {}).get("student_name", "") or "").strip()

        responses = list_classroom_interaction_responses(sid)
        response_device_ids = {r.device_id for r in responses}

        stype = str(session_row.get("session_type", "") or "")
        counts: List[int] = []
        if stype == "poll":
            counts = [0 for _ in range(len(options))]
            for r in responses:
                if r.option_index is None:
                    continue
                try:
                    idx = int(r.option_index)
                except Exception:
                    continue
                if 0 <= idx < len(counts):
                    counts[idx] += 1

        def _display_name(did: str, fallback: str) -> str:
            return _bound_student_name(did) or fallback or did

        targets_detail = []
        # extras 提前解析（random_pick 名册模式 / quiz 统计都要用）
        extras_raw = str(session_row.get("extras_json", "") or "")
        try:
            extras_dict = json.loads(extras_raw) if extras_raw else {}
            if not isinstance(extras_dict, dict):
                extras_dict = {}
        except Exception:
            extras_dict = {}

        # random_pick 名册模式：targets/picked 都是 stu:{student_id} 伪 id，
        # 名单元信息（含重名 display_name、头像）存在 extras.students。
        roster_pick = stype == "random_pick" and (
            bool(extras_dict.get("roster_pick"))
            or any(str(did).startswith("stu:") for did in target_device_ids)
        )
        roster_students = (
            extras_dict.get("students")
            if roster_pick and isinstance(extras_dict.get("students"), dict)
            else {}
        )

        if roster_pick:
            # Old round records may contain targets without roster metadata.
            roster_students = dict(roster_students)
            for did in dict.fromkeys([str(x) for x in target_device_ids + options]):
                if not did.startswith("stu:"):
                    continue
                info = dict(roster_students.get(did) or {})
                label = str(info.get("display_name") or info.get("name") or "")
                if not label or label.startswith("stu:"):
                    student = get_student_by_id(did[4:]) or {}
                    name = str(student.get("name") or "").strip()
                    info.update(student_id=did[4:], name=name,
                                display_name=f"{name}({did[4:]})" if name else did[4:],
                                class_name=student.get("class_name") or info.get("class_name") or "")
                roster_students[did] = info
            extras_dict["roster_pick"] = True
            extras_dict["students"] = roster_students

        # random_pick 头像映射（设备模式：目标设备绑定的学生装备头像）
        def _student_id_of(did: str) -> str:
            if roster_pick:
                info = roster_students.get(did) or {}
                return str(info.get("student_id", "") or "").strip()
            snap = snapshot_map.get(did) if isinstance(snapshot_map, dict) else None
            if isinstance(snap, dict) and str(snap.get("student_id", "") or "").strip():
                return str(snap.get("student_id"))
            return str(((binding_map or {}).get(did) or {}).get("student_id", "") or "").strip()

        pick_avatar_map: Dict[str, str] = {}
        if stype in ("random_pick", "number_bomb") and not roster_pick:
            try:
                pick_avatar_map = get_student_avatar_file_id_map(
                    [_student_id_of(str(x)) for x in target_device_ids]
                )
            except Exception:
                pick_avatar_map = {}

        def _bomb_avatar(did: str) -> str:
            players = extras_dict.get("players")
            if isinstance(players, dict):
                p = players.get(did)
                if isinstance(p, dict) and p.get("avatar_file_id"):
                    return str(p.get("avatar_file_id") or "")
            return pick_avatar_map.get(_student_id_of(did), "")

        for did in [str(x) for x in target_device_ids]:
            if roster_pick:
                rinfo = roster_students.get(did) or {}
                display = str(rinfo.get("display_name") or rinfo.get("name") or did)
                targets_detail.append(
                    {
                        "id": did,
                        "name": display,
                        "bound_student_name": display,
                        "status": "",
                        "ip": "",
                        "group_id": None,
                        "group_name": str(rinfo.get("class_name") or ""),
                        "responded": did in response_device_ids,
                        "avatar_file_id": str(rinfo.get("avatar_file_id") or ""),
                    }
                )
                continue
            info = devices_map.get(did) or {"id": did, "name": did, "status": "", "ip": "", "group_id": None, "group_name": ""}
            bound_name = _bound_student_name(did)
            targets_detail.append(
                {
                    "id": did,
                    "name": info.get("name") or did,
                    "bound_student_name": bound_name,
                    "status": info.get("status") or "",
                    "ip": info.get("ip") or "",
                    "group_id": info.get("group_id"),
                    "group_name": info.get("group_name") or "",
                    "responded": did in response_device_ids,
                    "avatar_file_id": (
                        pick_avatar_map.get(_student_id_of(did), "")
                        if stype == "random_pick"
                        else (_bomb_avatar(did) if stype == "number_bomb" else "")
                    ),
                }
            )

        picked_list: List[dict] = []
        if stype == "random_pick":
            for did in [str(x) for x in options]:
                snapshot = (extras_dict.get("picked_snapshot") or {}).get(did)
                if isinstance(snapshot, dict) and not roster_pick:
                    picked_list.append(snapshot)
                    continue
                if roster_pick:
                    rinfo = roster_students.get(did) or {}
                    picked_list.append({
                        "id": did,
                        "name": str(rinfo.get("display_name") or rinfo.get("name") or did),
                        "avatar_file_id": str(rinfo.get("avatar_file_id") or ""),
                    })
                    continue
                info = devices_map.get(did) or {}
                picked_list.append({
                    "id": did,
                    "name": _display_name(did, str(info.get("name") or did)),
                    "avatar_file_id": pick_avatar_map.get(_student_id_of(did), ""),
                })

        response_detail_list = [
            {
                "id": int(r.id),
                "device_id": r.device_id,
                "device_name": r.device_name,
                "student_name": str(getattr(r, "student_name", "") or "").strip() or _bound_student_name(r.device_id),
                "group_id": r.group_id,
                "group_name": r.group_name,
                "action": r.action,
                "option_index": int(r.option_index),
                "payload": _safe_payload(r.payload_json),
                "created_at": r.created_at,
            }
            for r in responses
        ]

        quiz_stats: Dict[str, Any] = {}
        if stype == "quick_quiz":
            correct_answer = extras_dict.get("correct_answer") or []
            if not isinstance(correct_answer, list):
                correct_answer = []
            correct_set = {int(x) for x in correct_answer if isinstance(x, (int, float)) or (isinstance(x, str) and x.lstrip("-").isdigit())}
            qtype = str(extras_dict.get("question_type") or "single").strip()
            opt_count = len(extras_dict.get("options") or [])
            per_option_counts = [0 for _ in range(opt_count)]
            correct_count = 0
            for item in response_detail_list:
                payload = item.get("payload") or {}
                selected_raw = payload.get("selected")
                if not isinstance(selected_raw, list):
                    selected_raw = []
                selected_set = {int(x) for x in selected_raw if isinstance(x, (int, float)) or (isinstance(x, str) and str(x).lstrip("-").isdigit())}
                for idx in selected_set:
                    if 0 <= idx < opt_count:
                        per_option_counts[idx] += 1
                if qtype == "multiple":
                    is_correct = (selected_set == correct_set) and len(correct_set) > 0
                else:
                    is_correct = (selected_set == correct_set) and len(correct_set) == 1
                item["is_correct"] = bool(is_correct)
                item["selected"] = sorted(selected_set)
                if is_correct:
                    correct_count += 1
            total = len(response_detail_list)
            quiz_stats = {
                "question_type": qtype,
                "option_count": opt_count,
                "correct_count": correct_count,
                "per_option_counts": per_option_counts,
                "accuracy": round((correct_count / total) * 100, 1) if total > 0 else 0.0,
                "results_revealed": bool(extras_dict.get("results_revealed", False)),
            }

        if stype == "number_bomb":
            extras_dict = dict(extras_dict)
            if str(session_row.get("status", "") or "") != "closed":
                extras_dict["bomb"] = None
                extras_dict["bomb_revealed"] = False
            else:
                extras_dict["bomb_revealed"] = True

        return {
            # 服务器当前时钟:WebUI 倒计时用它与本地收到时刻求偏差(skew)后再算剩余,
            # 浏览器与服务器时钟不同步/时区差不再扭曲倒计时。
            "server_now": now_iso_ms(),
            "session": {
                "id": int(session_row["id"]),
                "type": stype,
                "status": str(session_row.get("status", "") or ""),
                "title": str(session_row.get("title", "") or ""),
                "question": str(session_row.get("question", "") or ""),
                "options": options,
                "created_at": str(session_row.get("created_at", "") or ""),
                "created_by": str(session_row.get("created_by", "") or ""),
                "started_at": str(session_row.get("started_at", "") or ""),
                "expires_at": str(session_row.get("expires_at", "") or ""),
                "closed_at": str(session_row.get("closed_at", "") or ""),
                "target_device_ids": [str(x) for x in target_device_ids],
                "target_group_ids": [int(x) for x in target_group_ids if str(x).isdigit()],
                "winner_device_id": str(session_row.get("winner_device_id", "") or ""),
                "winner_at": str(session_row.get("winner_at", "") or ""),
                "extras": extras_dict,
            },
            "targets": targets_detail,
            "responses": response_detail_list,
            "stats": {
                "target_count": len(target_device_ids),
                "response_count": len(responses),
                "absent_count": max(0, len(target_device_ids) - len(responses)) if stype == "rollcall" else 0,
                "poll_counts": counts,
                "quiz": quiz_stats,
            },
            "picked": picked_list,
            "round": extras_dict.get("pick_round") if stype == "random_pick" else None,
        }


def get_group_by_id(group_id: int) -> Optional[DeviceGroup]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM device_groups WHERE id=?", (group_id,)).fetchone()
        if row:
            return DeviceGroup(**dict(row))
    return None


def list_groups() -> List[DeviceGroup]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM device_groups ORDER BY name ASC").fetchall()
        return [DeviceGroup(**dict(row)) for row in rows]


def create_group(name: str) -> DeviceGroup:
    value = (name or "").strip()
    if not value:
        raise ValueError("group name is empty")
    now = now_iso()
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO device_groups(name, created_at, updated_at) VALUES(?,?,?)",
            (value, now, now),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM device_groups WHERE id=?", (cur.lastrowid,)).fetchone()
        return DeviceGroup(**dict(row))


def _ensure_group_by_name(conn, name: str) -> None:
    """在既有连接内确保存在同名设备分组（班级与设备分组按名称联动）。

    学生导入/新增时遇到尚不存在的班级名，自动建一个同名 ``device_groups``，
    使该班级在「课堂控制」里立刻可被控制——做到"一处建班、两边可用"。
    设备分组名约束为 1-64 字符且唯一：超长则跳过(该班仍可用，只是不自动建组)，
    冲突则静默忽略。绝不抛错打断学生写入。
    """
    value = (name or "").strip()
    if not value or len(value) > 64:
        return
    try:
        if conn.execute("SELECT 1 FROM device_groups WHERE name=?", (value,)).fetchone():
            return
        now = now_iso()
        conn.execute(
            "INSERT OR IGNORE INTO device_groups(name, created_at, updated_at) VALUES(?,?,?)",
            (value, now, now),
        )
    except sqlite3.OperationalError:
        pass


def update_group_name(group_id: int, name: str) -> Optional[DeviceGroup]:
    value = (name or "").strip()
    if not value:
        raise ValueError("group name is empty")
    now = now_iso()
    with get_db() as conn:
        old_row = conn.execute("SELECT name FROM device_groups WHERE id=?", (group_id,)).fetchone()
        old_name = str(old_row["name"]) if old_row else ""
        cur = conn.execute(
            "UPDATE device_groups SET name=?, updated_at=? WHERE id=?",
            (value, now, group_id),
        )
        conn.execute(
            "UPDATE devices SET group_name=? WHERE group_id=?",
            (value, group_id),
        )
        # 名称联动：设备分组改名时，同步把同名学生班级（主班 + 附加班）一起改名。
        # 班级在系统里以名称为锚（无独立实体），仅改组名会让名册留在旧名上。
        if old_name and old_name != value and (cur.rowcount or 0) > 0:
            try:
                conn.execute(
                    "UPDATE students SET class_name=?, updated_at=? WHERE class_name=?",
                    (value, now, old_name),
                )
                # 先清掉可能与新名冲突的附加班行（合并语义，避免 PK 冲突），再改名
                conn.execute("DELETE FROM student_class_memberships WHERE class_name=?", (value,))
                conn.execute(
                    "UPDATE student_class_memberships SET class_name=? WHERE class_name=?",
                    (value, old_name),
                )
                # 维持"附加班不含主班"不变式
                conn.execute(
                    "DELETE FROM student_class_memberships "
                    "WHERE (student_id, class_name) IN "
                    "(SELECT s.student_id, s.class_name FROM students s WHERE s.class_name=?)",
                    (value,),
                )
            except sqlite3.OperationalError as exc:
                if "no such table" not in str(exc).lower() and "no such column" not in str(exc).lower():
                    raise
        conn.commit()
        if (cur.rowcount or 0) <= 0:
            return None
        row = conn.execute("SELECT * FROM device_groups WHERE id=?", (group_id,)).fetchone()
        return DeviceGroup(**dict(row)) if row else None


def delete_group(group_id: int) -> bool:
    with get_db() as conn:
        conn.execute(
            "UPDATE devices SET group_id=NULL, group_name='' WHERE group_id=?",
            (group_id,),
        )
        # 显式清理 group_teachers 及三层管控策略的 group 层孤儿行 (FK cascade 未启用)
        conn.execute("DELETE FROM group_teachers WHERE group_id=?", (group_id,))
        gid_s = str(int(group_id))
        for layer_table in (
            "file_intercept_rules",
            "file_intercept_exceptions",
            "file_control_enable_overrides",
            "classroom_app_policies",
            "classroom_app_policy_keywords",
            "app_policy_enable_overrides",
        ):
            try:
                conn.execute(
                    f"DELETE FROM {layer_table} WHERE layer='group' AND target_id=?",
                    (gid_s,),
                )
            except sqlite3.OperationalError:
                pass
        cur = conn.execute("DELETE FROM device_groups WHERE id=?", (group_id,))
        conn.commit()
        return (cur.rowcount or 0) > 0


def hash_password(password: str, salt: str = None) -> str:
    if salt is None:
        salt = secrets.token_hex(16)
    hashed = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 100000)
    return f"{salt}${hashed.hex()}"


def verify_password(password: str, password_hash: str) -> bool:
    try:
        salt, hashed = password_hash.split('$')
        return hash_password(password, salt) == password_hash
    except Exception:
        return False


def get_user_by_username(username: str) -> Optional[User]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if row:
            return User(**dict(row))
        return None


def create_user(username: str, password: str, role: str = "teacher") -> User:
    with get_db() as conn:
        password_hash = hash_password(password)
        now = now_iso()
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at, must_change_password) VALUES (?, ?, ?, ?, 0)",
            (username, password_hash, role, now)
        )
        conn.commit()
        return get_user_by_username(username)


def ensure_admin_user(username: str, password: str):
    """确保管理员用户存在"""
    user = get_user_by_username(username)
    if user is None:
        create_user(username, password, "admin")


def set_user_must_change_password(username: str, must_change: bool) -> bool:
    """设置用户必须修改密码标记。"""
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE users SET must_change_password=? WHERE username=?",
            (1 if must_change else 0, username),
        )
        conn.commit()
        return cur.rowcount > 0


def update_user_password(username: str, new_password: str) -> bool:
    """更新用户密码，并清除 must_change_password 标记。"""
    if not new_password:
        return False

    with get_db() as conn:
        password_hash = hash_password(new_password)
        cur = conn.execute(
            "UPDATE users SET password_hash=?, must_change_password=0 WHERE username=?",
            (password_hash, username),
        )
        conn.commit()
        return cur.rowcount > 0


def get_user_by_id(user_id: int) -> Optional[User]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        return User(**dict(row)) if row else None


def list_groups_for_teacher(teacher_user_id: int) -> List[int]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT group_id FROM group_teachers WHERE teacher_user_id=?",
            (teacher_user_id,),
        ).fetchall()
        return [int(r["group_id"]) for r in rows]


def list_devices_for_teacher(teacher_user_id: int) -> List[str]:
    """返回教师所属班级下所有 device_id (按设备 id 升序去重)。"""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT d.id FROM devices d
            JOIN group_teachers gt ON gt.group_id = d.group_id
            WHERE gt.teacher_user_id = ?
            ORDER BY d.id ASC
            """,
            (teacher_user_id,),
        ).fetchall()
        return [str(r["id"]) for r in rows]


def list_group_names_for_teacher(teacher_user_id: int) -> List[str]:
    """返回教师所属班级（device_groups）的名称列表。

    班级名即 ``students.class_name`` 的字面值（一处建班、两边可用），
    用于把"班级指派"映射到学生名册可见性。
    """
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT g.name FROM device_groups g
            JOIN group_teachers gt ON gt.group_id = g.id
            WHERE gt.teacher_user_id = ?
            ORDER BY g.name ASC
            """,
            (teacher_user_id,),
        ).fetchall()
        return [str(r["name"]) for r in rows if str(r["name"] or "")]


def set_group_teachers(group_id: int, teacher_user_ids: List[int], assigned_by: Optional[int] = None) -> None:
    """整体替换某班级的教师列表(m:n)。"""
    now = now_iso()
    with get_db() as conn:
        conn.execute("DELETE FROM group_teachers WHERE group_id=?", (group_id,))
        for tid in teacher_user_ids:
            conn.execute(
                "INSERT OR IGNORE INTO group_teachers (group_id, teacher_user_id, assigned_at, assigned_by) "
                "VALUES (?, ?, ?, ?)",
                (group_id, int(tid), now, assigned_by),
            )
        conn.commit()


def create_sync_log(device_id: str, module: str, action: str, status: str, message: str = "") -> SyncLog:
    with get_db() as conn:
        now = now_iso()
        cursor = conn.execute(
            "INSERT INTO sync_logs (device_id, module, action, status, message, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (device_id, module, action, status, message, now)
        )
        conn.commit()
        return SyncLog(
            id=cursor.lastrowid,
            device_id=device_id,
            module=module,
            action=action,
            status=status,
            message=message,
            created_at=now
        )


SYNC_LOG_RETENTION_DAYS = 30


def cleanup_old_sync_logs(max_age_days: int = SYNC_LOG_RETENTION_DAYS,
                          batch_size: int = 5000) -> int:
    """删除 created_at 早于 max_age_days 天的 sync_logs 行，返回删除行数。

    分批删除、每批单独提交：首次在历史大库上运行可能要删数百万行，单个大事务会
    长时间持有写锁、撑大 WAL。走 idx_sync_logs_created 索引定位每批。
    只删行不 VACUUM——释放的页进 freelist 被后续写入复用，文件不会再增长；
    要缩小已膨胀的文件需停服跑 tools/compact_classroom_db.py。
    """
    days = max(1, int(max_age_days))
    size = max(1, int(batch_size))
    cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    total = 0
    with get_db() as conn:
        while True:
            cur = conn.execute(
                "DELETE FROM sync_logs WHERE id IN ("
                "SELECT id FROM sync_logs WHERE created_at < ? LIMIT ?)",
                (cutoff, size),
            )
            conn.commit()
            n = cur.rowcount or 0
            total += n
            if n < size:
                break
    return total


def get_sync_logs(device_id: str = None, limit: int = 100) -> List[SyncLog]:
    with get_db() as conn:
        if device_id:
            rows = conn.execute(
                "SELECT * FROM sync_logs WHERE device_id=? ORDER BY id DESC LIMIT ?",
                (device_id, limit)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM sync_logs ORDER BY id DESC LIMIT ?",
                (limit,)
            ).fetchall()
        return [SyncLog(**dict(row)) for row in rows]


def get_sync_logs_by_module_actions(module: str, actions: List[str], limit: int = 100) -> List[SyncLog]:
    safe_module = (module or "").strip()
    safe_actions = list(dict.fromkeys(
        str(action).strip() for action in (actions or []) if str(action).strip()
    ))
    if not safe_module or not safe_actions:
        return []
    safe_limit = max(1, min(int(limit or 100), 500))
    with get_db() as conn:
        # Bound each index lookup before merging: IN + ORDER BY can sort every
        # historical match, even though the UI only needs the latest receipts.
        rows = []
        for action in safe_actions:
            rows.extend(conn.execute(
                "SELECT * FROM sync_logs WHERE module=? AND action=? ORDER BY id DESC LIMIT ?",
                (safe_module, action, safe_limit),
            ).fetchall())
        rows = sorted(rows, key=lambda row: row["id"], reverse=True)[:safe_limit]
        return [SyncLog(**dict(row)) for row in rows]


def _sanitize_announce_level(level: str) -> str:
    value = str(level or "").strip().lower()
    return value if value in ("info", "warning", "error", "success") else "info"


def upsert_announce_receipt(
    *,
    announce_id: str,
    device_id: str,
    receipt_type: str,
    status: str = "success",
    message: str = "",
    student_id: str = "",
    student_name: str = "",
) -> Optional[AnnounceReceipt]:
    aid = str(announce_id or "").strip()
    did = str(device_id or "").strip()
    rtype = str(receipt_type or "").strip().lower()
    if not aid or not did or rtype not in ("delivered", "read"):
        return None

    safe_status = str(status or "").strip().lower()
    if safe_status not in ("success", "failed"):
        safe_status = "success"

    safe_message = str(message or "").strip()[:240]
    safe_student_id = str(student_id or "").strip()[:64]
    safe_student_name = str(student_name or "").strip()[:64]
    now = now_iso()

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO announce_receipts(
                announce_id, device_id, receipt_type, status, message, created_at,
                student_id, student_name
            ) VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(announce_id, device_id, receipt_type) DO UPDATE SET
                status=excluded.status,
                message=excluded.message,
                created_at=excluded.created_at,
                student_id=excluded.student_id,
                student_name=excluded.student_name
            """,
            (aid, did, rtype, safe_status, safe_message, now,
             safe_student_id, safe_student_name),
        )
        row = conn.execute(
            """
            SELECT * FROM announce_receipts
            WHERE announce_id=? AND device_id=? AND receipt_type=?
            """,
            (aid, did, rtype),
        ).fetchone()
        conn.commit()

    if row is None:
        return None
    return AnnounceReceipt(**dict(row))


def get_announce_receipts(announce_id: str, limit: int = 500) -> List[dict]:
    aid = str(announce_id or "").strip()
    if not aid:
        return []
    safe_limit = max(1, min(int(limit or 500), 2000))

    with get_db() as conn:
        target_rows = conn.execute(
            """
            SELECT device_id, command_status, command_error, command_updated_at
            FROM announce_targets
            WHERE announce_id=?
            ORDER BY device_id ASC
            LIMIT ?
            """,
            (aid, safe_limit),
        ).fetchall()

        receipt_rows = conn.execute(
            """
            SELECT device_id, receipt_type, status, message, created_at,
                   student_id, student_name
            FROM announce_receipts
            WHERE announce_id=?
            ORDER BY id DESC
            LIMIT ?
            """,
            (aid, safe_limit * 4),
        ).fetchall()

    by_device: Dict[str, dict] = {}
    for row in target_rows:
        did = str(row["device_id"] or "")
        if not did:
            continue
        by_device[did] = {
            "device_id": did,
            "command_status": str(row["command_status"] or "pending"),
            "command_error": str(row["command_error"] or ""),
            "command_updated_at": str(row["command_updated_at"] or ""),
            "delivered_at": "",
            "read_at": "",
            "receipt_status": "",
            "receipt_message": "",
            "student_id": "",
            "student_name": "",
        }

    for row in receipt_rows:
        did = str(row["device_id"] or "")
        if not did:
            continue
        item = by_device.setdefault(
            did,
            {
                "device_id": did,
                "command_status": "unknown",
                "command_error": "",
                "command_updated_at": "",
                "delivered_at": "",
                "read_at": "",
                "receipt_status": "",
                "receipt_message": "",
                "student_id": "",
                "student_name": "",
            },
        )

        receipt_type = str(row["receipt_type"] or "")
        created_at = str(row["created_at"] or "")
        if receipt_type == "delivered" and not item["delivered_at"]:
            item["delivered_at"] = created_at
        if receipt_type == "read" and not item["read_at"]:
            item["read_at"] = created_at
        if not item["receipt_status"]:
            item["receipt_status"] = str(row["status"] or "")
        if not item["receipt_message"]:
            item["receipt_message"] = str(row["message"] or "")
        # 优先使用 read 回执中的学生信息
        s_id = str(row["student_id"] or "").strip()
        s_name = str(row["student_name"] or "").strip()
        if s_id and not item["student_id"]:
            item["student_id"] = s_id
        if s_name and not item["student_name"]:
            item["student_name"] = s_name

    rows = list(by_device.values())
    rows.sort(key=lambda x: (x.get("read_at", ""), x.get("delivered_at", ""), x.get("command_updated_at", "")), reverse=True)
    return rows[:safe_limit]


def get_announce_student_status(announce_id: str) -> Dict[str, List[dict]]:
    """按学生名册返回某公告的已读/未读分类。

    分母 = 学生名册中 status='active' 的学生；
    已读 = 名册学生且在 announce_receipts 中有 receipt_type='read' 的记录（取最早 read_at）；
    未读 = 名册学生其余部分（即便他们未签到/未上线也计入未读）。
    """
    aid = str(announce_id or "").strip()
    if not aid:
        return {"read": [], "unread": []}

    with get_db() as conn:
        students = conn.execute(
            """
            SELECT student_id, name, class_name
            FROM students
            WHERE COALESCE(status,'active')='active'
            ORDER BY class_name ASC, student_id ASC
            """
        ).fetchall()

        # 同一学生可能在多个设备留下 read 回执；取最早的 read_at
        read_rows = conn.execute(
            """
            SELECT student_id, MIN(created_at) AS read_at
            FROM announce_receipts
            WHERE announce_id=? AND receipt_type='read' AND status='success'
              AND student_id IS NOT NULL AND student_id != ''
            GROUP BY student_id
            """,
            (aid,),
        ).fetchall()

    read_map: Dict[str, str] = {}
    for r in read_rows:
        sid = str(r["student_id"] or "").strip()
        if sid:
            read_map[sid] = str(r["read_at"] or "")

    read_list: List[dict] = []
    unread_list: List[dict] = []
    for s in students:
        sid = str(s["student_id"] or "").strip()
        if not sid:
            continue
        entry = {
            "student_id": sid,
            "student_name": str(s["name"] or ""),
            "class_name": str(s["class_name"] or ""),
        }
        if sid in read_map:
            entry["read_at"] = read_map[sid]
            read_list.append(entry)
        else:
            unread_list.append(entry)

    # 已读按时间倒序；未读按学号升序
    read_list.sort(key=lambda x: x.get("read_at", ""), reverse=True)
    return {"read": read_list, "unread": unread_list}


def update_announce_visibility(announce_id: str, visibility: str) -> bool:
    aid = str(announce_id or "").strip()
    vis = str(visibility or "").strip().lower()
    if not aid or vis not in ("visible", "hidden", "deleted"):
        return False
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE announce_batches SET visibility=? WHERE announce_id=?",
            (vis, aid),
        )
        conn.commit()
    return int(cur.rowcount or 0) > 0


def get_visible_announcements(limit: int = 50) -> List[dict]:
    safe_limit = max(1, min(int(limit or 50), 200))
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT announce_id, title, message, level, sender, created_at, visibility
            FROM announce_batches
            WHERE visibility='visible'
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()
    return [
        {
            "announce_id": str(r["announce_id"] or ""),
            "title": str(r["title"] or ""),
            "message": str(r["message"] or ""),
            "level": str(r["level"] or "info"),
            "sender": str(r["sender"] or ""),
            "created_at": str(r["created_at"] or ""),
            "visibility": str(r["visibility"] or "visible"),
        }
        for r in rows
    ]


def create_announce(
    announce_id: str,
    *,
    title: str,
    message: str,
    level: str,
    sender: str,
) -> AnnounceBatch:
    """创建全局公告（不绑定目标设备）。"""
    aid = str(announce_id or "").strip()
    if not aid:
        raise ValueError("announce_id is required")

    safe_title = str(title or "").strip()[:100]
    safe_message = str(message or "").strip()[:2000]
    safe_level = _sanitize_announce_level(level)
    safe_sender = str(sender or "").strip()[:64]
    now = now_iso()

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO announce_batches(announce_id, title, message, level, sender, total_targets, created_at, visibility)
            VALUES(?,?,?,?,?,0,?,'visible')
            """,
            (aid, safe_title, safe_message, safe_level, safe_sender, now),
        )
        conn.commit()

    return AnnounceBatch(
        announce_id=aid,
        title=safe_title,
        message=safe_message,
        level=safe_level,
        sender=safe_sender,
        total_targets=0,
        created_at=now,
        visibility="visible",
    )


def update_announce_content(
    announce_id: str,
    *,
    title: str,
    message: str,
    level: str,
) -> bool:
    """修改公告标题/内容/级别。"""
    aid = str(announce_id or "").strip()
    if not aid:
        return False
    safe_title = str(title or "").strip()[:100]
    safe_message = str(message or "").strip()[:2000]
    safe_level = _sanitize_announce_level(level)
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE announce_batches SET title=?, message=?, level=? WHERE announce_id=?",
            (safe_title, safe_message, safe_level, aid),
        )
        conn.commit()
    return int(cur.rowcount or 0) > 0


def list_announcements(
    limit: int = 50,
    visibility: str = "",
    sender: Optional[str] = None,
) -> List[dict]:
    """列出公告（含已读统计）。

    ``sender=None`` 返回所有公告 (admin 视角);传字符串则只返回该 sender 发布的。
    """
    safe_limit = max(1, min(int(limit or 50), 200))
    vis_filter = str(visibility or "").strip().lower()
    if vis_filter and vis_filter not in ("visible", "hidden", "deleted"):
        vis_filter = ""

    where_parts: List[str] = []
    params: List[Any] = []
    if vis_filter:
        where_parts.append("visibility=?")
        params.append(vis_filter)
    else:
        where_parts.append("visibility != 'deleted'")
    if sender is not None:
        where_parts.append("sender=?")
        params.append(sender)
    where_sql = " WHERE " + " AND ".join(where_parts)
    params.append(safe_limit)

    with get_db() as conn:
        batches = conn.execute(
            f"""
            SELECT announce_id, title, message, level, sender, total_targets, created_at, visibility
            FROM announce_batches{where_sql}
            ORDER BY created_at DESC LIMIT ?
            """,
            tuple(params),
        ).fetchall()

        # 已读进度的分母改用"学生名册中的总数"而非"投递回执数"——
        # 这样即使学生未签到/未上线也能看出真实已读比例。
        total_students = int(
            (conn.execute(
                "SELECT COUNT(*) AS c FROM students WHERE COALESCE(status,'active')='active'"
            ).fetchone() or {"c": 0})["c"]
        )

        out: List[dict] = []
        for b in batches:
            aid = str(b["announce_id"])
            # 已读学生数：按 student_id 去重（一个学生在多设备读过只算一次），排除空 student_id
            read_count = int(
                (conn.execute(
                    "SELECT COUNT(DISTINCT student_id) AS c FROM announce_receipts "
                    "WHERE announce_id=? AND receipt_type='read' AND status='success' "
                    "AND student_id IS NOT NULL AND student_id != ''",
                    (aid,),
                ).fetchone() or {"c": 0})["c"]
            )
            # 投递数（设备级）仍作为辅助指标保留
            delivered_count = int(
                (conn.execute(
                    "SELECT COUNT(*) AS c FROM announce_receipts "
                    "WHERE announce_id=? AND receipt_type='delivered' AND status='success'",
                    (aid,),
                ).fetchone() or {"c": 0})["c"]
            )
            out.append({
                "announce_id": aid,
                "title": str(b["title"] or ""),
                "message": str(b["message"] or ""),
                "level": str(b["level"] or "info"),
                "sender": str(b["sender"] or ""),
                "created_at": str(b["created_at"] or ""),
                "visibility": str(b["visibility"] or "visible"),
                "delivered_count": delivered_count,
                "read_count": read_count,
                "total_students": total_students,
            })
    return out


def resolve_student_for_device(device_id: str) -> tuple:
    """从活跃课堂会话解析 device_id → (session_id, student_id, student_name)。"""
    did = str(device_id or "").strip()
    if not did:
        return (None, "", "")
    with get_db() as conn:
        session_row = conn.execute(
            "SELECT id FROM class_sessions WHERE status='active' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not session_row:
            return (None, "", "")
        sid = session_row["id"]
        binding = conn.execute(
            "SELECT student_id, student_name FROM session_bindings "
            "WHERE session_id=? AND device_id=? AND unbound_at=''",
            (sid, did),
        ).fetchone()
        if not binding:
            return (sid, "", "")
        return (sid, str(binding["student_id"] or ""), str(binding["student_name"] or ""))


def create_audit_log(
    actor: str,
    action: str,
    result: str,
    device_id: str = "",
    client_ip: str = "",
    user_agent: str = "",
    detail: str = "",
) -> AuditLog:
    if not action:
        raise ValueError("action is required")
    if result not in ("success", "failed"):
        raise ValueError("result must be success/failed")

    actor_value = (actor or "").strip()[:64]
    action_value = action.strip()[:128]
    result_value = result
    device_value = (device_id or "").strip()[:128]
    ip_value = (client_ip or "").strip()[:64]
    ua_value = (user_agent or "").strip()[:256]
    detail_value = (detail or "").strip()[:1000]
    now = now_iso()

    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO audit_logs(actor, action, result, device_id, client_ip, user_agent, detail, created_at)
            VALUES(?,?,?,?,?,?,?,?)
            """,
            (actor_value, action_value, result_value, device_value, ip_value, ua_value, detail_value, now),
        )
        conn.commit()
        return AuditLog(
            id=int(cur.lastrowid),
            actor=actor_value,
            action=action_value,
            result=result_value,
            device_id=device_value,
            client_ip=ip_value,
            user_agent=ua_value,
            detail=detail_value,
            created_at=now,
        )


def query_audit_logs(
    actor: str = "",
    action: str = "",
    result: str = "",
    device_id: str = "",
    start_time: str = "",
    end_time: str = "",
    limit: int = 100,
) -> List[AuditLog]:
    safe_limit = 100
    try:
        safe_limit = int(limit)
    except Exception:
        safe_limit = 100
    safe_limit = max(1, min(safe_limit, 500))

    where = []
    params: List[str | int] = []

    actor_value = (actor or "").strip()
    action_value = (action or "").strip()
    result_value = (result or "").strip()
    device_value = (device_id or "").strip()
    start_value = (start_time or "").strip()
    end_value = (end_time or "").strip()

    if actor_value:
        where.append("actor = ?")
        params.append(actor_value)
    if action_value:
        where.append("action = ?")
        params.append(action_value)
    if result_value in ("success", "failed"):
        where.append("result = ?")
        params.append(result_value)
    if device_value:
        where.append("device_id = ?")
        params.append(device_value)
    if start_value:
        where.append("created_at >= ?")
        params.append(start_value)
    if end_value:
        where.append("created_at <= ?")
        params.append(end_value)

    sql = "SELECT * FROM audit_logs"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(safe_limit)

    with get_db() as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
    return [AuditLog(**dict(row)) for row in rows]


def _rc_safe_text(value: object, *, limit: int) -> str:
    if value is None:
        return ""
    try:
        s = str(value)
    except Exception:
        return ""
    return s.strip()[:limit]


def _rc_json_dumps(obj: object) -> str:
    try:
        return json.dumps(obj, ensure_ascii=False)
    except Exception:
        return "{}"


def _rc_json_loads_dict(raw: str) -> dict:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _student_has_identity_cols(conn: sqlite3.Connection) -> bool:
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(students)").fetchall()}
    return "account_uid" in cols and "auth_version" in cols


def get_student_by_id(student_id: str) -> Optional[dict]:
    """返回学生行；额外附 ``extra_classes`` 列表（附加班，不含主班）。"""
    sid = _rc_safe_text(student_id, limit=64)
    if not sid:
        return None
    with get_db() as conn:
        row = conn.execute("SELECT * FROM students WHERE student_id=?", (sid,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        try:
            m_rows = conn.execute(
                "SELECT class_name FROM student_class_memberships "
                "WHERE student_id=? ORDER BY class_name ASC",
                (sid,),
            ).fetchall()
            d["extra_classes"] = [str(r["class_name"] or "") for r in m_rows]
        except sqlite3.OperationalError:
            d["extra_classes"] = []
        return d


def list_student_memberships(student_id: str) -> List[str]:
    """单个学生的附加班名列表。"""
    sid = _rc_safe_text(student_id, limit=64)
    if not sid:
        return []
    with get_db() as conn:
        try:
            rows = conn.execute(
                "SELECT class_name FROM student_class_memberships "
                "WHERE student_id=? ORDER BY class_name ASC",
                (sid,),
            ).fetchall()
            return [str(r["class_name"] or "") for r in rows]
        except sqlite3.OperationalError:
            return []


def set_student_memberships(
    *,
    student_id: str,
    extra_classes: List[str],
    created_by: Optional[str] = None,
) -> List[str]:
    """把学生的"附加班"重置为给定列表（完全替换语义）。

    - 自动去重、去空、去掉与主班同名的项（主班不需要在附加班里再列一遍）。
    - ``created_by`` 非 None 时，仅当学生归属该教师才会改动；否则静默返回当前列表。
    - 返回最终持久化后的附加班列表。
    """
    sid = _rc_safe_text(student_id, limit=64)
    if not sid:
        raise ValueError("student_id 不能为空")
    cleaned: list[str] = []
    seen: set[str] = set()
    for c in extra_classes or []:
        v = _rc_safe_text(str(c), limit=100)
        if v and v not in seen:
            cleaned.append(v)
            seen.add(v)
    now = now_iso()
    with get_db() as conn:
        row = conn.execute(
            "SELECT class_name, created_by FROM students WHERE student_id=?",
            (sid,),
        ).fetchone()
        if row is None:
            raise ValueError("student not found")
        if created_by is not None and str(row["created_by"] or "") != created_by:
            # 教师不能操作别人的学生。返回当前数据库里的状态以维持只读不报错语义。
            existing = conn.execute(
                "SELECT class_name FROM student_class_memberships "
                "WHERE student_id=? ORDER BY class_name ASC",
                (sid,),
            ).fetchall()
            return [str(r["class_name"] or "") for r in existing]
        primary = str(row["class_name"] or "")
        old_extra = [
            str(r["class_name"] or "")
            for r in conn.execute(
                "SELECT class_name FROM student_class_memberships WHERE student_id=?",
                (sid,),
            ).fetchall()
        ]
        if primary:
            cleaned = [c for c in cleaned if c != primary]
        conn.execute(
            "DELETE FROM student_class_memberships WHERE student_id=?",
            (sid,),
        )
        if cleaned:
            conn.executemany(
                "INSERT INTO student_class_memberships(student_id, class_name, created_at) "
                "VALUES(?,?,?)",
                [(sid, c, now) for c in cleaned],
            )
            # 名称联动：附加班的新班级名也自动建同名设备分组
            for c in cleaned:
                _ensure_group_by_name(conn, c)
        conn.execute(
            "UPDATE students SET updated_at=? WHERE student_id=?",
            (now, sid),
        )
        conn.commit()
        return list(cleaned)


def upsert_student(
    *,
    student_id: str,
    name: str,
    class_name: str = "",
    status: str = "active",
    created_by: str = "",
) -> dict:
    """新增或更新学生。``created_by`` 仅在插入时写入,UPDATE 路径保留原创建者。"""
    sid = _rc_safe_text(student_id, limit=64)
    if not sid:
        raise ValueError("student_id 不能为空")

    sname = _rc_safe_text(name, limit=100)
    if not sname:
        raise ValueError("name 不能为空")

    sclass = _rc_safe_text(class_name, limit=100)
    sstatus = _rc_safe_text(status, limit=16).lower() or "active"
    if sstatus not in ("active", "inactive"):
        raise ValueError("status 不合法")

    now = now_iso()
    creator = _rc_safe_text(created_by, limit=64)
    with get_db() as conn:
        prev_row = conn.execute(
            "SELECT class_name FROM students WHERE student_id=?",
            (sid,),
        ).fetchone()
        old_class = str(prev_row["class_name"] or "") if prev_row is not None else ""
        if _student_has_identity_cols(conn):
            conn.execute(
                """
                INSERT INTO students(
                    student_id, name, class_name, status, created_at, updated_at,
                    created_by, account_uid, auth_version
                )
                VALUES(?,?,?,?,?,?,?,?,1)
                ON CONFLICT(student_id) DO UPDATE SET
                    name=excluded.name,
                    class_name=excluded.class_name,
                    status=excluded.status,
                    updated_at=excluded.updated_at,
                    account_uid=CASE
                        WHEN COALESCE(students.account_uid, '') = '' THEN excluded.account_uid
                        ELSE students.account_uid
                    END,
                    auth_version=CASE
                        WHEN LOWER(COALESCE(students.status, 'active')) != 'inactive'
                             AND LOWER(excluded.status) = 'inactive'
                        THEN COALESCE(students.auth_version, 1) + 1
                        ELSE COALESCE(students.auth_version, 1)
                    END
                """,
                (sid, sname, sclass, sstatus, now, now, creator, uuid.uuid4().hex),
            )
        else:
            conn.execute(
                """
                INSERT INTO students(student_id, name, class_name, status, created_at, updated_at, created_by)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(student_id) DO UPDATE SET
                    name=excluded.name,
                    class_name=excluded.class_name,
                    status=excluded.status,
                    updated_at=excluded.updated_at
                """,
                (sid, sname, sclass, sstatus, now, now, creator),
            )
        # 主班可能"吞掉"了一个已有附加班——比如某学生先被加进竞赛班作为附加，
        # 后来又被改成主班，附加班里那一行就成了冗余。维持"附加班不含主班"。
        if sclass:
            try:
                conn.execute(
                    "DELETE FROM student_class_memberships "
                    "WHERE student_id=? AND class_name=?",
                    (sid, sclass),
                )
            except sqlite3.OperationalError:
                pass
            # 名称联动：新班级名自动建同名设备分组
            _ensure_group_by_name(conn, sclass)
        try:
            m_extra = [
                str(r["class_name"] or "")
                for r in conn.execute(
                    "SELECT class_name FROM student_class_memberships WHERE student_id=?",
                    (sid,),
                ).fetchall()
            ]
        except sqlite3.OperationalError:
            m_extra = []
        conn.commit()
        row = conn.execute("SELECT * FROM students WHERE student_id=?", (sid,)).fetchone()
        if row is None:
            raise RuntimeError("failed to upsert student")
        d = dict(row)
        try:
            m_rows = conn.execute(
                "SELECT class_name FROM student_class_memberships "
                "WHERE student_id=? ORDER BY class_name ASC",
                (sid,),
            ).fetchall()
            d["extra_classes"] = [str(r["class_name"] or "") for r in m_rows]
        except sqlite3.OperationalError:
            d["extra_classes"] = []
        return d


def set_student_grade(student_id: str, grade: int) -> bool:
    """设置单个学生年级（0=未设置；1-16）。"""
    sid = _rc_safe_text(student_id, limit=64)
    if not sid:
        raise ValueError("student_id 不能为空")
    try:
        g = int(grade)
    except (TypeError, ValueError):
        raise ValueError("grade 不合法")
    if g < 0 or g > 16:
        raise ValueError("grade 不合法")
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE students SET grade=?, updated_at=? WHERE student_id=?",
            (g, now_iso(), sid),
        )
        conn.commit()
        return cur.rowcount > 0


def set_students_grade(student_ids: list[str], grade: int) -> int:
    """批量设置学生年级，返回实际更新行数。"""
    ids = [_rc_safe_text(str(s), limit=64) for s in (student_ids or [])]
    ids = [s for s in ids if s]
    if not ids:
        raise ValueError("student_ids 不能为空")
    try:
        g = int(grade)
    except (TypeError, ValueError):
        raise ValueError("grade 不合法")
    if g < 0 or g > 16:
        raise ValueError("grade 不合法")
    ph = ",".join("?" for _ in ids)
    with get_db() as conn:
        cur = conn.execute(
            f"UPDATE students SET grade=?, updated_at=? WHERE student_id IN ({ph})",
            (g, now_iso(), *ids),
        )
        conn.commit()
        return cur.rowcount


def list_students(
    *,
    class_name: str = "",
    status: str = "",
    limit: int = 1000,
    created_by: Optional[str] = None,
    visible_classes: Optional[List[str]] = None,
    with_balance: bool = False,
    currency: str = "default",
) -> List[dict]:
    """返回学生名册。每行附带 ``extra_classes: list[str]`` —— 该学生在
    ``student_class_memberships`` 里登记的"附加班"（不含主班）。

    ``class_name`` 过滤器同时匹配主班 *或* 附加班，于是按
    "高一(1)班"筛选时，附加班里挂了 "高一(1)班" 的学生也会出现。

    社区版不包含积分商城，``equipped_avatar_file_id`` 固定返回空串，
    ``with_balance=True`` 时返回兼容默认值 ``0`` / ``""``。
    """
    safe_limit = max(1, min(int(limit or 1000), 5000))
    where = []
    params: list[object] = []

    sclass = _rc_safe_text(class_name, limit=100)
    if sclass:
        # 主班 OR 附加班 都算命中。
        where.append(
            "(s.class_name=? OR EXISTS (SELECT 1 FROM student_class_memberships m "
            " WHERE m.student_id = s.student_id AND m.class_name=?))"
        )
        params.extend([sclass, sclass])

    sstatus = _rc_safe_text(status, limit=16).lower()
    if sstatus in ("active", "inactive"):
        where.append("s.status=?")
        params.append(sstatus)

    if created_by is not None:
        vclasses = [str(c) for c in (visible_classes or []) if str(c or "").strip()]
        if vclasses:
            ph = ",".join("?" for _ in vclasses)
            where.append(
                f"(s.created_by=? OR s.class_name IN ({ph}) OR EXISTS ("
                "SELECT 1 FROM student_class_memberships mv "
                f"WHERE mv.student_id = s.student_id AND mv.class_name IN ({ph})))"
            )
            params.append(created_by)
            params.extend(vclasses)
            params.extend(vclasses)
        else:
            where.append("s.created_by=?")
            params.append(created_by)

    sql = "SELECT s.* FROM students s"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY s.class_name ASC, s.student_id ASC LIMIT ?"
    params.append(safe_limit)

    with get_db() as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
        out: List[dict] = []
        sid_index: dict[str, dict] = {}
        for r in rows:
            d = dict(r)
            d["equipped_avatar_file_id"] = ""
            if with_balance:
                d["balance"] = 0
                d["balance_updated_at"] = ""
            d["extra_classes"] = []
            sid_index[str(d.get("student_id") or "")] = d
            out.append(d)
        # 一次性拉所有命中学生的附加班，避免 N+1。
        if sid_index:
            placeholders = ",".join("?" for _ in sid_index)
            try:
                m_rows = conn.execute(
                    f"SELECT student_id, class_name FROM student_class_memberships "
                    f"WHERE student_id IN ({placeholders}) ORDER BY class_name ASC",
                    tuple(sid_index.keys()),
                ).fetchall()
                for m in m_rows:
                    target = sid_index.get(str(m["student_id"] or ""))
                    if target is not None:
                        target["extra_classes"].append(str(m["class_name"] or ""))
            except sqlite3.OperationalError:
                # 迁移尚未跑到 v57 的旧库直接当作空。
                pass
        return out


def delete_student(*, student_id: str, created_by: Optional[str] = None) -> bool:
    """删除单个学生。``created_by`` 非 None 时仅当 students.created_by 匹配才删除 (教师模式)。

    级联清理 ``student_class_memberships``（声明性 CASCADE 而非数据库外键，
    保留与其他表一致的清理风格）。
    """
    sid = _rc_safe_text(student_id, limit=64)
    if not sid:
        raise ValueError("student_id 不能为空")
    with get_db() as conn:
        has_identity = _student_has_identity_cols(conn)
        sel_cols = "student_id, account_uid" if has_identity else "student_id, '' AS account_uid"
        if created_by is not None:
            t_rows = conn.execute(
                f"SELECT {sel_cols} FROM students WHERE student_id=? AND created_by=?",
                (sid, created_by),
            ).fetchall()
            cur = conn.execute(
                "DELETE FROM students WHERE student_id=? AND created_by=?",
                (sid, created_by),
            )
        else:
            t_rows = conn.execute(
                f"SELECT {sel_cols} FROM students WHERE student_id=?",
                (sid,),
            ).fetchall()
            cur = conn.execute("DELETE FROM students WHERE student_id=?", (sid,))
        if cur.rowcount > 0:
            try:
                conn.execute(
                    "DELETE FROM student_class_memberships WHERE student_id=?",
                    (sid,),
                )
            except sqlite3.OperationalError:
                pass
        conn.commit()
        return cur.rowcount > 0


def delete_students_batch(*, student_ids: list[str], created_by: Optional[str] = None) -> int:
    """批量删除学生，返回实际删除行数。``created_by`` 非 None 时仅删除该用户创建的学生。

    级联清理 ``student_class_memberships``（同 ``delete_student``）。
    """
    ids = []
    for raw in student_ids or []:
        v = _rc_safe_text(str(raw), limit=64)
        if v:
            ids.append(v)
    if not ids:
        raise ValueError("student_ids 不能为空")
    placeholders = ",".join("?" for _ in ids)
    with get_db() as conn:
        has_identity = _student_has_identity_cols(conn)
        sel_cols = "student_id, account_uid" if has_identity else "student_id, '' AS account_uid"
        if created_by is not None:
            # 先选出真正会被删除的 id，免得越权删除别人的 memberships。
            rows = conn.execute(
                f"SELECT {sel_cols} FROM students "
                f"WHERE student_id IN ({placeholders}) AND created_by=?",
                tuple(ids) + (created_by,),
            ).fetchall()
            deletable_targets = [(str(r[0]), str(r[1] or "")) for r in rows]
            deletable_ids = [sid for sid, _uid in deletable_targets]
            cur = conn.execute(
                f"DELETE FROM students WHERE student_id IN ({placeholders}) AND created_by=?",
                tuple(ids) + (created_by,),
            )
        else:
            rows = conn.execute(
                f"SELECT {sel_cols} FROM students WHERE student_id IN ({placeholders})",
                tuple(ids),
            ).fetchall()
            deletable_targets = [(str(r[0]), str(r[1] or "")) for r in rows]
            deletable_ids = list(ids)
            cur = conn.execute(
                f"DELETE FROM students WHERE student_id IN ({placeholders})",
                tuple(ids),
            )
        if deletable_ids:
            try:
                inner = ",".join("?" for _ in deletable_ids)
                conn.execute(
                    f"DELETE FROM student_class_memberships WHERE student_id IN ({inner})",
                    tuple(deletable_ids),
                )
            except sqlite3.OperationalError:
                pass
        conn.commit()
        return cur.rowcount


def rename_student_class(*, old_class: str, new_class: str, created_by: Optional[str] = None) -> int:
    """将所有班级名为 old_class 的学生批量改为 new_class，返回更新行数。

    - ``created_by`` 非 None 时仅影响该用户创建的学生 (避免改到别的老师的学生)。
    - 允许 new_class 已有同名学生（相当于将两个班级合并）。
    - old_class 和 new_class 都要求非空；相同则直接返回 0。

    同时把 ``student_class_memberships`` 里相关行的 ``class_name`` 一起改名：
    主班是字符串、附加班也是字符串，"班级"在系统里没有独立实体——改名只能
    靠这两路同时更新才不会留下指向旧名的孤儿附加班。
    教师模式下只迁那些主班归属于该教师的学生的附加班记录，
    其他教师的同名附加班保留旧名。

    返回的 ``rowcount`` 仍指 students 表里被改的主班行数（前端用于提示）。
    """
    old = _rc_safe_text(old_class, limit=100)
    new = _rc_safe_text(new_class, limit=100)
    if not old:
        raise ValueError("old_class 不能为空")
    if not new:
        raise ValueError("new_class 不能为空")
    if old == new:
        return 0
    now = now_iso()
    with get_db() as conn:
        if created_by is not None:
            cur = conn.execute(
                "UPDATE students SET class_name=?, updated_at=? WHERE class_name=? AND created_by=?",
                (new, now, old, created_by),
            )
        else:
            cur = conn.execute(
                "UPDATE students SET class_name=?, updated_at=? WHERE class_name=?",
                (new, now, old),
            )
        # 同步附加班：先删可能与新名冲突的旧 (sid, new) 行（合并语义，避免 PK 冲突），
        # 再把 (sid, old) 行重写成 (sid, new)。
        try:
            if created_by is not None:
                conn.execute(
                    "DELETE FROM student_class_memberships "
                    "WHERE class_name=? AND student_id IN "
                    "(SELECT student_id FROM students WHERE created_by=?)",
                    (new, created_by),
                )
                conn.execute(
                    "UPDATE student_class_memberships SET class_name=? "
                    "WHERE class_name=? AND student_id IN "
                    "(SELECT student_id FROM students WHERE created_by=?)",
                    (new, old, created_by),
                )
            else:
                conn.execute(
                    "DELETE FROM student_class_memberships WHERE class_name=?",
                    (new,),
                )
                conn.execute(
                    "UPDATE student_class_memberships SET class_name=? WHERE class_name=?",
                    (new, old),
                )
            # 改名后，如果某学生的主班与附加班同名（之前是附加班、现在主班合并过去），
            # 则去掉冗余附加班行，保持"附加班不含主班"的不变式。
            conn.execute(
                "DELETE FROM student_class_memberships "
                "WHERE (student_id, class_name) IN "
                "(SELECT s.student_id, s.class_name FROM students s "
                " WHERE s.class_name=?)",
                (new,),
            )
        except sqlite3.OperationalError:
            pass
        # 名称联动：把同名设备分组一起改名（组的 id 不变，网管规则/教师分配按 id 关联，
        # 改名只影响显示，安全）。新名已被其它分组占用则跳过——并表读取仍能兜底。
        try:
            if conn.execute("SELECT 1 FROM device_groups WHERE name=?", (new,)).fetchone() is None:
                conn.execute(
                    "UPDATE device_groups SET name=?, updated_at=? WHERE name=?",
                    (new, now, old),
                )
                conn.execute(
                    "UPDATE devices SET group_name=? "
                    "WHERE group_id IN (SELECT id FROM device_groups WHERE name=?)",
                    (new, new),
                )
        except sqlite3.OperationalError:
            pass
        conn.commit()
        return cur.rowcount


def rename_student_id(
    *,
    old_student_id: str,
    new_student_id: str,
    created_by: Optional[str] = None,
) -> bool:
    """把一个学号改名（学生 PK 迁移）。

    业务背景：学号是 ``students`` 的主键，又被多个学生相关表用作外键文本
    （签到、点名、公告回执、作业提交、多班级关系等）。如果只改
    ``students.student_id``，其他表里的旧学号瞬间变孤儿——所以必须在一个事务里
    把所有引用一起迁过去。

    - ``created_by`` 非 None 时仅允许该教师对其创建的学生改名。
    - 新学号必须未被占用（不支持"合并"语义；合并请走数据级别的迁移工具）。
    - 大小写敏感、前后空白会被剥；返回 True 仅表示 ``students`` 这一行被改名。
    """
    old_sid = _rc_safe_text(old_student_id, limit=64)
    new_sid = _rc_safe_text(new_student_id, limit=64)
    if not old_sid:
        raise ValueError("old_student_id 不能为空")
    if not new_sid:
        raise ValueError("new_student_id 不能为空")
    if old_sid == new_sid:
        return False

    # 学号字面通常只允许字母数字 + 部分符号，但本系统里历史数据极杂（甚至有中文姓名当
    # 学号），所以这里不再额外做格式校验，仅依赖长度上限。

    now = now_iso()
    with get_db() as conn:
        has_identity = _student_has_identity_cols(conn)
        # 业务校验：旧学号必须存在 + 归属正确；新学号必须没人占。
        old_sel = (
            "SELECT student_id, created_by, account_uid FROM students WHERE student_id=?"
            if has_identity
            else "SELECT student_id, created_by FROM students WHERE student_id=?"
        )
        old_row = conn.execute(old_sel, (old_sid,)).fetchone()
        if old_row is None:
            raise ValueError("student not found")
        if created_by is not None and str(old_row["created_by"] or "") != created_by:
            # 教师对别人的学生不放权，且不泄露"另一位老师有此学号"的事实。
            raise ValueError("student not found")
        clash = conn.execute(
            "SELECT 1 FROM students WHERE student_id=?",
            (new_sid,),
        ).fetchone()
        if clash is not None:
            raise ValueError("新学号已被占用")

        # 单事务批量迁移所有社区版引用表中的 student_id 列。
        single_col_tables = [
            ("rollcall_targets", "student_id"),
            ("session_bindings", "student_id"),
            ("announce_receipts", "student_id"),
            ("session_roster", "student_id"),
            ("file_submissions", "student_id"),
            ("student_class_memberships", "student_id"),
        ]

        try:
            # 1) 改主表 PK —— 失败说明 students 表 PK 唯一性已被破坏（不应发生，已先检
            #    查过 clash），让异常往上抛由调用方/外层 abort 事务。
            if has_identity:
                kept_uid = str(old_row["account_uid"] or "") or uuid.uuid4().hex
                conn.execute(
                    "UPDATE students SET student_id=?, account_uid=?, "
                    "auth_version=COALESCE(auth_version, 1)+1, updated_at=? WHERE student_id=?",
                    (new_sid, kept_uid, now, old_sid),
                )
            else:
                conn.execute(
                    "UPDATE students SET student_id=?, updated_at=? WHERE student_id=?",
                    (new_sid, now, old_sid),
                )

            # 2) 普通的 student_id 列 —— 直接 UPDATE。
            for table, col in single_col_tables:
                try:
                    conn.execute(
                        f"UPDATE {table} SET {col}=? WHERE {col}=?",
                        (new_sid, old_sid),
                    )
                except sqlite3.OperationalError:
                    # 表不存在（早期迁移没跑到 / 单测部分建表）→ 跳过。
                    pass

            # 3) rollcall_attendance 用 (identity_type, identity_id) 储存学生。
            try:
                conn.execute(
                    "UPDATE rollcall_attendance SET identity_id=? "
                    "WHERE identity_type='student' AND identity_id=?",
                    (new_sid, old_sid),
                )
            except sqlite3.OperationalError:
                pass
            try:
                conn.execute(
                    "UPDATE rollcall_audit_events SET target_identity_id=? "
                    "WHERE target_identity_type='student' AND target_identity_id=?",
                    (new_sid, old_sid),
                )
            except sqlite3.OperationalError:
                pass

            conn.commit()
        except Exception:
            conn.rollback()
            raise

    return True


def list_own_student_class_names(created_by: str) -> List[str]:
    """返回某创建者名下学生的班级名（主班 + 附加班）去重列表。

    用于教师「班级名下拉」的可见集，替代对 list_students 的整表扫描
    （避免拉全部行 + 多表 JOIN 只为取班级名）。
    """
    who = str(created_by or "").strip()
    if not who:
        return []
    values: set[str] = set()
    with get_db() as conn:
        rows = conn.execute(
            "SELECT DISTINCT TRIM(class_name) AS c FROM students "
            "WHERE created_by=? AND TRIM(COALESCE(class_name,'')) <> ''",
            (who,),
        ).fetchall()
        for r in rows:
            v = str(r["c"] or "").strip()
            if v:
                values.add(v)
        try:
            rows = conn.execute(
                "SELECT DISTINCT TRIM(m.class_name) AS c "
                "FROM student_class_memberships m "
                "JOIN students s ON s.student_id = m.student_id "
                "WHERE s.created_by=? AND TRIM(COALESCE(m.class_name,'')) <> ''",
                (who,),
            ).fetchall()
            for r in rows:
                v = str(r["c"] or "").strip()
                if v:
                    values.add(v)
        except sqlite3.OperationalError:
            # 迁移未到 v57 的旧库无 memberships 表，当作空。
            pass
    return sorted(values)


def list_student_class_names(*, limit: int = 2000) -> List[str]:
    """
    返回可用于前端“班级筛选”的班级名列表。

    兼容三类来源：
    1) students.class_name（教务导入/手工维护，主班）
    2) student_class_memberships.class_name（多班级附加班）
    3) device_groups.name（设备页/其他页面创建的班级分组）
    """
    safe_limit = max(1, min(int(limit or 2000), 5000))
    values: set[str] = set()

    with get_db() as conn:
        try:
            rows = conn.execute(
                """
                SELECT DISTINCT TRIM(class_name) AS c
                FROM students
                WHERE TRIM(COALESCE(class_name, '')) <> ''
                ORDER BY c ASC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
            for r in rows:
                v = _rc_safe_text(r["c"], limit=100)
                if v:
                    values.add(v)
        except Exception:
            pass

        # 附加班（v57 之后存在）。
        try:
            rows = conn.execute(
                """
                SELECT DISTINCT TRIM(class_name) AS c
                FROM student_class_memberships
                WHERE TRIM(COALESCE(class_name, '')) <> ''
                ORDER BY c ASC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
            for r in rows:
                v = _rc_safe_text(r["c"], limit=100)
                if v:
                    values.add(v)
        except Exception:
            pass

        # device_groups 是课堂旧体系的“班级/分组”来源；不要求 BYOD 表必然存在该表（单测可只建 BYOD 表）
        try:
            rows = conn.execute(
                """
                SELECT DISTINCT TRIM(name) AS c
                FROM device_groups
                WHERE TRIM(COALESCE(name, '')) <> ''
                ORDER BY c ASC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
            for r in rows:
                v = _rc_safe_text(r["c"], limit=100)
                if v:
                    values.add(v)
        except Exception:
            pass

    return sorted(values)


def set_student_password(
    *,
    student_id: str,
    password: str,
    must_change: bool = True,
    created_by: Optional[str] = None,
) -> bool:
    """为学生设置/重置登录密码。``created_by`` 非 None 时仅当学生归属该教师才生效。"""
    sid = _rc_safe_text(student_id, limit=64)
    if not sid:
        raise ValueError("student_id 不能为空")
    pwd = str(password or "")
    if len(pwd) < 4:
        raise ValueError("密码至少 4 位")
    if len(pwd) > 128:
        raise ValueError("密码过长")
    pwd_hash = hash_password(pwd)
    now = now_iso()
    with get_db() as conn:
        has_identity = _student_has_identity_cols(conn)
        ver_sql = ", auth_version=COALESCE(auth_version, 1)+1" if has_identity else ""
        if created_by is not None:
            cur = conn.execute(
                f"UPDATE students SET password_hash=?, password_set_at=?, "
                f"must_change_password=?{ver_sql}, updated_at=? WHERE student_id=? AND created_by=?",
                (pwd_hash, now, 1 if must_change else 0, now, sid, created_by),
            )
        else:
            cur = conn.execute(
                f"UPDATE students SET password_hash=?, password_set_at=?, "
                f"must_change_password=?{ver_sql}, updated_at=? WHERE student_id=?",
                (pwd_hash, now, 1 if must_change else 0, now, sid),
            )
        conn.commit()
        return cur.rowcount > 0


def clear_student_password(*, student_id: str, created_by: Optional[str] = None) -> bool:
    """清除学生密码（回退到"密码 == 学号"）。"""
    sid = _rc_safe_text(student_id, limit=64)
    if not sid:
        raise ValueError("student_id 不能为空")
    now = now_iso()
    with get_db() as conn:
        has_identity = _student_has_identity_cols(conn)
        ver_sql = ", auth_version=COALESCE(auth_version, 1)+1" if has_identity else ""
        if created_by is not None:
            cur = conn.execute(
                f"UPDATE students SET password_hash='', password_set_at='', "
                f"must_change_password=0{ver_sql}, updated_at=? WHERE student_id=? AND created_by=?",
                (now, sid, created_by),
            )
        else:
            cur = conn.execute(
                f"UPDATE students SET password_hash='', password_set_at='', "
                f"must_change_password=0{ver_sql}, updated_at=? WHERE student_id=?",
                (now, sid),
            )
        conn.commit()
        return cur.rowcount > 0


def verify_student_password(student_id: str, password: str) -> bool:
    """校验学生登录密码。

    ``password_hash`` 为空 → 回退"密码 == 学号"（兼容历史 / 未初始化）；
    非空 → pbkdf2 校验。
    """
    sid = _rc_safe_text(student_id, limit=64)
    if not sid:
        return False
    with get_db() as conn:
        row = conn.execute(
            "SELECT password_hash FROM students WHERE student_id=?", (sid,),
        ).fetchone()
    if row is None:
        return False
    pwd_hash = str(row["password_hash"] or "")
    if not pwd_hash:
        return str(password or "") == sid
    return verify_password(str(password or ""), pwd_hash)


def batch_init_student_passwords(
    *,
    student_ids: Optional[list] = None,
    class_name: str = "",
    mode: str = "random",
    must_change_password: bool = True,
    created_by: Optional[str] = None,
) -> list:
    """批量初始化学生密码，返回 ``[{student_id, name, password}]`` 供教师分发。

    - ``mode='random'`` → 每生生成 6 位随机密码（去除易混字符）。
    - ``mode='student_id'`` → 初始密码 = 学号原文。
    - ``mode='last6'`` → 学号后 6 位（学号是手机号时直接当后 6 位）；
      学号长度 < 6 时回落到学号原文（避免产出空密码或更短密码触发服务端 4 位下限）。

    ``must_change_password=True``（默认）→ 学生首登强制改密；False → 不要求改密，
    适合"教师为了方便统一发了简单密码、不希望学生再改"的轻量场景。
    """
    targets = list_students(
        class_name=class_name, status="active", limit=5000, created_by=created_by,
    )
    if student_ids:
        wanted = {_rc_safe_text(str(s), limit=64) for s in student_ids}
        targets = [t for t in targets if t["student_id"] in wanted]
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    must_change_flag = 1 if must_change_password else 0
    out: list = []
    now = now_iso()
    with get_db() as conn:
        has_identity = _student_has_identity_cols(conn)
        ver_sql = ", auth_version=COALESCE(auth_version, 1)+1" if has_identity else ""
        for t in targets:
            sid = str(t["student_id"])
            if mode == "student_id":
                pwd = sid
            elif mode == "last6":
                # 取后 6 位；学号短到 < 6 就用原文，避免出现 4 位以下密码
                pwd = sid[-6:] if len(sid) >= 6 else sid
            else:
                pwd = "".join(secrets.choice(alphabet) for _ in range(6))
            conn.execute(
                f"UPDATE students SET password_hash=?, password_set_at=?, "
                f"must_change_password=?{ver_sql}, updated_at=? WHERE student_id=?",
                (hash_password(pwd), now, must_change_flag, now, sid),
            )
            out.append({"student_id": sid, "name": t.get("name") or "", "password": pwd})
        conn.commit()
    return out


def list_student_login_logs(
    *,
    student_id: str = "",
    class_name: str = "",
    created_by: Optional[str] = None,
    limit: int = 500,
) -> List[dict]:
    """门户登录记录列表（按时间倒序）。

    ``created_by`` 非 None 时仅返回该教师名下学生的记录（admin 传 None 看全部）。
    迁移尚未跑到 v67 的旧库返回空列表。
    """
    safe_limit = max(1, min(int(limit or 500), 5000))
    where: list[str] = []
    params: list[object] = []

    sid = _rc_safe_text(student_id, limit=64)
    if sid:
        where.append("student_id=?")
        params.append(sid)
    sclass = _rc_safe_text(class_name, limit=100)
    if sclass:
        where.append("class_name=?")
        params.append(sclass)
    if created_by is not None:
        where.append("created_by=?")
        params.append(created_by)

    sql = "SELECT * FROM student_login_logs"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY login_at DESC, id DESC LIMIT ?"
    params.append(safe_limit)

    with get_db() as conn:
        try:
            rows = conn.execute(sql, tuple(params)).fetchall()
        except sqlite3.OperationalError:
            return []
        return [dict(r) for r in rows]


def import_students_csv(
    *,
    content_bytes: bytes,
    source_filename: str = "",
    imported_by: str = "",
    max_error_rows: int = 30,
    conflict: str = "overwrite",
    update_name: bool = True,
    update_class: bool = True,
    update_status: bool = True,
    allow_cross_owner: bool = False,
) -> dict:
    """
    导入固定学生（CSV）。

    - 支持表头：student_id/name/class_name/status
    - 兼容中文表头：学号/姓名/班级/状态

    重复学号（已存在）时的策略：

    - ``conflict="skip"``：跳过，不动已有学生；
    - ``conflict="overwrite"``：覆盖更新，且只更新勾选的字段
      （``update_name`` / ``update_class`` / ``update_status``）。
    - 教师（``allow_cross_owner=False``）导入的学号若已存在且不是本人创建的
      （含 created_by 为空的历史数据），一律计为失败行——与
      ``POST /api/students`` 的越权 403 同口径；admin 传 True 可覆盖任意学生。
    """
    if not isinstance(content_bytes, (bytes, bytearray)) or not content_bytes:
        raise ValueError("empty file")

    safe_name = _rc_safe_text(source_filename, limit=200)
    actor = _rc_safe_text(imported_by, limit=64)
    now = now_iso()

    sha256 = hashlib.sha256(bytes(content_bytes)).hexdigest()

    try:
        text = bytes(content_bytes).decode("utf-8-sig", errors="replace")
    except Exception:
        text = ""
    if not text.strip():
        raise ValueError("invalid csv encoding")

    import csv
    import io

    def _pick(row: dict, *keys: str) -> str:
        for k in keys:
            if k in row:
                return str(row.get(k) or "")
        return ""

    total_rows = 0
    ok_rows = 0
    failed_rows = 0
    created_rows = 0
    updated_rows = 0
    skipped_rows = 0
    errors: list[dict] = []
    seen_classes: set[str] = set()
    sync_classes: set[str] = set()

    with get_db() as conn:
        has_identity = _student_has_identity_cols(conn)
        try:
            conn.execute("BEGIN IMMEDIATE")
        except Exception:
            pass

        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            conn.rollback()
            raise ValueError("missing csv header")

        for idx, row in enumerate(reader, start=2):  # 1: header
            if not isinstance(row, dict):
                continue
            total_rows += 1

            student_id = _rc_safe_text(_pick(row, "student_id", "学号"), limit=64)
            name = _rc_safe_text(_pick(row, "name", "姓名"), limit=100)
            class_name = _rc_safe_text(_pick(row, "class_name", "班级"), limit=100)
            status = _rc_safe_text(_pick(row, "status", "状态"), limit=16).lower() or "active"
            if status not in ("active", "inactive"):
                status = "active"
            grade_raw = _pick(row, "grade", "年级").strip()
            grade_val = int(grade_raw) if grade_raw.isdigit() else 0

            if not student_id or not name:
                failed_rows += 1
                if len(errors) < max(1, int(max_error_rows or 30)):
                    errors.append(
                        {
                            "row": idx,
                            "student_id": student_id,
                            "name": name,
                            "class_name": class_name,
                            "error": "missing student_id or name",
                        }
                    )
                continue

            try:
                existing_sel = (
                    "SELECT name, class_name, status, created_by, account_uid, auth_version FROM students WHERE student_id=?"
                    if has_identity
                    else "SELECT name, class_name, status, created_by FROM students WHERE student_id=?"
                )
                existing = conn.execute(existing_sel, (student_id,)).fetchone()
                if existing is None:
                    if has_identity:
                        conn.execute(
                            """
                            INSERT INTO students(
                                student_id, name, class_name, status, created_at, updated_at,
                                created_by, account_uid, auth_version, grade
                            )
                            VALUES(?,?,?,?,?,?,?,?,1,?)
                            """,
                            (student_id, name, class_name, status, now, now, actor,
                             uuid.uuid4().hex, grade_val),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO students(student_id, name, class_name, status, created_at, updated_at, created_by)
                            VALUES(?,?,?,?,?,?,?)
                            """,
                            (student_id, name, class_name, status, now, now, actor),
                        )
                    created_rows += 1
                    ok_rows += 1
                    if class_name:
                        seen_classes.add(class_name)
                        sync_classes.add(class_name)
                else:
                    owner = str(existing["created_by"] or "")
                    if owner != actor and not allow_cross_owner:
                        raise ValueError("该学号已被其他用户创建, 不能修改")
                    if conflict == "skip":
                        skipped_rows += 1
                    else:
                        final_status = status if update_status else str(existing["status"] or "active")
                        if has_identity:
                            kept_uid = str(existing["account_uid"] or "") or uuid.uuid4().hex
                            prev_ver = max(1, int(existing["auth_version"] or 1))
                            prev_status = str(existing["status"] or "active").lower()
                            next_ver = prev_ver + 1 if (prev_status != "inactive" and final_status.lower() == "inactive") else prev_ver
                            conn.execute(
                                """
                                UPDATE students SET name=?, class_name=?, status=?, account_uid=?, auth_version=?, updated_at=?, grade=CASE WHEN ?>0 THEN ? ELSE grade END
                                WHERE student_id=?
                                """,
                                (
                                    name if update_name else str(existing["name"] or ""),
                                    class_name if update_class else str(existing["class_name"] or ""),
                                    final_status,
                                    kept_uid,
                                    next_ver,
                                    now,
                                    grade_val, grade_val,
                                    student_id,
                                ),
                            )
                        else:
                            conn.execute(
                                """
                                UPDATE students SET name=?, class_name=?, status=?, updated_at=?
                                WHERE student_id=?
                                """,
                                (
                                    name if update_name else str(existing["name"] or ""),
                                    class_name if update_class else str(existing["class_name"] or ""),
                                    final_status,
                                    now,
                                    student_id,
                                ),
                            )
                        updated_rows += 1
                        ok_rows += 1
                        final_class = class_name if update_class else str(existing["class_name"] or "")
                        if existing["class_name"]:
                            sync_classes.add(str(existing["class_name"]))
                        if final_class:
                            seen_classes.add(final_class)
                            sync_classes.add(final_class)
                        try:
                            for mr in conn.execute(
                                "SELECT class_name FROM student_class_memberships WHERE student_id=?",
                                (student_id,),
                            ).fetchall():
                                if mr["class_name"]:
                                    sync_classes.add(str(mr["class_name"]))
                        except sqlite3.OperationalError:
                            pass
            except Exception as exc:
                failed_rows += 1
                if len(errors) < max(1, int(max_error_rows or 30)):
                    errors.append(
                        {
                            "row": idx,
                            "student_id": student_id,
                            "name": name,
                            "class_name": class_name,
                            "error": str(exc) if isinstance(exc, ValueError) else f"{type(exc).__name__}: {exc}",
                        }
                    )

        # 名称联动：导入出现的新班级名自动建同名设备分组
        for cname in seen_classes:
            _ensure_group_by_name(conn, cname)

        cur = conn.execute(
            """
            INSERT INTO student_import_batches(
                source_filename, source_sha256, imported_by, created_at,
                total_rows, ok_rows, failed_rows, error_report_json
            ) VALUES(?,?,?,?,?,?,?,?)
            """,
            (
                safe_name,
                sha256,
                actor,
                now,
                int(total_rows),
                int(ok_rows),
                int(failed_rows),
                json.dumps(errors, ensure_ascii=False),
            ),
        )
        batch_id = int(cur.lastrowid)
        conn.commit()

    return {
        "created_rows": int(created_rows),
        "updated_rows": int(updated_rows),
        "skipped_rows": int(skipped_rows),
        "failed_rows": int(failed_rows),
        "batch": {
            "id": batch_id,
            "source_filename": safe_name,
            "source_sha256": sha256,
            "imported_by": actor,
            "created_at": now,
            "total_rows": int(total_rows),
            "ok_rows": int(ok_rows),
            "failed_rows": int(failed_rows),
            "error_rows": errors,
        },
    }


def _rc_generate_rollcall_session_code(conn) -> str:
    # 6-8 位短码；此处固定 6 位，字符集避开易混淆字符。
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    for _ in range(40):
        code = "".join(secrets.choice(alphabet) for _ in range(6))
        row = conn.execute("SELECT 1 FROM rollcall_sessions WHERE session_code=?", (code,)).fetchone()
        if row is None:
            return code
    raise RuntimeError("failed to allocate unique session_code")


def _rc_get_rollcall_session_row_by_id(conn, session_id: int) -> Optional[dict]:
    row = conn.execute("SELECT * FROM rollcall_sessions WHERE id=?", (int(session_id),)).fetchone()
    return dict(row) if row else None


def _rc_get_rollcall_session_row_by_code(conn, session_code: str) -> Optional[dict]:
    code = _rc_safe_text(session_code, limit=16).upper()
    if not code:
        return None
    row = conn.execute("SELECT * FROM rollcall_sessions WHERE session_code=?", (code,)).fetchone()
    return dict(row) if row else None


def _rc_write_rollcall_event(
    conn,
    *,
    session_id: int,
    event_type: str,
    actor_type: str,
    actor_id: str,
    target_identity_type: str = "",
    target_identity_id: str = "",
    ip: str = "",
    user_agent: str = "",
    detail: Optional[dict] = None,
    created_at: Optional[str] = None,
) -> None:
    now = created_at or now_iso()
    conn.execute(
        """
        INSERT INTO rollcall_audit_events(
            session_id, event_type, actor_type, actor_id,
            target_identity_type, target_identity_id,
            ip, user_agent, detail_json, created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?)
        """,
        (
            int(session_id),
            _rc_safe_text(event_type, limit=64),
            _rc_safe_text(actor_type, limit=16),
            _rc_safe_text(actor_id, limit=64) or "anonymous",
            _rc_safe_text(target_identity_type, limit=16),
            _rc_safe_text(target_identity_id, limit=64),
            _rc_safe_text(ip, limit=64),
            _rc_safe_text(user_agent, limit=256),
            _rc_json_dumps(detail or {}),
            now,
        ),
    )


def _rc_auto_close_rollcall_session_if_expired(conn, session_row: dict) -> dict:
    try:
        if str(session_row.get("status", "") or "") == "closed":
            return session_row
        expires_at = _rc_safe_text(session_row.get("expires_at", ""), limit=32)
        if not expires_at:
            return session_row
        from datetime import datetime as _dt

        exp = _dt.fromisoformat(expires_at)
        if _dt.now() <= exp:
            return session_row
    except Exception:
        # 非法 expires_at 不强制关闭，交由上层处理。
        return session_row

    now = now_iso()
    cur = conn.execute(
        """
        UPDATE rollcall_sessions
        SET status='closed', closed_at=?
        WHERE id=? AND status<>'closed'
        """,
        (now, int(session_row["id"])),
    )
    if (cur.rowcount or 0) > 0:
        _rc_write_rollcall_event(
            conn,
            session_id=int(session_row["id"]),
            event_type="close",
            actor_type="system",
            actor_id="system",
            detail={"reason": "expired"},
            created_at=now,
        )
        session_row["status"] = "closed"
        session_row["closed_at"] = now
    return session_row


def create_rollcall_session(
    *,
    title: str = "",
    class_name: str = "",
    expires_in_sec: int = 120,
    target_student_ids: List[str],
    created_by: str,
    ip: str = "",
    user_agent: str = "",
) -> dict:
    safe_title = _rc_safe_text(title, limit=100)
    safe_class = _rc_safe_text(class_name, limit=100)

    try:
        duration = int(expires_in_sec or 0)
    except Exception:
        duration = 0
    if duration <= 0:
        raise ValueError("expires_in_sec 必须为正数")

    cleaned: List[str] = []
    seen = set()
    for sid in target_student_ids or []:
        v = _rc_safe_text(sid, limit=64)
        if not v or v in seen:
            continue
        seen.add(v)
        cleaned.append(v)
    if not cleaned:
        raise ValueError("target_student_ids 不能为空")

    from datetime import timedelta

    now = now_iso()
    expires_at = (datetime.now() + timedelta(seconds=duration)).isoformat(timespec="seconds")

    with get_db() as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except Exception:
            pass

        placeholders = ",".join(["?"] * len(cleaned))
        rows = conn.execute(
            f"SELECT student_id, name, class_name, status FROM students WHERE student_id IN ({placeholders})",
            tuple(cleaned),
        ).fetchall()
        by_id = {str(r["student_id"]): dict(r) for r in rows}
        missing = [sid for sid in cleaned if sid not in by_id]
        if missing:
            conn.rollback()
            raise ValueError(f"students not found: {','.join(missing[:10])}")
        inactive = [sid for sid in cleaned if str(by_id[sid].get('status') or 'active') != 'active']
        if inactive:
            conn.rollback()
            raise ValueError(f"students inactive: {','.join(inactive[:10])}")

        code = _rc_generate_rollcall_session_code(conn)
        cur = conn.execute(
            """
            INSERT INTO rollcall_sessions(
                title, class_name_snapshot, status, created_by,
                created_at, started_at, expires_at, closed_at,
                session_code, mode
            ) VALUES(?,?,?,?,?,?,?,?,?,?)
            """,
            (
                safe_title,
                safe_class,
                "active",
                _rc_safe_text(created_by, limit=64) or "unknown",
                now,
                now,
                expires_at,
                "",
                code,
                "mixed",
            ),
        )
        session_id = int(cur.lastrowid)

        targets_rows: list[tuple] = []
        for sid in cleaned:
            srow = by_id.get(sid) or {}
            targets_rows.append(
                (
                    session_id,
                    sid,
                    _rc_safe_text(srow.get("name", ""), limit=100) or sid,
                    _rc_safe_text(srow.get("class_name", ""), limit=100),
                    None,
                )
            )
        conn.executemany(
            """
            INSERT OR IGNORE INTO rollcall_targets(
                session_id, student_id, student_name_snapshot, class_name_snapshot, import_batch_id
            ) VALUES(?,?,?,?,?)
            """,
            targets_rows,
        )

        _rc_write_rollcall_event(
            conn,
            session_id=session_id,
            event_type="start",
            actor_type="teacher",
            actor_id=_rc_safe_text(created_by, limit=64) or "unknown",
            ip=ip,
            user_agent=user_agent,
            detail={
                "title": safe_title,
                "class_name_snapshot": safe_class,
                "expires_at": expires_at,
                "session_code": code,
                "target_count": len(cleaned),
            },
            created_at=now,
        )

        conn.commit()
        row = conn.execute("SELECT * FROM rollcall_sessions WHERE id=?", (session_id,)).fetchone()
        if row is None:
            raise RuntimeError("failed to create rollcall session")
        session_row = dict(row)

    return {
        "session": {
            "id": int(session_row["id"]),
            "title": str(session_row.get("title") or ""),
            "class_name_snapshot": str(session_row.get("class_name_snapshot") or ""),
            "status": str(session_row.get("status") or ""),
            "created_by": str(session_row.get("created_by") or ""),
            "created_at": str(session_row.get("created_at") or ""),
            "started_at": str(session_row.get("started_at") or ""),
            "expires_at": str(session_row.get("expires_at") or ""),
            "closed_at": str(session_row.get("closed_at") or ""),
            "session_code": str(session_row.get("session_code") or ""),
            "mode": str(session_row.get("mode") or ""),
        },
        "join_url": f"/rollcall/join?code={session_row.get('session_code') or ''}",
    }


def get_rollcall_detail(session_id: int, *, events_limit: int = 500) -> Optional[dict]:
    try:
        sid = int(session_id)
    except Exception:
        return None
    if sid <= 0:
        return None

    safe_events_limit = max(1, min(int(events_limit or 500), 2000))

    with get_db() as conn:
        session_row = _rc_get_rollcall_session_row_by_id(conn, sid)
        if session_row is None:
            return None

        try:
            conn.execute("BEGIN IMMEDIATE")
        except Exception:
            pass
        session_row = _rc_auto_close_rollcall_session_if_expired(conn, session_row) or session_row
        conn.commit()

        targets = conn.execute(
            """
            SELECT student_id, student_name_snapshot, class_name_snapshot
            FROM rollcall_targets
            WHERE session_id=?
            ORDER BY id ASC
            """,
            (sid,),
        ).fetchall()

        attendance = conn.execute(
            """
            SELECT *
            FROM rollcall_attendance
            WHERE session_id=?
            ORDER BY checkin_at ASC, id ASC
            """,
            (sid,),
        ).fetchall()

        events = conn.execute(
            """
            SELECT *
            FROM rollcall_audit_events
            WHERE session_id=?
            ORDER BY id ASC
            LIMIT ?
            """,
            (sid, safe_events_limit),
        ).fetchall()

    attendance_rows = [dict(r) for r in attendance]

    student_att = {}
    revoked_count = 0
    risk_count = 0
    guest_count = 0
    for r in attendance_rows:
        identity_type = str(r.get("identity_type", "") or "")
        if identity_type == "student":
            student_att[str(r.get("identity_id") or "")] = r

        revoked_at = _rc_safe_text(r.get("revoked_at", ""), limit=32)
        if revoked_at:
            revoked_count += 1
            continue

        if str(r.get("risk_level") or "none") != "none":
            risk_count += 1
        if identity_type == "guest":
            guest_count += 1

    targets_detail = []
    present_count = 0
    proxy_count = 0
    for t in targets:
        tr = dict(t)
        student_id = str(tr.get("student_id") or "")
        att = student_att.get(student_id)
        revoked_at = _rc_safe_text(att.get("revoked_at", ""), limit=32) if att else ""
        responded = bool(att) and not revoked_at

        proxy_reason = ""
        proxy_by = ""
        if att and str(att.get("checkin_type") or "") == "teacher_proxy":
            extra = _rc_json_loads_dict(_rc_safe_text(att.get("extra_json", ""), limit=2000))
            proxy_reason = _rc_safe_text(extra.get("proxy_reason", ""), limit=200)
            proxy_by = _rc_safe_text(extra.get("proxy_by", ""), limit=64)

        if responded:
            present_count += 1
            if str(att.get("checkin_type") or "") == "teacher_proxy":
                proxy_count += 1
        targets_detail.append(
            {
                "student_id": student_id,
                "student_name_snapshot": str(tr.get("student_name_snapshot") or ""),
                "class_name_snapshot": str(tr.get("class_name_snapshot") or ""),
                "responded": responded,
                "revoked": bool(revoked_at),
                "checkin_type": str(att.get("checkin_type") or "") if att else "",
                "checkin_at": str(att.get("checkin_at") or "") if att else "",
                "proxy_reason": proxy_reason,
                "proxy_by": proxy_by,
                "revoked_at": str(att.get("revoked_at") or "") if att else "",
                "revoked_by": str(att.get("revoked_by") or "") if att else "",
                "revoke_reason": str(att.get("revoke_reason") or "") if att else "",
                "risk_level": str(att.get("risk_level") or "none") if att else "none",
                "risk_reason": str(att.get("risk_reason") or "") if att else "",
            }
        )

    target_count = len(targets_detail)
    absent_count = max(0, target_count - present_count)

    return {
        "session": {
            "id": int(session_row.get("id") or sid),
            "title": str(session_row.get("title") or ""),
            "class_name_snapshot": str(session_row.get("class_name_snapshot") or ""),
            "status": str(session_row.get("status") or ""),
            "created_by": str(session_row.get("created_by") or ""),
            "created_at": str(session_row.get("created_at") or ""),
            "started_at": str(session_row.get("started_at") or ""),
            "expires_at": str(session_row.get("expires_at") or ""),
            "closed_at": str(session_row.get("closed_at") or ""),
            "session_code": str(session_row.get("session_code") or ""),
            "mode": str(session_row.get("mode") or ""),
        },
        "targets": targets_detail,
        "attendance": attendance_rows,
        "stats": {
            "target_count": target_count,
            "present_count": present_count,
            "absent_count": absent_count,
            "proxy_count": proxy_count,
            "guest_count": guest_count,
            "revoked_count": revoked_count,
            "risk_count": risk_count,
        },
        "audit_events": [dict(e) for e in events],
    }


def _rc_session_must_be_active(session_row: dict) -> None:
    if str(session_row.get("status", "") or "") != "active":
        raise ValueError("session is closed")


def _rc_risk_for_checkin(conn, *, session_id: int, ip: str, user_agent: str) -> tuple[str, str]:
    # 最低限度风控：同 IP 短时间内频繁签到，便于后续对课审计。
    safe_ip = _rc_safe_text(ip, limit=64)
    if not safe_ip:
        return "none", ""
    try:
        from datetime import datetime as _dt, timedelta as _td

        window_start = (_dt.now() - _td(seconds=30)).isoformat(timespec="seconds")
        row = conn.execute(
            """
            SELECT COUNT(1) AS c
            FROM rollcall_attendance
            WHERE session_id=? AND ip=? AND checkin_at>=?
            """,
            (int(session_id), safe_ip, window_start),
        ).fetchone()
        c = int(row["c"] or 0) if row else 0
    except Exception:
        c = 0

    if c >= 8:
        return "high", "ip high frequency in 30s"
    if c >= 4:
        return "low", "ip frequent in 30s"

    safe_ua = _rc_safe_text(user_agent, limit=256)
    if safe_ua and c >= 4:
        return "low", "ua frequent in 30s"
    return "none", ""


def student_rollcall_checkin(
    *,
    session_code: str,
    student_id: str,
    ip: str = "",
    user_agent: str = "",
) -> dict:
    code = _rc_safe_text(session_code, limit=16).upper()
    if not code:
        raise ValueError("session_code 不能为空")
    sid = _rc_safe_text(student_id, limit=64)
    if not sid:
        raise ValueError("student_id 不能为空")

    with get_db() as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except Exception:
            pass

        session_row = _rc_get_rollcall_session_row_by_code(conn, code)
        if session_row is None:
            conn.rollback()
            raise ValueError("session not found")

        session_row = _rc_auto_close_rollcall_session_if_expired(conn, session_row) or session_row
        _rc_session_must_be_active(session_row)

        trow = conn.execute(
            """
            SELECT student_name_snapshot
            FROM rollcall_targets
            WHERE session_id=? AND student_id=?
            """,
            (int(session_row["id"]), sid),
        ).fetchone()
        if trow is None:
            conn.rollback()
            raise ValueError("student not in session targets")

        now = now_iso()
        risk_level, risk_reason = _rc_risk_for_checkin(
            conn,
            session_id=int(session_row["id"]),
            ip=ip,
            user_agent=user_agent,
        )

        conn.execute(
            """
            INSERT INTO rollcall_attendance(
                session_id, identity_type, identity_id,
                display_name_snapshot, checkin_type, checkin_at,
                ip, user_agent,
                revoked_at, revoked_by, revoke_reason,
                risk_level, risk_reason, extra_json
            ) VALUES(?,?,?,?,?,?,?,?, '', '', '', ?, ?, ?)
            ON CONFLICT(session_id, identity_type, identity_id) DO UPDATE SET
                display_name_snapshot=excluded.display_name_snapshot,
                checkin_type=excluded.checkin_type,
                checkin_at=excluded.checkin_at,
                ip=excluded.ip,
                user_agent=excluded.user_agent,
                revoked_at='',
                revoked_by='',
                revoke_reason='',
                risk_level=excluded.risk_level,
                risk_reason=excluded.risk_reason,
                extra_json=excluded.extra_json
            """,
            (
                int(session_row["id"]),
                "student",
                sid,
                _rc_safe_text(trow["student_name_snapshot"], limit=100) or sid,
                "self",
                now,
                _rc_safe_text(ip, limit=64),
                _rc_safe_text(user_agent, limit=256),
                risk_level,
                _rc_safe_text(risk_reason, limit=200),
                _rc_json_dumps({}),
            ),
        )

        _rc_write_rollcall_event(
            conn,
            session_id=int(session_row["id"]),
            event_type="student_checkin",
            actor_type="student",
            actor_id=sid,
            target_identity_type="student",
            target_identity_id=sid,
            ip=ip,
            user_agent=user_agent,
            detail={"risk_level": risk_level, "risk_reason": risk_reason},
            created_at=now,
        )

        conn.commit()
        return {"ok": True, "session_id": int(session_row["id"]), "checkin_at": now}


def guest_rollcall_checkin(
    *,
    session_code: str,
    name: str,
    ip: str = "",
    user_agent: str = "",
) -> dict:
    code = _rc_safe_text(session_code, limit=16).upper()
    if not code:
        raise ValueError("session_code 不能为空")
    guest_name = _rc_safe_text(name, limit=100)
    if not guest_name:
        raise ValueError("name 不能为空")

    with get_db() as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except Exception:
            pass

        session_row = _rc_get_rollcall_session_row_by_code(conn, code)
        if session_row is None:
            conn.rollback()
            raise ValueError("session not found")

        session_row = _rc_auto_close_rollcall_session_if_expired(conn, session_row) or session_row
        _rc_session_must_be_active(session_row)

        now = now_iso()
        guest_identity_id = f"g_{secrets.token_hex(16)}"
        risk_level, risk_reason = _rc_risk_for_checkin(
            conn,
            session_id=int(session_row["id"]),
            ip=ip,
            user_agent=user_agent,
        )

        conn.execute(
            """
            INSERT INTO rollcall_attendance(
                session_id, identity_type, identity_id,
                display_name_snapshot, checkin_type, checkin_at,
                ip, user_agent,
                revoked_at, revoked_by, revoke_reason,
                risk_level, risk_reason, extra_json
            ) VALUES(?,?,?,?,?,?,?,?, '', '', '', ?, ?, ?)
            """,
            (
                int(session_row["id"]),
                "guest",
                guest_identity_id,
                guest_name,
                "self",
                now,
                _rc_safe_text(ip, limit=64),
                _rc_safe_text(user_agent, limit=256),
                risk_level,
                _rc_safe_text(risk_reason, limit=200),
                _rc_json_dumps({}),
            ),
        )

        _rc_write_rollcall_event(
            conn,
            session_id=int(session_row["id"]),
            event_type="guest_checkin",
            actor_type="guest",
            actor_id=guest_identity_id,
            target_identity_type="guest",
            target_identity_id=guest_identity_id,
            ip=ip,
            user_agent=user_agent,
            detail={"name": guest_name, "risk_level": risk_level, "risk_reason": risk_reason},
            created_at=now,
        )

        conn.commit()
        return {
            "ok": True,
            "session_id": int(session_row["id"]),
            "guest_identity_id": guest_identity_id,
            "checkin_at": now,
        }


def teacher_proxy_rollcall_checkin(
    *,
    session_id: int,
    student_id: str,
    reason: str,
    actor: str,
    ip: str = "",
    user_agent: str = "",
) -> dict:
    try:
        sid = int(session_id)
    except Exception:
        raise ValueError("invalid session_id")
    if sid <= 0:
        raise ValueError("invalid session_id")

    stid = _rc_safe_text(student_id, limit=64)
    if not stid:
        raise ValueError("student_id 不能为空")
    sreason = _rc_safe_text(reason, limit=200)
    if not sreason:
        raise ValueError("reason 不能为空")

    with get_db() as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except Exception:
            pass

        session_row = _rc_get_rollcall_session_row_by_id(conn, sid)
        if session_row is None:
            conn.rollback()
            raise ValueError("session not found")

        session_row = _rc_auto_close_rollcall_session_if_expired(conn, session_row) or session_row
        _rc_session_must_be_active(session_row)

        trow = conn.execute(
            """
            SELECT student_name_snapshot
            FROM rollcall_targets
            WHERE session_id=? AND student_id=?
            """,
            (sid, stid),
        ).fetchone()
        if trow is None:
            conn.rollback()
            raise ValueError("student not in session targets")

        now = now_iso()
        risk_level, risk_reason = _rc_risk_for_checkin(
            conn,
            session_id=sid,
            ip=ip,
            user_agent=user_agent,
        )

        extra = {"proxy_reason": sreason, "proxy_by": _rc_safe_text(actor, limit=64), "proxy_at": now}
        conn.execute(
            """
            INSERT INTO rollcall_attendance(
                session_id, identity_type, identity_id,
                display_name_snapshot, checkin_type, checkin_at,
                ip, user_agent,
                revoked_at, revoked_by, revoke_reason,
                risk_level, risk_reason, extra_json
            ) VALUES(?,?,?,?,?,?,?,?, '', '', '', ?, ?, ?)
            ON CONFLICT(session_id, identity_type, identity_id) DO UPDATE SET
                display_name_snapshot=excluded.display_name_snapshot,
                checkin_type=excluded.checkin_type,
                checkin_at=excluded.checkin_at,
                ip=excluded.ip,
                user_agent=excluded.user_agent,
                revoked_at='',
                revoked_by='',
                revoke_reason='',
                risk_level=excluded.risk_level,
                risk_reason=excluded.risk_reason,
                extra_json=excluded.extra_json
            """,
            (
                sid,
                "student",
                stid,
                _rc_safe_text(trow["student_name_snapshot"], limit=100) or stid,
                "teacher_proxy",
                now,
                _rc_safe_text(ip, limit=64),
                _rc_safe_text(user_agent, limit=256),
                risk_level,
                _rc_safe_text(risk_reason, limit=200),
                _rc_json_dumps(extra),
            ),
        )

        _rc_write_rollcall_event(
            conn,
            session_id=sid,
            event_type="teacher_proxy_checkin",
            actor_type="teacher",
            actor_id=_rc_safe_text(actor, limit=64) or "unknown",
            target_identity_type="student",
            target_identity_id=stid,
            ip=ip,
            user_agent=user_agent,
            detail={"reason": sreason, "risk_level": risk_level, "risk_reason": risk_reason},
            created_at=now,
        )

        conn.commit()
        return {"ok": True, "session_id": sid, "student_id": stid, "checkin_at": now}


def teacher_revoke_rollcall_attendance(
    *,
    session_id: int,
    identity_type: str,
    identity_id: str,
    reason: str,
    actor: str,
    ip: str = "",
    user_agent: str = "",
) -> dict:
    try:
        sid = int(session_id)
    except Exception:
        raise ValueError("invalid session_id")
    if sid <= 0:
        raise ValueError("invalid session_id")

    itype = _rc_safe_text(identity_type, limit=16).lower()
    if itype not in ("student", "guest"):
        raise ValueError("identity_type 不合法")
    iid = _rc_safe_text(identity_id, limit=64)
    if not iid:
        raise ValueError("identity_id 不能为空")
    sreason = _rc_safe_text(reason, limit=200)
    if not sreason:
        raise ValueError("reason 不能为空")

    with get_db() as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except Exception:
            pass

        session_row = _rc_get_rollcall_session_row_by_id(conn, sid)
        if session_row is None:
            conn.rollback()
            raise ValueError("session not found")

        # 到期自动关闭仍允许撤销（对课纠错）
        session_row = _rc_auto_close_rollcall_session_if_expired(conn, session_row) or session_row

        arow = conn.execute(
            """
            SELECT *
            FROM rollcall_attendance
            WHERE session_id=? AND identity_type=? AND identity_id=?
            """,
            (sid, itype, iid),
        ).fetchone()
        if arow is None:
            conn.rollback()
            raise ValueError("attendance not found")
        before = dict(arow)

        now = now_iso()
        conn.execute(
            """
            UPDATE rollcall_attendance
            SET revoked_at=?, revoked_by=?, revoke_reason=?
            WHERE session_id=? AND identity_type=? AND identity_id=?
            """,
            (now, _rc_safe_text(actor, limit=64) or "unknown", sreason, sid, itype, iid),
        )
        after_row = conn.execute(
            """
            SELECT revoked_at, revoked_by, revoke_reason
            FROM rollcall_attendance
            WHERE session_id=? AND identity_type=? AND identity_id=?
            """,
            (sid, itype, iid),
        ).fetchone()
        after = dict(after_row) if after_row else {}

        _rc_write_rollcall_event(
            conn,
            session_id=sid,
            event_type="revoke",
            actor_type="teacher",
            actor_id=_rc_safe_text(actor, limit=64) or "unknown",
            target_identity_type=itype,
            target_identity_id=iid,
            ip=ip,
            user_agent=user_agent,
            detail={
                "reason": sreason,
                "before": {
                    "checkin_type": _rc_safe_text(before.get("checkin_type", ""), limit=32),
                    "checkin_at": _rc_safe_text(before.get("checkin_at", ""), limit=32),
                    "revoked_at": _rc_safe_text(before.get("revoked_at", ""), limit=32),
                },
                "after": {
                    "revoked_at": _rc_safe_text(after.get("revoked_at", ""), limit=32),
                    "revoked_by": _rc_safe_text(after.get("revoked_by", ""), limit=64),
                },
            },
            created_at=now,
        )

        conn.commit()
        return {"ok": True, "session_id": sid, "identity_type": itype, "identity_id": iid, "revoked_at": now}


def teacher_close_rollcall_session(
    *,
    session_id: int,
    reason: str,
    actor: str,
    ip: str = "",
    user_agent: str = "",
) -> dict:
    try:
        sid = int(session_id)
    except Exception:
        raise ValueError("invalid session_id")
    if sid <= 0:
        raise ValueError("invalid session_id")

    sreason = _rc_safe_text(reason, limit=200)
    if not sreason:
        raise ValueError("reason 不能为空")

    with get_db() as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except Exception:
            pass

        session_row = _rc_get_rollcall_session_row_by_id(conn, sid)
        if session_row is None:
            conn.rollback()
            raise ValueError("session not found")

        now = now_iso()
        cur = conn.execute(
            """
            UPDATE rollcall_sessions
            SET status='closed', closed_at=?
            WHERE id=? AND status<>'closed'
            """,
            (now, sid),
        )
        closed = (cur.rowcount or 0) > 0
        if closed:
            _rc_write_rollcall_event(
                conn,
                session_id=sid,
                event_type="close",
                actor_type="teacher",
                actor_id=_rc_safe_text(actor, limit=64) or "unknown",
                ip=ip,
                user_agent=user_agent,
                detail={"reason": sreason},
                created_at=now,
            )
        conn.commit()
        return {"ok": True, "session_id": sid, "closed": closed, "closed_at": now if closed else str(session_row.get("closed_at") or "")}


def export_rollcall_csv(
    *,
    session_id: int,
    actor: str,
    ip: str = "",
    user_agent: str = "",
) -> tuple[str, str]:
    """
    生成 CSV 内容（UTF-8），并写入 export 审计事件。
    返回 (filename, csv_text)。
    """
    try:
        sid = int(session_id)
    except Exception:
        raise ValueError("invalid session_id")
    if sid <= 0:
        raise ValueError("invalid session_id")

    with get_db() as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except Exception:
            pass

        session_row = _rc_get_rollcall_session_row_by_id(conn, sid)
        if session_row is None:
            conn.rollback()
            raise ValueError("session not found")

        session_row = _rc_auto_close_rollcall_session_if_expired(conn, session_row) or session_row

        targets = conn.execute(
            """
            SELECT student_id, student_name_snapshot, class_name_snapshot
            FROM rollcall_targets
            WHERE session_id=?
            ORDER BY id ASC
            """,
            (sid,),
        ).fetchall()
        attendance = conn.execute(
            """
            SELECT *
            FROM rollcall_attendance
            WHERE session_id=?
            ORDER BY checkin_at ASC, id ASC
            """,
            (sid,),
        ).fetchall()

        now = now_iso()
        _rc_write_rollcall_event(
            conn,
            session_id=sid,
            event_type="export",
            actor_type="teacher",
            actor_id=_rc_safe_text(actor, limit=64) or "unknown",
            ip=ip,
            user_agent=user_agent,
            detail={"format": "csv"},
            created_at=now,
        )
        conn.commit()

    session_code = _rc_safe_text(session_row.get("session_code", ""), limit=16)
    filename = f"rollcall_{sid}_{session_code or 'session'}.csv"

    att_rows = [dict(r) for r in attendance]
    student_att = {}
    for r in att_rows:
        if str(r.get("identity_type", "")) != "student":
            continue
        student_att[str(r.get("identity_id") or "")] = r

    columns = [
        "session_id",
        "session_code",
        "session_title",
        "class_name_snapshot",
        "session_status",
        "started_at",
        "expires_at",
        "closed_at",
        "identity_type",
        "identity_id",
        "display_name",
        "student_id",
        "class_name",
        "target_in_snapshot",
        "checkin_type",
        "checkin_at",
        "proxy_reason",
        "proxy_by",
        "revoked_at",
        "revoked_by",
        "revoke_reason",
        "risk_level",
        "risk_reason",
    ]

    import csv
    import io

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()

    # targets（固定学生，应到名单快照）
    for t in targets:
        tr = dict(t)
        student_id = _rc_safe_text(tr.get("student_id", ""), limit=64)
        name_snapshot = _rc_safe_text(tr.get("student_name_snapshot", ""), limit=100)
        class_snapshot = _rc_safe_text(tr.get("class_name_snapshot", ""), limit=100)
        ar = student_att.get(student_id) or {}
        extra = _rc_json_loads_dict(_rc_safe_text(ar.get("extra_json", ""), limit=2000))
        writer.writerow(
            {
                "session_id": sid,
                "session_code": session_code,
                "session_title": _rc_safe_text(session_row.get("title", ""), limit=100),
                "class_name_snapshot": _rc_safe_text(session_row.get("class_name_snapshot", ""), limit=100),
                "session_status": _rc_safe_text(session_row.get("status", ""), limit=16),
                "started_at": _rc_safe_text(session_row.get("started_at", ""), limit=32),
                "expires_at": _rc_safe_text(session_row.get("expires_at", ""), limit=32),
                "closed_at": _rc_safe_text(session_row.get("closed_at", ""), limit=32),
                "identity_type": "student",
                "identity_id": student_id,
                "display_name": name_snapshot,
                "student_id": student_id,
                "class_name": class_snapshot,
                "target_in_snapshot": 1,
                "checkin_type": _rc_safe_text(ar.get("checkin_type", ""), limit=32),
                "checkin_at": _rc_safe_text(ar.get("checkin_at", ""), limit=32),
                "proxy_reason": _rc_safe_text(extra.get("proxy_reason", ""), limit=200),
                "proxy_by": _rc_safe_text(extra.get("proxy_by", ""), limit=64),
                "revoked_at": _rc_safe_text(ar.get("revoked_at", ""), limit=32),
                "revoked_by": _rc_safe_text(ar.get("revoked_by", ""), limit=64),
                "revoke_reason": _rc_safe_text(ar.get("revoke_reason", ""), limit=200),
                "risk_level": _rc_safe_text(ar.get("risk_level", ""), limit=16),
                "risk_reason": _rc_safe_text(ar.get("risk_reason", ""), limit=200),
            }
        )

    # guests（临时学生签到记录）
    for r in att_rows:
        if str(r.get("identity_type", "")) != "guest":
            continue
        writer.writerow(
            {
                "session_id": sid,
                "session_code": session_code,
                "session_title": _rc_safe_text(session_row.get("title", ""), limit=100),
                "class_name_snapshot": _rc_safe_text(session_row.get("class_name_snapshot", ""), limit=100),
                "session_status": _rc_safe_text(session_row.get("status", ""), limit=16),
                "started_at": _rc_safe_text(session_row.get("started_at", ""), limit=32),
                "expires_at": _rc_safe_text(session_row.get("expires_at", ""), limit=32),
                "closed_at": _rc_safe_text(session_row.get("closed_at", ""), limit=32),
                "identity_type": "guest",
                "identity_id": _rc_safe_text(r.get("identity_id", ""), limit=64),
                "display_name": _rc_safe_text(r.get("display_name_snapshot", ""), limit=100),
                "student_id": "",
                "class_name": "",
                "target_in_snapshot": 0,
                "checkin_type": _rc_safe_text(r.get("checkin_type", ""), limit=32),
                "checkin_at": _rc_safe_text(r.get("checkin_at", ""), limit=32),
                "proxy_reason": "",
                "proxy_by": "",
                "revoked_at": _rc_safe_text(r.get("revoked_at", ""), limit=32),
                "revoked_by": _rc_safe_text(r.get("revoked_by", ""), limit=64),
                "revoke_reason": _rc_safe_text(r.get("revoke_reason", ""), limit=200),
                "risk_level": _rc_safe_text(r.get("risk_level", ""), limit=16),
                "risk_reason": _rc_safe_text(r.get("risk_reason", ""), limit=200),
            }
        )

    # 前置 UTF-8 BOM：Excel 在中文 Windows 默认按本地代码页(GBK)解析无 BOM 的
    # UTF-8 文件 → 中文乱码。加 BOM 后 Excel 正确识别 UTF-8。
    return filename, "﻿" + buf.getvalue()


def bulk_insert_client_audit_logs(
    device_id: str,
    log_type: str,
    logs: list,
    batch_id: str = "",
) -> int:
    """Batch insert client audit logs. Returns inserted count. Max 500 per call."""
    if not logs or log_type not in ("dns", "proxy"):
        return 0
    logs = logs[:500]
    now = now_iso()
    inserted = 0
    with get_db() as conn:
        for log in logs:
            try:
                conn.execute(
                    """INSERT INTO client_audit_logs
                       (device_id, log_type, ts, client_ip, domain, qtype, matched_rule,
                        blocked, rcode, upstream_ms, title, received_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        device_id,
                        log_type,
                        str(log.get("ts", ""))[:32],
                        str(log.get("client_ip", ""))[:64],
                        str(log.get("domain", "") or log.get("qname", "") or log.get("host", ""))[:256],
                        str(log.get("qtype", ""))[:16],
                        str(log.get("matched_rule", "") or log.get("matched_keyword", ""))[:256],
                        1 if log.get("blocked") else 0,
                        str(log.get("rcode", ""))[:16],
                        log.get("upstream_ms"),
                        str(log.get("title", ""))[:256],
                        now,
                    ),
                )
                inserted += 1
            except Exception:
                continue
        conn.commit()
    return inserted


def bulk_insert_netguard_audit(device_id: str, logs: list) -> int:
    """客户端 netguard 模块增量上报的审计行批量落库。

    与 ``bulk_insert_client_audit_logs`` 的区别：每行自带 ``kind``（dns/http），
    内部映射为 ``log_type``（dns/proxy）；并写入 ``url`` 列。单次最多 500 行。
    """
    if not logs:
        return 0
    logs = logs[:500]
    now = now_iso()
    inserted = 0
    with get_db() as conn:
        for log in logs:
            try:
                kind = str(log.get("kind", "") or "").strip().lower()
                log_type = "dns" if kind == "dns" else "proxy"
                conn.execute(
                    """INSERT INTO client_audit_logs
                       (device_id, log_type, ts, client_ip, domain, qtype, matched_rule,
                        blocked, rcode, upstream_ms, title, url, received_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        device_id,
                        log_type,
                        str(log.get("ts", ""))[:32],
                        str(log.get("client_ip", ""))[:64],
                        str(log.get("domain", "") or log.get("qname", "") or log.get("host", ""))[:256],
                        str(log.get("qtype", ""))[:16],
                        str(log.get("matched_rule", "") or log.get("matched_keyword", ""))[:256],
                        1 if log.get("blocked") else 0,
                        str(log.get("rcode", ""))[:16],
                        log.get("upstream_ms"),
                        str(log.get("title", ""))[:256],
                        str(log.get("url", ""))[:1024],
                        now,
                    ),
                )
                inserted += 1
            except Exception:
                continue
        conn.commit()
    return inserted


def _audit_scope_clause(
    device_id: str,
    device_ids,
    clauses: list,
    params: list,
) -> bool:
    """把单设备 / 设备列表的过滤拼进 WHERE。

    返回 False 表示「明确给了空设备列表」——调用方应直接返回空结果（teacher 无可见设备）。
    """
    if device_id:
        clauses.append("device_id = ?")
        params.append(device_id)
        return True
    if device_ids is not None:
        ids = [str(d) for d in device_ids if d]
        if not ids:
            return False
        placeholders = ",".join("?" * len(ids))
        clauses.append(f"device_id IN ({placeholders})")
        params.extend(ids)
    return True


def query_client_audit_logs(
    device_id: str = "",
    log_type: str = "",
    blocked_only: bool = False,
    domain: str = "",
    start_time: str = "",
    end_time: str = "",
    limit: int = 200,
    offset: int = 0,
    device_ids=None,
) -> list:
    """Query client audit logs with filters. ``device_ids`` 为可见设备白名单（None=不限）。"""
    clauses: list = []
    params: list = []
    if not _audit_scope_clause(device_id, device_ids, clauses, params):
        return []
    if log_type:
        clauses.append("log_type = ?")
        params.append(log_type)
    if blocked_only:
        clauses.append("blocked = 1")
    if domain:
        clauses.append("domain LIKE ?")
        params.append(f"%{domain}%")
    if start_time:
        clauses.append("ts >= ?")
        params.append(start_time)
    if end_time:
        clauses.append("ts <= ?")
        params.append(end_time)

    where = ""
    if clauses:
        where = "WHERE " + " AND ".join(clauses)

    limit = min(max(1, limit), 1000)
    offset = max(0, int(offset))
    params.append(limit)
    params.append(offset)

    with get_db() as conn:
        rows = conn.execute(
            f"SELECT * FROM client_audit_logs {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            params,
        ).fetchall()
        return [dict(r) for r in rows]


def netguard_audit_overview(
    since_time: str = "",
    device_ids=None,
) -> dict:
    """全局/范围内汇总：总查询、拦截数、放行数、拦截率、活跃设备数、域名去重数。"""
    clauses: list = []
    params: list = []
    if not _audit_scope_clause("", device_ids, clauses, params):
        return {"total": 0, "blocked": 0, "passed": 0, "block_rate": 0.0,
                "active_devices": 0, "unique_domains": 0}
    if since_time:
        clauses.append("ts >= ?")
        params.append(since_time)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with get_db() as conn:
        row = conn.execute(
            f"""SELECT COUNT(*) AS total,
                       COALESCE(SUM(blocked), 0) AS blocked,
                       COUNT(DISTINCT device_id) AS active_devices,
                       COUNT(DISTINCT domain) AS unique_domains
                FROM client_audit_logs {where}""",
            params,
        ).fetchone()
    total = int(row["total"] or 0)
    blocked = int(row["blocked"] or 0)
    passed = max(0, total - blocked)
    rate = round(blocked / total * 100, 2) if total else 0.0
    return {
        "total": total,
        "blocked": blocked,
        "passed": passed,
        "block_rate": rate,
        "active_devices": int(row["active_devices"] or 0),
        "unique_domains": int(row["unique_domains"] or 0),
    }


def netguard_audit_top_domains(
    since_time: str = "",
    device_ids=None,
    limit: int = 20,
    blocked_only: bool = False,
) -> list:
    """Top N 域名（按查询次数倒序），每项含 queries / blocked。"""
    clauses: list = []
    params: list = []
    if not _audit_scope_clause("", device_ids, clauses, params):
        return []
    if since_time:
        clauses.append("ts >= ?")
        params.append(since_time)
    if blocked_only:
        clauses.append("blocked = 1")
    clauses.append("domain != ''")
    where = "WHERE " + " AND ".join(clauses)
    limit = min(max(1, int(limit)), 200)
    params.append(limit)
    with get_db() as conn:
        rows = conn.execute(
            f"""SELECT domain,
                       COUNT(*) AS queries,
                       COALESCE(SUM(blocked), 0) AS blocked
                FROM client_audit_logs {where}
                GROUP BY domain
                ORDER BY queries DESC
                LIMIT ?""",
            params,
        ).fetchall()
    return [
        {"domain": r["domain"], "queries": int(r["queries"] or 0), "blocked": int(r["blocked"] or 0)}
        for r in rows
    ]


def netguard_audit_timeseries(
    since_time: str = "",
    device_ids=None,
    bucket: str = "hour",
) -> list:
    """按 hour / day 分桶的时间序列，每桶含 queries / blocked。"""
    clauses: list = []
    params: list = []
    if not _audit_scope_clause("", device_ids, clauses, params):
        return []
    if since_time:
        clauses.append("ts >= ?")
        params.append(since_time)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    # ts 为 ISO 字符串（YYYY-MM-DDTHH:MM:SS）：小时桶取前 13 字符，天桶取前 10 字符
    cut = 13 if bucket == "hour" else 10
    with get_db() as conn:
        rows = conn.execute(
            f"""SELECT substr(ts, 1, {cut}) AS bucket,
                       COUNT(*) AS queries,
                       COALESCE(SUM(blocked), 0) AS blocked
                FROM client_audit_logs {where}
                GROUP BY bucket
                ORDER BY bucket ASC""",
            params,
        ).fetchall()
    return [
        {"bucket": r["bucket"], "queries": int(r["queries"] or 0), "blocked": int(r["blocked"] or 0)}
        for r in rows if r["bucket"]
    ]


def netguard_audit_by_device(
    since_time: str = "",
    device_ids=None,
    limit: int = 50,
) -> list:
    """各设备审计计数排名（按查询次数倒序）。"""
    clauses: list = []
    params: list = []
    if not _audit_scope_clause("", device_ids, clauses, params):
        return []
    if since_time:
        clauses.append("ts >= ?")
        params.append(since_time)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    limit = min(max(1, int(limit)), 500)
    params.append(limit)
    with get_db() as conn:
        rows = conn.execute(
            f"""SELECT device_id,
                       COUNT(*) AS queries,
                       COALESCE(SUM(blocked), 0) AS blocked,
                       MAX(ts) AS last_ts
                FROM client_audit_logs {where}
                GROUP BY device_id
                ORDER BY queries DESC
                LIMIT ?""",
            params,
        ).fetchall()
    return [
        {
            "device_id": r["device_id"],
            "queries": int(r["queries"] or 0),
            "blocked": int(r["blocked"] or 0),
            "last_ts": r["last_ts"] or "",
        }
        for r in rows
    ]


def purge_client_audit_logs(max_age_days: int = 7, max_rows_per_device: int = 50000) -> int:
    """清理过期审计：删早于 ``max_age_days`` 天的行，并对单设备超额行做尾部裁剪。

    返回删除总行数。``received_at`` 为服务端落库时间（ISO），按它做 TTL。
    """
    import datetime as _dt
    deleted = 0
    cutoff = (_dt.datetime.now() - _dt.timedelta(days=max(1, max_age_days))).strftime("%Y-%m-%dT%H:%M:%S")
    with get_db() as conn:
        cur = conn.execute("DELETE FROM client_audit_logs WHERE received_at < ?", (cutoff,))
        deleted += cur.rowcount or 0
        # 每设备行数上限：保留最新 N 行，删更早的
        if max_rows_per_device and max_rows_per_device > 0:
            dev_rows = conn.execute(
                "SELECT device_id, COUNT(*) AS c FROM client_audit_logs GROUP BY device_id HAVING c > ?",
                (max_rows_per_device,),
            ).fetchall()
            for dr in dev_rows:
                did = dr["device_id"]
                cur = conn.execute(
                    """DELETE FROM client_audit_logs
                       WHERE device_id = ? AND id NOT IN (
                           SELECT id FROM client_audit_logs
                           WHERE device_id = ? ORDER BY id DESC LIMIT ?
                       )""",
                    (did, did, max_rows_per_device),
                )
                deleted += cur.rowcount or 0
        conn.commit()
    return deleted


def create_file_dispatch_history(
    *,
    file_id: str,
    filename: str,
    size_bytes: int,
    sha256: str,
    save_as: str,
    target_count: int,
    success_count: int,
    fail_count: int,
    created_by: str,
) -> dict:
    """创建文件下发历史记录。"""
    now = now_iso()
    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO file_dispatch_history(
                file_id, filename, size_bytes, sha256, save_as,
                target_count, success_count, fail_count, created_by, created_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                str(file_id or "").strip()[:64],
                str(filename or "").strip()[:256],
                max(0, int(size_bytes or 0)),
                str(sha256 or "").strip().lower()[:64],
                str(save_as or "").strip()[:256],
                max(0, int(target_count or 0)),
                max(0, int(success_count or 0)),
                max(0, int(fail_count or 0)),
                str(created_by or "").strip()[:64],
                now,
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM file_dispatch_history WHERE id=?", (cur.lastrowid,)
        ).fetchone()
        return dict(row) if row else {"id": cur.lastrowid}


def list_file_dispatch_history(
    *,
    query: str = "",
    limit: int = 100,
    offset: int = 0,
    created_by: Optional[str] = None,
) -> List[dict]:
    """查询文件下发历史记录，支持按文件名搜索。``created_by`` 限定为该用户发起的。"""
    safe_limit = max(1, min(int(limit or 100), 500))
    safe_offset = max(0, int(offset or 0))
    safe_query = str(query or "").strip()[:120]

    where: List[str] = []
    params: List[Any] = []
    if safe_query:
        where.append("(filename LIKE ? OR save_as LIKE ?)")
        params.extend([f"%{safe_query}%", f"%{safe_query}%"])
    if created_by is not None:
        where.append("created_by=?")
        params.append(created_by)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    params.extend([safe_limit, safe_offset])

    with get_db() as conn:
        rows = conn.execute(
            f"SELECT * FROM file_dispatch_history{where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def get_file_asset_by_file_id(file_id: str) -> Optional[dict]:
    """按磁盘 file_id 取资产行。"""
    fid = str(file_id or "").strip()
    if not fid:
        return None
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM outgoing_file_assets WHERE file_id=?", (fid,)
        ).fetchone()
        return dict(row) if row else None


def get_file_asset_by_hash(sha256: str, created_by: str) -> Optional[dict]:
    """按 (sha256, created_by) 取资产行——上传/秒检去重键。"""
    h = str(sha256 or "").strip().lower()
    if not h:
        return None
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM outgoing_file_assets WHERE sha256=? AND created_by=? ORDER BY id DESC LIMIT 1",
            (h, str(created_by or "")),
        ).fetchone()
        return dict(row) if row else None


def create_file_asset(
    *,
    file_id: str,
    sha256: str,
    size_bytes: int,
    filename: str,
    content_type: str = "",
    external_path: str = "",
    quick_key: str = "",
    created_by: str = "",
    created_at: Optional[str] = None,
) -> dict:
    """登记一个下发文件资产。file_id 唯一；重复 file_id 时返回既有行。"""
    ts = str(created_at or "").strip() or now_iso()
    with get_db() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO outgoing_file_assets(
                file_id, sha256, quick_key, filename, size_bytes,
                content_type, external_path, created_by, created_at, last_used_at, use_count
            ) VALUES(?,?,?,?,?,?,?,?,?,?,0)""",
            (
                str(file_id or "").strip()[:64],
                str(sha256 or "").strip().lower()[:64],
                str(quick_key or "").strip()[:128],
                str(filename or "").strip()[:256],
                max(0, int(size_bytes or 0)),
                str(content_type or "").strip()[:128],
                str(external_path or "").strip()[:1024],
                str(created_by or "").strip()[:64],
                ts,
                "",
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM outgoing_file_assets WHERE file_id=?", (str(file_id or "").strip()[:64],)
        ).fetchone()
        return dict(row) if row else {"file_id": file_id}


def update_file_asset_created_at(file_id: str, created_at: str) -> bool:
    """修复历史回填资产的原始上传时间（仅在回填校正时使用）。"""
    fid = str(file_id or "").strip()[:64]
    ts = str(created_at or "").strip()
    if not fid or not ts:
        return False
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE outgoing_file_assets SET created_at=? WHERE file_id=?",
            (ts, fid),
        )
        conn.commit()
        return cur.rowcount > 0


def touch_file_asset_usage(file_id: str, *, count: int = 1) -> None:
    """累加下发次数 + 更新 last_used_at。资产不存在时静默忽略。"""
    fid = str(file_id or "").strip()
    if not fid:
        return
    with get_db() as conn:
        conn.execute(
            "UPDATE outgoing_file_assets SET use_count=use_count+?, last_used_at=? WHERE file_id=?",
            (max(0, int(count or 0)), now_iso(), fid),
        )
        conn.commit()


def _build_file_asset_order_sql(sort_by: str = "created_at", sort_order: str = "desc") -> str:
    """严格白名单生成文件库 ORDER BY 子句；默认按上传时间最新优先。"""
    key = str(sort_by or "").strip().lower()
    raw_dir = str(sort_order or "").strip().lower()
    direction = "ASC" if raw_dir in ("asc", "ascending") else "DESC"

    if key == "filename":
        return f"filename COLLATE NOCASE {direction}, created_at DESC, id DESC"
    if key in ("size", "size_bytes"):
        return f"size_bytes {direction}, created_at DESC, id DESC"
    if key == "use_count":
        return f"use_count {direction}, created_at DESC, id DESC"
    if key == "last_used_at":
        return (
            "CASE WHEN COALESCE(last_used_at, '') = '' THEN 1 ELSE 0 END ASC, "
            f"last_used_at {direction}, created_at DESC, id DESC"
        )
    if key == "created_by":
        return (
            "CASE WHEN COALESCE(created_by, '') = '' THEN 1 ELSE 0 END ASC, "
            f"created_by COLLATE NOCASE {direction}, created_at DESC, id DESC"
        )
    if key == "created_at":
        return f"created_at {direction}, id {direction}"
    return "created_at DESC, id DESC"


def list_file_assets(
    *,
    query: str = "",
    limit: int = 50,
    offset: int = 0,
    created_by: Optional[str] = None,
    sort_by: str = "created_at",
    sort_order: str = "desc",
) -> tuple[List[dict], int]:
    """文件库列表 + 总数。``created_by=None`` → 不过滤(admin)；否则 WHERE created_by=?。"""
    safe_limit = max(1, min(int(limit or 50), 500))
    safe_offset = max(0, int(offset or 0))
    safe_query = str(query or "").strip()[:120]
    order_sql = _build_file_asset_order_sql(sort_by, sort_order)

    where: List[str] = []
    params: List[Any] = []
    if safe_query:
        where.append("filename LIKE ?")
        params.append(f"%{safe_query}%")
    if created_by is not None:
        where.append("created_by=?")
        params.append(created_by)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    with get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS c FROM outgoing_file_assets{where_sql}", tuple(params)
        ).fetchone()["c"]
        rows = conn.execute(
            f"SELECT * FROM outgoing_file_assets{where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            tuple(params) + (safe_limit, safe_offset),
        ).fetchall()
        return [dict(r) for r in rows], int(total)


def delete_file_assets(file_ids: List[str], *, created_by: Optional[str] = None) -> List[dict]:
    """删除资产行，返回被删除的行（含 file_id / external_path，供路由清理磁盘）。

    ``created_by=None`` → admin 不限制；否则只删 created_by 匹配的行（教师删不到别人的）。
    """
    fids = [str(f or "").strip() for f in (file_ids or []) if str(f or "").strip()]
    if not fids:
        return []
    deleted: List[dict] = []
    with get_db() as conn:
        for fid in fids:
            if created_by is not None:
                row = conn.execute(
                    "SELECT * FROM outgoing_file_assets WHERE file_id=? AND created_by=?",
                    (fid, created_by),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM outgoing_file_assets WHERE file_id=?", (fid,)
                ).fetchone()
            if not row:
                continue
            conn.execute("DELETE FROM outgoing_file_assets WHERE id=?", (row["id"],))
            deleted.append(dict(row))
        conn.commit()
    return deleted


def create_file_lock(
    *,
    device_id: str,
    path: str,
    reason: str = "",
    created_by: str = "",
    level: str = "readonly",
) -> dict:
    """创建文件锁定记录。"""
    if level not in ("readonly", "deny_all"):
        level = "readonly"
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        try:
            conn.execute(
                """INSERT INTO file_management_locks (device_id, path, reason, created_by, created_at, level)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (device_id, path, reason, created_by, now, level),
            )
            conn.commit()
            return {"ok": True, "device_id": device_id, "path": path}
        except sqlite3.IntegrityError:
            return {"ok": False, "error": "already_locked"}


def delete_file_lock(*, device_id: str, path: str) -> bool:
    """删除文件锁定记录。"""
    with get_db() as conn:
        cur = conn.execute(
            "DELETE FROM file_management_locks WHERE device_id = ? AND path = ?",
            (device_id, path),
        )
        conn.commit()
        return cur.rowcount > 0


def get_device_file_locks(device_id: str) -> List[dict]:
    """获取指定设备的所有锁定记录。"""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM file_management_locks WHERE device_id = ? ORDER BY created_at DESC",
            (device_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def list_all_file_locks(*, limit: int = 500, offset: int = 0) -> List[dict]:
    """获取所有锁定记录。"""
    safe_limit = max(1, min(int(limit or 500), 1000))
    safe_offset = max(0, int(offset or 0))
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM file_management_locks ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (safe_limit, safe_offset),
        ).fetchall()
        return [dict(r) for r in rows]


def batch_create_file_locks(
    *,
    device_ids: List[str],
    paths: List[str],
    reason: str = "",
    created_by: str = "",
    level: str = "readonly",
) -> dict:
    """批量创建文件锁定；已存在的 (device_id, path) 更新 level/reason。"""
    if level not in ("readonly", "deny_all"):
        level = "readonly"
    now = datetime.now(timezone.utc).isoformat()
    created = 0
    skipped = 0
    with get_db() as conn:
        for device_id in device_ids:
            for path in paths:
                cur = conn.execute(
                    """INSERT INTO file_management_locks
                           (device_id, path, reason, created_by, created_at, level)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(device_id, path)
                       DO UPDATE SET level=excluded.level, reason=excluded.reason""",
                    (device_id, path, reason, created_by, now, level),
                )
                if cur.rowcount > 0:
                    created += 1
                else:
                    skipped += 1
        conn.commit()
    return {"created": created, "skipped": skipped}


def batch_delete_file_locks(*, device_ids: List[str], paths: List[str]) -> int:
    """批量删除文件锁定。"""
    deleted = 0
    with get_db() as conn:
        for device_id in device_ids:
            for path in paths:
                cur = conn.execute(
                    "DELETE FROM file_management_locks WHERE device_id = ? AND path = ?",
                    (device_id, path),
                )
                deleted += cur.rowcount
        conn.commit()
    return deleted


def create_file_submission_session(
    *,
    session_id: str,
    title: str = "",
    allowed_extensions: List[str] = None,
    max_files: int = 10,
    target_device_ids: List[str] = None,
    target_group_ids: List[int] = None,
    expires_at: str,
    created_by: str = "",
    max_file_bytes: int = 0,
) -> dict:
    """创建文件提交会话。max_file_bytes 为单文件上限（字节，0=继承全局默认）。"""
    import json

    now = datetime.now(timezone.utc).isoformat()
    allowed_extensions = allowed_extensions or []
    target_device_ids = target_device_ids or []
    target_group_ids = target_group_ids or []

    with get_db() as conn:
        conn.execute(
            """INSERT INTO file_submission_sessions
               (session_id, title, allowed_extensions_json, max_files,
                target_device_ids_json, target_group_ids_json, status,
                created_by, created_at, expires_at, max_file_bytes)
               VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)""",
            (
                session_id,
                title,
                json.dumps(allowed_extensions),
                max_files,
                json.dumps(target_device_ids),
                json.dumps(target_group_ids),
                created_by,
                now,
                expires_at,
                int(max_file_bytes or 0),
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM file_submission_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return dict(row) if row else {"session_id": session_id}


def get_file_submission_session(session_id: str) -> Optional[dict]:
    """获取提交会话详情。"""
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM file_submission_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return dict(row) if row else None


def close_file_submission_session(session_id: str) -> bool:
    """关闭提交会话。"""
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE file_submission_sessions SET status = 'closed', closed_at = ? WHERE session_id = ?",
            (now, session_id),
        )
        conn.commit()
        return cur.rowcount > 0


def list_active_submission_sessions(*, limit: int = 100) -> List[dict]:
    """获取所有活跃的提交会话。"""
    safe_limit = max(1, min(int(limit or 100), 500))
    with get_db() as conn:
        rows = conn.execute(
            """SELECT * FROM file_submission_sessions
               WHERE status = 'active'
               ORDER BY created_at DESC LIMIT ?""",
            (safe_limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def list_all_submission_sessions(*, limit: int = 100, offset: int = 0) -> List[dict]:
    """获取所有提交会话。"""
    safe_limit = max(1, min(int(limit or 100), 500))
    safe_offset = max(0, int(offset or 0))
    with get_db() as conn:
        rows = conn.execute(
            """SELECT * FROM file_submission_sessions
               ORDER BY created_at DESC LIMIT ? OFFSET ?""",
            (safe_limit, safe_offset),
        ).fetchall()
        return [dict(r) for r in rows]


def _resolve_student_snapshot_for_device(conn, device_id: str) -> tuple:
    """返回 (student_id, student_name) 快照。

    只认 **当前活跃班会话 + 未解绑** 的签到记录；不存在就返回空串。
    这样避免在没发起签到时拿到上节课遗留的姓名。
    """
    did = str(device_id or "").strip()
    if not did:
        return ("", "")
    session_row = conn.execute(
        "SELECT id FROM class_sessions WHERE status='active' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if not session_row:
        return ("", "")
    binding = conn.execute(
        "SELECT student_id, student_name FROM session_bindings "
        "WHERE session_id=? AND device_id=? AND unbound_at=''",
        (session_row["id"], did),
    ).fetchone()
    if not binding:
        return ("", "")
    return (str(binding["student_id"] or ""), str(binding["student_name"] or ""))


def create_file_submission(
    *,
    session_id: str,
    device_id: str,
    device_name: str = "",
    files: List[dict] = None,
) -> dict:
    """创建文件提交记录（学生提交申请）。会从签到绑定中快照学生姓名。"""
    import json

    now = datetime.now(timezone.utc).isoformat()
    files = files or []

    with get_db() as conn:
        student_id, student_name = _resolve_student_snapshot_for_device(conn, device_id)
        cur = conn.execute(
            """INSERT INTO file_submissions
               (session_id, device_id, device_name, student_id, student_name,
                files_json, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)""",
            (session_id, device_id, device_name, student_id, student_name,
             json.dumps(files), now),
        )
        conn.commit()
        submission_id = cur.lastrowid
        row = conn.execute(
            "SELECT * FROM file_submissions WHERE id = ?", (submission_id,)
        ).fetchone()
        return dict(row) if row else {"id": submission_id}


def get_file_submission(submission_id: int) -> Optional[dict]:
    """获取提交记录详情。"""
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM file_submissions WHERE id = ?", (submission_id,)
        ).fetchone()
        return dict(row) if row else None


def get_file_submission_by_token(upload_token: str) -> Optional[dict]:
    """通过上传 token 获取提交记录。"""
    if not upload_token:
        return None
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM file_submissions WHERE upload_token = ?", (upload_token,)
        ).fetchone()
        return dict(row) if row else None


def list_pending_submissions(*, session_id: str = None, limit: int = 100) -> List[dict]:
    """获取待审批的提交记录（自动过滤软删除）。"""
    safe_limit = max(1, min(int(limit or 100), 500))
    with get_db() as conn:
        if session_id:
            rows = conn.execute(
                """SELECT * FROM file_submissions
                   WHERE status = 'pending' AND session_id = ? AND deleted_at = ''
                   ORDER BY created_at ASC LIMIT ?""",
                (session_id, safe_limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT * FROM file_submissions
                   WHERE status = 'pending' AND deleted_at = ''
                   ORDER BY created_at ASC LIMIT ?""",
                (safe_limit,),
            ).fetchall()
        return [dict(r) for r in rows]


def has_submission_for_device(session_id: str, device_id: str) -> bool:
    """该设备在该会话中是否已存在提交记录（任意状态，排除软删除）。

    用于"客户端重启后自动还原提交窗口"：已提交的不再重弹。
    """
    sid = str(session_id or "").strip()
    did = str(device_id or "").strip()
    if not sid or not did:
        return False
    with get_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM file_submissions "
            "WHERE session_id = ? AND device_id = ? AND deleted_at = '' LIMIT 1",
            (sid, did),
        ).fetchone()
        return row is not None


def list_submissions_by_session(session_id: str, *, limit: int = 500) -> List[dict]:
    """获取指定会话的所有提交记录（自动过滤软删除）。"""
    safe_limit = max(1, min(int(limit or 500), 1000))
    with get_db() as conn:
        rows = conn.execute(
            """SELECT * FROM file_submissions
               WHERE session_id = ? AND deleted_at = ''
               ORDER BY created_at ASC LIMIT ?""",
            (session_id, safe_limit),
        ).fetchall()
        return [dict(r) for r in rows]


def list_submissions_by_status(
    *, statuses: List[str] = None, limit: int = 100, offset: int = 0
) -> List[dict]:
    """获取指定状态的提交记录（自动过滤软删除）。"""
    safe_limit = max(1, min(int(limit or 100), 500))
    safe_offset = max(0, int(offset or 0))
    with get_db() as conn:
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            rows = conn.execute(
                f"""SELECT * FROM file_submissions
                   WHERE status IN ({placeholders}) AND deleted_at = ''
                   ORDER BY created_at DESC LIMIT ? OFFSET ?""",
                (*statuses, safe_limit, safe_offset),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT * FROM file_submissions
                   WHERE deleted_at = ''
                   ORDER BY created_at DESC LIMIT ? OFFSET ?""",
                (safe_limit, safe_offset),
            ).fetchall()
        return [dict(r) for r in rows]


def approve_file_submission(
    submission_id: int, *, approved_by: str = "", upload_token: str = ""
) -> bool:
    """批准文件提交。"""
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        cur = conn.execute(
            """UPDATE file_submissions
               SET status = 'approved', approved_by = ?, approved_at = ?, upload_token = ?
               WHERE id = ? AND status = 'pending'""",
            (approved_by, now, upload_token, submission_id),
        )
        conn.commit()
        return cur.rowcount > 0


def reject_file_submission(
    submission_id: int, *, rejected_reason: str = ""
) -> bool:
    """拒绝文件提交。"""
    with get_db() as conn:
        cur = conn.execute(
            """UPDATE file_submissions
               SET status = 'rejected', rejected_reason = ?
               WHERE id = ? AND status = 'pending'""",
            (rejected_reason, submission_id),
        )
        conn.commit()
        return cur.rowcount > 0


def mark_submission_uploaded(
    submission_id: int,
    *,
    server_path: str = "",
    original_name: str = "",
    size: int = 0,
) -> bool:
    """标记提交已上传完成，并把新文件追加到 server_paths_json。

    多文件提交共享同一个 submission_id/upload_token，逐个文件上传时都会调用此函数；
    server_path 保留第一个文件以兼容老逻辑，server_paths_json 保存全部。
    """
    import json

    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        row = conn.execute(
            "SELECT status, server_path, server_paths_json "
            "FROM file_submissions WHERE id = ?",
            (submission_id,),
        ).fetchone()
        if not row:
            return False
        current_status = str(row["status"] or "")
        if current_status not in ("approved", "uploaded"):
            return False

        try:
            paths = json.loads(row["server_paths_json"] or "[]")
            if not isinstance(paths, list):
                paths = []
        except Exception:
            paths = []

        # 去重：按 path 识别
        normalized_new = (server_path or "").strip()
        if normalized_new and not any(
            (p.get("path") if isinstance(p, dict) else p) == normalized_new
            for p in paths
        ):
            paths.append({
                "path": normalized_new,
                "name": original_name or "",
                "size": int(size or 0),
                "uploaded_at": now,
            })

        # server_path 首次填充后不再覆盖
        existing_server_path = (row["server_path"] or "").strip()
        keep_server_path = existing_server_path or normalized_new

        cur = conn.execute(
            """UPDATE file_submissions
               SET status = 'uploaded',
                   uploaded_at = ?,
                   server_path = ?,
                   server_paths_json = ?
               WHERE id = ? AND status IN ('approved', 'uploaded')""",
            (now, keep_server_path, json.dumps(paths, ensure_ascii=False), submission_id),
        )
        conn.commit()
        return cur.rowcount > 0


def delete_file_submissions(submission_ids: List[int]) -> int:
    """软删除提交记录（标记 deleted_at）。返回受影响行数。"""
    if not submission_ids:
        return 0
    ids = [int(x) for x in submission_ids if x]
    if not ids:
        return 0
    now = datetime.now(timezone.utc).isoformat()
    placeholders = ",".join("?" for _ in ids)
    with get_db() as conn:
        cur = conn.execute(
            f"UPDATE file_submissions SET deleted_at = ? "
            f"WHERE id IN ({placeholders}) AND deleted_at = ''",
            (now, *ids),
        )
        conn.commit()
        return cur.rowcount


def get_submission_server_paths(submission_id: int) -> List[dict]:
    """获取提交的所有已上传文件路径列表。"""
    import json

    with get_db() as conn:
        row = conn.execute(
            "SELECT server_path, server_paths_json FROM file_submissions WHERE id = ?",
            (submission_id,),
        ).fetchone()
        if not row:
            return []
        try:
            paths = json.loads(row["server_paths_json"] or "[]")
            if isinstance(paths, list) and paths:
                return [p for p in paths if isinstance(p, dict) and p.get("path")]
        except Exception:
            pass
        # 回退：老数据只记录 server_path
        sp = (row["server_path"] or "").strip()
        if sp:
            return [{"path": sp, "name": "", "size": 0, "uploaded_at": ""}]
        return []


def search_submissions(
    *,
    keyword: str = "",
    statuses: List[str] = None,
    session_id: str = "",
    limit: int = 200,
    offset: int = 0,
    include_deleted: bool = False,
) -> List[dict]:
    """搜索提交记录：关键词匹配 device_name / student_name / files_json。"""
    safe_limit = max(1, min(int(limit or 200), 500))
    safe_offset = max(0, int(offset or 0))
    clauses: List[str] = []
    params: list = []
    if not include_deleted:
        clauses.append("deleted_at = ''")
    if statuses:
        placeholders = ",".join("?" for _ in statuses)
        clauses.append(f"status IN ({placeholders})")
        params.extend(statuses)
    if session_id:
        clauses.append("session_id = ?")
        params.append(session_id)
    kw = (keyword or "").strip()
    if kw:
        like = f"%{kw}%"
        clauses.append(
            "(device_name LIKE ? OR device_id LIKE ? OR student_name LIKE ? "
            "OR student_id LIKE ? OR files_json LIKE ?)"
        )
        params.extend([like, like, like, like, like])
    where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = (
        f"SELECT * FROM file_submissions{where_sql} "
        f"ORDER BY created_at DESC LIMIT ? OFFSET ?"
    )
    params.extend([safe_limit, safe_offset])
    with get_db() as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]


def update_submission_upload_status(
    submission_id: int, status: str, error: str = ""
) -> bool:
    """更新提交的上传状态（由客户端报告）。"""
    # 这个函数主要用于记录上传失败的情况
    # 成功的情况由 mark_submission_uploaded 处理
    if status == "failed":
        with get_db() as conn:
            # 可以在这里记录失败信息，或者重置状态让用户重试
            # 暂时只记录日志，不改变状态
            pass
    return True


def expire_old_submissions(session_id: str) -> int:
    """将指定会话中未处理的提交标记为过期。"""
    with get_db() as conn:
        cur = conn.execute(
            """UPDATE file_submissions
               SET status = 'expired'
               WHERE session_id = ? AND status IN ('pending', 'approved')""",
            (session_id,),
        )
        conn.commit()
        return cur.rowcount


import secrets


import time


from typing import Dict, Tuple


_download_tokens: Dict[str, Tuple[int, float]] = {}  # token -> (submission_id, expires_at)


_DOWNLOAD_TOKEN_EXPIRY = 300  # 5 分钟


def create_download_token(submission_id: int) -> str:
    """创建临时下载 token。"""
    # 清理过期 token
    now = time.time()
    expired = [k for k, v in _download_tokens.items() if v[1] < now]
    for k in expired:
        _download_tokens.pop(k, None)

    token = secrets.token_urlsafe(32)
    _download_tokens[token] = (submission_id, now + _DOWNLOAD_TOKEN_EXPIRY)
    return token


def validate_download_token(submission_id: int, token: str) -> bool:
    """验证下载 token。"""
    if not token:
        return False
    item = _download_tokens.get(token)
    if not item:
        return False
    stored_id, expires_at = item
    if time.time() > expires_at:
        _download_tokens.pop(token, None)
        return False
    if stored_id != submission_id:
        return False
    # 一次性 token，使用后删除
    _download_tokens.pop(token, None)
    return True


def list_app_policy_templates(
    category: Optional[str] = None,
    created_by: Optional[str] = None,
) -> List[AppPolicyTemplate]:
    where: List[str] = []
    params: List[Any] = []
    if category:
        where.append("category=?")
        params.append(category)
    if created_by is not None:
        where.append("created_by=?")
        params.append(created_by)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT * FROM app_policy_templates{where_sql} ORDER BY category ASC, name ASC",
            tuple(params),
        ).fetchall()
        return [AppPolicyTemplate(**dict(r)) for r in rows]


def get_app_policy_template(template_id: int) -> Optional[AppPolicyTemplate]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM app_policy_templates WHERE id=?", (template_id,)).fetchone()
        return AppPolicyTemplate(**dict(row)) if row else None


def create_app_policy_template(
    name: str,
    description: str,
    items_json: str,
    guardian_enabled: bool = False,
    guardian_interval_sec: int = 5,
    created_by: str = "",
) -> AppPolicyTemplate:
    now = now_iso()
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO app_policy_templates(
                name, description, category, items_json,
                guardian_enabled, guardian_interval_sec,
                created_by, created_at, updated_at
            ) VALUES(?,?,'custom',?,?,?,?,?,?)
            """,
            (name, description, items_json, 1 if guardian_enabled else 0, guardian_interval_sec, created_by, now, now),
        )
        conn.commit()
        return get_app_policy_template(cur.lastrowid)  # type: ignore[return-value]


def update_app_policy_template(
    template_id: int, **kwargs: Any
) -> Optional[AppPolicyTemplate]:
    allowed = {"name", "description", "items_json", "guardian_enabled", "guardian_interval_sec"}
    updates = {k: v for k, v in kwargs.items() if k in allowed and v is not None}
    if not updates:
        return get_app_policy_template(template_id)
    if "guardian_enabled" in updates:
        updates["guardian_enabled"] = 1 if updates["guardian_enabled"] else 0
    updates["updated_at"] = now_iso()
    set_clause = ", ".join(f"{k}=?" for k in updates)
    values = list(updates.values()) + [template_id]
    with get_db() as conn:
        conn.execute(f"UPDATE app_policy_templates SET {set_clause} WHERE id=? AND category='custom'", values)
        conn.commit()
    return get_app_policy_template(template_id)


def delete_app_policy_template(template_id: int) -> bool:
    with get_db() as conn:
        cur = conn.execute("DELETE FROM app_policy_templates WHERE id=? AND category='custom'", (template_id,))
        conn.commit()
        return (cur.rowcount or 0) > 0


def list_app_policy_schedules(created_by: Optional[str] = None) -> List[AppPolicySchedule]:
    where = ""
    params: List[Any] = []
    if created_by is not None:
        where = " WHERE created_by=?"
        params.append(created_by)
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT * FROM app_policy_schedules{where} ORDER BY id DESC",
            tuple(params),
        ).fetchall()
        return [AppPolicySchedule(**dict(r)) for r in rows]


def get_app_policy_schedule(schedule_id: int) -> Optional[AppPolicySchedule]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM app_policy_schedules WHERE id=?", (schedule_id,)).fetchone()
        return AppPolicySchedule(**dict(row)) if row else None


def create_app_policy_schedule(
    name: str,
    template_id: int,
    schedule_type: str,
    activate_at: str = "",
    deactivate_at: str = "",
    days: str = "",
    start_time: str = "",
    end_time: str = "",
    device_ids_json: str = "[]",
    group_ids_json: str = "[]",
    created_by: str = "",
) -> AppPolicySchedule:
    now = now_iso()
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO app_policy_schedules(
                name, template_id, schedule_type,
                activate_at, deactivate_at, days, start_time, end_time,
                device_ids_json, group_ids_json,
                enabled, last_activated_at, last_deactivated_at,
                created_by, created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,1,'','',?,?,?)
            """,
            (name, template_id, schedule_type, activate_at, deactivate_at, days, start_time, end_time, device_ids_json, group_ids_json, created_by, now, now),
        )
        conn.commit()
        return get_app_policy_schedule(cur.lastrowid)  # type: ignore[return-value]


def update_app_policy_schedule(schedule_id: int, **kwargs: Any) -> Optional[AppPolicySchedule]:
    allowed = {"name", "template_id", "schedule_type", "activate_at", "deactivate_at", "days", "start_time", "end_time", "device_ids_json", "group_ids_json", "enabled"}
    updates = {k: v for k, v in kwargs.items() if k in allowed and v is not None}
    if not updates:
        return get_app_policy_schedule(schedule_id)
    if "enabled" in updates:
        updates["enabled"] = 1 if updates["enabled"] else 0
    updates["updated_at"] = now_iso()
    set_clause = ", ".join(f"{k}=?" for k in updates)
    values = list(updates.values()) + [schedule_id]
    with get_db() as conn:
        conn.execute(f"UPDATE app_policy_schedules SET {set_clause} WHERE id=?", values)
        conn.commit()
    return get_app_policy_schedule(schedule_id)


def delete_app_policy_schedule(schedule_id: int) -> bool:
    with get_db() as conn:
        cur = conn.execute("DELETE FROM app_policy_schedules WHERE id=?", (schedule_id,))
        conn.commit()
        return (cur.rowcount or 0) > 0


def mark_schedule_activated(schedule_id: int) -> None:
    with get_db() as conn:
        conn.execute("UPDATE app_policy_schedules SET last_activated_at=? WHERE id=?", (now_iso(), schedule_id))
        conn.commit()


def mark_schedule_deactivated(schedule_id: int) -> None:
    with get_db() as conn:
        conn.execute("UPDATE app_policy_schedules SET last_deactivated_at=? WHERE id=?", (now_iso(), schedule_id))
        conn.commit()


def list_classroom_app_policy_keywords() -> List[ClassroomAppPolicyKeyword]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM classroom_app_policy_keywords ORDER BY keyword ASC").fetchall()
        return [ClassroomAppPolicyKeyword(**dict(r)) for r in rows]


def replace_classroom_app_policy_keywords(keywords: List[dict]) -> int:
    now = now_iso()
    normalized: List[tuple] = []
    seen = set()
    for kw in keywords or []:
        if not isinstance(kw, dict):
            continue
        text = str(kw.get("keyword", "") or "").strip().lower()
        if not text or text in seen or len(text) > 100:
            continue
        seen.add(text)
        normalized.append((
            text,
            1 if kw.get("enabled", True) else 0,
            now, now,
        ))
    with get_db() as conn:
        # 只重置全局层关键词；分层(group/device)关键词由分层 CRUD 管理
        conn.execute(
            "DELETE FROM classroom_app_policy_keywords WHERE layer='global' AND target_id=''"
        )
        if normalized:
            conn.executemany(
                "INSERT INTO classroom_app_policy_keywords(keyword, enabled, created_at, updated_at) VALUES(?,?,?,?)",
                normalized,
            )
        conn.commit()
    return len(normalized)


def add_classroom_app_policy_keyword(keyword: str) -> bool:
    now = now_iso()
    text = keyword.strip().lower()
    if not text or len(text) > 100:
        return False
    with get_db() as conn:
        try:
            conn.execute(
                "INSERT INTO classroom_app_policy_keywords(keyword, enabled, created_at, updated_at) VALUES(?,1,?,?)",
                (text, now, now),
            )
            conn.commit()
            return True
        except Exception:
            return False


def delete_classroom_app_policy_keyword(keyword_id: int) -> bool:
    with get_db() as conn:
        cur = conn.execute("DELETE FROM classroom_app_policy_keywords WHERE id=?", (keyword_id,))
        conn.commit()
        return (cur.rowcount or 0) > 0


def get_app_policy_setting(key: str) -> str:
    with get_db() as conn:
        row = conn.execute("SELECT value FROM classroom_app_policy_settings WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else ""


def set_app_policy_setting(key: str, value: str) -> None:
    now = now_iso()
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO classroom_app_policy_settings(key, value, updated_at) VALUES(?,?,?)",
            (key, str(value), now),
        )
        conn.commit()


_BROWSER_GAMES_SETTING_KEY = "browser_games_policy"


def get_browser_games_policy() -> dict:
    """读取全局浏览器小游戏禁用策略。返回 {"edge_surf": bool, "chrome_dino": bool}，True=禁用。"""
    import json as _json
    raw = get_app_policy_setting(_BROWSER_GAMES_SETTING_KEY)
    if not raw:
        return {"edge_surf": False, "chrome_dino": False}
    try:
        data = _json.loads(raw)
    except Exception:
        return {"edge_surf": False, "chrome_dino": False}
    return {
        "edge_surf": bool(data.get("edge_surf")),
        "chrome_dino": bool(data.get("chrome_dino")),
    }


def set_browser_games_policy(policy: dict) -> None:
    """保存全局浏览器小游戏禁用策略。"""
    import json as _json
    val = {
        "edge_surf": bool(policy.get("edge_surf")),
        "chrome_dino": bool(policy.get("chrome_dino")),
    }
    set_app_policy_setting(_BROWSER_GAMES_SETTING_KEY, _json.dumps(val, ensure_ascii=False))


_P2P_RELAY_ENABLED_KEY = "p2p_relay_enabled"


_P2P_RELAY_CONFIG_KEY = "p2p_relay_config"


_P2P_RELAY_DEFAULT: dict = {
    "min_targets": 10,      # 目标数 >= 此值才启用中继
    "relay_count": 4,       # 每个网段挑选的 relay 台数
    "relay_port": 8770,     # relay 客户端对外 HTTP 端口
    "ready_timeout_sec": 60,  # 等待 relay 就绪的超时
    "scope": "file_dispatch",
    "description": (
        "适用于有线局域网机房；单个 WiFi 热点下不要开启 —— "
        "无线是共享介质，中继反而占用双倍空口带宽。"
    ),
}


def get_p2p_relay_public_config() -> dict:
    return dict(get_p2p_relay_config())


def get_p2p_relay_enabled() -> bool:
    """读取 P2P 中继分流总开关。默认关闭（default-deny）。"""
    return get_app_policy_setting(_P2P_RELAY_ENABLED_KEY) == "1"


def set_p2p_relay_enabled(enabled: bool) -> None:
    set_app_policy_setting(_P2P_RELAY_ENABLED_KEY, "1" if enabled else "0")


def get_p2p_relay_config() -> dict:
    """读取 P2P 中继分流配置（与默认值合并）。"""
    raw = get_app_policy_setting(_P2P_RELAY_CONFIG_KEY)
    cfg = dict(_P2P_RELAY_DEFAULT)
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                for k in _P2P_RELAY_DEFAULT.keys():
                    if k in parsed:
                        cfg[k] = parsed[k]
        except Exception:
            pass
    cfg["scope"] = "file_dispatch"
    cfg["description"] = str(cfg.get("description", ""))
    return cfg


def set_p2p_relay_config(cfg: dict) -> None:
    merged = dict(_P2P_RELAY_DEFAULT)
    for k in _P2P_RELAY_DEFAULT.keys():
        if k in cfg:
            merged[k] = cfg[k]
    # 数值字段做范围约束，避免非法配置
    try:
        merged["min_targets"] = max(2, min(1000, int(merged["min_targets"])))
        merged["relay_count"] = max(1, min(32, int(merged["relay_count"])))
        merged["relay_port"] = max(1024, min(65535, int(merged["relay_port"])))
        merged["ready_timeout_sec"] = max(5, min(600, int(merged["ready_timeout_sec"])))
    except Exception:
        pass
    merged["scope"] = "file_dispatch"
    merged["description"] = str(merged.get("description", ""))
    set_app_policy_setting(_P2P_RELAY_CONFIG_KEY, json.dumps(merged, ensure_ascii=False))


def get_due_schedules(now_iso_str: str, now_time: str, now_weekday: str) -> List[AppPolicySchedule]:
    """获取当前应该激活的定时策略。"""
    with get_db() as conn:
        # 单次计划：activate_at <= now 且尚未激活
        once_rows = conn.execute(
            """
            SELECT * FROM app_policy_schedules
            WHERE enabled=1 AND schedule_type='once'
              AND activate_at != '' AND activate_at <= ?
              AND last_activated_at = ''
            """,
            (now_iso_str,),
        ).fetchall()
        # 周期计划：当前时刻在 start_time/end_time 之间，且当前星期在 days 中
        recurring_rows = conn.execute(
            """
            SELECT * FROM app_policy_schedules
            WHERE enabled=1 AND schedule_type='recurring'
              AND start_time != '' AND end_time != ''
              AND start_time <= ? AND end_time > ?
            """,
            (now_time, now_time),
        ).fetchall()
        results = [AppPolicySchedule(**dict(r)) for r in once_rows]
        today_prefix = str(now_iso_str or "")[:10]
        for r in recurring_rows:
            sched = AppPolicySchedule(**dict(r))
            if now_weekday in [d.strip() for d in sched.days.split(",") if d.strip()]:
                # 同一天该时段内已激活过则不重复触发（避免每 30 秒狂推一次）
                window_start = f"{today_prefix}T{sched.start_time}:00" if today_prefix else ""
                if window_start and sched.last_activated_at and sched.last_activated_at >= window_start:
                    continue
                results.append(sched)
        return results


def get_deactivation_due_schedules(now_iso_str: str, now_time: str, now_weekday: str) -> List[AppPolicySchedule]:
    """获取当前应该停用的定时策略。"""
    with get_db() as conn:
        # 单次：deactivate_at <= now 且已激活但未停用
        once_rows = conn.execute(
            """
            SELECT * FROM app_policy_schedules
            WHERE enabled=1 AND schedule_type='once'
              AND deactivate_at != '' AND deactivate_at <= ?
              AND last_activated_at != '' AND last_deactivated_at = ''
            """,
            (now_iso_str,),
        ).fetchall()
        # 周期：当前时刻超过 end_time
        recurring_rows = conn.execute(
            """
            SELECT * FROM app_policy_schedules
            WHERE enabled=1 AND schedule_type='recurring'
              AND end_time != '' AND end_time <= ?
              AND last_activated_at != '' AND last_deactivated_at < last_activated_at
            """,
            (now_time,),
        ).fetchall()
        results = [AppPolicySchedule(**dict(r)) for r in once_rows]
        for r in recurring_rows:
            sched = AppPolicySchedule(**dict(r))
            if now_weekday in sched.days.split(","):
                results.append(sched)
        return results


def bulk_insert_enforcement_logs(logs: List[dict]) -> int:
    if not logs:
        return 0
    with get_db() as conn:
        rows = []
        for log in logs:
            rows.append((
                str(log.get("device_id", "")),
                str(log.get("process_name", "")),
                str(log.get("action", "")),
                str(log.get("policy_type", "")),
                str(log.get("policy_version", "")),
                1 if log.get("success", True) else 0,
                str(log.get("message", ""))[:500],
                str(log.get("client_ts", "")),
                str(log.get("received_at", "") or now_iso()),
            ))
        conn.executemany(
            """
            INSERT INTO app_policy_enforcement_logs(
                device_id, process_name, action, policy_type, policy_version,
                success, message, client_ts, received_at
            ) VALUES(?,?,?,?,?,?,?,?,?)
            """,
            rows,
        )
        conn.commit()
        return len(rows)


def query_enforcement_logs(
    device_id: Optional[str] = None,
    process_name: Optional[str] = None,
    action: Optional[str] = None,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    limit: int = 200,
) -> List[AppPolicyEnforcementLog]:
    clauses: List[str] = []
    params: List[Any] = []
    if device_id:
        clauses.append("device_id=?")
        params.append(device_id)
    if process_name:
        clauses.append("process_name LIKE ?")
        params.append(f"%{process_name}%")
    if action:
        clauses.append("action=?")
        params.append(action)
    if start_time:
        clauses.append("received_at>=?")
        params.append(start_time)
    if end_time:
        clauses.append("received_at<=?")
        params.append(end_time)
    where = " AND ".join(clauses) if clauses else "1=1"
    limit = max(1, min(limit, 1000))
    params.append(limit)
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT * FROM app_policy_enforcement_logs WHERE {where} ORDER BY id DESC LIMIT ?",
            params,
        ).fetchall()
        return [AppPolicyEnforcementLog(**dict(r)) for r in rows]


def _cs_safe_text(val, *, limit: int = 100) -> str:
    return str(val or "").strip()[:limit]


def _cs_json_dumps(obj) -> str:
    try:
        return json.dumps(obj, ensure_ascii=False)
    except Exception:
        return "[]"


def _cs_json_loads_list(raw: str) -> list:
    try:
        value = json.loads(raw or "[]")
        return value if isinstance(value, list) else []
    except Exception:
        return []


def _cs_normalize_class_names(class_name: str = "", class_names: "list | None" = None) -> list[str]:
    """归一化班级列表：class_names 非 None 时优先（去空白/去重/限长），否则退回单值。"""
    out: list[str] = []
    seen: set[str] = set()
    source = class_names if class_names is not None else ([class_name] if str(class_name or "").strip() else [])
    for raw in source or []:
        v = _cs_safe_text(raw, limit=100)
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def _cs_class_display(classes: list[str]) -> str:
    """多班展示串：「一班、二班」。限 100 字（与 class_name 列口径一致）。"""
    return _cs_safe_text("、".join(classes or []), limit=100)


def _cs_row_class_names(row: dict) -> list[str]:
    """从行 dict 取有效班级列表：class_names JSON 优先，空则回退单值 class_name。"""
    raw = _cs_json_loads_list(str(row.get("class_names", "") or ""))
    classes = _cs_normalize_class_names("", [str(x) for x in raw])
    if classes:
        return classes
    return _cs_normalize_class_names(str(row.get("class_name", "") or ""), None)


def _cs_has_column(conn, table: str, column: str) -> bool:
    """列是否存在——旧库/精简测试 schema 无 class_names 列时写路径退回单班行为。"""
    try:
        return any(str(r[1]) == column for r in conn.execute(f"PRAGMA table_info({table})"))
    except Exception:
        return False


def _cs_mark_unchecked_absent(conn, session_id: int, now: str) -> int:
    """课堂结束时把「未签到且无任何标记」的名册学生自动标为缺勤(marked_by='system')。

    只动 status 为空(auto)的行——教师手动标记(请假/迟到/早退/缺勤)与补课不受影响；
    有有效签到(仍绑定或下课时系统解绑)的学生不动。教师之后仍可把状态改回「自动」
    或改成请假等。返回改动行数；写一条 auto_mark_absent 审计。
    """
    try:
        cur = conn.execute(
            """
            UPDATE session_roster
            SET status='absent', marked_by='system', marked_at=?
            WHERE session_id=? AND TRIM(COALESCE(status,''))=''
              AND student_id NOT IN (
                SELECT student_id FROM session_bindings
                WHERE session_id=? AND (unbound_at='' OR unbound_by='system')
              )
            """,
            (now, int(session_id), int(session_id)),
        )
        n = cur.rowcount or 0
        if n:
            conn.execute(
                """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
                   VALUES(?, 'auto_mark_absent', 'system', '', ?, '', '', ?)""",
                (int(session_id), _cs_json_dumps({"count": n}), now),
            )
        return n
    except sqlite3.OperationalError as e:
        # 旧库缺 session_roster/marked_* 列时不阻断下课流程
        _logger.error("auto mark absent failed for session %s: %s", session_id, e)
        return 0


def _cs_mark_unchecked_out_early_leave(conn, session_id: int, now: str) -> int:
    """课堂结束时：若本课已发起过签退，把「已签到但未签退」的名册学生自动标为早退(marked_by='system')。

    规则：
    - 仅当 class_sessions.checkout_status IN ('open', 'closed') 时触发（未发起签退不误判早退）。
    - 若 checkout_status 仍为 'open'，同步收尾置为 'closed'。
    - 只动 status 为空(auto) 或 系统自动标的 late(marked_by='system')；教师手动标记不受影响。
    - 若原为系统自动迟到，改为 early_leave 并在备注保留/追加「曾迟到」。
    """
    if (
        not _cs_has_column(conn, "class_sessions", "checkout_status")
        or not _cs_has_column(conn, "session_bindings", "checked_out_at")
    ):
        return 0
    try:
        srow = conn.execute(
            "SELECT checkout_status FROM class_sessions WHERE id=?",
            (int(session_id),),
        ).fetchone()
        if not srow:
            return 0
        cstatus = str(srow["checkout_status"] or "").strip().lower()
        if cstatus not in ("open", "closed"):
            return 0
        if cstatus == "open":
            conn.execute(
                "UPDATE class_sessions SET checkout_status='closed', checkout_closed_at=? WHERE id=?",
                (now, int(session_id)),
            )
        rows = conn.execute(
            """
            SELECT r.student_id, r.status, r.note
            FROM session_roster r
            WHERE r.session_id=?
              AND (TRIM(COALESCE(r.status,''))='' OR (r.status='late' AND r.marked_by='system'))
              AND r.student_id IN (
                SELECT student_id FROM session_bindings
                WHERE session_id=?
                  AND (unbound_at='' OR unbound_by='system')
                  AND TRIM(COALESCE(checked_out_at,''))=''
              )
            """,
            (int(session_id), int(session_id)),
        ).fetchall()
        updated = 0
        for r in rows:
            stu_id = str(r["student_id"] or "")
            old_status = str(r["status"] or "").strip().lower()
            old_note = str(r["note"] or "").strip()
            new_note = old_note
            if old_status == "late" and "曾迟到" not in new_note:
                new_note = f"{new_note}；曾迟到" if new_note else "曾迟到"
            cur = conn.execute(
                """
                UPDATE session_roster
                SET status='early_leave', note=?, marked_by='system', marked_at=?
                WHERE session_id=? AND student_id=?
                """,
                (new_note[:200], now, int(session_id), stu_id),
            )
            updated += cur.rowcount or 0
        if updated:
            conn.execute(
                """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
                   VALUES(?, 'auto_mark_early_leave', 'system', '', ?, '', '', ?)""",
                (int(session_id), _cs_json_dumps({"count": updated}), now),
            )
        return updated
    except sqlite3.OperationalError as e:
        _logger.error("auto mark early_leave failed for session %s: %s", session_id, e)
        return 0


def append_checkin_event(conn: sqlite3.Connection, *, server_instance_id: str,
                         session_id: int, student_id: str, device_id: str,
                         source: str, occurred_at_utc: str) -> int:
    """Append first evidence in the caller's transaction; never overwrite it."""
    stamp = datetime.fromisoformat(occurred_at_utc)
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("checkin evidence requires an aware timestamp")
    if not server_instance_id or int(session_id) <= 0 or not student_id or source not in {"client", "teacher_proxy", "makeup"}:
        raise ValueError("invalid checkin evidence")
    conn.execute("""INSERT INTO class_checkin_events
        (server_instance_id,session_id,student_id,device_id,source,occurred_at_utc,evidence_version)
        VALUES(?,?,?,?,?,?,1) ON CONFLICT(server_instance_id,session_id,student_id,source) DO NOTHING""",
        (server_instance_id,int(session_id),student_id,device_id,source,stamp.astimezone(timezone.utc).isoformat()))
    return int(conn.execute("""SELECT id FROM class_checkin_events
        WHERE server_instance_id=? AND session_id=? AND student_id=? AND source=?""",
        (server_instance_id,int(session_id),student_id,source)).fetchone()[0])


def _capture_checkin(conn, *, session_id: int, student_id: str, device_id: str, source: str) -> int:
    return append_checkin_event(conn, server_instance_id=_get_or_create_server_instance_id(conn),
        session_id=session_id,student_id=student_id,device_id=device_id,source=source,
        occurred_at_utc=datetime.now(timezone.utc).isoformat())


def _advance_binding_revision(conn, device_id: str, *, floor: int = 0) -> int:
    """Durable tombstones survive binding/device deletion and identity merges."""
    row = conn.execute("SELECT revision FROM classroom_binding_revisions WHERE device_id=?",(device_id,)).fetchone()
    device = conn.execute("SELECT classroom_binding_revision FROM devices WHERE id=?",(device_id,)).fetchone()
    bound = conn.execute("SELECT MAX(binding_revision) FROM session_bindings WHERE device_id=?",(device_id,)).fetchone()
    revision = max(int(row[0] if row else 0),int(device[0] if device else 0),int(bound[0] or 0),floor)+1
    conn.execute("""INSERT INTO classroom_binding_revisions(device_id,revision) VALUES(?,?)
        ON CONFLICT(device_id) DO UPDATE SET revision=excluded.revision""",(device_id,revision))
    conn.execute("UPDATE devices SET classroom_binding_revision=? WHERE id=?",(revision,device_id))
    return revision


def _set_binding_revision(conn, *, session_id: int, student_id: str, device_id: str) -> int:
    revision = _advance_binding_revision(conn,device_id)
    conn.execute("UPDATE session_bindings SET binding_revision=? WHERE session_id=? AND student_id=? AND unbound_at=''",
                 (revision,session_id,student_id))
    return revision


def _invalidate_session_bindings(conn, session_id: int) -> None:
    rows = conn.execute("SELECT DISTINCT device_id FROM session_bindings WHERE session_id=? AND unbound_at=''",(session_id,)).fetchall()
    for row in rows:
        _advance_binding_revision(conn,str(row[0]))


def _cs_auto_close_if_expired(conn, session_row: dict) -> dict:
    """惰性检查：如果会话已过期则自动关闭。"""
    if str(session_row.get("status", "") or "") == "closed":
        return session_row
    canonical = str(session_row.get("expires_at_utc") or "").strip()
    expires_at = canonical or str(session_row.get("expires_at", "") or "").strip()
    if not expires_at:
        return session_row
    try:
        exp = datetime.fromisoformat(expires_at)
        now_dt = datetime.now(timezone.utc) if canonical else datetime.now()
        if now_dt <= exp:
            return session_row
    except Exception:
        return session_row

    now = now_iso()
    conn.execute(
        "UPDATE class_sessions SET status='closed', closed_at=? WHERE id=? AND status<>'closed'",
        (now, int(session_row["id"])),
    )
    # 批量解绑
    _invalidate_session_bindings(conn, int(session_row["id"]))
    conn.execute(
        "UPDATE session_bindings SET unbound_at=?, unbound_by='system', unbound_reason='session expired' WHERE session_id=? AND unbound_at=''",
        (now, int(session_row["id"])),
    )
    # 未签到的名册学生自动落为缺勤（在解绑之后：系统解绑仍视作已出勤，不会误标）
    _cs_mark_unchecked_absent(conn, int(session_row["id"]), now)
    # 若本课已发起签退，已签到但未签退的名册学生自动标为早退
    _cs_mark_unchecked_out_early_leave(conn, int(session_row["id"]), now)
    conn.execute(
        """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
           VALUES(?, 'auto_close', 'system', '', '{"reason":"expired"}', '', '', ?)""",
        (int(session_row["id"]), now),
    )
    session_row["status"] = "closed"
    session_row["closed_at"] = now
    return session_row


def _cs_active_students_for_class(conn, cls: str) -> list:
    """某班级的在册学生(active),按「主班 ∪ 附加班」求并集 —— 与 list_students
    的班级过滤口径一致,使附加班(student_class_memberships)的竞赛/兴趣生也能
    进入该班课堂的签到名册。返回行含 student_id / name / class_name(主班)。

    旧库(未跑到 memberships 迁移)退回仅主班,不致命。
    """
    try:
        return conn.execute(
            "SELECT student_id, name, class_name FROM students s "
            "WHERE s.status='active' AND (s.class_name=? OR EXISTS ("
            "  SELECT 1 FROM student_class_memberships m "
            "  WHERE m.student_id = s.student_id AND m.class_name=?))",
            (cls, cls),
        ).fetchall()
    except sqlite3.OperationalError:
        return conn.execute(
            "SELECT student_id, name, class_name FROM students WHERE class_name=? AND status='active'",
            (cls,),
        ).fetchall()


def _cs_active_students_for_classes(conn, classes: list[str]) -> list:
    """多个班级的在册学生并集，按 student_id 去重（并班时同一学生只出现一次）。

    返回 dict 列表 {student_id, name, class_name}（class_name=其主班）。
    """
    merged: dict[str, dict] = {}
    for cls in classes or []:
        for r in _cs_active_students_for_class(conn, cls):
            sid = str(r["student_id"])
            if sid not in merged:
                merged[sid] = {
                    "student_id": sid,
                    "name": str(r["name"] or ""),
                    "class_name": str(r["class_name"] or ""),
                }
    return list(merged.values())


def count_active_students_for_classes(classes: list[str]) -> int:
    """多班并集（去重后）的在册学生数——排课/开课容量校验用。"""
    cls_list = _cs_normalize_class_names("", list(classes or []))
    if not cls_list:
        return 0
    with get_db() as conn:
        return len(_cs_active_students_for_classes(conn, cls_list))


def _class_session_request(conn, *, user_id: int, server_instance_id: str, request_key: str, request_hash: str) -> dict | None:
    previous = conn.execute("SELECT * FROM class_sessions WHERE created_by_user_id=? AND server_instance_id=? AND request_key=?",
                            (user_id,server_instance_id,request_key)).fetchone()
    if previous is None:
        return None
    if previous["request_hash"] != request_hash:
        raise ValueError("request_key belongs to a different session intent")
    roster_count = conn.execute("SELECT COUNT(*) FROM session_roster WHERE session_id=?",(previous["id"],)).fetchone()[0]
    return {"session":dict(previous), "target_device_ids":_cs_json_loads_list(previous["target_device_ids_json"]),
            "roster_count":roster_count, "idempotent_replay":True}


def get_class_session_by_request(*, user_id: int, request_key: str, request_hash: str) -> dict | None:
    """SELECT-only dedupe before relative time/target admission is reevaluated."""
    if not isinstance(request_key,str) or not request_key.strip() or len(request_key)>200:
        raise ValueError("invalid request_key")
    with get_db() as conn:
        row = conn.execute("SELECT value FROM classroom_app_policy_settings WHERE key=?", (_SERVER_INSTANCE_ID_KEY,)).fetchone()
        if row is None:
            return None
        return _class_session_request(conn,user_id=user_id,server_instance_id=row[0],request_key=request_key,request_hash=request_hash)


def create_class_session(
    *,
    title: str = "",
    class_name: str = "",
    class_names: list[str] | None = None,
    expires_in_sec: int = 5400,
    target_device_ids: list[str] | None = None,
    target_group_ids: list[int] | None = None,
    created_by: str = "",
    created_by_user_id: int | None = None,
    ip: str = "",
    user_agent: str = "",
    require_password: bool = True,
    checkin_mode: str = "",
    checkin_secret: str = "",
    late_after_min: int = 0,
    force_checkin: bool = False,
    force_topmost_interval_sec: int = 3,
    force_emergency_code: str = "",
    checkout_enabled: bool = False,
    checkout_trigger: str = "manual",
    checkout_before_end_min: int = 5,
    checkout_mode: str = "button",
    checkout_secret: str = "",
    checkout_force: bool = False,
    expires_at_utc: str | None = None,
    request_key: str | None = None,
    request_hash: str | None = None,
    server_instance_id: str = "",
) -> dict:
    """创建课堂会话（开课）。

    ``class_names`` 非 None 时为并班上课（多班名册并集去重），``class_name``
    此时仅作兼容输入被忽略；存库时 class_name=展示串「一班、二班」。
    ``checkin_mode`` 支持 none/password/passcode/gesture，空串时由 ``require_password`` 推导。
    """
    from ..classroom.checkin_auth import (
        normalize_checkin_mode,
        normalize_checkout_mode,
        normalize_checkout_trigger,
        normalize_secret,
    )

    safe_title = _cs_safe_text(title, limit=100)
    class_list = _cs_normalize_class_names(class_name, class_names)
    safe_class = _cs_class_display(class_list)

    resolved_checkin_mode = normalize_checkin_mode(checkin_mode, require_password=bool(require_password))
    resolved_checkin_secret = normalize_secret(resolved_checkin_mode, checkin_secret, required=True)
    effective_require_password = (resolved_checkin_mode == "password")
    safe_late_after_min = max(0, min(480, int(late_after_min or 0)))
    safe_force_checkin = 1 if force_checkin else 0
    safe_force_interval = max(1, min(30, int(force_topmost_interval_sec or 3)))
    safe_emergency_code = _cs_safe_text(force_emergency_code, limit=32)
    safe_checkout_enabled = 1 if checkout_enabled else 0
    resolved_checkout_trigger = normalize_checkout_trigger(checkout_trigger)
    safe_checkout_before = max(1, min(120, int(checkout_before_end_min or 5)))
    resolved_checkout_mode = normalize_checkout_mode(checkout_mode)
    resolved_checkout_secret = normalize_secret(
        resolved_checkout_mode, checkout_secret, required=bool(checkout_enabled),
    )
    safe_checkout_force = 1 if checkout_force else 0

    # 去重设备 ID
    device_list: list[str] = []
    seen = set()
    for did in target_device_ids or []:
        v = str(did or "").strip()
        if v and v not in seen and len(v) <= 64:
            seen.add(v)
            device_list.append(v)

    group_list: list[int] = []
    gseen = set()
    for gid in target_group_ids or []:
        try:
            iv = int(gid)
        except Exception:
            continue
        if iv > 0 and iv not in gseen:
            gseen.add(iv)
            group_list.append(iv)

    now = now_iso()
    expires_at = ""
    canonical_expiry = ""
    if expires_at_utc or (expires_in_sec and int(expires_in_sec) > 0):
        from datetime import timedelta
        exp = datetime.fromisoformat(expires_at_utc) if expires_at_utc else datetime.now(timezone.utc) + timedelta(seconds=int(expires_in_sec))
        if exp.tzinfo is None:
            raise ValueError("expires_at_utc must be timezone-aware")
        canonical_expiry = exp.astimezone(timezone.utc).isoformat(timespec="seconds")
        # Keep the existing naive server-local wire representation.
        expires_at = exp.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")

    with get_db() as conn:
        # Serialize dedupe, overlap admission and creation in one transaction.
        conn.execute("BEGIN IMMEDIATE")
        has_owner = _cs_has_column(conn, "class_sessions", "created_by_user_id")
        if created_by_user_id is not None and not has_owner:
            raise ValueError("class session owner migration required")
        owner_id = created_by_user_id
        if has_owner:
            # Legacy schedules/direct creators supply a server-owned username.
            # Resolve only at creation, in this transaction; reads never claim rows.
            owner = conn.execute(
                "SELECT id,username,role FROM users WHERE " +
                ("id=?" if owner_id is not None else "username=?"),
                (owner_id if owner_id is not None else str(created_by or ""),),
            ).fetchone()
            if owner_id is not None and (
                owner is None or owner["role"] not in {"admin", "teacher"}
                or owner["username"] != str(created_by or "")
            ):
                raise ValueError("invalid session owner")
            owner_id = int(owner["id"]) if owner is not None and owner["role"] in {"admin", "teacher"} else None
        local_instance = _get_or_create_server_instance_id(conn)
        if server_instance_id and server_instance_id != local_instance:
            raise ValueError("server instance mismatch")
        server_instance_id = local_instance
        intent_hash = ""
        if request_key is not None:
            if not isinstance(request_key, str) or not request_key.strip() or len(request_key) > 200 or owner_id is None:
                raise ValueError("request_key requires a stable session owner")
            if not _cs_has_column(conn, "class_sessions", "request_key"):
                raise ValueError("class session request key migration required")
            # Direct CRUD callers get semantic conflict detection too. The
            # service supplies a hash of validated arguments, before computing
            # relative durations, so retries preserve the original instant.
            if request_hash:
                intent_hash = request_hash
            else:
                import hashlib
                intent_hash = hashlib.sha256(json.dumps({
                    "title":safe_title, "classes":class_list, "devices":sorted(device_list),
                    "groups":sorted(group_list), "require_password":bool(require_password),
                    "expiry":expires_at_utc or int(expires_in_sec),
                }, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
            previous = _class_session_request(conn,user_id=owner_id,server_instance_id=server_instance_id,request_key=request_key,request_hash=intent_hash)
            if previous:
                conn.commit()
                return previous
        # 冲突判定：按目标设备集求交，而非全局单活跃课堂。
        # 同一台设备不能同时处于两节课，但不同设备集（不同机房/不同老师）可并行开课。
        # 先把所有活跃会话里过期的惰性关闭，再收集仍活跃会话占用的设备并集。
        active_rows = conn.execute("SELECT * FROM class_sessions WHERE status='active'").fetchall()
        busy: set[str] = set()
        for ar in active_rows:
            updated = _cs_auto_close_if_expired(conn, dict(ar))
            if updated.get("status") == "active":
                busy |= set(_cs_json_loads_list(updated.get("target_device_ids_json", "[]")))
        if device_list:
            clash = busy & set(device_list)
            if clash:
                preview = "、".join(sorted(clash)[:5])
                raise ValueError(f"以下设备已在其它进行中的课堂：{preview}（请先下课或调整目标）")

        columns = "title,class_name,status,created_by,created_at,started_at,closed_at,close_reason,expires_at,target_device_ids_json,target_group_ids_json,require_password"
        values = [safe_title, safe_class, "active", str(created_by or ""), now, now, "", "", expires_at, _cs_json_dumps(device_list), _cs_json_dumps(group_list), 1 if effective_require_password else 0]
        if _cs_has_column(conn, "class_sessions", "expires_at_utc"):
            columns += ",expires_at_utc"
            values.append(canonical_expiry)
        elif expires_at_utc is not None:
            raise ValueError("class session expiry migration required")
        if has_owner:
            columns += ",created_by_user_id"
            values.append(owner_id)
        columns += ",checkin_evidence_complete,checkin_evidence_started_at,server_instance_id"
        values.extend([1,datetime.now(timezone.utc).isoformat(),server_instance_id])
        if request_key is not None:
            columns += ",request_key,request_hash"
            values.extend([request_key,intent_hash])
        extra_cols = [
            ("checkin_mode", resolved_checkin_mode),
            ("checkin_secret", resolved_checkin_secret),
            ("late_after_min", safe_late_after_min),
            ("force_checkin", safe_force_checkin),
            ("force_topmost_interval_sec", safe_force_interval),
            ("force_exempt_device_ids_json", "[]"),
            ("force_emergency_code", safe_emergency_code),
            ("checkout_enabled", safe_checkout_enabled),
            ("checkout_trigger", resolved_checkout_trigger),
            ("checkout_before_end_min", safe_checkout_before),
            ("checkout_mode", resolved_checkout_mode),
            ("checkout_secret", resolved_checkout_secret),
            ("checkout_force", safe_checkout_force),
            ("checkout_status", "none"),
            ("checkout_started_at", ""),
            ("checkout_closed_at", ""),
        ]
        for col_name, col_val in extra_cols:
            if _cs_has_column(conn, "class_sessions", col_name):
                columns += f",{col_name}"
                values.append(col_val)
        cur = conn.execute(
            f"INSERT INTO class_sessions({columns}) VALUES({','.join('?' for _ in values)})",
            tuple(values),
        )
        session_id = cur.lastrowid
        if _cs_has_column(conn, "class_sessions", "class_names"):
            conn.execute(
                "UPDATE class_sessions SET class_names=? WHERE id=?",
                (_cs_json_dumps(class_list), session_id),
            )
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'start', 'teacher', ?, ?, ?, ?, ?)""",
            (
                session_id,
                str(created_by or ""),
                _cs_json_dumps({
                    "title": safe_title,
                    "class_name": safe_class,
                    "target_count": len(device_list),
                    "checkin_mode": resolved_checkin_mode,
                    "late_after_min": safe_late_after_min,
                    "force_checkin": bool(safe_force_checkin),
                    "checkout_enabled": bool(safe_checkout_enabled),
                }),
                ip,
                user_agent,
                now,
            ),
        )

        roster_count = 0
        if class_list:
            roster_rows = _cs_active_students_for_classes(conn, class_list)
            for r in roster_rows:
                try:
                    c = conn.execute(
                        """INSERT OR IGNORE INTO session_roster
                           (session_id, student_id, student_name, student_class, status, note, marked_by, marked_at, created_at)
                           VALUES(?,?,?,?,?,?,?,?,?)""",
                        (session_id, str(r["student_id"]), str(r["name"] or ""), str(r["class_name"] or ""), "", "", "", "", now),
                    )
                    roster_count += c.rowcount or 0
                except Exception:
                    continue

        conn.commit()
        row = conn.execute("SELECT * FROM class_sessions WHERE id=?", (session_id,)).fetchone()
        return {
            "session": dict(row),
            "target_device_ids": device_list,
            "roster_count": roster_count,
        }


def get_active_class_session(created_by: str | None = None, *, created_by_user_id: int | None = None, visible=None) -> dict | None:
    """获取当前活跃课堂会话（如果有）。

    ``created_by`` 非空时只返回该教师自己发起的活跃课堂（多老师并行开课时，
    课堂签到页应按创建者取自己的那一节，而非全局最新）。``None`` = 全局最新（兼容旧调用）。
    """
    where, params = _class_session_where(created_by=created_by, created_by_user_id=created_by_user_id, status="active")
    with get_db() as conn:
        rows = conn.execute(f"SELECT * FROM class_sessions{where} ORDER BY id DESC", tuple(params)).fetchall()
        row = next((r for r in rows if visible is None or visible(dict(r))), None)
        if not row:
            return None
        session = _cs_auto_close_if_expired(conn, dict(row))
        conn.commit()
        if session.get("status") != "active":
            return None
        # 附加绑定统计
        bindings = conn.execute(
            "SELECT * FROM session_bindings WHERE session_id=? AND unbound_at=''",
            (session["id"],),
        ).fetchall()
        target_ids = _cs_json_loads_list(session.get("target_device_ids_json", "[]"))
        return {
            "session": session,
            "bindings": [dict(b) for b in bindings],
            "stats": {
                "target_count": len(target_ids),
                "bound_count": len(bindings),
                "unbound_count": max(0, len(target_ids) - len(bindings)),
            },
        }


def get_class_session_snapshot(session_id: int, *, created_by_user_id: int | None = None, authorize=None, linked_visible=None) -> dict | None:
    """SELECT-only detail; does not finalize expired sessions or commit."""
    return _cs_get_detail(session_id, created_by_user_id=created_by_user_id, authorize=authorize, linked_visible=linked_visible, apply_expiry=False)


def get_class_session_detail(session_id: int, *, created_by_user_id: int | None = None, authorize=None, linked_visible=None) -> dict | None:
    """Legacy lifecycle adapter, sharing projection with the pure snapshot."""
    return _cs_get_detail(session_id, created_by_user_id=created_by_user_id, authorize=authorize, linked_visible=linked_visible, apply_expiry=True)


def _cs_get_detail(session_id: int, *, created_by_user_id: int | None, authorize, linked_visible, apply_expiry: bool) -> dict | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone()
        if not row:
            return None
        session = dict(row)
        if created_by_user_id is not None and session.get("created_by_user_id") != created_by_user_id:
            return None
        if authorize is not None:
            authorize(session)
        if apply_expiry:
            session = _cs_auto_close_if_expired(conn, session)
            conn.commit()
        return _cs_detail_projection(conn, session, created_by_user_id=created_by_user_id, linked_visible=linked_visible)


def _cs_detail_projection(conn, session: dict, *, created_by_user_id: int | None = None, linked_visible=None) -> dict:
    session_id = int(session["id"])
    linked_filter = " AND cs.created_by_user_id=?" if created_by_user_id is not None else ""
    linked_params = [created_by_user_id] if created_by_user_id is not None else []
    all_bindings = conn.execute(
        "SELECT * FROM session_bindings WHERE session_id=? ORDER BY bound_at ASC",
        (int(session_id),),
    ).fetchall()
    all_bindings_list = [dict(b) for b in all_bindings]
    active_bindings = [dict(b) for b in all_bindings if not str(b["unbound_at"] or "").strip()]
    # 视作成功签到：当前仍绑定 + 下课时系统自动解绑。教师手动解绑的不计入。
    attended_bindings = [
        dict(b) for b in all_bindings
        if not str(b["unbound_at"] or "").strip()
        or str(b["unbound_by"] or "") == "system"
    ]

    audit_events = conn.execute(
        "SELECT * FROM session_audit_events WHERE session_id=? ORDER BY id ASC",
        (int(session_id),),
    ).fetchall()

    target_ids = _cs_json_loads_list(session.get("target_device_ids_json", "[]"))
    attended_device_ids = {b["device_id"] for b in attended_bindings}
    unbound_device_ids = [did for did in target_ids if did not in attended_device_ids]

    roster_rows = conn.execute(
        "SELECT * FROM session_roster WHERE session_id=? ORDER BY student_id ASC",
        (int(session_id),),
    ).fetchall()
    roster_student_ids = {str(r["student_id"]) for r in roster_rows}

    binding_by_student: dict[str, dict] = {}
    for b in attended_bindings:
        sid_b = str(b.get("student_id") or "")
        if sid_b:
            binding_by_student[sid_b] = b

    # 展示用绑定（含教师手动解绑）：all_bindings 已按 bound_at ASC,后写即最新一条。
    # 考勤计数仍用 attended（binding_by_student），这里只为名册行补全
    # 设备 / 签到时间 / 解绑时间等展示字段,让被手动解绑的学生也能看到机器与解绑信息。
    latest_binding_by_student: dict[str, dict] = {}
    for b in all_bindings_list:
        sid_b = str(b.get("student_id") or "")
        if sid_b:
            latest_binding_by_student[sid_b] = b

    # 本课作为 makeup 课：每个学生补了哪些原课
    makeup_of_map: dict[str, list[dict]] = {}
    for r in conn.execute(
        "SELECT ml.student_id, ml.original_session_id, ml.created_by AS link_created_by, cs.* "
        "FROM session_makeup_links ml JOIN class_sessions cs ON cs.id=ml.original_session_id "
        "WHERE ml.makeup_session_id=?" + linked_filter,
        (int(session_id), *linked_params),
    ).fetchall():
        if linked_visible is not None and not linked_visible(dict(r)):
            continue
        makeup_of_map.setdefault(str(r["student_id"]), []).append({
            "session_id": int(r["original_session_id"]),
            "title": str(r["title"] or ""), "class_name": str(r["class_name"] or ""),
            "date": str(r["started_at"] or r["created_at"] or ""),
        })
    # 本课作为原课：每个学生在哪节课被补
    made_up_by_map: dict[str, dict] = {}
    for r in conn.execute(
        "SELECT ml.student_id, ml.makeup_session_id, ml.created_by AS link_created_by, cs.* "
        "FROM session_makeup_links ml JOIN class_sessions cs ON cs.id=ml.makeup_session_id "
        "WHERE ml.original_session_id=?" + linked_filter,
        (int(session_id), *linked_params),
    ).fetchall():
        if linked_visible is not None and not linked_visible(dict(r)):
            continue
        made_up_by_map[str(r["student_id"])] = {
            "makeup_session_id": int(r["makeup_session_id"]),
            "title": str(r["title"] or ""), "class_name": str(r["class_name"] or ""),
            "date": str(r["started_at"] or r["created_at"] or ""),
            "created_by": str(r["link_created_by"] or ""),
        }

    roster: list[dict] = []
    counts = {"present": 0, "absent": 0, "leave": 0, "late": 0, "early_leave": 0, "pending": 0, "makeup": 0}
    for r in roster_rows:
        item = dict(r)
        stu_id = str(item.get("student_id") or "")
        manual = str(item.get("status") or "").strip().lower()
        binding = binding_by_student.get(stu_id)
        disp_binding = latest_binding_by_student.get(stu_id) or {}
        item["has_checkin"] = bool(binding)
        item["bound_at"] = disp_binding.get("bound_at", "")
        item["device_id"] = disp_binding.get("device_id", "")
        item["unbound_at"] = disp_binding.get("unbound_at", "")
        item["unbound_by"] = disp_binding.get("unbound_by", "")
        item["unbound_reason"] = disp_binding.get("unbound_reason", "")
        item["checked_out_at"] = disp_binding.get("checked_out_at", "")
        item["checkout_by"] = disp_binding.get("checkout_by", "")
        item["checkout_method"] = disp_binding.get("checkout_method", "")
        item["has_checkout"] = bool(binding and str(binding.get("checked_out_at") or "").strip())
        if manual == "makeup":
            display = "makeup"
        # manual 'present' = 教师手动补签（学生忘签到/在隔壁班上课没用本班电脑），
        # 与设备绑定的 present 同口径计入出勤。
        elif manual in ("leave", "late", "early_leave", "absent", "present"):
            display = manual
        elif binding:
            display = "present"
        else:
            display = "pending"
        item["display_status"] = display
        item["makeup_of"] = makeup_of_map.get(stu_id, [])
        item["made_up_by"] = made_up_by_map.get(stu_id)
        if display in counts:
            counts[display] += 1
        roster.append(item)

    extras = [dict(b) for b in attended_bindings if str(b.get("student_id") or "") not in roster_student_ids]
    checkout_done_count = sum(1 for b in attended_bindings if str(b.get("checked_out_at") or "").strip())
    checkout_pending_count = max(0, len(attended_bindings) - checkout_done_count)
    force_exempt_device_ids = _cs_json_loads_list(session.get("force_exempt_device_ids_json", "[]"))

    return {
        "session": session,
        "bindings": all_bindings_list,
        "active_bindings": active_bindings,
        "attended_bindings": attended_bindings,
        "unbound_device_ids": unbound_device_ids,
        "force_exempt_device_ids": force_exempt_device_ids,
        "audit_events": [dict(e) for e in audit_events],
        "roster": roster,
        "extras": extras,
        "stats": {
            "target_count": len(target_ids),
            "bound_count": len(attended_bindings),
            "unbound_count": len(unbound_device_ids),
            "total_bindings": len(all_bindings_list),
            "roster_total": len(roster),
            "roster_present": counts["present"],
            "roster_absent": counts["absent"],
            "roster_leave": counts["leave"],
            "roster_late": counts["late"],
            "roster_early_leave": counts["early_leave"],
            "roster_pending": counts["pending"],
            "roster_makeup": counts["makeup"],
            "extras_count": len(extras),
            "checkout_done_count": checkout_done_count,
            "checkout_pending_count": checkout_pending_count,
        },
    }


def _cs_add_checked_in_student_to_temp_roster(
    conn: sqlite3.Connection,
    *,
    session_id: int,
    student_id: str,
    student_name: str,
    student_class: str,
    source: str,
    actor_type: str,
    actor_id: str,
    device_id: str,
    ip: str,
    user_agent: str,
    now: str,
) -> bool:
    """将首次签到、但未在名册内的学生作为临时成员写入当前课堂。"""
    try:
        cur = conn.execute(
            """INSERT OR IGNORE INTO session_roster
               (session_id, student_id, student_name, student_class, status, note, marked_by, marked_at, created_at, is_temp)
               VALUES(?,?,?,?,?,?,?,?,?,1)""",
            (session_id, student_id, student_name, student_class, "", "", "", "", now),
        )
    except sqlite3.OperationalError as exc:
        # 兼容未跑 m089 的轻量历史测试库；生产库已有 is_temp 字段。
        if "is_temp" not in str(exc).lower():
            raise
        cur = conn.execute(
            """INSERT OR IGNORE INTO session_roster
               (session_id, student_id, student_name, student_class, status, note, marked_by, marked_at, created_at)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (session_id, student_id, student_name, student_class, "", "", "", "", now),
        )
    inserted = bool(cur.rowcount)
    if inserted:
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'roster_auto_add_temp', ?, ?, ?, ?, ?, ?)""",
            (
                session_id,
                actor_type,
                actor_id,
                _cs_json_dumps({
                    "student_id": student_id,
                    "student_name": student_name,
                    "student_class": student_class,
                    "device_id": device_id,
                    "source": source,
                }),
                ip,
                user_agent,
                now,
            ),
        )
    return inserted


def _device_checkin_session(conn, device_id: str, session_id: int = 0):
    rows = conn.execute(
        "SELECT * FROM class_sessions WHERE status='active' AND (?=0 OR id=?) ORDER BY id DESC",
        (session_id, session_id),
    ).fetchall()
    for row in rows:
        try:
            targets = json.loads(row["target_device_ids_json"] or "[]")
        except (ValueError, TypeError):
            continue
        if device_id in targets:
            return row
    return None


class ClassroomIdentity(TypedDict):
    server_instance_id: str
    session_id: int
    student_id: str
    student_name: str
    binding_revision: int
    expires_at_utc: str
    identity_valid: bool


def _device_classroom_identity(conn: sqlite3.Connection, *, device_id: str, session_id: int) -> ClassroomIdentity:
    """SELECT-only authoritative identity, including a versioned clear."""
    local = conn.execute("SELECT value FROM classroom_app_policy_settings WHERE key=?",(_SERVER_INSTANCE_ID_KEY,)).fetchone()
    instance = str(local[0]) if local else ""
    high = conn.execute("SELECT revision FROM classroom_binding_revisions WHERE device_id=?",(device_id,)).fetchone()
    revision = int(high[0]) if high else 0
    session_row = conn.execute("SELECT * FROM class_sessions WHERE id=?",(session_id,)).fetchone()
    session = dict(session_row) if session_row else {}
    binding = conn.execute("""SELECT b.*,d.classroom_binding_revision FROM session_bindings b
        JOIN devices d ON d.id=b.device_id WHERE b.session_id=? AND b.device_id=? AND b.unbound_at=''""",
        (session_id,device_id)).fetchone()
    live = session.get("status") == "active"
    expires = str(session.get("expires_at_utc") or "")
    try:
        if not expires and session.get("expires_at"):
            import os
            from zoneinfo import ZoneInfo
            end = datetime.fromisoformat(session["expires_at"])
            if end.tzinfo is None:
                tz_name = (os.environ.get("CLASSROOM_TIMEZONE") or "Asia/Shanghai").strip() or "Asia/Shanghai"
                end = end.replace(tzinfo=ZoneInfo(tz_name))
            expires = end.astimezone(timezone.utc).isoformat()
        if not expires or datetime.fromisoformat(expires) <= datetime.now(timezone.utc):
            live = False
    except (ValueError,TypeError,KeyError):
        live = False
    valid = bool(live and instance and session.get("server_instance_id", "") in {"",instance} and binding
                 and revision > 0 and binding["binding_revision"] == revision
                 and binding["classroom_binding_revision"] == revision
                 and device_id in _cs_json_loads_list(session.get("target_device_ids_json","[]")))
    return {"server_instance_id":instance,"session_id":int(session_id),"student_id":str(binding["student_id"]) if valid else "",
            "student_name":str(binding["student_name"]) if valid else "", "binding_revision":revision,
            "expires_at_utc":expires,"identity_valid":valid}


def get_device_classroom_identity(*, device_id: str, session_id: int) -> ClassroomIdentity:
    """Pure projection for authenticated-device sync; callers own authorization."""
    with get_db() as conn:
        return _device_classroom_identity(conn,device_id=device_id,session_id=session_id)


def get_device_checkin_status(*, device_id: str, session_id: int) -> dict:
    """Explicit lifecycle reconciliation, followed by the same identity projection."""
    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _device_checkin_session(conn, device_id, session_id) if session_id > 0 else None
        if row:
            _cs_auto_close_if_expired(conn,dict(row))
        identity = _device_classroom_identity(conn,device_id=device_id,session_id=session_id)
        conn.commit()
        return {"ok":True,"signed_in":identity["identity_valid"],"already_bound":identity["identity_valid"],**identity}


def student_checkin_bind(
    *,
    device_id: str,
    student_id: str,
    password: str = "",
    credential: str = "",
    session_id: int,
    ip: str = "",
    user_agent: str = "",
) -> dict:
    """
    学生签到核心：验证身份/口令/手势 → 检查双向唯一 → 创建绑定 → 自动判定迟到。

    通过 WebSocket 从客户端调用，device_id 由服务端从连接中获取（不可伪造）。
    """
    from ..classroom.checkin_auth import (
        session_checkin_mode,
        verify_gesture,
        verify_passcode,
    )

    if int(session_id) <= 0:
        return {"ok": False, "error": "invalid session_id"}
    did = str(device_id or "").strip()
    if not did:
        return {"ok": False, "error": "invalid device_id"}

    sid = str(student_id or "").strip()
    if not sid:
        return {"ok": False, "error": "请输入学号"}

    pwd = str(credential if credential != "" else password or "")

    # 1. 验证学生身份 (密码/口令/手势校验延迟到拿到会话配置后再决定)
    student = get_student_by_id(sid)
    if student is None:
        return {"ok": False, "error": "学号或密码错误"}
    if str(student.get("status") or "") != "active":
        return {"ok": False, "error": "学生账号已停用"}

    student_name = str(student.get("name") or "")
    student_class = str(student.get("class_name") or "")

    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        # 2. 查找活跃会话
        session_row = _device_checkin_session(conn, did, session_id)
        if not session_row:
            return {"ok": False, "error": "当前没有进行中的课堂"}
        session = _cs_auto_close_if_expired(conn, dict(session_row))
        if session.get("status") != "active":
            conn.commit()
            return {"ok": False, "error": "课堂已结束"}
        session_id = int(session["id"])
        mode = session_checkin_mode(session)
        if mode == "password":
            if not pwd:
                return {"ok": False, "error": "请输入密码"}
            has_hash = bool(str(student.get("password_hash") or "").strip())
            if has_hash:
                if not verify_student_password(sid, pwd):
                    return {"ok": False, "error": "学号或密码错误"}
            else:
                if pwd != sid:
                    return {"ok": False, "error": "学号或密码错误（未设密码时请用学号）"}
        elif mode == "passcode":
            if not pwd.strip():
                return {"ok": False, "error": "请输入签到口令"}
            if not verify_passcode(pwd, str(session.get("checkin_secret") or "")):
                return {"ok": False, "error": "签到口令错误"}
        elif mode == "gesture":
            if not pwd.strip():
                return {"ok": False, "error": "请绘制九宫格手势图案"}
            if not verify_gesture(pwd, str(session.get("checkin_secret") or "")):
                return {"ok": False, "error": "九宫格图案错误"}

        # 3. 检查该学生是否已绑定（未解绑）
        existing_student = conn.execute(
            "SELECT * FROM session_bindings WHERE session_id=? AND student_id=? AND unbound_at=''",
            (session_id, sid),
        ).fetchone()
        if existing_student:
            existing_device = str(existing_student["device_id"] or "")
            if existing_device == did:
                # 重复签到同一台设备 → 幂等成功
                # already_bound=True 告诉调用方这不是"新"签到,不要再触发签到自动加分等副作用
                _capture_checkin(conn,session_id=session_id,student_id=sid,device_id=did,source="client")
                device = conn.execute("SELECT classroom_binding_revision FROM devices WHERE id=?",(did,)).fetchone()
                high = conn.execute("SELECT revision FROM classroom_binding_revisions WHERE device_id=?",(did,)).fetchone()
                if not device or not high or existing_student["binding_revision"] != high[0] or device[0] != high[0]:
                    _set_binding_revision(conn,session_id=session_id,student_id=sid,device_id=did)
                identity = _device_classroom_identity(conn,device_id=did,session_id=session_id)
                rrow = conn.execute(
                    "SELECT status FROM session_roster WHERE session_id=? AND student_id=?",
                    (session_id, sid),
                ).fetchone()
                is_late = bool(rrow and str(rrow["status"] or "").strip().lower() == "late")
                conn.commit()
                return {
                    "ok": True,
                    "already_bound": True,
                    "student_name": student_name,
                    "device_id": did,
                    "session_id": session_id,
                    "is_late": is_late,
                    "checkout_open": str(session.get("checkout_status") or "") == "open",
                    "message": "已签到（迟到）" if is_late else "已签到",
                    **identity,
                }
            else:
                conn.commit()
                return {"ok": False, "error": f"你已在设备 {existing_device} 上签到，如需换机请联系教师解绑"}

        # 4. 检查该设备是否已被其他学生绑定
        existing_device = conn.execute(
            "SELECT * FROM session_bindings WHERE session_id=? AND device_id=? AND unbound_at=''",
            (session_id, did),
        ).fetchone()
        if existing_device:
            other_name = str(existing_device["student_name"] or existing_device["student_id"])
            conn.commit()
            return {"ok": False, "error": f"该设备已被 {other_name} 签到"}

        # 5. 清理已解绑的旧记录（UNIQUE 约束要求先删除）
        conn.execute(
            "DELETE FROM session_bindings WHERE session_id=? AND student_id=? AND unbound_at!=''",
            (session_id, sid),
        )
        conn.execute(
            "DELETE FROM session_bindings WHERE session_id=? AND device_id=? AND unbound_at!=''",
            (session_id, did),
        )

        # 6. 创建绑定
        now = now_iso()
        try:
            conn.execute(
                """INSERT INTO session_bindings(session_id, student_id, student_name, student_class, device_id, bound_at, unbound_at, unbound_by, unbound_reason, ip, user_agent)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (session_id, sid, student_name, student_class, did, now, "", "", "", ip, user_agent),
            )
        except sqlite3.IntegrityError:
            conn.rollback()
            return {"ok": False, "error": "签到冲突，请重试"}

        # 7. 不在预置名册的首次签到学生自动成为临时名册成员。
        _set_binding_revision(conn,session_id=session_id,student_id=sid,device_id=did)
        _capture_checkin(conn,session_id=session_id,student_id=sid,device_id=did,source="client")
        _cs_add_checked_in_student_to_temp_roster(
            conn,
            session_id=session_id,
            student_id=sid,
            student_name=student_name,
            student_class=student_class,
            source="student_checkin",
            actor_type="student",
            actor_id=sid,
            device_id=did,
            ip=ip,
            user_agent=user_agent,
            now=now,
        )

        # 7.5 自动迟到判定：开课超过 late_after_min 分钟后自助签到 → 系统标为 late（不覆盖教师手动标记）
        is_late = False
        late_min = max(0, int(session.get("late_after_min", 0) or 0))
        if late_min > 0:
            started_raw = str(session.get("started_at") or session.get("created_at") or "").strip()
            try:
                start_dt = datetime.fromisoformat(started_raw)
                now_dt = datetime.fromisoformat(now)
                if start_dt.tzinfo is not None and now_dt.tzinfo is None:
                    now_dt = datetime.now(timezone.utc)
                elif start_dt.tzinfo is None and now_dt.tzinfo is not None:
                    now_dt = now_dt.replace(tzinfo=None)
                elapsed_sec = (now_dt - start_dt).total_seconds()
                if elapsed_sec > late_min * 60:
                    cur_late = conn.execute(
                        """UPDATE session_roster
                           SET status='late', marked_by='system', marked_at=?
                           WHERE session_id=? AND student_id=? AND TRIM(COALESCE(status,''))=''""",
                        (now, session_id, sid),
                    )
                    if cur_late.rowcount:
                        is_late = True
                        conn.execute(
                            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
                               VALUES(?, 'auto_mark_late', 'system', '', ?, ?, ?, ?)""",
                            (
                                session_id,
                                _cs_json_dumps({
                                    "student_id": sid,
                                    "student_name": student_name,
                                    "late_after_min": late_min,
                                    "elapsed_min": round(elapsed_sec / 60.0, 1),
                                }),
                                ip,
                                user_agent,
                                now,
                            ),
                        )
            except Exception:
                pass

        # 8. 审计事件
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'checkin', 'student', ?, ?, ?, ?, ?)""",
            (
                session_id,
                sid,
                _cs_json_dumps({
                    "student_name": student_name,
                    "student_class": student_class,
                    "device_id": did,
                    "mode": mode,
                    "is_late": is_late,
                }),
                ip,
                user_agent,
                now,
            ),
        )
        identity = _device_classroom_identity(conn,device_id=did,session_id=session_id)
        conn.commit()
        return {
            "ok": True,
            "student_name": student_name,
            "device_id": did,
            "session_id": session_id,
            "is_late": is_late,
            "checkout_open": str(session.get("checkout_status") or "") == "open",
            "message": "签到成功（已迟到）" if is_late else "签到成功",
            **identity,
        }


def teacher_assign_checkin(
    *,
    session_id: int,
    device_id: str,
    student_id: str,
    actor: str = "",
    ip: str = "",
    user_agent: str = "",
) -> dict:
    """
    教师指定签到：将指定学生绑定到指定设备，无需密码。

    用于教师在仪表盘右键设备后选择学生直接签到。
    """
    if int(session_id) <= 0:
        return {"ok": False, "error": "invalid session_id"}
    did = str(device_id or "").strip()
    if not did:
        return {"ok": False, "error": "invalid device_id"}

    sid = str(student_id or "").strip()
    if not sid:
        return {"ok": False, "error": "请选择学生"}

    student = get_student_by_id(sid)
    if student is None:
        return {"ok": False, "error": "学生不存在"}
    if str(student.get("status") or "") != "active":
        return {"ok": False, "error": "学生账号已停用"}

    student_name = str(student.get("name") or "")
    student_class = str(student.get("class_name") or "")

    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        session_row = _device_checkin_session(conn, did, session_id)
        if not session_row:
            return {"ok": False, "error": "当前没有进行中的课堂"}
        session = _cs_auto_close_if_expired(conn, dict(session_row))
        if session.get("status") != "active":
            conn.commit()
            return {"ok": False, "error": "课堂已结束"}
        session_id = int(session["id"])

        # 检查该学生是否已绑定
        existing_student = conn.execute(
            "SELECT * FROM session_bindings WHERE session_id=? AND student_id=? AND unbound_at=''",
            (session_id, sid),
        ).fetchone()
        if existing_student:
            existing_device = str(existing_student["device_id"] or "")
            if existing_device == did:
                # 重复指派到同一台设备 → 幂等成功,不重复触发签到自动加分
                _capture_checkin(conn,session_id=session_id,student_id=sid,device_id=did,source="teacher_proxy")
                device = conn.execute("SELECT classroom_binding_revision FROM devices WHERE id=?",(did,)).fetchone()
                high = conn.execute("SELECT revision FROM classroom_binding_revisions WHERE device_id=?",(did,)).fetchone()
                if not device or not high or existing_student["binding_revision"] != high[0] or device[0] != high[0]:
                    _set_binding_revision(conn,session_id=session_id,student_id=sid,device_id=did)
                identity = _device_classroom_identity(conn,device_id=did,session_id=session_id)
                conn.commit()
                return {"ok": True, "already_bound": True, "student_name": student_name, "device_id": did, "session_id": session_id, "message": "已签到", **identity}
            else:
                conn.commit()
                return {"ok": False, "error": f"该学生已在设备 {existing_device} 上签到，请先解绑"}

        # 检查该设备是否已被其他学生绑定
        existing_device = conn.execute(
            "SELECT * FROM session_bindings WHERE session_id=? AND device_id=? AND unbound_at=''",
            (session_id, did),
        ).fetchone()
        if existing_device:
            other_name = str(existing_device["student_name"] or existing_device["student_id"])
            conn.commit()
            return {"ok": False, "error": f"该设备已被 {other_name} 签到，请先解绑"}

        # 清理已解绑的旧记录（UNIQUE 约束要求先删除）
        conn.execute(
            "DELETE FROM session_bindings WHERE session_id=? AND student_id=? AND unbound_at!=''",
            (session_id, sid),
        )
        conn.execute(
            "DELETE FROM session_bindings WHERE session_id=? AND device_id=? AND unbound_at!=''",
            (session_id, did),
        )

        now = now_iso()
        try:
            conn.execute(
                """INSERT INTO session_bindings(session_id, student_id, student_name, student_class, device_id, bound_at, unbound_at, unbound_by, unbound_reason, ip, user_agent)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (session_id, sid, student_name, student_class, did, now, "", "", "", ip, user_agent),
            )
        except sqlite3.IntegrityError:
            conn.rollback()
            return {"ok": False, "error": "签到冲突，请重试"}

        _set_binding_revision(conn,session_id=session_id,student_id=sid,device_id=did)
        _capture_checkin(conn,session_id=session_id,student_id=sid,device_id=did,source="teacher_proxy")
        _cs_add_checked_in_student_to_temp_roster(
            conn,
            session_id=session_id,
            student_id=sid,
            student_name=student_name,
            student_class=student_class,
            source="teacher_assign",
            actor_type="teacher",
            actor_id=str(actor or ""),
            device_id=did,
            ip=ip,
            user_agent=user_agent,
            now=now,
        )

        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'teacher_assign', 'teacher', ?, ?, ?, ?, ?)""",
            (session_id, str(actor or ""), _cs_json_dumps({"student_id": sid, "student_name": student_name, "student_class": student_class, "device_id": did}), ip, user_agent, now),
        )
        identity = _device_classroom_identity(conn,device_id=did,session_id=session_id)
        conn.commit()
        return {"ok": True, "student_name": student_name, "device_id": did, "session_id": session_id, "message": "教师指定签到成功", **identity}


def teacher_unbind_student(
    *,
    session_id: int,
    student_id: str,
    reason: str = "",
    actor: str = "",
    ip: str = "",
    user_agent: str = "",
) -> dict:
    """教师手动解绑某学生。"""
    sid = str(student_id or "").strip()
    if not sid:
        raise ValueError("student_id is required")

    now = now_iso()
    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM session_bindings WHERE session_id=? AND student_id=? AND unbound_at=''",
            (int(session_id), sid),
        ).fetchone()
        if not row:
            raise ValueError("未找到该学生的签到记录或已解绑")

        _advance_binding_revision(conn,str(row["device_id"]))
        conn.execute(
            "UPDATE session_bindings SET unbound_at=?, unbound_by='teacher', unbound_reason=? WHERE id=?",
            (now, _cs_safe_text(reason, limit=200), int(row["id"])),
        )
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'unbind', 'teacher', ?, ?, ?, ?, ?)""",
            (int(session_id), str(actor or ""), _cs_json_dumps({"student_id": sid, "device_id": str(row["device_id"]), "reason": reason}), ip, user_agent, now),
        )
        conn.commit()
        return {
            "ok": True,
            "message": f"已解绑 {row['student_name'] or sid}",
            "device_id": str(row["device_id"] or ""),
            "student_id": sid,
        }


def edit_class_session(
    *,
    session_id: int,
    title: str | None = None,
    class_name: str | None = None,
    class_names: list[str] | None = None,
    started_at: str | None = None,
    expires_at: str | None = None,
    actor: str = "",
    ip: str = "",
    user_agent: str = "",
    allow_closed: bool = False,
) -> dict:
    """编辑进行中的课堂：支持改标题 / 班级（可多班）/ 上课时间 / 到期时间。

    - 改 ``class_name`` / ``class_names``：按新班级（并班取并集去重）重建
      ``session_roster``（保留已标记状态的行与已签到学生对应的 roster 行），
      已有的 ``session_bindings`` **一律保留**——不属于新班级的学生作为
      "临时插班"继续计入出勤。``class_names`` 非 None 优先于 ``class_name``。
    - 改 ``started_at`` / ``expires_at``：值需为 ISO8601 字符串；传空串表示清空。
    - 任何字段传 ``None`` 表示不改。
    """
    now = now_iso()

    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone()
        if not row:
            raise ValueError("session not found")
        session = _cs_auto_close_if_expired(conn, dict(row))
        if session.get("status") != "active" and not allow_closed:
            conn.commit()
            raise ValueError("课堂已结束，无法编辑")

        changes: dict = {}
        updates: list[tuple[str, object]] = []

        if title is not None:
            new_title = _cs_safe_text(title, limit=100)
            if new_title != str(session.get("title") or ""):
                updates.append(("title=?", new_title))
                changes["title"] = new_title

        old_class = str(session.get("class_name") or "")
        old_classes = _cs_row_class_names(session)
        new_classes: list[str] | None = None
        if class_names is None and class_name is not None and _cs_safe_text(class_name, limit=100) == old_class:
            pass  # 旧调用方把展示串「一班、二班」原样回传——视为未改，防误重建名册
        elif class_names is not None or class_name is not None:
            new_classes = _cs_normalize_class_names(
                class_name if class_name is not None else "", class_names)
            if new_classes == old_classes:
                new_classes = None  # 班级实际没变，不触发名册重建
            else:
                new_class_display = _cs_class_display(new_classes)
                updates.append(("class_name=?", new_class_display))
                if _cs_has_column(conn, "class_sessions", "class_names"):
                    updates.append(("class_names=?", _cs_json_dumps(new_classes)))
                changes["class_name"] = {"old": old_class, "new": new_class_display}

        def _validate_iso(val: str, field: str) -> str:
            v = str(val or "").strip()
            if not v:
                return ""
            try:
                datetime.fromisoformat(v)
            except Exception:
                raise ValueError(f"{field} 格式错误，应为 ISO8601")
            return v

        if started_at is not None:
            new_started = _validate_iso(started_at, "started_at")
            if new_started != str(session.get("started_at") or ""):
                updates.append(("started_at=?", new_started))
                changes["started_at"] = new_started

        if expires_at is not None:
            new_expires = _validate_iso(expires_at, "expires_at")
            # 下课时间不能设到过去——一旦设过期,下次 _cs_auto_close_if_expired
            # 就会把课堂自动关闭,后续所有签到/自动加分全部失效。
            if new_expires and datetime.fromisoformat(new_expires).astimezone(timezone.utc) <= datetime.now(timezone.utc):
                raise ValueError("下课时间不能早于当前时间")
            if new_expires != str(session.get("expires_at") or ""):
                updates.append(("expires_at=?", new_expires))
                if _cs_has_column(conn, "class_sessions", "expires_at_utc"):
                    canonical = datetime.fromisoformat(new_expires).astimezone(timezone.utc).isoformat(timespec="seconds") if new_expires else ""
                    updates.append(("expires_at_utc=?", canonical))
                changes["expires_at"] = new_expires

        if not updates:
            conn.commit()
            return {"ok": True, "changed": False, "session": session}

        sql = "UPDATE class_sessions SET " + ", ".join(c for c, _ in updates) + " WHERE id=?"
        params = [v for _, v in updates] + [int(session_id)]
        conn.execute(sql, params)
        if "expires_at" in changes:
            # Expiry is part of the guarded identity: refresh live generations
            # in this same transaction, preserving current active bindings.
            bindings = conn.execute(
                "SELECT student_id, device_id FROM session_bindings WHERE session_id=? AND unbound_at=''",
                (int(session_id),),
            ).fetchall()
            for binding in bindings:
                _set_binding_revision(conn, session_id=int(session_id),
                    student_id=str(binding["student_id"]), device_id=str(binding["device_id"]))

        roster_inserted = 0
        roster_removed = 0
        if new_classes is not None:
            # 重建 roster：
            # 1) 删除当前所有 status='' / 'auto' 且没有对应 binding 的 roster 行（都是根据旧班级自动生成的占位）
            # 2) 插入新班级的 students（INSERT OR IGNORE 保留已被手动标记或已签到的行）
            bound_sids_rows = conn.execute(
                "SELECT DISTINCT student_id FROM session_bindings WHERE session_id=?",
                (int(session_id),),
            ).fetchall()
            bound_sids = {str(r["student_id"]) for r in bound_sids_rows}

            roster_rows = conn.execute(
                "SELECT student_id, status, is_temp FROM session_roster WHERE session_id=?",
                (int(session_id),),
            ).fetchall()
            # is_temp=1 的临时占位学员是教师手动加的，不是按旧班级派生的占位行，
            # 换班级重建名册时必须保留。
            to_delete = [
                str(r["student_id"])
                for r in roster_rows
                if str(r["student_id"]) not in bound_sids
                and str(r["status"] or "").strip().lower() in ("", "auto")
                and not int(r["is_temp"] or 0)
            ]
            for sid_rm in to_delete:
                conn.execute(
                    "DELETE FROM session_roster WHERE session_id=? AND student_id=?",
                    (int(session_id), sid_rm),
                )
                roster_removed += 1

            if new_classes:
                rows = _cs_active_students_for_classes(conn, new_classes)
                for r in rows:
                    try:
                        c = conn.execute(
                            """INSERT OR IGNORE INTO session_roster
                               (session_id, student_id, student_name, student_class, status, note, marked_by, marked_at, created_at)
                               VALUES(?,?,?,?,?,?,?,?,?)""",
                            (int(session_id), str(r["student_id"]), str(r["name"] or ""), str(r["class_name"] or ""), "", "", "", "", now),
                        )
                        roster_inserted += c.rowcount or 0
                    except Exception:
                        continue
            changes["roster_rebuilt"] = {"inserted": roster_inserted, "removed": roster_removed}

        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'edit', 'teacher', ?, ?, ?, ?, ?)""",
            (int(session_id), str(actor or ""), _cs_json_dumps(changes), ip, user_agent, now),
        )
        conn.commit()

        updated = conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone()
        return {
            "ok": True,
            "changed": True,
            "session": dict(updated) if updated else {},
            "roster_inserted": roster_inserted,
            "roster_removed": roster_removed,
        }


def get_checkin_class_suggestion(session_id: int) -> dict | None:
    """若当前课堂已签到学生都来自同一班级，且该班级 ≠ 当前 session.class_name，
    返回 ``{"suggested_class": ..., "bound_count": ...}``；否则返回 ``None``。

    阈值:至少 2 人签到。避免单个学生/误触发提示。
    """
    with get_db() as conn:
        row = conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone()
        if not row:
            return None
        if str(row["status"] or "") != "active":
            return None
        current_class = str(row["class_name"] or "").strip()
        current_classes = _cs_row_class_names(dict(row))

        bindings = conn.execute(
            "SELECT DISTINCT student_class FROM session_bindings WHERE session_id=? AND unbound_at=''",
            (int(session_id),),
        ).fetchall()
        classes = [str(b["student_class"] or "").strip() for b in bindings]
        classes = [c for c in classes if c]
        if len(classes) == 0:
            return None
        if len(set(classes)) != 1:
            return None
        suggested = classes[0]
        if suggested == current_class or suggested in current_classes:
            return None

        bound_count = conn.execute(
            "SELECT COUNT(*) AS n FROM session_bindings WHERE session_id=? AND unbound_at=''",
            (int(session_id),),
        ).fetchone()
        n = int(bound_count["n"] or 0) if bound_count else 0
        if n < 2:
            return None
        return {
            "session_id": int(row["id"]),
            "current_class": current_class,
            "suggested_class": suggested,
            "bound_count": n,
        }


def find_expired_unfinalized_class_sessions(now_iso_str: str, *, limit: int = 100) -> list[int]:
    """查询所有"已到期但未完成下课收尾"的课堂会话 id。

    收尾完成的标志:session_audit_events 中存在 event_type='session_finalized' 的事件
    (由 _finalize_session_close 在加分+通知客户端之后写入)。

    返回的会话包含两类:
      1) 仍 status='active' 但 expires_at <= now —— 后台任务还没来得及处理
      2) 已被 _cs_auto_close_if_expired 惰性关闭(status='closed'),但当时没走加分流程

    教师手动下课的会话也会写 session_finalized 标记,因此自动会被本查询排除。
    """
    safe_limit = max(1, min(int(limit or 100), 500))
    with get_db() as conn:
        expiry_clause = "cs.expires_at != '' AND cs.expires_at <= ?"
        params = [str(now_iso_str or "")]
        if _cs_has_column(conn, "class_sessions", "expires_at_utc"):
            utc_now = datetime.fromisoformat(str(now_iso_str)).astimezone(timezone.utc).isoformat(timespec="seconds")
            expiry_clause = "((cs.expires_at_utc<>'' AND cs.expires_at_utc<=?) OR (cs.expires_at_utc='' AND cs.expires_at<>'' AND cs.expires_at<=?))"
            params = [utc_now, str(now_iso_str or "")]
        rows = conn.execute(
            f"""
            SELECT cs.id FROM class_sessions cs
            LEFT JOIN session_audit_events e
                ON e.session_id = cs.id AND e.event_type = 'session_finalized'
            WHERE {expiry_clause}
              AND e.id IS NULL
            ORDER BY cs.id ASC
            LIMIT ?
            """,
            (*params, safe_limit),
        ).fetchall()
        return [int(r["id"]) for r in rows]


def mark_class_session_finalized(
    *,
    session_id: int,
    auto: bool,
    attended_count: int,
    points_awarded_count: int = 0,
) -> None:
    """写入 session_finalized 审计事件作为收尾完成的幂等标记。

    后台到时检查器(class_session_expiry_checker)用这个标记判断哪些过期 session
    仍需补加分。教师手动下课和自动到时下课都会写这一条。
    """
    detail = _cs_json_dumps({
        "auto": bool(auto),
        "attended": int(attended_count or 0),
        "points_awarded": int(points_awarded_count or 0),
    })
    with get_db() as conn:
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'session_finalized', ?, '', ?, '', '', ?)""",
            (int(session_id), "system" if auto else "teacher", detail, now_iso()),
        )
        conn.commit()


def close_class_session(
    *,
    session_id: int,
    reason: str = "",
    actor: str = "",
    ip: str = "",
    user_agent: str = "",
) -> dict:
    """教师下课：关闭会话 + 批量解绑。"""
    now = now_iso()
    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone()
        if not row:
            raise ValueError("session not found")
        if str(row["status"]) == "closed":
            return {"ok": True, "message": "课堂已结束", "already_closed": True}

        # 关闭会话
        conn.execute(
            "UPDATE class_sessions SET status='closed', closed_at=?, close_reason=? WHERE id=?",
            (now, _cs_safe_text(reason, limit=200), int(session_id)),
        )
        # 批量解绑
        _invalidate_session_bindings(conn, int(session_id))
        unbind_count = conn.execute(
            "UPDATE session_bindings SET unbound_at=?, unbound_by='system', unbound_reason='class ended' WHERE session_id=? AND unbound_at=''",
            (now, int(session_id)),
        ).rowcount or 0
        # 未签到的名册学生自动落为缺勤（在解绑之后：系统解绑仍视作已出勤，不会误标）
        auto_absent_count = _cs_mark_unchecked_absent(conn, int(session_id), now)
        # 若本课已发起签退，已签到但未签退的名册学生自动标为早退
        auto_early_leave_count = _cs_mark_unchecked_out_early_leave(conn, int(session_id), now)
        # 审计
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'close', 'teacher', ?, ?, ?, ?, ?)""",
            (int(session_id), str(actor or ""), _cs_json_dumps({"reason": reason, "unbound_count": unbind_count, "auto_early_leave_count": auto_early_leave_count}), ip, user_agent, now),
        )
        conn.commit()
        return {
            "ok": True,
            "message": "课堂已结束",
            "unbound_count": unbind_count,
            "auto_absent_count": auto_absent_count,
            "auto_early_leave_count": auto_early_leave_count,
        }


def cancel_session_force_checkin(
    *,
    session_id: int,
    device_ids: list[str] | None = None,
    cancel_all: bool = False,
    actor: str = "",
    ip: str = "",
    user_agent: str = "",
) -> dict:
    """取消单台/多台设备或全课堂的强制签到（及强制签退）。"""
    now = now_iso()
    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone()
        if not row:
            raise ValueError("session not found")
        session = _cs_auto_close_if_expired(conn, dict(row))
        if session.get("status") != "active":
            conn.commit()
            raise ValueError("课堂已结束")
        targets = _cs_json_loads_list(session.get("target_device_ids_json", "[]"))
        if cancel_all:
            if _cs_has_column(conn, "class_sessions", "force_checkin"):
                conn.execute(
                    "UPDATE class_sessions SET force_checkin=0, checkout_force=0 WHERE id=?",
                    (int(session_id),),
                )
            conn.execute(
                """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
                   VALUES(?, 'force_checkin_cancel_all', 'teacher', ?, ?, ?, ?, ?)""",
                (int(session_id), str(actor or ""), _cs_json_dumps({"target_count": len(targets)}), ip, user_agent, now),
            )
            updated = dict(conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone())
            conn.commit()
            return {"ok": True, "cancel_all": True, "device_ids": targets, "session": updated}

        clean_ids: list[str] = []
        seen: set[str] = set()
        for d in device_ids or []:
            v = str(d or "").strip()
            if v and v not in seen:
                seen.add(v)
                clean_ids.append(v)
        if not clean_ids:
            raise ValueError("请指定要取消强制签到的设备")
        exempt = _cs_json_loads_list(session.get("force_exempt_device_ids_json", "[]"))
        merged = list(dict.fromkeys([*exempt, *clean_ids]))
        if _cs_has_column(conn, "class_sessions", "force_exempt_device_ids_json"):
            conn.execute(
                "UPDATE class_sessions SET force_exempt_device_ids_json=? WHERE id=?",
                (_cs_json_dumps(merged), int(session_id)),
            )
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'force_checkin_cancel_device', 'teacher', ?, ?, ?, ?, ?)""",
            (int(session_id), str(actor or ""), _cs_json_dumps({"device_ids": clean_ids}), ip, user_agent, now),
        )
        updated = dict(conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone())
        conn.commit()
        return {"ok": True, "cancel_all": False, "device_ids": clean_ids, "exempt_device_ids": merged, "session": updated}


def update_session_checkin_secret(
    *,
    session_id: int,
    checkin_mode: str | None = None,
    checkin_secret: str | None = None,
    actor: str = "",
    ip: str = "",
    user_agent: str = "",
) -> dict:
    """上课中途更新签到验证方式/口令/九宫格图案。"""
    from ..classroom.checkin_auth import normalize_checkin_mode, normalize_secret, session_checkin_mode

    now = now_iso()
    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone()
        if not row:
            raise ValueError("session not found")
        session = _cs_auto_close_if_expired(conn, dict(row))
        if session.get("status") != "active":
            conn.commit()
            raise ValueError("课堂已结束")
        mode = normalize_checkin_mode(checkin_mode, require_password=True) if checkin_mode is not None else session_checkin_mode(session)
        secret = normalize_secret(mode, checkin_secret if checkin_secret is not None else session.get("checkin_secret", ""), required=True)
        conn.execute(
            "UPDATE class_sessions SET checkin_mode=?, checkin_secret=?, require_password=? WHERE id=?",
            (mode, secret, 1 if mode == "password" else 0, int(session_id)),
        )
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'checkin_secret_update', 'teacher', ?, ?, ?, ?, ?)""",
            (int(session_id), str(actor or ""), _cs_json_dumps({"checkin_mode": mode}), ip, user_agent, now),
        )
        updated = dict(conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone())
        conn.commit()
        return {"ok": True, "session": updated}


def start_session_checkout(
    *,
    session_id: int,
    checkout_mode: str | None = None,
    checkout_secret: str | None = None,
    checkout_force: bool | None = None,
    actor: str = "",
    auto: bool = False,
    ip: str = "",
    user_agent: str = "",
) -> dict:
    """开启课堂签退（手动或快下课自动触发）。返回待签退的已绑定设备列表。"""
    from ..classroom.checkin_auth import normalize_checkout_mode, normalize_secret, session_checkout_mode

    now = now_iso()
    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone()
        if not row:
            raise ValueError("session not found")
        session = _cs_auto_close_if_expired(conn, dict(row))
        if session.get("status") != "active":
            conn.commit()
            raise ValueError("课堂已结束")

        cur_status = str(session.get("checkout_status") or "none").strip().lower()
        if auto and cur_status != "none":
            conn.commit()
            return {"ok": True, "already_started": True, "session": session, "targets": []}

        mode = normalize_checkout_mode(checkout_mode) if checkout_mode is not None else session_checkout_mode(session)
        raw_secret = checkout_secret if checkout_secret is not None else str(session.get("checkout_secret") or "")
        secret = normalize_secret(mode, raw_secret, required=True)
        force_val = (1 if checkout_force else 0) if checkout_force is not None else int(session.get("checkout_force", 0) or 0)

        started_at = str(session.get("checkout_started_at") or "").strip() or now
        conn.execute(
            """UPDATE class_sessions
               SET checkout_enabled=1, checkout_mode=?, checkout_secret=?, checkout_force=?,
                   checkout_status='open', checkout_started_at=?, checkout_closed_at=''
               WHERE id=?""",
            (mode, secret, force_val, started_at, int(session_id)),
        )
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'checkout_start', ?, ?, ?, ?, ?, ?)""",
            (
                int(session_id),
                "system" if auto else "teacher",
                "" if auto else str(actor or ""),
                _cs_json_dumps({"auto": bool(auto), "checkout_mode": mode, "checkout_force": bool(force_val)}),
                ip,
                user_agent,
                now,
            ),
        )
        updated = dict(conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone())
        bindings = conn.execute(
            """SELECT device_id, student_id, student_name FROM session_bindings
               WHERE session_id=? AND unbound_at='' AND TRIM(COALESCE(checked_out_at,''))=''""",
            (int(session_id),),
        ).fetchall()
        targets = [dict(b) for b in bindings]
        conn.commit()
        return {"ok": True, "already_started": False, "session": updated, "targets": targets}


def close_session_checkout(
    *,
    session_id: int,
    actor: str = "",
    ip: str = "",
    user_agent: str = "",
) -> dict:
    """手动结束当前签退窗口（不下课）。"""
    now = now_iso()
    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone()
        if not row:
            raise ValueError("session not found")
        session = _cs_auto_close_if_expired(conn, dict(row))
        if session.get("status") != "active":
            conn.commit()
            raise ValueError("课堂已结束")
        conn.execute(
            "UPDATE class_sessions SET checkout_status='closed', checkout_closed_at=? WHERE id=?",
            (now, int(session_id)),
        )
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'checkout_close', 'teacher', ?, '{}', ?, ?, ?)""",
            (int(session_id), str(actor or ""), ip, user_agent, now),
        )
        pending = conn.execute(
            """SELECT device_id FROM session_bindings
               WHERE session_id=? AND unbound_at='' AND TRIM(COALESCE(checked_out_at,''))=''""",
            (int(session_id),),
        ).fetchall()
        updated = dict(conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone())
        conn.commit()
        return {"ok": True, "session": updated, "pending_device_ids": [str(r["device_id"]) for r in pending]}


def find_sessions_due_for_auto_checkout(now_iso_str: str, *, limit: int = 50) -> list[dict]:
    """扫描已到达自动签退时间（expires_at - checkout_before_end_min <= now < expires_at）的活跃课堂。"""
    from datetime import timedelta

    safe_limit = max(1, min(int(limit or 50), 200))
    with get_db() as conn:
        if not _cs_has_column(conn, "class_sessions", "checkout_enabled"):
            return []
        rows = conn.execute(
            """SELECT * FROM class_sessions
               WHERE status='active' AND checkout_enabled=1
                 AND checkout_trigger='auto' AND checkout_status='none'
                 AND expires_at<>''
               ORDER BY id ASC LIMIT ?""",
            (safe_limit,),
        ).fetchall()
    due: list[dict] = []
    now_local = datetime.fromisoformat(now_iso_str)
    now_utc = datetime.now(timezone.utc)
    for r in rows:
        s = dict(r)
        before_min = max(1, min(120, int(s.get("checkout_before_end_min", 5) or 5)))
        canonical = str(s.get("expires_at_utc") or "").strip()
        try:
            if canonical:
                exp = datetime.fromisoformat(canonical)
                trigger_at = exp - timedelta(minutes=before_min)
                if trigger_at <= now_utc < exp:
                    due.append(s)
            else:
                exp = datetime.fromisoformat(str(s.get("expires_at") or "").strip())
                trigger_at = exp - timedelta(minutes=before_min)
                if trigger_at <= now_local < exp:
                    due.append(s)
        except Exception:
            continue
    return due


def student_checkout(
    *,
    device_id: str,
    session_id: int,
    credential: str = "",
    ip: str = "",
    user_agent: str = "",
) -> dict:
    """学生签退核心：校验绑定与签退验证方式，写入 checked_out_at。"""
    from ..classroom.checkin_auth import session_checkout_mode, verify_gesture, verify_passcode

    if int(session_id) <= 0:
        return {"ok": False, "error": "invalid session_id"}
    did = str(device_id or "").strip()
    if not did:
        return {"ok": False, "error": "invalid device_id"}

    cred = str(credential or "")
    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone()
        if not row:
            return {"ok": False, "error": "课堂不存在"}
        session = _cs_auto_close_if_expired(conn, dict(row))
        if session.get("status") != "active":
            conn.commit()
            return {"ok": False, "error": "课堂已结束"}
        if str(session.get("checkout_status") or "").strip().lower() != "open":
            conn.commit()
            return {"ok": False, "error": "当前未开启签退或签退已结束"}

        binding = conn.execute(
            "SELECT * FROM session_bindings WHERE session_id=? AND device_id=? AND unbound_at=''",
            (int(session_id), did),
        ).fetchone()
        if not binding:
            conn.commit()
            return {"ok": False, "error": "本设备尚未签到，无需签退"}

        stu_id = str(binding["student_id"] or "")
        stu_name = str(binding["student_name"] or "")
        existing_co = str(binding["checked_out_at"] or "").strip()
        if existing_co:
            conn.commit()
            return {
                "ok": True,
                "already_checked_out": True,
                "session_id": int(session_id),
                "student_id": stu_id,
                "student_name": stu_name,
                "checked_out_at": existing_co,
                "message": "已完成签退",
            }

        mode = session_checkout_mode(session)
        if mode == "password":
            if not cred:
                return {"ok": False, "error": "请输入密码"}
            student = get_student_by_id(stu_id)
            if not student:
                return {"ok": False, "error": "学生账号异常"}
            has_hash = bool(str(student.get("password_hash") or "").strip())
            if has_hash:
                if not verify_student_password(stu_id, cred):
                    return {"ok": False, "error": "密码错误"}
            else:
                if cred != stu_id:
                    return {"ok": False, "error": "密码错误（未设密码时请用学号）"}
        elif mode == "passcode":
            if not cred.strip():
                return {"ok": False, "error": "请输入签退口令"}
            if not verify_passcode(cred, str(session.get("checkout_secret") or "")):
                return {"ok": False, "error": "签退口令错误"}
        elif mode == "gesture":
            if not cred.strip():
                return {"ok": False, "error": "请绘制九宫格手势图案"}
            if not verify_gesture(cred, str(session.get("checkout_secret") or "")):
                return {"ok": False, "error": "九宫格图案错误"}

        now = now_iso()
        conn.execute(
            "UPDATE session_bindings SET checked_out_at=?, checkout_by='student', checkout_method=? WHERE id=?",
            (now, mode, int(binding["id"])),
        )
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'checkout', 'student', ?, ?, ?, ?, ?)""",
            (
                int(session_id),
                stu_id,
                _cs_json_dumps({"student_name": stu_name, "device_id": did, "method": mode}),
                ip,
                user_agent,
                now,
            ),
        )
        conn.commit()
        return {
            "ok": True,
            "already_checked_out": False,
            "session_id": int(session_id),
            "student_id": stu_id,
            "student_name": stu_name,
            "checked_out_at": now,
            "message": "签退成功",
        }


def teacher_proxy_checkout(
    *,
    session_id: int,
    student_ids: list[str],
    actor: str = "",
    ip: str = "",
    user_agent: str = "",
) -> dict:
    """教师为指定学生代签退。"""
    now = now_iso()
    clean_sids = list(dict.fromkeys(str(s or "").strip() for s in student_ids if str(s or "").strip()))
    if not clean_sids:
        raise ValueError("请选择需要代签退的学生")
    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM class_sessions WHERE id=?", (int(session_id),)).fetchone()
        if not row:
            raise ValueError("session not found")
        session = _cs_auto_close_if_expired(conn, dict(row))
        checked_out: list[dict] = []
        skipped: list[dict] = []
        for stu_id in clean_sids:
            binding = conn.execute(
                """SELECT * FROM session_bindings
                   WHERE session_id=? AND student_id=? AND (unbound_at='' OR unbound_by='system')
                   ORDER BY id DESC LIMIT 1""",
                (int(session_id), stu_id),
            ).fetchone()
            if not binding:
                skipped.append({"student_id": stu_id, "error": "该学生未签到"})
                continue
            if str(binding["checked_out_at"] or "").strip():
                skipped.append({"student_id": stu_id, "error": "已签退"})
                continue
            conn.execute(
                "UPDATE session_bindings SET checked_out_at=?, checkout_by='teacher', checkout_method='teacher_proxy' WHERE id=?",
                (now, int(binding["id"])),
            )
            # 若课堂已结束且该生被系统自动判了早退，教师补签退时帮其撤销系统早退
            conn.execute(
                """UPDATE session_roster
                   SET status='', marked_by=?, marked_at=?
                   WHERE session_id=? AND student_id=? AND status='early_leave' AND marked_by='system'""",
                (str(actor or ""), now, int(session_id), stu_id),
            )
            checked_out.append({
                "student_id": stu_id,
                "student_name": str(binding["student_name"] or ""),
                "device_id": str(binding["device_id"] or ""),
                "active_binding": not str(binding["unbound_at"] or "").strip(),
            })
        if checked_out:
            conn.execute(
                """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
                   VALUES(?, 'teacher_checkout', 'teacher', ?, ?, ?, ?, ?)""",
                (
                    int(session_id),
                    str(actor or ""),
                    _cs_json_dumps({"student_ids": [c["student_id"] for c in checked_out]}),
                    ip,
                    user_agent,
                    now,
                ),
            )
        conn.commit()
        return {
            "ok": True,
            "session_active": session.get("status") == "active",
            "checked_out": checked_out,
            "skipped": skipped,
        }


def get_device_checkout_state(*, device_id: str, session_id: int) -> dict | None:
    """查询设备在指定课堂的当前绑定签退状态（用于断线重连 sync_registry）。"""
    with get_db() as conn:
        if not _cs_has_column(conn, "session_bindings", "checked_out_at"):
            return None
        row = conn.execute(
            """SELECT student_id, student_name, checked_out_at
               FROM session_bindings
               WHERE session_id=? AND device_id=? AND unbound_at=''
               LIMIT 1""",
            (int(session_id), str(device_id or "").strip()),
        ).fetchone()
        return dict(row) if row else None


def get_device_binding_map() -> dict[str, dict]:
    """
    获取当前活跃课堂中的设备→学生映射。

    返回 {device_id: {"student_id": ..., "student_name": ..., "student_class": ...}}
    """
    with get_db() as conn:
        session_row = conn.execute("SELECT * FROM class_sessions WHERE status='active' ORDER BY id DESC LIMIT 1").fetchone()
        if not session_row:
            return {}
        session = _cs_auto_close_if_expired(conn, dict(session_row))
        conn.commit()
        if session.get("status") != "active":
            return {}

        rows = conn.execute(
            "SELECT device_id, student_id, student_name, student_class FROM session_bindings WHERE session_id=? AND unbound_at=''",
            (int(session["id"]),),
        ).fetchall()
        return {
            str(r["device_id"]): {
                "student_id": str(r["student_id"]),
                "student_name": str(r["student_name"]),
                "student_class": str(r["student_class"]),
            }
            for r in rows
        }


def get_random_pick_round(teacher: str, *, connection=None) -> Optional[dict]:
    """读取某教师进行中的随机选人一轮。无记录 → None。"""
    key = str(teacher or "").strip()
    if not key:
        return None
    with (nullcontext(connection) if connection is not None else get_db()) as conn:
        row = conn.execute("SELECT * FROM random_pick_rounds WHERE teacher=?", (key,)).fetchone()
        return dict(row) if row else None


def save_random_pick_round(teacher: str, *, round_no: int, pool: List[str], picked: List[str], connection=None) -> None:
    """保存（或重置）某教师进行中的一轮。pool/picked 均为 device_id 列表。"""
    key = str(teacher or "").strip()
    if not key:
        return
    with (nullcontext(connection) if connection is not None else get_db()) as conn:
        conn.execute(
            """
            INSERT INTO random_pick_rounds(teacher, round_no, pool_json, picked_json, updated_at)
            VALUES(?,?,?,?,?)
            ON CONFLICT(teacher) DO UPDATE SET
                round_no=excluded.round_no, pool_json=excluded.pool_json,
                picked_json=excluded.picked_json, updated_at=excluded.updated_at
            """,
            (
                key,
                max(1, int(round_no or 1)),
                _json_dumps([str(x) for x in pool or []]),
                _json_dumps([str(x) for x in picked or []]),
                now_iso(),
            ),
        )
        if connection is None: conn.commit()


def get_student_avatar_file_id_map(student_ids: List[str]) -> Dict[str, str]:
    """社区版无商城头像表，统一返回空映射。"""
    return {}


def _class_session_where(
    *,
    created_by: Optional[str] = None,
    created_by_user_id: int | None = None,
    keyword: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    status: Optional[str] = None,
    class_name: Optional[str] = None,
) -> tuple[str, list]:
    """list_class_sessions / count_class_sessions 共用的 WHERE 构造，防止两处条件漂移。"""
    where_parts: list = []
    params: list = []
    if created_by_user_id is not None:
        where_parts.append("created_by_user_id=?")
        params.append(created_by_user_id)
    if created_by is not None:
        where_parts.append("created_by=?")
        params.append(created_by)
    kw = str(keyword or "").strip()
    if kw:
        where_parts.append("(title LIKE ? OR class_name LIKE ?)")
        params.extend([f"%{kw}%", f"%{kw}%"])
    cn = str(class_name or "").strip()
    if cn:
        where_parts.append("class_name=?")
        params.append(cn)
    if start_date:
        where_parts.append("created_at>=?")
        params.append(str(start_date))
    if end_date:
        where_parts.append("created_at<=?")
        params.append(str(end_date))
    st = str(status or "").strip()
    if st:
        where_parts.append("status=?")
        params.append(st)
    where = (" WHERE " + " AND ".join(where_parts)) if where_parts else ""
    return where, params


def count_class_sessions(
    *,
    created_by: Optional[str] = None,
    created_by_user_id: int | None = None,
    visible=None,
    keyword: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    status: Optional[str] = None,
    class_name: Optional[str] = None,
) -> int:
    """与 list_class_sessions 同条件的总数（前端分页用）。"""
    where, params = _class_session_where(
        created_by=created_by, created_by_user_id=created_by_user_id, keyword=keyword, start_date=start_date,
        end_date=end_date, status=status, class_name=class_name,
    )
    with get_db() as conn:
        if visible is not None:
            return sum(1 for row in conn.execute(f"SELECT * FROM class_sessions{where}", tuple(params)) if visible(dict(row)))
        row = conn.execute(
            f"SELECT COUNT(*) AS c FROM class_sessions{where}", tuple(params)
        ).fetchone()
        return int(row["c"]) if row else 0


def list_class_session_class_names(*, created_by: Optional[str] = None, created_by_user_id: int | None = None, visible=None) -> list[str]:
    """历史课堂里出现过的班级名（去重、排序），前端班级下拉筛选用。

    ``created_by`` scoping 同 list_class_sessions：None=admin 全看。空班级名排除。
    """
    where, params = _class_session_where(created_by=created_by, created_by_user_id=created_by_user_id)
    with get_db() as conn:
        rows = conn.execute(f"SELECT * FROM class_sessions{where}", tuple(params))
        return sorted({str(r["class_name"]) for r in rows
                       if str(r["class_name"] or "").strip() and (visible is None or visible(dict(r)))})


def list_class_sessions(
    *,
    limit: int = 20,
    offset: int = 0,
    created_by: Optional[str] = None,
    created_by_user_id: int | None = None,
    visible=None,
    keyword: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    status: Optional[str] = None,
    class_name: Optional[str] = None,
) -> list[dict]:
    """历史课堂列表。

    - ``created_by``: scoping，仅返回该用户创建的课堂（None=admin 全看）
    - ``keyword``: 标题/班级模糊匹配
    - ``start_date``/``end_date``: 按 created_at 范围过滤（ISO 字符串，字典序即时间序）
    - ``status``: 'active' | 'closed' 过滤
    - ``class_name``: 班级名精确过滤
    """
    safe_limit = max(1, min(int(limit or 20), 200))
    safe_offset = max(0, int(offset or 0))
    where, params = _class_session_where(
        created_by=created_by, created_by_user_id=created_by_user_id, keyword=keyword, start_date=start_date,
        end_date=end_date, status=status, class_name=class_name,
    )
    with get_db() as conn:
        if visible is None:
            rows = conn.execute(
                f"SELECT * FROM class_sessions{where} ORDER BY id DESC LIMIT ? OFFSET ?",
                (*params, safe_limit, safe_offset),
            ).fetchall()
        else:
            rows = [row for row in conn.execute(
                f"SELECT * FROM class_sessions{where} ORDER BY id DESC", tuple(params)
            ) if visible(dict(row))][safe_offset:safe_offset+safe_limit]
        result = []
        for row in rows:
            s = dict(row)
            # 已签到人数：当前仍绑定 + 下课时系统自动解绑（都视为成功签到），
            # 排除教师中途手动解绑（unbound_by='teacher'）。
            cnt = conn.execute(
                """SELECT COUNT(*) as c FROM session_bindings
                   WHERE session_id=? AND (unbound_at='' OR unbound_by='system')""",
                (s["id"],),
            ).fetchone()
            target_ids = _cs_json_loads_list(s.get("target_device_ids_json", "[]"))
            s["bound_count"] = cnt["c"] if cnt else 0
            s["target_count"] = len(target_ids)
            roster_rows = conn.execute(
                "SELECT student_id, LOWER(TRIM(COALESCE(status,''))) AS st FROM session_roster WHERE session_id=?",
                (s["id"],),
            ).fetchall()
            rc = {"present": 0, "absent": 0, "leave": 0, "late": 0, "early_leave": 0, "pending": 0, "makeup": 0}
            for rr in roster_rows:
                m = str(rr["st"] or "")
                if m == "makeup":
                    rc["makeup"] += 1
                elif m in ("absent", "leave", "late", "early_leave", "present"):
                    rc[m] += 1
                else:
                    has = conn.execute(
                        "SELECT 1 FROM session_bindings WHERE session_id=? AND student_id=? "
                        "AND (unbound_at='' OR unbound_by='system') LIMIT 1",
                        (s["id"], str(rr["student_id"])),
                    ).fetchone()
                    rc["present" if has else "pending"] += 1
            s["roster_total"] = len(roster_rows)
            s["roster_present"] = rc["present"]
            s["roster_absent"] = rc["absent"]
            s["roster_leave"] = rc["leave"]
            s["roster_late"] = rc["late"]
            s["roster_early_leave"] = rc["early_leave"]
            s["roster_makeup"] = rc["makeup"]
            s["roster_pending"] = rc["pending"]
            result.append(s)
        return result


def list_bindings_by_device(
    *,
    device_id: str,
    start_time: str = "",
    end_time: str = "",
    class_name: str = "",
    created_by: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
) -> dict:
    """按设备查询历史签到记录,可按签到时间/班级/创建者过滤。

    - ``device_id``: 必填,设备 ID 精确匹配
    - ``start_time``/``end_time``: 形如 "YYYY-MM-DD HH:MM:SS" 的 ISO 字符串,
      与 session_bindings.bound_at 比较 (字典序即时间序)
    - ``class_name``: 按学生当时签到时记录的 student_class 过滤
    - ``created_by``: scoping; ``None`` 表示 admin 全看, 非空表示仅该教师创建的课堂
    - 返回 ``{"items": [...], "total": int}``。每条 item 附带 session_title / session_class_name
      便于前端展示。
    """
    did = str(device_id or "").strip()
    if not did:
        return {"items": [], "total": 0}

    safe_limit = max(1, min(int(limit or 200), 500))
    safe_offset = max(0, int(offset or 0))

    where_parts = ["sb.device_id=?"]
    params: list = [did]

    if start_time:
        where_parts.append("sb.bound_at>=?")
        params.append(str(start_time))
    if end_time:
        where_parts.append("sb.bound_at<=?")
        params.append(str(end_time))
    if class_name:
        where_parts.append("sb.student_class=?")
        params.append(str(class_name))
    if created_by is not None:
        where_parts.append("cs.created_by=?")
        params.append(str(created_by))

    where_sql = " AND ".join(where_parts)
    base_sql = (
        "FROM session_bindings sb "
        "JOIN class_sessions cs ON cs.id = sb.session_id "
        f"WHERE {where_sql}"
    )

    with get_db() as conn:
        total_row = conn.execute(
            f"SELECT COUNT(*) AS c {base_sql}",
            tuple(params),
        ).fetchone()
        total = int(total_row["c"]) if total_row else 0

        rows = conn.execute(
            "SELECT sb.id, sb.session_id, sb.student_id, sb.student_name, sb.student_class, "
            "       sb.device_id, sb.bound_at, sb.unbound_at, sb.unbound_by, sb.unbound_reason, "
            "       cs.title AS session_title, cs.class_name AS session_class_name, "
            "       cs.status AS session_status "
            f"{base_sql} "
            "ORDER BY sb.bound_at DESC LIMIT ? OFFSET ?",
            tuple(params + [safe_limit, safe_offset]),
        ).fetchall()

        return {
            "items": [dict(r) for r in rows],
            "total": total,
        }


def list_bindings_by_student(
    *,
    keyword: str,
    start_time: str = "",
    end_time: str = "",
    class_name: str = "",
    created_by: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
) -> dict:
    """按学生查询跨课堂历史签到记录（与 list_bindings_by_device 对称）。

    - ``keyword``: 必填，精确匹配学号 ``student_id`` 或 模糊匹配姓名 ``student_name``
      （重名也能查到，故学号精确与姓名模糊取并集）
    - ``start_time``/``end_time``/``class_name``/``created_by``: 同 list_bindings_by_device
    - 返回 ``{"items": [...], "total": int}``，每条 item 附带 device_id / session_title /
      session_class_name / session_status 便于前端展示。
    """
    kw = str(keyword or "").strip()
    if not kw:
        return {"items": [], "total": 0}

    safe_limit = max(1, min(int(limit or 200), 500))
    safe_offset = max(0, int(offset or 0))

    where_parts = ["(sb.student_id=? OR sb.student_name LIKE ?)"]
    params: list = [kw, f"%{kw}%"]

    if start_time:
        where_parts.append("sb.bound_at>=?")
        params.append(str(start_time))
    if end_time:
        where_parts.append("sb.bound_at<=?")
        params.append(str(end_time))
    if class_name:
        where_parts.append("sb.student_class=?")
        params.append(str(class_name))
    if created_by is not None:
        where_parts.append("cs.created_by=?")
        params.append(str(created_by))

    where_sql = " AND ".join(where_parts)
    base_sql = (
        "FROM session_bindings sb "
        "JOIN class_sessions cs ON cs.id = sb.session_id "
        f"WHERE {where_sql}"
    )

    with get_db() as conn:
        total_row = conn.execute(
            f"SELECT COUNT(*) AS c {base_sql}",
            tuple(params),
        ).fetchone()
        total = int(total_row["c"]) if total_row else 0

        rows = conn.execute(
            "SELECT sb.id, sb.session_id, sb.student_id, sb.student_name, sb.student_class, "
            "       sb.device_id, sb.bound_at, sb.unbound_at, sb.unbound_by, sb.unbound_reason, "
            "       cs.title AS session_title, cs.class_name AS session_class_name, "
            "       cs.status AS session_status "
            f"{base_sql} "
            "ORDER BY sb.bound_at DESC LIMIT ? OFFSET ?",
            tuple(params + [safe_limit, safe_offset]),
        ).fetchall()

        return {
            "items": [dict(r) for r in rows],
            "total": total,
        }


def list_makeup_candidates(
    *,
    student_id: str,
    exclude_session_id: Optional[int] = None,
    keyword: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
) -> dict:
    """列出某生未被补的「非已签到」历史课（缺勤/请假/迟到/早退/未签到）。

    候选改为「非已签到的所有状态」：
    - 手动状态 absent/leave/late/early_leave：不限课堂状态，均可候选。
    - 未签到（status 为 ''/'auto' 即 NOT IN 四种+makeup）且无有效签到绑定
      （无 unbound_at='' OR unbound_by='system' 的 binding），**且课堂已结束
      （cs.status='closed'）**——进行中的课学生还可能签到，不能算漏课。

    **跨老师**：不按 created_by 过滤——这是补课选择器的受控例外（只读、最少字段）。
    排除：present（有有效签到绑定）、makeup 行（本课是该生的补课出席）、已被补的课、
    以及 exclude_session_id（当前补课所在课）。
    status 字段为派生值：四种手动状态原样返回，其余（未签到）返回 'pending'。
    返回 {"items":[...], "total":int}。
    """
    stu = str(student_id or "").strip()
    if not stu:
        return {"items": [], "total": 0}

    safe_limit = max(1, min(int(limit or 200), 500))
    safe_offset = max(0, int(offset or 0))

    where = [
        "sr.student_id=?",
        # 非已签到都可补：手动缺勤/请假/迟到/早退（不限课堂状态）
        # 或「未签到」（无手动状态且无有效签到，且课堂已结束——进行中的课还可能签到）
        # 'present'（手动补签）与 makeup 同为出勤，不算漏课
        "( LOWER(TRIM(COALESCE(sr.status,''))) IN ('absent','leave','late','early_leave') "
        "  OR ( LOWER(TRIM(COALESCE(sr.status,''))) NOT IN "
        "         ('absent','leave','late','early_leave','makeup','present') "
        "       AND cs.status='closed' "
        "       AND NOT EXISTS (SELECT 1 FROM session_bindings b "
        "                       WHERE b.session_id=cs.id AND b.student_id=sr.student_id "
        "                         AND (b.unbound_at='' OR b.unbound_by='system')) ) )",
        "NOT EXISTS (SELECT 1 FROM session_makeup_links ml "
        "            WHERE ml.student_id=sr.student_id AND ml.original_session_id=cs.id)",
    ]
    params: list = [stu]
    if exclude_session_id is not None:
        where.append("cs.id<>?")
        params.append(int(exclude_session_id))
    kw = str(keyword or "").strip()
    if kw:
        where.append("(cs.title LIKE ? OR cs.class_name LIKE ?)")
        params.extend([f"%{kw}%", f"%{kw}%"])

    where_sql = " AND ".join(where)
    base = (
        "FROM session_roster sr "
        "JOIN class_sessions cs ON cs.id = sr.session_id "
        f"WHERE {where_sql}"
    )
    with get_db() as conn:
        total_row = conn.execute(f"SELECT COUNT(*) AS c {base}", tuple(params)).fetchone()
        total = int(total_row["c"]) if total_row else 0
        rows = conn.execute(
            "SELECT cs.id AS session_id, cs.title, cs.class_name, cs.created_by, "
            "       cs.started_at, cs.created_at, "
            "       CASE WHEN LOWER(TRIM(COALESCE(sr.status,''))) IN "
            "                 ('absent','leave','late','early_leave') "
            "            THEN LOWER(TRIM(COALESCE(sr.status,''))) "
            "            ELSE 'pending' END AS status, sr.note "
            f"{base} "
            "ORDER BY cs.started_at DESC, cs.created_at DESC LIMIT ? OFFSET ?",
            tuple(params + [safe_limit, safe_offset]),
        ).fetchall()
        return {"items": [dict(r) for r in rows], "total": total}


def list_common_makeup_candidates(
    *,
    student_ids: list,
    exclude_session_id: Optional[int] = None,
    keyword: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
) -> dict:
    """多名学生的「共同可补漏课」交集：所有学生都缺席的同一节历史课。

    可补条件与 list_makeup_candidates 完全一致（手动 absent/leave/late/early_leave 不限课堂状态；
    或未签到 + 课堂 closed + 无有效绑定；且该生未补过该课）。**跨老师**（只读受控例外）。
    student_ids 去重后取 n，GROUP BY cs.id HAVING COUNT(DISTINCT sr.student_id)=n 求交集。
    返回 {"items":[{session_id,title,class_name,created_by,started_at,created_at,miss_count}], "total":int}。
    """
    ids: list = []
    for raw in student_ids or []:
        v = str(raw or "").strip()
        if v and v not in ids:
            ids.append(v)
    if not ids:
        return {"items": [], "total": 0}
    n = len(ids)
    safe_limit = max(1, min(int(limit or 200), 500))
    safe_offset = max(0, int(offset or 0))

    placeholders = ",".join("?" * n)
    where = [
        f"sr.student_id IN ({placeholders})",
        # 与 list_makeup_candidates 保持一致：'present'（手动补签）不算漏课
        "( LOWER(TRIM(COALESCE(sr.status,''))) IN ('absent','leave','late','early_leave') "
        "  OR ( LOWER(TRIM(COALESCE(sr.status,''))) NOT IN "
        "         ('absent','leave','late','early_leave','makeup','present') "
        "       AND cs.status='closed' "
        "       AND NOT EXISTS (SELECT 1 FROM session_bindings b "
        "                       WHERE b.session_id=cs.id AND b.student_id=sr.student_id "
        "                         AND (b.unbound_at='' OR b.unbound_by='system')) ) )",
        "NOT EXISTS (SELECT 1 FROM session_makeup_links ml "
        "            WHERE ml.student_id=sr.student_id AND ml.original_session_id=cs.id)",
    ]
    params: list = list(ids)
    if exclude_session_id is not None:
        where.append("cs.id<>?")
        params.append(int(exclude_session_id))
    kw = str(keyword or "").strip()
    if kw:
        where.append("(cs.title LIKE ? OR cs.class_name LIKE ?)")
        params.extend([f"%{kw}%", f"%{kw}%"])

    where_sql = " AND ".join(where)
    base = (
        "FROM session_roster sr "
        "JOIN class_sessions cs ON cs.id = sr.session_id "
        f"WHERE {where_sql} "
        "GROUP BY cs.id "
        f"HAVING COUNT(DISTINCT sr.student_id) = {n}"
    )
    with get_db() as conn:
        total = len(conn.execute(f"SELECT cs.id {base}", tuple(params)).fetchall())
        rows = conn.execute(
            "SELECT cs.id AS session_id, cs.title, cs.class_name, cs.created_by, "
            "cs.started_at, cs.created_at, COUNT(DISTINCT sr.student_id) AS miss_count "
            f"{base} "
            "ORDER BY cs.started_at DESC, cs.created_at DESC LIMIT ? OFFSET ?",
            tuple(params + [safe_limit, safe_offset]),
        ).fetchall()
        return {"items": [dict(r) for r in rows], "total": total}


def list_student_attendance_history(
    *,
    student_id: str,
    created_by: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    status: Optional[str] = None,
    unmade_only: bool = False,
    limit: int = 200,
    offset: int = 0,
) -> dict:
    """以学生为中心的考勤历史：跨课堂列出该生 roster 行（含缺勤/请假），按 created_by 范围。

    与 list_bindings_by_student 的区别：本函数基于 session_roster，能列出该生
    **缺勤/请假等没有签到记录**的课。返回 {"items":[...], "summary":{...}, "total":int}。
    display_status 派生与 get_class_session_detail 一致。
    unmade_only=True 时只保留「未被补课覆盖的漏课」：缺勤/请假/迟到/早退，以及已结束课堂的未签到（与补课候选口径一致）。
    """
    stu = str(student_id or "").strip()
    if not stu:
        return {"items": [], "summary": {}, "total": 0}
    safe_limit = max(1, min(int(limit or 200), 500))
    safe_offset = max(0, int(offset or 0))

    session_where = ["1=1"]
    session_params: list = []
    if created_by is not None:
        session_where.append("cs.created_by=?")
        session_params.append(str(created_by))
    if start_date:
        session_where.append("cs.created_at>=?")
        session_params.append(str(start_date))
    if end_date:
        session_where.append("cs.created_at<=?")
        session_params.append(str(end_date))
    session_where_sql = " AND ".join(session_where)

    summary = {"present": 0, "absent": 0, "leave": 0, "late": 0, "early_leave": 0, "pending": 0, "makeup": 0}
    items: list[dict] = []
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM ("
            "  SELECT cs.id AS session_id, cs.title, cs.class_name, cs.created_by, "
            "         cs.started_at, cs.created_at, cs.status AS session_status, "
            "         LOWER(TRIM(COALESCE(sr.status,''))) AS manual, sr.note, sr.marked_by, sr.marked_at "
            "  FROM session_roster sr JOIN class_sessions cs ON cs.id=sr.session_id "
            f"  WHERE sr.student_id=? AND {session_where_sql} "
            "  UNION ALL "
            "  SELECT cs.id AS session_id, cs.title, cs.class_name, cs.created_by, "
            "         cs.started_at, cs.created_at, cs.status AS session_status, "
            "         '' AS manual, '' AS note, '' AS marked_by, '' AS marked_at "
            "  FROM session_bindings sb JOIN class_sessions cs ON cs.id=sb.session_id "
            f"  WHERE sb.student_id=? AND {session_where_sql} "
            "    AND NOT EXISTS (SELECT 1 FROM session_roster sr "
            "                    WHERE sr.session_id=sb.session_id AND sr.student_id=sb.student_id) "
            "  GROUP BY sb.session_id, sb.student_id"
            ") ORDER BY started_at DESC, created_at DESC",
            tuple([stu] + session_params + [stu] + session_params),
        ).fetchall()
        sess_ids = [int(r["session_id"]) for r in rows]
        checkin_set: set[int] = set()
        makeup_map: dict[int, int] = {}
        makeup_of_map: dict[int, list[dict]] = {}
        if sess_ids:
            ph = ",".join("?" * len(sess_ids))
            for b in conn.execute(
                f"SELECT DISTINCT session_id FROM session_bindings "
                f"WHERE student_id=? AND session_id IN ({ph}) "
                f"AND (unbound_at='' OR unbound_by='system')",
                [stu] + sess_ids,
            ).fetchall():
                checkin_set.add(int(b["session_id"]))
            for m in conn.execute(
                f"SELECT original_session_id, makeup_session_id FROM session_makeup_links "
                f"WHERE student_id=? AND original_session_id IN ({ph})",
                [stu] + sess_ids,
            ).fetchall():
                makeup_map[int(m["original_session_id"])] = int(m["makeup_session_id"])
            # 反向关联：补课课次 → 它补了哪些原课（带标题/日期，前端做定位/展示）
            for m in conn.execute(
                f"SELECT ml.makeup_session_id, ml.original_session_id, "
                f"       cs.title, cs.started_at, cs.created_at "
                f"FROM session_makeup_links ml JOIN class_sessions cs ON cs.id=ml.original_session_id "
                f"WHERE ml.student_id=? AND ml.makeup_session_id IN ({ph})",
                [stu] + sess_ids,
            ).fetchall():
                makeup_of_map.setdefault(int(m["makeup_session_id"]), []).append({
                    "session_id": int(m["original_session_id"]),
                    "title": str(m["title"] or ""),
                    "date": str(m["started_at"] or m["created_at"] or ""),
                })
        for r in rows:
            sess_id = int(r["session_id"])
            manual = str(r["manual"] or "")
            has_checkin = sess_id in checkin_set
            if manual == "makeup":
                disp = "makeup"
            elif manual in ("leave", "late", "early_leave", "absent", "present"):
                disp = manual
            elif has_checkin:
                disp = "present"
            else:
                disp = "pending"
            if disp in summary:
                summary[disp] += 1
            items.append({
                "session_id": sess_id, "title": str(r["title"] or ""),
                "class_name": str(r["class_name"] or ""), "created_by": str(r["created_by"] or ""),
                "date": str(r["started_at"] or r["created_at"] or ""),
                "session_status": str(r["session_status"] or ""),
                "display_status": disp, "note": str(r["note"] or ""),
                "marked_by": str(r["marked_by"] or ""), "marked_at": str(r["marked_at"] or ""),
                "made_up_by_session_id": makeup_map.get(sess_id),
                "makeup_of": makeup_of_map.get(sess_id, []),
            })

    if unmade_only:
        items = [
            it for it in items
            if it["made_up_by_session_id"] is None
            and (
                it["display_status"] in ("absent", "leave", "late", "early_leave")
                # 已结束课堂的未签到也算漏课；进行中的课学生还可能签到，不算
                or (it["display_status"] == "pending" and it["session_status"] == "closed")
            )
        ]
    if status:
        items = [it for it in items if it["display_status"] == str(status)]
    total = len(items)
    items = items[safe_offset: safe_offset + safe_limit]
    return {"items": items, "summary": summary, "total": total}


def attendance_overview(
    *,
    group_by: str = "class_name",
    created_by: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> dict:
    """班级/分组考勤聚合：每组出勤分布 + 常缺勤名单 + 补课完成率。

    group_by 目前支持 'class_name'（按课堂 class_name 分组）。created_by 范围同其它查询。
    chronic_absentees 为该范围内的全局常缺勤名单（不按班级再分组）。
    group_by 目前仅实现 'class_name'，其它取值按 class_name 处理。
    """
    where = ["1=1"]
    params: list = []
    if created_by is not None:
        where.append("cs.created_by=?")
        params.append(str(created_by))
    if start_date:
        where.append("cs.created_at>=?")
        params.append(str(start_date))
    if end_date:
        where.append("cs.created_at<=?")
        params.append(str(end_date))
    where_sql = " AND ".join(where)

    groups: dict[str, dict] = {}
    session_set: dict[str, set] = {}
    chronic: dict[str, dict] = {}
    with get_db() as conn:
        rows = conn.execute(
            "SELECT cs.id AS session_id, cs.class_name, sr.student_id, sr.student_name, "
            "       LOWER(TRIM(COALESCE(sr.status,''))) AS manual "
            "FROM session_roster sr JOIN class_sessions cs ON cs.id=sr.session_id "
            f"WHERE {where_sql} "
            "UNION ALL "
            "SELECT cs.id AS session_id, cs.class_name, sb.student_id, '' AS student_name, '' AS manual "
            "FROM session_bindings sb JOIN class_sessions cs ON cs.id=sb.session_id "
            f"WHERE {where_sql} "
            "  AND NOT EXISTS (SELECT 1 FROM session_roster sr "
            "                  WHERE sr.session_id=sb.session_id AND sr.student_id=sb.student_id) "
            "GROUP BY sb.session_id, sb.student_id",
            tuple(params + params),
        ).fetchall()
        # 批量预取活跃签到，避免逐行查询 (N+1)
        sess_ids = sorted({int(r["session_id"]) for r in rows})
        present_pairs: set = set()
        if sess_ids:
            ph = ",".join("?" * len(sess_ids))
            for b in conn.execute(
                f"SELECT session_id, student_id FROM session_bindings "
                f"WHERE session_id IN ({ph}) AND (unbound_at='' OR unbound_by='system')",
                sess_ids,
            ).fetchall():
                present_pairs.add((int(b["session_id"]), str(b["student_id"])))
        non_present_pairs: set[tuple[int, str]] = set()
        for r in rows:
            key = str(r["class_name"] or "(未命名)")
            g = groups.setdefault(key, {"key": key, "session_count": 0, "roster_total": 0,
                                        "present": 0, "absent": 0, "leave": 0, "late": 0,
                                        "early_leave": 0, "pending": 0, "makeup": 0})
            session_set.setdefault(key, set()).add(int(r["session_id"]))
            manual = str(r["manual"] or "")
            if manual == "makeup":
                disp = "makeup"
            elif manual in ("absent", "leave", "late", "early_leave", "present"):
                disp = manual
            else:
                disp = "present" if (int(r["session_id"]), str(r["student_id"])) in present_pairs else "pending"
            g["roster_total"] += 1
            g[disp] += 1
            if disp not in ("present", "makeup"):
                non_present_pairs.add((int(r["session_id"]), str(r["student_id"])))
                c = chronic.setdefault(str(r["student_id"]), {
                    "student_id": str(r["student_id"]), "student_name": str(r["student_name"] or ""),
                    "absent_count": 0, "non_present_count": 0})
                c["non_present_count"] += 1
                if disp == "absent":
                    c["absent_count"] += 1

        for key, g in groups.items():
            g["session_count"] = len(session_set.get(key, set()))
            g["attendance_rate"] = round((g["present"] + g["makeup"]) / g["roster_total"], 4) if g["roster_total"] else 0.0

        made_up_count = 0
        if non_present_pairs:
            session_ids = sorted({session_id for session_id, _ in non_present_pairs})
            ph = ",".join("?" * len(session_ids))
            makeup_rows = conn.execute(
                f"SELECT original_session_id, student_id FROM session_makeup_links "
                f"WHERE original_session_id IN ({ph})",
                session_ids,
            ).fetchall()
            made_up_count = sum(
                (int(row["original_session_id"]), str(row["student_id"])) in non_present_pairs
                for row in makeup_rows
            )

    chronic_list = sorted(chronic.values(), key=lambda x: x["non_present_count"], reverse=True)[:20]
    return {
        "groups": sorted(groups.values(), key=lambda x: x["key"]),
        "chronic_absentees": chronic_list,
        "makeup": {"missed_total": len(non_present_pairs), "made_up": made_up_count},
    }


_CS_STATUS_LABELS = {
    "present": "已到",
    "pending": "未签到",
    "absent": "缺勤",
    "leave": "请假",
    "late": "迟到",
    "early_leave": "早退",
    "makeup": "补课",
}


def export_class_session_csv(
    *,
    session_id: int,
    actor: str = "",
    ip: str = "",
    user_agent: str = "",
) -> tuple[str, str]:
    """导出完整考勤表 CSV。返回 (filename, csv_text)。

    复用 get_class_session_detail 已构建的 roster / extras / stats：
      - 顶部写一段考勤统计汇总（应到/实到/缺勤/请假/迟到/早退/临时签到）。
      - 明细每个名册学生一行，含最终考勤状态（含未签到/请假等），再追加不在
        名册的临时签到（extras）。
      - 老课堂无名册时回退为按 session_bindings 列出，保证旧数据可导出。
    文件前置 UTF-8 BOM 修复 Excel 中文乱码。
    """
    import csv
    import io

    detail = get_class_session_detail(int(session_id))
    if not detail:
        raise ValueError("session not found")
    session = detail.get("session", {})
    roster = detail.get("roster") or []
    extras = detail.get("extras") or []
    stats = detail.get("stats") or {}

    # 审计（单独事务，detail 已自行 commit 过 auto-close）
    with get_db() as conn:
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'export', 'teacher', ?, '{}', ?, ?, ?)""",
            (int(session_id), str(actor or ""), ip, user_agent, now_iso()),
        )
        conn.commit()

    buf = io.StringIO()
    writer = csv.writer(buf)

    # ── 统计汇总段 ──
    writer.writerow(["课堂ID", session.get("id", "")])
    writer.writerow(["课堂标题", session.get("title", "")])
    writer.writerow(["班级", session.get("class_name", "")])
    writer.writerow(["上课时间", session.get("started_at", "") or session.get("created_at", "")])
    writer.writerow(["下课时间", session.get("closed_at", "")])
    summary_row = [
        "应到", stats.get("roster_total", 0),
        "实到", stats.get("roster_present", 0),
        "缺勤", stats.get("roster_absent", 0),
        "请假", stats.get("roster_leave", 0),
        "迟到", stats.get("roster_late", 0),
        "早退", stats.get("roster_early_leave", 0),
        "未签到", stats.get("roster_pending", 0),
        "临时签到", stats.get("extras_count", 0),
    ]
    if str(session.get("checkout_status") or "none") != "none":
        summary_row.extend([
            "已签退", stats.get("checkout_done_count", 0),
            "未签退", stats.get("checkout_pending_count", 0),
        ])
    writer.writerow(summary_row)
    writer.writerow([])  # 空行分隔

    # ── 明细表头 ──
    writer.writerow([
        "课堂ID", "课堂标题", "班级", "学号", "姓名", "学生班级",
        "考勤状态", "备注", "设备ID", "签到时间", "签退时间", "签退方式", "解绑时间", "解绑人", "解绑原因",
    ])

    sid = session.get("id", "")
    title = session.get("title", "")
    class_name = session.get("class_name", "")
    checkout_used = str(session.get("checkout_status") or "none") != "none"
    _co_method_labels = {
        "button": "按钮签退",
        "password": "密码签退",
        "passcode": "口令签退",
        "gesture": "九宫格签退",
        "teacher_proxy": "教师代签退",
    }

    if roster:
        # 名册学生（含未签到）
        for r in roster:
            status = _CS_STATUS_LABELS.get(str(r.get("display_status", "")), r.get("display_status", ""))
            co_at = r.get("checked_out_at", "") or ""
            co_method = _co_method_labels.get(str(r.get("checkout_method", "") or ""), str(r.get("checkout_method", "") or ""))
            if not co_at and checkout_used and r.get("has_checkin"):
                co_method = "未签退"
            writer.writerow([
                sid, title, class_name,
                r.get("student_id", ""),
                r.get("student_name", ""),
                r.get("student_class", ""),
                status,
                r.get("note", ""),
                r.get("device_id", ""),
                r.get("bound_at", ""),
                co_at,
                co_method,
                r.get("unbound_at", ""),
                r.get("unbound_by", ""),
                r.get("unbound_reason", ""),
            ])
        # 不在名册的临时签到
        for b in extras:
            co_at = b.get("checked_out_at", "") or ""
            co_method = _co_method_labels.get(str(b.get("checkout_method", "") or ""), str(b.get("checkout_method", "") or ""))
            if not co_at and checkout_used:
                co_method = "未签退"
            writer.writerow([
                sid, title, class_name,
                b.get("student_id", ""),
                b.get("student_name", ""),
                b.get("student_class", ""),
                "临时签到",
                "",
                b.get("device_id", ""),
                b.get("bound_at", ""),
                co_at,
                co_method,
                b.get("unbound_at", "") or "",
                b.get("unbound_by", "") or "",
                b.get("unbound_reason", "") or "",
            ])
    else:
        # 老课堂无名册：回退为按全部签到记录列出
        for b in detail.get("bindings") or []:
            co_at = b.get("checked_out_at", "") or ""
            co_method = _co_method_labels.get(str(b.get("checkout_method", "") or ""), str(b.get("checkout_method", "") or ""))
            writer.writerow([
                sid, title, class_name,
                b.get("student_id", ""),
                b.get("student_name", ""),
                b.get("student_class", ""),
                "已签到",
                "",
                b.get("device_id", ""),
                b.get("bound_at", ""),
                co_at,
                co_method,
                b.get("unbound_at", "") or "",
                b.get("unbound_by", "") or "",
                b.get("unbound_reason", "") or "",
            ])

    title_part = _cs_safe_text(session.get("title", ""), limit=20).replace(" ", "_") or "session"
    filename = f"class_session_{sid}_{title_part}.csv"
    # 前置 UTF-8 BOM 修复 Excel 中文乱码
    return filename, "﻿" + buf.getvalue()


def delete_class_sessions(session_ids: list[int]) -> int:
    """删除课堂会话及其关联数据。不允许删除活跃会话。返回删除数量。"""
    if not session_ids:
        return 0
    safe_ids = []
    for sid in session_ids:
        try:
            v = int(sid)
            if v > 0:
                safe_ids.append(v)
        except Exception:
            continue
    if not safe_ids:
        return 0

    with get_db() as conn:
        # 检查是否有活跃会话
        placeholders = ",".join(["?"] * len(safe_ids))
        active = conn.execute(
            f"SELECT id FROM class_sessions WHERE id IN ({placeholders}) AND status='active'",
            safe_ids,
        ).fetchone()
        if active:
            raise ValueError("不能删除进行中的课堂，请先下课")

        # 删除关联数据
        conn.execute(f"DELETE FROM session_audit_events WHERE session_id IN ({placeholders})", safe_ids)
        conn.execute(f"DELETE FROM session_bindings WHERE session_id IN ({placeholders})", safe_ids)
        try:
            conn.execute(f"DELETE FROM session_roster WHERE session_id IN ({placeholders})", safe_ids)
        except Exception:
            pass
        cur = conn.execute(f"DELETE FROM class_sessions WHERE id IN ({placeholders})", safe_ids)
        conn.commit()
        return cur.rowcount or 0


_ROSTER_VALID_STATUS = {"", "auto", "present", "absent", "leave", "late", "early_leave", "makeup"}


def mark_session_attendance(
    *,
    session_id: int,
    student_id: str,
    status: str,
    note: Optional[str] = None,
    actor: str = "",
) -> dict:
    """教师标记某名册学生的考勤状态。status 须在 _ROSTER_VALID_STATUS 中。

    note=None（默认）保留原备注 —— 只切状态不再顺手清空老师写的备注；
    传字符串（含 ""）才覆盖写。
    """
    sid = int(session_id)
    stu = _cs_safe_text(student_id, limit=64)
    st = str(status or "").strip().lower()
    if sid <= 0:
        raise ValueError("session_id 无效")
    if not stu:
        raise ValueError("student_id 不能为空")
    if st not in _ROSTER_VALID_STATUS:
        raise ValueError(f"status 不合法: {st}")
    safe_actor = _cs_safe_text(actor, limit=64)
    now = now_iso()
    with get_db() as conn:
        existing = conn.execute(
            "SELECT 1 FROM session_roster WHERE session_id=? AND student_id=?",
            (sid, stu),
        ).fetchone()
        if not existing:
            raise ValueError("该学生不在本课堂名册中")
        audit_detail: dict = {"student_id": stu, "status": st}
        if note is None:
            conn.execute(
                "UPDATE session_roster SET status=?, marked_by=?, marked_at=? WHERE session_id=? AND student_id=?",
                (st, safe_actor, now, sid, stu),
            )
        else:
            safe_note = _cs_safe_text(note, limit=200)
            audit_detail["note"] = safe_note
            conn.execute(
                "UPDATE session_roster SET status=?, note=?, marked_by=?, marked_at=? WHERE session_id=? AND student_id=?",
                (st, safe_note, safe_actor, now, sid, stu),
            )
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'mark_attendance', 'teacher', ?, ?, '', '', ?)""",
            (sid, safe_actor, _cs_json_dumps(audit_detail), now),
        )
        conn.commit()
        return {"ok": True, "session_id": sid, "student_id": stu, "status": st}


def set_session_roster_note(
    *,
    session_id: int,
    student_id: str,
    note: str,
    actor: str = "",
) -> dict:
    """教师单独编辑某名册学生的备注（不动考勤状态）。写 note_edit 审计。"""
    sid = int(session_id)
    stu = _cs_safe_text(student_id, limit=64)
    if sid <= 0:
        raise ValueError("session_id 无效")
    if not stu:
        raise ValueError("student_id 不能为空")
    safe_note = _cs_safe_text(note, limit=200)
    safe_actor = _cs_safe_text(actor, limit=64)
    now = now_iso()
    with get_db() as conn:
        existing = conn.execute(
            "SELECT note FROM session_roster WHERE session_id=? AND student_id=?",
            (sid, stu),
        ).fetchone()
        if not existing:
            raise ValueError("该学生不在本课堂名册中")
        conn.execute(
            "UPDATE session_roster SET note=? WHERE session_id=? AND student_id=?",
            (safe_note, sid, stu),
        )
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'note_edit', 'teacher', ?, ?, '', '', ?)""",
            (sid, safe_actor, _cs_json_dumps({
                "student_id": stu,
                "note": safe_note,
                "old_note": str(existing["note"] or ""),
            }), now),
        )
        conn.commit()
        return {"ok": True, "session_id": sid, "student_id": stu, "note": safe_note}


def mark_makeup(
    *,
    session_id: int,
    student_id: str,
    original_session_ids: list[int],
    note: str = "",
    actor: str = "",
) -> dict:
    """把当前课该生标为 makeup，并对每节漏课 upsert 一条补课关联。

    - 该生必须已在当前课名册中（否则 ValueError，由路由先 add_to_roster）。
    - 每节漏课只被补一次：UNIQUE(student_id, original_session_id) 冲突 → 计入 skipped。
    - 写 makeup_mark 审计。返回 {"ok", "created":[...], "skipped":[...]}。
    """
    sid = int(session_id)
    stu = _cs_safe_text(student_id, limit=64)
    if sid <= 0 or not stu:
        raise ValueError("session_id / student_id 无效")
    originals = []
    for x in original_session_ids or []:
        try:
            v = int(x)
        except Exception:
            continue
        if v > 0 and v != sid and v not in originals:
            originals.append(v)
    safe_actor = _cs_safe_text(actor, limit=64)
    safe_note = _cs_safe_text(note, limit=200)
    now = now_iso()
    created: list[int] = []
    skipped: list[int] = []
    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        exists = conn.execute(
            "SELECT 1 FROM session_roster WHERE session_id=? AND student_id=?", (sid, stu)
        ).fetchone()
        if not exists:
            raise ValueError("该学生不在本课堂名册中")
        for orig in originals:
            try:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO session_makeup_links"
                    "(student_id, makeup_session_id, original_session_id, created_by, note, created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (stu, sid, orig, safe_actor, safe_note, now),
                )
                if (cur.rowcount or 0) > 0:
                    created.append(orig)
                else:
                    skipped.append(orig)
            except Exception:
                skipped.append(orig)
        conn.execute(
            "UPDATE session_roster SET status='makeup', note=?, marked_by=?, marked_at=? "
            "WHERE session_id=? AND student_id=?",
            (safe_note, safe_actor, now, sid, stu),
        )
        conn.execute(
            "INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at) "
            "VALUES(?, 'makeup_mark', 'teacher', ?, ?, '', '', ?)",
            (sid, safe_actor, _cs_json_dumps({"student_id": stu, "created": created, "skipped": skipped}), now),
        )
        _capture_checkin(conn,session_id=sid,student_id=stu,device_id="",source="makeup")
        conn.commit()
    return {"ok": True, "created": created, "skipped": skipped}


def unmark_makeup(*, session_id: int, student_id: str, actor: str = "") -> dict:
    """删除该生在本课的全部补课关联，并把当前课状态/备注回退为空（auto）。该生须在名册中。"""
    sid = int(session_id)
    stu = _cs_safe_text(student_id, limit=64)
    if sid <= 0 or not stu:
        raise ValueError("session_id / student_id 无效")
    safe_actor = _cs_safe_text(actor, limit=64)
    now = now_iso()
    with get_db() as conn:
        exists = conn.execute(
            "SELECT 1 FROM session_roster WHERE session_id=? AND student_id=?", (sid, stu)
        ).fetchone()
        if not exists:
            raise ValueError("该学生不在本课堂名册中")
        conn.execute(
            "DELETE FROM session_makeup_links WHERE makeup_session_id=? AND student_id=?",
            (sid, stu),
        )
        conn.execute(
            "UPDATE session_roster SET status='', note='', marked_by=?, marked_at=? "
            "WHERE session_id=? AND student_id=?",
            (safe_actor, now, sid, stu),
        )
        conn.execute(
            "INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at) "
            "VALUES(?, 'makeup_unmark', 'teacher', ?, ?, '', '', ?)",
            (sid, safe_actor, _cs_json_dumps({"student_id": stu}), now),
        )
        conn.commit()
    return {"ok": True}


def unmark_makeup_link(*, original_session_id: int, student_id: str, actor: str = "") -> dict:
    """从原课(漏课)一侧取消该生的补课关联。

    - 删 `session_makeup_links` 中 (student, *, original) 的单条链接（受 UNIQUE(student, original) 约束，至多一条）。
    - 若对应补课课次(makeup_session)不再有该生的任何补课关联，则把那节课该生
      `session_roster.status` 从 'makeup' 回退为 ''（清 note/marked_by/marked_at）；
      仍有其它原课链接则保持 'makeup'。
    - 在**原课**写一条 makeup_unmark_origin 审计。幂等：无链接 → {"ok":True,"removed":False}。
    """
    osid = int(original_session_id)
    stu = _cs_safe_text(student_id, limit=64)
    if osid <= 0 or not stu:
        raise ValueError("original_session_id / student_id 无效")
    safe_actor = _cs_safe_text(actor, limit=64)
    now = now_iso()
    with get_db() as conn:
        link = conn.execute(
            "SELECT makeup_session_id FROM session_makeup_links "
            "WHERE original_session_id=? AND student_id=?",
            (osid, stu),
        ).fetchone()
        if not link:
            return {"ok": True, "removed": False}
        makeup_sid = int(link["makeup_session_id"])
        conn.execute(
            "DELETE FROM session_makeup_links WHERE original_session_id=? AND student_id=?",
            (osid, stu),
        )
        remaining = conn.execute(
            "SELECT COUNT(*) AS c FROM session_makeup_links "
            "WHERE makeup_session_id=? AND student_id=?",
            (makeup_sid, stu),
        ).fetchone()
        if not remaining or int(remaining["c"]) == 0:
            # 仅当当前确实是 makeup 状态才回退，避免覆盖其它手动状态
            conn.execute(
                "UPDATE session_roster SET status='', note='', marked_by=?, marked_at=? "
                "WHERE session_id=? AND student_id=? AND status='makeup'",
                (safe_actor, now, makeup_sid, stu),
            )
        conn.execute(
            "INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at) "
            "VALUES(?, 'makeup_unmark_origin', 'teacher', ?, ?, '', '', ?)",
            (osid, safe_actor, _cs_json_dumps({"student_id": stu, "makeup_session_id": makeup_sid}), now),
        )
        conn.commit()
    return {"ok": True, "removed": True, "makeup_session_id": makeup_sid}


def add_students_to_session_roster(
    *,
    session_id: int,
    student_ids: list[str],
    actor: str = "",
) -> int:
    """把指定学生加入名册（用于把临时签到学生纳入正式名册）。返回新增行数。"""
    sid = int(session_id)
    if sid <= 0:
        raise ValueError("session_id 无效")
    ids: list[str] = []
    for raw in student_ids or []:
        v = _cs_safe_text(str(raw), limit=64)
        if v:
            ids.append(v)
    if not ids:
        return 0
    safe_actor = _cs_safe_text(actor, limit=64)
    now = now_iso()
    inserted = 0
    with get_db() as conn:
        for stu in ids:
            s = conn.execute(
                "SELECT student_id, name, class_name FROM students WHERE student_id=?",
                (stu,),
            ).fetchone()
            if not s:
                continue
            try:
                cur = conn.execute(
                    """INSERT OR IGNORE INTO session_roster
                       (session_id, student_id, student_name, student_class, status, note, marked_by, marked_at, created_at)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (sid, str(s["student_id"]), str(s["name"] or ""), str(s["class_name"] or ""), "", "", safe_actor, now, now),
                )
                inserted += cur.rowcount or 0
            except Exception:
                continue
        if inserted:
            conn.execute(
                """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
                   VALUES(?, 'roster_add', 'teacher', ?, ?, '', '', ?)""",
                (sid, safe_actor, _cs_json_dumps({"student_ids": ids, "inserted": inserted}), now),
            )
        conn.commit()
    return inserted


def assign_seat_binding(
    *,
    session_id: int,
    student_id: str,
    device_id: str,
    actor: str = "",
    ip: str = "",
    user_agent: str = "",
) -> dict:
    """座位补签：把名册内学生（含临时学员）绑定到指定设备，写签到记录。

    与 teacher_assign_checkin（只作用于指定活跃课堂、要求学生在学生库、触发积分/
    聊天等副作用）不同，本函数是**纯记录修正**：进行中/已结束课堂都可用，不触发
    任何业务钩子。规则：
    - 学生必须已在本课名册（先走「添加学员」入册）。
    - 学生/设备在本课已有有效签到（活跃或系统解绑）→ ValueError。
    - 教师手动解绑的旧行会被清掉（UNIQUE 约束要求）；系统解绑行绝不删除
      （那是出勤记录）。
    - 课堂已结束 → 绑定行直接落为 system 解绑（unbound_reason='补签'），
      出勤口径照常计入且不显示「绑定中」。
    返回 {"ok", "student_id", "student_name", "device_id", "session_active"}。
    """
    sid = int(session_id)
    stu = _cs_safe_text(student_id, limit=64)
    did = _cs_safe_text(device_id, limit=64)
    if sid <= 0 or not stu:
        raise ValueError("session_id / student_id 无效")
    if not did:
        raise ValueError("请选择设备")
    safe_actor = _cs_safe_text(actor, limit=64)
    now = now_iso()
    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        session_row = conn.execute("SELECT * FROM class_sessions WHERE id=?", (sid,)).fetchone()
        if not session_row:
            raise ValueError("课堂不存在")
        session = _cs_auto_close_if_expired(conn, dict(session_row))
        active = str(session.get("status") or "") == "active"

        roster = conn.execute(
            "SELECT student_name, student_class FROM session_roster WHERE session_id=? AND student_id=?",
            (sid, stu),
        ).fetchone()
        if not roster:
            raise ValueError("该学生不在本课堂名册中，请先添加学员")
        student_name = str(roster["student_name"] or "")
        student_class = str(roster["student_class"] or "")

        # 有效签到（活跃 or 系统解绑 = 出勤记录）查重：学生与设备双向
        stu_bound = conn.execute(
            "SELECT device_id FROM session_bindings WHERE session_id=? AND student_id=? "
            "AND (unbound_at='' OR unbound_by='system') LIMIT 1",
            (sid, stu),
        ).fetchone()
        if stu_bound:
            raise ValueError(f"该学生在本课已有签到记录（设备 {stu_bound['device_id']}）")
        dev_bound = conn.execute(
            "SELECT student_name, student_id FROM session_bindings WHERE session_id=? AND device_id=? "
            "AND (unbound_at='' OR unbound_by='system') LIMIT 1",
            (sid, did),
        ).fetchone()
        if dev_bound:
            other = str(dev_bound["student_name"] or dev_bound["student_id"])
            raise ValueError(f"该设备在本课已有 {other} 的签到记录")

        # 清掉教师手动解绑的残留行（UNIQUE 约束要求）。上面的查重保证了此处
        # 删到的只会是 unbound_by!='system' 的非出勤行。
        conn.execute(
            "DELETE FROM session_bindings WHERE session_id=? AND student_id=? AND unbound_at!=''",
            (sid, stu),
        )
        conn.execute(
            "DELETE FROM session_bindings WHERE session_id=? AND device_id=? AND unbound_at!=''",
            (sid, did),
        )

        try:
            conn.execute(
                """INSERT INTO session_bindings(session_id, student_id, student_name, student_class, device_id, bound_at, unbound_at, unbound_by, unbound_reason, ip, user_agent)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (sid, stu, student_name, student_class, did, now,
                 "" if active else now,
                 "" if active else "system",
                 "" if active else "补签",
                 ip, user_agent),
            )
        except sqlite3.IntegrityError:
            conn.rollback()
            raise ValueError("签到冲突，请重试")

        if active:
            _set_binding_revision(conn,session_id=sid,student_id=stu,device_id=did)
        _capture_checkin(conn,session_id=sid,student_id=stu,device_id=did,source="teacher_proxy" if active else "makeup")
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'assign_seat', 'teacher', ?, ?, ?, ?, ?)""",
            (sid, safe_actor, _cs_json_dumps({
                "student_id": stu, "student_name": student_name,
                "device_id": did, "session_active": active,
            }), ip, user_agent, now),
        )
        identity = _device_classroom_identity(conn,device_id=did,session_id=sid)
        conn.commit()
        return {
            **identity, "ok": True, "student_id": stu, "student_name": student_name,
            "device_id": did, "session_active": active,
        }


def add_temp_student_to_session_roster(
    *,
    session_id: int,
    name: str,
    note: str = "",
    status: str = "present",
    actor: str = "",
) -> dict:
    """添加临时占位学员：只进本课堂名册（is_temp=1），**不写 students 学生库**。

    特殊情况用：外班/校外学生临时来上课，需要出勤记录，但不能污染任何班级的
    学生名单。伪学号 ``tmp_xxxxxxxx`` 服务端生成，保证不与学生库和本课名册撞号。
    status 默认 'present'（补签出勤），也可传 ''（仅入册待标记）或请假/迟到等。
    返回 {"ok", "student_id", "student_name", "status"}。
    """
    sid = int(session_id)
    if sid <= 0:
        raise ValueError("session_id 无效")
    safe_name = _cs_safe_text(name, limit=50)
    if not safe_name:
        raise ValueError("姓名不能为空")
    st = str(status or "").strip().lower()
    if st == "auto":
        st = ""
    if st not in _ROSTER_VALID_STATUS or st == "makeup":
        raise ValueError(f"status 不合法: {st}")
    safe_note = _cs_safe_text(note, limit=200)
    safe_actor = _cs_safe_text(actor, limit=64)
    now = now_iso()
    with get_db() as conn:
        exists = conn.execute("SELECT 1 FROM class_sessions WHERE id=?", (sid,)).fetchone()
        if not exists:
            raise ValueError("课堂不存在")
        # 生成不撞号的伪学号（学生库 + 本课名册都查重；token_hex 冲突概率可忽略，兜底重试）
        temp_id = ""
        for _ in range(10):
            cand = f"tmp_{secrets.token_hex(4)}"
            hit = conn.execute(
                "SELECT 1 FROM students WHERE student_id=? "
                "UNION ALL SELECT 1 FROM session_roster WHERE session_id=? AND student_id=?",
                (cand, sid, cand),
            ).fetchone()
            if not hit:
                temp_id = cand
                break
        if not temp_id:
            raise ValueError("生成临时学号失败，请重试")
        conn.execute(
            """INSERT INTO session_roster
               (session_id, student_id, student_name, student_class, status, note, marked_by, marked_at, created_at, is_temp)
               VALUES(?,?,?,?,?,?,?,?,?,1)""",
            (sid, temp_id, safe_name, "临时", st, safe_note,
             safe_actor if st else "", now if st else "", now),
        )
        conn.execute(
            """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
               VALUES(?, 'roster_add_temp', 'teacher', ?, ?, '', '', ?)""",
            (sid, safe_actor, _cs_json_dumps({
                "student_id": temp_id, "student_name": safe_name,
                "status": st, "note": safe_note,
            }), now),
        )
        conn.commit()
    return {"ok": True, "student_id": temp_id, "student_name": safe_name, "status": st}


def remove_student_from_session_roster(
    *,
    session_id: int,
    student_id: str,
    actor: str = "",
) -> bool:
    """从名册中移除某学生（例如误加入）。返回是否删除到。"""
    sid = int(session_id)
    stu = _cs_safe_text(student_id, limit=64)
    if sid <= 0 or not stu:
        return False
    safe_actor = _cs_safe_text(actor, limit=64)
    now = now_iso()
    with get_db() as conn:
        cur = conn.execute(
            "DELETE FROM session_roster WHERE session_id=? AND student_id=?",
            (sid, stu),
        )
        found = (cur.rowcount or 0) > 0
        if found:
            conn.execute(
                """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
                   VALUES(?, 'roster_remove', 'teacher', ?, ?, '', '', ?)""",
                (sid, safe_actor, _cs_json_dumps({"student_id": stu}), now),
            )
        conn.commit()
        return found


def remove_session_member(
    *,
    session_id: int,
    student_id: str,
    actor: str = "",
    reason: str = "",
    ip: str = "",
    user_agent: str = "",
) -> dict:
    """硬移除某学生在本课堂的签到记录 + 名册行（修正误签数据）。

    删除 session_bindings 行（若有）与 session_roster 行（若有）；仅当确有删除时写一条
    'member_remove' 审计事件（detail 记 student_id / removed_binding / removed_roster / reason）。
    幂等：学生本就不在本课堂 → 两个计数均为 0、不写审计。active / closed 课堂均可调用。
    返回 {"ok": True, "removed_binding": int, "removed_roster": int, "student_id": str,
    "active_device_id": str}（active_device_id 非空 = 移除时该生仍绑定在该设备）。
    """
    sid = int(session_id)
    stu = _cs_safe_text(student_id, limit=64)
    if not stu:
        raise ValueError("student_id is required")
    safe_actor = _cs_safe_text(actor, limit=64)
    safe_reason = _cs_safe_text(reason, limit=200)
    now = now_iso()
    with get_db() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        # 删除前记下"仍在绑定中"的设备（unbound_at=''）——路由据此通知该设备
        # 执行登出清退（还原壁纸/指针、关商城/聊天/网盘）。已结束课堂不会有活跃绑定。
        active_row = conn.execute(
            "SELECT device_id FROM session_bindings WHERE session_id=? AND student_id=? AND unbound_at='' LIMIT 1",
            (sid, stu),
        ).fetchone()
        active_device_id = str(active_row["device_id"] or "") if active_row else ""
        if active_device_id:
            _advance_binding_revision(conn,active_device_id)
        cur_b = conn.execute(
            "DELETE FROM session_bindings WHERE session_id=? AND student_id=?",
            (sid, stu),
        )
        removed_binding = int(cur_b.rowcount or 0)
        cur_r = conn.execute(
            "DELETE FROM session_roster WHERE session_id=? AND student_id=?",
            (sid, stu),
        )
        removed_roster = int(cur_r.rowcount or 0)
        if removed_binding or removed_roster:
            conn.execute(
                """INSERT INTO session_audit_events(session_id, event_type, actor_type, actor_id, detail_json, ip, user_agent, created_at)
                   VALUES(?, 'member_remove', 'teacher', ?, ?, ?, ?, ?)""",
                (
                    sid,
                    safe_actor,
                    _cs_json_dumps({
                        "student_id": stu,
                        "removed_binding": bool(removed_binding),
                        "removed_roster": bool(removed_roster),
                        "reason": safe_reason,
                    }),
                    ip,
                    user_agent,
                    now,
                ),
            )
        conn.commit()
    return {
        "ok": True,
        "removed_binding": removed_binding,
        "removed_roster": removed_roster,
        "student_id": stu,
        # 非空 = 移除时该生仍绑定在此设备上，路由需通知该设备登出清退
        "active_device_id": active_device_id,
    }


def list_active_class_sessions() -> list[dict]:
    """返回当前所有仍活跃的课堂会话（已惰性关闭过期者）。用于按设备判冲突。"""
    out: list[dict] = []
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM class_sessions WHERE status='active'").fetchall()
        for r in rows:
            updated = _cs_auto_close_if_expired(conn, dict(r))
            if updated.get("status") == "active":
                out.append(updated)
        conn.commit()
    return out


def enqueue_pending_command(
    *,
    device_id: str,
    module: str,
    action: str,
    message: dict,
    ttl_sec: int = 300,
) -> int | None:
    """
    将命令入队。ttl_sec 为命令有效期（默认 5 分钟）。
    返回 pending command ID，失败返回 None。
    """
    did = str(device_id or "").strip()
    if not did:
        return None
    now = now_iso()
    from datetime import timedelta
    expires_at = (datetime.now() + timedelta(seconds=max(10, int(ttl_sec)))).isoformat(timespec="seconds")
    msg_json = json.dumps(message, ensure_ascii=False)

    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO pending_device_commands(device_id, module, action, message_json, created_at, expires_at, delivered_at, status)
               VALUES(?,?,?,?,?,?,?,?)""",
            (did, str(module or ""), str(action or ""), msg_json, now, expires_at, "", "pending"),
        )
        conn.commit()
        return cur.lastrowid


def enqueue_pending_commands_batch(
    *,
    device_ids: list[str],
    module: str,
    action: str,
    message: dict,
    ttl_sec: int = 300,
) -> int:
    """批量入队相同命令到多个设备。返回入队数量。"""
    if not device_ids:
        return 0
    now = now_iso()
    from datetime import timedelta
    expires_at = (datetime.now() + timedelta(seconds=max(10, int(ttl_sec)))).isoformat(timespec="seconds")
    msg_json = json.dumps(message, ensure_ascii=False)

    rows = []
    seen = set()
    for did in device_ids:
        v = str(did or "").strip()
        if v and v not in seen:
            seen.add(v)
            rows.append((v, str(module or ""), str(action or ""), msg_json, now, expires_at, "", "pending"))

    if not rows:
        return 0
    with get_db() as conn:
        conn.executemany(
            """INSERT INTO pending_device_commands(device_id, module, action, message_json, created_at, expires_at, delivered_at, status)
               VALUES(?,?,?,?,?,?,?,?)""",
            rows,
        )
        conn.commit()
        return len(rows)


def get_pending_commands(device_id: str) -> list[dict]:
    """获取某设备所有待执行且未过期的命令（按创建时间排序）。"""
    did = str(device_id or "").strip()
    if not did:
        return []
    now = now_iso()
    with get_db() as conn:
        # 先清理过期的
        conn.execute(
            "UPDATE pending_device_commands SET status='expired' WHERE status='pending' AND expires_at<>'' AND expires_at<?",
            (now,),
        )
        conn.commit()
        rows = conn.execute(
            "SELECT * FROM pending_device_commands WHERE device_id=? AND status='pending' ORDER BY id ASC",
            (did,),
        ).fetchall()
        return [dict(r) for r in rows]


def mark_pending_command_delivered(command_id: int) -> None:
    """标记命令已送达。"""
    now = now_iso()
    with get_db() as conn:
        conn.execute(
            "UPDATE pending_device_commands SET status='delivered', delivered_at=? WHERE id=?",
            (now, int(command_id)),
        )
        conn.commit()


def cleanup_expired_pending_commands() -> int:
    """清理过期和已送达的旧记录（保留最近 24 小时）。"""
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(hours=24)).isoformat(timespec="seconds")
    with get_db() as conn:
        cur = conn.execute(
            "DELETE FROM pending_device_commands WHERE (status IN ('delivered','expired') AND created_at<?) OR (status='pending' AND expires_at<>'' AND expires_at<?)",
            (cutoff, now_iso()),
        )
        conn.commit()
        return cur.rowcount or 0


def cancel_pending_commands(device_ids: list, module: str, action: str) -> int:
    """取消指定设备的待执行命令（状态设为 expired）。用于解锁时清除队列中残留的锁屏命令等。"""
    if not device_ids or not module or not action:
        return 0
    with get_db() as conn:
        placeholders = ",".join(["?"] * len(device_ids))
        cur = conn.execute(
            f"UPDATE pending_device_commands SET status='expired' WHERE status='pending' AND module=? AND action=? AND device_id IN ({placeholders})",
            [module, action] + list(device_ids),
        )
        conn.commit()
        return cur.rowcount or 0


def get_device_command_history(device_id: str, status: str = "") -> list[dict]:
    """获取某设备的命令历史（可按 status 筛选）。按 id 倒序返回最近 200 条。"""
    did = str(device_id or "").strip()
    if not did:
        return []
    with get_db() as conn:
        if status:
            rows = conn.execute(
                "SELECT id, device_id, module, action, status, created_at, expires_at, delivered_at"
                " FROM pending_device_commands WHERE device_id=? AND status=? ORDER BY id DESC LIMIT 200",
                (did, status),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, device_id, module, action, status, created_at, expires_at, delivered_at"
                " FROM pending_device_commands WHERE device_id=? ORDER BY id DESC LIMIT 200",
                (did,),
            ).fetchall()
        return [dict(r) for r in rows]


def cancel_pending_commands_by_ids(command_ids: list[int]) -> int:
    """按 ID 列表取消待执行命令（状态设为 expired）。仅影响 status='pending' 的记录。"""
    if not command_ids:
        return 0
    with get_db() as conn:
        placeholders = ",".join(["?"] * len(command_ids))
        cur = conn.execute(
            f"UPDATE pending_device_commands SET status='expired' WHERE status='pending' AND id IN ({placeholders})",
            [int(x) for x in command_ids],
        )
        conn.commit()
        return cur.rowcount or 0


def get_device_lock_state(device_id: str) -> str:
    """获取设备锁屏状态。返回 'locked' 或 ''。"""
    if not device_id:
        return ""
    with get_db() as conn:
        row = conn.execute("SELECT lock_state FROM devices WHERE id=?", (device_id,)).fetchone()
        return str(row["lock_state"] or "") if row else ""


def get_device_lock_options(device_id: str) -> dict:
    """获取设备锁屏自定义选项（JSON）。"""
    import json as _json
    if not device_id:
        return {}
    with get_db() as conn:
        row = conn.execute("SELECT lock_options FROM devices WHERE id=?", (device_id,)).fetchone()
        if not row or not row["lock_options"]:
            return {}
        try:
            return _json.loads(row["lock_options"])
        except Exception:
            return {}


def batch_set_device_lock_state(device_ids: list, lock_state: str, *, lock_options: dict | None = None) -> int:
    """批量设置设备锁屏状态。"""
    import json as _json
    if not device_ids:
        return 0
    opts_json = _json.dumps(lock_options, ensure_ascii=False) if lock_options else ""
    with get_db() as conn:
        placeholders = ",".join(["?"] * len(device_ids))
        cur = conn.execute(
            f"UPDATE devices SET lock_state=?, lock_options=? WHERE id IN ({placeholders})",
            [lock_state, opts_json] + list(device_ids),
        )
        conn.commit()
        return cur.rowcount or 0


def get_all_device_lock_states() -> dict:
    """一次性读取所有设备的锁屏状态，避免 N+1。返回 {device_id: 'locked' or ''}。"""
    with get_db() as conn:
        rows = conn.execute("SELECT id, lock_state FROM devices").fetchall()
        return {str(r["id"]): str(r["lock_state"] or "") for r in rows}


def get_device_volume_lock(device_id: str) -> dict:
    """获取设备音量锁定状态。返回 dict 或空 dict。"""
    import json as _json
    with get_db() as conn:
        row = conn.execute("SELECT volume_lock_json FROM devices WHERE id=?", (device_id,)).fetchone()
        if not row or not row["volume_lock_json"]:
            return {}
        try:
            return _json.loads(row["volume_lock_json"])
        except Exception:
            return {}


def set_device_volume_lock(device_id: str, lock_data: dict) -> bool:
    """设置设备音量锁定状态。lock_data 为空 dict 或含 action/volume/mute 的 dict。"""
    import json as _json
    val = _json.dumps(lock_data, ensure_ascii=False) if lock_data else ""
    with get_db() as conn:
        conn.execute("UPDATE devices SET volume_lock_json=? WHERE id=?", (val, device_id))
        conn.commit()
        return True


def get_device_input_lock(device_id: str) -> dict:
    """获取设备键鼠锁定状态。"""
    import json as _json
    with get_db() as conn:
        row = conn.execute("SELECT input_lock_json FROM devices WHERE id=?", (device_id,)).fetchone()
        if not row or not row["input_lock_json"]:
            return {}
        try:
            return _json.loads(row["input_lock_json"])
        except Exception:
            return {}


def batch_set_device_input_lock(device_ids: list, lock_data: dict) -> int:
    """批量设置设备键鼠锁定状态。"""
    import json as _json
    if not device_ids:
        return 0
    val = _json.dumps(lock_data, ensure_ascii=False) if lock_data else ""
    with get_db() as conn:
        placeholders = ",".join(["?"] * len(device_ids))
        cur = conn.execute(
            f"UPDATE devices SET input_lock_json=? WHERE id IN ({placeholders})",
            [val] + list(device_ids),
        )
        conn.commit()
        return cur.rowcount or 0


def get_all_device_input_locks() -> dict:
    """一次性读取所有设备的键鼠锁定状态，避免 N+1。返回 {device_id: bool}。"""
    with get_db() as conn:
        rows = conn.execute("SELECT id, input_lock_json FROM devices").fetchall()
        return {str(r["id"]): bool(r["input_lock_json"]) for r in rows}


def get_device_desktop_lock(device_id: str) -> bool:
    """获取设备"锁定到桌面"状态。"""
    with get_db() as conn:
        row = conn.execute("SELECT desktop_lock FROM devices WHERE id=?", (device_id,)).fetchone()
        return bool(row and row["desktop_lock"])


def batch_set_device_desktop_lock(device_ids: list, locked: bool) -> int:
    """批量设置设备"锁定到桌面"状态。"""
    if not device_ids:
        return 0
    val = 1 if locked else 0
    with get_db() as conn:
        placeholders = ",".join(["?"] * len(device_ids))
        cur = conn.execute(
            f"UPDATE devices SET desktop_lock=? WHERE id IN ({placeholders})",
            [val] + list(device_ids),
        )
        conn.commit()
        return cur.rowcount or 0


def get_all_device_desktop_locks() -> dict:
    """一次性读取所有设备的"锁定到桌面"状态，避免 N+1。返回 {device_id: bool}。"""
    with get_db() as conn:
        rows = conn.execute("SELECT id, desktop_lock FROM devices").fetchall()
        return {str(r["id"]): bool(r["desktop_lock"]) for r in rows}


def get_device_hotkey_block(device_id: str) -> bool:
    """获取设备"屏蔽系统热键"状态。"""
    with get_db() as conn:
        row = conn.execute("SELECT hotkey_block FROM devices WHERE id=?", (device_id,)).fetchone()
        return bool(row and row["hotkey_block"])


def batch_set_device_hotkey_block(device_ids: list, blocked: bool) -> int:
    """批量设置设备"屏蔽系统热键"状态。"""
    if not device_ids:
        return 0
    val = 1 if blocked else 0
    with get_db() as conn:
        placeholders = ",".join(["?"] * len(device_ids))
        cur = conn.execute(
            f"UPDATE devices SET hotkey_block=? WHERE id IN ({placeholders})",
            [val] + list(device_ids),
        )
        conn.commit()
        return cur.rowcount or 0


def get_all_device_hotkey_blocks() -> dict:
    """一次性读取所有设备的"屏蔽系统热键"状态，避免 N+1。返回 {device_id: bool}。"""
    with get_db() as conn:
        rows = conn.execute("SELECT id, hotkey_block FROM devices").fetchall()
        return {str(r["id"]): bool(r["hotkey_block"]) for r in rows}


def get_device_process_protection(device_id: str) -> dict:
    """获取设备进程保护配置。"""
    import json as _json
    with get_db() as conn:
        row = conn.execute("SELECT process_protection_json FROM devices WHERE id=?", (device_id,)).fetchone()
        if not row or not row["process_protection_json"]:
            return {}
        try:
            return _json.loads(row["process_protection_json"])
        except Exception:
            return {}


def batch_set_device_process_protection(device_ids: list, data: dict) -> int:
    """批量设置设备进程保护配置。"""
    import json as _json
    if not device_ids:
        return 0
    val = _json.dumps(data, ensure_ascii=False) if data else ""
    with get_db() as conn:
        placeholders = ",".join(["?"] * len(device_ids))
        cur = conn.execute(
            f"UPDATE devices SET process_protection_json=? WHERE id IN ({placeholders})",
            [val] + list(device_ids),
        )
        conn.commit()
        return cur.rowcount or 0


def create_file_dispatch_device_statuses(dispatch_id: int, device_statuses: list) -> int:
    """批量插入文件下发按设备状态记录。device_statuses: [{"device_id", "status", "error_message"}]"""
    if not device_statuses:
        return 0
    now = now_iso()
    with get_db() as conn:
        conn.executemany(
            "INSERT INTO file_dispatch_device_status (dispatch_id, device_id, status, error_message, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            [
                (dispatch_id, d["device_id"], d.get("status", "pending"), d.get("error_message", ""), now, now)
                for d in device_statuses
            ],
        )
        conn.commit()
        return len(device_statuses)


def update_dispatch_device_status_by_file(file_id: str, device_id: str, status: str, error_message: str = "") -> bool:
    """通过 file_id + device_id 更新设备下发状态（用于客户端异步下载完成回调）。
    已经是 cancelled 的行不会被回调覆盖——取消后客户端可能仍会上报 download_result，
    但 UI 与审计应保留"已取消"而非显示为"失败"。
    """
    fid = str(file_id or "").strip()
    did = str(device_id or "").strip()
    if not fid or not did:
        return False
    now = now_iso()
    with get_db() as conn:
        # 找到该 file_id 最新的 dispatch_id
        row = conn.execute(
            "SELECT id FROM file_dispatch_history WHERE file_id=? ORDER BY id DESC LIMIT 1",
            (fid,),
        ).fetchone()
        if not row:
            return False
        dispatch_id = row[0]
        conn.execute(
            "UPDATE file_dispatch_device_status SET status=?, error_message=?, updated_at=? "
            "WHERE dispatch_id=? AND device_id=? AND status<>'cancelled'",
            (status, error_message, now, dispatch_id, did),
        )
        # 同一文件重复下发共用 file_id 会产生多条历史批次,回调只命中最新批次;
        # 旧批次同设备可能残留 pending/downloading/queued 行,永远无人结算,导致
        # list_active_file_dispatches 一直返回该任务(抽屉"移除后刷新又回来")。
        # 把旧批次该设备的未结算行按本次结果一并结算。
        state_placeholders = ",".join(["?"] * len(_DISPATCH_UNSETTLED_STATES))
        conn.execute(
            f"""UPDATE file_dispatch_device_status
                SET status=?, error_message=?, updated_at=?
                WHERE device_id=? AND status IN ({state_placeholders})
                  AND dispatch_id IN (SELECT id FROM file_dispatch_history WHERE file_id=?)""",
            (status, error_message, now, did, *_DISPATCH_UNSETTLED_STATES, fid),
        )
        conn.commit()
        return True


def get_file_dispatch_device_statuses_by_file(file_id: str) -> list:
    """通过 file_id 查询最近一次下发的所有设备状态。"""
    fid = str(file_id or "").strip()
    if not fid:
        return []
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM file_dispatch_history WHERE file_id=? ORDER BY id DESC LIMIT 1",
            (fid,),
        ).fetchone()
        if not row:
            return []
        rows = conn.execute(
            "SELECT * FROM file_dispatch_device_status WHERE dispatch_id=? ORDER BY id",
            (row[0],),
        ).fetchall()
        return [dict(r) for r in rows]


def get_latest_dispatch_id_by_file(file_id: str) -> int:
    """查询某 file_id 最近一次下发记录的 dispatch_id。不存在返回 0。"""
    fid = str(file_id or "").strip()
    if not fid:
        return 0
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM file_dispatch_history WHERE file_id=? ORDER BY id DESC LIMIT 1",
            (fid,),
        ).fetchone()
        return int(row[0]) if row else 0


_DISPATCH_UNSETTLED_STATES = ("pending", "downloading", "queued", "paused")


def list_active_file_dispatches() -> list:
    """列出仍有设备未完成（pending/downloading/queued/paused）的下发任务。
    抽屉刷新后用这个接口重建任务列表。
    """
    with get_db() as conn:
        placeholders = ",".join(["?"] * len(_DISPATCH_UNSETTLED_STATES))
        rows = conn.execute(
            f"""SELECT h.*
                FROM file_dispatch_history h
                WHERE EXISTS (
                    SELECT 1 FROM file_dispatch_device_status s
                    WHERE s.dispatch_id = h.id AND s.status IN ({placeholders})
                )
                ORDER BY h.id DESC
                LIMIT 50""",
            list(_DISPATCH_UNSETTLED_STATES),
        ).fetchall()
        return [dict(r) for r in rows]


def cancel_dispatch_device_statuses(
    dispatch_id: int,
    device_ids: list[str] | None = None,
) -> int:
    """把下发设备状态里仍在进行中的行更新为 cancelled。已完成/失败/取消的行保持不变。
    device_ids 为空时取消全部设备。返回实际更新的行数。
    """
    did = int(dispatch_id or 0)
    if did <= 0:
        return 0
    now = now_iso()
    state_placeholders = ",".join(["?"] * len(_DISPATCH_UNSETTLED_STATES))
    with get_db() as conn:
        if device_ids:
            cleaned = [str(d or "").strip() for d in device_ids if str(d or "").strip()]
            if not cleaned:
                return 0
            dev_placeholders = ",".join(["?"] * len(cleaned))
            cur = conn.execute(
                f"""UPDATE file_dispatch_device_status
                    SET status='cancelled', error_message='已取消', updated_at=?
                    WHERE dispatch_id=?
                      AND status IN ({state_placeholders})
                      AND device_id IN ({dev_placeholders})""",
                [now, did, *_DISPATCH_UNSETTLED_STATES, *cleaned],
            )
        else:
            cur = conn.execute(
                f"""UPDATE file_dispatch_device_status
                    SET status='cancelled', error_message='已取消', updated_at=?
                    WHERE dispatch_id=? AND status IN ({state_placeholders})""",
                [now, did, *_DISPATCH_UNSETTLED_STATES],
            )
        conn.commit()
        return cur.rowcount or 0


def get_unsettled_dispatch_device_ids_by_file(file_id: str) -> list[str]:
    """该 file_id 名下【所有】下发批次里仍未结算(pending/downloading/queued)行的
    device_id 去重列表。同一文件重复下发共用 file_id,旧批次可能残留僵尸行,
    抽屉"从列表移除"前用它找出需要清离线队列的设备。
    """
    fid = str(file_id or "").strip()
    if not fid:
        return []
    state_placeholders = ",".join(["?"] * len(_DISPATCH_UNSETTLED_STATES))
    with get_db() as conn:
        rows = conn.execute(
            f"""SELECT DISTINCT s.device_id
                FROM file_dispatch_device_status s
                JOIN file_dispatch_history h ON s.dispatch_id = h.id
                WHERE h.file_id=? AND s.status IN ({state_placeholders})""",
            [fid, *_DISPATCH_UNSETTLED_STATES],
        ).fetchall()
        return [str(r[0]) for r in rows if r[0]]


def cancel_unsettled_dispatch_rows_by_file(file_id: str, error_message: str = "已取消") -> int:
    """把该 file_id 名下【所有】下发批次里仍未结算的设备行标记为 cancelled。

    cancel_dispatch_device_statuses 只处理单个批次;同一文件重复下发时旧批次的
    僵尸行会让 list_active_file_dispatches 永远返回该任务(前端"从列表移除"后
    刷新又回来),这里一把扫清。返回实际更新的行数。
    """
    fid = str(file_id or "").strip()
    if not fid:
        return 0
    now = now_iso()
    state_placeholders = ",".join(["?"] * len(_DISPATCH_UNSETTLED_STATES))
    with get_db() as conn:
        cur = conn.execute(
            f"""UPDATE file_dispatch_device_status
                SET status='cancelled', error_message=?, updated_at=?
                WHERE status IN ({state_placeholders})
                  AND dispatch_id IN (SELECT id FROM file_dispatch_history WHERE file_id=?)""",
            [error_message, now, *_DISPATCH_UNSETTLED_STATES, fid],
        )
        conn.commit()
        return cur.rowcount or 0


def cancel_pending_file_dispatch_commands(
    file_id: str,
    device_ids: list[str] | None = None,
) -> int:
    """取消 pending_device_commands 里属于该 file_id 的离线待发送下载命令。
    返回被取消（expired）的条数。影响 pending 与 paused 记录。
    """
    fid = str(file_id or "").strip()
    if not fid:
        return 0
    # 只接受 hex 样式的 file_id（与 validate_file_id 一致），防止 LIKE 注入。
    if not all(c in "0123456789abcdef" for c in fid.lower()):
        return 0
    pattern = f'%"file_id": "{fid.lower()}"%'
    with get_db() as conn:
        if device_ids:
            cleaned = [str(d or "").strip() for d in device_ids if str(d or "").strip()]
            if not cleaned:
                return 0
            dev_placeholders = ",".join(["?"] * len(cleaned))
            cur = conn.execute(
                f"""UPDATE pending_device_commands
                    SET status='expired'
                    WHERE status IN ('pending','paused')
                      AND module='filetransfer'
                      AND action='download_file'
                      AND message_json LIKE ?
                      AND device_id IN ({dev_placeholders})""",
                [pattern, *cleaned],
            )
        else:
            cur = conn.execute(
                """UPDATE pending_device_commands
                   SET status='expired'
                   WHERE status IN ('pending','paused')
                     AND module='filetransfer'
                     AND action='download_file'
                     AND message_json LIKE ?""",
                (pattern,),
            )
        conn.commit()
        return cur.rowcount or 0


def set_pending_file_dispatch_commands_paused(
    file_id: str,
    device_ids: list[str] | None = None,
    *,
    paused: bool,
) -> list[str]:
    """暂停或恢复离线队列里的文件下载命令，返回实际变更的设备 ID。

    暂停时把 ``pending`` 改成 ``paused``，这样设备上线重放不会启动下载；
    恢复时再改回 ``pending``。该状态只用于 filetransfer/download_file，且
    message_json 必须命中同一个 file_id。
    """
    fid = str(file_id or "").strip().lower()
    if not fid or not all(c in "0123456789abcdef" for c in fid):
        return []
    source_status = "pending" if paused else "paused"
    target_status = "paused" if paused else "pending"
    pattern = f'%"file_id": "{fid}"%'
    params: list = [source_status, pattern]
    device_sql = ""
    if device_ids:
        cleaned = list(dict.fromkeys(
            str(d or "").strip() for d in device_ids if str(d or "").strip()
        ))
        if not cleaned:
            return []
        placeholders = ",".join(["?"] * len(cleaned))
        device_sql = f" AND device_id IN ({placeholders})"
        params.extend(cleaned)

    with get_db() as conn:
        rows = conn.execute(
            f"""SELECT id, device_id FROM pending_device_commands
                WHERE status=? AND module='filetransfer' AND action='download_file'
                  AND message_json LIKE ?{device_sql}""",
            params,
        ).fetchall()
        if not rows:
            return []
        ids = [int(r[0]) for r in rows]
        id_placeholders = ",".join(["?"] * len(ids))
        if paused:
            conn.execute(
                f"UPDATE pending_device_commands SET status=? WHERE id IN ({id_placeholders})",
                [target_status, *ids],
            )
        else:
            # 暂停期间不消耗原下载命令的 4 小时 TTL；恢复后重新给足执行窗口。
            from datetime import timedelta
            resumed_expires = (datetime.now() + timedelta(hours=4)).isoformat(timespec="seconds")
            conn.execute(
                f"""UPDATE pending_device_commands
                    SET status=?, expires_at=? WHERE id IN ({id_placeholders})""",
                [target_status, resumed_expires, *ids],
            )
        conn.commit()
        return list(dict.fromkeys(str(r[1]) for r in rows if r[1]))


def set_file_dispatch_devices_paused(
    dispatch_id: int,
    device_ids: list[str],
    *,
    paused: bool,
    queued_device_ids: list[str] | None = None,
) -> int:
    """切换最近一次下发批次中指定设备的暂停状态。"""
    did = int(dispatch_id or 0)
    cleaned = list(dict.fromkeys(
        str(d or "").strip() for d in device_ids if str(d or "").strip()
    ))
    if did <= 0 or not cleaned:
        return 0
    placeholders = ",".join(["?"] * len(cleaned))
    now = now_iso()
    with get_db() as conn:
        if paused:
            state_placeholders = ",".join(["?"] * len(_DISPATCH_UNSETTLED_STATES))
            cur = conn.execute(
                f"""UPDATE file_dispatch_device_status
                    SET status='paused', error_message='', updated_at=?
                    WHERE dispatch_id=? AND device_id IN ({placeholders})
                      AND status IN ({state_placeholders})""",
                [now, did, *cleaned, *_DISPATCH_UNSETTLED_STATES],
            )
        else:
            queued = {str(d or "").strip() for d in (queued_device_ids or [])}
            queued_ids = [d for d in cleaned if d in queued]
            downloading_ids = [d for d in cleaned if d not in queued]
            changed = 0
            if queued_ids:
                queued_placeholders = ",".join(["?"] * len(queued_ids))
                changed += conn.execute(
                    f"""UPDATE file_dispatch_device_status
                        SET status='queued', error_message='', updated_at=?
                        WHERE dispatch_id=? AND status='paused'
                          AND device_id IN ({queued_placeholders})""",
                    [now, did, *queued_ids],
                ).rowcount or 0
            if downloading_ids:
                downloading_placeholders = ",".join(["?"] * len(downloading_ids))
                changed += conn.execute(
                    f"""UPDATE file_dispatch_device_status
                        SET status='downloading', error_message='', updated_at=?
                        WHERE dispatch_id=? AND status='paused'
                          AND device_id IN ({downloading_placeholders})""",
                    [now, did, *downloading_ids],
                ).rowcount or 0
            conn.commit()
            return changed
        conn.commit()
        return cur.rowcount or 0


def get_last_student_for_device(device_id: str) -> str:
    """解析 device_id → 最近一次在该设备上签到的学生（即便课堂已结束）。

    用于学生端重启/课后回看积分：``get_active_student_for_device`` 会因为
    会话关闭返回空；本函数退回到最新的 ``session_bindings`` 行。
    """
    did = _rc_safe_text(device_id, limit=64)
    if not did:
        return ""
    with get_db() as conn:
        active = conn.execute(
            "SELECT student_id FROM session_bindings "
            "WHERE device_id=? AND unbound_at='' "
            "ORDER BY bound_at DESC LIMIT 1",
            (did,),
        ).fetchone()
        if active and active["student_id"]:
            return str(active["student_id"])
        last = conn.execute(
            "SELECT student_id FROM session_bindings "
            "WHERE device_id=? "
            "ORDER BY bound_at DESC LIMIT 1",
            (did,),
        ).fetchone()
        return str(last["student_id"]) if last else ""


def list_teacher_url_bookmarks(created_by: Optional[str] = None) -> List[Dict[str, Any]]:
    """列出网址书签。``created_by=None`` → admin 看全部；非 None → 只看该用户。"""
    where = ""
    params: List[Any] = []
    if created_by is not None:
        where = " WHERE created_by=?"
        params.append(created_by)
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT * FROM teacher_url_bookmarks{where} "
            "ORDER BY category ASC, sort_order ASC, use_count DESC, id ASC",
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def get_teacher_url_bookmark(bookmark_id: int) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM teacher_url_bookmarks WHERE id=?", (bookmark_id,)
        ).fetchone()
        return dict(row) if row else None


def create_teacher_url_bookmark(
    title: str,
    url: str,
    category: str = "常用",
    icon_url: str = "",
    sort_order: int = 0,
    created_by: str = "",
) -> Optional[Dict[str, Any]]:
    now = now_iso()
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO teacher_url_bookmarks(
                title, url, category, icon_url, sort_order,
                created_by, created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?)
            """,
            (title, url, category, icon_url, sort_order, created_by, now, now),
        )
        conn.commit()
        return get_teacher_url_bookmark(cur.lastrowid)  # type: ignore[arg-type]


def update_teacher_url_bookmark(
    bookmark_id: int,
    *,
    created_by: Optional[str] = None,
    **kwargs: Any,
) -> Optional[Dict[str, Any]]:
    """更新书签。``created_by`` 非 None 时附加 ``AND created_by=?``（teacher 只能改自己；
    跨改静默跳过，不暴露存在性）。永不覆盖 ``created_by`` 原值。"""
    allowed = {"title", "url", "category", "icon_url", "sort_order"}
    updates = {k: v for k, v in kwargs.items() if k in allowed and v is not None}
    if not updates:
        return get_teacher_url_bookmark(bookmark_id)
    updates["updated_at"] = now_iso()
    set_clause = ", ".join(f"{k}=?" for k in updates)
    values = list(updates.values()) + [bookmark_id]
    sql = f"UPDATE teacher_url_bookmarks SET {set_clause} WHERE id=?"
    if created_by is not None:
        sql += " AND created_by=?"
        values.append(created_by)
    with get_db() as conn:
        conn.execute(sql, values)
        conn.commit()
    return get_teacher_url_bookmark(bookmark_id)


def delete_teacher_url_bookmark(
    bookmark_id: int, *, created_by: Optional[str] = None,
) -> bool:
    sql = "DELETE FROM teacher_url_bookmarks WHERE id=?"
    params: List[Any] = [bookmark_id]
    if created_by is not None:
        sql += " AND created_by=?"
        params.append(created_by)
    with get_db() as conn:
        cur = conn.execute(sql, tuple(params))
        conn.commit()
        return (cur.rowcount or 0) > 0


def touch_teacher_url_bookmark(bookmark_id: int) -> None:
    """推送一次后：``use_count+1`` + 刷新 ``last_used_at``（用于「常用靠前」排序）。"""
    now = now_iso()
    with get_db() as conn:
        conn.execute(
            "UPDATE teacher_url_bookmarks SET use_count=use_count+1, last_used_at=? WHERE id=?",
            (now, bookmark_id),
        )
        conn.commit()


def list_intercept_rules(layer: Optional[str] = None,
                         target_id: Optional[str] = None) -> List[dict]:
    sql = "SELECT * FROM file_intercept_rules WHERE 1=1"
    params: list = []
    if layer:
        sql += " AND layer = ?"
        params.append(layer)
        if target_id is not None:
            sql += " AND target_id = ?"
            params.append(str(target_id))
    sql += " ORDER BY id DESC"
    with get_db() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def get_intercept_rule(rule_id: int) -> Optional[dict]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM file_intercept_rules WHERE id = ?", (int(rule_id),)
        ).fetchone()
        return dict(row) if row else None


def find_intercept_rule_dups(rule_type: str, pattern: str,
                             exclude_id: Optional[int] = None) -> List[dict]:
    sql = ("SELECT * FROM file_intercept_rules "
           "WHERE rule_type=? AND lower(pattern)=lower(?)")
    params: list = [rule_type, str(pattern or "")]
    if exclude_id is not None:
        sql += " AND id != ?"
        params.append(int(exclude_id))
    with get_db() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def find_intercept_exception_dups(dir_path: str,
                                  exclude_id: Optional[int] = None) -> List[dict]:
    sql = "SELECT * FROM file_intercept_exceptions WHERE lower(dir_path)=lower(?)"
    params: list = [str(dir_path or "")]
    if exclude_id is not None:
        sql += " AND id != ?"
        params.append(int(exclude_id))
    with get_db() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def create_intercept_rule(*, rule_type: str, pattern: str, layer: str,
                          target_id: str = "", note: str = "",
                          created_by: str = "") -> Optional[dict]:
    """创建拦截规则；同 (rule_type, pattern, layer, target_id) 已存在返回 None。"""
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        dup = conn.execute(
            """SELECT id FROM file_intercept_rules
               WHERE rule_type=? AND lower(pattern)=lower(?) AND layer=? AND target_id=?""",
            (rule_type, pattern, layer, str(target_id)),
        ).fetchone()
        if dup:
            return None
        cur = conn.execute(
            """INSERT INTO file_intercept_rules
                   (rule_type, pattern, layer, target_id, note, created_by, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (rule_type, pattern, layer, str(target_id), note, created_by, now),
        )
        conn.commit()
        return get_intercept_rule(cur.lastrowid)


def update_intercept_rule(rule_id: int, *, pattern: Optional[str] = None,
                          enabled: Optional[bool] = None,
                          note: Optional[str] = None) -> bool:
    sets, params = [], []
    if pattern is not None:
        sets.append("pattern = ?"); params.append(pattern)
    if enabled is not None:
        sets.append("enabled = ?"); params.append(1 if enabled else 0)
    if note is not None:
        sets.append("note = ?"); params.append(note)
    if not sets:
        return False
    params.append(int(rule_id))
    with get_db() as conn:
        cur = conn.execute(
            f"UPDATE file_intercept_rules SET {', '.join(sets)} WHERE id = ?", params)
        conn.commit()
        return cur.rowcount > 0


def delete_intercept_rule(rule_id: int) -> bool:
    with get_db() as conn:
        cur = conn.execute(
            "DELETE FROM file_intercept_rules WHERE id = ?", (int(rule_id),))
        conn.commit()
        return cur.rowcount > 0


def list_intercept_exceptions(layer: Optional[str] = None,
                              target_id: Optional[str] = None) -> List[dict]:
    sql = "SELECT * FROM file_intercept_exceptions WHERE 1=1"
    params: list = []
    if layer:
        sql += " AND layer = ?"
        params.append(layer)
        if target_id is not None:
            sql += " AND target_id = ?"
            params.append(str(target_id))
    sql += " ORDER BY id DESC"
    with get_db() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def get_intercept_exception(exc_id: int) -> Optional[dict]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM file_intercept_exceptions WHERE id = ?", (int(exc_id),)
        ).fetchone()
        return dict(row) if row else None


def create_intercept_exception(*, dir_path: str, layer: str,
                               target_id: str = "", note: str = "",
                               created_by: str = "") -> Optional[dict]:
    """创建例外目录；同 (dir_path, layer, target_id) 已存在返回 None。"""
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        dup = conn.execute(
            """SELECT id FROM file_intercept_exceptions
               WHERE lower(dir_path)=lower(?) AND layer=? AND target_id=?""",
            (dir_path, layer, str(target_id)),
        ).fetchone()
        if dup:
            return None
        cur = conn.execute(
            """INSERT INTO file_intercept_exceptions
                   (dir_path, layer, target_id, note, created_by, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (dir_path, layer, str(target_id), note, created_by, now),
        )
        conn.commit()
        return get_intercept_exception(cur.lastrowid)


def update_intercept_exception(exc_id: int, *, dir_path: Optional[str] = None,
                               enabled: Optional[bool] = None,
                               note: Optional[str] = None) -> bool:
    sets, params = [], []
    if dir_path is not None:
        sets.append("dir_path = ?"); params.append(dir_path)
    if enabled is not None:
        sets.append("enabled = ?"); params.append(1 if enabled else 0)
    if note is not None:
        sets.append("note = ?"); params.append(note)
    if not sets:
        return False
    params.append(int(exc_id))
    with get_db() as conn:
        cur = conn.execute(
            f"UPDATE file_intercept_exceptions SET {', '.join(sets)} WHERE id = ?", params)
        conn.commit()
        return cur.rowcount > 0


def delete_intercept_exception(exc_id: int) -> bool:
    with get_db() as conn:
        cur = conn.execute(
            "DELETE FROM file_intercept_exceptions WHERE id = ?", (int(exc_id),))
        conn.commit()
        return cur.rowcount > 0


def _ensure_file_control_meta_tables(conn: sqlite3.Connection) -> None:
    """兜底建表（兼容某些单元测试未运行全量迁移的轻量内存库）。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS file_control_enable_overrides (
            layer TEXT NOT NULL,
            target_id TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL,
            updated_at TEXT NOT NULL DEFAULT '',
            updated_by TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (layer, target_id)
        );
        INSERT OR IGNORE INTO file_control_enable_overrides
            (layer, target_id, enabled, updated_at, updated_by)
        VALUES ('global', '', 1, '', '');
        CREATE TABLE IF NOT EXISTS file_control_settings (
            k TEXT PRIMARY KEY,
            v TEXT NOT NULL DEFAULT ''
        );
        INSERT OR IGNORE INTO file_control_settings (k, v)
        VALUES ('file_control_version', '1');
        """
    )


def get_file_control_version() -> str:
    with get_db() as conn:
        try:
            row = conn.execute(
                "SELECT v FROM file_control_settings WHERE k='file_control_version'"
            ).fetchone()
            return str(row["v"]) if row and row["v"] else "1"
        except sqlite3.OperationalError:
            return "1"


def bump_file_control_version() -> str:
    ver = secrets.token_hex(6)
    with get_db() as conn:
        _ensure_file_control_meta_tables(conn)
        conn.execute(
            "INSERT INTO file_control_settings (k, v) VALUES ('file_control_version', ?) "
            "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (ver,),
        )
        conn.commit()
    try:
        from ..websocket.policy_sync import set_policy_version
        set_policy_version("filemanager", ver)
    except Exception:
        pass
    return ver


def resolve_file_control_enabled(device_id: str, group_id: Optional[int]) -> tuple[bool, str]:
    """三层文件管控启用意图解析：device > group > global，默认 (True, 'global')。"""
    with get_db() as conn:
        try:
            row = conn.execute(
                "SELECT enabled FROM file_control_enable_overrides WHERE layer='device' AND target_id=?",
                (str(device_id or ""),),
            ).fetchone()
            if row is not None and row["enabled"] is not None:
                return bool(int(row["enabled"])), "device"
            if group_id is not None:
                row = conn.execute(
                    "SELECT enabled FROM file_control_enable_overrides WHERE layer='group' AND target_id=?",
                    (str(int(group_id)),),
                ).fetchone()
                if row is not None and row["enabled"] is not None:
                    return bool(int(row["enabled"])), "group"
            row = conn.execute(
                "SELECT enabled FROM file_control_enable_overrides WHERE layer='global' AND target_id=''"
            ).fetchone()
            if row is not None and row["enabled"] is not None:
                return bool(int(row["enabled"])), "global"
        except sqlite3.OperationalError:
            return True, "global"
    return True, "global"


def get_file_control_enable_overrides() -> dict:
    """列出文件管控三层开关覆盖及按设备生效状态。"""
    with get_db() as conn:
        _ensure_file_control_meta_tables(conn)
        rows = conn.execute(
            "SELECT layer, target_id, enabled, updated_at, updated_by "
            "FROM file_control_enable_overrides"
        ).fetchall()
    global_enabled = True
    overrides: List[dict] = []
    override_map: Dict[tuple, bool] = {}
    for r in rows:
        layer = r["layer"]
        tid = str(r["target_id"] or "")
        en = bool(int(r["enabled"]))
        if layer == "global" and tid == "":
            global_enabled = en
        else:
            overrides.append({
                "layer": layer,
                "target_id": tid,
                "enabled": en,
                "updated_at": r["updated_at"] or "",
                "updated_by": r["updated_by"] or "",
            })
            override_map[(layer, tid)] = en

    effective_by_device: Dict[str, dict] = {}
    for dev in get_all_devices():
        gid = getattr(dev, "group_id", None)
        if ("device", dev.id) in override_map:
            effective_by_device[dev.id] = {"enabled": override_map[("device", dev.id)], "source": "device"}
        elif gid is not None and ("group", str(gid)) in override_map:
            effective_by_device[dev.id] = {"enabled": override_map[("group", str(gid))], "source": "group"}
        else:
            effective_by_device[dev.id] = {"enabled": global_enabled, "source": "global"}

    return {
        "global": global_enabled,
        "overrides": overrides,
        "effective_by_device": effective_by_device,
    }


def upsert_file_control_enable_override(
    layer: str,
    target_id: str,
    enabled: Optional[bool],
    actor: str = "",
) -> None:
    """写文件管控某层开关；enabled=None 表示清除该层覆盖（回退继承上层）。"""
    tid = "" if layer == "global" else str(target_id or "")
    now = now_iso()
    with get_db() as conn:
        _ensure_file_control_meta_tables(conn)
        if enabled is None:
            if layer != "global":
                conn.execute(
                    "DELETE FROM file_control_enable_overrides WHERE layer=? AND target_id=?",
                    (layer, tid),
                )
        else:
            conn.execute(
                "INSERT INTO file_control_enable_overrides (layer, target_id, enabled, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(layer, target_id) DO UPDATE SET "
                "enabled=excluded.enabled, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                (layer, tid, 1 if enabled else 0, now, actor),
            )
        conn.commit()


def reset_file_control_enable_overrides(
    scope: str = "all",
    targets: Optional[List[dict]] = None,
) -> int:
    """批量清除文件管控的分组/设备单独开关，恢复继承。"""
    with get_db() as conn:
        _ensure_file_control_meta_tables(conn)
        if targets:
            deleted = 0
            for item in targets:
                layer = str(item.get("layer") or "").strip()
                tid = str(item.get("target_id") or "").strip()
                if layer in ("group", "device") and tid:
                    cur = conn.execute(
                        "DELETE FROM file_control_enable_overrides WHERE layer=? AND target_id=?",
                        (layer, tid),
                    )
                    deleted += int(cur.rowcount or 0)
            conn.commit()
            return deleted
        if scope == "groups":
            cur = conn.execute("DELETE FROM file_control_enable_overrides WHERE layer='group'")
        elif scope == "devices":
            cur = conn.execute("DELETE FROM file_control_enable_overrides WHERE layer='device'")
        else:
            cur = conn.execute("DELETE FROM file_control_enable_overrides WHERE layer IN ('group', 'device')")
        conn.commit()
        return int(cur.rowcount or 0)


def get_effective_intercept_config(device_id: str) -> dict:
    """三层合并的设备有效拦截配置；大屏设备只取 device 层（全局/班级不适用于大屏）。"""
    did = str(device_id or "")
    dev = get_device(did)
    group_id = getattr(dev, "group_id", None) if dev else None
    bigscreen = is_device_bigscreen(did)
    ver = get_file_control_version()

    if bigscreen:
        with get_db() as conn:
            try:
                row = conn.execute(
                    "SELECT enabled FROM file_control_enable_overrides WHERE layer='device' AND target_id=?",
                    (did,),
                ).fetchone()
            except sqlite3.OperationalError:
                row = None
        enabled = bool(int(row["enabled"])) if (row is not None and row["enabled"] is not None) else True
        source = "device" if row is not None else "bigscreen"
    else:
        enabled, source = resolve_file_control_enabled(did, group_id)

    if not enabled:
        return {
            "enabled": False,
            "enable_source": source,
            "version": ver,
            "rules": [],
            "exceptions": [],
        }

    clauses = ["(layer='device' AND target_id=?)"]
    params: list = [did]
    if not bigscreen:
        clauses.append("(layer='global')")
        if group_id:
            clauses.append("(layer='group' AND target_id=?)")
            params.append(str(group_id))
    where = " AND enabled=1 AND (" + " OR ".join(clauses) + ")"

    rules: List[dict] = []
    seen_rules: set = set()
    exceptions: List[str] = []
    seen_exc: set = set()
    with get_db() as conn:
        for r in conn.execute(
                "SELECT rule_type, pattern FROM file_intercept_rules WHERE 1=1" + where,
                params).fetchall():
            key = (r["rule_type"], str(r["pattern"]).casefold())
            if key in seen_rules:
                continue
            seen_rules.add(key)
            rules.append({"rule_type": r["rule_type"], "pattern": r["pattern"]})
        for r in conn.execute(
                "SELECT dir_path FROM file_intercept_exceptions WHERE 1=1" + where,
                params).fetchall():
            key = str(r["dir_path"]).casefold()
            if key in seen_exc:
                continue
            seen_exc.add(key)
            exceptions.append(r["dir_path"])
    return {
        "enabled": True,
        "enable_source": source,
        "version": ver,
        "rules": rules,
        "exceptions": exceptions,
    }


def get_effective_intercept_preview(device_id: str) -> dict:
    """面向前端预览抽屉：附带每条规则与例外目录的来源层级及锁定文件列表。"""
    did = str(device_id or "")
    dev = get_device(did)
    group_id = getattr(dev, "group_id", None) if dev else None
    bigscreen = is_device_bigscreen(did)
    cfg = get_effective_intercept_config(did)
    locks = get_device_file_locks(did)

    rules_detail: List[dict] = []
    exc_detail: List[dict] = []
    if cfg["enabled"]:
        clauses = ["(layer='device' AND target_id=?)"]
        params: list = [did]
        if not bigscreen:
            clauses.append("(layer='global')")
            if group_id:
                clauses.append("(layer='group' AND target_id=?)")
                params.append(str(group_id))
        where = " AND enabled=1 AND (" + " OR ".join(clauses) + ")"
        with get_db() as conn:
            for r in conn.execute(
                "SELECT id, rule_type, pattern, layer, target_id, note FROM file_intercept_rules WHERE 1=1" + where,
                params,
            ).fetchall():
                rules_detail.append(dict(r))
            for r in conn.execute(
                "SELECT id, dir_path, layer, target_id, note FROM file_intercept_exceptions WHERE 1=1" + where,
                params,
            ).fetchall():
                exc_detail.append(dict(r))

    return {
        "device_id": did,
        "group_id": group_id,
        "is_bigscreen": bigscreen,
        "enabled": cfg["enabled"],
        "enable_source": cfg["enable_source"],
        "version": cfg["version"],
        "rules": rules_detail,
        "exceptions": exc_detail,
        "locks": locks,
    }

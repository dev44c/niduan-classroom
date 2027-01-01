"""数据库模型"""


import sqlite3


from contextlib import contextmanager


from pathlib import Path


from typing import Optional, Generator


from dataclasses import dataclass


from ..config import ensure_data_dir


from .migrations.classroom import migrate_classroom_db


from .migrations.runner import MigrationResult


from .sqlite_util import apply_pragmas


DB_PATH: Optional[Path] = None


@dataclass
class Device:
    id: str
    name: str
    ip: str
    status: str  # online, offline
    last_seen: str
    created_at: str
    group_id: Optional[int] = None
    group_name: str = ""
    os_info: str = ""
    extra: str = ""
    lan_ip: str = ""
    is_bigscreen: int = 0
    wol_targets: str = ""


@dataclass
class User:
    id: int
    username: str
    password_hash: str
    role: str  # admin, teacher
    created_at: str
    must_change_password: int = 0


@dataclass
class SyncLog:
    id: int
    device_id: str
    module: str
    action: str
    status: str
    message: str
    created_at: str


@dataclass
class AnnounceBatch:
    announce_id: str
    title: str
    message: str
    level: str
    sender: str
    total_targets: int
    created_at: str
    visibility: str = "visible"


@dataclass
class AnnounceReceipt:
    id: int
    announce_id: str
    device_id: str
    receipt_type: str  # delivered/read
    status: str
    message: str
    created_at: str
    student_id: str = ""
    student_name: str = ""


@dataclass
class AuditLog:
    id: int
    actor: str
    action: str
    result: str
    device_id: str
    client_ip: str
    user_agent: str
    detail: str
    created_at: str


@dataclass
class DeviceGroup:
    id: int
    name: str
    created_at: str
    updated_at: str


@dataclass
class ClassroomAppPolicy:
    id: int
    process_name: str
    policy_type: str  # blacklist, whitelist
    enabled: int
    auto_start: int
    start_command: str
    created_at: str
    updated_at: str
    # v68 三层继承 + 匹配器升级（默认值兼容旧调用）
    match_type: str = "name"   # name | path | publisher | sha256 | title
    match_value: str = ""
    layer: str = "global"      # global | group | device
    target_id: str = ""
    note: str = ""
    created_by: str = ""


@dataclass
class ClassroomInteractionSession:
    id: int
    session_type: str  # rollcall, quick_answer, poll, random_pick, quick_quiz
    title: str
    question: str
    options_json: str
    status: str  # active, closed
    created_at: str
    created_by: str
    started_at: str
    expires_at: str
    closed_at: str
    target_device_ids_json: str
    target_group_ids_json: str
    winner_device_id: str = ""
    winner_at: str = ""
    extras_json: str = "{}"
    target_bindings_json: str = "{}"


@dataclass
class ClassroomInteractionResponse:
    id: int
    session_id: int
    device_id: str
    action: str
    option_index: int
    payload_json: str
    created_at: str
    student_id: str = ""
    student_name: str = ""
    student_class: str = ""
    device_name: str = ""
    group_id: Optional[int] = None
    group_name: str = ""


@dataclass
class AppPolicyTemplate:
    id: int
    name: str
    description: str
    category: str  # builtin, custom
    items_json: str
    guardian_enabled: int
    guardian_interval_sec: int
    created_by: str
    created_at: str
    updated_at: str


@dataclass
class AppPolicySchedule:
    id: int
    name: str
    template_id: int
    schedule_type: str  # once, recurring
    activate_at: str
    deactivate_at: str
    days: str
    start_time: str
    end_time: str
    device_ids_json: str
    group_ids_json: str
    enabled: int
    last_activated_at: str
    last_deactivated_at: str
    created_by: str
    created_at: str
    updated_at: str


@dataclass
class AppPolicyEnforcementLog:
    id: int
    device_id: str
    process_name: str
    action: str  # killed, blocked, started
    policy_type: str
    policy_version: str
    success: int
    message: str
    client_ts: str
    received_at: str


@dataclass
class ClassroomAppPolicyKeyword:
    id: int
    keyword: str
    enabled: int
    created_at: str
    updated_at: str
    # v68 三层继承（默认值兼容旧调用）
    match_type: str = "name"   # name | title
    layer: str = "global"      # global | group | device
    target_id: str = ""
    note: str = ""
    created_by: str = ""


def init_db() -> MigrationResult:
    global DB_PATH
    data_dir = ensure_data_dir()
    DB_PATH = data_dir / "classroom.db"
    return migrate_classroom_db(DB_PATH)


@contextmanager
def get_db() -> Generator[sqlite3.Connection, None, None]:
    if DB_PATH is None:
        raise RuntimeError("Database not initialized. Call init_db() first.")
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    apply_pragmas(conn)
    try:
        yield conn
    finally:
        conn.close()

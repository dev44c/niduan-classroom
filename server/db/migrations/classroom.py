"""classroom.db 迁移脚本。"""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional, Callable

from .runner import (
    MigrationResult,
    MigrationScript,
    run_sqlite_migrations,
    table_exists,
    table_has_column,
)


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _m001_create_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS device_groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS devices (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            ip TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'offline',
            last_seen TEXT,
            created_at TEXT NOT NULL,
            group_id INTEGER,
            group_name TEXT DEFAULT '',
            os_info TEXT DEFAULT '',
            extra TEXT DEFAULT '',
            FOREIGN KEY(group_id) REFERENCES device_groups(id)
        );

        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'teacher',
            created_at TEXT NOT NULL,
            must_change_password INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS sync_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT NOT NULL,
            module TEXT NOT NULL,
            action TEXT NOT NULL,
            status TEXT NOT NULL,
            message TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor TEXT NOT NULL DEFAULT '',
            action TEXT NOT NULL,
            result TEXT NOT NULL,
            device_id TEXT NOT NULL DEFAULT '',
            client_ip TEXT NOT NULL DEFAULT '',
            user_agent TEXT NOT NULL DEFAULT '',
            detail TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS classroom_app_policies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            process_name TEXT NOT NULL UNIQUE,
            policy_type TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            auto_start INTEGER NOT NULL DEFAULT 0,
            start_command TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_devices_status ON devices(status);
        CREATE INDEX IF NOT EXISTS idx_device_groups_name ON device_groups(name);
        CREATE INDEX IF NOT EXISTS idx_sync_logs_device ON sync_logs(device_id);
        CREATE INDEX IF NOT EXISTS idx_sync_logs_created ON sync_logs(created_at);
        CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON audit_logs(created_at);
        CREATE INDEX IF NOT EXISTS idx_audit_logs_action ON audit_logs(action);
        CREATE INDEX IF NOT EXISTS idx_audit_logs_actor ON audit_logs(actor);
        CREATE INDEX IF NOT EXISTS idx_audit_logs_result ON audit_logs(result);
        CREATE INDEX IF NOT EXISTS idx_classroom_policy_type ON classroom_app_policies(policy_type);
        CREATE INDEX IF NOT EXISTS idx_classroom_policy_enabled ON classroom_app_policies(enabled);
        """
    )


def _m002_add_users_must_change_password(conn: sqlite3.Connection) -> None:
    if table_has_column(conn, "users", "must_change_password"):
        return
    conn.execute("ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0")


def _m003_add_devices_group_and_migrate(conn: sqlite3.Connection) -> None:
    if not table_has_column(conn, "devices", "group_id"):
        conn.execute("ALTER TABLE devices ADD COLUMN group_id INTEGER")
    if not table_has_column(conn, "devices", "group_name"):
        conn.execute("ALTER TABLE devices ADD COLUMN group_name TEXT DEFAULT ''")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_devices_group_id ON devices(group_id)")

    if not table_exists(conn, "device_groups"):
        return

    legacy_groups = conn.execute(
        "SELECT DISTINCT TRIM(group_name) AS group_name FROM devices WHERE TRIM(COALESCE(group_name, '')) <> ''"
    ).fetchall()
    for row in legacy_groups:
        group_name = str(row["group_name"] or "").strip()
        if not group_name:
            continue
        now = _now_iso()
        conn.execute(
            "INSERT OR IGNORE INTO device_groups(name, created_at, updated_at) VALUES(?,?,?)",
            (group_name, now, now),
        )
        group_row = conn.execute("SELECT id FROM device_groups WHERE name=?", (group_name,)).fetchone()
        if group_row is None:
            continue
        conn.execute(
            "UPDATE devices SET group_id=? WHERE TRIM(COALESCE(group_name, ''))=? AND group_id IS NULL",
            (int(group_row["id"]), group_name),
        )


def _m004_add_audit_columns(conn: sqlite3.Connection) -> None:
    if not table_exists(conn, "audit_logs"):
        return
    if not table_has_column(conn, "audit_logs", "device_id"):
        conn.execute("ALTER TABLE audit_logs ADD COLUMN device_id TEXT NOT NULL DEFAULT ''")
    if not table_has_column(conn, "audit_logs", "client_ip"):
        conn.execute("ALTER TABLE audit_logs ADD COLUMN client_ip TEXT NOT NULL DEFAULT ''")
    if not table_has_column(conn, "audit_logs", "user_agent"):
        conn.execute("ALTER TABLE audit_logs ADD COLUMN user_agent TEXT NOT NULL DEFAULT ''")
    if not table_has_column(conn, "audit_logs", "detail"):
        conn.execute("ALTER TABLE audit_logs ADD COLUMN detail TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_logs_device_id ON audit_logs(device_id)")


def _m005_add_policy_columns(conn: sqlite3.Connection) -> None:
    if not table_exists(conn, "classroom_app_policies"):
        return
    if not table_has_column(conn, "classroom_app_policies", "auto_start"):
        conn.execute(
            "ALTER TABLE classroom_app_policies ADD COLUMN auto_start INTEGER NOT NULL DEFAULT 0"
        )
    if not table_has_column(conn, "classroom_app_policies", "start_command"):
        conn.execute(
            "ALTER TABLE classroom_app_policies ADD COLUMN start_command TEXT NOT NULL DEFAULT ''"
        )
    if not table_has_column(conn, "classroom_app_policies", "updated_at"):
        conn.execute("ALTER TABLE classroom_app_policies ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
        conn.execute(
            "UPDATE classroom_app_policies SET updated_at=created_at WHERE TRIM(COALESCE(updated_at, '')) = ''"
        )


def _m006_create_interaction_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS classroom_interactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_type TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            question TEXT NOT NULL DEFAULT '',
            options_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            created_by TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL,
            expires_at TEXT NOT NULL DEFAULT '',
            closed_at TEXT NOT NULL DEFAULT '',
            target_device_ids_json TEXT NOT NULL DEFAULT '[]',
            target_group_ids_json TEXT NOT NULL DEFAULT '[]',
            winner_device_id TEXT NOT NULL DEFAULT '',
            winner_at TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS classroom_interaction_responses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            device_id TEXT NOT NULL,
            action TEXT NOT NULL,
            option_index INTEGER NOT NULL DEFAULT -1,
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            UNIQUE(session_id, device_id),
            FOREIGN KEY(session_id) REFERENCES classroom_interactions(id)
        );

        CREATE INDEX IF NOT EXISTS idx_classroom_interactions_type ON classroom_interactions(session_type);
        CREATE INDEX IF NOT EXISTS idx_classroom_interactions_status ON classroom_interactions(status);
        CREATE INDEX IF NOT EXISTS idx_classroom_interactions_created ON classroom_interactions(created_at);
        CREATE INDEX IF NOT EXISTS idx_classroom_interaction_responses_session ON classroom_interaction_responses(session_id);
        CREATE INDEX IF NOT EXISTS idx_classroom_interaction_responses_created ON classroom_interaction_responses(created_at);
        """
    )




def _m008_create_byod_rollcall_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS students (
            student_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            class_name TEXT DEFAULT '',
            status TEXT DEFAULT 'active',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS student_import_batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_filename TEXT,
            source_sha256 TEXT,
            imported_by TEXT,
            created_at TEXT NOT NULL,
            total_rows INTEGER,
            ok_rows INTEGER,
            failed_rows INTEGER,
            error_report_json TEXT
        );

        CREATE TABLE IF NOT EXISTS rollcall_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT DEFAULT '',
            class_name_snapshot TEXT DEFAULT '',
            status TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            started_at TEXT NOT NULL,
            expires_at TEXT DEFAULT '',
            closed_at TEXT DEFAULT '',
            session_code TEXT NOT NULL,
            mode TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS rollcall_targets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            student_id TEXT NOT NULL,
            student_name_snapshot TEXT NOT NULL,
            class_name_snapshot TEXT DEFAULT '',
            import_batch_id INTEGER,
            UNIQUE(session_id, student_id)
        );

        CREATE TABLE IF NOT EXISTS rollcall_attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            identity_type TEXT NOT NULL,
            identity_id TEXT NOT NULL,
            display_name_snapshot TEXT NOT NULL,
            checkin_type TEXT NOT NULL,
            checkin_at TEXT NOT NULL,
            ip TEXT DEFAULT '',
            user_agent TEXT DEFAULT '',
            revoked_at TEXT DEFAULT '',
            revoked_by TEXT DEFAULT '',
            revoke_reason TEXT DEFAULT '',
            risk_level TEXT DEFAULT 'none',
            risk_reason TEXT DEFAULT '',
            extra_json TEXT DEFAULT '{}',
            UNIQUE(session_id, identity_type, identity_id)
        );

        CREATE TABLE IF NOT EXISTS rollcall_audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            actor_type TEXT NOT NULL,
            actor_id TEXT NOT NULL,
            target_identity_type TEXT DEFAULT '',
            target_identity_id TEXT DEFAULT '',
            ip TEXT DEFAULT '',
            user_agent TEXT DEFAULT '',
            detail_json TEXT DEFAULT '{}',
            created_at TEXT NOT NULL
        );

        CREATE UNIQUE INDEX IF NOT EXISTS uq_rollcall_sessions_code ON rollcall_sessions(session_code);
        CREATE INDEX IF NOT EXISTS idx_students_class_name ON students(class_name);
        CREATE INDEX IF NOT EXISTS idx_students_status ON students(status);
        CREATE INDEX IF NOT EXISTS idx_rollcall_sessions_status ON rollcall_sessions(status);
        CREATE INDEX IF NOT EXISTS idx_rollcall_sessions_started ON rollcall_sessions(started_at);
        CREATE INDEX IF NOT EXISTS idx_rollcall_targets_session_id ON rollcall_targets(session_id);
        CREATE INDEX IF NOT EXISTS idx_rollcall_attendance_session_id ON rollcall_attendance(session_id);
        CREATE INDEX IF NOT EXISTS idx_rollcall_attendance_identity ON rollcall_attendance(identity_type, identity_id);
        CREATE INDEX IF NOT EXISTS idx_rollcall_audit_events_session_id ON rollcall_audit_events(session_id);
        CREATE INDEX IF NOT EXISTS idx_rollcall_audit_events_created_at ON rollcall_audit_events(created_at);
        """
    )


def _m009_create_announce_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS announce_batches (
            announce_id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT '',
            message TEXT NOT NULL DEFAULT '',
            level TEXT NOT NULL DEFAULT 'info',
            sender TEXT NOT NULL DEFAULT '',
            total_targets INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS announce_targets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            announce_id TEXT NOT NULL,
            device_id TEXT NOT NULL,
            command_status TEXT NOT NULL DEFAULT 'pending',
            command_error TEXT NOT NULL DEFAULT '',
            command_updated_at TEXT NOT NULL DEFAULT '',
            UNIQUE(announce_id, device_id)
        );

        CREATE TABLE IF NOT EXISTS announce_receipts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            announce_id TEXT NOT NULL,
            device_id TEXT NOT NULL,
            receipt_type TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'success',
            message TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(announce_id, device_id, receipt_type)
        );

        CREATE INDEX IF NOT EXISTS idx_announce_batches_created_at ON announce_batches(created_at);
        CREATE INDEX IF NOT EXISTS idx_announce_targets_announce_id ON announce_targets(announce_id);
        CREATE INDEX IF NOT EXISTS idx_announce_targets_status ON announce_targets(command_status);
        CREATE INDEX IF NOT EXISTS idx_announce_receipts_announce_id ON announce_receipts(announce_id);
        CREATE INDEX IF NOT EXISTS idx_announce_receipts_device_id ON announce_receipts(device_id);
        CREATE INDEX IF NOT EXISTS idx_announce_receipts_created_at ON announce_receipts(created_at);
        """
    )


def _m010_create_client_audit_logs(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS client_audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT NOT NULL,
            log_type TEXT NOT NULL,
            ts TEXT NOT NULL,
            client_ip TEXT DEFAULT '',
            domain TEXT DEFAULT '',
            qtype TEXT DEFAULT '',
            matched_rule TEXT DEFAULT '',
            blocked INTEGER NOT NULL DEFAULT 0,
            rcode TEXT DEFAULT '',
            upstream_ms INTEGER DEFAULT NULL,
            title TEXT DEFAULT '',
            received_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_cal_device ON client_audit_logs(device_id);
        CREATE INDEX IF NOT EXISTS idx_cal_ts ON client_audit_logs(ts);
        CREATE INDEX IF NOT EXISTS idx_cal_type ON client_audit_logs(log_type);
        CREATE INDEX IF NOT EXISTS idx_cal_blocked ON client_audit_logs(blocked);
        CREATE INDEX IF NOT EXISTS idx_cal_domain ON client_audit_logs(domain);
        """
    )




def _m012_create_temp_allow_rules(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS temp_allow_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL DEFAULT '',
            device_ids_json TEXT NOT NULL DEFAULT '[]',
            group_ids_json TEXT NOT NULL DEFAULT '[]',
            duration_minutes INTEGER NOT NULL DEFAULT 30,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            expired INTEGER NOT NULL DEFAULT 0,
            revoked INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_tar_expires ON temp_allow_rules(expires_at);
        CREATE INDEX IF NOT EXISTS idx_tar_expired ON temp_allow_rules(expired);
        """
    )






def _m015_create_file_dispatch_history(conn: sqlite3.Connection) -> None:
    """文件下发历史记录表。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS file_dispatch_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            size_bytes INTEGER NOT NULL DEFAULT 0,
            sha256 TEXT NOT NULL DEFAULT '',
            save_as TEXT NOT NULL DEFAULT '',
            target_count INTEGER NOT NULL DEFAULT 0,
            success_count INTEGER NOT NULL DEFAULT 0,
            fail_count INTEGER NOT NULL DEFAULT 0,
            created_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_file_dispatch_history_created_at ON file_dispatch_history(created_at);
        CREATE INDEX IF NOT EXISTS idx_file_dispatch_history_file_id ON file_dispatch_history(file_id);
        """
    )


def _m016_create_file_management_tables(conn: sqlite3.Connection) -> None:
    """文件管理相关表：锁定、提交会话、提交记录。"""
    conn.executescript(
        """
        -- 文件锁定记录（服务端主表）
        CREATE TABLE IF NOT EXISTS file_management_locks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT NOT NULL,
            path TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(device_id, path)
        );
        CREATE INDEX IF NOT EXISTS idx_file_locks_device ON file_management_locks(device_id);

        -- 提交会话（教师发起）
        CREATE TABLE IF NOT EXISTS file_submission_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL DEFAULT '',
            allowed_extensions_json TEXT NOT NULL DEFAULT '[]',
            max_files INTEGER NOT NULL DEFAULT 10,
            target_device_ids_json TEXT NOT NULL DEFAULT '[]',
            target_group_ids_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'active',
            created_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            closed_at TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_submission_sessions_status ON file_submission_sessions(status);

        -- 学生提交记录
        CREATE TABLE IF NOT EXISTS file_submissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            device_id TEXT NOT NULL,
            device_name TEXT NOT NULL DEFAULT '',
            files_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'pending',
            approved_by TEXT NOT NULL DEFAULT '',
            approved_at TEXT NOT NULL DEFAULT '',
            rejected_reason TEXT NOT NULL DEFAULT '',
            upload_token TEXT NOT NULL DEFAULT '',
            uploaded_at TEXT NOT NULL DEFAULT '',
            server_path TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_submissions_session ON file_submissions(session_id);
        CREATE INDEX IF NOT EXISTS idx_submissions_status ON file_submissions(status);
        CREATE INDEX IF NOT EXISTS idx_submissions_device ON file_submissions(device_id);
        """
    )


def _m017_app_policy_redesign(conn: sqlite3.Connection) -> None:
    """应用管控功能重构：策略模板、定时策略、拦截日志、合规快照。"""
    now = _now_iso()
    conn.executescript(
        """
        -- 策略模板
        CREATE TABLE IF NOT EXISTS app_policy_templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT 'custom',
            items_json TEXT NOT NULL DEFAULT '[]',
            guardian_enabled INTEGER NOT NULL DEFAULT 0,
            guardian_interval_sec INTEGER NOT NULL DEFAULT 5,
            created_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        -- 定时策略
        CREATE TABLE IF NOT EXISTS app_policy_schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL DEFAULT '',
            template_id INTEGER NOT NULL,
            schedule_type TEXT NOT NULL DEFAULT 'once',
            activate_at TEXT NOT NULL DEFAULT '',
            deactivate_at TEXT NOT NULL DEFAULT '',
            days TEXT NOT NULL DEFAULT '',
            start_time TEXT NOT NULL DEFAULT '',
            end_time TEXT NOT NULL DEFAULT '',
            device_ids_json TEXT NOT NULL DEFAULT '[]',
            group_ids_json TEXT NOT NULL DEFAULT '[]',
            enabled INTEGER NOT NULL DEFAULT 1,
            last_activated_at TEXT NOT NULL DEFAULT '',
            last_deactivated_at TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(template_id) REFERENCES app_policy_templates(id)
        );
        CREATE INDEX IF NOT EXISTS idx_schedule_enabled ON app_policy_schedules(enabled);
        CREATE INDEX IF NOT EXISTS idx_schedule_template ON app_policy_schedules(template_id);

        -- 拦截日志
        CREATE TABLE IF NOT EXISTS app_policy_enforcement_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT NOT NULL,
            process_name TEXT NOT NULL,
            action TEXT NOT NULL,
            policy_type TEXT NOT NULL DEFAULT '',
            policy_version TEXT NOT NULL DEFAULT '',
            success INTEGER NOT NULL DEFAULT 1,
            message TEXT NOT NULL DEFAULT '',
            client_ts TEXT NOT NULL DEFAULT '',
            received_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_enforce_log_device ON app_policy_enforcement_logs(device_id);
        CREATE INDEX IF NOT EXISTS idx_enforce_log_ts ON app_policy_enforcement_logs(received_at);
        CREATE INDEX IF NOT EXISTS idx_enforce_log_process ON app_policy_enforcement_logs(process_name);
        CREATE INDEX IF NOT EXISTS idx_enforce_log_action ON app_policy_enforcement_logs(action);

        -- 合规快照（每设备一行）
        CREATE TABLE IF NOT EXISTS app_policy_compliance_snapshots (
            device_id TEXT PRIMARY KEY,
            compliant INTEGER NOT NULL DEFAULT 1,
            running_processes_json TEXT NOT NULL DEFAULT '[]',
            violations_json TEXT NOT NULL DEFAULT '[]',
            policy_version TEXT NOT NULL DEFAULT '',
            guardian_active INTEGER NOT NULL DEFAULT 0,
            reported_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_compliance_compliant ON app_policy_compliance_snapshots(compliant);
        """
    )
    # 插入内置模板种子数据
    import json as _json

    builtin_templates = [
        (
            "考试模式",
            "禁止聊天、游戏等应用，持续守护",
            "builtin",
            _json.dumps(
                [
                    {"process_name": "wechat.exe", "policy_type": "blacklist", "enabled": True, "auto_start": False, "start_command": ""},
                    {"process_name": "qq.exe", "policy_type": "blacklist", "enabled": True, "auto_start": False, "start_command": ""},
                    {"process_name": "dingtalk.exe", "policy_type": "blacklist", "enabled": True, "auto_start": False, "start_command": ""},
                    {"process_name": "telegram.exe", "policy_type": "blacklist", "enabled": True, "auto_start": False, "start_command": ""},
                    {"process_name": "steam.exe", "policy_type": "blacklist", "enabled": True, "auto_start": False, "start_command": ""},
                    {"process_name": "epicgameslauncher.exe", "policy_type": "blacklist", "enabled": True, "auto_start": False, "start_command": ""},
                    {"process_name": "cloudmusic.exe", "policy_type": "blacklist", "enabled": True, "auto_start": False, "start_command": ""},
                    {"process_name": "qqmusic.exe", "policy_type": "blacklist", "enabled": True, "auto_start": False, "start_command": ""},
                ],
                ensure_ascii=False,
            ),
            1,
            3,
        ),
        (
            "自习模式",
            "禁止游戏应用，允许通讯工具",
            "builtin",
            _json.dumps(
                [
                    {"process_name": "steam.exe", "policy_type": "blacklist", "enabled": True, "auto_start": False, "start_command": ""},
                    {"process_name": "epicgameslauncher.exe", "policy_type": "blacklist", "enabled": True, "auto_start": False, "start_command": ""},
                    {"process_name": "leagueclient.exe", "policy_type": "blacklist", "enabled": True, "auto_start": False, "start_command": ""},
                    {"process_name": "valorant.exe", "policy_type": "blacklist", "enabled": True, "auto_start": False, "start_command": ""},
                ],
                ensure_ascii=False,
            ),
            1,
            5,
        ),
        (
            "自由模式",
            "不限制任何应用",
            "builtin",
            "[]",
            0,
            5,
        ),
    ]
    for name, desc, cat, items, guardian, interval in builtin_templates:
        conn.execute(
            """
            INSERT OR IGNORE INTO app_policy_templates(
                name, description, category, items_json,
                guardian_enabled, guardian_interval_sec,
                created_by, created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?)
            """,
            (name, desc, cat, items, guardian, interval, "system", now, now),
        )
    conn.commit()


def _m018_create_class_session_tables(conn: sqlite3.Connection) -> None:
    """统一课堂签到：课堂会话 + 学生-设备绑定 + 审计事件。"""
    conn.executescript(
        """
        -- 课堂会话
        CREATE TABLE IF NOT EXISTS class_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT DEFAULT '',
            class_name TEXT DEFAULT '',
            status TEXT DEFAULT 'active',
            created_by TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            closed_at TEXT DEFAULT '',
            close_reason TEXT DEFAULT '',
            expires_at TEXT DEFAULT '',
            target_device_ids_json TEXT DEFAULT '[]',
            target_group_ids_json TEXT DEFAULT '[]'
        );
        CREATE INDEX IF NOT EXISTS idx_class_sessions_status ON class_sessions(status);

        -- 学生-设备绑定（签到记录）
        CREATE TABLE IF NOT EXISTS session_bindings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL REFERENCES class_sessions(id),
            student_id TEXT NOT NULL,
            student_name TEXT DEFAULT '',
            student_class TEXT DEFAULT '',
            device_id TEXT NOT NULL,
            bound_at TEXT NOT NULL,
            unbound_at TEXT DEFAULT '',
            unbound_by TEXT DEFAULT '',
            unbound_reason TEXT DEFAULT '',
            ip TEXT DEFAULT '',
            user_agent TEXT DEFAULT '',
            UNIQUE(session_id, student_id),
            UNIQUE(session_id, device_id)
        );
        CREATE INDEX IF NOT EXISTS idx_session_bindings_session ON session_bindings(session_id);
        CREATE INDEX IF NOT EXISTS idx_session_bindings_device ON session_bindings(device_id, unbound_at);
        CREATE INDEX IF NOT EXISTS idx_session_bindings_student ON session_bindings(student_id);

        -- 课堂审计事件流
        CREATE TABLE IF NOT EXISTS session_audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            actor_type TEXT DEFAULT '',
            actor_id TEXT DEFAULT '',
            detail_json TEXT DEFAULT '{}',
            ip TEXT DEFAULT '',
            user_agent TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_session_audit_session ON session_audit_events(session_id);
        """
    )


def _m019_create_pending_device_commands(conn: sqlite3.Connection) -> None:
    """待执行命令队列：设备离线时暂存命令，上线后自动补发。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS pending_device_commands (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT NOT NULL,
            module TEXT NOT NULL DEFAULT '',
            action TEXT NOT NULL DEFAULT '',
            message_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            delivered_at TEXT DEFAULT '',
            status TEXT DEFAULT 'pending'
        );
        CREATE INDEX IF NOT EXISTS idx_pending_cmd_device_status ON pending_device_commands(device_id, status);
        CREATE INDEX IF NOT EXISTS idx_pending_cmd_expires ON pending_device_commands(expires_at);
        """
    )


def _m020_lock_state_and_dispatch_tracking(conn: sqlite3.Connection) -> None:
    """设备锁屏状态持久化 + 文件下发按设备跟踪。"""
    # 1. devices 表加 lock_state 列
    try:
        conn.execute("ALTER TABLE devices ADD COLUMN lock_state TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass  # 列已存在

    # 2. 文件下发按设备状态跟踪
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS file_dispatch_device_status (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dispatch_id INTEGER NOT NULL,
            device_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            error_message TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_fdds_dispatch ON file_dispatch_device_status(dispatch_id);
        CREATE INDEX IF NOT EXISTS idx_fdds_device ON file_dispatch_device_status(device_id);
        """
    )


def _m021_keyword_blocking_and_whitelist_mode(conn: sqlite3.Connection) -> None:
    """关键词拦截 + 白名单严格模式"""
    from ..crud import now_iso
    now = now_iso()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS classroom_app_policy_keywords (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            keyword TEXT NOT NULL UNIQUE,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_policy_keywords_enabled
            ON classroom_app_policy_keywords(enabled);

        CREATE TABLE IF NOT EXISTS classroom_app_policy_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        );
    """)
    conn.execute(
        "INSERT OR IGNORE INTO classroom_app_policy_settings(key, value, updated_at) VALUES(?, ?, ?)",
        ("whitelist_enabled", "0", now),
    )
    conn.execute(
        "INSERT OR IGNORE INTO classroom_app_policy_settings(key, value, updated_at) VALUES(?, ?, ?)",
        ("blacklist_enabled", "1", now),
    )
    conn.commit()






def _m023_lock_options(conn: sqlite3.Connection) -> None:
    """devices 表增加 lock_options 列，存储锁屏自定义选项（JSON）。"""
    try:
        conn.execute("ALTER TABLE devices ADD COLUMN lock_options TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass  # 列已存在








def _m027_persistent_device_state(conn: sqlite3.Connection) -> None:
    """为设备持久化同步新增列：音量锁定、工具栏配置、系统策略。"""
    for col, default in [
        ("volume_lock_json", "''"),
        ("toolbar_config_json", "''"),
        ("syspolicy_settings_json", "''"),
        ("input_lock_json", "''"),
        ("process_protection_json", "''"),
    ]:
        try:
            conn.execute(
                f"ALTER TABLE devices ADD COLUMN {col} TEXT NOT NULL DEFAULT {default}"
            )
        except sqlite3.OperationalError:
            pass  # 列已存在


def _m028_announce_board_upgrade(conn: sqlite3.Connection) -> None:
    """公告栏改造：announce_batches 加 visibility，announce_receipts 加 student 字段。"""
    # announce_batches 新增 visibility 列
    try:
        conn.execute(
            "ALTER TABLE announce_batches ADD COLUMN visibility TEXT NOT NULL DEFAULT 'visible'"
        )
    except sqlite3.OperationalError:
        pass  # 列已存在
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_announce_batches_visibility ON announce_batches(visibility)"
    )
    # announce_receipts 新增 student_id / student_name
    for col in ("student_id", "student_name"):
        try:
            conn.execute(
                f"ALTER TABLE announce_receipts ADD COLUMN {col} TEXT NOT NULL DEFAULT ''"
            )
        except sqlite3.OperationalError:
            pass  # 列已存在








def _m032_create_session_roster(conn: sqlite3.Connection) -> None:
    """课堂应到名册：开课时按 class_name 从 students 表快照，记录每位应到学生的状态。

    status:
        '' / 'auto'        — 无人工标记；由 session_bindings 自动判定（已签/未签）
        'absent'           — 手动标记缺勤
        'leave'            — 请假
        'late'             — 迟到
        'early_leave'      — 早退
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS session_roster (
            session_id INTEGER NOT NULL REFERENCES class_sessions(id) ON DELETE CASCADE,
            student_id TEXT NOT NULL,
            student_name TEXT DEFAULT '',
            student_class TEXT DEFAULT '',
            status TEXT DEFAULT '',
            note TEXT DEFAULT '',
            marked_by TEXT DEFAULT '',
            marked_at TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            PRIMARY KEY(session_id, student_id)
        );
        CREATE INDEX IF NOT EXISTS idx_session_roster_session ON session_roster(session_id);
        """
    )




def _m034_add_interaction_extras(conn: sqlite3.Connection) -> None:
    if not table_exists(conn, "classroom_interactions"):
        return
    if not table_has_column(conn, "classroom_interactions", "extras_json"):
        conn.execute("ALTER TABLE classroom_interactions ADD COLUMN extras_json TEXT NOT NULL DEFAULT '{}'")




def _m036_submissions_student_name_and_paths(conn: sqlite3.Connection) -> None:
    """为 file_submissions 补齐 student_name/student_id 快照、server_paths_json(多文件) 与 deleted_at(软删除)。"""
    if not table_exists(conn, "file_submissions"):
        return
    if not table_has_column(conn, "file_submissions", "student_id"):
        conn.execute("ALTER TABLE file_submissions ADD COLUMN student_id TEXT NOT NULL DEFAULT ''")
    if not table_has_column(conn, "file_submissions", "student_name"):
        conn.execute("ALTER TABLE file_submissions ADD COLUMN student_name TEXT NOT NULL DEFAULT ''")
    if not table_has_column(conn, "file_submissions", "server_paths_json"):
        conn.execute("ALTER TABLE file_submissions ADD COLUMN server_paths_json TEXT NOT NULL DEFAULT '[]'")
    if not table_has_column(conn, "file_submissions", "deleted_at"):
        conn.execute("ALTER TABLE file_submissions ADD COLUMN deleted_at TEXT NOT NULL DEFAULT ''")


def _m037_class_sessions_started_at(conn: sqlite3.Connection) -> None:
    """class_sessions 增加 started_at 列，记录"上课时间"（可由教师编辑，不动 created_at）。

    新行默认与 created_at 相同；历史行迁移时用 created_at 回填。
    """
    if not table_exists(conn, "class_sessions"):
        return
    if not table_has_column(conn, "class_sessions", "started_at"):
        conn.execute("ALTER TABLE class_sessions ADD COLUMN started_at TEXT DEFAULT ''")
        conn.execute("UPDATE class_sessions SET started_at=created_at WHERE started_at=''")
        conn.commit()


def _m039_students_created_by(conn: sqlite3.Connection) -> None:
    """学生表加 ``created_by`` 列,用于教师按"自己导入的"过滤。

    历史行 ``created_by=''`` → 在 scoping 下仅 admin 可见。
    新行由路由层在 upsert 时填入当前用户的 ``sub`` (用户名)。
    """
    if not table_exists(conn, "students"):
        return
    if not table_has_column(conn, "students", "created_by"):
        conn.execute("ALTER TABLE students ADD COLUMN created_by TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_students_created_by ON students(created_by)")
        conn.commit()


def _m038_teacher_allocation_tables(conn: sqlite3.Connection) -> None:
    """教师账号分配:班级↔教师 m:n + 教师↔功能授权 m:n。

    FK 仅声明,classroom.db 当前未启用 PRAGMA foreign_keys, 级联清理由 crud 显式处理。
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS group_teachers (
            group_id INTEGER NOT NULL,
            teacher_user_id INTEGER NOT NULL,
            assigned_at TEXT NOT NULL,
            assigned_by INTEGER,
            PRIMARY KEY (group_id, teacher_user_id),
            FOREIGN KEY (group_id) REFERENCES device_groups(id) ON DELETE CASCADE,
            FOREIGN KEY (teacher_user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_group_teachers_teacher ON group_teachers(teacher_user_id);
        CREATE INDEX IF NOT EXISTS idx_group_teachers_group ON group_teachers(group_id);

        CREATE TABLE IF NOT EXISTS user_features (
            user_id INTEGER NOT NULL,
            feature_key TEXT NOT NULL,
            granted_at TEXT NOT NULL,
            granted_by INTEGER,
            PRIMARY KEY (user_id, feature_key),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_user_features_user ON user_features(user_id);
        """
    )




def _m041_class_session_require_password(conn: sqlite3.Connection) -> None:
    """开课/预约多一个 ``require_password`` 开关。

    1 (默认) = 签到弹窗要求学号 + 密码 (老语义);
    0 = 仅学号,客户端隐藏密码框,服务端 ``student_checkin_bind`` 跳过密码校验。
    """
    if table_exists(conn, "class_sessions") and not table_has_column(conn, "class_sessions", "require_password"):
        conn.execute("ALTER TABLE class_sessions ADD COLUMN require_password INTEGER NOT NULL DEFAULT 1")
















def _m046_student_passwords(conn: sqlite3.Connection) -> None:
    """为 students 表补充密码列，供社区版课堂密码签到与学生账号管理使用。"""
    for col, ddl in (
        ("password_hash",
         "ALTER TABLE students ADD COLUMN password_hash TEXT NOT NULL DEFAULT ''"),
        ("password_set_at",
         "ALTER TABLE students ADD COLUMN password_set_at TEXT NOT NULL DEFAULT ''"),
        ("must_change_password",
         "ALTER TABLE students ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0"),
    ):
        if table_exists(conn, "students") and not table_has_column(conn, "students", col):
            conn.execute(ddl)


def _m049_desktop_lock_hotkey_block(conn: sqlite3.Connection) -> None:
    """持久化锁定到桌面 / 屏蔽系统热键状态,客户端重连时自动重发命令。

    旧版 ``/api/classroom/desktop-lock`` 和 ``/api/classroom/hotkey-block``
    只通过 ``send_command_nowait`` 下发命令,学生端重启即丢失,违反
    "可同步状态须落库 + sync provider 重连推送" 的约定。
    """
    for col, ddl in (
        ("desktop_lock",
         "ALTER TABLE devices ADD COLUMN desktop_lock INTEGER NOT NULL DEFAULT 0"),
        ("hotkey_block",
         "ALTER TABLE devices ADD COLUMN hotkey_block INTEGER NOT NULL DEFAULT 0"),
    ):
        if not table_has_column(conn, "devices", col):
            conn.execute(ddl)
















def _m057_student_class_memberships(conn: sqlite3.Connection) -> None:
    """学生多班级关系表 —— "主班 + 附加班" 模型。

    ``students.class_name`` 仍然是学生的"主班"（用于签到、点名等以主班归属
    为单位的场景）。新表 ``student_class_memberships`` 存"额外加入的班"，
    例如比赛班、兴趣小组。

    设计要点：
    - 主键 ``(student_id, class_name)`` —— 同一学生 + 同班只能有一行。
    - ``class_name`` 是字符串而非外键：班级在本系统里没有独立实体，
      它只是 ``students.class_name`` / ``device_groups.name`` 的字面值。
      所以"重命名一个班"需要同时更新此表（``rename_student_class`` 已包揽）。
    - 不预填历史数据：主班已经在 ``students.class_name``，无需复制；
      新表只装"额外的"班级关系。
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS student_class_memberships (
            student_id  TEXT NOT NULL,
            class_name  TEXT NOT NULL,
            created_at  TEXT NOT NULL,
            PRIMARY KEY (student_id, class_name)
        );
        CREATE INDEX IF NOT EXISTS idx_student_memberships_class
            ON student_class_memberships(class_name);
        CREATE INDEX IF NOT EXISTS idx_student_memberships_student
            ON student_class_memberships(student_id);
        """
    )


def _m058_auth_security(conn: sqlite3.Connection) -> None:
    """登录安全：动态口令 (TOTP) + 备份码 + 失败锁定 + 通行密钥 (Passkey) + 会话管理。

    设计要点：
    - ``user_totp`` 一对一持有用户的 TOTP secret（应用层 Fernet 加密后写入）。
    - ``user_backup_codes`` 一次性备份码（bcrypt-like hash）；消费后 used_at 落地。
    - ``login_failures`` 滚动失败窗口（按 (username, client_ip) 维度）；
      检测时按时间裁剪，不要全表扫描。
    - ``user_passkeys`` 存 WebAuthn 凭据；credential_id 全表唯一以便登录时反查用户。
    - ``trusted_devices`` 可信浏览器：保存的是浏览器 cookie token 的 hash，过期清理。
    - ``active_sessions`` 以 jti 作为主键；revoke 后命中即拒。

    所有表通过 ``IF NOT EXISTS`` 建，幂等重跑安全。
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS user_totp (
            user_id          INTEGER PRIMARY KEY,
            secret_enc       TEXT    NOT NULL,
            enabled          INTEGER NOT NULL DEFAULT 0,
            enrolled_at      TEXT    NOT NULL,
            last_used_at     TEXT    NOT NULL DEFAULT '',
            last_used_code   TEXT    NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS user_backup_codes (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER NOT NULL,
            code_hash  TEXT    NOT NULL,
            used_at    TEXT    NOT NULL DEFAULT '',
            UNIQUE(user_id, code_hash)
        );
        CREATE INDEX IF NOT EXISTS idx_user_backup_codes_user ON user_backup_codes(user_id);

        CREATE TABLE IF NOT EXISTS login_failures (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            username   TEXT    NOT NULL DEFAULT '',
            client_ip  TEXT    NOT NULL DEFAULT '',
            failed_at  TEXT    NOT NULL,
            reason     TEXT    NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_login_failures_user ON login_failures(username, failed_at);
        CREATE INDEX IF NOT EXISTS idx_login_failures_ip   ON login_failures(client_ip, failed_at);

        CREATE TABLE IF NOT EXISTS user_passkeys (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id         INTEGER NOT NULL,
            credential_id   BLOB    NOT NULL UNIQUE,
            public_key      BLOB    NOT NULL,
            sign_count      INTEGER NOT NULL DEFAULT 0,
            transports      TEXT    NOT NULL DEFAULT '',
            aaguid          TEXT    NOT NULL DEFAULT '',
            nickname        TEXT    NOT NULL DEFAULT '',
            created_at      TEXT    NOT NULL,
            last_used_at    TEXT    NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_user_passkeys_user ON user_passkeys(user_id);

        CREATE TABLE IF NOT EXISTS trusted_devices (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id             INTEGER NOT NULL,
            device_token_hash   TEXT    NOT NULL,
            user_agent          TEXT    NOT NULL DEFAULT '',
            client_ip           TEXT    NOT NULL DEFAULT '',
            created_at          TEXT    NOT NULL,
            expires_at          TEXT    NOT NULL,
            UNIQUE(user_id, device_token_hash)
        );
        CREATE INDEX IF NOT EXISTS idx_trusted_devices_user ON trusted_devices(user_id);
        CREATE INDEX IF NOT EXISTS idx_trusted_devices_expires ON trusted_devices(expires_at);

        CREATE TABLE IF NOT EXISTS active_sessions (
            jti          TEXT    PRIMARY KEY,
            user_id      INTEGER NOT NULL,
            issued_at    TEXT    NOT NULL,
            expires_at   TEXT    NOT NULL,
            last_seen    TEXT    NOT NULL DEFAULT '',
            client_ip    TEXT    NOT NULL DEFAULT '',
            user_agent   TEXT    NOT NULL DEFAULT '',
            revoked      INTEGER NOT NULL DEFAULT 0,
            revoked_at   TEXT    NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_active_sessions_user ON active_sessions(user_id);
        CREATE INDEX IF NOT EXISTS idx_active_sessions_expires ON active_sessions(expires_at);

        CREATE TABLE IF NOT EXISTS auth_webauthn_challenges (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            challenge    TEXT    NOT NULL UNIQUE,
            user_id      INTEGER NOT NULL DEFAULT 0,
            purpose      TEXT    NOT NULL,
            created_at   TEXT    NOT NULL,
            expires_at   TEXT    NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_webauthn_challenges_expires ON auth_webauthn_challenges(expires_at);
        """
    )




def _m060_submission_session_max_file_bytes(conn: sqlite3.Connection) -> None:
    """file_submission_sessions 增加 max_file_bytes 列（单文件上限，字节；0=继承全局默认）。"""
    if not table_exists(conn, "file_submission_sessions"):
        return
    if not table_has_column(conn, "file_submission_sessions", "max_file_bytes"):
        conn.execute(
            "ALTER TABLE file_submission_sessions ADD COLUMN max_file_bytes INTEGER NOT NULL DEFAULT 0"
        )


def _m061_outgoing_file_assets(conn: sqlite3.Connection) -> None:
    """下发文件资产目录（文件库）。

    每个上传/登记过的待下发文件作为一行可复用资产，按 (sha256, created_by) 去重：
    同一教师重复上传相同内容时直接复用已存在的 file_id（磁盘目录），无需重复占用空间，
    并支持"文件库"列表 + 删除 / 批量删除。

    与 file_dispatch_history（一次下发一行的操作流水/审计）相互独立——后者保留不动。
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS outgoing_file_assets (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id       TEXT    NOT NULL UNIQUE,          -- 磁盘目录名(uuid hex)，与 outgoing/{file_id} 对应
            sha256        TEXT    NOT NULL DEFAULT '',       -- 内容全量哈希（去重键）
            quick_key     TEXT    NOT NULL DEFAULT '',       -- size:头尾采样 快签名（浏览器秒检用，可空）
            filename      TEXT    NOT NULL DEFAULT '',       -- 首次上传的文件名（下发时可被 save_as 覆盖）
            size_bytes    INTEGER NOT NULL DEFAULT 0,
            content_type  TEXT    NOT NULL DEFAULT '',
            external_path TEXT    NOT NULL DEFAULT '',       -- 本机登记文件(不复制)；删除时仅解除登记不删源文件
            created_by    TEXT    NOT NULL DEFAULT '',       -- creator-scoping：教师只见自己的
            created_at    TEXT    NOT NULL,
            last_used_at  TEXT    NOT NULL DEFAULT '',       -- 最近一次被下发
            use_count     INTEGER NOT NULL DEFAULT 0         -- 累计下发次数
        );
        CREATE INDEX IF NOT EXISTS idx_ofa_sha_creator ON outgoing_file_assets(sha256, created_by);
        CREATE INDEX IF NOT EXISTS idx_ofa_created_by  ON outgoing_file_assets(created_by);
        CREATE INDEX IF NOT EXISTS idx_ofa_created_at  ON outgoing_file_assets(created_at);
        """
    )






def _m065_interaction_name_snapshot(conn: sqlite3.Connection) -> None:
    """课堂互动记录持久化学生姓名快照。

    原实现仅存 ``device_id``，姓名在查看详情时从「当前活跃课堂」的实时绑定
    （``get_device_binding_map``）解析。下课后活跃课堂关闭→绑定为空→回退成计算机名。
    本迁移在发起/响应时就把学生姓名快照写入：

    - ``classroom_interactions.target_bindings_json``：发起时的 {device_id: {student_id,
      student_name, student_class}} 快照，并在每次响应时增量合并。
    - ``classroom_interaction_responses`` 增 ``student_id/student_name/student_class``：
      响应（签到/投票/答题/抢答）发生时把当时绑定的学生身份固化到该行。
    """
    if table_exists(conn, "classroom_interactions"):
        if not table_has_column(conn, "classroom_interactions", "target_bindings_json"):
            conn.execute(
                "ALTER TABLE classroom_interactions ADD COLUMN target_bindings_json TEXT NOT NULL DEFAULT '{}'"
            )
    if table_exists(conn, "classroom_interaction_responses"):
        for col in ("student_id", "student_name", "student_class"):
            if not table_has_column(conn, "classroom_interaction_responses", col):
                conn.execute(
                    f"ALTER TABLE classroom_interaction_responses ADD COLUMN {col} TEXT NOT NULL DEFAULT ''"
                )




def _m067_student_login_logs(conn: sqlite3.Connection) -> None:
    """学生门户登录记录 + ``students.last_login_at`` 快照列。

    记录每次家长门户(/hw)登录尝试：成功/失败、是否经过密码校验、来源 IP / UA。
    ``created_by`` 冗余学生归属教师（取自 ``students.created_by``），让教师视图能按
    创建者过滤，admin 看全部。``students.last_login_at`` 冗余最近一次成功登录时间，
    供「学生 → 门户管理」页直接作为一列展示，免去 N+1 子查询。
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS student_login_logs (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id   TEXT    NOT NULL,
            student_name TEXT    NOT NULL DEFAULT '',
            class_name   TEXT    NOT NULL DEFAULT '',
            login_at     TEXT    NOT NULL,
            pwd_verified INTEGER NOT NULL DEFAULT 0,
            result       TEXT    NOT NULL DEFAULT 'success',
            client_ip    TEXT    NOT NULL DEFAULT '',
            user_agent   TEXT    NOT NULL DEFAULT '',
            created_by   TEXT    NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_student_login_logs_sid
            ON student_login_logs(student_id, login_at DESC);
        CREATE INDEX IF NOT EXISTS idx_student_login_logs_created_by
            ON student_login_logs(created_by);
        CREATE INDEX IF NOT EXISTS idx_student_login_logs_login_at
            ON student_login_logs(login_at DESC);
        """
    )
    if table_exists(conn, "students") and not table_has_column(conn, "students", "last_login_at"):
        conn.execute("ALTER TABLE students ADD COLUMN last_login_at TEXT NOT NULL DEFAULT ''")


def _m068_app_policy_three_layer(conn: sqlite3.Connection) -> None:
    """应用管控三层继承重构（对齐 NetGuard v2 的 global→group→device 模型）。

    1. ``classroom_app_policies`` / ``classroom_app_policy_keywords`` 升级：
       加 ``layer`` / ``target_id`` 三层定位 + ``match_type`` / ``match_value`` 匹配器
       （从只按 exe 文件名升级到 name/path/publisher/sha256/title 多维匹配）。
       保留 ``process_name`` 列回填 name 类型，老客户端仍可读旧字段（向后兼容）。
       存量行全部落 ``layer='global'`` / ``match_type='name'``。
    2. 新建 ``app_policy_enable_overrides``（镜像 netguard ``enable_overrides``）：
       三层"启用意图"开关，PK (layer,target_id)，NULL 表示继承上层。把原先存在
       ``classroom_app_policy_settings`` 里的全局 ``blacklist_enabled`` / ``whitelist_enabled``
       迁成 global 行。
    3. 清理悬空的 ``push_on_connect*`` 设置（声明式模型不再有"开机自启"开关），
       新增 ``policy_version`` 原子版本（镜像 netguard ``rules_version``）。

    全程用 ``table_has_column`` 守卫保证幂等可重跑。
    """
    now = _now_iso()

    # --- 1a. classroom_app_policies rebuild ---
    if table_exists(conn, "classroom_app_policies") and not table_has_column(
        conn, "classroom_app_policies", "layer"
    ):
        conn.executescript(
            """
            CREATE TABLE classroom_app_policies_v2 (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                match_type    TEXT NOT NULL DEFAULT 'name',
                match_value   TEXT NOT NULL,
                process_name  TEXT NOT NULL DEFAULT '',
                policy_type   TEXT NOT NULL,
                layer         TEXT NOT NULL DEFAULT 'global',
                target_id     TEXT NOT NULL DEFAULT '',
                enabled       INTEGER NOT NULL DEFAULT 1,
                auto_start    INTEGER NOT NULL DEFAULT 0,
                start_command TEXT NOT NULL DEFAULT '',
                note          TEXT NOT NULL DEFAULT '',
                created_by    TEXT NOT NULL DEFAULT '',
                created_at    TEXT NOT NULL,
                updated_at    TEXT NOT NULL,
                UNIQUE(layer, target_id, match_type, match_value)
            );
            INSERT INTO classroom_app_policies_v2
                (match_type, match_value, process_name, policy_type, layer, target_id,
                 enabled, auto_start, start_command, created_at, updated_at)
                SELECT 'name', process_name, process_name, policy_type, 'global', '',
                       enabled, auto_start, start_command, created_at, updated_at
                FROM classroom_app_policies;
            DROP TABLE classroom_app_policies;
            ALTER TABLE classroom_app_policies_v2 RENAME TO classroom_app_policies;
            CREATE INDEX IF NOT EXISTS idx_capolicy_layer ON classroom_app_policies(layer, target_id);
            CREATE INDEX IF NOT EXISTS idx_capolicy_type ON classroom_app_policies(policy_type);
            CREATE INDEX IF NOT EXISTS idx_capolicy_creator ON classroom_app_policies(created_by);
            """
        )

    # --- 1b. classroom_app_policy_keywords rebuild ---
    if table_exists(conn, "classroom_app_policy_keywords") and not table_has_column(
        conn, "classroom_app_policy_keywords", "layer"
    ):
        conn.executescript(
            """
            CREATE TABLE classroom_app_policy_keywords_v2 (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                keyword     TEXT NOT NULL,
                match_type  TEXT NOT NULL DEFAULT 'name',
                layer       TEXT NOT NULL DEFAULT 'global',
                target_id   TEXT NOT NULL DEFAULT '',
                enabled     INTEGER NOT NULL DEFAULT 1,
                note        TEXT NOT NULL DEFAULT '',
                created_by  TEXT NOT NULL DEFAULT '',
                created_at  TEXT NOT NULL DEFAULT '',
                updated_at  TEXT NOT NULL DEFAULT '',
                UNIQUE(layer, target_id, keyword)
            );
            INSERT INTO classroom_app_policy_keywords_v2
                (keyword, match_type, layer, target_id, enabled, created_at, updated_at)
                SELECT keyword, 'name', 'global', '', enabled, created_at, updated_at
                FROM classroom_app_policy_keywords;
            DROP TABLE classroom_app_policy_keywords;
            ALTER TABLE classroom_app_policy_keywords_v2 RENAME TO classroom_app_policy_keywords;
            CREATE INDEX IF NOT EXISTS idx_capkw_layer ON classroom_app_policy_keywords(layer, target_id);
            CREATE INDEX IF NOT EXISTS idx_capkw_enabled ON classroom_app_policy_keywords(enabled);
            """
        )

    # --- 2. app_policy_enable_overrides (三层启用意图开关) ---
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS app_policy_enable_overrides (
            layer             TEXT NOT NULL,
            target_id         TEXT NOT NULL DEFAULT '',
            blacklist_enabled INTEGER,
            whitelist_enabled INTEGER,
            updated_at        TEXT NOT NULL,
            updated_by        TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (layer, target_id)
        );
        CREATE INDEX IF NOT EXISTS idx_app_policy_enable_layer ON app_policy_enable_overrides(layer);
        """
    )

    # 把旧的全局 blacklist_enabled / whitelist_enabled 设置迁成 global override 行
    if table_exists(conn, "classroom_app_policy_settings"):
        def _setting(key: str, default: str) -> str:
            row = conn.execute(
                "SELECT value FROM classroom_app_policy_settings WHERE key=?", (key,)
            ).fetchone()
            return str(row["value"]) if row else default

        bl = 1 if _setting("blacklist_enabled", "1") != "0" else 0
        wl = 1 if _setting("whitelist_enabled", "0") == "1" else 0
        conn.execute(
            "INSERT OR IGNORE INTO app_policy_enable_overrides"
            "(layer, target_id, blacklist_enabled, whitelist_enabled, updated_at, updated_by) "
            "VALUES ('global', '', ?, ?, ?, 'migration')",
            (bl, wl, now),
        )

        # --- 3. 清理悬空的 push_on_connect* 设置（声明式模型不再有"开机自启"开关）。
        # blacklist_enabled / whitelist_enabled 暂留 settings 表（阶段1 的 mode 端点仍读写），
        # 已同时种到 app_policy_enable_overrides 的 global 行，供阶段2 切换为分层启用意图。
        conn.execute(
            "DELETE FROM classroom_app_policy_settings WHERE key IN "
            "('push_on_connect', 'push_on_connect_guardian', 'push_on_connect_guardian_interval')"
        )
        # policy_version：声明式原子版本（镜像 netguard rules_version）
        conn.execute(
            "INSERT OR IGNORE INTO classroom_app_policy_settings(key, value, updated_at) VALUES(?, ?, ?)",
            ("policy_version", "0", now),
        )
        # 守护检测间隔保留为全局设置（默认 5 秒）
        conn.execute(
            "INSERT OR IGNORE INTO classroom_app_policy_settings(key, value, updated_at) VALUES(?, ?, ?)",
            ("guardian_interval_sec", "5", now),
        )


def _m069_backfill_class_device_groups(conn: sqlite3.Connection) -> None:
    """名称联动：为已有的学生班级名补建同名设备分组，使「学生管理」与「课堂控制」
    两边的班级列表一致（此后由 crud._ensure_group_by_name 在写入时保持同步）。

    来源：``students.class_name`` 与 ``student_class_memberships.class_name``。
    设备分组名约束 1-64 且唯一：超长跳过，已存在则 INSERT OR IGNORE 忽略。
    """
    if not table_exists(conn, "device_groups"):
        return
    names: set[str] = set()
    for tbl, col in (("students", "class_name"), ("student_class_memberships", "class_name")):
        if not table_exists(conn, tbl):
            continue
        try:
            rows = conn.execute(
                f"SELECT DISTINCT TRIM({col}) AS c FROM {tbl} WHERE TRIM(COALESCE({col},'')) <> ''"
            ).fetchall()
        except sqlite3.OperationalError:
            continue
        for r in rows:
            v = str(r["c"] or "").strip()
            if v and len(v) <= 64:
                names.add(v)
    if not names:
        return
    now = _now_iso()
    for name in names:
        conn.execute(
            "INSERT OR IGNORE INTO device_groups(name, created_at, updated_at) VALUES(?,?,?)",
            (name, now, now),
        )


def _m070_teacher_url_bookmarks(conn: sqlite3.Connection) -> None:
    """教师网址库（收藏夹）：按老师账号隔离的常用网址，供仪表盘「打开网页」一键推送。

    creator-scoped：``created_by`` 存用户名，teacher 只看自己，admin 看全部
    （见 server/scoping.py）。
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS teacher_url_bookmarks (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            title         TEXT    NOT NULL DEFAULT '',
            url           TEXT    NOT NULL,
            category      TEXT    NOT NULL DEFAULT '常用',
            icon_url      TEXT    NOT NULL DEFAULT '',
            sort_order    INTEGER NOT NULL DEFAULT 0,
            use_count     INTEGER NOT NULL DEFAULT 0,
            last_used_at  TEXT    NOT NULL DEFAULT '',
            created_by    TEXT    NOT NULL DEFAULT '',
            created_at    TEXT    NOT NULL,
            updated_at    TEXT    NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_url_bookmarks_created_by
            ON teacher_url_bookmarks(created_by);
        """
    )


def _m071_devices_lan_ip(conn: sqlite3.Connection) -> None:
    """设备主网卡局域网 IPv4。

    ``devices.ip`` 是 WS 连接来源地址（双连接架构下，远程连接拿到的是公网/NAT
    地址，不可靠）。客户端注册时另行上报主网卡 IPv4，服务端据此按 /24 网段分组，
    用于 P2P 中继文件分发的就近 relay 选举。缺失时回退到 ``ip``。
    """
    if not table_has_column(conn, "devices", "lan_ip"):
        conn.execute("ALTER TABLE devices ADD COLUMN lan_ip TEXT NOT NULL DEFAULT ''")


def _m072_client_audit_logs_url_and_index(conn: sqlite3.Connection) -> None:
    """NetGuard 审计日志改为客户端自动增量上报、服务端缓存（不再实时拉取在线设备）。

    ``client_audit_logs`` 自 v10 起已存在但从未被写入。现客户端 netguard 模块周期性
    把本地 ``audit_log`` 新增行推到服务端，服务端落到此表，供「查询日志」与「数据大屏」
    离线查询。
    - 补 ``url`` 列：客户端 HTTP 审计含完整 URL，查询日志页要展示（原表只有 domain）。
    - 补复合索引 ``(device_id, ts)``：大屏按设备+时间范围聚合查询的主路径。
    """
    if not table_has_column(conn, "client_audit_logs", "url"):
        conn.execute("ALTER TABLE client_audit_logs ADD COLUMN url TEXT NOT NULL DEFAULT ''")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_cal_device_ts ON client_audit_logs(device_id, ts)"
    )






def _m075_session_makeup_links(conn: sqlite3.Connection) -> None:
    """补课关联表：记录"某生在 makeup_session 补了 original_session 那节漏课"。

    - 一次补课关联多节漏课 = 同一 (makeup_session_id, student_id) 多行。
    - UNIQUE(student_id, original_session_id)：每节漏课只被补一次。
    - 原课"已补"标注完全派生自本表，不写原课任何字段。
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS session_makeup_links (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id          TEXT    NOT NULL,
            makeup_session_id   INTEGER NOT NULL,
            original_session_id INTEGER NOT NULL,
            created_by          TEXT    NOT NULL DEFAULT '',
            note                TEXT    NOT NULL DEFAULT '',
            created_at          TEXT    NOT NULL,
            UNIQUE(student_id, original_session_id)
        );
        CREATE INDEX IF NOT EXISTS idx_makeup_links_makeup
            ON session_makeup_links(makeup_session_id, student_id);
        CREATE INDEX IF NOT EXISTS idx_makeup_links_original
            ON session_makeup_links(original_session_id);
        CREATE INDEX IF NOT EXISTS idx_makeup_links_student
            ON session_makeup_links(student_id);
        """
    )




























def _m089_session_roster_is_temp(conn: sqlite3.Connection) -> None:
    """名册临时占位学员标记：is_temp=1 的行是教师手动添加的占位学生
    （不在 students 学生库中，伪学号 tmp_xxxxxxxx），只存在于该课堂名册，
    不污染任何班级的学生名单。"""
    if not table_has_column(conn, "session_roster", "is_temp"):
        conn.execute("ALTER TABLE session_roster ADD COLUMN is_temp INTEGER NOT NULL DEFAULT 0")




def _m091_multi_class_names(conn: sqlite3.Connection) -> None:
    """并班上课：排课规则/课次/课堂会话支持多个班级（JSON ["一班","二班"]）。

    class_name 列保留为「、」连接的展示串（客户端弹窗/列表/快照消费者不感知多班）；
    class_names 为空串/空列表的旧行读取时回退到单值 class_name。
    """
    for table in ("class_sessions",):
        if table_exists(conn, table) and not table_has_column(conn, table, "class_names"):
            conn.execute(
                f"ALTER TABLE {table} ADD COLUMN class_names TEXT NOT NULL DEFAULT ''"
            )


def _m092_bigscreen_and_user_prefs(conn: sqlite3.Connection) -> None:
    """教室大屏:devices.is_bigscreen 标志 + 通用每用户偏好表 user_prefs。

    is_bigscreen=1 的设备是教师辅助教学工具:范围展开类指令统一排除,
    显式指定 device_id 时照常放行(spec 2026-07-11-bigscreen)。
    """
    if not table_has_column(conn, "devices", "is_bigscreen"):
        conn.execute("ALTER TABLE devices ADD COLUMN is_bigscreen INTEGER NOT NULL DEFAULT 0")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS user_prefs (
            user_id    INTEGER NOT NULL,
            pref_key   TEXT NOT NULL,
            pref_value TEXT NOT NULL DEFAULT '',
            updated_at TEXT,
            PRIMARY KEY (user_id, pref_key)
        );
        """
    )




def _m094_file_control(conn: sqlite3.Connection) -> None:
    """文件管控：锁强度 level + 拦截规则/例外目录（三层作用域）。"""
    conn.execute(
        "ALTER TABLE file_management_locks ADD COLUMN level TEXT NOT NULL DEFAULT 'readonly'"
    )
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS file_intercept_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rule_type TEXT NOT NULL,              -- 'ext' | 'keyword'
            pattern TEXT NOT NULL,
            layer TEXT NOT NULL,                  -- 'global' | 'group' | 'device'
            target_id TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            note TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_intercept_rules_layer
            ON file_intercept_rules(layer, target_id);

        CREATE TABLE IF NOT EXISTS file_intercept_exceptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dir_path TEXT NOT NULL,
            layer TEXT NOT NULL,
            target_id TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            note TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_intercept_exc_layer
            ON file_intercept_exceptions(layer, target_id);
        """
    )














def _m101_random_pick_rounds(conn: sqlite3.Connection) -> None:
    """随机选人「一轮制」状态:按教师记录本轮花名册与已抽中名单。

    pool_json   = 本轮目标 device_id 快照(轮首固定,学生中途上下线不改名单)
    picked_json = 本轮已抽中 device_id(有序)。历史抽中记录本身在
    classroom_interactions.options_json,本表只是进行中一轮的临时状态。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS random_pick_rounds (
            teacher     TEXT PRIMARY KEY,
            round_no    INTEGER NOT NULL DEFAULT 1,
            pool_json   TEXT NOT NULL DEFAULT '[]',
            picked_json TEXT NOT NULL DEFAULT '[]',
            updated_at  TEXT NOT NULL DEFAULT ''
        )
        """
    )


def _m102_whiteboards(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS whiteboards (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        document TEXT NOT NULL,
        revision INTEGER NOT NULL DEFAULT 1,
        created_by TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        last_request_id TEXT NOT NULL,
        last_request_hash TEXT NOT NULL,
        deleted_at TEXT NOT NULL DEFAULT ''
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_whiteboards_created_by ON whiteboards(created_by, updated_at)")


def _m103_whiteboard_shares(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS whiteboard_shares (
        id TEXT PRIMARY KEY, board_id TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
        issuer_id INTEGER NOT NULL, issuer_name TEXT NOT NULL,
        mode TEXT NOT NULL, snapshot TEXT NOT NULL, revision INTEGER NOT NULL,
        created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_whiteboard_shares_board ON whiteboard_shares(board_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_whiteboard_shares_expiry ON whiteboard_shares(expires_at)")


def _m104_whiteboard_rooms(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS whiteboard_rooms (
            id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL, owner_name TEXT NOT NULL,
            source_id TEXT NOT NULL, document TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 0, closed INTEGER NOT NULL DEFAULT 0,
            invite_hash TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_whiteboard_rooms_owner ON whiteboard_rooms(owner_name);
        CREATE TABLE IF NOT EXISTS whiteboard_participants (
            id TEXT PRIMARY KEY, room_id TEXT NOT NULL, token_hash TEXT NOT NULL,
            name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created_at INTEGER NOT NULL,
            UNIQUE(room_id, token_hash)
        );
        CREATE TABLE IF NOT EXISTS whiteboard_room_ops (
            room_id TEXT NOT NULL, seq INTEGER NOT NULL, actor TEXT NOT NULL, op_id TEXT NOT NULL,
            request_hash TEXT NOT NULL, payload TEXT NOT NULL, kind TEXT NOT NULL, stroke_id TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(room_id,seq), UNIQUE(room_id,actor,op_id)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_whiteboard_room_stroke ON whiteboard_room_ops(room_id,stroke_id) WHERE kind='add';
    """)


def _m105_whiteboard_room_class_session(conn: sqlite3.Connection) -> None:
    for name, definition in (
        ('class_session_id', 'INTEGER'),
        ('class_title', "TEXT NOT NULL DEFAULT ''"),
        ('class_created_at', "TEXT NOT NULL DEFAULT ''"),
        ('close_reason', "TEXT NOT NULL DEFAULT ''"),
    ):
        if not table_has_column(conn, 'whiteboard_rooms', name):
            conn.execute(f'ALTER TABLE whiteboard_rooms ADD COLUMN {name} {definition}')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_whiteboard_rooms_class ON whiteboard_rooms(class_session_id)')
    # All end paths (manual, scheduled and lazy expiry) change the same row.
    # Close atomically with that change, retaining the final document for export.
    conn.execute("""CREATE TRIGGER IF NOT EXISTS whiteboard_class_ended
        AFTER UPDATE OF status ON class_sessions WHEN NEW.status IS NOT 'active'
        BEGIN
            UPDATE whiteboard_rooms SET closed=1,enabled=0,invite_hash='',close_reason='class_ended'
            WHERE class_session_id=NEW.id AND closed=0;
        END""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS whiteboard_class_deleted
        AFTER DELETE ON class_sessions
        BEGIN
            UPDATE whiteboard_rooms SET closed=1,enabled=0,invite_hash='',close_reason='class_deleted'
            WHERE class_session_id=OLD.id AND closed=0;
        END""")






















def _m115_sync_log_receipt_index(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sync_logs_module_action_id "
        "ON sync_logs(module, action, id DESC)"
    )


def _m116_class_session_owner(conn: sqlite3.Connection) -> None:
    """Freeze today's resolvable legacy ownership once, including schedule sources.

    Older rename history is unavailable; this preserves current access, not a
    reconstruction of historical ownership. Never repeat username backfills.
    """
    for table, column, owner_expr in (
        ("class_sessions", "created_by_user_id", "created_by"),
    ):
        if not table_exists(conn, table) or table_has_column(conn, table, column):
            continue
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER")
        conn.execute(
            f"UPDATE {table} SET {column}=(SELECT id FROM users WHERE users.username={owner_expr}) "
            f"WHERE TRIM(COALESCE({owner_expr},''))<>''"
        )
        conn.execute(f"CREATE INDEX idx_{table}_owner_id ON {table}({column},id)")

    if table_exists(conn, "class_sessions") and not table_has_column(conn, "class_sessions", "expires_at_utc"):
        # Historical wall times retain their explicit fallback; never guess UTC.
        conn.execute("ALTER TABLE class_sessions ADD COLUMN expires_at_utc TEXT NOT NULL DEFAULT ''")


def _m117_checkin_events_and_session_keys(conn: sqlite3.Connection) -> None:
    """社区版签到事件凭证表与课堂会话幂等键列。"""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS class_checkin_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, server_instance_id TEXT NOT NULL,
            session_id INTEGER NOT NULL, student_id TEXT NOT NULL, device_id TEXT NOT NULL,
            source TEXT NOT NULL CHECK(source IN ('client','teacher_proxy','makeup')),
            occurred_at_utc TEXT NOT NULL, evidence_version INTEGER NOT NULL,
            UNIQUE(server_instance_id,session_id,student_id,source))"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_checkin_events_session "
        "ON class_checkin_events(server_instance_id,session_id,id)"
    )
    for column in ("request_key", "request_hash", "server_instance_id"):
        if table_exists(conn, "class_sessions") and not table_has_column(conn, "class_sessions", column):
            conn.execute(f"ALTER TABLE class_sessions ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
    conn.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_class_sessions_request_key
        ON class_sessions(created_by_user_id,server_instance_id,request_key) WHERE request_key<>''"""
    )




def _m118_checkin_evidence(conn):
    # Historical sessions remain incomplete, regardless of later re-checkins.
    conn.execute("ALTER TABLE class_sessions ADD COLUMN checkin_evidence_complete INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE class_sessions ADD COLUMN checkin_evidence_started_at TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE devices ADD COLUMN classroom_binding_revision INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE session_bindings ADD COLUMN binding_revision INTEGER NOT NULL DEFAULT 0")
    conn.execute("CREATE TABLE classroom_binding_revisions (device_id TEXT PRIMARY KEY, revision INTEGER NOT NULL CHECK(revision>=0))")
    conn.execute("""INSERT INTO classroom_binding_revisions(device_id,revision)
        SELECT DISTINCT b.device_id,1 FROM session_bindings b JOIN class_sessions s ON s.id=b.session_id
        WHERE b.unbound_at='' AND s.status='active' AND b.device_id<>''""")
    conn.execute("""UPDATE devices SET classroom_binding_revision=COALESCE(
        (SELECT revision FROM classroom_binding_revisions r WHERE r.device_id=devices.id),0)""")
    conn.execute("""UPDATE session_bindings SET binding_revision=1 WHERE unbound_at=''
        AND session_id IN (SELECT id FROM class_sessions WHERE status='active') AND device_id<>''""")




















def _m129_devices_wol(conn: sqlite3.Connection) -> None:
    """网络唤醒(WOL)目标:客户端上报的网卡 MAC/IP/掩码 JSON 数组。"""
    if not table_has_column(conn, "devices", "wol_targets"):
        conn.execute("ALTER TABLE devices ADD COLUMN wol_targets TEXT NOT NULL DEFAULT ''")






def _m131_file_control_enable_overrides(conn: sqlite3.Connection) -> None:
    """文件管控三层开关表 + 版本元数据表。

    存量默认 global enabled=1，保证已配置拦截规则的升级首日行为不变。
    """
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




def _m133_classroom_checkin_enhancements(conn: sqlite3.Connection) -> None:
    """课堂签到增强：迟到阈值、强制全屏签到与豁免、暗号/九宫格验证、签退与自动早退。"""
    session_cols = [
        ("checkin_mode", "TEXT NOT NULL DEFAULT ''"),
        ("checkin_secret", "TEXT NOT NULL DEFAULT ''"),
        ("late_after_min", "INTEGER NOT NULL DEFAULT 0"),
        ("force_checkin", "INTEGER NOT NULL DEFAULT 0"),
        ("force_topmost_interval_sec", "INTEGER NOT NULL DEFAULT 3"),
        ("force_exempt_device_ids_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("force_emergency_code", "TEXT NOT NULL DEFAULT ''"),
        ("checkout_enabled", "INTEGER NOT NULL DEFAULT 0"),
        ("checkout_trigger", "TEXT NOT NULL DEFAULT 'manual'"),
        ("checkout_before_end_min", "INTEGER NOT NULL DEFAULT 5"),
        ("checkout_mode", "TEXT NOT NULL DEFAULT 'button'"),
        ("checkout_secret", "TEXT NOT NULL DEFAULT ''"),
        ("checkout_force", "INTEGER NOT NULL DEFAULT 0"),
        ("checkout_status", "TEXT NOT NULL DEFAULT 'none'"),
        ("checkout_started_at", "TEXT NOT NULL DEFAULT ''"),
        ("checkout_closed_at", "TEXT NOT NULL DEFAULT ''"),
    ]
    for col, ddl in session_cols:
        if not table_has_column(conn, "class_sessions", col):
            conn.execute(f"ALTER TABLE class_sessions ADD COLUMN {col} {ddl}")

    schedule_cols = [
        ("checkin_mode", "TEXT NOT NULL DEFAULT ''"),
        ("checkin_secret", "TEXT NOT NULL DEFAULT ''"),
        ("late_after_min", "INTEGER NOT NULL DEFAULT 0"),
        ("force_checkin", "INTEGER NOT NULL DEFAULT 0"),
        ("force_topmost_interval_sec", "INTEGER NOT NULL DEFAULT 3"),
        ("force_emergency_code", "TEXT NOT NULL DEFAULT ''"),
        ("checkout_enabled", "INTEGER NOT NULL DEFAULT 0"),
        ("checkout_trigger", "TEXT NOT NULL DEFAULT 'manual'"),
        ("checkout_before_end_min", "INTEGER NOT NULL DEFAULT 5"),
        ("checkout_mode", "TEXT NOT NULL DEFAULT 'button'"),
        ("checkout_secret", "TEXT NOT NULL DEFAULT ''"),
        ("checkout_force", "INTEGER NOT NULL DEFAULT 0"),
    ]
    if table_exists(conn, "class_session_schedules"):
        for col, ddl in schedule_cols:
            if not table_has_column(conn, "class_session_schedules", col):
                conn.execute(f"ALTER TABLE class_session_schedules ADD COLUMN {col} {ddl}")

    binding_cols = [
        ("checked_out_at", "TEXT NOT NULL DEFAULT ''"),
        ("checkout_by", "TEXT NOT NULL DEFAULT ''"),
        ("checkout_method", "TEXT NOT NULL DEFAULT ''"),
    ]
    for col, ddl in binding_cols:
        if not table_has_column(conn, "session_bindings", col):
            conn.execute(f"ALTER TABLE session_bindings ADD COLUMN {col} {ddl}")














def _m140_student_stable_identity_and_auth_version(conn: sqlite3.Connection) -> None:
    """为 students 表补充不可复用的稳定账户标识 account_uid 与认证版本 auth_version。"""
    if not table_exists(conn, "students"):
        return
    if not table_has_column(conn, "students", "account_uid"):
        conn.execute("ALTER TABLE students ADD COLUMN account_uid TEXT NOT NULL DEFAULT ''")
    if not table_has_column(conn, "students", "auth_version"):
        conn.execute("ALTER TABLE students ADD COLUMN auth_version INTEGER NOT NULL DEFAULT 1")
    rows = conn.execute(
        "SELECT student_id FROM students WHERE account_uid IS NULL OR account_uid = ''"
    ).fetchall()
    for row in rows:
        sid = row["student_id"] if isinstance(row, sqlite3.Row) else row[0]
        conn.execute(
            "UPDATE students SET account_uid=? WHERE student_id=?",
            (uuid.uuid4().hex, sid),
        )
    conn.execute("UPDATE students SET auth_version=1 WHERE auth_version IS NULL OR auth_version < 1")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_students_account_uid "
        "ON students(account_uid) WHERE account_uid != ''"
    )








def _m144_admin_notifications(conn: sqlite3.Connection) -> None:
    """管理端全局通知中心近 7 天历史表与按用户隔离的已读/清空水位。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS admin_notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            severity TEXT NOT NULL DEFAULT 'info',
            title TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT '',
            device_id TEXT NOT NULL DEFAULT '',
            device_name TEXT NOT NULL DEFAULT '',
            event_id INTEGER,
            resource TEXT NOT NULL DEFAULT '',
            target_username TEXT NOT NULL DEFAULT '',
            admin_only INTEGER NOT NULL DEFAULT 0,
            required_feature TEXT NOT NULL DEFAULT '',
            route_json TEXT NOT NULL DEFAULT '',
            meta_json TEXT NOT NULL DEFAULT '',
            created_at_ms INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_admin_notifications_created_at
            ON admin_notifications(created_at_ms DESC);
        CREATE INDEX IF NOT EXISTS idx_admin_notifications_kind_created
            ON admin_notifications(kind, created_at_ms DESC);

        CREATE TABLE IF NOT EXISTS admin_notification_user_state (
            user_id INTEGER PRIMARY KEY,
            cleared_before_id INTEGER NOT NULL DEFAULT 0,
            read_all_before_id INTEGER NOT NULL DEFAULT 0,
            cleared_before_ms INTEGER NOT NULL DEFAULT 0,
            read_all_before_ms INTEGER NOT NULL DEFAULT 0,
            updated_at_ms INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS admin_notification_reads (
            user_id INTEGER NOT NULL,
            notification_id INTEGER NOT NULL,
            read_at_ms INTEGER NOT NULL,
            PRIMARY KEY (user_id, notification_id)
        );
        CREATE INDEX IF NOT EXISTS idx_admin_notification_reads_uid
            ON admin_notification_reads(user_id);
        """
    )










CLASSROOM_MIGRATIONS = [
    MigrationScript(version=1, name='create_base_tables', apply=_m001_create_tables),
    MigrationScript(version=2, name='users_must_change_password', apply=_m002_add_users_must_change_password),
    MigrationScript(version=3, name='devices_group_id_and_legacy_group_migration', apply=_m003_add_devices_group_and_migrate),
    MigrationScript(version=4, name='audit_logs_extra_columns', apply=_m004_add_audit_columns),
    MigrationScript(version=5, name='classroom_policy_extra_columns', apply=_m005_add_policy_columns),
    MigrationScript(version=6, name='classroom_interaction_sessions_and_responses', apply=_m006_create_interaction_tables),
    MigrationScript(version=8, name='byod_rollcall_tables', apply=_m008_create_byod_rollcall_tables),
    MigrationScript(version=9, name='announce_batches_targets_receipts', apply=_m009_create_announce_tables),
    MigrationScript(version=10, name='client_audit_logs', apply=_m010_create_client_audit_logs),
    MigrationScript(version=12, name='temp_allow_rules', apply=_m012_create_temp_allow_rules),
    MigrationScript(version=15, name='file_dispatch_history', apply=_m015_create_file_dispatch_history),
    MigrationScript(version=16, name='file_management_tables', apply=_m016_create_file_management_tables),
    MigrationScript(version=17, name='app_policy_redesign', apply=_m017_app_policy_redesign),
    MigrationScript(version=18, name='class_session_and_bindings', apply=_m018_create_class_session_tables),
    MigrationScript(version=19, name='pending_device_commands', apply=_m019_create_pending_device_commands),
    MigrationScript(version=20, name='lock_state_and_dispatch_tracking', apply=_m020_lock_state_and_dispatch_tracking),
    MigrationScript(version=21, name='keyword_blocking_and_whitelist_mode', apply=_m021_keyword_blocking_and_whitelist_mode),
    MigrationScript(version=23, name='lock_options', apply=_m023_lock_options),
    MigrationScript(version=27, name='persistent_device_state', apply=_m027_persistent_device_state),
    MigrationScript(version=28, name='announce_board_upgrade', apply=_m028_announce_board_upgrade),
    MigrationScript(version=32, name='session_roster', apply=_m032_create_session_roster),
    MigrationScript(version=34, name='classroom_interactions_extras_json', apply=_m034_add_interaction_extras),
    MigrationScript(version=36, name='submissions_student_name_and_paths', apply=_m036_submissions_student_name_and_paths),
    MigrationScript(version=37, name='class_sessions_started_at', apply=_m037_class_sessions_started_at),
    MigrationScript(version=38, name='teacher_allocation_tables', apply=_m038_teacher_allocation_tables),
    MigrationScript(version=39, name='students_created_by', apply=_m039_students_created_by),
    MigrationScript(version=41, name='class_session_require_password', apply=_m041_class_session_require_password),
    MigrationScript(version=46, name='student_passwords', apply=_m046_student_passwords),
    MigrationScript(version=49, name='desktop_lock_hotkey_block', apply=_m049_desktop_lock_hotkey_block),
    MigrationScript(version=57, name='student_class_memberships', apply=_m057_student_class_memberships),
    MigrationScript(version=58, name='auth_security_mfa_passkey_sessions', apply=_m058_auth_security),
    MigrationScript(version=60, name='submission_session_max_file_bytes', apply=_m060_submission_session_max_file_bytes),
    MigrationScript(version=61, name='outgoing_file_assets', apply=_m061_outgoing_file_assets),
    MigrationScript(version=65, name='interaction_name_snapshot', apply=_m065_interaction_name_snapshot),
    MigrationScript(version=67, name='student_login_logs', apply=_m067_student_login_logs),
    MigrationScript(version=68, name='app_policy_three_layer', apply=_m068_app_policy_three_layer),
    MigrationScript(version=69, name='backfill_class_device_groups', apply=_m069_backfill_class_device_groups),
    MigrationScript(version=70, name='teacher_url_bookmarks', apply=_m070_teacher_url_bookmarks),
    MigrationScript(version=71, name='devices_lan_ip', apply=_m071_devices_lan_ip),
    MigrationScript(version=72, name='client_audit_logs_url_and_index', apply=_m072_client_audit_logs_url_and_index),
    MigrationScript(version=75, name='session_makeup_links', apply=_m075_session_makeup_links),
    MigrationScript(version=89, name='session_roster_is_temp', apply=_m089_session_roster_is_temp),
    MigrationScript(version=91, name='multi_class_names', apply=_m091_multi_class_names),
    MigrationScript(version=92, name='bigscreen_and_user_prefs', apply=_m092_bigscreen_and_user_prefs),
    MigrationScript(version=94, name='file_control', apply=_m094_file_control),
    MigrationScript(version=101, name='random_pick_rounds', apply=_m101_random_pick_rounds),
    MigrationScript(version=102, name='whiteboards', apply=_m102_whiteboards),
    MigrationScript(version=103, name='whiteboard_shares', apply=_m103_whiteboard_shares),
    MigrationScript(version=104, name='whiteboard_rooms', apply=_m104_whiteboard_rooms),
    MigrationScript(version=105, name='whiteboard_room_class_session', apply=_m105_whiteboard_room_class_session),
    MigrationScript(version=115, name='sync_log_receipt_index', apply=_m115_sync_log_receipt_index),
    MigrationScript(version=116, name='class_session_owner', apply=_m116_class_session_owner),
    MigrationScript(version=117, name='checkin_events_and_session_keys', apply=_m117_checkin_events_and_session_keys),
    MigrationScript(version=118, name='checkin_evidence', apply=_m118_checkin_evidence),
    MigrationScript(version=129, name='devices_wol', apply=_m129_devices_wol),
    MigrationScript(version=131, name='file_control_enable_overrides', apply=_m131_file_control_enable_overrides),
    MigrationScript(version=133, name='classroom_checkin_enhancements', apply=_m133_classroom_checkin_enhancements),
    MigrationScript(version=140, name='student_stable_identity_and_auth_version', apply=_m140_student_stable_identity_and_auth_version),
    MigrationScript(version=144, name='admin_notifications', apply=_m144_admin_notifications),
]


def migrate_classroom_db(
    db_path: Path,
    connect_func: Optional[Callable[..., sqlite3.Connection]] = None,
) -> MigrationResult:
    return run_sqlite_migrations(
        db_name="classroom",
        db_path=db_path,
        scripts=CLASSROOM_MIGRATIONS,
        connect_func=connect_func,
    )

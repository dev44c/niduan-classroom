"""Community Edition backup domain registry."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FileSelector:
    area: str
    prefixes: tuple[str, ...] = ()


@dataclass(frozen=True)
class BackupDomain:
    name: str
    label: str
    tables: tuple[tuple[str, str], ...]
    file_selectors: tuple[FileSelector, ...] = ()
    heavy: bool = False
    depends_on: tuple[str, ...] = ()
    description: str = ""
    category: str = ""


def _c(*names: str) -> tuple[tuple[str, str], ...]:
    return tuple(("classroom", n) for n in names)


def _n(*names: str) -> tuple[tuple[str, str], ...]:
    return tuple(("netguard", n) for n in names)


_DOMAIN_LIST: list[BackupDomain] = [
    BackupDomain(
        "infrastructure",
        "设备与班级",
        _c("device_groups", "devices"),
        description="学生机设备登记与设备分组（班级）",
        category="teaching",
    ),
    BackupDomain(
        "accounts",
        "账号与安全",
        _c("users", "user_totp", "user_backup_codes", "user_passkeys", "trusted_devices", "user_prefs"),
        description="管理员账号密码哈希、TOTP 动态口令、备用码、Passkey 与可信设备",
        category="system",
    ),
    BackupDomain(
        "whiteboard",
        "教学白板",
        _c("whiteboards"),
        description="已保存到白板库的课件与板书作品（不含进行中的临时协作房间）",
        category="teaching",
    ),
    BackupDomain(
        "students",
        "学生名单",
        _c("students", "student_import_batches", "student_class_memberships", "student_login_logs"),
        description="学生档案、导入批次、班级归属与登录记录",
        category="teaching",
    ),
    BackupDomain(
        "netguard",
        "网络管控规则",
        _n("block_rules", "allow_rules", "keyword_rules", "settings", "temp_allow_rules", "enable_overrides", "scan_rules")
        + _c("temp_allow_rules"),
        description="网址黑白名单、关键词与扫描域名规则、三层开关意图及临时放行记录",
        category="control",
    ),
    BackupDomain(
        "classroom_attendance",
        "课堂考勤与互动",
        _c(
            "class_sessions",
            "session_bindings",
            "session_audit_events",
            "class_checkin_events",
            "classroom_binding_revisions",
            "session_roster",
            "session_makeup_links",
            "rollcall_sessions",
            "rollcall_targets",
            "rollcall_attendance",
            "rollcall_audit_events",
            "classroom_interactions",
            "classroom_interaction_responses",
        ),
        description="课堂签到签退记录、随机点名与课堂互动历史",
        category="teaching",
    ),
    BackupDomain(
        "app_policy",
        "应用管控",
        _c(
            "classroom_app_policies",
            "classroom_app_policy_keywords",
            "classroom_app_policy_settings",
            "app_policy_templates",
            "app_policy_schedules",
            "app_policy_enable_overrides",
            "app_policy_enforcement_logs",
            "app_policy_compliance_snapshots",
        ),
        description="应用管控三层规则、策略模板、定时计划与锁屏默认文案等系统参数",
        category="control",
    ),
    BackupDomain(
        "file_transfer",
        "文件收发与管控",
        _c(
            "file_dispatch_history",
            "file_dispatch_device_status",
            "file_management_locks",
            "file_submission_sessions",
            "file_submissions",
            "outgoing_file_assets",
            "file_intercept_rules",
            "file_intercept_exceptions",
            "file_control_settings",
            "file_control_enable_overrides",
        ),
        (FileSelector("file_transfer"),),
        description="文件下发记录与实体文件、文件作业回收、文件拦截规则及文件管控总开关",
        category="control",
    ),
    BackupDomain(
        "ops_misc",
        "公告与书签",
        _c("announce_batches", "announce_targets", "announce_receipts", "teacher_url_bookmarks"),
        description="批量公告记录与常用网址书签",
        category="system",
    ),
    BackupDomain(
        "logs_audit",
        "日志与审计",
        _c("audit_logs", "sync_logs", "client_audit_logs"),
        description="后台操作审计、策略同步日志与客户端管控日志",
        category="system",
    ),
    BackupDomain(
        "client_logs",
        "客户端日志文件",
        (),
        (FileSelector("client_logs"),),
        heavy=True,
        description="学生端上传打包的诊断日志文件（体积较大）",
        category="media",
    ),
    BackupDomain(
        "server_config",
        "服务器配置文件",
        (),
        description="server_config.yaml 本体（含端口、学生端连接密钥 secret_key 与 JWT 密钥）",
        category="system",
    ),
]

DOMAINS: dict[str, BackupDomain] = {d.name: d for d in _DOMAIN_LIST}

EXCLUDED_TABLES: set[tuple[str, str]] = {
    ("classroom", "whiteboard_rooms"),
    ("classroom", "whiteboard_participants"),
    ("classroom", "whiteboard_room_ops"),
    ("classroom", "whiteboard_shares"),
    ("classroom", "pending_device_commands"),
    ("classroom", "active_sessions"),
    ("classroom", "login_failures"),
    ("classroom", "auth_webauthn_challenges"),
    ("classroom", "random_pick_rounds"),
    ("classroom", "admin_notifications"),
    ("classroom", "admin_notification_user_state"),
    ("classroom", "admin_notification_reads"),
}


def get_domain(name: str) -> BackupDomain:
    dom = DOMAINS.get(str(name or ""))
    if dom is None:
        raise ValueError(f"未知备份域: {name}")
    return dom


def claimed_tables() -> dict[tuple[str, str], str]:
    out: dict[tuple[str, str], str] = {}
    for dom in DOMAINS.values():
        for key in dom.tables:
            out[key] = dom.name
    return out

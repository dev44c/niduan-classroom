"""NetGuard v2 服务端数据库 schema。

单库: ``netguard_server.db``
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .runner import MigrationResult, MigrationScript, run_sqlite_migrations


def _m001_create_tables(conn: sqlite3.Connection) -> None:
    # netguard v2 schema 与旧版表名部分冲突(block_rules/keyword_rules/settings 字段不兼容),
    # 且旧版已在默认 schema_migrations 里登记过 version 1~4; 这里彻底清空旧表,以全新的 v2
    # schema 重建。用户数据按约定不保留(见 CLAUDE.md 决策 4)。
    conn.executescript("""
        DROP TABLE IF EXISTS block_rules;
        DROP TABLE IF EXISTS allow_rules;
        DROP TABLE IF EXISTS whitelist_rules;
        DROP TABLE IF EXISTS keyword_rules;
        DROP TABLE IF EXISTS schedules;
        DROP TABLE IF EXISTS settings;
        DROP TABLE IF EXISTS strategy_groups;
        DROP TABLE IF EXISTS device_group_strategy;
        DROP TABLE IF EXISTS sync_versions;
        DROP TABLE IF EXISTS exam_sessions;
        DROP TABLE IF EXISTS temp_allow_rules;
    """)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS block_rules (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            pattern     TEXT NOT NULL,
            layer       TEXT NOT NULL DEFAULT 'global',
            target_id   TEXT NOT NULL DEFAULT '',
            enabled     INTEGER NOT NULL DEFAULT 1,
            note        TEXT NOT NULL DEFAULT '',
            created_by  TEXT NOT NULL DEFAULT '',
            created_at  TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_block_rules_layer ON block_rules(layer, target_id);

        CREATE TABLE IF NOT EXISTS allow_rules (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            pattern     TEXT NOT NULL,
            layer       TEXT NOT NULL DEFAULT 'global',
            target_id   TEXT NOT NULL DEFAULT '',
            enabled     INTEGER NOT NULL DEFAULT 1,
            note        TEXT NOT NULL DEFAULT '',
            created_by  TEXT NOT NULL DEFAULT '',
            created_at  TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_allow_rules_layer ON allow_rules(layer, target_id);

        CREATE TABLE IF NOT EXISTS keyword_rules (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            keyword     TEXT NOT NULL,
            match_type  TEXT NOT NULL DEFAULT 'any',
            layer       TEXT NOT NULL DEFAULT 'global',
            target_id   TEXT NOT NULL DEFAULT '',
            enabled     INTEGER NOT NULL DEFAULT 1,
            note        TEXT NOT NULL DEFAULT '',
            created_by  TEXT NOT NULL DEFAULT '',
            created_at  TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_keyword_rules_layer ON keyword_rules(layer, target_id);

        CREATE TABLE IF NOT EXISTS settings (
            k TEXT PRIMARY KEY,
            v TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS exam_sessions (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            title              TEXT NOT NULL DEFAULT '',
            status             TEXT NOT NULL DEFAULT 'active',
            config_json        TEXT NOT NULL DEFAULT '{}',
            target_device_ids  TEXT NOT NULL DEFAULT '[]',
            target_group_ids   TEXT NOT NULL DEFAULT '[]',
            duration_minutes   INTEGER NOT NULL DEFAULT 0,
            created_by         TEXT NOT NULL DEFAULT '',
            created_at         TEXT NOT NULL,
            started_at         TEXT NOT NULL,
            ended_at           TEXT NOT NULL DEFAULT '',
            ended_by           TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_exam_sessions_status ON exam_sessions(status);

        CREATE TABLE IF NOT EXISTS temp_allow_rules (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            domain             TEXT NOT NULL,
            reason             TEXT NOT NULL DEFAULT '',
            target_device_ids  TEXT NOT NULL DEFAULT '[]',
            target_group_ids   TEXT NOT NULL DEFAULT '[]',
            duration_minutes   INTEGER NOT NULL DEFAULT 30,
            created_by         TEXT NOT NULL DEFAULT '',
            created_at         TEXT NOT NULL,
            expires_at         TEXT NOT NULL,
            expired            INTEGER NOT NULL DEFAULT 0,
            revoked            INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_temp_allow_expires ON temp_allow_rules(expires_at);
    """)


def _m002_enable_overrides(conn: sqlite3.Connection) -> None:
    """三层"运行意图"开关。

    layer ∈ {'global','group','device'};target_id 对应 group_id 或 device_id,global 时为空。
    主键 (layer,target_id) 保证唯一。客户端最终 enabled = device > group > global,缺省 false。
    """
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS enable_overrides (
            layer       TEXT NOT NULL,
            target_id   TEXT NOT NULL DEFAULT '',
            enabled     INTEGER NOT NULL,
            updated_at  TEXT NOT NULL,
            updated_by  TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (layer, target_id)
        );
        CREATE INDEX IF NOT EXISTS idx_enable_overrides_layer ON enable_overrides(layer);
    """)
    # 种子:默认全局关闭,管理员必须显式启用
    conn.execute(
        "INSERT OR IGNORE INTO enable_overrides(layer, target_id, enabled, updated_at, updated_by) "
        "VALUES ('global', '', 0, datetime('now'), 'migration')"
    )


def _m003_scan_rules(conn: sqlite3.Connection) -> None:
    """选择性 MITM 的"扫描域名"表(三层结构,镜像 allow_rules)。

    只有命中这些域名的主机才会被客户端解密做关键词扫描,其余 HTTPS 一律盲隧道直穿。
    种子默认主流搜索引擎到 global 层 —— 关键词最需要的场景,且不破网。
    """
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS scan_rules (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            pattern     TEXT NOT NULL,
            layer       TEXT NOT NULL DEFAULT 'global',
            target_id   TEXT NOT NULL DEFAULT '',
            enabled     INTEGER NOT NULL DEFAULT 1,
            note        TEXT NOT NULL DEFAULT '',
            created_by  TEXT NOT NULL DEFAULT '',
            created_at  TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_scan_rules_layer ON scan_rules(layer, target_id);
    """)
    # 种子默认搜索引擎(与 netguard/config.py::DEFAULT_SCAN_DOMAINS 保持一致)
    default_scan = [
        "baidu.com", "google.com", "google.com.hk", "bing.com", "cn.bing.com",
        "sogou.com", "so.com", "sm.cn", "duckduckgo.com", "yandex.com",
    ]
    for pat in default_scan:
        conn.execute(
            "INSERT INTO scan_rules(pattern, layer, target_id, enabled, note, created_by, created_at) "
            "VALUES (?, 'global', '', 1, '默认扫描域名', 'migration', datetime('now'))",
            (pat,),
        )


def _m004_scan_path_prefix(conn: sqlite3.Connection) -> None:
    """scan_rules 增加 path_prefix:选择性 MITM 可只扫某 host 下的指定路径前缀。
    空串＝整域(向后兼容,所有存量行天然如此)。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(scan_rules)")}
    if "path_prefix" not in cols:
        conn.execute(
            "ALTER TABLE scan_rules ADD COLUMN path_prefix TEXT NOT NULL DEFAULT ''"
        )


def _m005_block_path_prefix(conn: sqlite3.Connection) -> None:
    """block_rules 增加 path_prefix:黑名单支持「域名+路径前缀」拦截
    (如 s.5aqima.com/video 只拦该站 /video 开头的请求)。
    空串＝整域拦截(向后兼容,所有存量行天然如此)。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(block_rules)")}
    if "path_prefix" not in cols:
        conn.execute(
            "ALTER TABLE block_rules ADD COLUMN path_prefix TEXT NOT NULL DEFAULT ''"
        )


def _m006_keyword_precision(conn: sqlite3.Connection) -> None:
    """keyword_rules 增加高精度扫描策略列:
    - severity: auto / strict / scored / audit
    - exclude_words: 逗号/换行分隔的排除短语
    - threshold: 评分模式拦截阈值(默认 100)
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(keyword_rules)")}
    if "severity" not in cols:
        conn.execute(
            "ALTER TABLE keyword_rules ADD COLUMN severity TEXT NOT NULL DEFAULT 'auto'"
        )
    if "exclude_words" not in cols:
        conn.execute(
            "ALTER TABLE keyword_rules ADD COLUMN exclude_words TEXT NOT NULL DEFAULT ''"
        )
    if "threshold" not in cols:
        conn.execute(
            "ALTER TABLE keyword_rules ADD COLUMN threshold INTEGER NOT NULL DEFAULT 100"
        )


NETGUARD_SERVER_MIGRATIONS: list[MigrationScript] = [
    MigrationScript(version=1, name="netguard_v2_initial", apply=_m001_create_tables),
    MigrationScript(version=2, name="netguard_v2_enable_overrides", apply=_m002_enable_overrides),
    MigrationScript(version=3, name="netguard_v2_scan_rules", apply=_m003_scan_rules),
    MigrationScript(version=4, name="netguard_v2_scan_path_prefix", apply=_m004_scan_path_prefix),
    MigrationScript(version=5, name="netguard_v2_block_path_prefix", apply=_m005_block_path_prefix),
    MigrationScript(version=6, name="netguard_v2_keyword_precision", apply=_m006_keyword_precision),
]


def migrate_netguard_server_db(db_path: Path, connect_func=None) -> MigrationResult:
    """运行 v2 迁移。

    用自定义 ``history_table="netguard_v2_migrations"`` 与旧版隔离;
    这样在已有旧 schema 的库上运行时, 不会被旧 schema_migrations 里登记的
    version 1~4 覆盖导致我们的 script 被跳过。
    """
    kwargs = {}
    if connect_func is not None:
        kwargs["connect_func"] = connect_func
    return run_sqlite_migrations(
        db_name="netguard_server",
        db_path=db_path,
        scripts=NETGUARD_SERVER_MIGRATIONS,
        history_table="netguard_v2_migrations",
        **kwargs,
    )


def init_netguard_db() -> MigrationResult:
    """供 app.py lifespan 调用。"""
    from ...config import ensure_data_dir
    data_dir = ensure_data_dir()
    return migrate_netguard_server_db(data_dir / "netguard_server.db")

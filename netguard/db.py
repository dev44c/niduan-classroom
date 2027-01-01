"""netguard v2 客户端本地 SQLite 数据层。

存储内容
--------
- ``settings``          K-V 配置(总开关、拦截动作、WFP 开关、规则版本号)
- ``block_rules``       域名黑名单规则(三层合并后的快照)
- ``allow_rules``       域名白名单规则
- ``scan_rules``        关键词扫描域名(选择性 MITM:仅这些域名做解密扫描)
- ``keyword_rules``     关键词规则(URL / 标题 / 页面文本)
- ``audit_log``         查询与拦截审计日志
- ``stats_hourly``      按小时预聚合统计
- ``stats_daily``       按天预聚合统计

注意
----
- 服务端下发配置后,整批规则覆盖写入;``rules_version`` 随之递增。
- 规则引擎只监听 ``rules_version`` 变化,避免频繁全量 reload。
- 审计日志按 ``AUDIT_LOG_RETENTION_DAYS`` 天数滚动清理。
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Any, Iterable, Iterator

from .config import DB_PATH, ensure_dirs

# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------
SCHEMA_VERSION = 6

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS settings (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);

-- 三层规则合并后的快照(全局+设备组+设备);服务端下发时覆盖整表。
CREATE TABLE IF NOT EXISTS block_rules (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern     TEXT NOT NULL,         -- 支持 *.example.com、||example.com^ 等
    path_prefix TEXT NOT NULL DEFAULT '',  -- 非空＝「域名+路径前缀」拦截(请求级,强制 MITM)
    source      TEXT NOT NULL DEFAULT 'global',  -- global / group / device
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_block_rules_enabled ON block_rules(enabled);

CREATE TABLE IF NOT EXISTS allow_rules (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern     TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'global',
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_allow_rules_enabled ON allow_rules(enabled);

-- 选择性 MITM 的"扫描域名"快照:只有命中这里的主机才会被解密做关键词扫描,
-- 其余 HTTPS 一律盲隧道直穿(不解密、不破坏)。结构镜像 allow_rules,支持 *.x.com 后缀。
CREATE TABLE IF NOT EXISTS scan_rules (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern     TEXT NOT NULL,
    path_prefix TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT 'global',
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scan_rules_enabled ON scan_rules(enabled);

CREATE TABLE IF NOT EXISTS keyword_rules (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    keyword       TEXT NOT NULL,
    match_type    TEXT NOT NULL DEFAULT 'any',  -- url / title / body / any
    severity      TEXT NOT NULL DEFAULT 'auto', -- auto / strict / scored / audit
    exclude_words TEXT NOT NULL DEFAULT '',
    threshold     INTEGER NOT NULL DEFAULT 100,
    source        TEXT NOT NULL DEFAULT 'global',
    enabled       INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_keyword_rules_enabled ON keyword_rules(enabled);

-- 审计日志(7 天滚动)
CREATE TABLE IF NOT EXISTS audit_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT NOT NULL,
    kind            TEXT NOT NULL,        -- dns / http
    domain          TEXT NOT NULL DEFAULT '',
    url             TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL DEFAULT '',
    matched_rule    TEXT NOT NULL DEFAULT '',
    matched_keyword TEXT NOT NULL DEFAULT '',
    blocked         INTEGER NOT NULL DEFAULT 0,
    category        TEXT NOT NULL DEFAULT '',
    extras_json     TEXT NOT NULL DEFAULT '{}'  -- qtype / cached / error 等扩展字段
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
CREATE INDEX IF NOT EXISTS idx_audit_domain ON audit_log(domain);
CREATE INDEX IF NOT EXISTS idx_audit_blocked ON audit_log(blocked);

-- 按小时/按天的预聚合
CREATE TABLE IF NOT EXISTS stats_hourly (
    hour_bucket TEXT NOT NULL,         -- "YYYY-MM-DDTHH"
    domain      TEXT NOT NULL,
    queries     INTEGER NOT NULL DEFAULT 0,
    blocked     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (hour_bucket, domain)
);

CREATE TABLE IF NOT EXISTS stats_daily (
    day_bucket  TEXT NOT NULL,         -- "YYYY-MM-DD"
    domain      TEXT NOT NULL,
    queries     INTEGER NOT NULL DEFAULT 0,
    blocked     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day_bucket, domain)
);
"""


# ---------------------------------------------------------------------------
# 连接管理
# ---------------------------------------------------------------------------
_initialized = False


def _new_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=10, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """用法: ``with get_conn() as conn: conn.execute(...)``"""
    if not _initialized:
        init_db()
    conn = _new_conn()
    try:
        yield conn
    finally:
        conn.close()


_V2_SIGNATURE_COLUMNS = {
    # 表名 → 必须存在的 v2 特征列名
    "block_rules": "source",
    "allow_rules": "source",
    "keyword_rules": "match_type",
    "audit_log": "kind",
}


def _detect_legacy_schema(conn: sqlite3.Connection) -> bool:
    """返回 True 表示 DB 里有老版本(Classic / Lite) 留下的不兼容表。

    判定条件: 任一 v2 表存在但缺少 v2 的特征列。
    """
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    except Exception:
        return False
    present = {str(r[0]) for r in rows}
    for table, needed_col in _V2_SIGNATURE_COLUMNS.items():
        if table not in present:
            continue
        cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}
        if needed_col not in cols:
            return True
    return False


def _drop_all_netguard_tables(conn: sqlite3.Connection) -> None:
    """把旧版本可能留下的所有表清掉, 保证下一步 CREATE 用的是 v2 schema。"""
    conn.executescript("""
        DROP TABLE IF EXISTS block_rules;
        DROP TABLE IF EXISTS allow_rules;
        DROP TABLE IF EXISTS whitelist_rules;
        DROP TABLE IF EXISTS scan_rules;
        DROP TABLE IF EXISTS keyword_rules;
        DROP TABLE IF EXISTS schedules;
        DROP TABLE IF EXISTS audit_log;
        DROP TABLE IF EXISTS audit_dns;
        DROP TABLE IF EXISTS audit_http;
        DROP TABLE IF EXISTS audit_proxy;
        DROP TABLE IF EXISTS stats_hourly;
        DROP TABLE IF EXISTS stats_daily;
        DROP TABLE IF EXISTS settings;
        DROP TABLE IF EXISTS schema_version;
    """)


def _apply_migrations(conn: sqlite3.Connection) -> None:
    """在 CREATE TABLE IF NOT EXISTS 之上对存量库做列补齐。每次都跑, 幂等。"""
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(audit_log)")}
    if "extras_json" not in cols:
        try:
            conn.execute(
                "ALTER TABLE audit_log ADD COLUMN extras_json TEXT NOT NULL DEFAULT '{}'"
            )
        except sqlite3.OperationalError:
            # 并发启动 / 已存在, 忽略
            pass
    scan_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(scan_rules)")}
    if "path_prefix" not in scan_cols:
        try:
            conn.execute(
                "ALTER TABLE scan_rules ADD COLUMN path_prefix TEXT NOT NULL DEFAULT ''"
            )
        except sqlite3.OperationalError:
            # 并发启动 / 已存在, 忽略
            pass
    block_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(block_rules)")}
    if "path_prefix" not in block_cols:
        try:
            conn.execute(
                "ALTER TABLE block_rules ADD COLUMN path_prefix TEXT NOT NULL DEFAULT ''"
            )
        except sqlite3.OperationalError:
            # 并发启动 / 已存在, 忽略
            pass
    kw_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(keyword_rules)")}
    for col_name, col_def in (
        ("severity", "TEXT NOT NULL DEFAULT 'auto'"),
        ("exclude_words", "TEXT NOT NULL DEFAULT ''"),
        ("threshold", "INTEGER NOT NULL DEFAULT 100"),
    ):
        if col_name not in kw_cols:
            try:
                conn.execute(f"ALTER TABLE keyword_rules ADD COLUMN {col_name} {col_def}")
            except sqlite3.OperationalError:
                pass


def init_db() -> None:
    """首次启动时建库;已初始化则幂等返回。

    旧版(Classic / Lite)留下的库会缺 ``source`` / ``match_type`` 等 v2 新列,
    导致 INSERT 时 ``no such column`` 报错; 启动时先探测并清场。
    """
    global _initialized
    if _initialized:
        return
    ensure_dirs()
    conn = _new_conn()
    try:
        if _detect_legacy_schema(conn):
            _drop_all_netguard_tables(conn)
        conn.executescript(_SCHEMA_SQL)
        _apply_migrations(conn)
        cur = conn.execute("SELECT version FROM schema_version LIMIT 1")
        row = cur.fetchone()
        if row is None:
            conn.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))
        elif int(row[0]) < SCHEMA_VERSION:
            conn.execute(
                "UPDATE schema_version SET version = ?", (SCHEMA_VERSION,),
            )
    finally:
        conn.close()
    _invalidate_settings_cache()
    _initialized = True


# ---------------------------------------------------------------------------
# 最常用的 settings 快捷方法 (带短期内存缓存, 避免热路径频繁开关 SQLite)
# ---------------------------------------------------------------------------
import threading as _threading
import time as _time

_SETTINGS_CACHE_TTL_SEC = 2.0
_settings_cache_lock = _threading.Lock()
_settings_cache: dict[tuple[str, str], tuple[str, float]] = {}


def _invalidate_settings_cache(key: str | None = None) -> None:
    db_key = str(DB_PATH)
    with _settings_cache_lock:
        if key is None:
            for k in [k for k in _settings_cache if k[0] == db_key]:
                _settings_cache.pop(k, None)
        else:
            _settings_cache.pop((db_key, key), None)


def get_setting(key: str, default: str = "") -> str:
    db_key = str(DB_PATH)
    now = _time.monotonic()
    with _settings_cache_lock:
        entry = _settings_cache.get((db_key, key))
        if entry is not None and now < entry[1]:
            return entry[0]
    with get_conn() as conn:
        row = conn.execute("SELECT v FROM settings WHERE k = ?", (key,)).fetchone()
        val = row[0] if row else None
    if val is not None:
        with _settings_cache_lock:
            _settings_cache[(db_key, key)] = (val, _time.monotonic() + _SETTINGS_CACHE_TTL_SEC)
        return val
    return default


def set_setting(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO settings(k, v) VALUES (?, ?) "
            "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, value),
        )
    with _settings_cache_lock:
        _settings_cache[(str(DB_PATH), key)] = (value, _time.monotonic() + _SETTINGS_CACHE_TTL_SEC)


def fetch_audit_since(last_id: int, limit: int = 500) -> list[dict]:
    """读 id > last_id 的审计行（升序），供客户端增量上报到服务端缓存。

    每行展开 ``extras_json`` 里的 ``qtype``，便于服务端直接落库。
    """
    import json as _json
    out: list[dict] = []
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT id, ts, kind, domain, url, title, matched_rule,
                      matched_keyword, blocked, category, extras_json
               FROM audit_log WHERE id > ? ORDER BY id ASC LIMIT ?""",
            (int(last_id), int(limit)),
        ).fetchall()
    for r in rows:
        try:
            extras = _json.loads(r[10] or "{}")
        except Exception:
            extras = {}
        out.append({
            "id": int(r[0]),
            "ts": r[1] or "",
            "kind": r[2] or "",
            "domain": r[3] or "",
            "url": r[4] or "",
            "title": r[5] or "",
            "matched_rule": r[6] or "",
            "matched_keyword": r[7] or "",
            "blocked": int(r[8] or 0),
            "category": r[9] or "",
            "qtype": str(extras.get("qtype", "") or ""),
            "rcode": str(extras.get("rcode", "") or ""),
        })
    return out


def max_audit_id() -> int:
    """当前 audit_log 最大 id（上报水位初始化用）。"""
    with get_conn() as conn:
        row = conn.execute("SELECT MAX(id) FROM audit_log").fetchone()
        return int(row[0] or 0) if row else 0


# ---------------------------------------------------------------------------
# 规则 CRUD(只读部分;服务端下发时会完全覆盖)
# ---------------------------------------------------------------------------
def list_enabled_block_patterns() -> list[str]:
    with get_conn() as conn:
        return [r[0] for r in conn.execute(
            "SELECT pattern FROM block_rules WHERE enabled = 1"
        )]


def list_enabled_block_rules() -> list[tuple[str, str]]:
    """返回 (pattern, path_prefix) 列表,供规则引擎构造路径感知的黑名单桶。"""
    with get_conn() as conn:
        return [(r[0], r[1] or "") for r in conn.execute(
            "SELECT pattern, path_prefix FROM block_rules WHERE enabled = 1"
        )]


def list_enabled_allow_patterns() -> list[str]:
    with get_conn() as conn:
        return [r[0] for r in conn.execute(
            "SELECT pattern FROM allow_rules WHERE enabled = 1"
        )]


def list_enabled_scan_patterns() -> list[str]:
    with get_conn() as conn:
        return [r[0] for r in conn.execute(
            "SELECT pattern FROM scan_rules WHERE enabled = 1"
        )]


def list_enabled_scan_rules() -> list[tuple[str, str]]:
    """返回 (pattern, path_prefix) 列表,供规则引擎构造路径感知的扫描桶。"""
    with get_conn() as conn:
        return [(r[0], r[1] or "") for r in conn.execute(
            "SELECT pattern, path_prefix FROM scan_rules WHERE enabled = 1"
        )]


def list_enabled_keywords(match_type: str | None = None) -> list[tuple[str, str]]:
    sql = "SELECT keyword, match_type FROM keyword_rules WHERE enabled = 1"
    params: tuple = ()
    if match_type:
        sql += " AND (match_type = ? OR match_type = 'any')"
        params = (match_type,)
    with get_conn() as conn:
        return list(conn.execute(sql, params))


def list_enabled_keywords_detailed() -> list[tuple[str, str, str, str, int]]:
    """返回完整五元组 (keyword, match_type, severity, exclude_words, threshold)。"""
    sql = (
        "SELECT keyword, match_type, severity, exclude_words, threshold "
        "FROM keyword_rules WHERE enabled = 1"
    )
    with get_conn() as conn:
        return [
            (
                str(r[0] or ""),
                str(r[1] or "any"),
                str(r[2] or "auto"),
                str(r[3] or ""),
                int(r[4] if r[4] is not None else 100),
            )
            for r in conn.execute(sql)
        ]


def replace_all_rules(
    block_patterns: Iterable[tuple[str, ...]],      # (pattern, source) 或 (pattern, path_prefix, source)
    allow_patterns: Iterable[tuple[str, str]],
    keywords: Iterable[tuple[Any, ...]],            # (kw, mt, source) 或 (kw, mt, source, severity, exclude_words, threshold)
    rules_version: str,
    scan_patterns: Iterable[tuple[str, ...]] | None = None,  # (pattern, source) 或 (pattern, path_prefix, source)
) -> None:
    """服务端下发时调用:整批规则覆盖写入。"""
    from .config import now_iso
    ts = now_iso()
    scan_patterns = scan_patterns or []

    def _norm_pathed(items):
        """(pattern, source) 旧形态 → path_prefix 空;(pattern, path_prefix, source) 直通。"""
        for it in (items or []):
            if len(it) >= 3:
                yield (it[0], it[1] or "", it[2])
            else:
                yield (it[0], "", it[1])

    def _norm_kw(items):
        for it in (items or []):
            if len(it) >= 6:
                yield (
                    it[0],
                    it[1] or "any",
                    it[2] or "global",
                    it[3] or "auto",
                    it[4] or "",
                    int(it[5] if it[5] is not None else 100),
                )
            else:
                yield (it[0], it[1] or "any", it[2] or "global", "auto", "", 100)

    with get_conn() as conn:
        conn.execute("BEGIN")
        try:
            conn.execute("DELETE FROM block_rules")
            conn.execute("DELETE FROM allow_rules")
            conn.execute("DELETE FROM scan_rules")
            conn.execute("DELETE FROM keyword_rules")
            conn.executemany(
                "INSERT INTO block_rules(pattern, path_prefix, source, enabled, created_at) "
                "VALUES (?, ?, ?, 1, ?)",
                ((p, pp, s, ts) for p, pp, s in _norm_pathed(block_patterns)),
            )
            conn.executemany(
                "INSERT INTO allow_rules(pattern, source, enabled, created_at) VALUES (?, ?, 1, ?)",
                ((p, s, ts) for p, s in allow_patterns),
            )
            conn.executemany(
                "INSERT INTO scan_rules(pattern, path_prefix, source, enabled, created_at) "
                "VALUES (?, ?, ?, 1, ?)",
                ((p, pp, s, ts) for p, pp, s in _norm_pathed(scan_patterns)),
            )
            conn.executemany(
                "INSERT INTO keyword_rules("
                "keyword, match_type, source, severity, exclude_words, threshold, enabled, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
                ((k, m, s, sev, ex, th, ts) for k, m, s, sev, ex, th in _norm_kw(keywords)),
            )
            conn.execute(
                "INSERT INTO settings(k, v) VALUES ('rules_version', ?) "
                "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                (rules_version,),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    _invalidate_settings_cache("rules_version")


def get_rules_version() -> str:
    return get_setting("rules_version", "0")


# ---------------------------------------------------------------------------
# 审计清理(7 天滚动)
# ---------------------------------------------------------------------------
def purge_old_audit(retention_days: int) -> int:
    """删除 N 天前的审计日志,返回删除行数。"""
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM audit_log WHERE ts < datetime('now', ?)",
            (f"-{int(retention_days)} days",),
        )
        return cur.rowcount

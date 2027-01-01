"""备份导入核心(同步函数,调用方负责 to_thread;文件阶段在 jobs.py)。"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import zipfile
from pathlib import Path
from typing import Callable, Optional

from ..db.sqlite_util import apply_pragmas
from .dump import FORMAT_VERSION, BackupCancelled, BackupError
from .ndjson import decode_row

logger = logging.getLogger("server.backup.restore")

# 设施类设置键不随业务数据迁移:导入 app_policy 域时保留目标机取值
PRESERVED_SETTINGS_KEYS = ("sync_providers_disabled",)
_SETTINGS_TABLE = "classroom_app_policy_settings"


def read_manifest(zip_path: Path) -> dict:
    try:
        with zipfile.ZipFile(zip_path) as zf:
            raw = zf.read("manifest.json")
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        logger.error("read_manifest failed: zip=%s: %s", zip_path, exc)
        raise BackupError(f"备份包无法读取 manifest: {exc}") from exc
    try:
        man = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.error("read_manifest failed: zip=%s manifest 损坏: %s", zip_path, exc)
        raise BackupError(f"manifest 损坏: {exc}") from exc
    if not isinstance(man, dict) or "format_version" not in man:
        logger.error("read_manifest failed: zip=%s manifest 缺少 format_version", zip_path)
        raise BackupError("manifest 缺少 format_version")
    logger.debug("read_manifest ok: zip=%s format_version=%s", zip_path,
                 man.get("format_version"))
    return man


def compat_errors(manifest: dict, classroom_ver: int, netguard_ver: int) -> list[str]:
    errs: list[str] = []
    fv = manifest.get("format_version")
    if fv != FORMAT_VERSION:
        errs.append(f"不支持的备份格式版本 {fv}(当前支持 {FORMAT_VERSION})")
        return errs
    mv = manifest.get("migration_versions") or {}
    try:
        pairs = (("classroom", int(mv.get("classroom") or 0), classroom_ver),
                 ("netguard", int(mv.get("netguard") or 0), netguard_ver))
    except (TypeError, ValueError) as exc:
        errs.append(f"manifest migration_versions 非法: {mv!r}: {exc}")
        return errs
    for name, backup_v, cur_v in pairs:
        if backup_v > cur_v:
            errs.append(
                f"备份的 {name} 库迁移版本 {backup_v} 高于当前服务器 {cur_v},"
                "请先升级服务端再导入")
    return errs


def missing_domains(manifest: dict, domain_names: list[str]) -> list[str]:
    """备份包 manifest 里缺失的请求域(导入侧防整域误清空)。"""
    have = {str(d.get("name") or "") for d in (manifest.get("domains") or [])}
    return [n for n in domain_names if n not in have]


def missing_dependency_domains(
    manifest: dict,
    selected_domains: Optional[list[str]] = None,
) -> dict[str, list[str]]:
    """检查包内已选域在 manifest 中是否缺少声明的依赖域。"""
    from . import domains as dm

    have = {str(d.get("name") or "") for d in (manifest.get("domains") or []) if d.get("name")}
    targets = list(selected_domains) if selected_domains is not None else sorted(have)
    man_deps = manifest.get("domain_dependencies") or {}
    out: dict[str, list[str]] = {}
    for name in targets:
        if name not in have:
            continue
        deps: list[str] = []
        dom = dm.DOMAINS.get(name)
        if dom is not None and getattr(dom, "depends_on", ()):
            deps.extend(str(x) for x in dom.depends_on)
        elif isinstance(man_deps.get(name), list):
            deps.extend(str(x) for x in man_deps.get(name) or [])
        missing = [dep for dep in dict.fromkeys(deps) if dep and dep not in have]
        if missing:
            out[name] = missing
    return out


def restore_dependency_warnings(manifest: dict, domain_names: list[str]) -> list[str]:
    """为缺失依赖域的导入组合生成明确中文提示（绝不静默假装完整恢复）。"""
    from . import domains as dm

    missing_map = missing_dependency_domains(manifest, domain_names)
    selected = set(domain_names)
    warnings: list[str] = []
    for name, deps in missing_map.items():
        dom = dm.DOMAINS.get(name)
        dom_label = dom.label if dom is not None else name
        dep_labels = [
            (dm.DOMAINS[d].label if d in dm.DOMAINS else d)
            for d in deps
        ]
        warnings.append(
            f"「{dom_label}」依赖「{'、'.join(dep_labels)}」，但备份包中缺少该依赖域，不保证完整关联恢复"
        )
    for name in domain_names:
        dom = dm.DOMAINS.get(name)
        if dom is None:
            continue
        for dep in getattr(dom, "depends_on", ()):
            if dep not in selected and name not in missing_map:
                dep_label = dm.DOMAINS[dep].label if dep in dm.DOMAINS else dep
                warnings.append(
                    f"已选择恢复「{dom.label}」但未勾选其依赖域「{dep_label}」；"
                    "未勾选域不会写入目标库，可能与现有数据不完全一致"
                )
    return warnings


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [str(r["name"]) for r in conn.execute(f'PRAGMA table_info("{table}")')]


def restore_db_sync(
    *,
    zip_path: Path,
    db_path: Path,
    db_key: str,
    tables: list[str],
    is_cancelled: Optional[Callable[[], bool]] = None,
    progress: Optional[Callable[[dict], None]] = None,
) -> dict:
    """整域覆盖:tables 传当前域定义表;单事务,异常整体回滚。"""
    stats = {"rows": 0, "dropped_columns": {}, "emptied_tables": [],
             "skipped_tables": []}

    def _check_cancel() -> None:
        if is_cancelled and is_cancelled():
            raise BackupCancelled("导入已取消")

    with zipfile.ZipFile(zip_path) as zf:
        members = set(zf.namelist())
        conn = sqlite3.connect(db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        apply_pragmas(conn)
        try:
            conn.execute("BEGIN IMMEDIATE")
            _check_cancel()
            # Local generation tombstones cannot be rolled back by partial or
            # older business backups. Keep capture and advancement atomic.
            binding_highwater = {}
            if db_key == "classroom" and _table_columns(conn,"classroom_binding_revisions"):
                for table, key, column in (("classroom_binding_revisions","device_id","revision"),
                                            ("devices","id","classroom_binding_revision"),
                                            ("session_bindings","device_id","binding_revision")):
                    for row in conn.execute(f'SELECT "{key}",MAX("{column}") FROM "{table}" GROUP BY "{key}"'):
                        binding_highwater[row[0]] = max(binding_highwater.get(row[0],0),int(row[1] or 0))
            # Restoring board content or account grants must never revive an old
            # capability. Keep invalidation atomic with the restored data.
            if db_key == "classroom" and set(tables) & {"whiteboards", "users"}:
                if _table_columns(conn, "whiteboard_shares"):
                    conn.execute("DELETE FROM whiteboard_shares")
                for transient in ("whiteboard_room_ops", "whiteboard_participants", "whiteboard_rooms"):
                    if _table_columns(conn, transient):
                        conn.execute(f'DELETE FROM "{transient}"')
            for table in tables:
                _check_cancel()
                if progress:
                    progress({"phase": "db", "current": f"{db_key}.{table}", "table_step": 1})
                target_cols = _table_columns(conn, table)
                if not target_cols:
                    stats["skipped_tables"].append(table)
                    continue

                preserved_rows: list[sqlite3.Row] = []
                if table == _SETTINGS_TABLE:
                    ph = ",".join("?" for _ in PRESERVED_SETTINGS_KEYS)
                    preserved_rows = conn.execute(
                        f'SELECT * FROM "{table}" WHERE key IN ({ph})',
                        PRESERVED_SETTINGS_KEYS).fetchall()

                conn.execute(f'DELETE FROM "{table}"')

                member = f"db/{db_key}/{table}.ndjson"
                if member not in members:
                    stats["emptied_tables"].append(table)
                else:
                    dropped: set[str] = set()
                    col_set = set(target_cols)
                    with zf.open(member) as fp:
                        for raw_line in fp:
                            line = raw_line.decode("utf-8").strip()
                            if not line:
                                continue
                            row = decode_row(line)
                            dropped |= set(row) - col_set
                            cols = [c for c in row if c in col_set]
                            if not cols:
                                continue
                            sql = ('INSERT INTO "{t}" ({c}) VALUES ({p})'.format(
                                t=table,
                                c=",".join(f'"{c}"' for c in cols),
                                p=",".join("?" for _ in cols)))
                            conn.execute(sql, [row[c] for c in cols])
                            stats["rows"] += 1
                    if dropped:
                        stats["dropped_columns"][table] = sorted(dropped)

                if table == _SETTINGS_TABLE:
                    # spec §7:设施键不随业务数据迁移。先剥掉源包带进来的设施键,
                    # 再回写目标机导入前的取值——最终状态精确等于目标机原状态
                    # (目标机原本没有该键 → 导入后也没有,不收养源值)。
                    ph = ",".join("?" for _ in PRESERVED_SETTINGS_KEYS)
                    conn.execute(f'DELETE FROM "{table}" WHERE key IN ({ph})',
                                 PRESERVED_SETTINGS_KEYS)
                for prow in preserved_rows:
                    cols = list(prow.keys())
                    conn.execute(
                        'INSERT OR REPLACE INTO "{t}" ({c}) VALUES ({p})'.format(
                            t=table,
                            c=",".join(f'"{c}"' for c in cols),
                            p=",".join("?" for _ in cols)),
                        [prow[c] for c in cols])
            if db_key == "classroom" and _table_columns(conn,"classroom_binding_revisions"):
                for table, key, column in (("classroom_binding_revisions","device_id","revision"),
                                            ("devices","id","classroom_binding_revision"),
                                            ("session_bindings","device_id","binding_revision")):
                    for row in conn.execute(f'SELECT "{key}",MAX("{column}") FROM "{table}" GROUP BY "{key}"'):
                        binding_highwater[row[0]] = max(binding_highwater.get(row[0],0),int(row[1] or 0))
                for device_id, previous in binding_highwater.items():
                    revision = previous+1
                    conn.execute("""INSERT INTO classroom_binding_revisions(device_id,revision) VALUES(?,?)
                        ON CONFLICT(device_id) DO UPDATE SET revision=excluded.revision""",(device_id,revision))
                    conn.execute("UPDATE devices SET classroom_binding_revision=? WHERE id=?",(revision,device_id))
                    conn.execute("""UPDATE session_bindings SET binding_revision=? WHERE device_id=? AND unbound_at=''
                        AND session_id IN (SELECT id FROM class_sessions WHERE status='active')""",(revision,device_id))
            if db_key == "classroom" and set(tables) & {
                "class_sessions", "session_bindings", "session_roster",
                "session_makeup_links", "class_checkin_events",
            }:
                # Even a same-instance older snapshot may omit real first
                # arrivals after its capture. Retain facts and capture start;
                # a later re-checkin cannot repair the missing history.
                conn.execute("UPDATE class_sessions SET checkin_evidence_complete=0 WHERE status='active'")
            # 同步 sqlite_sequence(含 AUTOINCREMENT 的表还原或清空后防自增 ID 错位)
            has_seq = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'"
            ).fetchone()
            if has_seq and tables:
                seq_tables = {
                    str(r[0]) for r in conn.execute("SELECT name FROM sqlite_sequence")
                }
                for table in tables:
                    if table in seq_tables:
                        try:
                            max_row = conn.execute(
                                f'SELECT COALESCE(MAX(rowid), 0) FROM "{table}"'
                            ).fetchone()
                            conn.execute(
                                "UPDATE sqlite_sequence SET seq=? WHERE name=?",
                                (int(max_row[0] or 0), table),
                            )
                        except sqlite3.OperationalError:
                            pass
            conn.commit()
            try:
                conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            except sqlite3.Error:
                pass
        except BackupCancelled:
            conn.rollback()
            logger.info("restore cancelled, rolled back: db=%s zip=%s tables=%s",
                        db_key, zip_path, tables)
            raise
        except BaseException as exc:
            conn.rollback()
            logger.error(
                "restore failed, rolled back: db=%s zip=%s tables=%s: %s",
                db_key, zip_path, tables, exc)
            raise
        finally:
            conn.close()

    logger.info("restore db=%s tables=%d rows=%d emptied=%s skipped=%s",
                db_key, len(tables), stats["rows"],
                stats["emptied_tables"], stats["skipped_tables"])
    return stats


def restore_server_config_sync(zip_path: Path, config_path: Path) -> bool:
    """从备份包写回 config/server_config.yaml(tmp+原子替换)。返回是否执行了替换。"""
    with zipfile.ZipFile(zip_path) as zf:
        try:
            data = zf.read("config/server_config.yaml")
        except KeyError:
            return False
    tmp = config_path.with_name(config_path.name + ".part")
    try:
        with open(tmp, "wb") as f_out:
            f_out.write(data)
        os.replace(tmp, config_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    logger.info("server_config restored from backup: %s", zip_path.name)
    return True

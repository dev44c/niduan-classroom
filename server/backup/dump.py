"""备份导出核心(全部同步函数,调用方负责 to_thread 卸载,见 jobs.py)。"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Optional

from ..db.sqlite_util import apply_pragmas
from . import domains as dm
from .ndjson import encode_row

logger = logging.getLogger("server.backup.dump")

FORMAT_VERSION = 1
_CHUNK = 1024 * 1024


class BackupError(Exception):
    pass


class BackupCancelled(BackupError):
    pass


def get_backups_dir() -> Path:
    from ..config import ensure_data_dir, get_config
    override = str(getattr(get_config(), "backups_dir", "") or "").strip()
    path = Path(override) if override else (ensure_data_dir() / "backups")
    path.mkdir(parents=True, exist_ok=True)
    return path


def migration_version(db_path: Path, history_table: str) -> int:
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        row = conn.execute(f"SELECT MAX(version) AS v FROM {history_table}").fetchone()
        return int(row[0] or 0)
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()


def _server_version() -> str:
    try:
        from ..version import SERVER_VERSION
        return str(SERVER_VERSION)
    except Exception:
        return ""


def create_backup_sync(
    *,
    domain_names: list[str],
    out_dir: Path,
    classroom_db: Path,
    netguard_db: Path,
    file_entries: list[tuple[str, str, "Path | None"]],
    timestamp: str,
    mode: str = "manual",
    note: str = "",
    progress: Optional[Callable[[dict], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
    remote_fetch: "Optional[Callable[[str, str], Iterable[bytes]]]" = None,
    warn: "Optional[Callable[[str], None]]" = None,
) -> Path:
    """file_entries: (area, relpath, 本地绝对路径或 None)。None = 本地已驱逐、
    仅远端有 → 经 remote_fetch 流式读入 zip(不落盘、不污染缓存)。
    任一选中资产读取失败都会使整个备份失败，避免生成不完整备份包。"""
    # 入口校验:mode/timestamp 参与路径构造,拒绝任何能逃出 out_dir 的值
    if mode not in ("manual", "auto", "safety"):
        raise BackupError(f"非法 mode: {mode!r}")
    if not re.fullmatch(r"\d{8}_\d{6}", timestamp):
        raise BackupError(f"非法 timestamp: {timestamp!r}")
    doms = [dm.get_domain(n) for n in domain_names]
    db_paths = {"classroom": classroom_db, "netguard": netguard_db}
    final_path = out_dir / f"backup_{mode}_{timestamp}.zip"
    tmp_path = out_dir / (final_path.name + ".part")
    if final_path.exists():
        logger.error("backup target already exists: %s", final_path)
        raise BackupError(f"目标已存在: {final_path.name}")

    def _report(**kw) -> None:
        if progress:
            progress(dict(kw))

    def _check_cancel() -> None:
        if is_cancelled and is_cancelled():
            raise BackupCancelled("备份已取消")

    manifest: dict = {
        "format_version": FORMAT_VERSION,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "server_version": _server_version(),
        "mode": mode,
        "note": note,
        "migration_versions": {
            "classroom": migration_version(classroom_db, "schema_migrations"),
            "netguard": migration_version(netguard_db, "netguard_v2_migrations"),
        },
        "domains": [],
        "domain_dependencies": {
            dom.name: list(dom.depends_on) for dom in doms if getattr(dom, "depends_on", ())
        },
        "file_hashes": {},
    }

    try:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zf:
            # ---- DB 转储:每库一个 BEGIN 快照读事务,选中域全部表跨表一致 ----
            per_db: dict[str, list[str]] = {}
            for dom in doms:
                for db_key, table in dom.tables:
                    per_db.setdefault(db_key, []).append(table)
            table_rows: dict[tuple[str, str], int] = {}
            for db_key, tables in per_db.items():
                conn = sqlite3.connect(db_paths[db_key], timeout=10)
                conn.row_factory = sqlite3.Row
                apply_pragmas(conn)
                try:
                    conn.execute("BEGIN")
                    for table in tables:
                        _check_cancel()
                        _report(phase="db", current=f"{db_key}.{table}")
                        n = 0
                        # 流式写入不预知大小,单成员超 2GiB(ZIP64_LIMIT)时
                        # close 抛 "File size too large, try using force_zip64",
                        # 必须开写前声明 zip64(真机大表/大文件资产事故)
                        with zf.open(f"db/{db_key}/{table}.ndjson", "w",
                                     force_zip64=True) as fp:
                            for row in conn.execute(f'SELECT * FROM "{table}"'):
                                fp.write(encode_row(row).encode("utf-8"))
                                fp.write(b"\n")
                                n += 1
                        table_rows[(db_key, table)] = n
                finally:
                    conn.close()

            # ---- 文件资产:流式复制 + 边写边算 sha256 ----
            def _write_chunks(arc: str, chunks: Iterable[bytes]) -> tuple[str, int]:
                digest = hashlib.sha256()
                size = 0
                with zf.open(arc, "w", force_zip64=True) as out:
                    for chunk in chunks:
                        _check_cancel()
                        digest.update(chunk)
                        out.write(chunk)
                        size += len(chunk)
                return digest.hexdigest(), size

            files_by_area: dict[str, dict] = {}
            for area, rel, src in file_entries:
                _check_cancel()
                arc = f"files/{area}/{rel}"
                if src is None:
                    if remote_fetch is None:
                        raise BackupError(f"{area}/{rel}: remote reader unavailable")
                    try:
                        digest, size = _write_chunks(arc, remote_fetch(area, rel))
                    except BackupCancelled:
                        raise
                    except Exception as exc:
                        raise BackupError(f"{area}/{rel}: remote read failed: {exc}") from exc
                else:
                    try:
                        with open(src, "rb") as inp:
                            digest, size = _write_chunks(
                                arc, iter(lambda: inp.read(_CHUNK), b""))
                    except BackupCancelled:
                        raise
                    except Exception as exc:
                        raise BackupError(f"{area}/{rel}: local read failed: {exc}") from exc
                manifest["file_hashes"][arc] = digest
                st = files_by_area.setdefault(area, {"count": 0, "bytes": 0})
                st["count"] += 1
                st["bytes"] += size
                _report(phase="files", current=arc, bytes_delta=size)

            # ---- server_config 特殊域:打包配置文件本体 ----
            if any(d.name == "server_config" for d in doms):
                _check_cancel()
                from ..config import CONFIG_PATH
                if not CONFIG_PATH.is_file():
                    raise BackupError(
                        "config/server_config.yaml: selected server_config is missing")
                try:
                    zf.write(CONFIG_PATH, "config/server_config.yaml")
                except Exception as exc:
                    raise BackupError(
                        f"config/server_config.yaml: write failed: {exc}") from exc
                _check_cancel()

            _check_cancel()
            for dom in doms:
                manifest["domains"].append({
                    "name": dom.name, "label": dom.label, "heavy": dom.heavy,
                    "depends_on": list(getattr(dom, "depends_on", ())),
                    "tables": [
                        {"db": db, "table": t, "rows": table_rows.get((db, t), 0)}
                        for db, t in dom.tables],
                    "files": [
                        {"area": s.area,
                         **files_by_area.get(s.area, {"count": 0, "bytes": 0})}
                        for s in dom.file_selectors],
                })
            _check_cancel()
            zf.writestr("manifest.json",
                        json.dumps(manifest, ensure_ascii=False, indent=1))
        _check_cancel()
        os.replace(tmp_path, final_path)
    except BackupCancelled:
        tmp_path.unlink(missing_ok=True)
        logger.info("backup cancelled, partial removed: %s", tmp_path.name)
        raise
    except BaseException as exc:
        tmp_path.unlink(missing_ok=True)
        logger.error("backup failed (partial removed: %s): %s", tmp_path.name, exc)
        raise

    logger.info("backup created: %s domains=%s files=%d",
                final_path.name, ",".join(domain_names), len(file_entries))
    return final_path

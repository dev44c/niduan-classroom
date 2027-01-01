"""SQLite 版本化迁移执行器。"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Sequence

from ..sqlite_util import apply_pragmas


@dataclass(frozen=True)
class MigrationScript:
    version: int
    name: str
    apply: Callable[[sqlite3.Connection], None]


@dataclass
class MigrationResult:
    db_name: str
    db_path: str
    current_version: int
    target_version: int
    applied_versions: list[int]
    applied_names: list[str]
    applied_at: str


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    return row is not None


def table_has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    if not table_exists(conn, table):
        return False
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(str(row["name"]) == column for row in rows)


def _validate_scripts(scripts: Sequence[MigrationScript]) -> list[MigrationScript]:
    ordered = sorted(scripts, key=lambda x: int(x.version))
    seen = set()
    for script in ordered:
        version = int(script.version)
        if version <= 0:
            raise ValueError(f"invalid migration version: {version}")
        if version in seen:
            raise ValueError(f"duplicate migration version: {version}")
        seen.add(version)
    return ordered


def run_sqlite_migrations(
    *,
    db_name: str,
    db_path: Path,
    scripts: Sequence[MigrationScript],
    history_table: str = "schema_migrations",
    connect_func: Optional[Callable[..., sqlite3.Connection]] = None,
) -> MigrationResult:
    ordered = _validate_scripts(scripts)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connector = connect_func or sqlite3.connect

    with closing(connector(db_path, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        apply_pragmas(conn)
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {history_table} (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
            """
        )
        conn.commit()

        applied_rows = conn.execute(
            f"SELECT version FROM {history_table} ORDER BY version ASC"
        ).fetchall()
        applied_versions_set = {int(row["version"]) for row in applied_rows}
        current_version = max(applied_versions_set) if applied_versions_set else 0

        applied_versions: list[int] = []
        applied_names: list[str] = []
        for script in ordered:
            if script.version in applied_versions_set:
                continue
            if script.version < current_version:
                raise RuntimeError(
                    f"{db_name}: migration history has gaps, missing version={script.version}"
                )
            try:
                script.apply(conn)
                conn.execute(
                    f"INSERT INTO {history_table}(version, name, applied_at) VALUES(?,?,?)",
                    (script.version, script.name, now_iso()),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            applied_versions.append(script.version)
            applied_names.append(script.name)

        final_rows = conn.execute(
            f"SELECT version FROM {history_table} ORDER BY version ASC"
        ).fetchall()
        final_current_version = max((int(row["version"]) for row in final_rows), default=0)
        target_version = max((script.version for script in ordered), default=final_current_version)

    return MigrationResult(
        db_name=db_name,
        db_path=str(db_path),
        current_version=final_current_version,
        target_version=target_version,
        applied_versions=applied_versions,
        applied_names=applied_names,
        applied_at=now_iso(),
    )

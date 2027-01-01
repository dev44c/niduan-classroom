"""数据库迁移命令：python -m server.db.migrate"""
from __future__ import annotations

from ..config import ensure_data_dir
from .migrations.classroom import migrate_classroom_db
from .migrations.netguard_server import migrate_netguard_server_db


def _print_report(report) -> None:
    print(
        f"[{report.db_name}] current={report.current_version} "
        f"target={report.target_version} applied={report.applied_versions or '[]'} path={report.db_path}"
    )


def main() -> None:
    data_dir = ensure_data_dir()
    classroom_report = migrate_classroom_db(data_dir / "classroom.db")
    netguard_report = migrate_netguard_server_db(data_dir / "netguard_server.db")
    _print_report(classroom_report)
    _print_report(netguard_report)


if __name__ == "__main__":
    main()

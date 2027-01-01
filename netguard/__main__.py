"""python -m netguard CLI 入口(后续阶段将实现 serve / proxy / status 等子命令)。"""
from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    argv = list(argv or sys.argv[1:])
    if not argv:
        print("netguard v2 (开发中)", file=sys.stderr)
        print("用法: python -m netguard <serve|proxy|blockpage|status>", file=sys.stderr)
        return 0
    cmd = argv[0]
    if cmd == "serve":
        print("[TODO] DNS 服务器将在 Phase 3 实现")
        return 0
    if cmd == "proxy":
        print("[TODO] HTTPS MITM 代理将在 Phase 4 实现")
        return 0
    if cmd == "blockpage":
        print("[TODO] 拦截页服务将在 Phase 5 实现")
        return 0
    if cmd == "status":
        from .db import init_db, get_rules_version
        init_db()
        print(f"netguard v2 rules_version = {get_rules_version()}")
        return 0
    print(f"未知命令: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

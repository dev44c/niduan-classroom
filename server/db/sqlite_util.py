"""SQLite 连接的统一 PRAGMA 设置。

服务端是单进程、单 worker 的 asyncio 应用,且绝大多数 DB 操作是同步 sqlite3。
默认 DELETE 日志模式下写操作锁整库,读写相撞时 connect(timeout=10) 会在事件循环
线程上忙等最多 10 秒,期间所有命令/心跳/WS 发送全部冻结。

启用 WAL 后写不再阻塞读,消除这种冻结。每个新连接都应在拿到 conn、设好 row_factory
之后立即调用 apply_pragmas()。
"""
import logging
import sqlite3

_logger = logging.getLogger("server.db")


def apply_pragmas(conn: sqlite3.Connection) -> None:
    """对一个新建的 SQLite 连接应用统一 PRAGMA。

    - journal_mode=WAL:写不阻塞读,消除整库写锁导致的事件循环冻结。
      WAL 是持久化属性(写一次即留在库文件上),但 busy_timeout / synchronous
      是按连接的,故每次新连接都要重设。
    - busy_timeout=10000:与现有 connect(timeout=10) 对齐,显式化。
    - synchronous=NORMAL:WAL 下安全(断电至多丢最后一个事务,不会损坏库),
      大幅减少写 fsync 停顿。

    网络盘 / 只读介质等可能拿不到 WAL —— 记一条告警后退回默认模式,不致命。
    """
    try:
        row = conn.execute("PRAGMA journal_mode=WAL").fetchone()
        mode = row[0] if row else None
        if mode is not None and str(mode).lower() != "wal":
            _logger.warning(
                "journal_mode=WAL not granted (got %s); falling back to default journal mode",
                mode,
            )
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA synchronous=NORMAL")
    except Exception:
        _logger.exception("apply_pragmas failed; continuing with sqlite defaults")

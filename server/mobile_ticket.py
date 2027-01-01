"""手机扫码免登录使用的一次性 ticket 存储。

设计:
  - 仅放在进程内存里。服务重启 → 未使用的 ticket 全部失效。
    重启场景罕见,且用户重新生成 QR 即可恢复,不引入 DB 依赖。
  - TTL 5 分钟: 够长以容纳"打开对话框 → 拿出手机 → 扫码"的真实操作,
    够短以限制截图被偷拍后的可滥用窗口。
  - 单次性: consume_ticket 返回 username 之后, ticket 立即从存储中删除。
    任何二次扫码 / 重放都返回 None。
  - 每次操作都顺手做一次过期清理, 避免长期堆积无用数据。
"""
from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass
from typing import Optional

TICKET_TTL_SECONDS = 5 * 60


@dataclass
class _Ticket:
    username: str
    expires_at: float
    issued_at: float


_lock = threading.Lock()
_tickets: dict[str, _Ticket] = {}


def issue_ticket(username: str) -> tuple[str, int]:
    """生成一次性 ticket,返回 (ticket, ttl_seconds)。"""
    now = time.time()
    ticket = secrets.token_urlsafe(32)
    with _lock:
        _cleanup_locked(now)
        _tickets[ticket] = _Ticket(
            username=username,
            expires_at=now + TICKET_TTL_SECONDS,
            issued_at=now,
        )
    return ticket, TICKET_TTL_SECONDS


def consume_ticket(ticket: str) -> Optional[str]:
    """校验并消费 ticket。返回绑定的 username 或 None(无效/已过期/已使用)。"""
    if not ticket:
        return None
    now = time.time()
    with _lock:
        _cleanup_locked(now)
        entry = _tickets.pop(ticket, None)
    if entry is None:
        return None
    if entry.expires_at < now:
        return None
    return entry.username


def _cleanup_locked(now: float) -> None:
    expired = [k for k, v in _tickets.items() if v.expires_at < now]
    for k in expired:
        _tickets.pop(k, None)


def clear_for_tests() -> None:
    """仅供单元测试使用。"""
    with _lock:
        _tickets.clear()

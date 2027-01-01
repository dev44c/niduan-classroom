"""Short-lived one-time tickets for browser WebSocket authentication."""
from __future__ import annotations

import secrets
import time
from threading import Lock

_tickets: dict[str, tuple[float, str, dict]] = {}
_lock = Lock()


def issue_ws_ticket(user: dict, purpose: str, ttl_sec: int = 30) -> str:
    ticket = secrets.token_urlsafe(32)
    expires_at = time.time() + max(1, int(ttl_sec))
    safe_user = {
        "sub": str(user.get("sub") or ""),
        "role": str(user.get("role") or ""),
        "user_id": user.get("user_id"),
    }
    with _lock:
        _tickets[ticket] = (expires_at, str(purpose), safe_user)
    return ticket


def consume_ws_ticket(ticket: str, purpose: str) -> dict | None:
    now = time.time()
    with _lock:
        row = _tickets.pop(str(ticket or ""), None)
        expired = [key for key, (expires_at, _, _) in _tickets.items() if expires_at < now]
        for key in expired:
            _tickets.pop(key, None)
    if row is None:
        return None
    expires_at, stored_purpose, user = row
    if expires_at < now or stored_purpose != str(purpose):
        return None
    return dict(user)

"""Community Edition visibility helpers (single-admin scope)."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Optional

from fastapi import HTTPException, status


def is_admin(current_user: dict) -> bool:
    return str(current_user.get("role") or "") == "admin"


def current_username(current_user: dict) -> str:
    return str(current_user.get("sub") or "")


def creator_filter_for(current_user: dict) -> Optional[str]:
    """Admin sees all records (None); non-admin defaults to empty filter."""
    return None if is_admin(current_user) else ""


def _assert_device_scope_sync(
    current_user: dict,
    device_ids: Sequence[str] | None = None,
    group_ids: Sequence[int] | None = None,
) -> None:
    if not is_admin(current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="admin required")


async def assert_device_scope(
    current_user: dict,
    device_ids: Sequence[str] | None = None,
    group_ids: Sequence[int] | None = None,
) -> None:
    _assert_device_scope_sync(current_user, device_ids, group_ids)


def _visible_device_ids_sync(current_user: dict) -> list[str] | None:
    return None if is_admin(current_user) else []


async def visible_device_ids(current_user: dict) -> list[str] | None:
    """Admin sees all devices (None); non-admin sees none ([])."""
    return _visible_device_ids_sync(current_user)

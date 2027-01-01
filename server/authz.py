"""Community Edition authorization dependencies (single-admin model)."""
from __future__ import annotations

import logging

from fastapi import Depends, HTTPException, status

from .auth import require_password_changed
from .db.aio import run_db
from .db.crud import get_user_by_id
from .license_guard import has_feature

logger = logging.getLogger(__name__)


async def load_current_user(user_id: int) -> dict:
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
        raise HTTPException(status_code=401, detail="invalid user")
    user = await run_db(get_user_by_id, user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="user not found")
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="admin required")
    current = {
        "user_id": user.id,
        "sub": user.username,
        "role": user.role,
        "must_change_password": bool(user.must_change_password),
    }
    return await require_password_changed(current)


def _role(current_user: dict) -> str:
    return str(current_user.get("role") or "")


def _username(current_user: dict) -> str:
    return str(current_user.get("sub") or "")


def require_admin(current_user: dict = Depends(require_password_changed)) -> dict:
    if _role(current_user) != "admin":
        logger.warning("rejected non-admin request user=%s role=%s", _username(current_user), _role(current_user))
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="admin required")
    return current_user


async def _user_feature_granted(current_user: dict, feature: str) -> bool:
    return _role(current_user) == "admin"


async def _has_user_feature(current_user: dict, feature: str) -> bool:
    return has_feature(feature) and _role(current_user) == "admin"


async def assert_user_feature(current_user: dict, feature: str | None) -> None:
    if _role(current_user) != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="admin required")
    if feature is not None and not has_feature(feature):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"feature_not_licensed:{feature}")


def require_user_feature(feature: str):
    async def _dependency(current_user: dict = Depends(require_password_changed)) -> dict:
        await assert_user_feature(current_user, feature)
        return current_user

    return _dependency


def require_any_user_feature(*features: str):
    feature_list = tuple(str(feature) for feature in features if str(feature))

    async def _dependency(current_user: dict = Depends(require_password_changed)) -> dict:
        if _role(current_user) != "admin":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="admin required")
        if any(has_feature(feature) for feature in feature_list):
            return current_user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"feature_not_licensed:{','.join(feature_list)}",
        )

    return _dependency

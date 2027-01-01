"""当前用户偏好(通用键值)。"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import require_password_changed
from ..db.aio import run_db

router = APIRouter(prefix="/api/me", tags=["用户偏好"])

# 只收白名单键,防任意键值堆积
_ALLOWED_KEYS = {
    "class_session_checkin_defaults",
}
_MAX_VALUE_LEN = 256
_KEY_MAX_LEN = {
    "class_session_checkin_defaults": 2048,
}


class PrefUpdateRequest(BaseModel):
    key: str
    value: str


def _user_id_of(current_user: dict) -> int:
    user_id = (current_user or {}).get("user_id")
    if user_id is None:
        raise HTTPException(status_code=403, detail="user_id required")
    return int(user_id)


@router.get("/prefs")
async def get_my_prefs(current_user: dict = Depends(require_password_changed)):
    from ..db import crud as _crud
    prefs = await run_db(_crud.get_user_prefs, _user_id_of(current_user))
    return {"ok": True, "prefs": prefs}


@router.put("/prefs")
async def put_my_pref(req: PrefUpdateRequest,
                      current_user: dict = Depends(require_password_changed)):
    if req.key not in _ALLOWED_KEYS:
        raise HTTPException(status_code=400, detail="unknown pref key")
    max_len = _KEY_MAX_LEN.get(req.key, _MAX_VALUE_LEN)
    if len(req.value or "") > max_len:
        raise HTTPException(status_code=400, detail="value too long")
    from ..db import crud as _crud
    await run_db(_crud.set_user_pref, _user_id_of(current_user), req.key, req.value)
    return {"ok": True}

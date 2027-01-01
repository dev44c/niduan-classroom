"""持久化同步 Provider 管理 API"""
import logging
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..auth import require_password_changed

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/sync-providers", tags=["持久化同步"])


@router.get("", dependencies=[Depends(require_password_changed)])
async def list_sync_providers():
    """查询所有已注册的同步 provider 及其启用状态。"""
    from ..websocket.sync_registry import get_registered_providers
    providers = get_registered_providers()
    return {"ok": True, "providers": providers}


class ToggleRequest(BaseModel):
    enabled: bool


@router.post("/{name}/toggle", dependencies=[Depends(require_password_changed)])
async def toggle_sync_provider(name: str, req: ToggleRequest):
    """启用或禁用某个同步 provider。"""
    from ..websocket.sync_registry import set_provider_enabled
    ok = set_provider_enabled(name, req.enabled)
    if not ok:
        return {"ok": False, "error": f"Provider '{name}' not found"}
    logger.info("sync provider %s %s", name, "enabled" if req.enabled else "disabled")
    return {"ok": True, "name": name, "enabled": req.enabled}

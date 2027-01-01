"""公告管理路由（全局广播模式）"""
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..auth import require_password_changed
from ..audit import write_audit
from ..config import get_config
from ..scoping import creator_filter_for
from ..db import (
    update_announce_visibility,
    get_announce_receipts,
    get_announce_student_status,
)
from ..db.crud import (
    now_iso,
    create_announce,
    list_announcements,
    update_announce_content,
    get_app_policy_setting,
    set_app_policy_setting,
)
from ..websocket import device_hub

# 全局公告栏可见性持久化键
_BOARD_VISIBLE_KEY = "announce_board_visible"


def _get_board_visible() -> bool:
    """读取全局公告栏可见性。默认 True（显示）。"""
    raw = (get_app_policy_setting(_BOARD_VISIBLE_KEY) or "").strip().lower()
    if raw in ("0", "false", "no", "hidden", "hide"):
        return False
    return True


def _set_board_visible(visible: bool) -> None:
    set_app_policy_setting(_BOARD_VISIBLE_KEY, "1" if visible else "0")

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/announce", tags=["公告管理"])


async def _broadcast_to_students(msg: dict) -> None:
    """公告只面向学生机:全局广播排除大屏(教学辅助工具不显示公告)。"""
    from ..db.aio import run_db
    from ..db import crud as _crud
    try:
        bs = await run_db(_crud.get_bigscreen_device_ids)
    except Exception:
        logger.exception("load bigscreen ids failed; fallback to full broadcast")
        bs = set()
    targets = [d for d in device_hub.get_online_devices() if d not in bs]
    if targets:
        await device_hub.send_to_devices(targets, msg)


# ── 请求/响应模型 ──

class CreateAnnounceRequest(BaseModel):
    title: str = ""
    message: str
    level: str = "info"  # info/warning/error/success


class VisibilityRequest(BaseModel):
    visibility: str  # visible / hidden / deleted


class BoardVisibilityRequest(BaseModel):
    visible: bool


class UpdateAnnounceRequest(BaseModel):
    title: str = ""
    message: str
    level: str = "info"


# ── 路由 ──

@router.post("")
async def create_announce_api(
    req: CreateAnnounceRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """创建全局公告并广播到所有已连接客户端。"""
    cfg = get_config()
    title = (req.title or "").strip()
    message = (req.message or "").strip()
    level = (req.level or "info").strip().lower()

    if not message:
        raise HTTPException(status_code=400, detail="message 不能为空")
    if len(title) > int(cfg.announce.title_max_length or 100):
        raise HTTPException(status_code=400, detail=f"title 超长（>{cfg.announce.title_max_length}）")
    if len(message) > int(cfg.announce.message_max_length or 2000):
        raise HTTPException(status_code=400, detail=f"message 超长（>{cfg.announce.message_max_length}）")
    if level not in ("info", "warning", "error", "success"):
        raise HTTPException(status_code=400, detail="level 必须为 info/warning/error/success")

    announce_id = str(uuid.uuid4())
    sender = str(current_user.get("sub") or "")

    try:
        batch = create_announce(
            announce_id, title=title, message=message, level=level, sender=sender,
        )
    except Exception as exc:
        logger.warning("create_announce failed: %s", exc)
        raise HTTPException(status_code=500, detail="创建公告失败")

    # 广播到所有已连接客户端
    sync_data = {
        "announce_id": announce_id,
        "title": title,
        "message": message,
        "level": level,
        "sender": sender,
        "created_at": batch.created_at,
        "visibility": "visible",
    }
    try:
        await _broadcast_to_students({
            "type": "sync",
            "module": "announce",
            "action": "new_announcement",
            "data": sync_data,
        })
    except Exception as exc:
        logger.warning("broadcast new_announcement failed: %s", exc)

    write_audit(
        action="announce.create",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"announce_id={announce_id} level={level}",
    )
    return {"ok": True, "announce_id": announce_id}


@router.get("")
async def list_announces_api(
    limit: int = 50,
    visibility: str = "",
    current_user: dict = Depends(require_password_changed),
):
    """获取公告列表（含已读统计）。教师只看自己发布的;admin 看全部。"""
    sender = creator_filter_for(current_user)
    try:
        items = list_announcements(limit=limit, visibility=visibility, sender=sender)
    except Exception as exc:
        logger.warning("list_announcements failed: %s", exc)
        items = []
    return {"ok": True, "items": items}


@router.put("/{announce_id}")
async def update_announce_api(
    announce_id: str,
    req: UpdateAnnounceRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """修改公告内容并实时同步到所有客户端。"""
    cfg = get_config()
    title = (req.title or "").strip()
    message = (req.message or "").strip()
    level = (req.level or "info").strip().lower()

    if not message:
        raise HTTPException(status_code=400, detail="message 不能为空")
    if len(title) > int(cfg.announce.title_max_length or 100):
        raise HTTPException(status_code=400, detail="title 超长")
    if len(message) > int(cfg.announce.message_max_length or 2000):
        raise HTTPException(status_code=400, detail="message 超长")
    if level not in ("info", "warning", "error", "success"):
        raise HTTPException(status_code=400, detail="level 非法")

    aid = announce_id.strip()
    if not aid:
        raise HTTPException(status_code=400, detail="announce_id 不能为空")

    ok = update_announce_content(aid, title=title, message=message, level=level)
    if not ok:
        raise HTTPException(status_code=404, detail="公告不存在")

    try:
        await _broadcast_to_students({
            "type": "sync",
            "module": "announce",
            "action": "content_update",
            "data": {
                "announce_id": aid,
                "title": title,
                "message": message,
                "level": level,
            },
        })
    except Exception as exc:
        logger.warning("broadcast content_update failed: %s", exc)

    write_audit(
        action="announce.update",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"announce_id={aid}",
    )
    return {"ok": True, "announce_id": aid}


@router.patch("/{announce_id}/visibility")
async def update_visibility_api(
    announce_id: str,
    req: VisibilityRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """修改公告可见性（visible/hidden/deleted）。"""
    vis = (req.visibility or "").strip().lower()
    if vis not in ("visible", "hidden", "deleted"):
        raise HTTPException(status_code=400, detail="visibility 必须为 visible/hidden/deleted")

    aid = announce_id.strip()
    if not aid:
        raise HTTPException(status_code=400, detail="announce_id 不能为空")

    ok = update_announce_visibility(aid, vis)
    if not ok:
        raise HTTPException(status_code=404, detail="公告不存在")

    try:
        await _broadcast_to_students({
            "type": "sync",
            "module": "announce",
            "action": "visibility_update",
            "data": {"announce_id": aid, "visibility": vis},
        })
    except Exception as exc:
        logger.warning("broadcast visibility_update failed: %s", exc)

    write_audit(
        action="announce.visibility",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"announce_id={aid} visibility={vis}",
    )
    return {"ok": True, "announce_id": aid, "visibility": vis}


@router.delete("/{announce_id}")
async def delete_announce_api(
    announce_id: str,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """删除公告（等同于设置 visibility=deleted）。"""
    aid = announce_id.strip()
    if not aid:
        raise HTTPException(status_code=400, detail="announce_id 不能为空")

    ok = update_announce_visibility(aid, "deleted")
    if not ok:
        raise HTTPException(status_code=404, detail="公告不存在")

    try:
        await _broadcast_to_students({
            "type": "sync",
            "module": "announce",
            "action": "visibility_update",
            "data": {"announce_id": aid, "visibility": "deleted"},
        })
    except Exception as exc:
        logger.warning("broadcast delete failed: %s", exc)

    write_audit(
        action="announce.delete",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"announce_id={aid}",
    )
    return {"ok": True}


@router.get("/board/visibility")
async def get_board_visibility_api(
    current_user: dict = Depends(require_password_changed),
):
    """获取全局公告栏可见性（应用于所有客户端）。"""
    _ = current_user
    return {"ok": True, "visible": _get_board_visible()}


@router.post("/board/visibility")
async def set_board_visibility_api(
    req: BoardVisibilityRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """设置全局公告栏可见性并广播到所有已连接客户端。"""
    visible = bool(req.visible)
    try:
        _set_board_visible(visible)
    except Exception as exc:
        logger.warning("set_board_visible failed: %s", exc)
        raise HTTPException(status_code=500, detail="保存设置失败")

    try:
        await _broadcast_to_students({
            "type": "sync",
            "module": "announce",
            "action": "board_visibility",
            "data": {"visible": visible},
        })
        logger.info("announce.board_visibility broadcast: visible=%s", visible)
    except Exception as exc:
        logger.warning("broadcast board_visibility failed: %s", exc)

    write_audit(
        action="announce.board_visibility",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"visible={visible}",
    )
    return {"ok": True, "visible": visible}


@router.get("/{announce_id}/receipts")
async def get_receipts_api(
    announce_id: str,
    limit: int = 500,
    current_user: dict = Depends(require_password_changed),
):
    """获取公告已读回执明细。

    返回：
    - receipts: 按设备聚合的原始回执（兼容旧接口）
    - student_status: 按学生名册分类的 {read, unread}，未签到/未上线的学生也会出现在 unread 中
    """
    _ = current_user
    aid = announce_id.strip()
    if not aid:
        return {"ok": True, "receipts": [], "student_status": {"read": [], "unread": []}}
    try:
        rows = get_announce_receipts(aid, limit=limit)
    except Exception as exc:
        logger.warning("get_announce_receipts failed: %s", exc)
        rows = []
    try:
        student_status = get_announce_student_status(aid)
    except Exception as exc:
        logger.warning("get_announce_student_status failed: %s", exc)
        student_status = {"read": [], "unread": []}
    return {"ok": True, "receipts": rows, "student_status": student_status}

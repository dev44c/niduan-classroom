"""教师网址库（收藏夹）路由。

仪表盘「打开网页」的常用网址按老师账号持久化（creator-scoped）：teacher 只看/改
自己的，admin 看全部。复用 ``sysctl`` license 特性（打开网页本就是 sysctl 能力），
不新增特性 key。
"""
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..auth import require_password_changed
from ..audit import write_audit
from ..license_guard import require_feature
from ..scoping import creator_filter_for, current_username
from ..db.crud import (
    list_teacher_url_bookmarks,
    get_teacher_url_bookmark,
    create_teacher_url_bookmark,
    update_teacher_url_bookmark,
    delete_teacher_url_bookmark,
    touch_teacher_url_bookmark,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/bookmarks",
    tags=["网址库"],
    dependencies=[Depends(require_feature("sysctl"))],
)

_MAX_TITLE = 100
_MAX_URL = 2000
_MAX_CATEGORY = 50


class CreateBookmarkRequest(BaseModel):
    title: str = ""
    url: str
    category: str = "常用"
    icon_url: str = ""
    sort_order: int = 0


class UpdateBookmarkRequest(BaseModel):
    title: Optional[str] = None
    url: Optional[str] = None
    category: Optional[str] = None
    icon_url: Optional[str] = None
    sort_order: Optional[int] = None


@router.get("")
async def list_bookmarks(current_user: dict = Depends(require_password_changed)):
    """列出当前老师的网址库；admin 看全部。"""
    created_by = creator_filter_for(current_user)
    try:
        items = list_teacher_url_bookmarks(created_by=created_by)
    except Exception as exc:
        logger.warning("list_teacher_url_bookmarks failed: %s", exc)
        items = []
    return {"ok": True, "items": items}


@router.post("")
async def create_bookmark(
    req: CreateBookmarkRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """新增一条网址书签。"""
    url = (req.url or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="url 不能为空")
    if len(url) > _MAX_URL:
        raise HTTPException(status_code=400, detail="url 超长")
    title = (req.title or "").strip()[:_MAX_TITLE] or url
    category = (req.category or "常用").strip()[:_MAX_CATEGORY] or "常用"
    icon_url = (req.icon_url or "").strip()[:_MAX_URL]
    try:
        item = create_teacher_url_bookmark(
            title=title,
            url=url,
            category=category,
            icon_url=icon_url,
            sort_order=int(req.sort_order or 0),
            created_by=current_username(current_user),
        )
    except Exception as exc:
        logger.error("create_teacher_url_bookmark failed: %s", exc)
        raise HTTPException(status_code=500, detail="创建书签失败")
    write_audit(
        action="bookmarks.create",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"url={url}",
    )
    return {"ok": True, "item": item}


@router.put("/{bookmark_id}")
async def update_bookmark(
    bookmark_id: int,
    req: UpdateBookmarkRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """更新书签。teacher 只能改自己的（跨改静默无效）。"""
    fields = req.model_dump(exclude_none=True)
    if "url" in fields:
        fields["url"] = str(fields["url"]).strip()[:_MAX_URL]
        if not fields["url"]:
            raise HTTPException(status_code=400, detail="url 不能为空")
    if "title" in fields:
        fields["title"] = str(fields["title"]).strip()[:_MAX_TITLE]
    if "category" in fields:
        fields["category"] = str(fields["category"]).strip()[:_MAX_CATEGORY] or "常用"
    try:
        item = update_teacher_url_bookmark(
            bookmark_id, created_by=creator_filter_for(current_user), **fields
        )
    except Exception as exc:
        logger.error("update_teacher_url_bookmark failed: %s", exc)
        raise HTTPException(status_code=500, detail="更新书签失败")
    if item is None:
        raise HTTPException(status_code=404, detail="书签不存在")
    return {"ok": True, "item": item}


@router.delete("/{bookmark_id}")
async def delete_bookmark(
    bookmark_id: int,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """删除书签。teacher 只能删自己的。"""
    ok = delete_teacher_url_bookmark(
        bookmark_id, created_by=creator_filter_for(current_user)
    )
    write_audit(
        action="bookmarks.delete",
        result="success" if ok else "failed",
        request=request,
        current_user=current_user,
        detail=f"bookmark_id={bookmark_id}",
    )
    return {"ok": True}


@router.post("/{bookmark_id}/touch")
async def touch_bookmark(
    bookmark_id: int,
    current_user: dict = Depends(require_password_changed),
):
    """推送后打点：累计使用次数（用于「常用靠前」排序）。"""
    item = get_teacher_url_bookmark(bookmark_id)
    if item is None:
        return {"ok": True}
    # 仅本人/admin 可打点（避免越权刷他人计数）
    cf = creator_filter_for(current_user)
    if cf is not None and str(item.get("created_by") or "") != cf:
        return {"ok": True}
    try:
        touch_teacher_url_bookmark(bookmark_id)
    except Exception as exc:
        logger.warning("touch_teacher_url_bookmark failed: %s", exc)
    return {"ok": True}

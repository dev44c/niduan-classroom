"""临时消息路由：向指定 / 全部在线设备发送一次性消息（教师"发消息"）。

与 announce（公告栏，持久化、广播给所有人）不同，message 是**纯瞬时**的：
- 在线设备立即弹窗；离线设备入队，上线后弹（TTL 1 小时，过期丢弃）。
- 不入库、不注册 sync provider，重连不会重复补发。
- 支持 content_type=code 把整条消息按等宽预格式化文本原样展示（保留缩进/空格），
  保证教师发送的代码格式无误；客户端弹窗支持复制全文。
- 支持图文混排（仅 text 模式）：正文以【图N】行内标记占位，images 携带对应的
  base64 图片，客户端在标记处内嵌渲染。图片走 WS 命令内联下发（瞬时、不落盘），
  总量受限以保证不超客户端 5MB 的 WS 帧上限。
- allow_close / allow_copy 控制学生端弹窗能否自行关闭 / 复制内容；禁止关闭的
  窗口由教师通过 POST /close 远程关闭（客户端 message 模块的 close 命令）。
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import List, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from ..auth import require_password_changed
from ..audit import write_audit
from ..license_guard import require_feature
from ..websocket import device_hub
from ..websocket.handlers import batch_send_command_nowait_or_enqueue

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/message",
    tags=["临时消息"],
    dependencies=[Depends(require_feature("message"))],
)

# 上限与 announce 保持同量级；code 模式可能整段贴代码，放宽到 20000。
_MAX_TITLE = 100
_MAX_CONTENT = 20000
# 图片内联走 WS 命令下发，客户端 WS 帧上限 5MB —— 单张 / 总量都要留足余量。
_MAX_IMAGES = 10
_MAX_IMAGE_B64 = int(1.5 * 1024 * 1024)   # 单张 base64 字符数上限
_MAX_TOTAL_B64 = int(4.0 * 1024 * 1024)   # 全部图片 base64 总量上限（WS 帧 5MB 留余量）


class MessageImage(BaseModel):
    n: int = Field(..., ge=1, le=999)        # 对应正文里的【图N】标记编号
    b64: str = Field(..., min_length=1, max_length=_MAX_IMAGE_B64)
    mime: str = Field(default="image/jpeg", max_length=64)


class SendMessageRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    to_all_online: bool = False
    title: str = Field(default="", max_length=_MAX_TITLE)
    content: str = Field(..., min_length=1, max_length=_MAX_CONTENT)
    content_type: Literal["text", "code"] = "text"
    images: List[MessageImage] = Field(default_factory=list)
    allow_close: bool = True
    allow_copy: bool = True


class CloseMessageRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)


@router.post("/send", dependencies=[Depends(require_password_changed)])
async def send_message(
    req: SendMessageRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    content = req.content
    if not content.strip():
        return {"ok": False, "error": "消息内容不能为空"}

    # 图片校验：仅 text 模式支持图文混排；数量与总量设上限（WS 帧 5MB 余量）
    if req.images:
        if req.content_type == "code":
            return {"ok": False, "error": "代码模式不支持图片"}
        if len(req.images) > _MAX_IMAGES:
            return {"ok": False, "error": f"图片最多 {_MAX_IMAGES} 张"}
        total_b64 = sum(len(img.b64) for img in req.images)
        if total_b64 > _MAX_TOTAL_B64:
            return {"ok": False, "error": "图片总大小超出限制，请删减或压缩图片"}

    # 解析目标设备：全部在线 or 指定 device_ids（去重保序）
    # 教室大屏不参与"全部在线"消息弹窗(默认排除);显式 device_ids 指定放行大屏。
    if req.to_all_online:
        online = list(device_hub.get_online_devices())
        from ..db import crud as _crud
        try:
            bs = _crud.get_bigscreen_device_ids()
        except Exception:
            logger.exception("load bigscreen ids failed; message to_all_online unfiltered")
            bs = set()
        target_ids = [d for d in online if d not in bs]
    else:
        target_ids = list(dict.fromkeys(d for d in req.device_ids if d))

    if not target_ids:
        return {"ok": False, "error": "没有可发送的目标设备"}

    sender = str(current_user.get("sub") or "")
    message_id = uuid.uuid4().hex
    created_at = datetime.now().isoformat(timespec="seconds")

    data = {
        "id": message_id,
        "title": req.title.strip(),
        "content": content,
        "content_type": req.content_type,
        "sender": sender,
        "created_at": created_at,
        "allow_close": bool(req.allow_close),
        "allow_copy": bool(req.allow_copy),
    }
    if req.images:
        data["images"] = [
            {"n": img.n, "b64": img.b64, "mime": img.mime} for img in req.images
        ]

    # 发后即忘 + 离线入队（TTL 1 小时；过期自动丢弃，避免重启后弹出陈旧消息）
    results = await batch_send_command_nowait_or_enqueue(
        device_ids=target_ids,
        module="message",
        action="show",
        data=data,
        ttl_sec=3600,
        log_message=f"message:show:{req.content_type}",
    )
    ok_count = sum(1 for v in results.values() if isinstance(v, dict) and v.get("ok"))
    logger.info(
        "[message/send] id=%s sender=%s type=%s targets=%d ok=%d all=%s imgs=%d close=%s copy=%s",
        message_id, sender, req.content_type, len(target_ids), ok_count,
        req.to_all_online, len(req.images), req.allow_close, req.allow_copy,
    )

    try:
        write_audit(
            action="message.send",
            result="success",
            request=request,
            current_user=current_user,
            detail=f"type={req.content_type} targets={len(target_ids)} all={req.to_all_online}",
        )
    except Exception as exc:
        logger.debug("write_audit failed: %s", exc)

    return {
        "ok": True,
        "message_id": message_id,
        "results": results,
        "target_count": len(target_ids),
    }


@router.post("/close", dependencies=[Depends(require_password_changed)])
async def close_message_windows(
    req: CloseMessageRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """远程关闭学生端的消息窗口（含 allow_close=False 的禁止关闭窗口）。"""
    target_ids = list(dict.fromkeys(d for d in req.device_ids if d))
    if not target_ids:
        return {"ok": False, "error": "没有可操作的目标设备"}

    results = await batch_send_command_nowait_or_enqueue(
        device_ids=target_ids,
        module="message",
        action="close",
        data={},
        ttl_sec=3600,
        log_message="message:close",
    )
    logger.info(
        "[message/close] operator=%s targets=%d",
        str(current_user.get("sub") or ""), len(target_ids),
    )

    try:
        write_audit(
            action="message.close",
            result="success",
            request=request,
            current_user=current_user,
            detail=f"targets={len(target_ids)}",
        )
    except Exception as exc:
        logger.debug("write_audit failed: %s", exc)

    return {"ok": True, "results": results, "target_count": len(target_ids)}

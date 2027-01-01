"""临时消息模块（学生端）。

接收教师从 WebUI 仪表盘"发消息"下发的一次性消息（module=message / action=show），
弹出独立窗口展示。支持 text / code 两种格式，code 模式按等宽预格式化原样保留缩进；
text 模式支持图文混排：正文里的【图N】标记处内嵌渲染 data["images"] 携带的 base64 图。

窗口行为受 allow_close / allow_copy 控制：
- allow_close=False：学生不能自行关闭，教师通过 action=close 远程关闭。
- allow_copy=False：不提供复制按钮/右键菜单，拦截 Ctrl+C 与选区。

打开中的窗口数通过 status_report(module=message) 上报（开/关即时推送），
服务端据此在仪表盘右键菜单显示"关闭消息窗口"入口。

纯瞬时：不持久化、不注册 sync provider。仅按 message id 去重，避免离线入队重连
后重复弹同一条。
"""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import Callable, Optional

from .base import BaseClientModule

_log = logging.getLogger("client.message")

# 去重表上限：只保留最近 N 条 id，防止长期运行内存增长
_SEEN_LIMIT = 512


class MessageClientModule(BaseClientModule):
    module_name = "message"

    def __init__(self, *, topmost: bool = True):
        from client.message_popup import MessagePopupController
        self._popup = MessagePopupController(topmost=topmost)
        self._seen: "OrderedDict[str, bool]" = OrderedDict()
        self._lock = threading.Lock()

    def set_status_reporter(self, reporter: Optional[Callable[[dict], None]]) -> None:
        """注册状态即时上报回调（窗口开/关时推送 open_count/no_close_count）。"""
        self._popup.set_on_windows_changed(
            (lambda stats: reporter({"ok": True, **stats})) if reporter else None
        )
        # 启动即推一次基线（重启后清掉服务端残留的旧计数）
        if reporter:
            try:
                reporter(self.get_status())
            except Exception:
                _log.debug("initial message status report failed", exc_info=True)

    def handle_command(self, action: str, data: dict) -> dict:
        if action == "close":
            closed = self._popup.close_all()
            _log.info("[message] remote close requested, closing=%d", closed)
            return {"ok": True, "closing": closed}

        if action != "show":
            return {"ok": False, "error": f"Unknown action: {action}"}

        msg_id = str((data or {}).get("id", "") or "").strip()
        content = str((data or {}).get("content", "") or "")
        if not content.strip():
            return {"ok": False, "error": "content 不能为空"}

        # 去重：相同 id 已弹过则跳过（离线入队 + 重连补发场景）
        if msg_id:
            with self._lock:
                if msg_id in self._seen:
                    return {"ok": True, "already_active": True}
                self._seen[msg_id] = True
                while len(self._seen) > _SEEN_LIMIT:
                    self._seen.popitem(last=False)

        ctype = str((data or {}).get("content_type", "text") or "text").strip().lower()
        images = (data or {}).get("images") or []
        if not isinstance(images, list):
            images = []
        try:
            shown = self._popup.show({
                "id": msg_id,
                "title": str((data or {}).get("title", "") or ""),
                "content": content,
                "content_type": ctype,
                "sender": str((data or {}).get("sender", "") or ""),
                "created_at": str((data or {}).get("created_at", "") or ""),
                "images": images,
                "allow_close": bool((data or {}).get("allow_close", True)),
                "allow_copy": bool((data or {}).get("allow_copy", True)),
            })
        except Exception as exc:
            _log.exception("show message popup failed: %s", exc)
            return {"ok": False, "error": str(exc)}

        if not shown:
            _log.warning("message popup unavailable (id=%s)", msg_id)
            return {"ok": False, "error": "message popup unavailable"}

        _log.info("[message] shown id=%s type=%s len=%d imgs=%d", msg_id, ctype, len(content), len(images))
        return {"ok": True}

    def handle_sync(self, action: str, data: dict) -> dict:
        return {"ok": False, "error": "message has no sync"}

    def get_status(self) -> dict:
        stats = self._popup.get_open_stats()
        return {"ok": True, **stats}

    def get_config(self) -> dict:
        return {}

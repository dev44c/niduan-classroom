"""公告模块（学生端）。

通过 WebSocket 接收全局公告，推送到桌面嵌入式公告栏。
不再弹窗、不再本地写日志——公告栏即是唯一展示方式。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable, Optional

from .base import BaseClientModule
from ..config import ClientConfig


def _now_iso() -> str:
    from datetime import datetime
    return datetime.now().isoformat(timespec="seconds")


class AnnounceClientModule(BaseClientModule):
    module_name = "announce"

    def __init__(self, config: ClientConfig, base_dir: Path, *, bulletin=None):
        self._cfg = config
        self._log = logging.getLogger("client.announce")
        self._bulletin = bulletin  # DesktopBulletinController

        self._event_reporter: Optional[Callable] = None
        self._checkin_active = False
        self._student_id = ""
        self._student_name = ""

    def set_event_reporter(self, fn: Callable) -> None:
        self._event_reporter = fn

    def set_checkin_state(self, active: bool, student_id: str = "", student_name: str = "") -> None:
        self._checkin_active = bool(active)
        self._student_id = str(student_id or "").strip()
        self._student_name = str(student_name or "").strip()
        if self._bulletin:
            try:
                self._bulletin.set_checkin_state(active, self._student_id, self._student_name)
            except Exception as exc:
                self._log.debug("set_checkin_state failed: %s", exc)

    # ── command handler ──

    def handle_command(self, action: str, data: dict) -> dict:
        if action != "broadcast":
            return {"ok": False, "error": f"Unknown action: {action}"}

        announce_id = str(data.get("id", "") or "").strip()
        message = str(data.get("message", "") or "").strip()
        if not message:
            return {"ok": False, "error": "message 不能为空"}

        # 推送到桌面公告栏
        if self._bulletin:
            try:
                self._bulletin.add_announcement({
                    "announce_id": announce_id,
                    "title": str(data.get("title", "") or "").strip(),
                    "message": message,
                    "level": str(data.get("level", "info") or "info").strip().lower(),
                    "created_at": _now_iso(),
                    "visibility": "visible",
                })
            except Exception as exc:
                self._log.debug("add_announcement failed: %s", exc)

        # delivered 回执
        self._send_receipt(announce_id, "delivered")
        return {"ok": True}

    # ── sync handler ──

    def handle_sync(self, action: str, data: dict) -> dict:
        if not self._bulletin:
            return {"ok": False, "error": "bulletin board not available"}

        if action == "board_sync":
            announcements = data.get("announcements") or []
            if not isinstance(announcements, list):
                return {"ok": False, "error": "invalid data"}
            self._bulletin.update_announcements(announcements)
            return {"ok": True, "count": len(announcements)}

        if action == "visibility_update":
            aid = str(data.get("announce_id", "") or "").strip()
            vis = str(data.get("visibility", "") or "").strip()
            if aid and vis:
                self._bulletin.update_visibility(aid, vis)
            return {"ok": True}

        if action == "new_announcement":
            self._bulletin.add_announcement(data)
            return {"ok": True}

        if action == "content_update":
            aid = str(data.get("announce_id", "") or "").strip()
            if aid:
                self._bulletin.update_content(
                    aid,
                    title=str(data.get("title", "") or ""),
                    message=str(data.get("message", "") or ""),
                    level=str(data.get("level", "info") or "info"),
                )
            return {"ok": True}

        if action == "board_visibility":
            visible = bool(data.get("visible", True))
            try:
                self._bulletin.set_board_visible(visible)
            except Exception as exc:
                self._log.warning("set_board_visible failed: %s", exc)
                return {"ok": False, "error": str(exc)}
            self._log.info("公告栏全局可见性同步: visible=%s", visible)
            return {"ok": True, "visible": visible}

        return {"ok": False, "error": f"unknown sync action: {action}"}

    # ── status / config ──

    def get_status(self) -> dict:
        status = {"ok": True}
        if self._bulletin:
            try:
                status.update(self._bulletin.get_status())
            except Exception:
                pass
        return status

    def get_config(self) -> dict:
        return {
            "board_enabled": bool(getattr(self._cfg.announce, "board_enabled", True)),
            "board_position": str(getattr(self._cfg.announce, "board_position", "right")),
        }

    # ── 已读回执 ──

    def _on_bulletin_read(self, announce_id: str) -> None:
        self._send_receipt(announce_id, "read")

    def _send_receipt(self, announce_id: str, event_type: str) -> None:
        if not announce_id or not self._event_reporter:
            return
        try:
            self._event_reporter({
                "type": "event",
                "module": "announce",
                "action": "receipt",
                "data": {
                    "announce_id": announce_id,
                    "event_type": event_type,
                    "status": "success",
                    "student_id": self._student_id,
                    "student_name": self._student_name,
                },
            })
        except Exception as exc:
            self._log.debug("send receipt failed: %s", exc)

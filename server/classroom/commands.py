"""Ordinary device lock/unlock; guarded automation locks use a separate service."""
from __future__ import annotations

import json
import logging

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError

from ..authz import assert_user_feature, load_current_user
from ..db.aio import run_db
from ..scoping import assert_device_scope
from ..websocket import device_hub
from ..websocket.handlers import batch_send_command, batch_send_command_or_enqueue

logger = logging.getLogger(__name__)


class _LockOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = ""
    bg_color: str = ""
    text_color: str = ""
    title: str = ""
    lock_input: bool = False
    lock_keyboard: bool = True
    lock_mouse: bool = True
    lock_sound: bool = False


async def control_devices(
    current_user: dict, *, action: str, device_ids: list[str], options: dict,
    request_key: str | None = None, allow_offline: bool = True,
) -> dict:
    """Preserve raw device receipts; top-level ok only means dispatch was handled.

    request_key is reserved for the caller's action ledger, not a deduplication
    guarantee here. Online-only sends never create durable lock intent, even if
    the connection disappears after the initial online check.
    """
    device_ids = list(dict.fromkeys(
        value.strip() for value in device_ids
        if isinstance(value, str) and value.strip() and len(value.strip()) <= 64
    ))
    if not device_ids:
        raise HTTPException(status_code=400, detail="device_ids 不能为空")
    if action not in {"lock_screen", "unlock_screen"}:
        raise HTTPException(status_code=400, detail="不支持的 action")
    try:
        opts = _LockOptions.model_validate(options)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail="invalid lock options") from exc

    current_user = await load_current_user(current_user.get("user_id"))
    await assert_user_feature(current_user, "classroom.lock")
    await assert_device_scope(current_user, device_ids=device_ids)

    def _prepare_and_persist() -> dict:
        from ..db import batch_set_device_lock_state, cancel_pending_commands, get_app_policy_setting
        lock_options: dict = {}
        if action == "lock_screen":
            try:
                saved = json.loads(get_app_policy_setting("lock_screen_defaults") or "{}")
            except (ValueError, TypeError):
                saved = {}
            merged = {k: v for k, v in saved.items() if k in _LockOptions.model_fields} if isinstance(saved, dict) else {}
            for key, limit in (("message", 200), ("bg_color", 20), ("text_color", 20), ("title", 50)):
                value = getattr(opts, key)
                if value:
                    merged[key] = value.strip()[:limit]
            if opts.lock_input:
                merged.update(lock_input=True, lock_keyboard=opts.lock_keyboard, lock_mouse=opts.lock_mouse)
            elif "lock_input" not in merged:
                merged["lock_input"] = False
            if opts.lock_sound:
                merged["lock_sound"] = True
            elif "lock_sound" not in merged:
                merged["lock_sound"] = False
            lock_options = {k: v for k, v in merged.items() if v is not None and v != ""}
        if allow_offline:
            batch_set_device_lock_state(
                device_ids, "locked" if action == "lock_screen" else "",
                lock_options=lock_options or None,
            )
        # Removing existing deferred locks on explicit unlock is safe in either mode.
        if action == "unlock_screen":
            cancel_pending_commands(device_ids, module="classroom", action="lock_screen")
        return lock_options

    lock_options = await run_db(_prepare_and_persist)
    if allow_offline:
        try:
            for did in device_ids:
                await device_hub._notify_subscribers({
                    "type": "device_state_changed", "device_id": did,
                    "lock_screen": action == "lock_screen",
                })
        except Exception:
            logger.exception("broadcast lock_screen state failed")
        results = await batch_send_command_or_enqueue(
            device_ids, module="classroom", action=action, data=lock_options,
            timeout=10.0, ttl_sec=3600, log_message=f"classroom:{action}",
        )
    else:
        online_ids = [did for did in device_ids if device_hub.get_connection(did) is not None]
        results = {did: {"ok": False, "error": "device offline"}
                   for did in device_ids if did not in online_ids}
        results.update(await batch_send_command(
            online_ids, module="classroom", action=action, data=lock_options,
            timeout=10.0, log_message=f"classroom:{action}",
        ))
    return {"ok": True, "results": results,
            "queued_count": sum(1 for receipt in results.values() if receipt.get("queued"))}

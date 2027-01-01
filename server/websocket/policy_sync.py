"""Unified non-blocking policy sync bus for NetGuard, AppPolicy, and FileControl.

Design goals:
- HTTP rule/toggle/setting mutations write DB, bump domain version, call
  ``schedule_policy_sync(domain, target_device_ids)``, and return immediately
  without waiting for online client ACKs or 10-30s timeouts.
- Rapid successive edits within the same domain coalesce into one background
  dispatch via a short debounce window.
- Online devices receive fire-and-forget WS frames via ``device_hub.send_to_device``
  (no ``request_id``, no blocking Future, no offline timeout spam in ``sync_logs``).
- Offline devices converge automatically on reconnect via ``sync_registry``;
  online devices also self-heal via ``heartbeat_ack.policy_versions`` + client
  ``event: sync/pull`` if a fire-and-forget frame was ever dropped.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from typing import Dict, Iterable, List, Optional, Set

from ..db.aio import run_db
from .hub import device_hub

logger = logging.getLogger(__name__)

VALID_DOMAINS = ("netguard", "app_policy", "filemanager")

DOMAIN_TO_PROVIDER: Dict[str, str] = {
    "netguard": "netguard",
    "app_policy": "classroom.app_policy",
    "filemanager": "filemanager.locks",
}

_DEBOUNCE_SEC = 0.08

_ver_lock = threading.Lock()
_policy_versions: Dict[str, str] = {}
_versions_seeded = False

# Per-domain pending targets for coalescing:
# None means "all online devices"; a set[str] means only those specific devices.
_pending_targets: Dict[str, Optional[Set[str]]] = {}
_pending_tasks: Dict[str, asyncio.Task] = {}


def _seed_versions_if_needed() -> None:
    global _versions_seeded
    if _versions_seeded:
        return
    with _ver_lock:
        if _versions_seeded:
            return
        try:
            from ..routers.netguard import _get_settings_dict
            ng_ver = str(_get_settings_dict().get("rules_version") or "").strip()
            if ng_ver and "netguard" not in _policy_versions:
                _policy_versions["netguard"] = ng_ver
        except Exception:
            pass
        try:
            from ..db.crud import get_app_policy_setting, get_file_control_version
            ap_ver = str(get_app_policy_setting("policy_version") or "").strip()
            if ap_ver and "app_policy" not in _policy_versions:
                _policy_versions["app_policy"] = ap_ver
            fc_ver = str(get_file_control_version() or "").strip()
            if fc_ver and "filemanager" not in _policy_versions:
                _policy_versions["filemanager"] = fc_ver
        except Exception:
            pass
        _versions_seeded = True


def set_policy_version(domain: str, version: str) -> str:
    """Update the in-memory version token exposed in ``heartbeat_ack``."""
    ver = str(version or "").strip()
    if domain in VALID_DOMAINS and ver:
        with _ver_lock:
            _policy_versions[domain] = ver
    return ver


def bump_domain_version(domain: str, version: Optional[str] = None) -> str:
    """Generate (or store) a fresh non-colliding version token for a domain."""
    ver = str(version or "").strip() or uuid.uuid4().hex[:12]
    return set_policy_version(domain, ver)


def get_policy_versions() -> Dict[str, str]:
    """Return O(1) in-memory snapshot of current policy versions (zero DB I/O)."""
    if not _versions_seeded:
        # Never block the event loop if called before startup; lazy-seed only
        # once versions exist or when explicitly seeded via set_policy_version.
        with _ver_lock:
            return dict(_policy_versions)
    with _ver_lock:
        return dict(_policy_versions)


def seed_policy_versions_sync() -> Dict[str, str]:
    """Explicitly load initial domain versions from DB (call on startup / in run_db)."""
    _seed_versions_if_needed()
    with _ver_lock:
        return dict(_policy_versions)


def _is_domain_licensed(domain: str) -> bool:
    provider = DOMAIN_TO_PROVIDER.get(domain, "")
    if not provider:
        return True
    try:
        from ..license_guard import is_provider_allowed
        return bool(is_provider_allowed(provider))
    except Exception:
        return True


def _build_domain_messages_sync(
    domain: str,
    device_ids: List[str],
    *,
    explicit_targets: bool = False,
) -> Dict[str, List[dict]]:
    """Synchronously build per-device fire-and-forget WS frames (runs in threadpool)."""
    out: Dict[str, List[dict]] = {}
    if not device_ids:
        return out

    if domain == "netguard":
        from ..routers.netguard import build_device_config
        for did in device_ids:
            try:
                cfg = build_device_config(did)
                if cfg:
                    out[did] = [{
                        "type": "sync",
                        "module": "netguard",
                        "action": "push_rules",
                        "data": cfg,
                    }]
            except Exception as exc:
                logger.warning("policy_sync build netguard failed for %s: %s", did, exc)
        return out

    if domain == "app_policy":
        from ..db.crud import get_app_policy_setting
        from ..routers.classroom import build_app_policy_config
        try:
            interval = int(get_app_policy_setting("guardian_interval_sec") or "5")
        except Exception:
            interval = 5
        for did in device_ids:
            try:
                policy = build_app_policy_config(did)
                guardian_on = bool(
                    policy.get("blacklist_enabled") or policy.get("whitelist_enabled")
                )
                out[did] = [{
                    "type": "sync",
                    "module": "classroom",
                    "action": "push",
                    "data": {
                        "app_policy": policy,
                        "guardian_enabled": guardian_on,
                        "guardian_interval_sec": interval,
                    },
                }]
            except Exception as exc:
                logger.warning("policy_sync build app_policy failed for %s: %s", did, exc)
        return out

    if domain == "filemanager":
        from ..db import crud
        for did in device_ids:
            try:
                rows = crud.get_device_file_locks(did)
                cfg = crud.get_effective_intercept_config(did)
                lock_items = [
                    {
                        "path": r["path"],
                        "reason": r.get("reason", ""),
                        "level": r.get("level", "readonly"),
                    }
                    for r in rows
                ]
                out[did] = [
                    {
                        "type": "command",
                        "module": "filemanager",
                        "action": "sync_locks",
                        "data": {"locks": lock_items},
                    },
                    {
                        "type": "command",
                        "module": "filemanager",
                        "action": "sync_intercept_rules",
                        "data": cfg,
                    },
                ]
            except Exception as exc:
                logger.warning("policy_sync build filemanager failed for %s: %s", did, exc)
        return out

    return out


async def _send_batch_fire_and_forget(per_device_msgs: Dict[str, List[dict]]) -> int:
    """Fan out fire-and-forget frames concurrently; returns count of notified devices."""
    if not per_device_msgs:
        return 0

    async def _send_one(did: str, msgs: List[dict]) -> bool:
        ok = False
        for msg in msgs:
            try:
                sent = await device_hub.send_to_device(did, msg)
                if sent:
                    ok = True
            except Exception as exc:
                logger.debug("policy_sync send failed device=%s err=%s", did, exc)
        return ok

    results = await asyncio.gather(
        *(_send_one(did, msgs) for did, msgs in per_device_msgs.items()),
        return_exceptions=True,
    )
    return sum(1 for r in results if r is True)


async def dispatch_policy_sync_now(
    domain: str,
    target_device_ids: Optional[Iterable[str]] = None,
) -> dict:
    """Immediately fan out fire-and-forget policy configs to online devices (no ACK wait)."""
    if domain not in VALID_DOMAINS:
        return {"ok": False, "notified": 0, "online_count": 0, "error": f"unknown domain: {domain}"}
    if not _is_domain_licensed(domain):
        return {"ok": True, "notified": 0, "online_count": 0, "skipped": "unlicensed"}

    online = list(device_hub.get_online_devices())
    if target_device_ids is not None:
        wanted = {str(d).strip() for d in target_device_ids if str(d or "").strip()}
        targets = [d for d in online if d in wanted]
    else:
        targets = online

    if not targets:
        return {"ok": True, "notified": 0, "online_count": 0}

    per_device_msgs = await run_db(
        _build_domain_messages_sync,
        domain,
        targets,
        explicit_targets=(target_device_ids is not None),
    )
    notified = await _send_batch_fire_and_forget(per_device_msgs)
    return {"ok": True, "notified": notified, "online_count": len(targets)}


async def _debounced_runner(domain: str) -> None:
    try:
        await asyncio.sleep(_DEBOUNCE_SEC)
        targets = _pending_targets.pop(domain, None)
        _pending_tasks.pop(domain, None)
        await dispatch_policy_sync_now(domain, targets)
    except asyncio.CancelledError:
        return
    except Exception:
        logger.exception("policy_sync background dispatch failed for domain=%s", domain)
    finally:
        if _pending_tasks.get(domain) is asyncio.current_task():
            _pending_tasks.pop(domain, None)


def schedule_policy_sync(
    domain: str,
    target_device_ids: Optional[Iterable[str]] = None,
) -> dict:
    """Schedule a non-blocking, coalesced fire-and-forget sync for ``domain``.

    Safe to call from any async route handler; returns immediately with
    ``{"scheduled": True, "online_count": N}`` without waiting for client ACKs.
    """
    if domain not in VALID_DOMAINS:
        return {"scheduled": False, "online_count": 0}

    online = set(device_hub.get_online_devices())
    if target_device_ids is None:
        _pending_targets[domain] = None
        online_count = len(online)
    else:
        wanted = {str(d).strip() for d in target_device_ids if str(d or "").strip()}
        if domain in _pending_targets and _pending_targets[domain] is None:
            # Already scheduled for all devices — keep broader scope.
            pass
        else:
            existing = _pending_targets.get(domain)
            if existing is None:
                _pending_targets[domain] = set(wanted)
            else:
                existing.update(wanted)
        online_count = len(online & wanted)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # Called outside an event loop (e.g., synchronous unit tests)
        _pending_targets.pop(domain, None)
        return {"scheduled": False, "online_count": online_count}

    existing_task = _pending_tasks.get(domain)
    if existing_task is None or existing_task.done():
        _pending_tasks[domain] = loop.create_task(_debounced_runner(domain))
    return {"scheduled": True, "online_count": online_count}


def schedule_all_control_syncs(target_device_ids: Optional[Iterable[str]] = None) -> Dict[str, dict]:
    """Schedule non-blocking sync across all three control domains (e.g., group reassignment)."""
    return {
        domain: schedule_policy_sync(domain, target_device_ids)
        for domain in VALID_DOMAINS
    }

"""Shared, scoped classroom admission and SELECT-only attendance queries.

The assistant layers its AI permission/review above these ordinary checkin
services. Transactional request keys preserve one business creation on retry.
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from ..authz import assert_user_feature, load_current_user
from ..db import crud
from ..db.aio import run_db
from ..scoping import _assert_device_scope_sync
from ..websocket.handlers import batch_send_command_or_enqueue
from .checkin_auth import build_checkin_command_data, is_device_force_active


class _StartArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field("", max_length=100)
    class_name: str = Field("", max_length=100)
    class_names: list[str] | None = Field(None, max_length=50)
    expires_in_sec: int = Field(5400, ge=60, le=28800)
    end_at: str | None = None
    timezone: str | None = None
    device_ids: list[str] = Field(default_factory=list)
    group_ids: list[int] = Field(default_factory=list)
    require_password: StrictBool = True
    checkin_mode: str = Field("", max_length=20)
    checkin_secret: str = Field("", max_length=64)
    late_after_min: int = Field(0, ge=0, le=480)
    force_checkin: StrictBool = False
    force_topmost_interval_sec: int = Field(3, ge=1, le=30)
    force_emergency_code: str = Field("", max_length=32)
    checkout_enabled: StrictBool = False
    checkout_trigger: str = Field("manual", max_length=16)
    checkout_before_end_min: int = Field(5, ge=1, le=120)
    checkout_mode: str = Field("button", max_length=20)
    checkout_secret: str = Field("", max_length=64)
    checkout_force: StrictBool = False
    force: StrictBool = False


async def _authorize(current_user: dict) -> dict:
    user = await load_current_user(current_user.get("user_id"))
    await assert_user_feature(user, "classroom.checkin")
    return user


def _devices(values: list[str]) -> list[str]:
    if any(not isinstance(v, str) or not v.strip() or len(v.strip()) > 64 for v in values):
        raise HTTPException(400, "invalid device_ids")
    return list(dict.fromkeys(v.strip() for v in values))


def _assert_scope(user: dict, session: dict) -> None:
    """Called in the outer DB worker, before child projection/lifecycle writes."""
    targets = crud._cs_json_loads_list(session.get("target_device_ids_json", "[]"))
    groups = crud._cs_json_loads_list(session.get("target_group_ids_json", "[]"))
    _assert_device_scope_sync(user, targets, groups)
    if user["role"] != "admin":
        allowed = set(crud.list_group_names_for_teacher(user["user_id"]))
        if set(crud._cs_row_class_names(session)) - allowed:
            raise HTTPException(403, "target class out of scope")


def _validate_start_targets(user: dict, classes: list[str], devices: list[str], groups: list[int], *, require_classes: bool = True) -> list[str]:
    if require_classes and not classes:
        raise HTTPException(400, "class_names required")
    if any(g <= 0 for g in groups):
        raise HTTPException(400, "invalid group_ids")
    with crud.get_db() as conn:
        known_classes = {str(r[0]) for r in conn.execute(
            "SELECT class_name FROM students WHERE TRIM(COALESCE(class_name,''))<>'' "
            "UNION SELECT class_name FROM student_class_memberships "
            "UNION SELECT name FROM device_groups"
        )}
        if set(classes) - known_classes:
            raise HTTPException(400, "unknown class_names")
        known_groups = {int(r[0]) for r in conn.execute("SELECT id FROM device_groups")}
        if set(groups) - known_groups:
            raise HTTPException(400, "unknown group_ids")
        known_devices = {str(r[0]) for r in conn.execute("SELECT id FROM devices")}
        if set(devices) - known_devices:
            raise HTTPException(400, "unknown device_ids")
    _assert_device_scope_sync(user, devices, groups)
    if user["role"] != "admin" and set(classes) - set(crud.list_group_names_for_teacher(user["user_id"])):
        raise HTTPException(403, "target class out of scope")
    targets = list(dict.fromkeys(devices + crud.get_command_target_ids_by_group_ids(groups)))
    if not targets:
        raise HTTPException(400, "device_ids 不能为空")
    # Check the whole resolved set, never intersect silently with teacher scope.
    _assert_device_scope_sync(user, targets, groups)
    return targets


def _school_zone() -> ZoneInfo:
    """Resolve default classroom timezone (Community Edition)."""
    import os
    name = (os.environ.get("CLASSROOM_TIMEZONE") or "Asia/Shanghai").strip() or "Asia/Shanghai"
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
        raise HTTPException(400, "invalid school timezone configuration") from exc


def _duration(args: _StartArguments, school_zone: ZoneInfo) -> tuple[int, str]:
    if not args.end_at:
        return args.expires_in_sec, ""
    try:
        zone = ZoneInfo(args.timezone) if args.timezone else school_zone
        end = datetime.fromisoformat(args.end_at)
        if "T" not in args.end_at and " " not in args.end_at:
            raise ValueError("date and time required")
        if end.tzinfo is None:
            if not args.timezone:
                raise ValueError("explicit timezone required")
            first, second = end.replace(tzinfo=zone, fold=0), end.replace(tzinfo=zone, fold=1)
            if first.utcoffset() != second.utcoffset():
                raise ValueError("ambiguous or nonexistent time")
            if first.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != end:
                raise ValueError("nonexistent time")
            end = first
        duration = int((end.astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds())
        if not 60 <= duration <= 28800:
            raise ValueError("duration outside 60-28800 seconds")
        return duration, end.astimezone(zone).isoformat(timespec="seconds")
    except (ValueError, TypeError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(400, "end_at requires an unambiguous full date/time and timezone within 60-28800 seconds") from exc


def _command_data(session: dict, *, device_id: str = "") -> dict:
    return build_checkin_command_data(session, device_id=device_id)


async def start_session(current_user: dict, *, arguments: dict, request_key: str | None = None) -> dict:
    return await _start_session(current_user, arguments=arguments, request_key=request_key)


async def start_session_legacy(current_user: dict, *, arguments: dict, ip: str, user_agent: str, dispatch) -> dict:
    """The manual HTTP flow also supports device-only lessons without a roster."""
    return await _start_session(
        current_user, arguments=arguments, ip=ip, user_agent=user_agent,
        dispatch=dispatch, require_classes=False,
    )


async def _start_session(current_user: dict, *, arguments: dict, request_key: str | None = None, ip: str = "", user_agent: str = "", dispatch=None, require_classes: bool = True) -> dict:
    user = await _authorize(current_user)
    try:
        args = _StartArguments.model_validate(arguments)
    except ValidationError as exc:
        raise HTTPException(400, "invalid session arguments") from exc
    classes = crud._cs_normalize_class_names(args.class_name, args.class_names)
    devices = _devices(args.device_ids)
    groups = list(dict.fromkeys(args.group_ids))
    import hashlib
    import json
    request_hash = hashlib.sha256(json.dumps(args.model_dump(), ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest() if request_key is not None else None
    def work():
        zone = _school_zone()
        if request_key is not None:
            try:
                previous = crud.get_class_session_by_request(user_id=user["user_id"], request_key=request_key, request_hash=request_hash)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            if previous:
                _assert_scope(user, previous["session"])
                return previous, 0, previous["session"]["expires_at_utc"] if args.end_at else "", args.timezone or zone.key
        duration, end_at = _duration(args, zone)
        targets = _validate_start_targets(user, classes, devices, groups, require_classes=require_classes)
        if not args.force:
            count = crud.count_active_students_for_classes(classes)
            if count > len(targets):
                return {"ok": False, "capacity": {"student_count": count, "device_count": len(targets), "overflow": count-len(targets)}}, duration, end_at, zone.key
        try:
            result = crud.create_class_session(
                title=args.title, class_names=classes, expires_in_sec=duration,
                target_device_ids=targets, target_group_ids=groups,
                created_by=user["sub"], created_by_user_id=user["user_id"],
                ip=ip, user_agent=user_agent, require_password=args.require_password,
                checkin_mode=args.checkin_mode, checkin_secret=args.checkin_secret,
                late_after_min=args.late_after_min,
                force_checkin=args.force_checkin,
                force_topmost_interval_sec=args.force_topmost_interval_sec,
                force_emergency_code=args.force_emergency_code,
                checkout_enabled=args.checkout_enabled,
                checkout_trigger=args.checkout_trigger,
                checkout_before_end_min=args.checkout_before_end_min,
                checkout_mode=args.checkout_mode,
                checkout_secret=args.checkout_secret,
                checkout_force=args.checkout_force,
                expires_at_utc=datetime.fromisoformat(end_at).astimezone(timezone.utc).isoformat() if end_at else None,
                request_key=request_key, request_hash=request_hash,
            )
            return result, duration, end_at, args.timezone or zone.key
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    result, duration, end_at, zone_name = await run_db(work)
    if result.get("ok") is False:
        return result
    session = result["session"]
    if result.get("idempotent_replay"):
        # Persisted intent may predate a crash at dispatch. This is a query of
        # the original resource; callers must reconcile, never auto resend.
        response = {"ok":True, **result, "send_results":{}}
        if end_at:
            response.update(end_at=datetime.fromisoformat(session["expires_at_utc"]).astimezone(ZoneInfo(zone_name)).isoformat(timespec="seconds"), timezone=zone_name)
        return response
    receipts = await (dispatch or batch_send_command_or_enqueue)(
        result["target_device_ids"], module="classroom", action="class_checkin_start",
        data=_command_data(session), timeout=5.0, ttl_sec=duration,
        log_message=f"class_session:checkin_start:{session['id']}",
    )
    response = {"ok": True, **result, "send_results": receipts}
    if end_at:
        response.update(end_at=end_at, timezone=zone_name)
    return response


def _expiry_metadata(session: dict, zone: ZoneInfo) -> dict:
    # Existing naive timestamps are school-local at this boundary, never rewritten.
    now = datetime.now(timezone.utc)
    raw = str(session.get("expires_at_utc") or session.get("expires_at") or "")
    expired = False
    if raw:
        try:
            end = datetime.fromisoformat(raw)
            if end.tzinfo is None:
                end = end.replace(tzinfo=zone)
            expired = now > end.astimezone(timezone.utc)
        except ValueError:
            pass
    return {"is_expired": expired, "evaluated_at": now.isoformat(timespec="seconds"), "timezone": zone.key}


async def _query(current_user: dict, *, session_id: int, legacy: bool) -> dict:
    user = await _authorize(current_user)
    owner = None if user["role"] == "admin" else user["user_id"]
    loader = crud.get_class_session_detail if legacy else crud.get_class_session_snapshot
    def work():
        detail = loader(
            int(session_id), created_by_user_id=owner,
            authorize=lambda row: _assert_scope(user, row), linked_visible=lambda row: _visible(user, row),
        )
        if not detail:
            raise HTTPException(404, "session not found")
        if not legacy:
            detail.update(_expiry_metadata(detail["session"], _school_zone()))
        return {"ok": True, **detail}
    return await run_db(work)


async def query_session(current_user: dict, *, session_id: int) -> dict:
    """Pure query: expired status is derived without finalizing persisted rows."""
    return await _query(current_user, session_id=session_id, legacy=False)


async def query_session_legacy(current_user: dict, *, session_id: int) -> dict:
    return await _query(current_user, session_id=session_id, legacy=True)


async def list_attendance(current_user: dict, *, session_id: int, filters: dict, limit: int, offset: int) -> dict:
    allowed = {"status", "display_status", "student_id", "keyword", "class_name", "has_checkin"}
    if not isinstance(filters, dict) or set(filters) - allowed:
        raise HTTPException(400, "invalid attendance filters")
    result = await query_session(current_user, session_id=session_id)
    rows = [{**r, "is_extra": False} for r in result["roster"]]
    rows.extend({**r, "has_checkin": True, "display_status": "present", "is_extra": True} for r in result["extras"])
    status = filters.get("display_status", filters.get("status"))
    keyword = str(filters.get("keyword") or "").casefold().strip()
    items = [row for row in rows if
        (not status or row.get("display_status") == status) and
        (not filters.get("student_id") or row.get("student_id") == filters["student_id"]) and
        (not filters.get("class_name") or row.get("student_class") == filters["class_name"]) and
        ("has_checkin" not in filters or bool(row.get("has_checkin")) == filters["has_checkin"]) and
        (not keyword or keyword in str(row.get("student_id", "")).casefold() or keyword in str(row.get("student_name", "")).casefold())]
    limit, offset = max(1, min(int(limit), 200)), max(0, int(offset))
    return {"ok": True, "session_id": int(session_id), "items": items[offset:offset+limit], "total": len(items),
            "limit": limit, "offset": offset, "stats": result["stats"],
            **{k: result[k] for k in ("is_expired", "evaluated_at", "timezone")}}


async def resend_checkin(current_user: dict, *, session_id: int, device_ids: list[str]) -> dict:
    return await resend_checkin_legacy(current_user, session_id=session_id, device_ids=device_ids)


async def resend_checkin_legacy(current_user: dict, *, session_id: int, device_ids: list[str], dispatch=None) -> dict:
    # A write admission; use the pure loader so an ended class cannot send again.
    detail = await query_session(current_user, session_id=session_id)
    session = detail["session"]
    if session.get("status") != "active" or detail["is_expired"]:
        raise HTTPException(400, "课堂已结束")
    explicit = _devices(device_ids)
    session_targets = crud._cs_json_loads_list(session.get("target_device_ids_json", "[]"))
    if set(explicit) - set(session_targets):
        raise HTTPException(400, "device_ids outside session targets")
    bound = {b["device_id"] for b in detail["active_bindings"]}
    targets = [d for d in (explicit or detail["unbound_device_ids"]) if d not in bound]
    if not targets:
        return {"ok": True, "message": "没有需要发送的设备", "send_results": {}}
    ttl = 300
    if session.get("expires_at_utc") or session.get("expires_at"):
        end = datetime.fromisoformat(session.get("expires_at_utc") or session["expires_at"])
        if end.tzinfo is None:
            end = end.replace(tzinfo=ZoneInfo(detail["timezone"]))
        ttl = max(30, int((end.astimezone(timezone.utc)-datetime.now(timezone.utc)).total_seconds()))
    forced_targets = [d for d in targets if is_device_force_active(session, d, for_checkout=False)]
    normal_targets = [d for d in targets if d not in set(forced_targets)]
    sender = dispatch or batch_send_command_or_enqueue
    receipts: dict = {}
    if forced_targets:
        r1 = await sender(
            forced_targets, module="classroom", action="class_checkin_start",
            data=_command_data(session, device_id=forced_targets[0]),
            timeout=5.0, ttl_sec=ttl, log_message=f"class_session:resend_checkin:{session_id}",
        )
        if isinstance(r1, dict):
            receipts.update(r1)
    if normal_targets:
        r2 = await sender(
            normal_targets, module="classroom", action="class_checkin_start",
            data=_command_data(session, device_id=normal_targets[0]),
            timeout=5.0, ttl_sec=ttl, log_message=f"class_session:resend_checkin:{session_id}",
        )
        if isinstance(r2, dict):
            receipts.update(r2)
    return {"ok": True, "send_results": receipts, "target_count": len(targets)}


def _visible(user: dict, session: dict) -> bool:
    try:
        _assert_scope(user, session)
        return True
    except HTTPException as exc:
        if exc.status_code == 403:
            return False
        raise


async def get_active_session_legacy(current_user: dict) -> dict:
    user = await _authorize(current_user)
    detail = await run_db(
        crud.get_active_class_session,
        created_by_user_id=None if user["role"] == "admin" else user["user_id"],
        visible=lambda row: _visible(user, row),
    )
    if not detail:
        return {"ok": True, "active": False, "session": None}
    return {"ok": True, "active": True, **detail}


async def list_sessions(current_user: dict, *, filters: dict, limit: int = 20, offset: int = 0) -> dict:
    user = await _authorize(current_user)
    allowed = {"keyword", "start_date", "end_date", "status", "class_name"}
    if set(filters) - allowed:
        raise HTTPException(400, "invalid session filters")
    args = {k: str(v or "").strip() or None for k, v in filters.items()}
    args.update(created_by_user_id=None if user["role"] == "admin" else user["user_id"], visible=lambda row: _visible(user, row))
    def work():
        return {"ok": True, "sessions": crud.list_class_sessions(limit=limit, offset=offset, **args), "total": crud.count_class_sessions(**args)}
    return await run_db(work)


async def list_class_names(current_user: dict) -> dict:
    user = await _authorize(current_user)
    names = await run_db(
        crud.list_class_session_class_names,
        created_by_user_id=None if user["role"] == "admin" else user["user_id"],
        visible=lambda row: _visible(user, row),
    )
    return {"ok": True, "class_names": names}

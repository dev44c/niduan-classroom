"""WebSocket 消息处理器"""
import asyncio
import base64
import json
import logging
import time
from typing import Dict, Any, Optional

from .hub import device_hub, DeviceConnection

_logger = logging.getLogger(__name__)

# ── 屏幕监看帧缓存 ──
# 每台设备最新一帧，供 REST /cached-frames 及 admin WS 推送使用。
# 帧体以原始 JPEG bytes 存储（不再保留 base64）：WS 推送走二进制零拷贝，
# 仅 REST /cached-frames 在页面刷新这种低频场景按需 base64 一次。
_screenwatch_frame_cache: Dict[str, dict] = {}
# 记录当前活跃的 screenwatch 推流参数（仅在仍有 admin 帧订阅者时于设备重连后自动恢复）
_active_screenwatch_params: Dict[str, dict] = {}
# 流状态世代号：每次新开/刷新推流递增，用于防止延迟空闲清理误删新开的流
_screenwatch_stream_epoch: int = 0
# 所有帧订阅者断开后的延迟停流任务（留出页面刷新/短时重连宽限期）
_idle_screenwatch_cleanup_task: Optional[asyncio.Task] = None
_idle_screenwatch_cleanup_epoch: int = -1
_SCREENWATCH_IDLE_STOP_GRACE_SEC = 12.0
# 兜底默认（与 screenwatch.max_cached_devices 默认值一致）；实际上限走 _screenwatch_cache_limit()。
_SCREENWATCH_MAX_CACHED = 200


def cancel_idle_screenwatch_cleanup() -> None:
    """取消待执行的无人监看自动停流任务。"""
    global _idle_screenwatch_cleanup_task, _idle_screenwatch_cleanup_epoch
    task = _idle_screenwatch_cleanup_task
    _idle_screenwatch_cleanup_task = None
    _idle_screenwatch_cleanup_epoch = -1
    if task is not None and not task.done():
        task.cancel()


def remember_screenwatch_stream(device_id: str, params: dict) -> None:
    global _screenwatch_stream_epoch
    if device_id and isinstance(params, dict):
        _active_screenwatch_params[device_id] = dict(params)
        _screenwatch_stream_epoch += 1
        cancel_idle_screenwatch_cleanup()


def forget_screenwatch_stream(device_id: str) -> None:
    if device_id:
        _active_screenwatch_params.pop(device_id, None)


def list_active_screenwatch_devices() -> list[str]:
    return list(_active_screenwatch_params.keys())


def get_active_screenwatch_params(device_id: str) -> Optional[dict]:
    p = _active_screenwatch_params.get(device_id)
    return dict(p) if isinstance(p, dict) else None


async def _cleanup_idle_screenwatch_streams(delay_sec: float, expected_epoch: int) -> None:
    """宽限期结束后若仍无任何帧订阅者且未新开流，自动停止所有残留推流以释放带宽与 CPU。"""
    try:
        if delay_sec > 0:
            await asyncio.sleep(delay_sec)
        if device_hub.has_frame_subscribers():
            return
        if _screenwatch_stream_epoch != expected_epoch:
            return
        targets = list(_active_screenwatch_params.keys())
        if not targets:
            return

        # 在事件循环上同步原子摘除待停状态与缓存，避免并发发送期间发生状态分裂；
        # 发送前再检查每台设备是否已被新的 start_stream 重新启用。
        for did in targets:
            _active_screenwatch_params.pop(did, None)
            clear_screenwatch_frame_cache(did)

        online_targets = [did for did in targets if device_hub.get_connection(did) is not None]

        async def _stop_one(did: str) -> None:
            if device_hub.has_frame_subscribers() or did in _active_screenwatch_params:
                return
            await device_hub.send_to_device_nowait(
                did,
                {"type": "command", "module": "screenwatch", "action": "stop_stream", "data": {}},
            )

        if online_targets:
            await asyncio.gather(*(_stop_one(did) for did in online_targets), return_exceptions=True)

        _logger.info(
            "auto-stopped %d idle screenwatch stream(s) (%d online) after %.1fs grace period",
            len(targets), len(online_targets), delay_sec,
        )
    except asyncio.CancelledError:
        return
    except Exception as exc:
        _logger.debug("idle screenwatch cleanup failed: %s", exc)


def schedule_idle_screenwatch_cleanup(delay_sec: float = _SCREENWATCH_IDLE_STOP_GRACE_SEC) -> None:
    """当最后一个管理端帧订阅者离开时调度宽限停流；有新订阅或新开流时会自动取消。"""
    global _idle_screenwatch_cleanup_task, _idle_screenwatch_cleanup_epoch
    if device_hub.has_frame_subscribers():
        cancel_idle_screenwatch_cleanup()
        return
    if not _active_screenwatch_params:
        return
    # 若当前世代已有进行中的宽限倒计时，保留原倒计时避免被外部反复重置推迟
    if (
        _idle_screenwatch_cleanup_task is not None
        and not _idle_screenwatch_cleanup_task.done()
        and _idle_screenwatch_cleanup_epoch == _screenwatch_stream_epoch
    ):
        return
    cancel_idle_screenwatch_cleanup()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    expected_epoch = _screenwatch_stream_epoch
    _idle_screenwatch_cleanup_epoch = expected_epoch
    task = loop.create_task(_cleanup_idle_screenwatch_streams(max(0.0, float(delay_sec)), expected_epoch))
    _idle_screenwatch_cleanup_task = task

    def _clear_ref(done_task: asyncio.Task) -> None:
        global _idle_screenwatch_cleanup_task, _idle_screenwatch_cleanup_epoch
        if _idle_screenwatch_cleanup_task is done_task:
            _idle_screenwatch_cleanup_task = None
            _idle_screenwatch_cleanup_epoch = -1

    task.add_done_callback(_clear_ref)


def _screenwatch_cache_limit() -> int:
    """帧缓存容量上限：读 screenwatch.max_cached_devices 配置，非正值/读取失败回退默认。

    历史上这里写死 200，>200 台设备同时监看时第 201 台之后的帧被静默丢弃且无法
    通过配置调高。现改为遵守配置，大机房可上调。
    """
    try:
        from ..config import get_config
        val = int(getattr(get_config().screenwatch, "max_cached_devices",
                          _SCREENWATCH_MAX_CACHED))
        return val if val > 0 else _SCREENWATCH_MAX_CACHED
    except Exception:
        return _SCREENWATCH_MAX_CACHED


def get_screenwatch_frame_cache() -> Dict[str, dict]:
    """返回当前帧缓存（只读引用）。每项含 jpeg(bytes)/width/height/captured_at/frame_hash/monitor_index。"""
    return _screenwatch_frame_cache


def clear_screenwatch_frame_cache(device_id: str) -> None:
    """清除指定设备的帧缓存（断线/停止时调用）。"""
    _screenwatch_frame_cache.pop(device_id, None)


def _screenwatch_frames_allowed() -> bool:
    try:
        from ..license_guard import has_feature
        return bool(has_feature("screenwatch"))
    except Exception as exc:
        _logger.warning("failed to check screenwatch license for frame ingest: %s", exc)
        return False


async def _store_and_broadcast_frame(
    device_id: str,
    jpeg: bytes,
    width,
    height,
    captured_at,
    frame_hash,
    monitor_index,
) -> None:
    """缓存最新帧并以二进制（BCFR）广播给帧订阅者。

    二进制帧与旧 JSON 帧两条入口都汇聚到这里，保证缓存格式与广播格式一致。
    """
    if not jpeg:
        return
    # 帧缓存上限保护：满了且是新设备则丢弃，避免内存无界增长
    if len(_screenwatch_frame_cache) >= _screenwatch_cache_limit() and device_id not in _screenwatch_frame_cache:
        _logger.debug("screenwatch frame cache full, dropping frame from %s", device_id)
        return

    w = int(width or 0)
    h = int(height or 0)
    cap = str(captured_at or "")
    fhash = str(frame_hash or "")
    midx = int(monitor_index or 0)

    _screenwatch_frame_cache[device_id] = {
        "jpeg": jpeg,
        "width": w,
        "height": h,
        "captured_at": cap,
        "frame_hash": fhash,
        "monitor_index": midx,
    }

    # 无人在看就不必打包/扇出
    if not device_hub.has_frame_subscribers():
        return

    from frame_codec import pack_raw_frame
    header = {
        "type": "screenwatch_frame",
        "device_id": device_id,
        "w": w,
        "h": h,
        "captured_at": cap,
        "frame_hash": fhash,
        "monitor_index": midx,
    }
    packed = pack_raw_frame(header, jpeg)
    await device_hub.notify_frame_subscribers_binary(packed, device_id=device_id)


async def handle_client_binary_frame(conn: DeviceConnection, header: dict, payload: bytes) -> None:
    """处理客户端推送的二进制帧（解密后）。目前仅 screenwatch_frame / broadcast_frame。"""
    htype = str(header.get("type", "") or "")
    if htype == "broadcast_frame":
        # 学生投屏 v3 源端: 编码帧经 device WS 上行,服务端零转码扇出全班
        from ..routers.screenbroadcast import handle_device_source_frame
        await handle_device_source_frame(conn.device_id, header, payload)
        return
    if htype == "screenwatch_frame":
        if not _screenwatch_frames_allowed():
            clear_screenwatch_frame_cache(conn.device_id)
            return
        await _store_and_broadcast_frame(
            conn.device_id,
            payload,
            header.get("w"),
            header.get("h"),
            header.get("captured_at"),
            header.get("frame_hash"),
            header.get("monitor_index"),
        )
from ..db import (
    create_sync_log,
    merge_device_extra,
    update_device_status,
    record_classroom_interaction_event,
    upsert_announce_receipt,
    bulk_insert_client_audit_logs,
    bulk_insert_netguard_audit,
    bulk_insert_enforcement_logs,
    student_checkin_bind,
    get_active_class_session,
)
from ..db.crud import now_iso
from ..db.aio import run_db


def _cache_guarded_status(conn, data):
    from .hub import GuardedLockStatus
    if device_hub.get_connection(conn.device_id) is conn:
        conn.guarded_lock = GuardedLockStatus.parse(data.get('guarded_lock'))


async def record_guarded_status(conn, data):
    """Record authenticated bounded lock receipt status in connection cache."""
    _cache_guarded_status(conn, data)


async def handle_client_message(conn: DeviceConnection, message: dict) -> Optional[dict]:
    """处理客户端消息"""
    msg_type = message.get("type", "")
    module = message.get("module", "")
    action = message.get("action", "")
    request_id = message.get("request_id")
    data = message.get("data", {})

    # 心跳（附带轻量内存级策略版本号与服务端毫秒时钟，供客户端自愈与时钟对齐）
    if msg_type == "heartbeat":
        device_hub.update_heartbeat(conn.device_id)
        from .policy_sync import get_policy_versions
        ack = {
            "type": "heartbeat_ack",
            "request_id": request_id,
            "policy_versions": get_policy_versions(),
            "server_ts_ms": int(time.time() * 1000),
        }
        client_ts_ms = message.get("client_ts_ms")
        if client_ts_ms is None and isinstance(data, dict):
            client_ts_ms = data.get("client_ts_ms")
        if client_ts_ms is not None:
            ack["client_ts_ms"] = client_ts_ms
        return ack

    # 响应（来自设备的回复）
    if msg_type == "response":
        if request_id:
            device_hub.handle_response(conn.device_id, request_id, message, expected_connection=conn)
        return None

    # 配置上报
    if msg_type == "config_report":
        await run_db(create_sync_log, conn.device_id, module, "report", "success", f"模块 {module} 配置上报")
        # 这里可以存储配置快照
        return {"type": "ack", "request_id": request_id, "status": "ok"}

    # 状态上报
    if msg_type == "status_report":
        if module == "classroom":
            await record_guarded_status(conn, data)
        # 先在事件循环上构建 patch 并完成必须的 await 广播（都很轻、非 DB），
        # 然后把所有同步 DB 写入合并到一次 run_db 卸到线程池，避免独占事件循环。
        now_text = now_iso()
        patch = {
            "last_status": data,
            "last_status_module": module,
            "last_status_at": now_text,
        }
        if module == "foreground":
            patch["foreground"] = data
            patch["foreground_at"] = now_text
            # 实时推给仪表盘，无需等下次设备列表拉取
            try:
                await device_hub._notify_subscribers({
                    "type": "device_foreground_changed",
                    "device_id": conn.device_id,
                    "foreground_app": str(data.get("process_name") or ""),
                    "foreground_title": str(data.get("window_title") or ""),
                    "foreground_at": now_text,
                })
            except Exception:
                _logger.exception("broadcast device_foreground_changed failed device=%s", conn.device_id)
        if module == "message":
            # 消息窗口打开数（禁止关闭的窗口需教师远程关闭 → 仪表盘右键菜单据此显示入口）
            patch["message_windows"] = data
            patch["message_windows_at"] = now_text
            try:
                await device_hub._notify_subscribers({
                    "type": "device_message_windows_changed",
                    "device_id": conn.device_id,
                    "open_count": int(data.get("open_count") or 0),
                    "no_close_count": int(data.get("no_close_count") or 0),
                })
            except Exception:
                _logger.exception("broadcast device_message_windows_changed failed device=%s", conn.device_id)
        if module == "native_ui":
            # 学生端 WebView2 运行环境与降级状态（仪表盘/更新页据此展示环境提示）
            patch["native_ui_status"] = data
            patch["native_ui_status_at"] = now_text
            try:
                raw_wv2 = data.get("webview2_available")
                await device_hub._notify_subscribers({
                    "type": "device_native_ui_changed",
                    "device_id": conn.device_id,
                    "webview2_available": bool(raw_wv2) if isinstance(raw_wv2, bool) else None,
                    "webview2_version": str(data.get("webview2_version") or ""),
                    "ui_mode": str(data.get("ui_mode") or ""),
                    "ui_fallback_reason": str(data.get("fallback_reason") or ""),
                    "native_ui_status_at": now_text,
                })
            except Exception:
                _logger.exception("broadcast device_native_ui_changed failed device=%s", conn.device_id)

        def _persist_status():
            # WS 仍在时，认为设备在线并刷新 last_seen
            try:
                update_device_status(conn.device_id, "online")
            except Exception:
                pass
            # 落库到 devices.extra：保留 last_status 兼容字段
            try:
                merge_device_extra(conn.device_id, patch)
            except Exception:
                pass
            # 不再把 status 上报写进 sync_logs:最新快照已在 devices.extra(上面
            # merge_device_extra),周期性整份 JSON 落日志纯属冗余——updater 的状态
            # 带逐文件明细(单条 11KB~780KB),曾把 classroom.db 撑到 12GB(其中
            # 9.4GB 是 updater/status 行),还把设备日志里真正有用的记录挤出 LIMIT 窗口。

        await run_db(_persist_status)
        return {"type": "ack", "request_id": request_id, "status": "ok"}

    # 事件上报（互动：点名/抢答/投票等）
    if msg_type == "event":
        # Session 0 常驻 C++ 服务上报当前控制台会话态（登录屏 ↔ 桌面切换，不断连 WS）
        if module == "system" and action == "session_state":
            if isinstance(data, dict) and "headless" in data:
                await device_hub.update_headless(
                    conn.device_id,
                    bool(data.get("headless")),
                    expected_connection=conn,
                )
            if request_id:
                return {"type": "ack", "request_id": request_id, "status": "ok"}
            return None

        # 用户态业务 worker（main_new.py）接入 Session 0 网关后，在不中断 WS/WebRTC 的前提下
        # 触发一次全量业务同步（NetGuard / 锁屏 / 课堂互动 / 应用管控等）
        if module == "system" and action == "worker_ready":
            asyncio.create_task(auto_sync_on_connect(conn.device_id, conn=conn))
            if request_id:
                return {"type": "ack", "request_id": request_id, "status": "ok"}
            return None

        # 客户端主动拉取最新管控策略（心跳检测到版本漂移或本地请求刷新时触发，非阻塞）
        if module == "sync" and action == "pull":
            from .policy_sync import DOMAIN_TO_PROVIDER
            from .sync_registry import run_sync_providers_by_names
            raw_domains = data.get("domains") if isinstance(data, dict) else None
            if not isinstance(raw_domains, list) or not raw_domains:
                raw_domains = list(DOMAIN_TO_PROVIDER.keys())
            provider_names = [
                DOMAIN_TO_PROVIDER[d] for d in raw_domains if d in DOMAIN_TO_PROVIDER
            ]
            if provider_names:
                asyncio.create_task(
                    run_sync_providers_by_names(conn.device_id, conn, provider_names)
                )
            return {"type": "ack", "request_id": request_id, "status": "ok"}

        # 学生投屏发布端来源性能数据：严格绑定当前连接与会话。
        if module == "screenbroadcast_publish" and action == "source_stats":
            try:
                from ..routers.screenbroadcast import record_student_source_stats
                accepted = record_student_source_stats(
                    conn.device_id, data, connection=conn,
                )
            except Exception:
                accepted = False
            if accepted:
                try:
                    await device_hub._notify_subscribers({
                        "type": "broadcast_source_telemetry",
                        "device_id": conn.device_id,
                        "data": data,
                    })
                except Exception:
                    pass
            if request_id:
                return {"type": "ack", "request_id": request_id, "ok": True}
            return None

        # 屏幕广播相关事件: keyframe 请求 / 健康统计 / 缩略图回传
        if module == "screenbroadcast":
            if action == "renderer_state":
                try:
                    from ..routers.screenbroadcast import handle_renderer_state_event
                    changed = await handle_renderer_state_event(
                        conn.device_id, data, connection=conn,
                    )
                except Exception as _renderer_exc:
                    _logger.debug(
                        "renderer state handling failed device=%s: %s",
                        conn.device_id, _renderer_exc,
                    )
                    changed = False
                if request_id:
                    return {
                        "type": "ack",
                        "request_id": request_id,
                        "ok": True,
                    }
                return None
            if action == "keyframe_request":
                try:
                    from ..routers.screenbroadcast import request_keyframe_from_source
                    reason = str(data.get("reason", "") or "")
                    await request_keyframe_from_source(reason)
                except Exception as _ke:
                    _logger.debug("keyframe request forward failed: %s", _ke)
                if request_id:
                    return {"type": "ack", "request_id": request_id, "ok": True}
                return None
            if action == "stats" or action == "thumbnail":
                event_data = data
                if action == "stats":
                    # Store this pipeline snapshot before notifying the dashboard.
                    try:
                        from ..routers.screenbroadcast import record_device_stats
                        event_data = record_device_stats(
                            conn.device_id, data, connection=conn,
                        )
                    except Exception:
                        event_data = None
                    if event_data is None:
                        if request_id:
                            return {"type": "ack", "request_id": request_id, "ok": True}
                        return None
                # 转发给所有 admin 订阅者 (教师 WebUI 健康面板用)
                try:
                    await device_hub._notify_subscribers({
                        "type": "broadcast_device_event",
                        "device_id": conn.device_id,
                        "action": action,
                        "data": event_data,
                    })
                except Exception:
                    pass
                # 自适应判定也读 stats
                if request_id:
                    return {"type": "ack", "request_id": request_id, "ok": True}
                return None

        # WebRTC 信令：publisher/subscriber offer 经 WS 通道上传（学生端无 JWT 不能走 HTTP）
        # Dual-connection note: in a cloud+LAN deployment both servers receive this event,
        # but only the orchestrating server (the one where _present_config is set and
        # session_id == SID_ORCH) produces an answer the client accepts — the other
        # server's answer carries a random uuid and is correctly rejected by the client's
        # session_id guard, so only one SFU session is established per publisher.
        if module == "screenbroadcast_webrtc":
            if action == "publish_offer":
                try:
                    from ..routers.screenbroadcast_webrtc import (
                        process_publish_offer as _pub_offer,
                        _send_webrtc_answer as _send_ans,
                    )
                    ans = await _pub_offer(
                        str(data.get("sdp", "") or ""),
                        str(data.get("type", "") or ""),
                    )
                    if ans.get("ok") and ans.get("sdp"):
                        await _send_ans(
                            conn.device_id,
                            ans.get("session_id", ""),
                            ans,
                            "screenbroadcast_publish",
                        )
                except Exception as _exc:
                    _logger.debug(
                        "screenbroadcast_webrtc publish_offer failed device=%s: %s",
                        conn.device_id, _exc,
                    )
                if request_id:
                    return {"type": "ack", "request_id": request_id, "ok": True}
                return None
            if action == "subscribe_offer":
                try:
                    from ..routers.screenbroadcast_webrtc import (
                        process_subscribe_offer as _sub_offer,
                        _send_webrtc_answer as _send_ans,
                    )
                    ans = await _sub_offer(
                        str(data.get("sdp", "") or ""),
                        str(data.get("type", "") or ""),
                        conn.device_id,
                    )
                    if ans.get("ok") and not ans.get("pending") and ans.get("sdp"):
                        await _send_ans(
                            conn.device_id,
                            ans.get("session_id", ""),
                            ans,
                            "screenbroadcast_webrtc",
                        )
                except Exception as _exc:
                    _logger.debug(
                        "screenbroadcast_webrtc subscribe_offer failed device=%s: %s",
                        conn.device_id, _exc,
                    )
                if request_id:
                    return {"type": "ack", "request_id": request_id, "ok": True}
                return None

        # NetGuard 审计日志增量上报 → 服务端缓存（查询日志/数据大屏离线可查）
        if module == "netguard" and action == "audit_report":
            try:
                logs = data.get("logs") or []
                if logs:
                    inserted = await asyncio.to_thread(
                        bulk_insert_netguard_audit, conn.device_id, logs
                    )
                    _logger.debug(
                        "netguard audit_report device=%s recv=%d inserted=%d",
                        conn.device_id, len(logs), inserted,
                    )
            except Exception:
                _logger.exception("netguard audit_report ingest failed device=%s", conn.device_id)
            if request_id:
                return {"type": "ack", "request_id": request_id, "ok": True}
            return None

        if module == "announce" and action == "receipt":
            announce_id = str(data.get("announce_id", "") or "").strip()
            event_type = str(data.get("event_type", "") or "").strip().lower()
            event_status = str(data.get("status", "success") or "success").strip().lower()
            event_message = str(data.get("message", "") or "").strip()

            # 学生身份：优先使用客户端上报的，否则从活跃课堂会话解析
            student_id = str(data.get("student_id", "") or "").strip()
            student_name = str(data.get("student_name", "") or "").strip()

            def _persist_announce_receipt():
                nonlocal student_id, student_name
                if not student_id:
                    try:
                        from ..db import resolve_student_for_device
                        _, s_id, s_name = resolve_student_for_device(conn.device_id)
                        student_id = s_id
                        student_name = student_name or s_name
                    except Exception:
                        pass
                rec = upsert_announce_receipt(
                    announce_id=announce_id,
                    device_id=conn.device_id,
                    receipt_type=event_type,
                    status=event_status,
                    message=event_message,
                    student_id=student_id,
                    student_name=student_name,
                )
                if rec is None:
                    return None
                create_sync_log(
                    conn.device_id,
                    "announce",
                    f"receipt_{event_type}",
                    "success" if event_status == "success" else "failed",
                    _safe_log_snippet(f"announce_id={announce_id} {event_message}"),
                )
                return rec

            receipt = await run_db(_persist_announce_receipt)
            if receipt is None:
                if request_id:
                    return {"type": "ack", "request_id": request_id, "ok": False, "error": "invalid announce receipt payload"}
                return None

            if request_id:
                return {"type": "ack", "request_id": request_id, "ok": True}
            return None

        if module == "classroom" and action == "checkin_status":
            from ..db.crud import get_device_checkin_status
            try:
                checkin_sid = int(data.get("session_id") or 0)
            except (TypeError, ValueError):
                checkin_sid = 0
            res = await run_db(get_device_checkin_status, device_id=conn.device_id, session_id=checkin_sid)
            return {"type": "ack", "request_id": request_id, **res} if request_id else None

        # 课堂签到：学生通过客户端弹窗提交学号 + 密码/口令/九宫格
        if module == "classroom" and action == "checkin_request":
            student_id = str(data.get("student_id", "") or "").strip()
            password = str(data.get("password", "") or "")
            credential = str(data.get("credential", "") or "")
            try:
                checkin_sid = int(data.get("session_id") or 0)
            except (TypeError, ValueError):
                return {"type": "ack", "request_id": request_id, "ok": False, "error": "课堂编号无效，请联系教师重发签到"}
            if checkin_sid <= 0:
                return {"type":"ack","request_id":request_id,"ok":False,"error":"课堂编号无效，请联系教师重发签到"}
            res = await run_db(student_checkin_bind,
                device_id=conn.device_id,
                student_id=student_id,
                password=password,
                credential=credential,
                session_id=checkin_sid,
                ip=conn.ip,
                user_agent="",
            )
            if res.get("ok"):
                res["student_id"] = student_id

                # Teacher UI delivery must not delay a committed checkin's ack.
                async def _notify_checkin_bg():
                    try:
                        await asyncio.wait_for(device_hub._notify_subscribers({
                            "type": "checkin_update", "event": "checkin",
                            "device_id": conn.device_id, "device_name": conn.device_name,
                            "student_id": student_id, "student_name": res.get("student_name", ""),
                            "session_id": res.get("session_id"),
                            "is_late": bool(res.get("is_late", False)),
                        }), timeout=5.0)
                    except Exception:
                        _logger.exception("checkin committed but teacher notification failed")
                    if not res.get("already_bound"):
                        try:
                            from ..db import get_checkin_class_suggestion
                            sess_id = res.get("session_id")
                            suggestion = await run_db(get_checkin_class_suggestion, int(sess_id)) if sess_id else None
                            if suggestion:
                                await asyncio.wait_for(device_hub._notify_subscribers({
                                    "type": "checkin_class_suggestion", **suggestion,
                                }), timeout=5.0)
                        except Exception:
                            _logger.exception("checkin class suggestion broadcast failed")
                asyncio.create_task(_notify_checkin_bg())

                # 若签到完成时本课签退已经开启，延迟 3.5 秒补发签退弹窗，避免打断签到成功提示
                if res.get("checkout_open"):
                    async def _push_late_checkout_bg(did: str, sid_num: int, stu_id: str, stu_name: str):
                        try:
                            await asyncio.sleep(3.5)
                            from ..db import get_class_session_detail, get_device_checkout_state
                            from ..classroom.checkin_auth import build_checkout_command_data
                            def _load_co():
                                detail = get_class_session_detail(sid_num)
                                if not detail:
                                    return None
                                s = detail.get("session") or {}
                                if s.get("status") != "active" or str(s.get("checkout_status") or "") != "open":
                                    return None
                                st = get_device_checkout_state(device_id=did, session_id=sid_num)
                                if not st or str(st.get("checked_out_at") or "").strip():
                                    return None
                                return build_checkout_command_data(
                                    s, device_id=did, student_id=stu_id, student_name=stu_name,
                                )
                            co_payload = await run_db(_load_co)
                            if co_payload:
                                await send_command_to_device(
                                    did, module="classroom", action="class_checkout_start",
                                    data=co_payload, timeout=5.0,
                                )
                        except Exception:
                            _logger.exception("late checkout push failed: did=%s sid=%s", did, sid_num)
                    asyncio.create_task(_push_late_checkout_bg(
                        conn.device_id, int(res.get("session_id") or 0), student_id, str(res.get("student_name") or ""),
                    ))
            if request_id:
                out = {"type": "ack", "request_id": request_id}
                out.update(res)
                return out
            return None

        # 课堂签退：已签到学生通过弹窗完成签退（按钮/密码/口令/九宫格）
        if module == "classroom" and action == "checkout_request":
            from ..db import student_checkout
            credential = str(data.get("credential") if data.get("credential") is not None else data.get("password", "") or "")
            try:
                checkout_sid = int(data.get("session_id") or 0)
            except (TypeError, ValueError):
                return {"type": "ack", "request_id": request_id, "ok": False, "error": "课堂编号无效"}
            if checkout_sid <= 0:
                return {"type": "ack", "request_id": request_id, "ok": False, "error": "课堂编号无效"}
            res = await run_db(
                student_checkout,
                device_id=conn.device_id,
                session_id=checkout_sid,
                credential=credential,
                ip=conn.ip,
                user_agent="",
            )
            if res.get("ok"):
                async def _notify_checkout_bg():
                    try:
                        await asyncio.wait_for(device_hub._notify_subscribers({
                            "type": "checkin_update",
                            "event": "checkout",
                            "device_id": conn.device_id,
                            "device_name": conn.device_name,
                            "student_id": res.get("student_id", ""),
                            "student_name": res.get("student_name", ""),
                            "session_id": res.get("session_id"),
                            "checked_out_at": res.get("checked_out_at", ""),
                        }), timeout=5.0)
                    except Exception:
                        _logger.exception("checkout committed but teacher notification failed")
                asyncio.create_task(_notify_checkout_bg())
            if request_id:
                out = {"type": "ack", "request_id": request_id}
                out.update(res)
                return out
            return None

        if module == "classroom" and action == "enforcement_report":
            logs = data.get("logs", [])
            if isinstance(logs, list) and logs:
                rows = [
                    {**log, "device_id": conn.device_id, "received_at": now_iso()}
                    for log in logs[:200]
                ]
                await run_db(bulk_insert_enforcement_logs, rows)
            if request_id:
                return {"type": "ack", "request_id": request_id, "ok": True}
            return None

        if module == "classroom":
            session_id = data.get("session_id")
            if action == "number_bomb_pick":
                from ..number_bomb_service import number_bomb_manager
                res = await number_bomb_manager.handle_student_pick(
                    session_id=session_id,
                    device_id=conn.device_id,
                    number=data.get("number"),
                    expected_turn_no=data.get("turn_no"),
                )
                if request_id:
                    out = {"type": "ack", "request_id": request_id}
                    out.update(res)
                    return out
                return None

            option_index = data.get("option_index", -1)
            # 仅透传与业务相关的字段作为 payload（例如小测的 selected），
            # 避免把整个 data 原样写入数据库带来污染。
            event_payload: dict = {}
            sel_val = data.get("selected")
            if isinstance(sel_val, list):
                event_payload["selected"] = sel_val

            def _persist_interaction():
                try:
                    r = record_classroom_interaction_event(
                        session_id=session_id,
                        device_id=conn.device_id,
                        action=action,
                        option_index=option_index,
                        payload=event_payload,
                    )
                except Exception as e:
                    create_sync_log(
                        conn.device_id,
                        "classroom",
                        f"event:{action}",
                        "failed",
                        _safe_log_snippet(str(e)),
                    )
                    return {"ok": False, "error": "event processing failed"}

                if not r.get("ok"):
                    create_sync_log(
                        conn.device_id,
                        "classroom",
                        f"event:{action}",
                        "failed",
                        _safe_log_snippet(str(r.get("error", "event failed"))),
                    )
                else:
                    # 仅记录关键事件，避免日志过多。
                    # 注意：抢答产生胜者后**不**关闭会话、**不**广播关闭弹窗。
                    # 会话保持 active 到倒计时结束或老师手动结束，其余同学仍可继续抢答
                    # （仅第一个写入者为 winner，后续为 is_winner=False）。学生端在活动
                    # 到点后由各自的本地倒计时自动消失。
                    if action == "quick_answer_buzz" and r.get("is_winner"):
                        create_sync_log(
                            conn.device_id,
                            "classroom",
                            f"event:{action}",
                            "success",
                            "winner",
                        )
                return r

            res = await run_db(_persist_interaction)

            if request_id:
                out = {"type": "ack", "request_id": request_id}
                out.update(res)
                return out
            return None

        # 文件管理：学生提交文件
        if module == "filemanager" and action == "student_submit_files":
            session_id = str(data.get("session_id", "") or "").strip()
            files = data.get("files", [])
            if not session_id:
                if request_id:
                    return {"type": "ack", "request_id": request_id, "ok": False, "error": "missing session_id"}
                return None

            # 创建提交记录
            from ..db.crud import create_file_submission, get_file_submission_session
            session = get_file_submission_session(session_id)
            if not session:
                if request_id:
                    return {"type": "ack", "request_id": request_id, "ok": False, "error": "session not found"}
                return None
            if session.get("status") != "active":
                if request_id:
                    return {"type": "ack", "request_id": request_id, "ok": False, "error": "session is closed"}
                return None

            # 获取设备名称
            from ..db import get_device
            device = get_device(conn.device_id)
            device_name = device.name if device else conn.device_id

            submission = create_file_submission(
                session_id=session_id,
                device_id=conn.device_id,
                device_name=device_name,
                files=files,
            )

            create_sync_log(
                conn.device_id,
                "filemanager",
                "student_submit_files",
                "success",
                _safe_log_snippet(f"session={session_id};files={len(files)}"),
            )

            # 通知管理端：有新提交待审批
            try:
                await device_hub._notify_subscribers({
                    "type": "submission_created",
                    "submission_id": submission.get("id"),
                    "session_id": session_id,
                    "device_id": conn.device_id,
                    "device_name": device_name,
                    "student_name": submission.get("student_name", ""),
                    "files_count": len(files),
                })
            except Exception as exc:
                logger.debug("notify submission_created failed: %s", exc)

            if request_id:
                return {"type": "ack", "request_id": request_id, "ok": True, "submission_id": submission.get("id")}
            return None

        # 文件管理：上传状态更新
        if module == "filemanager" and action == "upload_status":
            submission_id = data.get("submission_id")
            status = str(data.get("status", "")).strip()
            error = str(data.get("error", "")).strip()

            if submission_id and status:
                from ..db.crud import update_submission_upload_status
                update_submission_upload_status(submission_id, status, error)

                create_sync_log(
                    conn.device_id,
                    "filemanager",
                    "upload_status",
                    "success" if status == "success" else "failed",
                    _safe_log_snippet(f"submission={submission_id};status={status}"),
                )

            if request_id:
                return {"type": "ack", "request_id": request_id, "ok": True}
            return None

        # 文件传输：上传进度
        if module == "filetransfer" and action == "upload_progress":
            # 将上传进度转发给所有管理端订阅者
            await device_hub._notify_subscribers({
                "type": "upload_progress",
                "device_id": conn.device_id,
                "collection": data.get("collection", ""),
                "progress": data.get("progress", 0),
                "status": data.get("status", ""),
                "error": data.get("error", ""),
                "filename": data.get("filename", ""),
                "uploaded_bytes": data.get("uploaded_bytes", 0),
                "total_bytes": data.get("total_bytes", 0),
            })
            if request_id:
                return {"type": "ack", "request_id": request_id, "ok": True}
            return None

        # 文件传输：下载进度
        if module == "filetransfer" and action == "download_progress":
            phase = str(data.get("phase", "downloading") or "downloading")
            await device_hub._notify_subscribers({
                "type": "download_progress",
                "device_id": conn.device_id,
                "file_id": str(data.get("file_id", "") or ""),
                "progress": data.get("progress", 0),
                "downloaded_bytes": data.get("downloaded_bytes", 0),
                "total_bytes": data.get("total_bytes", 0),
                "phase": phase,
                "phase_progress": data.get("phase_progress", 0),
                "detail": str(data.get("detail", "") or ""),
            })
            if phase == "paused":
                try:
                    from ..db.crud import update_dispatch_device_status_by_file
                    await run_db(
                        update_dispatch_device_status_by_file,
                        str(data.get("file_id", "") or ""),
                        conn.device_id,
                        "paused",
                        "",
                    )
                except Exception as exc:
                    _logger.debug("update paused dispatch status failed: %s", exc)
            if request_id:
                return {"type": "ack", "request_id": request_id, "ok": True}
            return None

        # 文件传输：异步下载完成结果
        if module == "filetransfer" and action == "download_result":
            file_id = str(data.get("file_id", "") or "")
            dl_ok = bool(data.get("ok", False))
            dl_error = str(data.get("error", "") or "")
            await device_hub._notify_subscribers({
                "type": "download_result",
                "device_id": conn.device_id,
                "file_id": file_id,
                "ok": dl_ok,
                "error": dl_error,
                "detail": str(data.get("detail", "") or ""),
                "saved_as": str(data.get("saved_as", "") or ""),
                "saved_path": str(data.get("saved_path", "") or ""),
                "size": data.get("size", 0),
                "sha256": str(data.get("sha256", "") or ""),
            })
            # 更新数据库中的设备下发状态
            try:
                from ..db.crud import update_dispatch_device_status_by_file
                new_status = "completed" if dl_ok else "failed"
                update_dispatch_device_status_by_file(
                    file_id=file_id,
                    device_id=conn.device_id,
                    status=new_status,
                    error_message=dl_error,
                )
            except Exception as exc:
                _logger.debug("update dispatch device status failed: %s", exc)
            if request_id:
                return {"type": "ack", "request_id": request_id, "ok": True}
            return None

        # P2P 中继：relay 客户端下载完成（或源机直连 serve_local_file 就绪）后上报
        if module == "p2p_relay" and action == "relay_ready":
            file_id = str(data.get("file_id", "") or "")
            try:
                from . import relay_coordinator
                payload_ready = {
                    "ok": bool(data.get("ok", False)),
                    "lan_ip": str(data.get("lan_ip", "") or ""),
                    "port": int(data.get("port", 0) or 0),
                    "error": str(data.get("error", "") or ""),
                    "device_id": conn.device_id,
                }
                if data.get("filename"):
                    payload_ready["filename"] = str(data.get("filename") or "")
                if data.get("size") is not None:
                    payload_ready["size"] = int(data.get("size") or 0)
                if data.get("sha256"):
                    payload_ready["sha256"] = str(data.get("sha256") or "")
                relay_coordinator.resolve(file_id, conn.device_id, payload_ready)
            except Exception as exc:
                logger.debug("relay_ready resolve failed: %s", exc)
            if request_id:
                return {"type": "ack", "request_id": request_id, "ok": True}
            return None

        # 远程大文件拉取（学生机 → Web / 跨设备复制阶段1）：上传进度
        if module == "filemanager" and action == "remote_pull_progress":
            transfer_id = str(data.get("transfer_id", "") or "")
            pct = float(data.get("progress", 0) or 0)
            dl_bytes = int(data.get("downloaded_bytes", 0) or 0)
            tot_bytes = int(data.get("total_bytes", 0) or 0)
            try:
                from ..routers.files import device_copy_registry, remote_pull_registry
                remote_pull_registry.update(
                    transfer_id,
                    status="uploading",
                    progress=pct,
                    downloaded_bytes=dl_bytes,
                    total_bytes=tot_bytes,
                )
                if device_copy_registry.get(transfer_id) is not None:
                    device_copy_registry.update(
                        transfer_id,
                        pull_progress=pct,
                        downloaded_bytes=dl_bytes,
                        total_bytes=tot_bytes,
                    )
            except Exception as exc:
                logger.debug("update remote_pull progress failed: %s", exc)
            await device_hub._notify_subscribers({
                "type": "remote_pull_progress",
                "device_id": conn.device_id,
                "transfer_id": transfer_id,
                "progress": data.get("progress", 0),
                "downloaded_bytes": data.get("downloaded_bytes", 0),
                "total_bytes": data.get("total_bytes", 0),
            })
            if request_id:
                return {"type": "ack", "request_id": request_id, "ok": True}
            return None

        # 远程大文件拉取（学生机 → Web / 跨设备复制阶段1）：完成结果
        if module == "filemanager" and action == "remote_pull_result":
            transfer_id = str(data.get("transfer_id", "") or "")
            rp_ok = bool(data.get("ok", False))
            rp_error = str(data.get("error", "") or "")
            fetch_token = ""
            copy_job_failed = None
            try:
                from ..routers.files import device_copy_registry, remote_pull_registry
                if not rp_ok:
                    remote_pull_registry.update(transfer_id, status="error", error=rp_error)
                    copy_job = device_copy_registry.get(transfer_id)
                    if copy_job is not None and copy_job.get("stage") == "pulling":
                        copy_job_failed = device_copy_registry.update(
                            transfer_id, stage="failed", error=rp_error or "源设备读取文件失败"
                        )
                item = remote_pull_registry.get(transfer_id)
                if item and item.get("status") == "ready":
                    fetch_token = str(item.get("fetch_token", "") or "")
            except Exception as exc:
                logger.debug("update remote_pull result failed: %s", exc)
            if copy_job_failed is not None:
                await device_hub._notify_subscribers({
                    "type": "device_copy_failed",
                    "copy_id": transfer_id,
                    "batch_id": copy_job_failed.get("batch_id", ""),
                    "source_device_id": conn.device_id,
                    "filename": copy_job_failed.get("filename", ""),
                    "error": copy_job_failed.get("error", ""),
                })
            await device_hub._notify_subscribers({
                "type": "remote_pull_result",
                "device_id": conn.device_id,
                "transfer_id": transfer_id,
                "ok": rp_ok,
                "error": rp_error,
                "filename": str(data.get("filename", "") or ""),
                "size": data.get("size", 0),
                "sha256": str(data.get("sha256", "") or ""),
                "fetch_token": fetch_token,
                "download_path": (
                    f"/api/files/remote-pull/fetch?transfer_id={transfer_id}&token={fetch_token}"
                    if fetch_token else ""
                ),
            })
            if request_id:
                return {"type": "ack", "request_id": request_id, "ok": True}
            return None

        # 文件传输：下发后操作执行结果
        if module == "filetransfer" and action == "post_action_result":
            await device_hub._notify_subscribers({
                "type": "post_action_result",
                "device_id": conn.device_id,
                "file_id": data.get("file_id", ""),
                "post_action": data.get("post_action", ""),
                "ok": data.get("ok", False),
                "error": data.get("error", ""),
                "detail": data.get("detail", ""),
            })
            if request_id:
                return {"type": "ack", "request_id": request_id, "ok": True}
            return None

        # 文件传输：异步作业上传完成结果
        if module == "filetransfer" and action == "upload_result":
            await device_hub._notify_subscribers({
                "type": "upload_result",
                "device_id": conn.device_id,
                "collection": str(data.get("collection", "") or ""),
                "ok": bool(data.get("ok", False)),
                "error": str(data.get("error", "") or ""),
                "detail": str(data.get("detail", "") or ""),
                "zip_name": str(data.get("zip_name", "") or ""),
                "zip_size": data.get("zip_size", 0),
            })
            if request_id:
                return {"type": "ack", "request_id": request_id, "ok": True}
            return None

        # 客户端日志实时 tail：转发给管理端
        if module == "clientlogs" and action == "tail_lines":
            tail_lines = data.get("lines", [])
            category = str(data.get("category", "")).strip()
            if tail_lines and category:
                await device_hub._notify_subscribers({
                    "type": "clientlogs_tail",
                    "device_id": conn.device_id,
                    "category": category,
                    "lines": tail_lines[-200:],
                })
            return None

        # 屏幕监看：客户端推送帧（旧 JSON+base64 通道，新客户端走二进制 BCFE）
        if module == "screenwatch" and action == "frame":
            if not _screenwatch_frames_allowed():
                clear_screenwatch_frame_cache(conn.device_id)
                return None
            image_b64 = data.get("image_base64", "")
            if not image_b64 or not isinstance(image_b64, str):
                return None
            try:
                jpeg = base64.b64decode(image_b64)
            except Exception:
                return None
            await _store_and_broadcast_frame(
                conn.device_id,
                jpeg,
                data.get("width"),
                data.get("height"),
                data.get("captured_at"),
                data.get("frame_hash"),
                data.get("monitor_index"),
            )
            # 流式帧不需要 ack，减少开销
            return None

    # 日志上报
    if msg_type == "log_report":
        log_type = str(data.get("log_type", "")).strip()
        logs = data.get("logs", [])
        batch_id = str(data.get("batch_id", "")).strip()
        if log_type in ("dns", "proxy") and logs:
            try:
                inserted = bulk_insert_client_audit_logs(
                    device_id=conn.device_id,
                    log_type=log_type,
                    logs=logs,
                    batch_id=batch_id,
                )
                create_sync_log(
                    conn.device_id, "clientlogs", f"log_report_{log_type}",
                    "success", _safe_log_snippet(f"batch={batch_id} inserted={inserted}"),
                )
                return {"type": "ack", "request_id": request_id, "ok": True, "inserted": inserted}
            except Exception as e:
                create_sync_log(
                    conn.device_id, "clientlogs", f"log_report_{log_type}",
                    "failed", _safe_log_snippet(str(e)),
                )
                return {"type": "ack", "request_id": request_id, "ok": False, "error": str(e)}
        return {"type": "ack", "request_id": request_id, "ok": True, "inserted": 0}

    # 未知消息类型
    return {"type": "error", "request_id": request_id, "message": f"Unknown message type: {msg_type}"}


def _safe_log_snippet(s: str, max_len: int = 120) -> str:
    try:
        s = (s or "").strip()
    except Exception:
        return ""
    if not s:
        return ""
    if len(s) <= max_len:
        return s
    return s[: max(0, int(max_len) - 3)] + "..."


async def send_command_to_device(
    device_id: str,
    module: str,
    action: str,
    data: dict = None,
    timeout: float = 30.0,
    *,
    log_message: str = "",
) -> dict:
    """向设备发送命令"""
    import uuid
    request_id = str(uuid.uuid4())

    message = {
        "type": "command",
        "module": module,
        "action": action,
        "data": data or {},
        "request_id": request_id
    }

    result = await device_hub.request_device(device_id, message, timeout)

    if result is None:
        msg = log_message or "请求超时"
        await run_db(create_sync_log, device_id, module, action, "timeout", _safe_log_snippet(msg))
        return {"ok": False, "error": "请求超时或设备离线"}

    status = "success" if result.get("ok") else "failed"
    await run_db(create_sync_log, device_id, module, action, status, _safe_log_snippet(log_message))
    return result


async def send_command_or_enqueue(
    device_id: str,
    module: str,
    action: str,
    data: dict = None,
    timeout: float = 30.0,
    *,
    ttl_sec: int = 300,
    log_message: str = "",
) -> dict:
    """
    向设备发送命令；如果设备离线则入队待执行。

    与 send_command_to_device 的区别：失败时不丢弃，而是存入 pending_device_commands。
    设备上线后由 replay_pending_commands 自动补发。
    """
    from ..db import enqueue_pending_command

    # 先检查设备是否在线
    conn = device_hub.get_connection(device_id)
    if conn is None:
        # 设备离线，直接入队
        import uuid
        request_id = str(uuid.uuid4())
        message = {
            "type": "command",
            "module": module,
            "action": action,
            "data": data or {},
            "request_id": request_id,
        }
        cmd_id = enqueue_pending_command(
            device_id=device_id,
            module=module,
            action=action,
            message=message,
            ttl_sec=ttl_sec,
        )
        create_sync_log(device_id, module, action, "queued", _safe_log_snippet(log_message or "device offline, queued"))
        return {"ok": False, "queued": True, "pending_id": cmd_id, "error": "device offline, command queued"}

    # 设备在线，尝试发送
    result = await send_command_to_device(device_id, module, action, data, timeout, log_message=log_message)
    if result.get("ok"):
        return result

    # 发送失败（超时等），入队
    import uuid
    request_id = str(uuid.uuid4())
    message = {
        "type": "command",
        "module": module,
        "action": action,
        "data": data or {},
        "request_id": request_id,
    }
    cmd_id = enqueue_pending_command(
        device_id=device_id,
        module=module,
        action=action,
        message=message,
        ttl_sec=ttl_sec,
    )
    result["queued"] = True
    result["pending_id"] = cmd_id
    return result


async def send_command_nowait_or_enqueue(
    device_id: str,
    module: str,
    action: str,
    data: dict = None,
    *,
    ttl_sec: int = 300,
    log_message: str = "",
) -> dict:
    """向设备发送命令（不等待响应）；离线则入队。

    适用于结果通过异步事件上报的场景（如文件下发），避免设备多时并发等待超时。
    """
    from ..db import enqueue_pending_command
    import uuid

    request_id = str(uuid.uuid4())
    message = {
        "type": "command",
        "module": module,
        "action": action,
        "data": data or {},
        "request_id": request_id,
    }

    conn = device_hub.get_connection(device_id)
    if conn is None:
        cmd_id = enqueue_pending_command(
            device_id=device_id,
            module=module,
            action=action,
            message=message,
            ttl_sec=ttl_sec,
        )
        create_sync_log(device_id, module, action, "queued", _safe_log_snippet(log_message or "device offline, queued"))
        return {"ok": False, "queued": True, "pending_id": cmd_id, "error": "device offline, command queued"}

    sent = await device_hub.send_to_device_nowait(device_id, message)
    if sent:
        create_sync_log(device_id, module, action, "sent", _safe_log_snippet(log_message))
        return {"ok": True, "status": "accepted"}

    # 发送失败，入队
    cmd_id = enqueue_pending_command(
        device_id=device_id,
        module=module,
        action=action,
        message=message,
        ttl_sec=ttl_sec,
    )
    create_sync_log(device_id, module, action, "queued", _safe_log_snippet(log_message or "send failed, queued"))
    return {"ok": False, "queued": True, "pending_id": cmd_id, "error": "send failed, command queued"}


async def batch_send_command_or_enqueue(
    device_ids: list,
    module: str,
    action: str,
    data: dict = None,
    *,
    timeout: float = 30.0,
    ttl_sec: int = 300,
    log_message: str = "",
) -> dict:
    """
    批量发送命令；离线设备自动入队。

    返回 {device_id: {ok, queued?, error?}}
    """
    from ..db import enqueue_pending_commands_batch

    if not device_ids:
        return {}

    # 分离在线/离线
    online_ids = []
    offline_ids = []
    for did in device_ids:
        if device_hub.get_connection(did):
            online_ids.append(did)
        else:
            offline_ids.append(did)

    results = {}

    # 离线设备批量入队
    if offline_ids:
        import uuid
        message = {
            "type": "command",
            "module": module,
            "action": action,
            "data": data or {},
            "request_id": str(uuid.uuid4()),
        }
        await run_db(enqueue_pending_commands_batch,
            device_ids=offline_ids,
            module=module,
            action=action,
            message=message,
            ttl_sec=ttl_sec,
        )
        for did in offline_ids:
            results[did] = {"ok": False, "queued": True, "error": "device offline, command queued"}

    # 在线设备正常发送
    if online_ids:
        online_results = await batch_send_command(
            online_ids, module, action, data,
            timeout=timeout, log_message=log_message,
        )
        results.update(online_results)

    return results


async def batch_send_command_nowait_or_enqueue(
    device_ids: list,
    module: str,
    action: str,
    data: dict = None,
    *,
    ttl_sec: int = 300,
    log_message: str = "",
) -> dict:
    """
    批量"发后即忘 + 离线入队"。在线设备直接 WS 写入不等待响应，离线设备入队。
    适用于仪表盘快捷操作:用户只关心命令已派发,不需要等客户端执行结果。

    在线设备**并发**下发:逐台串行会被单台背压/僵尸连接(send 超时 _WS_SEND_TIMEOUT)
    按台数放大成秒级——课堂互动的 expires_at 在下发前已盖章,这里耗掉的时间直接从
    倒计时/学生作答窗口里扣(2026-07-15 "投票 20 秒从 17 秒起跳"事故)。
    sync_logs/入队为同步 sqlite,合并一次 run_db 卸到线程池,不占事件循环。

    返回 {device_id: {ok, queued?, status?, error?}}。ok=True 表示已派发(已发送或已入队);
    ok=False 仅在 WS 写入失败且入队也失败时出现。
    """
    from ..db import enqueue_pending_command, enqueue_pending_commands_batch
    import uuid

    if not device_ids:
        return {}

    # 分离在线/离线
    online_ids: list = []
    offline_ids: list = []
    for did in device_ids:
        if device_hub.get_connection(did):
            online_ids.append(did)
        else:
            offline_ids.append(did)

    results: dict = {}

    if offline_ids:
        message = {
            "type": "command",
            "module": module,
            "action": action,
            "data": data or {},
            "request_id": str(uuid.uuid4()),
        }

        def _enqueue_offline():
            enqueue_pending_commands_batch(
                device_ids=offline_ids,
                module=module,
                action=action,
                message=message,
                ttl_sec=ttl_sec,
            )
            for did in offline_ids:
                create_sync_log(did, module, action, "queued", _safe_log_snippet(log_message or "device offline, queued"))

        await run_db(_enqueue_offline)
        for did in offline_ids:
            results[did] = {"ok": True, "queued": True, "status": "queued"}

    async def _send_one(did: str) -> tuple:
        message = {
            "type": "command",
            "module": module,
            "action": action,
            "data": data or {},
            "request_id": str(uuid.uuid4()),
        }
        try:
            sent = await device_hub.send_to_device_nowait(did, message)
        except Exception as e:
            sent = False
            _logger.warning("nowait send failed device=%s err=%s", did, e)
        return did, message, sent

    send_outcomes = await asyncio.gather(*[_send_one(did) for did in online_ids])

    def _persist_online_logs():
        pending_ids: dict = {}
        for did, message, sent in send_outcomes:
            if sent:
                create_sync_log(did, module, action, "sent", _safe_log_snippet(log_message))
            else:
                # WS 写入失败(连接刚断/发送超时),入队让 replay 接管
                pending_ids[did] = enqueue_pending_command(
                    device_id=did,
                    module=module,
                    action=action,
                    message=message,
                    ttl_sec=ttl_sec,
                )
                create_sync_log(did, module, action, "queued", _safe_log_snippet(log_message or "send failed, queued"))
        return pending_ids

    pending_ids = await run_db(_persist_online_logs) if send_outcomes else {}
    for did, _message, sent in send_outcomes:
        if sent:
            results[did] = {"ok": True, "status": "accepted"}
        else:
            results[did] = {"ok": True, "queued": True, "status": "queued", "pending_id": pending_ids.get(did)}

    return results


async def replay_pending_commands(device_id: str, conn=None) -> tuple:
    """
    设备上线后，重放所有待执行命令。

    在设备注册完成后调用。
    返回 (成功发送数, 已重放的 {(module, action)} 集合)。

    conn: 调用方的 DeviceConnection，用于检测连接是否被新连接替换，
          若被替换则立即停止回放，避免并发回放导致命令重复发送。
    """
    from ..db import get_pending_commands, mark_pending_command_delivered
    from ..db.crud import now_iso
    import json as _json

    pending = get_pending_commands(device_id)
    if not pending:
        return 0, set()

    delivered = 0
    replayed_keys: set = set()
    for cmd in pending:
        cmd_id = int(cmd.get("id", 0))

        # 检查命令是否在遍历期间过期
        expires_at = cmd.get("expires_at", "")
        if expires_at and expires_at < now_iso():
            try:
                mark_pending_command_delivered(cmd_id)
            except Exception:
                pass
            _logger.debug("skipped expired pending command %d for %s", cmd_id, device_id)
            continue

        try:
            msg = _json.loads(cmd.get("message_json", "{}"))
        except Exception:
            mark_pending_command_delivered(cmd_id)
            continue

        if not isinstance(msg, dict) or "type" not in msg:
            mark_pending_command_delivered(cmd_id)
            continue

        # 检查连接是否已被新连接替换（防止并发回放）
        current = device_hub.get_connection(device_id)
        if not current or (conn is not None and current is not conn):
            _logger.info("connection replaced during replay for %s, stopping", device_id)
            break

        # 发送（不等待响应，避免阻塞连接初始化）
        try:
            sent = await device_hub.send_to_device(device_id, msg)
            if not sent:
                break  # 发送失败，连接已断
            # 每发送一条就刷新一次心跳，防止长回放被 heartbeat_checker 误踢
            device_hub.update_heartbeat(device_id)
        except Exception as e:
            _logger.warning("failed to send pending command %d to %s: %s", cmd_id, device_id, e)
            break

        # 标记已送达（与发送分开处理，避免 DB 异常导致无限重发）
        try:
            mark_pending_command_delivered(cmd_id)
        except Exception as e:
            _logger.error("failed to mark command %d as delivered (already sent): %s", cmd_id, e)

        delivered += 1
        replayed_keys.add((msg.get("module", ""), msg.get("action", "")))
        _logger.info("replayed pending command %d to %s: %s.%s", cmd_id, device_id, cmd.get("module"), cmd.get("action"))

    return delivered, replayed_keys


async def auto_sync_on_connect(device_id: str, conn=None, replayed_commands: set = None) -> dict:
    """
    设备上线后自动推送所有当前最新持久状态。

    在 replay_pending_commands 之后调用。不等待设备响应（fire-and-forget），
    避免阻塞连接初始化循环。失败不影响连接。

    实际逻辑委托给 sync_registry.run_all_sync_providers，
    各功能通过 @register_sync_provider 装饰器声明式注册。
    """
    from .sync_registry import run_all_sync_providers
    return await run_all_sync_providers(
        device_id, conn, replayed_commands or set(),
    )


async def sync_config_to_device(device_id: str, module: str, config: dict, timeout: float = 30.0) -> dict:
    """同步配置到设备"""
    import uuid
    request_id = str(uuid.uuid4())

    message = {
        "type": "sync",
        "module": module,
        "action": "push",
        "data": config,
        "request_id": request_id
    }

    result = await device_hub.request_device(device_id, message, timeout)

    # sync_logs 写入走 run_db:此函数被"规则变更→全量下发"逐台调用,同步写在
    # 事件循环上会在 classroom.db 锁争用时反复钉死循环(2026-07-09 加关键词
    # 全站无响应事故)。
    if result is None:
        await run_db(create_sync_log, device_id, module, "sync_push", "timeout", "同步超时")
        return {"ok": False, "error": "同步超时或设备离线"}

    await run_db(create_sync_log, device_id, module, "sync_push",
                 "success" if result.get("ok") else "failed", "")
    return result


async def request_device_config(device_id: str, module: str, tables: list = None, timeout: float = 30.0) -> dict:
    """请求设备上传配置"""
    import uuid
    request_id = str(uuid.uuid4())

    message = {
        "type": "sync",
        "module": module,
        "action": "pull",
        "data": {"tables": tables or []},
        "request_id": request_id
    }

    result = await device_hub.request_device(device_id, message, timeout)

    if result is None:
        await run_db(create_sync_log, device_id, module, "sync_pull", "timeout", "拉取超时")
        return {"ok": False, "error": "拉取超时或设备离线"}

    await run_db(create_sync_log, device_id, module, "sync_pull",
                 "success" if result.get("ok") else "failed", "")
    return result


async def batch_sync_config(device_ids: list, module: str, config: dict,
                            timeout: float = 30.0) -> dict:
    """批量同步配置到多个设备"""
    results = {}
    tasks = []

    for device_id in device_ids:
        tasks.append(sync_config_to_device(device_id, module, config, timeout))

    if tasks:
        task_results = await asyncio.gather(*tasks, return_exceptions=True)
        for device_id, result in zip(device_ids, task_results):
            if isinstance(result, Exception):
                results[device_id] = {"ok": False, "error": str(result)}
            else:
                results[device_id] = result

    return results


async def batch_send_command(
    device_ids: list,
    module: str,
    action: str,
    data: dict = None,
    *,
    timeout: float = 30.0,
    log_message: str = "",
) -> dict:
    """批量发送命令到多个设备"""
    results = {}
    tasks = []

    for device_id in device_ids:
        tasks.append(
            send_command_to_device(
                device_id,
                module,
                action,
                data,
                timeout=timeout,
                log_message=log_message,
            )
        )

    if tasks:
        task_results = await asyncio.gather(*tasks, return_exceptions=True)
        for device_id, result in zip(device_ids, task_results):
            if isinstance(result, Exception):
                results[device_id] = {"ok": False, "error": str(result)}
            else:
                results[device_id] = result

    return results

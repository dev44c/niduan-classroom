"""FastAPI 主应用"""
import asyncio
import hashlib
import hmac
import json
import logging
import ssl
import time
import uuid
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Query, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from pathlib import Path

from .config import get_config
from .cors_config import configured_cors_origins
from .db import (
    init_db,
    create_device,
    update_device_status,
    ensure_admin_user,
    get_user_by_username,
    verify_password,
    set_user_must_change_password,
    find_device_identity_merge_candidate,
    merge_device_identity,
)
from .db.aio import run_db
from .auth import generate_challenge, verify_challenge_response, get_current_user
from .static_files import resolve_spa_asset
from .ws_tickets import consume_ws_ticket
from community_wire import (
    derive_community_comm_secret,
    create_session as create_hmac_session,
    wrap_message,
    unwrap_message,
    MessageIntegrityError,
    open_response,
    seal_response,
    seal_command as _seal_cmd,
)
from .websocket import device_hub, handle_client_message
from .routers import (
    auth_router,
    student_auth_router,
    devices_router,
    netguard_router,
    classroom_router,
    groups_router,
    students_router,
    rollcall_router,
    audit_router,
    system_router,
    files_router,
    remotedesktop_router,
    class_session_router,
    broadcast_input_router,
    screenbroadcast_router,
    screenbroadcast_runtime_router,
    screenbroadcast_webrtc_router,
    clientlogs_router,
    sysctl_router,
    sync_providers_router,
    announce_router,
    bookmarks_router,
    message_router,
    backup_router,
    user_prefs_router,
    notifications_router,
    whiteboard_router,
)
from .db.migrations.netguard_server import init_netguard_db
from .restart import make_instance_id, write_restart_state
from .startup_checks import (
    StartupIssue,
    format_startup_errors,
    merge_migration_results,
    run_startup_self_check,
    set_latest_startup_report,
)

logger = logging.getLogger(__name__)


def _make_server_proof(
    challenge: str,
    client_nonce: str,
    comm_secret: str,
    secret_key: str,
) -> str:
    key = hmac.new(
        (comm_secret or "").encode("utf-8"),
        (secret_key or "").encode("utf-8"),
        hashlib.sha256,
    ).digest()
    payload = f"server|{challenge}|{client_nonce}".encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = get_config()

    # ===== 实例标识 + 重启状态持久化 =====
    # instance_id 让前端能确认"重启后是新进程",避免同一进程返回旧 id 误判
    app.state.instance_id = make_instance_id()
    app.state.started_at = time.time()
    app.state.restart_in_progress = False
    try:
        from .config import ensure_data_dir as _ensure_data_dir
        write_restart_state(_ensure_data_dir(), cfg.server.host, cfg.server.port)
    except Exception as exc:
        logger.warning("write_restart_state failed: %s", exc)

    # ===== 日志基础设施（优先于自检，捕获后续阶段的日志） =====
    try:
        from .logging_setup import setup_server_logging
        setup_server_logging()
    except Exception as _log_err:
        # 日志初始化失败不应阻止服务启动，但需要记录（此时只能 stderr）
        import sys as _sys
        print(f"[WARN] 服务端日志初始化失败: {_log_err}", file=_sys.stderr)

    logger.info("Classroom Control Community Edition starting (no license file required)")

    startup_report = run_startup_self_check(cfg, check_port=False)

    migrations = []
    try:
        migrations.append(init_db())
        migrations.append(init_netguard_db())
        startup_report = merge_migration_results(startup_report, migrations)
        startup_report.ok = len(startup_report.errors) == 0
    except Exception as exc:
        startup_report.errors.append(
            StartupIssue(
                code="startup.migration.failed",
                message=f"数据库迁移失败: {exc}",
                location="database",
                hint="请检查数据目录权限与数据库文件状态",
            )
        )
        startup_report.ok = False
        set_latest_startup_report(startup_report)
        raise RuntimeError(f"数据库迁移失败: {exc}") from exc

    set_latest_startup_report(startup_report)
    if startup_report.strict and not startup_report.ok:
        raise RuntimeError(f"启动自检失败:\n{format_startup_errors(startup_report)}")

    # 首次启动：如果管理员仍在使用初始密码，写入 must_change_password 标记，后续接口将强制改密。
    ensure_admin_user(cfg.auth.admin_username, cfg.auth.admin_password)
    try:
        if getattr(cfg.auth, "force_password_change_on_default", False):
            u = get_user_by_username(cfg.auth.admin_username)
            if u is not None and verify_password(cfg.auth.admin_password, u.password_hash):
                set_user_must_change_password(cfg.auth.admin_username, True)
    except Exception:
        # 启动阶段不应因策略检查失败导致服务不可用
        pass

    # 启动心跳检测
    async def heartbeat_checker():
        while True:
            await asyncio.sleep(30)
            now = time.time()
            for device_id, conn in list(device_hub.get_all_connections().items()):
                if now - conn.last_heartbeat > 60:
                    # 超过60秒没有心跳，认为断开
                    ws = conn.websocket
                    topology_token = None
                    topology_handler = None
                    try:
                        from .routers.screenbroadcast import (
                            capture_device_topology_token,
                            handle_device_topology_change,
                        )
                        topology_token = capture_device_topology_token(device_id, conn)
                        topology_handler = handle_device_topology_change
                    except Exception:
                        logger.debug("capture heartbeat topology token failed", exc_info=True)
                    await device_hub.unregister(device_id, expected_websocket=ws)
                    if device_hub.get_connection(device_id) is None:
                        await run_db(update_device_status, device_id, "offline")
                        if topology_handler is not None:
                            try:
                                await topology_handler(
                                    device_id, online=False, token=topology_token,
                                )
                            except Exception:
                                logger.debug(
                                    "screenbroadcast heartbeat topology hook failed",
                                    exc_info=True,
                                )
                    # 关闭 WebSocket，触发客户端重连
                    try:
                        await ws.close(code=4002, reason="Heartbeat timeout")
                    except Exception:
                        pass

    task = asyncio.create_task(heartbeat_checker())

    # 离线命令队列清理（每小时清理已送达/过期的旧记录）
    async def pending_commands_cleanup():
        while True:
            await asyncio.sleep(3600)
            try:
                from .db import cleanup_expired_pending_commands
                deleted = cleanup_expired_pending_commands()
                if deleted:
                    logger.info("cleaned up %d expired/delivered pending commands", deleted)
            except Exception as e:
                logger.warning("pending commands cleanup failed: %s", e)

    asyncio.create_task(pending_commands_cleanup())

    # sync_logs 保留期清理（启动后 120s + 每天一次；分批删除，卸到线程池不占事件循环）
    async def sync_logs_cleanup():
        from .db import cleanup_old_sync_logs
        await asyncio.sleep(120)
        while True:
            try:
                deleted = await asyncio.to_thread(cleanup_old_sync_logs)
                if deleted:
                    logger.info("sync_logs cleanup: deleted %d rows older than retention", deleted)
            except Exception as e:
                logger.warning("sync_logs cleanup failed: %s", e)
            await asyncio.sleep(24 * 3600)

    asyncio.create_task(sync_logs_cleanup())

    # 客户端日志存档清理（每天凌晨 + 启动后 60s 各跑一次）
    async def client_logs_cleanup():
        from .routers.clientlogs import cleanup_old_client_logs
        # 启动后延迟 60s 先清理一次历史残留
        await asyncio.sleep(60)
        while True:
            try:
                # 接入存储门面登记表后该函数会碰 sqlite——不能再直接跑在事件循环上
                stats = await asyncio.to_thread(
                    cleanup_old_client_logs, max_age_days=30, max_total_mb=1024
                )
                if stats["deleted_old"] or stats["deleted_size_limit"]:
                    logger.info(
                        "client_logs cleanup: deleted %d old + %d size-limit files, %.1fMB -> %.1fMB",
                        stats["deleted_old"], stats["deleted_size_limit"],
                        stats["total_mb_before"], stats["total_mb_after"],
                    )
            except Exception as e:
                logger.warning("client_logs cleanup failed: %s", e)
            await asyncio.sleep(24 * 3600)

    asyncio.create_task(client_logs_cleanup())

    # NetGuard 审计缓存清理（保留 7 天 + 每设备 5 万行上限；每天 + 启动后 90s）
    async def netguard_audit_cleanup():
        from .db import purge_client_audit_logs
        await asyncio.sleep(90)
        while True:
            try:
                deleted = await asyncio.to_thread(
                    purge_client_audit_logs, 7, 50000,
                )
                if deleted:
                    logger.info("netguard audit cleanup: purged %d row(s)", deleted)
            except Exception as e:
                logger.warning("netguard audit cleanup failed: %s", e)
            await asyncio.sleep(24 * 3600)

    asyncio.create_task(netguard_audit_cleanup())

    # 登录安全周期清理：失败记录 / 过期会话 / 过期可信设备 / 过期 webauthn 挑战
    async def auth_security_cleanup():
        from . import auth_lockout, auth_sessions, auth_trusted_device, mfa_passkey
        from . import auth_sessions as sess
        # 启动时预热吊销列表内存缓存
        try:
            sess.ensure_cache_loaded()
        except Exception as exc:
            logger.warning("session cache preload failed: %s", exc)
        await asyncio.sleep(180)
        while True:
            try:
                n_fail = auth_lockout.cleanup_old_failures()
                n_sess = auth_sessions.cleanup_expired_sessions()
                n_td = auth_trusted_device.cleanup_expired()
                n_ch = mfa_passkey.cleanup_expired_challenges()
                if n_fail or n_sess or n_td or n_ch:
                    logger.info(
                        "auth_security cleanup: failures=%d sessions=%d trusted=%d challenges=%d",
                        n_fail, n_sess, n_td, n_ch,
                    )
            except Exception as exc:
                logger.warning("auth_security cleanup failed: %s", exc)
            await asyncio.sleep(3600)

    asyncio.create_task(auth_security_cleanup())

    # HTTPS 证书热重载（外部续期任务/管理界面更新证书文件后，免重启生效）
    ssl_reload_task = None
    try:
        from .ssl_reload import ssl_reload_watcher, ssl_hot_reload_active
        if ssl_hot_reload_active():
            ssl_reload_task = asyncio.create_task(ssl_reload_watcher())
    except Exception:
        logger.exception("ssl reload watcher 启动失败（不影响 HTTPS 服务）")

    # 预热三大管控版本号到内存（供 heartbeat_ack 零 DB 开销附带）
    try:
        from .websocket.policy_sync import seed_policy_versions_sync
        await run_db(seed_policy_versions_sync)
    except Exception:
        logger.debug("seed_policy_versions_sync failed", exc_info=True)

    # 临时放行过期检查(每 30s)
    async def temp_allow_expiry_checker():
        from .routers.netguard import _expire_temp_allow_task, _bump_rules_version
        from .websocket.policy_sync import schedule_policy_sync
        while True:
            await asyncio.sleep(30)
            try:
                def _expire_and_bump():
                    n = _expire_temp_allow_task()
                    if n > 0:
                        _bump_rules_version()
                    return n
                n = await run_db(_expire_and_bump)
                if n > 0:
                    logger.info("expired %d temp_allow rules, scheduling online sync", n)
                    schedule_policy_sync("netguard")
            except Exception:
                logger.warning("temp_allow expiry re-sync failed", exc_info=True)

    temp_allow_task = asyncio.create_task(temp_allow_expiry_checker())

    # 应用策略定时计划检查器
    async def app_policy_schedule_checker():
        from .db import (
            get_due_schedules as _get_due,
            get_deactivation_due_schedules as _get_deact,
            get_app_policy_template as _get_tmpl,
            mark_schedule_activated as _mark_act,
            mark_schedule_deactivated as _mark_deact,
            get_command_target_ids_by_group_ids as _resolve_groups,
        )
        from .websocket.hub import device_hub as _hub
        from .websocket.policy_sync import dispatch_policy_sync_now
        while True:
            await asyncio.sleep(30)
            try:
                from datetime import datetime as _dt
                now = _dt.now()
                now_iso_str = now.isoformat(timespec="seconds")
                now_time = now.strftime("%H:%M")
                now_weekday = str(now.isoweekday())

                def _load_due_batches():
                    due_items = []
                    for sched in _get_due(now_iso_str, now_time, now_weekday):
                        tmpl = _get_tmpl(sched.template_id)
                        if not tmpl:
                            continue
                        try:
                            items = json.loads(tmpl.items_json)
                        except Exception:
                            items = []
                        try:
                            dids = json.loads(sched.device_ids_json)
                        except Exception:
                            dids = []
                        try:
                            gids = json.loads(sched.group_ids_json)
                        except Exception:
                            gids = []
                        targets = list(set(dids + list(_resolve_groups(gids))))
                        if targets:
                            due_items.append((sched, tmpl, items if isinstance(items, list) else [], targets))
                    deact_items = []
                    for sched in _get_deact(now_iso_str, now_time, now_weekday):
                        try:
                            dids = json.loads(sched.device_ids_json)
                        except Exception:
                            dids = []
                        try:
                            gids = json.loads(sched.group_ids_json)
                        except Exception:
                            gids = []
                        targets = list(set(dids + list(_resolve_groups(gids))))
                        if targets:
                            deact_items.append((sched, targets))
                    return due_items, deact_items

                due_items, deact_items = await run_db(_load_due_batches)

                # 激活到期计划（非阻塞 fire-and-forget）
                for sched, tmpl, items, targets in due_items:
                    ver = f"sched-{sched.id}-{now_iso_str}"
                    policy = {
                        "version": ver,
                        "policy_version": ver,
                        "items": items,
                        "keywords": [],
                        "blacklist_enabled": bool(tmpl.guardian_enabled),
                        "whitelist_enabled": False,
                    }
                    sync_msg = {
                        "type": "sync",
                        "module": "classroom",
                        "action": "push",
                        "data": {
                            "app_policy": policy,
                            "guardian_enabled": bool(tmpl.guardian_enabled),
                            "guardian_interval_sec": int(tmpl.guardian_interval_sec),
                        },
                    }
                    online = set(_hub.get_online_devices())
                    online_targets = [t for t in targets if t in online]
                    if online_targets:
                        await asyncio.gather(
                            *(_hub.send_to_device(t, sync_msg) for t in online_targets),
                            return_exceptions=True,
                        )
                    await run_db(_mark_act, sched.id)
                    logger.info("Schedule %d activated: template=%s targets=%d", sched.id, tmpl.name, len(targets))

                # 停用到期计划：恢复目标设备的正常三层策略（而不是永久清空）
                for sched, targets in deact_items:
                    await dispatch_policy_sync_now("app_policy", targets)
                    await run_db(_mark_deact, sched.id)
                    logger.info("Schedule %d deactivated, restored 3-layer policy: targets=%d", sched.id, len(targets))
            except Exception:
                logger.warning("app_policy_schedule_checker error", exc_info=True)

    schedule_task = asyncio.create_task(app_policy_schedule_checker())

    # 课堂会话到时收尾检查器(每 30s)。
    # 触发原因:`_cs_auto_close_if_expired` 是惰性的,只在 DB 查询时才把过期会话
    # 标为 closed,而且它只改 DB 状态,不会触发 auto.session_complete 加分钩子。
    # 教师手动下课时端点会显式调用加分,但到时间被系统自动结束的会话之前没人加分。
    # 这个 checker 主动扫描"过期但未收尾"的会话,走和手动下课一样的 _finalize_session_close,
    # 用 session_finalized 审计事件做幂等,避免重复加分/重复推送。
    async def class_session_expiry_checker():
        from .routers.class_session import _finalize_session_close
        from datetime import datetime as _dt
        while True:
            await asyncio.sleep(30)
            try:
                now_str = _dt.now().isoformat(timespec="seconds")
                from .db import find_expired_unfinalized_class_sessions
                expired_ids = find_expired_unfinalized_class_sessions(now_str, limit=100)
                for sid in expired_ids:
                    try:
                        await _finalize_session_close(
                            session_id=int(sid),
                            reason="session expired",
                            actor="system",
                            auto=True,
                        )
                        logger.info("class_session %d auto-finalized on expiry", sid)
                    except Exception:
                        logger.exception("class_session %d auto-finalize failed", sid)
            except Exception:
                logger.exception("class_session_expiry_checker tick failed")

    class_session_expiry_task = asyncio.create_task(class_session_expiry_checker())

    # 签退自动触发检查器 (每 5s 扫一次到期自动签退)
    async def class_session_checkout_checker():
        from .routers.class_session import run_checkout_auto_start_tick
        while True:
            await asyncio.sleep(5)
            try:
                await run_checkout_auto_start_tick()
            except Exception:
                logger.exception("run_checkout_auto_start_tick failed")

    class_session_checkout_task = asyncio.create_task(class_session_checkout_checker())

    # 初始化签名密钥对（首次启动自动生成）
    try:
        from .signing import get_or_create_keypair
        get_or_create_keypair()
    except Exception as exc:
        logger.warning("Failed to initialize signing keypair: %s", exc)

    # 启动 UDP 局域网发现应答器（仅本地部署模式）
    try:
        from .discovery_responder import start_responder
        start_responder(cfg)
    except Exception as exc:
        logger.warning("UDP discovery responder 启动失败: %s", exc)

    try:
        yield
    finally:
        try:
            from .number_bomb_service import number_bomb_manager
            await number_bomb_manager.shutdown()
        except Exception:
            pass

    # 停止证书热重载 watcher
    if ssl_reload_task:
        ssl_reload_task.cancel()
        try:
            await ssl_reload_task
        except (asyncio.CancelledError, Exception):
            pass

    # 关闭时清理
    task.cancel()
    temp_allow_task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    try:
        await temp_allow_task
    except asyncio.CancelledError:
        pass
    try:
        schedule_task.cancel()
        await schedule_task
    except (asyncio.CancelledError, Exception):
        pass
    try:
        class_session_expiry_task.cancel()
        await class_session_expiry_task
    except (asyncio.CancelledError, Exception):
        pass
    try:
        class_session_checkout_task.cancel()
        await class_session_checkout_task
    except (asyncio.CancelledError, Exception):
        pass

    # 停止 UDP 发现应答器
    try:
        from .discovery_responder import stop_responder
        stop_responder()
    except Exception:
        pass


app = FastAPI(
    title="拟端电子教室",
    description="拟端电子教室（社区版）服务端接口",
    version="1.0.0",
    lifespan=lifespan
)


def _build_error_response(
    request: Request,
    *,
    status_code: int,
    error_message: str,
    detail: object,
) -> JSONResponse:
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
    return JSONResponse(
        status_code=status_code,
        content={
            "ok": False,
            "error": error_message,
            "detail": detail,
            "path": request.url.path,
            "request_id": request_id,
        },
    )


def _extract_error_message(detail: object, fallback: str) -> str:
    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    if isinstance(detail, list) and detail:
        first = detail[0]
        if isinstance(first, dict):
            msg = first.get("msg")
            if isinstance(msg, str) and msg.strip():
                return msg.strip()
    return fallback


def _humanize_feature_error(detail: object) -> Optional[str]:
    """把功能拒绝机器码转成中文可读提示。

    detail 里保留机器码供前端程序化判断；这里另生成中文提示文案。
    """
    if not isinstance(detail, str):
        return None
    if detail.startswith("feature_not_licensed:"):
        prefix, template = "feature_not_licensed:", "社区版未包含{join}：{names}。"
    elif detail.startswith("feature_not_granted:"):
        prefix, template = "feature_not_granted:", "当前账号无权访问{join}：{names}。"
    else:
        return None
    raw = detail.split(":", 1)[1]
    keys = [k.strip() for k in raw.split(",") if k.strip()]
    if not keys:
        return None
    from .license_features import FEATURE_LABEL
    names = "、".join(FEATURE_LABEL.get(k, k) for k in keys)
    join_word = "以下任一功能" if len(keys) > 1 else "此功能"
    return template.format(join=join_word, names=names)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    detail = exc.detail
    message = _humanize_feature_error(detail) or _extract_error_message(detail, "请求失败")
    if exc.status_code >= 500:
        logger.error("http exception path=%s status=%s detail=%s", request.url.path, exc.status_code, detail)
    return _build_error_response(
        request,
        status_code=exc.status_code,
        error_message=message,
        detail=detail,
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    detail = exc.errors()
    message = _extract_error_message(detail, "请求参数校验失败")
    return _build_error_response(
        request,
        status_code=422,
        error_message=message,
        detail=detail,
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("unhandled exception path=%s", request.url.path)
    return _build_error_response(
        request,
        status_code=500,
        error_message="服务器内部错误",
        detail="internal_server_error",
    )

# CORS 配置
app.add_middleware(
    CORSMiddleware,
    allow_origins=configured_cors_origins(get_config()),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Requested-With"],
)

# 注册路由
app.include_router(auth_router)
app.include_router(student_auth_router)
app.include_router(devices_router)
app.include_router(netguard_router)
app.include_router(classroom_router)
app.include_router(groups_router)
app.include_router(students_router)
app.include_router(rollcall_router)
app.include_router(audit_router)
app.include_router(system_router)
app.include_router(files_router)
app.include_router(remotedesktop_router)
app.include_router(class_session_router)
app.include_router(broadcast_input_router)
app.include_router(screenbroadcast_router)
app.include_router(screenbroadcast_runtime_router)
app.include_router(screenbroadcast_webrtc_router)
app.include_router(clientlogs_router)
app.include_router(sysctl_router)
app.include_router(sync_providers_router)
app.include_router(announce_router)
app.include_router(bookmarks_router)
app.include_router(message_router)
app.include_router(backup_router)
app.include_router(user_prefs_router)
app.include_router(notifications_router)
app.include_router(whiteboard_router)

# 挂载 VNC WebSocket 代理端点
from .routers.remotedesktop import mount_vnc_websockets
mount_vnc_websockets(app)


# ===== 学生端 WebSocket =====

async def _merge_replaced_device_identity(device_id: str, device_name: str) -> Optional[dict]:
    """新 id 上线时，按唯一同名离线旧设备自动接续课堂考勤身份。"""
    old_id = await run_db(
        find_device_identity_merge_candidate,
        device_name,
        exclude_device_id=device_id,
        require_offline=True,
    )
    if not old_id or device_hub.get_connection(old_id) is not None:
        return None
    result = await run_db(
        merge_device_identity,
        old_id,
        device_id,
        actor="system",
        reason="device_id changed; same hostname",
    )
    if result.get("ok"):
        logger.info(
            "merged replaced device identity: old=%s new=%s name=%s",
            old_id, device_id, device_name,
        )
        return result
    logger.info(
        "skip replaced-device merge: old=%s new=%s reason=%s",
        old_id, device_id, result.get("error", ""),
    )
    return None


@app.websocket("/ws/client")
async def websocket_client(
    websocket: WebSocket,
    device_id: str = Query(...),
    device_name: str = Query(""),
    os_info: str = Query(""),
    lan_ip: str = Query(""),
    headless: str = Query(""),
    wol: str = Query("")
):
    """学生端 WebSocket 连接"""
    await websocket.accept()

    config = get_config()
    client_ip = websocket.client.host if websocket.client else ""

    # === 密钥认证（社区版使用 secret_key 派生通信密钥） ===
    comm_secret = derive_community_comm_secret(config.server.secret_key)
    server_session = None

    try:
        challenge = generate_challenge()
        await websocket.send_json({"type": "auth_challenge", "challenge": challenge})

        auth_msg = await asyncio.wait_for(websocket.receive_json(), timeout=10.0)
        if auth_msg.get("type") != "auth_response":
            await websocket.send_json({"type": "auth_failed", "reason": "Invalid response type"})
            await websocket.close(code=4001, reason="Auth failed")
            return

        response = auth_msg.get("response", "")
        if not verify_challenge_response(challenge, response, comm_secret, config.server.secret_key):
            await websocket.send_json({"type": "auth_failed", "reason": "Invalid key"})
            await websocket.close(code=4001, reason="Auth failed")
            return

        client_nonce = str(auth_msg.get("client_nonce", "") or "")
        server_session = create_hmac_session(comm_secret, challenge)
        server_proof = _make_server_proof(
            challenge,
            client_nonce,
            comm_secret,
            config.server.secret_key,
        )
        await websocket.send_json({"type": "auth_success", "server_proof": server_proof})
    except asyncio.TimeoutError:
        await websocket.send_json({"type": "auth_failed", "reason": "Timeout"})
        await websocket.close(code=4001, reason="Auth timeout")
        return
    except Exception as e:
        await websocket.close(code=4001, reason=str(e))
        return

    # === 克隆冲突检测 ===
    # 学校机房镜像 Ghost 出来多台学生机共用同一 device_id。若不拦,新老连接会
    # 互相踢下线,web 端看到的设备数会远小于实际学生机数。判据:异名,或同名
    # 但来源 IP 不同(镜像没改主机名时)。策略:保留已在线那条连接,给新来的发
    # 一条 system.reset_device_id 指令让它自己重置 id 后重连。
    existing = device_hub.detect_clone_collision(device_id, device_name or device_id, client_ip)
    if existing is not None and server_session is not None:
        logger.warning(
            "device_id collision detected: id=%s existing_name=%s incoming_name=%s incoming_ip=%s; "
            "asking incoming client to reset its device_id",
            device_id, existing.device_name, device_name, client_ip,
        )
        try:
            sealed = _seal_cmd(
                server_session,
                "system",
                "reset_device_id",
                {"reason": "duplicate device_id detected, likely cloned image"},
                msg_type="command",
            )
            await websocket.send_bytes(sealed)
        except Exception as _e:
            logger.debug("failed to send reset_device_id to colliding client: %s", _e)
        try:
            await websocket.close(code=4002, reason="duplicate device_id")
        except Exception:
            pass
        return

    # === 换机 / device_id 意外变化：同名旧设备已离线时自动接续考勤身份 ===
    await _merge_replaced_device_identity(device_id, device_name or device_id)

    # === 注册设备 ===
    # headless=登录屏(无人登录)客户端：只跑看屏/遠控核心模块，classroom 等完整模块未加载。
    # 供 WebUI 指挥台据此适配，避免对 headless 设备发完整模块命令而弹「Unknown module」。
    is_headless = str(headless or "").strip().lower() in ("1", "true", "yes")
    conn = await device_hub.register(
        device_id=device_id,
        websocket=websocket,
        device_name=device_name or device_id,
        ip=client_ip,
        os_info=os_info,
        hmac_session=server_session,
        headless=is_headless,
    )
    try:
        from .routers.screenbroadcast import (
            capture_device_topology_token,
            handle_device_topology_change,
        )
        topology_token = capture_device_topology_token(device_id, conn)
        asyncio.create_task(
            handle_device_topology_change(
                device_id, online=True, token=topology_token,
            )
        )
    except Exception:
        logger.debug("screenbroadcast online topology hook failed", exc_info=True)

    # 更新数据库（lan_ip 为客户端上报的主网卡 IPv4，供 P2P 中继按网段分组）
    # 经 run_db 卸载:重连风暴时握手路径若在锁着的 DB 上同步 busy-wait,会冻结
    # 事件循环并放大风暴(2026-07-04 全员掉线事故)
    # wol 为客户端上报的网卡 MAC/IP/掩码，供「开机」(网络唤醒) 使用
    from .wol import sanitize_wol_targets
    await run_db(create_device, device_id, device_name or device_id, client_ip,
                 os_info, lan_ip=str(lan_ip or "").strip(),
                 wol_targets=sanitize_wol_targets(wol))

    # replay + auto_sync 可能串行耗时（多个 provider 各自 await 30s 超时），
    # 放到后台任务执行，websocket_client 立刻进入 recv 循环保持心跳刷新，
    # 避免 heartbeat_checker 在初始化期间误踢新连接。
    async def _startup_sync():
        try:
            # 优先恢复管理端正在监看的 screenwatch 推流，避免被耗时的业务模块同步阻塞数秒
            from .websocket.handlers import (
                auto_sync_on_connect,
                get_active_screenwatch_params,
                replay_pending_commands,
                send_command_to_device,
            )
            sw_params = get_active_screenwatch_params(device_id)
            if sw_params and device_hub.has_frame_subscribers() and device_hub.get_connection(device_id) is conn:
                try:
                    await send_command_to_device(
                        device_id, "screenwatch", "start_stream", sw_params, timeout=5.0,
                    )
                except Exception as sw_exc:
                    logger.debug("auto-resume screenwatch failed for %s: %s", device_id, sw_exc)

            replayed_count, replayed_commands = await replay_pending_commands(device_id, conn)
            if replayed_count > 0:
                logger.info("replayed %d pending commands to device %s", replayed_count, device_id)
            # replay 期间连接可能被新连接替换，此时跳过 auto_sync
            if device_hub.get_connection(device_id) is not conn:
                return
            sync_result = await auto_sync_on_connect(device_id, conn=conn, replayed_commands=replayed_commands)
            if sync_result.get("synced"):
                logger.info("auto_sync to %s: %s", device_id, sync_result["synced"])
            if sync_result.get("errors"):
                logger.warning("auto_sync errors for %s: %s", device_id, sync_result["errors"])
        except Exception as e:
            logger.warning("startup sync failed for %s: %s", device_id, e)

    asyncio.create_task(_startup_sync())

    try:
        while True:
            ws_msg = await websocket.receive()

            # 收到任何消息都刷新心跳时间戳（证明连接活跃），
            # 不依赖单一 heartbeat 消息类型——即使心跳处理延迟，其他消息也能保活
            device_hub.update_heartbeat(device_id)

            if server_session is not None:
                if "bytes" in ws_msg and ws_msg["bytes"]:
                    raw_bytes = ws_msg["bytes"]
                    # 高频二进制帧（BCFE 加密）：走 frame_codec 专用路径，不经 JSON
                    from frame_codec import is_enc_frame, open_enc_frame, FrameCodecError
                    if is_enc_frame(raw_bytes):
                        try:
                            header, payload = open_enc_frame(server_session.session_key, raw_bytes)
                        except FrameCodecError as fce:
                            logger.warning("binary frame decode failed device=%s: %s", device_id, fce)
                            continue
                        from .websocket.handlers import handle_client_binary_frame
                        await handle_client_binary_frame(conn, header, payload)
                        continue
                    # 加密通道：AES-GCM（客户端发来的命令响应/事件）
                    try:
                        message = open_response(server_session, raw_bytes)
                    except MessageIntegrityError as mie:
                        logger.warning("AES-GCM 解密失败 device=%s: %s", device_id, mie)
                        await websocket.close(code=4003, reason="Decryption failed")
                        break
                elif "text" in ws_msg and ws_msg["text"]:
                    # 控制消息通道：HMAC 签名（心跳等）
                    try:
                        payload_str = unwrap_message(server_session, ws_msg["text"])
                    except MessageIntegrityError as mie:
                        logger.warning("HMAC 校验失败 device=%s: %s", device_id, mie)
                        await websocket.close(code=4003, reason="Message integrity check failed")
                        break
                    try:
                        message = json.loads(payload_str)
                    except (json.JSONDecodeError, ValueError) as e:
                        logger.warning("JSON 解析失败 device=%s: %s", device_id, e)
                        continue
                else:
                    continue
            else:
                # 无会话：直接 JSON
                if "text" in ws_msg and ws_msg["text"]:
                    try:
                        message = json.loads(ws_msg["text"])
                    except (json.JSONDecodeError, ValueError) as e:
                        logger.warning("JSON 解析失败 device=%s: %s", device_id, e)
                        continue
                else:
                    continue

            response = await handle_client_message(conn, message)
            if response:
                if server_session is not None:
                    # 响应走加密通道
                    sealed = seal_response(server_session, response)
                    await websocket.send_bytes(sealed)
                else:
                    await websocket.send_json(response)

    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.warning("WebSocket 异常 device=%s: %s", device_id, e)
    finally:
        # 传入 expected_websocket：在锁内原子检查，仅当 hub 中仍是本连接时才注销，
        # 避免旧连接清理误删已被新连接替换的条目
        topology_token = None
        topology_handler = None
        try:
            from .routers.screenbroadcast import (
                capture_device_topology_token,
                handle_device_topology_change,
            )
            topology_token = capture_device_topology_token(device_id, conn)
            topology_handler = handle_device_topology_change
        except Exception:
            logger.debug("capture screenbroadcast offline token failed", exc_info=True)
        await device_hub.unregister(device_id, expected_websocket=websocket)
        # 只有确实注销了才更新数据库状态，并清理该设备的过期屏幕帧缓存
        # （保留 _active_screenwatch_params，重连后若有订阅者会自动续推）
        if device_hub.get_connection(device_id) is None:
            try:
                from .websocket.handlers import clear_screenwatch_frame_cache
                clear_screenwatch_frame_cache(device_id)
            except Exception:
                pass
            await run_db(update_device_status, device_id, "offline")
            if topology_handler is not None:
                try:
                    await topology_handler(
                        device_id, online=False, token=topology_token,
                    )
                except Exception:
                    logger.debug("screenbroadcast offline topology hook failed", exc_info=True)


# ===== 管理端 WebSocket（用于实时状态）=====


async def _handle_admin_screenwatch_subscription(
    websocket: WebSocket,
    ws_user: dict,
    *,
    subscribe: bool,
) -> bool:
    """管理端屏幕监看二进制帧订阅开关（校验 screenwatch 许可与教师授予，并衔接空闲自动停流）。"""
    from .websocket.handlers import (
        cancel_idle_screenwatch_cleanup,
        schedule_idle_screenwatch_cleanup,
    )

    if subscribe:
        from .authz import _has_user_feature
        if not await _has_user_feature(ws_user, "screenwatch"):
            logger.warning(
                "rejected admin WS screenwatch frame subscription user=%s role=%s",
                ws_user.get("sub", ""),
                ws_user.get("role", ""),
            )
            try:
                await websocket.send_json({
                    "type": "screenwatch_error",
                    "code": "forbidden",
                    "detail": "无屏幕监看权限",
                })
            except Exception:
                pass
            return False
        device_hub.subscribe_frames(websocket)
        cancel_idle_screenwatch_cleanup()
        return True

    was_sub = device_hub.unsubscribe_frames(websocket)
    if was_sub and not device_hub.has_frame_subscribers():
        schedule_idle_screenwatch_cleanup()
    return True

@app.websocket("/ws/admin")
async def websocket_admin(websocket: WebSocket, ticket: str = Query(...)):
    """管理端 WebSocket 连接（接收设备状态变化）"""
    current_user = consume_ws_ticket(ticket, "admin_ws")
    if current_user is None:
        await websocket.close(code=4001, reason="Invalid token")
        return
    # 强制改密时禁止进入管理员 WS 通道，避免默认口令长期可用
    try:
        u = get_user_by_username(str(current_user.get("sub") or ""))
        if u is None:
            await websocket.close(code=4001, reason="Invalid token")
            return
        if u is not None and bool(getattr(u, "must_change_password", 0)):
            await websocket.close(code=4003, reason="Password change required")
            return
    except Exception:
        await websocket.close(code=4001, reason="Invalid token")
        return

    await websocket.accept()
    ws_user = {
        "user_id": getattr(u, "id", None),
        "sub": str(getattr(u, "username", "") or current_user.get("sub") or ""),
        "role": str(getattr(u, "role", "") or current_user.get("role") or ""),
    }
    # 教师作用域：预先算好可见设备集传给 hub（None=admin 全量）。
    # 快照语义——班级指派变化后教师需刷新页面（重连 WS）才更新可见范围。
    from .scoping import visible_device_ids
    try:
        ws_scope = await visible_device_ids(ws_user)
    except Exception:
        logger.exception("compute admin WS device scope failed; default deny")
        ws_scope = []
    await device_hub.subscribe(
        websocket,
        allowed_device_ids=ws_scope,
        user_info={
            "user_id": ws_user["user_id"],
            "username": ws_user["sub"],
            "role": ws_user["role"],
        },
    )

    # 发送当前在线设备列表（按作用域过滤）
    allowed_set = None if ws_scope is None else set(ws_scope)
    online_devices = []
    for device_id, conn in device_hub.get_all_connections().items():
        if allowed_set is not None and device_id not in allowed_set:
            continue
        online_devices.append({
            "id": device_id,
            "name": conn.device_name,
            "ip": conn.ip,
            "status": "online"
        })

    await websocket.send_json({
        "type": "init",
        "devices": online_devices
    })

    try:
        while True:
            # 接收 text (JSON) 或 binary (broadcast frame) 两类消息
            ws_msg = await websocket.receive()
            if "bytes" in ws_msg and ws_msg["bytes"]:
                # 二进制帧目前只用于屏幕广播 (BCFR magic), 直接派发
                raw = ws_msg["bytes"]
                try:
                    from frame_codec import is_raw_frame, unpack_raw_frame
                    if is_raw_frame(raw):
                        header, payload = unpack_raw_frame(raw)
                        from .routers.screenbroadcast import broadcast_binary_frame_to_clients
                        asyncio.create_task(
                            broadcast_binary_frame_to_clients(header, payload, source_ws=websocket)
                        )
                except Exception as _bin_err:
                    logger.warning("admin WS binary frame parse failed: %s", _bin_err)
                continue
            if "text" not in ws_msg or not ws_msg["text"]:
                continue
            try:
                message = json.loads(ws_msg["text"])
            except (json.JSONDecodeError, ValueError):
                continue
            msg_type = message.get("type")

            if msg_type == "ping":
                await websocket.send_json({"type": "pong"})

            elif msg_type == "subscribe_screenwatch":
                # 仅已获授权且登记的连接才接收高频屏幕帧（二进制 BCFR），其它 admin WS 不受影响
                await _handle_admin_screenwatch_subscription(websocket, ws_user, subscribe=True)

            elif msg_type == "unsubscribe_screenwatch":
                await _handle_admin_screenwatch_subscription(websocket, ws_user, subscribe=False)

            elif msg_type == "subscribe_broadcast_preview":
                # 教师 WebUI 订阅学生投屏「来源预览」:登记后本 admin WS 会收到 v3
                # 编码帧(BCFR 二进制),前端 WebCodecs 解码显示。立即要一帧关键帧,
                # 让浏览器解码器尽快起解(不然要等下一个 IDR)。
                try:
                    from .routers.screenbroadcast import (
                        add_preview_subscriber, request_keyframe_from_source,
                    )
                    add_preview_subscriber(websocket)
                    await request_keyframe_from_source("preview_join")
                except Exception:
                    pass

            elif msg_type == "unsubscribe_broadcast_preview":
                try:
                    from .routers.screenbroadcast import remove_preview_subscriber
                    remove_preview_subscriber(websocket)
                except Exception:
                    pass

            elif msg_type == "request_broadcast_preview_keyframe":
                # 前端解码器丢帧/花屏时主动求一帧 IDR 恢复
                try:
                    from .routers.screenbroadcast import request_keyframe_from_source
                    await request_keyframe_from_source("preview_recover")
                except Exception:
                    pass

            elif msg_type == "rd_signal":
                # WebRTC 信令转发 (admin → client)
                device_id = message.get("device_id")
                signal_data = message.get("data", {})
                session_id = message.get("session_id")
                if device_id and session_id:
                    try:
                        from .websocket.handlers import send_command_to_device
                        result = await send_command_to_device(
                            device_id, "remotedesktop_webrtc", "webrtc_signal",
                            {"session_id": session_id, **signal_data}, timeout=10,
                        )
                        await websocket.send_json({"type": "rd_signal_result", "session_id": session_id, **result})
                    except Exception as e:
                        await websocket.send_json({"type": "rd_signal_result", "session_id": session_id, "ok": False, "error": str(e)})

            elif msg_type == "broadcast_frame":
                # 教师屏幕广播帧转发 (admin → all students)
                # 使用 create_task 彻底解耦，不阻塞 admin WS 消息循环
                frame_data = message.get("data", {})
                if frame_data:
                    try:
                        from .routers.screenbroadcast import broadcast_frame_to_clients
                        asyncio.create_task(broadcast_frame_to_clients(frame_data, source_ws=websocket))
                    except Exception:
                        pass

            elif msg_type == "broadcast_source_stats":
                try:
                    from .routers.screenbroadcast import record_source_stats
                    record_source_stats(websocket, message)
                except Exception:
                    pass

            elif msg_type == "rd_input":
                # 鼠标键盘事件转发 (admin → client), fire-and-forget
                device_id = message.get("device_id")
                session_id = message.get("session_id")
                events = message.get("events", [])
                method = message.get("method", "webrtc")
                if device_id:
                    try:
                        await device_hub.send_to_device(device_id, {
                            "type": "command",
                            "module": f"remotedesktop_{method}",
                            "action": "input_event",
                            "data": {"events": events},
                        })
                    except Exception:
                        pass

    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        was_frame_sub = await device_hub.unsubscribe(websocket)
        # 仅当离开的连接曾订阅屏幕帧且已无其他帧订阅者时调度宽限停流，
        # 避免普通非监看 admin WS 断开反复干扰空闲倒计时。
        if was_frame_sub and not device_hub.has_frame_subscribers():
            try:
                from .websocket.handlers import schedule_idle_screenwatch_cleanup
                schedule_idle_screenwatch_cleanup()
            except Exception:
                pass
        # 断开时注销「来源预览」订阅(否则残留死连接会被每帧 send_bytes 命中)。
        try:
            from .routers.screenbroadcast import remove_preview_subscriber
            remove_preview_subscriber(websocket)
        except Exception:
            pass
        # 若该 admin WS 正在作为屏幕广播的源，主动停止广播，避免僵尸会话
        # 导致离线学生端上线后弹出"永远不会有帧"的广播窗。
        try:
            from .routers.screenbroadcast import stop_if_source_ws
            await stop_if_source_ws(websocket)
        except Exception:
            pass


# ===== API 信息 =====

@app.get("/api/info")
async def get_info():
    """获取服务信息"""
    config = get_config()
    return {
        "name": "拟端电子教室（社区版）",
        "version": "1.0.0",
        "online_devices": len(device_hub.get_online_devices())
    }


# ===== 静态文件（Vue 前端）=====

WEB_DIST = Path(__file__).parent.parent / "web" / "dist"

if WEB_DIST.exists():
    app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")

    @app.get("/")
    async def serve_index():
        index_file = resolve_spa_asset(WEB_DIST, "index.html")
        if index_file is None:
            return {"message": "拟端电子教室社区版服务端接口", "version": "1.0.0"}
        return FileResponse(index_file)

    @app.get("/{path:path}")
    async def serve_spa(path: str):
        file_path = resolve_spa_asset(WEB_DIST, path)
        if file_path is not None:
            return FileResponse(file_path)
        index_file = resolve_spa_asset(WEB_DIST, "index.html")
        if index_file is None:
            return {"message": "拟端电子教室社区版服务端接口", "version": "1.0.0"}
        return FileResponse(index_file)


def run_server():
    """运行服务器"""
    import sys
    import uvicorn
    config = get_config()

    preflight_report = run_startup_self_check(config, check_port=bool(config.startup.check_port_conflict))
    set_latest_startup_report(preflight_report)
    if preflight_report.strict and not preflight_report.ok:
        raise RuntimeError(f"启动自检失败:\n{format_startup_errors(preflight_report)}")

    # SSL：先诊断再决定。证书坏掉绝不能以一段裸 traceback 带走整个进程
    # （uvicorn 只会抛 `[SSL] PEM lib`，既不说哪个文件也不说怎么修）。
    # 诊断 + 策略见 server/ssl_cert_check.py。
    from .ssl_cert_check import (
        CertProblem,
        clear_degraded,
        format_problem,
        policy_is_fail,
        resolve_ssl,
        set_degraded,
    )

    ssl_on_error = getattr(config.server, "ssl_on_error", "fallback")
    decision = resolve_ssl(
        config.server.ssl_certfile, config.server.ssl_keyfile, ssl_on_error
    )
    ssl_opts: dict = {}
    scheme = "http"
    if decision.problem is not None:
        message = format_problem(decision.problem, decision.certfile, decision.keyfile)
        print(message, file=sys.stderr)
        if decision.degraded:
            set_degraded(decision.problem)
            logger.error("%s", message)
            logger.error(
                "已按 server.ssl_on_error=fallback 降级为 HTTP 继续启动；"
                "修复证书后重启即可恢复 HTTPS（降级期间对外只宣告 ws://）"
            )
            print(
                "[警告] HTTPS 证书不可用，已降级为 HTTP 继续启动（学生端/WebUI 均可用）。\n"
                "       修复证书后重启服务即可恢复 HTTPS；"
                "若希望证书不可用时拒绝启动，请设置 server.ssl_on_error: fail",
                file=sys.stderr,
            )
        else:
            clear_degraded()
            logger.error("%s", message)
            print("已按 server.ssl_on_error=fail 拒绝启动。", file=sys.stderr)
            sys.exit(1)
    else:
        clear_degraded()
        ssl_opts = dict(decision.ssl_opts)
        scheme = decision.scheme

    print(f"Starting server on {scheme}://{config.server.host}:{config.server.port}")
    print(f"Secret key for clients: {config.server.secret_key}")
    # 不输出管理员密码到日志，避免默认弱口令在终端/日志中长期暴露
    print(f"Admin username: {config.auth.admin_username} (password is configured in server_config.yaml)")

    run_kwargs = dict(
        host=config.server.host,
        port=config.server.port,
        # WebSocket ping/pong 设置：与应用层心跳（30s 间隔 / 60s 超时）对齐，
        # 避免 uvicorn 默认值（20s/20s）过早断开连接
        ws_ping_interval=30,
        ws_ping_timeout=60,
    )

    if ssl_opts:
        # HTTPS 模式不走 uvicorn.run() 的内部装配，改为自建 Config 并提前
        # load()：拿到 uvicorn 实际使用的 SSLContext 注册给 ssl_reload，
        # 由其后台任务监听证书文件变化（外部续期任务换证书后免重启生效）。
        # 其余行为与 uvicorn.run(app, **run_kwargs, **ssl_opts) 完全一致
        # （单进程、无 reload/workers；Server._serve 检测 loaded=True 不会
        # 重复构建 SSLContext）。
        uvicorn_config = None
        try:
            uvicorn_config = uvicorn.Config(app, **run_kwargs, **ssl_opts)
            uvicorn_config.load()
        except (ssl.SSLError, OSError, ValueError) as exc:
            # 诊断通过后、真正构建 SSLContext 之前，文件仍可能被外部续期
            # 任务改写（或权限变化）。这里兜底同一套策略，同样不抛裸 traceback。
            problem = CertProblem(
                code="ssl.load_failed",
                title="构建 TLS 上下文失败（证书文件在启动校验之后发生了变化）",
                hint="重新上传证书，或检查是否有续期任务正在写这两个文件；再重启服务。",
                detail=f"{type(exc).__name__}: {exc}",
            )
            message = format_problem(problem, decision.certfile, decision.keyfile)
            print(message, file=sys.stderr)
            logger.error("%s", message)
            if policy_is_fail(ssl_on_error):
                sys.exit(1)
            set_degraded(problem)
            print("[警告] 已降级为 HTTP 继续启动；修复证书后重启服务恢复 HTTPS。", file=sys.stderr)
            uvicorn_config = None

        if uvicorn_config is not None:
            from .ssl_reload import register_live_ssl_context

            register_live_ssl_context(
                uvicorn_config.ssl, decision.certfile, decision.keyfile
            )
            server = uvicorn.Server(uvicorn_config)
            try:
                server.run()
            except KeyboardInterrupt:
                pass  # 与 uvicorn.run() 行为一致
            if not server.started:
                sys.exit(3)  # uvicorn.main.STARTUP_FAILURE
            return

    uvicorn.run(
        app,
        **run_kwargs,
    )


if __name__ == "__main__":
    run_server()

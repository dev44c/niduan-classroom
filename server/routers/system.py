"""系统诊断路由。"""
import asyncio
import logging
import os
import shutil
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, Body, Depends, File, Form, Request, UploadFile, HTTPException, status
from fastapi.responses import FileResponse

from ..audit import write_audit
from ..auth import get_current_user, require_password_changed
from ..config import get_config, get_data_dir, save_config
from ..license_features import FEATURE_KEYS
from ..license_guard import effective_license_state
from ..restart import perform_restart, resolve_supervisor, will_supervisor_relaunch
from ..startup_checks import (
    get_latest_startup_report,
    run_startup_self_check,
    set_latest_startup_report,
)
from ..db.aio import run_db


def _is_all_features(features) -> bool:
    """检查功能集合是否覆盖社区版全部核心能力目录。"""
    return bool(FEATURE_KEYS) and set(features or []) >= set(FEATURE_KEYS)


def _require_admin(current_user: dict = Depends(require_password_changed)) -> dict:
    """仅 admin 角色可访问。"""
    if str(current_user.get("role") or "") != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="仅管理员可访问")
    return current_user

logger = logging.getLogger(__name__)

def _ssl_dir() -> Path:
    return get_data_dir() / "ssl"

MAX_CERT_BYTES = 256 * 1024  # 256KB per file

router = APIRouter(prefix="/api/system", tags=["系统诊断"])


@router.get("/server-info")
async def get_server_info(current_user: dict = Depends(require_password_changed)):
    """返回服务器连接信息（需认证）。管理员额外获得明文 secret_key。"""
    config = get_config()
    # 必须用"本次进程实际是否在提供 TLS"而不是裸看配置：证书不可用时服务端
    # 会降级为 HTTP，此时若仍宣告 wss://，学生端会握手失败。
    from ..ssl_cert_check import tls_effective

    scheme = (
        "wss"
        if tls_effective(config.server.ssl_certfile, config.server.ssl_keyfile)
        else "ws"
    )
    is_admin = str(current_user.get("role") or "") == "admin"
    result: dict = {
        "host": config.server.host,
        "port": config.server.port,
        "secret_key_set": bool(config.server.secret_key),
        "ws_scheme": scheme,
    }
    if is_admin:
        result["secret_key"] = config.server.secret_key or ""
    return result


@router.get("/deployment")
async def get_deployment(request: Request, current_user: dict = Depends(get_current_user)):
    """返回当前部署模式与发现端口（用于 WebUI 设置页和客户端拉取）。"""
    config = get_config()
    from ..discovery_responder import (
        detect_local_ips,
        is_private_ipv4,
        get_responder,
        should_enable_discovery,
    )
    ips = detect_local_ips()
    private_ips = [ip for ip in ips if is_private_ipv4(ip)]
    # 管理员浏览器的来源 IP：比本机网卡 IP 更准确地反映服务器的部署位置
    connection_ip: str | None = request.client.host if request.client else None
    return {
        "mode": config.deployment.mode,
        "discovery_port": config.deployment.discovery_port,
        "discovery_active": get_responder() is not None,
        "discovery_should_enable": should_enable_discovery(config, connection_ip),
        "local_ips": ips,
        "private_ips": private_ips,
        "connection_ip": connection_ip,
    }


@router.get("/qr-host")
async def get_qr_host(request: Request, current_user: dict = Depends(get_current_user)):
    """为移动端扫码访问挑选一个最佳 host。

    决策顺序:
    1. 浏览器连接来源 IP 非环回 → 直接复用 (LAN IP / 公网 IP / 反代后端等)
    2. 浏览器走的是 localhost → 服务器跑在本机:回退本机的私网 IP
    3. 还是没有 → 任意一张网卡 IP 兜底
    """
    from ..discovery_responder import detect_local_ips, is_private_ipv4

    connection_ip = request.client.host if request.client else None
    candidates = detect_local_ips()
    private_candidates = [ip for ip in candidates if is_private_ipv4(ip)]

    chosen = ""
    kind = "fallback"
    if connection_ip and connection_ip not in ("127.0.0.1", "::1", ""):
        chosen = connection_ip
        kind = "connection"
    elif private_candidates:
        chosen = private_candidates[0]
        kind = "lan"
    elif candidates:
        chosen = candidates[0]
        kind = "fallback"

    return {
        "host": chosen,
        "kind": kind,
        "connection_ip": connection_ip,
        "candidates": candidates,
        "private_candidates": private_candidates,
    }


_deployment_lock = asyncio.Lock()


@router.get("/firewall")
async def get_firewall_status(current_user: dict = Depends(_require_admin)):
    from ..firewall import manage_firewall
    return await asyncio.to_thread(manage_firewall, get_config().model_copy(deep=True))


@router.post("/firewall")
async def repair_firewall(request: Request, current_user: dict = Depends(_require_admin)):
    from ..firewall import manage_firewall
    async with _deployment_lock:
        result = await asyncio.to_thread(manage_firewall, get_config().model_copy(deep=True), True)
    await run_db(write_audit, action="system.firewall_repair", result=result['status'],
                 request=request, current_user=current_user, detail=result['message'])
    return result


@router.post("/deployment")
async def set_deployment(
    payload: dict,
    request: Request,
    current_user: dict = Depends(_require_admin),
):
    async with _deployment_lock:
        return await _apply_deployment(payload, request, current_user)


async def _apply_deployment(payload, request, current_user):
    """更新部署模式 / 发现端口（保存到 yaml 并重启 UDP 应答器）。"""
    config = get_config()
    mode = str(payload.get("mode", "")).strip().lower()
    if mode and mode not in ("auto", "local", "remote"):
        raise HTTPException(status_code=400, detail="mode 必须为 auto / local / remote")
    updated = config.model_copy(deep=True)
    if mode:
        updated.deployment.mode = mode
    if "discovery_port" in payload:
        try:
            if isinstance(payload['discovery_port'], bool) or not str(payload['discovery_port']).isdecimal():
                raise ValueError()
            port = int(payload["discovery_port"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="discovery_port 必须为整数")
        if port < 1024 or port > 65535:
            raise HTTPException(status_code=400, detail="discovery_port 必须在 1024-65535 之间")
        updated.deployment.discovery_port = port
    # Other config writers run synchronously on this loop. Keep this short write
    # and the in-memory swap together; only firewall subprocess/COM work is offloaded.
    save_config(updated)
    config.deployment = updated.deployment

    from ..discovery_responder import reload_responder, get_responder
    reload_responder(config)

    from ..firewall import manage_firewall
    firewall = await asyncio.to_thread(manage_firewall, config.model_copy(deep=True), True)

    await run_db(write_audit,
        action="system.deployment_update",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"mode={config.deployment.mode} port={config.deployment.discovery_port} firewall={firewall['status']}",
    )
    return {
        "ok": True,
        "mode": config.deployment.mode,
        "discovery_port": config.deployment.discovery_port,
        "discovery_active": get_responder() is not None,
        "firewall": firewall,
    }


@router.get("/file-transfer")
async def get_file_transfer_settings(_admin: dict = Depends(_require_admin)):
    """读取文件传输大小限制（全局默认，字节，0=不限）。"""
    cfg = get_config()
    ft = getattr(cfg, "file_transfer", None)
    return {
        "ok": True,
        "max_submission_file_bytes": int(getattr(ft, "max_submission_file_bytes", 0) or 0),
        "max_outgoing_file_bytes": int(getattr(ft, "max_outgoing_file_bytes", 0) or 0),
    }


@router.post("/file-transfer")
async def set_file_transfer_settings(
    payload: dict,
    request: Request,
    current_user: dict = Depends(_require_admin),
):
    """更新文件传输大小限制（写入 yaml，实时生效，无需重启）。

    字段均可选，未提供保持不变。值为字节，0 表示不限制。
    """
    config = get_config()
    ft = config.file_transfer
    # 上限保护：单文件不超过 100 GB，避免误填导致内存/磁盘风险
    HARD_CAP = 100 * 1024 * 1024 * 1024

    def _parse_bytes(key: str, current: int) -> int:
        if key not in payload:
            return current
        try:
            v = int(payload[key])
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail=f"{key} 必须为整数（字节）")
        if v < 0:
            raise HTTPException(status_code=400, detail=f"{key} 不能为负")
        if v > HARD_CAP:
            raise HTTPException(status_code=400, detail=f"{key} 超过上限 100GB")
        return v

    ft.max_submission_file_bytes = _parse_bytes("max_submission_file_bytes", ft.max_submission_file_bytes)
    ft.max_outgoing_file_bytes = _parse_bytes("max_outgoing_file_bytes", ft.max_outgoing_file_bytes)
    save_config(config)

    write_audit(
        action="system.file_transfer_update",
        result="success",
        request=request,
        current_user=current_user,
        detail=(
            f"max_submission_file_bytes={ft.max_submission_file_bytes} "
            f"max_outgoing_file_bytes={ft.max_outgoing_file_bytes}"
        ),
    )
    return {
        "ok": True,
        "max_submission_file_bytes": ft.max_submission_file_bytes,
        "max_outgoing_file_bytes": ft.max_outgoing_file_bytes,
    }


# ---------------------------------------------------------------------------
#  设备标签 id 展示策略（全局，WebUI 设备名格式）
# ---------------------------------------------------------------------------

_DEVICE_ID_MODES = ("full", "short", "hidden")


def _device_display_payload() -> dict:
    cfg = get_config()
    dd = getattr(cfg, "device_display", None)
    mode = str(getattr(dd, "id_mode", "full") or "full")
    if mode not in _DEVICE_ID_MODES:
        mode = "full"
    try:
        short_len = int(getattr(dd, "id_short_len", 8) or 8)
    except (TypeError, ValueError):
        short_len = 8
    short_len = max(1, min(16, short_len))
    return {"ok": True, "id_mode": mode, "id_short_len": short_len}


@router.get("/device-display")
async def get_device_display(current_user: dict = Depends(get_current_user)):
    """读取设备标签 id 展示策略。任意已登录用户可读（老师端也要按此格式显示）。"""
    return _device_display_payload()


@router.post("/device-display")
async def set_device_display(
    payload: dict,
    request: Request,
    current_user: dict = Depends(_require_admin),
):
    """更新设备标签 id 展示策略（写入 yaml，前端实时生效，无需重启）。仅管理员。"""
    config = get_config()
    dd = config.device_display

    if "id_mode" in payload:
        mode = str(payload.get("id_mode") or "").strip()
        if mode not in _DEVICE_ID_MODES:
            raise HTTPException(
                status_code=400,
                detail=f"id_mode 必须是 {', '.join(_DEVICE_ID_MODES)} 之一",
            )
        dd.id_mode = mode

    if "id_short_len" in payload:
        try:
            n = int(payload["id_short_len"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="id_short_len 必须为整数")
        if not (1 <= n <= 16):
            raise HTTPException(status_code=400, detail="id_short_len 取值范围 1-16")
        dd.id_short_len = n

    save_config(config)

    write_audit(
        action="system.device_display_update",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"id_mode={dd.id_mode} id_short_len={dd.id_short_len}",
    )
    return _device_display_payload()


@router.get("/p2p-relay-settings")
async def get_p2p_relay_settings(_admin: dict = Depends(_require_admin)):
    """读取 P2P 中继分流开关与配置（部署级，admin-only）。"""
    from ..db import crud
    return {
        "ok": True,
        "enabled": crud.get_p2p_relay_enabled(),
        "config": crud.get_p2p_relay_public_config(),
    }


@router.post("/p2p-relay-settings")
async def set_p2p_relay_settings(
    payload: dict,
    request: Request,
    current_user: dict = Depends(_require_admin),
):
    """更新 P2P 中继分流开关与配置（写 KV，实时生效，无需重启）。

    payload: { enabled?: bool, config?: {min_targets, relay_count, relay_port,
               ready_timeout_sec, description} }
    """
    from ..db import crud

    if "enabled" in payload:
        crud.set_p2p_relay_enabled(bool(payload.get("enabled")))

    cfg_in = payload.get("config")
    if isinstance(cfg_in, dict):
        # 合并到现有配置后保存，未提供的字段保持不变
        merged = crud.get_p2p_relay_config()
        merged.update(cfg_in)
        crud.set_p2p_relay_config(merged)

    enabled = crud.get_p2p_relay_enabled()
    config = crud.get_p2p_relay_config()
    public_config = crud.get_p2p_relay_public_config()
    write_audit(
        action="system.p2p_relay_update",
        result="success",
        request=request,
        current_user=current_user,
        detail=(
            f"enabled={enabled} min_targets={config.get('min_targets')} "
            f"relay_count={config.get('relay_count')} relay_port={config.get('relay_port')}"
        ),
    )
    return {"ok": True, "enabled": enabled, "config": public_config}


@router.post("/p2p-relay-selftest")
async def p2p_relay_selftest(
    payload: dict = Body(default={}),
    _admin: dict = Depends(_require_admin),
):
    """连通性自检：挑两台同网段在线设备，A 起 relay 服务、B 探测 A，验证客户端互连
    是否被防火墙 / NetGuard 反绕过策略拦截。

    payload 可选：{device_a, device_b} 手动指定；否则自动挑同网段两台在线设备。
    """
    from ..db import crud
    from ..websocket import device_hub
    from ..websocket.handlers import send_command_to_device

    def _subnet24(ip: str) -> str:
        try:
            import ipaddress
            addr = ipaddress.ip_address(str(ip or "").strip())
            if addr.version != 4 or not addr.is_private:
                return ""
            return ".".join(str(addr).split(".")[:3])
        except Exception:
            return ""

    cfg = crud.get_p2p_relay_config()
    relay_port = int(cfg.get("relay_port", 8770))

    # 收集在线设备 + lan_ip
    online = []
    for dev in crud.get_all_devices():
        if device_hub.get_connection(dev.id) is None:
            continue
        lan = (getattr(dev, "lan_ip", "") or "").strip() or (getattr(dev, "ip", "") or "").strip()
        online.append({"id": dev.id, "name": dev.name, "lan_ip": lan, "subnet": _subnet24(lan)})

    a_id = str(payload.get("device_a", "") or "").strip()
    b_id = str(payload.get("device_b", "") or "").strip()
    dev_a = dev_b = None
    if a_id and b_id:
        dev_a = next((d for d in online if d["id"] == a_id), None)
        dev_b = next((d for d in online if d["id"] == b_id), None)
    else:
        # 自动：找同网段的一对
        by_subnet: dict[str, list] = {}
        for d in online:
            if d["subnet"]:
                by_subnet.setdefault(d["subnet"], []).append(d)
        pair = next((v for v in by_subnet.values() if len(v) >= 2), None)
        if pair:
            dev_a, dev_b = pair[0], pair[1]

    if not dev_a or not dev_b:
        return {
            "ok": False,
            "error": "需要至少两台同网段在线设备进行自检",
            "online_count": len(online),
        }

    # A 起 relay 服务
    serve = await send_command_to_device(
        dev_a["id"], "p2p_relay", "probe_serve", {"relay_port": relay_port}, timeout=15.0,
    )
    if not serve.get("ok"):
        return {"ok": False, "stage": "probe_serve", "device_a": dev_a, "result": serve}

    host = serve.get("lan_ip") or dev_a["lan_ip"]
    port = int(serve.get("port") or relay_port)

    # B 探测 A
    fetch = await send_command_to_device(
        dev_b["id"], "p2p_relay", "probe_fetch", {"host": host, "port": port}, timeout=15.0,
    )

    # 收尾：让 A 停止探测服务
    try:
        await send_command_to_device(dev_a["id"], "p2p_relay", "stop", {}, timeout=5.0)
    except Exception:
        pass

    reachable = bool(fetch.get("ok"))
    return {
        "ok": reachable,
        "reachable": reachable,
        "device_a": dev_a,
        "device_b": dev_b,
        "host": host,
        "port": port,
        "latency_ms": fetch.get("latency_ms"),
        "error": "" if reachable else (fetch.get("error") or "无法连通，可能被防火墙 / NetGuard 拦截"),
    }


@router.get("/startup-check")
async def get_startup_check(current_user: dict = Depends(get_current_user)):
    report = get_latest_startup_report()
    if report is None:
        report = run_startup_self_check(get_config(), check_port=False)
        set_latest_startup_report(report)
    return report.to_dict()


@router.get("/license")
async def get_license_info(current_user: dict = Depends(get_current_user)):
    """Return Community Edition feature status (no license file required)."""
    state = effective_license_state()
    feats = list(state["effective_features"])
    return {
        "ok": True,
        "edition": "community",
        "licensed": True,
        "licensee": "Community Edition (AGPL-3.0)",
        "license_id": "community",
        "max_clients": 0,
        "expires_at": None,
        "is_expired": False,
        "features": feats,
        "effective_features": feats,
        "is_all_features": True,
        "maintenance_mode": False,
        "can_replace_license": False,
        "license_status": "community",
    }




# ---------------------------------------------------------------------------
#  SSL / HTTPS 证书管理
# ---------------------------------------------------------------------------


def _parse_cert_info(certfile: str) -> tuple[dict, str]:
    """读取 PEM 证书文件并返回 (摘要信息, 错误消息)。"""
    import datetime as _dt
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID

        with open(certfile, "rb") as f:
            cert = x509.load_pem_x509_certificate(f.read())

        def _get_attr(name_obj, oid: x509.ObjectIdentifier) -> str:
            attrs = name_obj.get_attributes_for_oid(oid)
            return attrs[0].value if attrs else ""

        subject_cn = _get_attr(cert.subject, NameOID.COMMON_NAME)

        # 现代证书可能没有 CN，改用 SAN (Subject Alternative Names)
        san_dns: list[str] = []
        try:
            san_ext = cert.extensions.get_extension_for_class(
                x509.SubjectAlternativeName
            )
            san_dns = san_ext.value.get_values_for_type(x509.DNSName)
        except x509.ExtensionNotFound:
            pass

        # 优先用 CN，没有则取第一个 SAN DNS
        display_name = subject_cn or (san_dns[0] if san_dns else "")

        # not_valid_before_utc / not_valid_after_utc 是 cryptography >= 42.0 新增的；
        # 旧版本只有 not_valid_before / not_valid_after（naive datetime，隐含 UTC）
        def _cert_dt(attr_utc: str, attr_naive: str) -> str:
            dt = getattr(cert, attr_utc, None)
            if dt is None:
                dt = getattr(cert, attr_naive)
                dt = dt.replace(tzinfo=_dt.timezone.utc)
            return dt.isoformat()

        return {
            "subject_cn": display_name,
            "san_dns": san_dns,
            "issuer_cn": _get_attr(cert.issuer, NameOID.COMMON_NAME),
            "issuer_org": _get_attr(cert.issuer, NameOID.ORGANIZATION_NAME),
            "not_before": _cert_dt("not_valid_before_utc", "not_valid_before"),
            "not_after": _cert_dt("not_valid_after_utc", "not_valid_after"),
        }, ""
    except Exception as exc:
        msg = str(exc)
        logger.warning("_parse_cert_info failed for %s: %s", certfile, msg)
        return {}, msg


def _get_ssl_status() -> dict:
    """返回当前 SSL 配置状态。"""
    config = get_config()
    certfile = config.server.ssl_certfile
    keyfile = config.server.ssl_keyfile
    enabled = bool(certfile and keyfile)

    result: dict = {"enabled": enabled, "certfile": certfile, "keyfile": keyfile}
    # 本次进程实际是否在提供 TLS（证书不可用时启动会降级为 HTTP 继续服务）。
    try:
        from ..ssl_cert_check import degraded_problem, tls_effective

        result["effective"] = enabled and tls_effective(certfile, keyfile)
        problem = degraded_problem()
        if problem is not None:
            result["degraded"] = True
            result["degraded_reason"] = problem.title
            result["degraded_code"] = problem.code
            result["degraded_hint"] = problem.hint
    except Exception:
        result.setdefault("effective", enabled)
    # 证书热重载是否已启用（本次启动开了 HTTPS 才会注册 SSLContext）；
    # False 时上传/续期证书需重启服务端才能生效。
    try:
        from ..ssl_reload import ssl_hot_reload_active

        result["hot_reload"] = bool(enabled and ssl_hot_reload_active())
    except Exception:
        result["hot_reload"] = False
    if enabled and certfile and os.path.isfile(certfile):
        info, err = _parse_cert_info(certfile)
        if info:
            result["cert_info"] = info
        elif err:
            result["cert_parse_error"] = err

    return result


@router.get("/ssl/status")
async def get_ssl_status(current_user: dict = Depends(require_password_changed)):
    """获取当前 SSL/HTTPS 配置状态。"""
    return _get_ssl_status()


async def _save_upload(upload: UploadFile, dest: Path) -> int:
    """将上传文件安全写入 dest，返回字节数。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".uploading")
    total = 0
    try:
        with open(tmp, "wb") as f:
            while True:
                chunk = await upload.read(1024 * 64)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_CERT_BYTES:
                    raise HTTPException(status_code=413, detail="文件过大（上限 256KB）")
                f.write(chunk)
        os.replace(str(tmp), str(dest))
    except HTTPException:
        tmp.unlink(missing_ok=True)
        raise
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return total


def _validate_cert_key_pair(certfile: str, keyfile: str) -> None:
    """验证证书和私钥是否匹配。

    诊断文案与启动流程共用一份（server/ssl_cert_check.py），因此上传失败时
    返回的是「哪个文件 / 什么原因 / 怎么修」，而不是一句 OpenSSL 的
    `[SSL] PEM lib`。
    """
    from ..ssl_cert_check import diagnose, format_problem

    problem = diagnose(certfile, keyfile)
    if problem is not None:
        raise HTTPException(
            status_code=400,
            detail=format_problem(problem, certfile, keyfile),
        )


@router.post("/ssl/upload")
async def upload_ssl_cert(
    request: Request,
    current_user: dict = Depends(_require_admin),
    certfile: UploadFile = File(..., description="PEM 格式证书文件"),
    keyfile: UploadFile = File(..., description="PEM 格式私钥文件"),
):
    """上传 SSL 证书和私钥，验证后保存并更新配置。需要重启服务生效。"""
    # 保存到数据目录
    ssl_dir = _ssl_dir()
    ssl_dir.mkdir(parents=True, exist_ok=True)
    cert_path = ssl_dir / "server.crt"
    key_path = ssl_dir / "server.key"

    await _save_upload(certfile, cert_path)
    try:
        await _save_upload(keyfile, key_path)
    except Exception:
        cert_path.unlink(missing_ok=True)
        raise

    # 验证证书和私钥是否匹配
    try:
        _validate_cert_key_pair(str(cert_path), str(key_path))
    except Exception:
        cert_path.unlink(missing_ok=True)
        key_path.unlink(missing_ok=True)
        raise

    # 更新配置
    config = get_config()
    config.server.ssl_certfile = str(cert_path)
    config.server.ssl_keyfile = str(key_path)
    save_config(config)

    write_audit(
        action="system.ssl_upload",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"cert={cert_path}",
    )

    return {
        "ok": True,
        "message": "证书已上传并验证通过，重启服务后生效。",
        "status": _get_ssl_status(),
    }


@router.post("/ssl/disable")
async def disable_ssl(
    request: Request,
    current_user: dict = Depends(_require_admin),
):
    """禁用 HTTPS，清除 SSL 配置。需要重启服务生效。"""
    config = get_config()
    config.server.ssl_certfile = ""
    config.server.ssl_keyfile = ""
    save_config(config)

    # 可选：删除证书文件
    ssl_dir = _ssl_dir()
    for name in ("server.crt", "server.key"):
        p = ssl_dir / name
        p.unlink(missing_ok=True)

    write_audit(
        action="system.ssl_disable",
        result="success",
        request=request,
        current_user=current_user,
    )

    return {"ok": True, "message": "HTTPS 已禁用，重启服务后生效。"}


def _save_pem_text(pem_text: str, dest: Path) -> int:
    """将 PEM 文本安全写入 dest，返回字节数。"""
    data = pem_text.strip().encode("utf-8")
    if len(data) > MAX_CERT_BYTES:
        raise HTTPException(status_code=413, detail="文件过大（上限 256KB）")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".uploading")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(str(tmp), str(dest))
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return len(data)


@router.post("/ssl/save-text")
async def save_ssl_text(
    request: Request,
    current_user: dict = Depends(_require_admin),
    cert_text: str = Body(..., description="PEM 格式证书文本"),
    key_text: str = Body(..., description="PEM 格式私钥文本"),
):
    """以文本形式保存 SSL 证书和私钥，验证后更新配置。需要重启服务生效。"""
    ssl_dir = _ssl_dir()
    ssl_dir.mkdir(parents=True, exist_ok=True)
    cert_path = ssl_dir / "server.crt"
    key_path = ssl_dir / "server.key"

    _save_pem_text(cert_text, cert_path)
    try:
        _save_pem_text(key_text, key_path)
    except Exception:
        cert_path.unlink(missing_ok=True)
        raise

    try:
        _validate_cert_key_pair(str(cert_path), str(key_path))
    except Exception:
        cert_path.unlink(missing_ok=True)
        key_path.unlink(missing_ok=True)
        raise

    config = get_config()
    config.server.ssl_certfile = str(cert_path)
    config.server.ssl_keyfile = str(key_path)
    save_config(config)

    write_audit(
        action="system.ssl_upload",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"cert={cert_path} (text)",
    )

    return {
        "ok": True,
        "message": "证书已保存并验证通过，重启服务后生效。",
        "status": _get_ssl_status(),
    }


def _renew_cert_common(cert_path: Path, existing_key: str, config, request, current_user):
    """续签证书的公共验证与保存逻辑。"""
    try:
        _validate_cert_key_pair(str(cert_path), str(existing_key))
    except Exception:
        cert_path.unlink(missing_ok=True)
        raise

    config.server.ssl_certfile = str(cert_path)
    save_config(config)

    write_audit(
        action="system.ssl_upload",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"cert={cert_path} (renew)",
    )

    return {
        "ok": True,
        "message": "证书已续签并验证通过，重启服务后生效。",
        "status": _get_ssl_status(),
    }


def _check_existing_key():
    """检查是否存在已配置的私钥。"""
    config = get_config()
    existing_key = config.server.ssl_keyfile
    if not existing_key or not os.path.isfile(existing_key):
        raise HTTPException(
            status_code=400,
            detail="当前没有已配置的私钥文件，无法仅续签证书。请使用完整上传。",
        )
    return config, existing_key


@router.post("/ssl/renew-cert")
async def renew_ssl_cert_upload(
    request: Request,
    current_user: dict = Depends(_require_admin),
    certfile: UploadFile = File(..., description="PEM 格式证书文件"),
):
    """续签证书（文件上传）：仅更新证书文件，复用已有的私钥。"""
    config, existing_key = _check_existing_key()
    ssl_dir = _ssl_dir()
    cert_path = ssl_dir / "server.crt"
    await _save_upload(certfile, cert_path)
    return _renew_cert_common(cert_path, existing_key, config, request, current_user)


@router.post("/ssl/renew-cert-text")
async def renew_ssl_cert_text(
    request: Request,
    current_user: dict = Depends(_require_admin),
    cert_text: str = Body(..., embed=True, description="PEM 格式证书文本"),
):
    """续签证书（文本粘贴）：仅更新证书文件，复用已有的私钥。"""
    config, existing_key = _check_existing_key()
    ssl_dir = _ssl_dir()
    cert_path = ssl_dir / "server.crt"
    _save_pem_text(cert_text, cert_path)
    return _renew_cert_common(cert_path, existing_key, config, request, current_user)


@router.get("/ssl/cert-text")
async def get_ssl_cert_text(current_user: dict = Depends(_require_admin)):
    """读取当前 SSL 证书和私钥的 PEM 文本内容。"""
    config = get_config()
    cert_text = ""
    key_text = ""
    if config.server.ssl_certfile and os.path.isfile(config.server.ssl_certfile):
        with open(config.server.ssl_certfile, "r", encoding="utf-8") as f:
            cert_text = f.read()
    if config.server.ssl_keyfile and os.path.isfile(config.server.ssl_keyfile):
        with open(config.server.ssl_keyfile, "r", encoding="utf-8") as f:
            key_text = f.read()
    return {"cert_text": cert_text, "key_text": key_text}


# ---------------------------------------------------------------------------
#  重启服务器 (admin-only)
#
#  POST /restart            触发重启;返回当前 instance_id,前端用它识别"换了进程"
#  GET  /restart-status     轻量探活,返回 instance_id + started_at,前端轮询直到变化
#  GET  /restart-info       返回探测到的 supervisor + 配置 override (UI 显示用)
# ---------------------------------------------------------------------------


@router.get("/restart-info")
async def get_restart_info(_admin: dict = Depends(_require_admin)):
    """返回当前进程托管方式 (供 WebUI 重启按钮提示)。"""
    cfg = get_config()
    kind, hint, overridden = resolve_supervisor(cfg.server.supervised_by)
    return {
        "supervised_by_config": cfg.server.supervised_by,
        "supervised_by_effective": kind,
        "overridden": overridden,
        "hint": hint,
        "self_restart": not will_supervisor_relaunch(kind),
    }


@router.get("/restart-status")
async def get_restart_status(request: Request):
    """返回当前进程的 instance_id 和启动时间。

    **不要求登录** — 重启过程中前端可能尚未拿到新 token,需要无门探活。
    暴露的只有 instance_id (随机) 和 started_at (秒级时间戳),没有敏感信息。
    """
    instance_id = getattr(request.app.state, "instance_id", "")
    started_at = getattr(request.app.state, "started_at", 0.0)
    return {
        "ok": True,
        "instance_id": instance_id,
        "started_at": started_at,
        "now": time.time(),
    }


@router.post("/restart")
async def restart_server(request: Request, current_user: dict = Depends(_require_admin)):
    """重启服务器进程。

    返回 202 + 当前 instance_id,前端轮询 /restart-status 直到 instance_id 变化。
    """
    if getattr(request.app.state, "restart_in_progress", False):
        raise HTTPException(status_code=409, detail="重启已在进行中,请稍候")

    cfg = get_config()
    kind, hint, _overridden = resolve_supervisor(cfg.server.supervised_by)

    request.app.state.restart_in_progress = True

    write_audit(
        action="system.restart",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"supervisor={kind} ({hint})",
    )
    logger.info(
        "restart requested by user=%s, supervisor=%s",
        current_user.get("sub"), kind,
    )

    # 后台任务执行,让 HTTP 立即返回
    asyncio.create_task(perform_restart(request.app, cfg.server.supervised_by))

    self_restart = not will_supervisor_relaunch(kind)
    return {
        "ok": True,
        "instance_id": getattr(request.app.state, "instance_id", ""),
        "supervisor": kind,
        "self_restart": self_restart,
        "eta_sec": 15 if self_restart else 8,
        "hint": hint,
    }


# ── 配置编辑器：通用字段校验助手 ──

def _cfg_int(payload: dict, key: str, current: int, lo: int, hi: int) -> int:
    if key not in payload:
        return current
    try:
        v = int(payload[key])
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{key} 必须为整数")
    if not (lo <= v <= hi):
        raise HTTPException(status_code=400, detail=f"{key} 必须在 {lo}-{hi} 之间")
    return v


def _cfg_float(payload: dict, key: str, current: float, lo: float, hi: float) -> float:
    if key not in payload:
        return current
    try:
        v = float(payload[key])
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{key} 必须为数字")
    if not (lo <= v <= hi):
        raise HTTPException(status_code=400, detail=f"{key} 必须在 {lo}-{hi} 之间")
    return v


def _cfg_bool(payload: dict, key: str, current: bool) -> bool:
    if key not in payload:
        return current
    return bool(payload[key])


def _cfg_str(payload: dict, key: str, current: str) -> str:
    if key not in payload:
        return current
    return str(payload[key] or "").strip()


def _cfg_str_list(payload: dict, key: str, current: list) -> list:
    if key not in payload:
        return current
    val = payload[key]
    if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
        raise HTTPException(status_code=400, detail=f"{key} 必须为字符串数组")
    return [str(x).strip() for x in val if str(x).strip()]


# ── 配置编辑器：常规段（实时生效）──

@router.get("/announce")
async def get_announce_settings(_admin: dict = Depends(_require_admin)):
    a = get_config().announce
    return {"ok": True, "title_max_length": a.title_max_length,
            "message_max_length": a.message_max_length}


@router.post("/announce")
async def set_announce_settings(payload: dict, request: Request,
                                current_user: dict = Depends(_require_admin)):
    config = get_config()
    a = config.announce
    a.title_max_length = _cfg_int(payload, "title_max_length", a.title_max_length, 1, 10000)
    a.message_max_length = _cfg_int(payload, "message_max_length", a.message_max_length, 1, 100000)
    save_config(config)
    write_audit(action="system.announce_update", result="success", request=request,
                current_user=current_user,
                detail=f"title={a.title_max_length} msg={a.message_max_length}")
    return {"ok": True, "title_max_length": a.title_max_length,
            "message_max_length": a.message_max_length}


@router.get("/screenwatch")
async def get_screenwatch_settings(_admin: dict = Depends(_require_admin)):
    s = get_config().screenwatch
    return {"ok": True, **{k: getattr(s, k) for k in (
        "default_width", "default_height", "default_quality", "default_fps",
        "max_width", "max_height", "max_quality", "max_fps",
        "highres_max_width", "highres_max_height", "highres_max_quality",
        "command_timeout_sec", "max_image_base64_length", "max_cached_devices")}}


@router.post("/screenwatch")
async def set_screenwatch_settings(payload: dict, request: Request,
                                   current_user: dict = Depends(_require_admin)):
    config = get_config()
    s = config.screenwatch
    s.default_width = _cfg_int(payload, "default_width", s.default_width, 16, 7680)
    s.default_height = _cfg_int(payload, "default_height", s.default_height, 16, 4320)
    s.default_quality = _cfg_int(payload, "default_quality", s.default_quality, 1, 100)
    s.default_fps = _cfg_float(payload, "default_fps", s.default_fps, 0.1, 60.0)
    s.max_width = _cfg_int(payload, "max_width", s.max_width, 16, 7680)
    s.max_height = _cfg_int(payload, "max_height", s.max_height, 16, 4320)
    s.max_quality = _cfg_int(payload, "max_quality", s.max_quality, 1, 100)
    s.max_fps = _cfg_float(payload, "max_fps", s.max_fps, 0.1, 60.0)
    s.highres_max_width = _cfg_int(payload, "highres_max_width", s.highres_max_width, 16, 7680)
    s.highres_max_height = _cfg_int(payload, "highres_max_height", s.highres_max_height, 16, 4320)
    s.highres_max_quality = _cfg_int(payload, "highres_max_quality", s.highres_max_quality, 1, 100)
    s.command_timeout_sec = _cfg_float(payload, "command_timeout_sec", s.command_timeout_sec, 0.5, 120.0)
    s.max_image_base64_length = _cfg_int(payload, "max_image_base64_length", s.max_image_base64_length, 1000, 20_000_000)
    s.max_cached_devices = _cfg_int(payload, "max_cached_devices", s.max_cached_devices, 1, 100000)
    save_config(config)
    write_audit(action="system.screenwatch_update", result="success", request=request,
                current_user=current_user, detail="screenwatch settings updated")
    return await get_screenwatch_settings()


@router.get("/remote-desktop")
async def get_remote_desktop_settings(_admin: dict = Depends(_require_admin)):
    rd = get_config().remote_desktop
    return {"ok": True, "ice_servers": list(getattr(rd, "ice_servers", []) or [])}


@router.post("/remote-desktop")
async def set_remote_desktop_settings(payload: dict, request: Request,
                                      current_user: dict = Depends(_require_admin)):
    config = get_config()
    rd = config.remote_desktop
    if "ice_servers" in payload:
        servers = payload["ice_servers"]
        if not isinstance(servers, list) or not all(isinstance(x, dict) and x.get("urls") for x in servers):
            raise HTTPException(status_code=400, detail="ice_servers 必须为 [{urls, username?, credential?}] 数组")
        cleaned = []
        for x in servers:
            raw_urls = x.get("urls")
            if isinstance(raw_urls, str):
                urls = raw_urls.strip()
                if not urls:
                    raise HTTPException(status_code=400, detail="ice_servers 中存在空的 urls")
            elif isinstance(raw_urls, list):
                urls = [str(u).strip() for u in raw_urls if str(u).strip()]
                if not urls:
                    raise HTTPException(status_code=400, detail="ice_servers 中存在空的 urls")
            else:
                raise HTTPException(status_code=400, detail="ice_servers.urls 必须为字符串或字符串数组")
            entry = {"urls": urls}
            u = str(x.get("username") or "").strip()
            c = str(x.get("credential") or "").strip()
            if u:
                entry["username"] = u
            if c:
                entry["credential"] = c
            cleaned.append(entry)
        rd.ice_servers = cleaned
    save_config(config)
    write_audit(action="system.remote_desktop_update", result="success", request=request,
                current_user=current_user, detail=f"ice_servers count={len(rd.ice_servers)}")
    return {"ok": True, "ice_servers": list(rd.ice_servers or [])}


_turn_setup_async_lock = asyncio.Lock()


def _request_host_hint(request: Request) -> str:
    raw = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    return raw.split(",", 1)[0].strip()


@router.get("/remote-desktop/turn/detect")
async def detect_remote_desktop_turn(request: Request, _admin: dict = Depends(_require_admin)):
    """探测服务器操作系统、原生/Docker 权限、已有 TURN 状态并推荐部署模式。"""
    from ..turn_setup import build_manual_guide, detect_turn_environment

    existing = list(getattr(get_config().remote_desktop, "ice_servers", []) or [])
    host_hint = _request_host_hint(request)
    env = await asyncio.to_thread(detect_turn_environment, host_hint, existing)
    guide = build_manual_guide(env)
    return {"ok": True, "env": env, "manual_guide": guide}


@router.post("/remote-desktop/turn/setup")
async def setup_remote_desktop_turn(
    payload: dict,
    request: Request,
    current_user: dict = Depends(_require_admin),
):
    """一键自动部署并测试 TURN（原生 systemd coturn 或 Docker --network=host），无权限时返回针对性手动指引。"""
    from ..turn_setup import run_turn_setup

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须为 JSON 对象")

    if _turn_setup_async_lock.locked():
        return {
            "ok": False,
            "status": "busy",
            "message": "另一个 TURN 自动配置任务正在执行，请稍后再试",
            "steps": [],
            "saved_to_config": False,
        }

    host_hint = _request_host_hint(request)
    async with _turn_setup_async_lock:
        result = await asyncio.to_thread(run_turn_setup, payload, host_hint)

    if result.get("status") == "invalid_params":
        raise HTTPException(status_code=400, detail=result.get("message", "参数无效"))

    saved_to_config = False
    if result.get("ok") and result.get("apply_to_config") and result.get("ice_servers"):
        config = get_config()
        config.remote_desktop.ice_servers = list(result["ice_servers"])
        save_config(config)
        saved_to_config = True

    await run_db(
        write_audit,
        action="system.remote_desktop_turn_setup",
        result=str(result.get("status") or ("success" if result.get("ok") else "failed")),
        request=request,
        current_user=current_user,
        detail=f"mode={result.get('mode', '')} saved={saved_to_config}",
    )
    result["saved_to_config"] = saved_to_config
    return result


@router.post("/remote-desktop/turn/test")
async def test_remote_desktop_turn(
    payload: dict = Body(default={}),
    _admin: dict = Depends(_require_admin),
):
    """对指定的或当前配置的 STUN/TURN 服务器执行真实 UDP STUN Binding / TURN Allocate 连通性与鉴权检测。"""
    from ..turn_setup import test_ice_servers_list

    body = payload if isinstance(payload, dict) else {}
    if "ice_servers" in body:
        servers = body["ice_servers"]
        if not isinstance(servers, list):
            raise HTTPException(status_code=400, detail="ice_servers 必须为数组")
    else:
        servers = list(getattr(get_config().remote_desktop, "ice_servers", []) or [])
    if len(servers) > 16:
        raise HTTPException(status_code=400, detail="单次最多测试 16 条 ICE 服务器")
    try:
        return await asyncio.to_thread(test_ice_servers_list, servers)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── 配置编辑器：认证策略段（实时生效；不含密钥/身份）──

_KNOWN_ROLES = ("admin",)


@router.get("/auth-policy")
async def get_auth_policy_settings(_admin: dict = Depends(_require_admin)):
    a = get_config().auth
    return {
        "ok": True,
        "token_expire_hours": a.token_expire_hours,
        "min_password_length": a.min_password_length,
        "force_password_change_on_default": a.force_password_change_on_default,
        "mfa": {k: getattr(a.mfa, k) for k in (
            "enabled", "totp_enabled", "totp_required_for_role",
            "backup_code_count", "totp_window", "mfa_token_ttl_sec")},
        "webauthn": {k: getattr(a.webauthn, k) for k in (
            "enabled", "rp_id", "rp_name", "allowed_origins",
            "require_user_verification", "challenge_ttl_sec")},
        "lockout": {k: getattr(a.lockout, k) for k in (
            "enabled", "user_max_failures", "user_window_minutes", "user_lockout_minutes",
            "ip_max_failures", "ip_window_minutes", "ip_block_minutes", "retention_days")},
        "session": {k: getattr(a.session, k) for k in (
            "jti_enabled", "trusted_device_days", "max_sessions_per_user")},
    }


@router.post("/auth-policy")
async def set_auth_policy_settings(payload: dict, request: Request,
                                   current_user: dict = Depends(_require_admin)):
    config = get_config()
    a = config.auth
    a.token_expire_hours = _cfg_int(payload, "token_expire_hours", a.token_expire_hours, 1, 8760)
    a.min_password_length = _cfg_int(payload, "min_password_length", a.min_password_length, 4, 128)
    a.force_password_change_on_default = _cfg_bool(payload, "force_password_change_on_default", a.force_password_change_on_default)

    mfa = dict(payload.get("mfa") or {})
    a.mfa.enabled = _cfg_bool(mfa, "enabled", a.mfa.enabled)
    a.mfa.totp_enabled = _cfg_bool(mfa, "totp_enabled", a.mfa.totp_enabled)
    if "totp_required_for_role" in mfa:
        roles = _cfg_str_list(mfa, "totp_required_for_role", a.mfa.totp_required_for_role)
        bad = [r for r in roles if r not in _KNOWN_ROLES]
        if bad:
            raise HTTPException(status_code=400, detail=f"totp_required_for_role 含未知角色: {bad}")
        a.mfa.totp_required_for_role = roles
    a.mfa.backup_code_count = _cfg_int(mfa, "backup_code_count", a.mfa.backup_code_count, 1, 50)
    a.mfa.totp_window = _cfg_int(mfa, "totp_window", a.mfa.totp_window, 0, 10)
    a.mfa.mfa_token_ttl_sec = _cfg_int(mfa, "mfa_token_ttl_sec", a.mfa.mfa_token_ttl_sec, 30, 3600)

    wa = dict(payload.get("webauthn") or {})
    a.webauthn.enabled = _cfg_bool(wa, "enabled", a.webauthn.enabled)
    a.webauthn.rp_id = _cfg_str(wa, "rp_id", a.webauthn.rp_id) or a.webauthn.rp_id
    a.webauthn.rp_name = _cfg_str(wa, "rp_name", a.webauthn.rp_name) or a.webauthn.rp_name
    a.webauthn.allowed_origins = _cfg_str_list(wa, "allowed_origins", a.webauthn.allowed_origins)
    a.webauthn.require_user_verification = _cfg_bool(wa, "require_user_verification", a.webauthn.require_user_verification)
    a.webauthn.challenge_ttl_sec = _cfg_int(wa, "challenge_ttl_sec", a.webauthn.challenge_ttl_sec, 30, 3600)

    lo = dict(payload.get("lockout") or {})
    a.lockout.enabled = _cfg_bool(lo, "enabled", a.lockout.enabled)
    a.lockout.user_max_failures = _cfg_int(lo, "user_max_failures", a.lockout.user_max_failures, 1, 1000)
    a.lockout.user_window_minutes = _cfg_int(lo, "user_window_minutes", a.lockout.user_window_minutes, 1, 10080)
    a.lockout.user_lockout_minutes = _cfg_int(lo, "user_lockout_minutes", a.lockout.user_lockout_minutes, 1, 10080)
    a.lockout.ip_max_failures = _cfg_int(lo, "ip_max_failures", a.lockout.ip_max_failures, 1, 100000)
    a.lockout.ip_window_minutes = _cfg_int(lo, "ip_window_minutes", a.lockout.ip_window_minutes, 1, 10080)
    a.lockout.ip_block_minutes = _cfg_int(lo, "ip_block_minutes", a.lockout.ip_block_minutes, 1, 10080)
    a.lockout.retention_days = _cfg_int(lo, "retention_days", a.lockout.retention_days, 0, 3650)

    se = dict(payload.get("session") or {})
    a.session.jti_enabled = _cfg_bool(se, "jti_enabled", a.session.jti_enabled)
    a.session.trusted_device_days = _cfg_int(se, "trusted_device_days", a.session.trusted_device_days, 1, 3650)
    a.session.max_sessions_per_user = _cfg_int(se, "max_sessions_per_user", a.session.max_sessions_per_user, 0, 10000)

    save_config(config)
    write_audit(action="system.auth_policy_update", result="success", request=request,
                current_user=current_user, detail="auth policy updated")
    return await get_auth_policy_settings()


# ── 配置编辑器：基础设施段（需重启生效；端点只 save）──

_SUPERVISORS = ("auto", "none", "systemd", "nssm", "supervisord", "pm2", "docker")


@router.get("/server-infra")
async def get_server_infra_settings(_admin: dict = Depends(_require_admin)):
    cfg = get_config()
    return {
        "ok": True,
        "host": cfg.server.host,
        "port": cfg.server.port,
        "cors_allowed_origins": list(cfg.server.cors_allowed_origins or []),
        "supervised_by": cfg.server.supervised_by,
        "startup": {k: getattr(cfg.startup, k) for k in (
            "strict", "check_port_conflict", "check_data_dir_writable")},
    }


@router.post("/server-infra")
async def set_server_infra_settings(payload: dict, request: Request,
                                    current_user: dict = Depends(_require_admin)):
    config = get_config()
    config.server.host = _cfg_str(payload, "host", config.server.host) or config.server.host
    config.server.port = _cfg_int(payload, "port", config.server.port, 1, 65535)
    config.server.cors_allowed_origins = _cfg_str_list(
        payload, "cors_allowed_origins", config.server.cors_allowed_origins)
    if "supervised_by" in payload:
        sv = str(payload["supervised_by"] or "").strip().lower()
        if sv not in _SUPERVISORS:
            raise HTTPException(status_code=400, detail=f"supervised_by 必须是 {list(_SUPERVISORS)} 之一")
        config.server.supervised_by = sv
    st = dict(payload.get("startup") or {})
    config.startup.strict = _cfg_bool(st, "strict", config.startup.strict)
    config.startup.check_port_conflict = _cfg_bool(st, "check_port_conflict", config.startup.check_port_conflict)
    config.startup.check_data_dir_writable = _cfg_bool(st, "check_data_dir_writable", config.startup.check_data_dir_writable)
    save_config(config)
    write_audit(action="system.server_infra_update", result="success", request=request,
                current_user=current_user,
                detail=f"host={config.server.host} port={config.server.port} supervised_by={config.server.supervised_by}")
    data = await get_server_infra_settings()
    data["restart_required"] = True
    return data


# ── 配置编辑器：密钥轮换（重防护）──

@router.get("/secrets-status")
async def get_secrets_status(_admin: dict = Depends(_require_admin)):
    cfg = get_config()
    return {
        "ok": True,
        "jwt_secret_set": bool((cfg.auth.jwt_secret or "").strip()),
        "secret_key_set": bool((cfg.server.secret_key or "").strip()),
    }


@router.post("/rotate-jwt-secret")
async def rotate_jwt_secret(request: Request, current_user: dict = Depends(_require_admin)):
    """轮换 jwt_secret。旧 JWT 立即验签失败失效；已绑 TOTP 全部作废需重绑。不回显新值。"""
    import secrets as _secrets
    config = get_config()
    config.auth.jwt_secret = _secrets.token_hex(32)
    save_config(config)
    write_audit(action="system.rotate_jwt_secret", result="success", request=request,
                current_user=current_user, detail="jwt_secret rotated")
    return {"ok": True}


@router.post("/rotate-secret-key")
async def rotate_secret_key(payload: dict, request: Request,
                            current_user: dict = Depends(_require_admin)):
    """轮换学生端连接密钥。全班学生端将掉线，需逐台把新密钥填回 client_config.yaml。
    需 confirm=="ROTATE"。成功一次性返回明文新值。"""
    if str(payload.get("confirm", "")) != "ROTATE":
        raise HTTPException(status_code=400, detail="需输入确认短语 ROTATE 才能轮换连接密钥")
    import secrets as _secrets
    config = get_config()
    new_key = _secrets.token_hex(16)
    config.server.secret_key = new_key
    save_config(config)
    write_audit(action="system.rotate_secret_key", result="success", request=request,
                current_user=current_user, detail="server secret_key rotated (fleet reconnect required)")
    return {"ok": True, "new_secret_key": new_key}

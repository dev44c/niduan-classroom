"""HTTPS 证书热重载（续期后免重启生效）。

问题背景
--------
uvicorn 启动时通过 ssl_certfile/ssl_keyfile 把证书链和私钥读进内存里的
SSLContext，之后只认内存里这一份，磁盘上的证书文件再怎么换都不理会。
当证书由外部任务自动续期（典型：IP 短效证书每 5 天一换）时：

    续期任务写好新证书 → 服务端仍在用"启动那一刻"加载的旧证书
    → 旧证书到期 → 浏览器报"不安全/证书已过期"
    → 重启服务端（重新读文件）→ 恢复正常

这正是"隔三岔五 HTTPS 提示不安全、重启就好"的根因：服务端只要连续
运行超过一张证书的寿命，就必然复现，与续期任务本身是否成功无关。

方案
----
run_server() 在 HTTPS 模式下不再走 uvicorn.run() 的内部装配，而是自己
构造 uvicorn.Config 并提前 config.load()，拿到 uvicorn 实际使用的
SSLContext 引用注册到本模块；FastAPI lifespan 启动低频后台任务
ssl_reload_watcher：

- 每几分钟对比磁盘证书+私钥的内容指纹（sha256）与已加载指纹；
- 指纹变化时，先用一次性 SSLContext 校验"新文件完整且证书私钥配对"
  （防止续期工具写到一半的半成品被装进运行中的服务），校验不过就
  下一轮自动重试；
- 校验通过后对运行中的 SSLContext 重新 load_cert_chain()——已建立的
  连接不受影响，之后新建的 TLS 连接（浏览器 https / 学生端 wss）立即
  使用新证书。

OpenSSL 在每次握手建立连接时才从 SSLContext 复制证书配置
（SSL_new → ssl_cert_dup），所以 load_cert_chain 之后再接入的连接天然
用新证书。重载动作在事件循环线程上执行（读两个 KB 级文件 + 解析，
毫秒级、每几分钟一次），与 TLS 握手天然串行，不存在线程竞争。

顺带的好处：管理界面"上传证书/续期证书"（写 {data_dir}/ssl/ 下同名
文件并更新配置路径）同样会被本 watcher 捕获，HTTPS 模式下换证书不再
需要重启服务端（仅在"启动时就没开 HTTPS"的场景下仍需重启绑定端口）。

到期预警：临近过期（48h）或已过期且磁盘文件无更新时，在日志醒目告警，
方便在浏览器报错之前发现问题。
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import hashlib
import logging
import ssl
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# 检查间隔：证书续期周期以"天"计，5 分钟粒度足够（续期写盘后最多 5 分钟生效）。
DEFAULT_CHECK_INTERVAL = 300.0
# 距到期不足该秒数时开始告警。
_EXPIRE_WARN_AHEAD = 48 * 3600

# ===== 运行态（单进程；run_server 启动前注册，watcher 读写） =====
_live_ctx: Optional[ssl.SSLContext] = None
_loaded_fingerprint: str = ""
_loaded_not_after: Optional[_dt.datetime] = None
# 到期告警阶段：0=未告警 1=已告警"临近过期" 2=已告警"已过期"（成功重载后归零）
_expiry_alert_stage: int = 0


def register_live_ssl_context(ctx: ssl.SSLContext, certfile: str, keyfile: str) -> None:
    """登记 uvicorn 实际使用的 SSLContext（run_server 在启动 uvicorn 前调用）。"""
    global _live_ctx, _loaded_fingerprint, _loaded_not_after, _expiry_alert_stage
    _live_ctx = ctx
    _loaded_fingerprint = ""
    _loaded_not_after = None
    _expiry_alert_stage = 0
    snap = _files_snapshot(certfile, keyfile)
    if snap is not None:
        _loaded_fingerprint = snap[0]
        _loaded_not_after = _parse_not_after(snap[1])


def ssl_hot_reload_active() -> bool:
    """是否已注册可热重载的 SSLContext（即本次启动启用了 HTTPS）。"""
    return _live_ctx is not None


def reset_for_tests() -> None:
    """单测隔离用：清空运行态。"""
    global _live_ctx, _loaded_fingerprint, _loaded_not_after, _expiry_alert_stage
    _live_ctx = None
    _loaded_fingerprint = ""
    _loaded_not_after = None
    _expiry_alert_stage = 0


def _configured_paths() -> tuple[str, str]:
    """当前配置指向的证书/私钥路径（管理界面上传证书会更新它）。"""
    from .config import get_config

    cfg = get_config()
    return (
        (cfg.server.ssl_certfile or "").strip(),
        (cfg.server.ssl_keyfile or "").strip(),
    )


def _files_snapshot(certfile: str, keyfile: str) -> Optional[tuple[str, bytes]]:
    """读取证书+私钥文件并计算内容指纹。

    返回 (指纹, 证书 PEM 字节)；任一文件读不到（续期工具写一半、权限
    切换等瞬态状态）返回 None，由调用方下一轮再试。
    """
    try:
        cert_bytes = Path(certfile).read_bytes()
        key_bytes = Path(keyfile).read_bytes()
    except OSError as exc:
        logger.warning(
            "读取证书/私钥文件失败，本轮跳过热重载检查: %s (cert=%s key=%s)",
            exc, certfile, keyfile,
        )
        return None
    fingerprint = hashlib.sha256(cert_bytes + b"\x00" + key_bytes).hexdigest()
    return fingerprint, cert_bytes


def _validate_pair(certfile: str, keyfile: str) -> Optional[str]:
    """用一次性 SSLContext 校验磁盘上的证书/私钥是否完整且配对。

    返回 None 表示校验通过；否则返回错误描述。
    """
    try:
        probe = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        probe.load_cert_chain(certfile, keyfile)
        return None
    except (ssl.SSLError, OSError, ValueError) as exc:
        return f"{type(exc).__name__}: {exc}"


def _parse_not_after(cert_pem: bytes) -> Optional[_dt.datetime]:
    """从证书 PEM 解析到期时间（UTC，带时区）。解析失败返回 None。"""
    try:
        from cryptography import x509

        cert = x509.load_pem_x509_certificate(cert_pem)
        not_after = getattr(cert, "not_valid_after_utc", None)
        if not_after is None:
            naive = getattr(cert, "not_valid_after", None)
            if naive is not None:
                not_after = naive.replace(tzinfo=_dt.timezone.utc)
        return not_after
    except Exception:
        return None


def _parse_subject(cert_pem: bytes) -> str:
    try:
        from cryptography import x509

        return x509.load_pem_x509_certificate(cert_pem).subject.rfc4514_string()
    except Exception:
        return "?"


def _fmt_utc(dt_obj: Optional[_dt.datetime]) -> str:
    if dt_obj is None:
        return "未知"
    return dt_obj.astimezone(_dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _check_expiry_alert() -> None:
    """磁盘证书无变化时，评估当前服务证书的到期状态并告警（每阶段只报一次）。"""
    global _expiry_alert_stage
    if _loaded_not_after is None:
        return
    remaining = (_loaded_not_after - _dt.datetime.now(_dt.timezone.utc)).total_seconds()
    if remaining <= 0 and _expiry_alert_stage < 2:
        _expiry_alert_stage = 2
        logger.error(
            "当前 HTTPS 证书已过期（%s），且磁盘文件没有更新——浏览器访问将持续提示不安全。"
            "请立即检查证书自动续期任务是否仍在正常运行。",
            _fmt_utc(_loaded_not_after),
        )
    elif 0 < remaining <= _EXPIRE_WARN_AHEAD and _expiry_alert_stage < 1:
        _expiry_alert_stage = 1
        logger.warning(
            "当前 HTTPS 证书将于 %.1f 小时后过期（%s）。若续期任务已写入新证书，"
            "热重载会在几分钟内自动生效；否则请检查续期任务。",
            remaining / 3600, _fmt_utc(_loaded_not_after),
        )


def reload_if_changed(certfile: str, keyfile: str) -> bool:
    """对比磁盘证书与已加载证书，不一致且校验通过时热重载。

    在事件循环线程上执行（读两个 KB 级文件 + 解析为毫秒级）。返回 True
    表示发生了重载。供 ssl_reload_watcher 周期调用，也可单测直接调用。
    """
    global _loaded_fingerprint, _loaded_not_after, _expiry_alert_stage
    if _live_ctx is None:
        return False
    snap = _files_snapshot(certfile, keyfile)
    if snap is None:
        return False
    fingerprint, cert_pem = snap
    if fingerprint == _loaded_fingerprint:
        _check_expiry_alert()
        return False

    err = _validate_pair(certfile, keyfile)
    if err is not None:
        logger.warning(
            "磁盘上的证书/私钥暂不可用（%s）——可能续期任务正在写入或证书与私钥不成对，"
            "本轮跳过热重载、下一轮自动重试 (cert=%s)", err, certfile,
        )
        return False

    try:
        # 关键一步：对 uvicorn 正在使用的同一个 SSLContext 重新装载证书链。
        # 已建立的连接不受影响；之后新建的 TLS 连接（含 wss）立即使用新证书。
        _live_ctx.load_cert_chain(certfile, keyfile)
    except Exception:
        logger.exception("热重载证书失败，继续使用旧证书服务 (cert=%s)", certfile)
        return False

    # 注意：指纹以"校验通过时读到的那份内容"为准。若装载期间文件又被改动，
    # 下一轮会检测到指纹不一致而再重载一次，天然自愈。
    _loaded_fingerprint = fingerprint
    _loaded_not_after = _parse_not_after(cert_pem)
    _expiry_alert_stage = 0
    logger.info(
        "HTTPS 证书已热重载，新连接即刻生效（无需重启）: subject=%s 有效期至 %s (cert=%s)",
        _parse_subject(cert_pem), _fmt_utc(_loaded_not_after), certfile,
    )
    if _loaded_not_after is not None:
        remaining = (_loaded_not_after - _dt.datetime.now(_dt.timezone.utc)).total_seconds()
        if remaining <= 0:
            logger.error("刚热重载的证书已经过期，请立即检查续期任务！(cert=%s)", certfile)
        elif remaining <= 24 * 3600:
            logger.warning("刚热重载的证书距到期不足 24 小时，请检查续期任务。(cert=%s)", certfile)
    return True


def _watch_once() -> None:
    """单次检查：跟随当前配置路径（管理界面上传证书会改路径）。"""
    certfile, keyfile = _configured_paths()
    if certfile and keyfile:
        reload_if_changed(certfile, keyfile)


async def ssl_reload_watcher(check_interval: float = DEFAULT_CHECK_INTERVAL) -> None:
    """后台任务：周期性检查证书文件并热重载。由 app.py lifespan 启停。"""
    logger.info(
        "HTTPS 证书热重载已启用：每 %d 秒检查证书文件，续期后自动生效（无需重启）",
        int(check_interval),
    )
    while True:
        await asyncio.sleep(check_interval)
        try:
            _watch_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            # 兜底：watcher 自身的异常绝不能影响 HTTPS 服务
            logger.exception("证书热重载检查异常（不影响现有证书服务）")

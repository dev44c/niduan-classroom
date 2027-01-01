"""
本地局域网发现应答器。

服务端同时监听固定入口 8079 和自定义发现端口。客户端广播 `CLASSROOM_DISCOVER?` + nonce 时
返回服务端连接信息（host/port/scheme）以及对 nonce 的 HMAC 签名。

仅在"本地部署模式"下启用：
  - mode == "local"  -> 强制启用
  - mode == "remote" -> 强制禁用
  - mode == "auto"   -> 启动时检测本机是否有私网段 IP，有则启用

协议：
  请求 (UDP, 客户端 → 255.255.255.255:<discovery_port>):
    {"q": "CLASSROOM_DISCOVER", "n": "<nonce>", "v": 1|2}

  应答 (UDP, 服务端 → 客户端):
    {
      "r": "CLASSROOM_HERE",
      "v": 2,
      "host": "<server_lan_ip>",
      "port": <ws_port>,
      "scheme": "ws" | "wss",
      "server_id": "<persistent UUID>",
      "n": "<echoed nonce>",
      "sig": "<hmac_sha256(secret_key, nonce|host|port|scheme|server_id)>"
    }

签名绑定全部字段（防止应答被截获后篡改 host/port 重定向客户端），
仅用于客户端校验"这个应答确实来自我们的服务端"，不暴露 secret_key 本身。

历史：v1 协议（签名只算 nonce，≤2026-07-06 的客户端）曾在 2026-07 过渡期
由服务端按探测版本回签兼容；全员升级后已移除。若日志出现"收到 v1 老版本
探测"警告，说明局域网里还有未升级的老客户端，需要先升级它。
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import socket
import select
import uuid
import threading
from typing import Optional

from .config import Config, get_data_dir

logger = logging.getLogger(__name__)


def _discovery_sig_payload(body: dict, nonce: str) -> str:
    return "|".join(
        [
            str(nonce),
            str(body.get("host", "")),
            str(body.get("port", "")),
            str(body.get("scheme", "")),
            str(body.get("server_id", "")),
        ]
    )


def _make_discovery_signature(secret_key: str, body: dict, nonce: str) -> str:
    return hmac.new(
        (secret_key or "").encode("utf-8"),
        _discovery_sig_payload(body, nonce).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def is_private_ipv4(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return ip.version == 4 and (ip.is_private or ip.is_link_local)


def detect_local_ips() -> list[str]:
    """枚举本机所有 IPv4 地址（去掉环回）。"""
    results: list[str] = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, family=socket.AF_INET):
            ip = info[4][0]
            if ip and ip not in results and not ip.startswith("127."):
                results.append(ip)
    except Exception:
        pass
    # 兜底：UDP 探测一下默认出口 IP
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and ip not in results and not ip.startswith("127."):
                results.append(ip)
        finally:
            s.close()
    except Exception:
        pass
    return results


def detect_lan_ip() -> Optional[str]:
    """挑一个最像局域网的 IP 作为对外宣告值。"""
    candidates = detect_local_ips()
    for ip in candidates:
        if is_private_ipv4(ip):
            return ip
    return candidates[0] if candidates else None


def should_enable_discovery(cfg: Config, connection_ip: Optional[str] = None) -> bool:
    """
    判断是否应该启用 UDP 局域网发现应答器。

    优先级：
    1. mode == "local"  → 强制启用
    2. mode == "remote" → 强制禁用
    3. mode == "auto"   → 若提供了 connection_ip（管理员浏览器来源 IP），
                          以其是否为私网地址作为判断依据（比本机网卡 IP 更准确，
                          可避免云服务器 VPC 内网 IP 造成的误判）；
                          否则退化为检查本机网卡是否有私网 IP。
    """
    mode = (cfg.deployment.mode or "auto").lower()
    if mode == "local":
        return True
    if mode == "remote":
        return False
    # auto 模式
    if connection_ip and connection_ip not in ("127.0.0.1", "::1", ""):
        # 管理员通过私网 IP 访问 → 服务器在局域网内 → 应启用发现
        # 管理员通过公网 IP 访问 → 服务器是云端 → 不启用发现
        return is_private_ipv4(connection_ip)
    # 兜底：检查本机网卡（可能误判云服务器 VPC 内网 IP）
    return any(is_private_ipv4(ip) for ip in detect_local_ips())


class DiscoveryResponder:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._sockets = []
        self._server_id = uuid.uuid4().hex

    def _load_identity(self) -> str:
        path = get_data_dir() / "discovery-server-id"
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8") as stream:
                identity = uuid.uuid4().hex
                stream.write(identity)
                return identity
        except FileExistsError:
            return uuid.UUID(path.read_text(encoding="utf-8").strip()).hex

    def start(self) -> None:
        if self._running:
            return
        if not should_enable_discovery(self.cfg):
            logger.info("UDP discovery responder 未启用 (mode=%s)", self.cfg.deployment.mode)
            return

        try:
            self._server_id = self._load_identity()
        except (OSError, ValueError) as exc:
            logger.error("无法加载持久化发现身份，发现服务未启动: %s", exc)
            return
        for port in sorted({8079, int(self.cfg.deployment.discovery_port or 8079)}):
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                # Do not silently share a port with another process on this machine.
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.bind(("0.0.0.0", port))
                sock.setblocking(False)
            except OSError as exc:
                sock.close()
                logger.warning("UDP discovery 端口 %s 绑定失败: %s", port, exc)
                continue
            self._sockets.append(sock)
        if not self._sockets:
            return
        self._sock = self._sockets[0]
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="discovery-responder", daemon=True)
        self._thread.start()
        logger.info("UDP discovery responder 已启动: ports=%s", [s.getsockname()[1] for s in self._sockets])

    def stop(self) -> None:
        self._running = False
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        for sock in self._sockets:
            sock.close()
        self._sockets = []
        self._sock = None

    def _build_response(self, nonce: str) -> bytes:
        cfg = self.cfg
        # 与 /api/system/server-info 同一口径：证书不可用时服务端降级为 HTTP，
        # 这里也必须回 ws，否则学生端会拿 wss 去连明文端口。
        from .ssl_cert_check import tls_effective

        scheme = (
            "wss"
            if tls_effective(cfg.server.ssl_certfile, cfg.server.ssl_keyfile)
            else "ws"
        )
        host = detect_lan_ip() or cfg.server.host or "0.0.0.0"
        body = {
            "r": "CLASSROOM_HERE",
            "v": 2,
            "host": host,
            "port": int(cfg.server.port),
            "scheme": scheme,
            "server_id": self._server_id,
            "n": nonce,
        }
        body["sig"] = _make_discovery_signature(cfg.server.secret_key or "", body, nonce)
        return json.dumps(body, separators=(",", ":")).encode("utf-8")

    def _loop(self) -> None:
        sock = self._sock
        assert sock is not None
        first_probe_logged = False
        v1_warned: set = set()   # 已告警的 v1 老客户端来源（上限 64，防集合膨胀）
        while self._running:
            try:
                ready, _, _ = select.select(self._sockets, [], [], 0.5)
                if not ready:
                    continue
                sock = ready[0]
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                req = json.loads(data.decode("utf-8", errors="ignore"))
            except Exception:
                continue
            if not isinstance(req, dict):
                continue
            if req.get("q") != "CLASSROOM_DISCOVER":
                continue
            nonce = str(req.get("n", "")).strip()
            if not nonce or len(nonce) > 256:
                continue
            try:
                client_v = int(req.get("v", 1) or 1)
            except (TypeError, ValueError):
                client_v = 1
            if not first_probe_logged:
                # 只记首个: 证明"局域网 UDP 入站可达"这一环是通的。
                # 启动后长期没有这一行 = 探测根本没到（防火墙/VLAN/广播域问题），
                # 有这一行但客户端仍发现不到 = 应答被客户端拒（查两端 secret_key）。
                first_probe_logged = True
                logger.info(
                    "已收到首个客户端发现探测: from=%s v=%s (UDP 入站链路正常)",
                    addr[0], client_v,
                )
            if client_v < 2 and addr[0] not in v1_warned and len(v1_warned) < 64:
                # v1 兼容已移除（2026-07 过渡期结束）：老客户端验不过 v2 签名，
                # 会静默发现不到服务端——必须留痕指向升级，而不是重演无日志谜团。
                v1_warned.add(addr[0])
                logger.warning(
                    "收到 v1 老版本发现探测 from=%s —— v1 兼容已移除，"
                    "该学生端无法发现本服务端，需先升级客户端", addr[0],
                )
            try:
                resp = self._build_response(nonce)
                sock.sendto(resp, addr)
            except Exception as exc:
                logger.debug("discovery 应答失败 to=%s: %s", addr, exc)


_responder: Optional[DiscoveryResponder] = None


def start_responder(cfg: Config) -> Optional[DiscoveryResponder]:
    global _responder
    if _responder is not None:
        return _responder
    r = DiscoveryResponder(cfg)
    r.start()
    if r._running:
        _responder = r
    return _responder


def stop_responder() -> None:
    global _responder
    if _responder is not None:
        _responder.stop()
        _responder = None


def get_responder() -> Optional[DiscoveryResponder]:
    return _responder


def reload_responder(cfg: Config) -> Optional[DiscoveryResponder]:
    """配置变更后重启应答器。"""
    stop_responder()
    return start_responder(cfg)

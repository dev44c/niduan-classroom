"""
本地局域网老师机扫描器（UDP 广播）。

后台线程向固定入口 8079 和配置的额外端口发广播，监听返回的应答；
应答中的 HMAC 用 secret_key 校验，通过后作为本地连接候选，选中才通知主程序
"已发现本地服务端"。

即使主连接（远程）已经建立，扫描器也持续运行，方便老师机切换 IP
或后续介入。

使用方式：
    scanner = DiscoveryScanner(
        secret_key=cfg.server.secret_key,
        port=cfg.discovery.port,
        on_found=lambda info: ...,  # info 是 dict: {host, port, scheme, server_id}
    )
    scanner.start()
    ...
    scanner.stop()
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import socket
import threading
import time
from typing import Callable, Optional

logger = logging.getLogger("client.discovery")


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


def make_discovery_signature(secret_key: str, body: dict, nonce: str) -> str:
    return hmac.new(
        (secret_key or "").encode("utf-8"),
        _discovery_sig_payload(body, nonce).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


class DiscoveryScanner:
    def __init__(
        self,
        secret_key: str,
        port: int = 8079,
        interval_sec: float = 5.0,
        response_wait_sec: float = 1.5,
        on_found: Optional[Callable[[dict], None]] = None,
        broadcast_addr: str = "255.255.255.255",
        is_connected: Optional[Callable[[], bool]] = None,
    ):
        self._secret_key = secret_key or ""
        self._broadcast_addr = broadcast_addr or "255.255.255.255"
        self._port = int(port)
        self._interval = max(1.0, float(interval_sec))
        self._wait = max(0.5, float(response_wait_sec))
        self._on_found = on_found
        self._is_connected = is_connected
        self._selected = None
        self._attempted = set()
        self._failed_since = None
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._known_servers: dict[str, dict] = {}  # server_id|url -> current-round info
        self._lock = threading.Lock()
        # 验签失败告警限频: from_addr -> last_warn_ts（否则每 5s 探测一次会刷屏）
        self._reject_warned: dict[str, float] = {}

    @property
    def known_servers(self) -> dict[str, dict]:
        with self._lock:
            return dict(self._known_servers)

    def update_port(self, port: int) -> None:
        try:
            new_port = int(port)
            if 1 <= new_port <= 65535 and new_port != self._port:
                self._port = new_port
                logger.info("discovery 端口已更新为 %s", new_port)
        except (TypeError, ValueError):
            pass

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._loop, name="discovery-scanner", daemon=True
        )
        self._thread.start()
        logger.info("UDP discovery scanner 已启动: port=%s", self._port)

    def stop(self) -> None:
        self._running = False

    def _verify_response(self, body: dict, nonce: str) -> bool:
        if body.get("r") != "CLASSROOM_HERE":
            return False
        try:
            if int(body.get("v", 0) or 0) < 2:
                return False
        except (TypeError, ValueError):
            return False
        if body.get("n") != nonce:
            return False
        sig = body.get("sig", "")
        if not isinstance(sig, str) or len(sig) != 64 or any(c not in "0123456789abcdef" for c in sig):
            return False
        expected = make_discovery_signature(self._secret_key, body, nonce)
        return hmac.compare_digest(sig, expected)

    def _broadcast_once(self) -> None:
        nonce = secrets.token_hex(8)
        req = json.dumps({"q": "CLASSROOM_DISCOVER", "n": nonce, "v": 2}).encode("utf-8")

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.settimeout(self._wait)
            for port in sorted({8079, self._port}):
                try:
                    sock.sendto(req, (self._broadcast_addr, port))
                except OSError as exc:
                    logger.debug("广播发送失败 port=%s: %s", port, exc)

            candidates = {}
            deadline = time.monotonic() + self._wait
            while time.monotonic() < deadline:
                sock.settimeout(max(0.001, deadline - time.monotonic()))
                try:
                    data, addr = sock.recvfrom(4096)
                except socket.timeout:
                    break
                except ConnectionResetError:
                    # Windows reports ICMP from an unused probe port here.
                    continue
                except OSError:
                    break
                try:
                    body = json.loads(data.decode("utf-8", errors="ignore"))
                except Exception:
                    continue
                if not isinstance(body, dict):
                    continue
                if not self._verify_response(body, nonce):
                    # 收到了本地服务端应答但校验不过（最常见: 两端 secret_key 不一致）。
                    # 静默丢弃会把配置错误伪装成"发现不到服务端"，必须留痕；限频 10 分钟/来源。
                    if body.get("r") == "CLASSROOM_HERE":
                        now = time.time()
                        if now - self._reject_warned.get(addr[0], 0.0) > 600:
                            if len(self._reject_warned) >= 128:
                                self._reject_warned.clear()
                            self._reject_warned[addr[0]] = now
                            logger.warning(
                                "收到本地服务端发现应答但校验失败(签名/版本/nonce 不符),已忽略: "
                                "from=%s server_id=%s v=%s —— 请检查客户端与服务端配置的 secret_key 是否一致",
                                addr[0], str(body.get("server_id", ""))[:8], body.get("v"),
                            )
                    continue

                host = str(body.get("host") or addr[0])
                try:
                    port = int(body.get("port", 0))
                except (TypeError, ValueError):
                    continue
                scheme = str(body.get("scheme") or "ws")
                server_id = str(body.get("server_id") or "")
                if not host or not 1 <= port <= 65535 or scheme not in ("ws", "wss") or not server_id:
                    continue
                info = {
                    "host": host,
                    "port": port,
                    "scheme": scheme,
                    "server_id": server_id,
                    "url": f"{scheme}://{host}:{port}/ws/client",
                    "discovered_at": time.time(),
                    "from_addr": addr[0],
                }
                # Include URL to distinguish legacy servers whose IDs were key-derived.
                candidates[(server_id, info["url"])] = info
                if len(candidates) >= 128:
                    break
            with self._lock:
                self._known_servers = {sid + "|" + url: info for (sid, url), info in candidates.items()}
            self._select_server(list(candidates.values()), time.monotonic())
        finally:
            try:
                sock.close()
            except Exception:
                pass

    def _select_server(self, candidates: list[dict], now: float) -> None:
        """Select only the local connection; a healthy WS wins even without UDP replies."""
        key = lambda info: (info["server_id"], info["url"])
        if self._selected is not None:
            healthy = (self._is_connected() if self._is_connected else
                       any(key(c) == key(self._selected) for c in candidates))
            if healthy:
                self._failed_since = None
                self._attempted.clear()
                return
            if self._failed_since is None:
                self._failed_since = now
            if now - self._failed_since < 30:
                return
            candidates = [c for c in candidates if key(c) != key(self._selected)]
        if not candidates:
            return
        untried = [c for c in candidates if key(c) not in self._attempted]
        if not untried:
            self._attempted.clear()
            untried = candidates
        chosen = min(untried, key=lambda c: (c["url"], c["server_id"]))
        logger.info("选择本地服务端: %s (server_id=%s, candidates=%s, reason=%s)",
                    chosen["url"], chosen["server_id"][:8], len(candidates),
                    "initial" if self._selected is None else "connection unavailable >=30s")
        if self._on_found:
            try:
                self._on_found(chosen)
            except Exception:
                logger.exception("on_found 回调失败，将在下次发现重试")
                return
        self._attempted.add(key(chosen))
        self._selected = chosen
        self._failed_since = now

    def _loop(self) -> None:
        while self._running:
            try:
                self._broadcast_once()
            except Exception as exc:
                logger.debug("broadcast 异常: %s", exc)
            # 等待下一轮，期间允许 stop()
            slept = 0.0
            while self._running and slept < self._interval:
                time.sleep(0.2)
                slept += 0.2

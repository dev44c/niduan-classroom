"""异步 DNS 服务器 —— 监听 127.0.0.1:53

流程
----
1. 收到 UDP 查询 → 解析 qname/qtype
2. 查缓存: 命中即返回
3. 查规则引擎: 命中黑名单 → 返回 127.0.0.1 (或 NXDOMAIN, 视配置)
4. 否则 fastest-first 并发查上游 → 缓存 + 返回
5. 审计日志异步写入
"""
from __future__ import annotations

import asyncio
import logging
import socket
import struct

from dnslib import DNSRecord, QTYPE, RCODE, RR, A, AAAA

from ..audit.logger import get_audit_logger
from ..audit.stats import get_stats
from ..config import (
    BLOCK_PAGE_HOST,
    DNS_LISTEN_HOST,
    DNS_LISTEN_PORT,
    PROXY_VERBOSE_CONNECT,
    now_iso,
)
from ..rules.engine import MatchResult
from ..rules.loader import RuleLoader, get_default_loader
from .cache import DNSCache
from .upstream import UpstreamResolver, extract_min_ttl

logger = logging.getLogger("netguard.dns.server")


# 启动期 hosts 表 —— 给 DoH 上游主机预置 IP, 避免递归
# ---------------------------------------------------------------------
# 当系统 DNS 指向 127.0.0.1 (我们) 时, httpx/aiohttp 解析 DoH 主机会先
# 经 OS 回到本机 :53, 我们再去 DoH 拉它自己 → 死循环 → 超时。
# 这里硬编码几家公开 DoH 提供商的 IP, qname 命中即直接返回, 不再 forward。
# IP 可能随服务商变动, 但即便过期, 之前缓存的链接还能用一段时间。
BOOTSTRAP_HOSTS: dict[str, list[str]] = {
    "dns.alidns.com": ["223.5.5.5", "223.6.6.6"],
    "doh.pub": ["1.12.12.12", "120.53.53.53"],
}


def _build_bootstrap_response(req: DNSRecord, ips: list[str]) -> bytes:
    """构造 A 记录响应, 短 TTL (30s), 让客户端尽快重新查询拿到真实 IP。"""
    reply = req.reply()
    qname = req.q.qname
    for ip in ips:
        reply.add_answer(RR(qname, QTYPE.A, rdata=A(ip), ttl=30))
    return reply.pack()


# DNS 响应构造: 把问题包回显并填入 answer
def _build_blocked_response(req: DNSRecord, qtype: int) -> bytes:
    """对被拦截的查询, 返回指向本机的 A/AAAA 记录, 这样浏览器访问会被拦截页接住。"""
    reply = req.reply()
    qname = req.q.qname
    if qtype == QTYPE.A:
        reply.add_answer(RR(qname, QTYPE.A, rdata=A(BLOCK_PAGE_HOST), ttl=60))
    elif qtype == QTYPE.AAAA:
        # IPv6 拦截 → 返回空答, 客户端会回退到 A
        reply.header.rcode = RCODE.NOERROR
    else:
        reply.header.rcode = RCODE.NXDOMAIN
    return reply.pack()


def _build_nxdomain(req: DNSRecord) -> bytes:
    reply = req.reply()
    reply.header.rcode = RCODE.NXDOMAIN
    return reply.pack()


def _build_servfail(req: DNSRecord) -> bytes:
    reply = req.reply()
    reply.header.rcode = RCODE.SERVFAIL
    return reply.pack()


# ---------------------------------------------------------------------------
# 主协议
# ---------------------------------------------------------------------------
class DNSProtocol(asyncio.DatagramProtocol):
    def __init__(self, resolver: UpstreamResolver, cache: DNSCache, loader: RuleLoader) -> None:
        self.resolver = resolver
        self.cache = cache
        self.loader = loader
        self.transport: asyncio.DatagramTransport | None = None
        self._audit = get_audit_logger()
        self._stats = get_stats()

    def connection_made(self, transport: asyncio.BaseTransport) -> None:  # type: ignore[override]
        self.transport = transport  # type: ignore[assignment]
        host, port = transport.get_extra_info("sockname", ("?", 0))[:2]
        logger.info("DNS server listening on udp %s:%s", host, port)

    def datagram_received(self, data: bytes, addr) -> None:
        asyncio.create_task(self._handle(data, addr))

    async def _handle(self, data: bytes, addr) -> None:
        try:
            req = DNSRecord.parse(data)
        except Exception:
            return  # 丢弃畸形包
        if self.transport is None:
            return

        qname = str(req.q.qname).rstrip(".").lower()
        qtype = int(req.q.qtype)
        # 每查询日志改 DEBUG:浏览器洪峰下每秒几十条,INFO 同步写文件会阻塞事件循环、加剧断网。
        # 查询可见性改由 audit_log + 自检"最近捕获域名"提供。
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "DNS query qname=%s qtype=%s from=%s",
                qname, QTYPE.get(qtype, str(qtype)), addr[0] if addr else "?",
            )

        # 0. Bootstrap: DoH 上游主机直接返 IP, 避免递归到自己
        bootstrap_ips = BOOTSTRAP_HOSTS.get(qname)
        if bootstrap_ips and qtype == QTYPE.A:
            payload = _build_bootstrap_response(req, bootstrap_ips)
            self.transport.sendto(payload, addr)
            self._audit.log_dns(
                qname=qname, qtype="A", blocked=False,
                matched_rule="bootstrap",
            )
            self._stats.bump(qname, False)
            return
        # AAAA: 直接 NOERROR 空答, 让客户端回退到 A
        if bootstrap_ips and qtype == QTYPE.AAAA:
            reply = req.reply()
            reply.header.rcode = RCODE.NOERROR
            self.transport.sendto(reply.pack(), addr)
            self._audit.log_dns(
                qname=qname, qtype="AAAA", blocked=False,
                matched_rule="bootstrap",
            )
            self._stats.bump(qname, False)
            return

        # 0.5 HTTPS(65)/SVCB(64) 记录:浏览器对每个域名都狂查(ECH/HTTP3 提示),约占一半
        # DNS 负载。一律返回空 NOERROR(不查上游、不写审计),让浏览器回退到 A 记录走我们的
        # MITM/隧道。既砍掉约一半上游负载防止事件循环被查询洪峰饿死,又顺手禁掉 ECH(ECH 会
        # 加密 SNI 绕过我们的域名识别,本就该禁)。
        if qtype in (64, 65):
            reply = req.reply()
            reply.header.rcode = RCODE.NOERROR
            self.transport.sendto(reply.pack(), addr)
            self._stats.bump(qname, False)
            return

        # 1. 规则匹配
        engine = self.loader.current()
        result = engine.match_domain(qname)

        if result.blocked:
            # 记审计日志 + 统计
            self._audit.log_dns(
                qname=qname,
                qtype=QTYPE.get(qtype, str(qtype)),
                blocked=True,
                matched_rule=result.matched_pattern,
            )
            self._stats.bump(qname, True)
            payload = _build_blocked_response(req, qtype)
            self.transport.sendto(payload, addr)
            return

        # 旁路探测:浏览器解析了一个"扫描域名"(本应 MITM)。正常情况下紧接着就会有一条
        # proxy 的 `CONNECT host=<qname> ... mitm`。若日志里只见这条 DNS 行、之后没有对应
        # CONNECT,就说明浏览器拿到 IP 后**绕过了 8899 代理**(QUIC/HTTP3 直连,或根本没走
        # 系统代理)——这是"关键词实机不拦却又没有代理日志"的决定性证据。
        try:
            if PROXY_VERBOSE_CONNECT and engine.should_mitm(qname):
                logger.info(
                    "DNS resolved scan-domain %s -> expect proxy CONNECT next; "
                    "if no CONNECT follows, browser bypassed proxy (QUIC/direct)", qname,
                )
        except Exception:
            pass

        # 2. 查缓存
        cached = await self.cache.get(qname, qtype)
        if cached is not None:
            # 需要把缓存里的 id 替换为当前请求的 id
            resp = bytearray(cached)
            if len(data) >= 2:
                resp[0:2] = data[0:2]
            self.transport.sendto(bytes(resp), addr)
            self._audit.log_dns(
                qname=qname,
                qtype=QTYPE.get(qtype, str(qtype)),
                blocked=False,
                matched_rule="",
                cached=True,
            )
            self._stats.bump(qname, False)
            return

        # 3. 上游查询
        try:
            upstream_resp = await self.resolver.resolve(data)
        except Exception as e:
            logger.warning("upstream failed for %s: %s", qname, e)
            self.transport.sendto(_build_servfail(req), addr)
            self._audit.log_dns(
                qname=qname,
                qtype=QTYPE.get(qtype, str(qtype)),
                blocked=False,
                matched_rule="",
                error="upstream_fail",
            )
            self._stats.bump(qname, False)
            return

        self.transport.sendto(upstream_resp, addr)
        # 写缓存(id 置零, 回放时再替换)
        cache_payload = bytearray(upstream_resp)
        if len(cache_payload) >= 2:
            cache_payload[0:2] = b"\x00\x00"
        await self.cache.put(qname, qtype, bytes(cache_payload), ttl=extract_min_ttl(upstream_resp))

        self._audit.log_dns(
            qname=qname,
            qtype=QTYPE.get(qtype, str(qtype)),
            blocked=False,
            matched_rule="",
        )
        self._stats.bump(qname, False)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
class DNSServer:
    def __init__(
        self,
        host: str = DNS_LISTEN_HOST,
        port: int = DNS_LISTEN_PORT,
        resolver: UpstreamResolver | None = None,
        cache: DNSCache | None = None,
        loader: RuleLoader | None = None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.resolver = resolver or UpstreamResolver()
        self.cache = cache or DNSCache()
        self.loader = loader or get_default_loader()
        self._transport: asyncio.DatagramTransport | None = None
        self._protocol: DNSProtocol | None = None

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        await self.resolver.start()
        await self.loader.start()

        transport, protocol = await loop.create_datagram_endpoint(
            lambda: DNSProtocol(self.resolver, self.cache, self.loader),
            local_addr=(self.host, self.port),
            allow_broadcast=False,
        )
        # 放大 UDP 接收缓冲:浏览器查询洪峰下,若 datagram 到达快于处理,OS 缓冲溢出会**丢包**,
        # 表现为偶发"DNS 找不到"。4MB 缓冲吸收突发。
        try:
            sock = transport.get_extra_info("socket")
            if sock is not None:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        except OSError as e:
            logger.debug("set SO_RCVBUF failed: %r", e)
        self._transport = transport
        self._protocol = protocol  # type: ignore[assignment]

    async def stop(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None
        await self.loader.stop()
        await self.resolver.close()


async def run_forever(host: str = DNS_LISTEN_HOST, port: int = DNS_LISTEN_PORT) -> None:
    """启动 DNS 服务器并一直运行, 直到收到信号退出。"""
    server = DNSServer(host=host, port=port)
    await server.start()
    stop = asyncio.Event()
    try:
        await stop.wait()
    finally:
        await server.stop()

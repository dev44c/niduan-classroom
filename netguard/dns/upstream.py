"""上游 DNS 解析 —— DoH + UDP 并发, fastest-first

策略
----
1. 对所有配置的上游同时发起查询
2. 第一个成功响应的 → 返回, 取消其余未完成任务
3. 所有上游都失败 → 抛 UpstreamError

设计
----
- DoH via httpx.AsyncClient (HTTP/2, 连接池复用)
- UDP via asyncio datagram
- 单次查询硬超时 UPSTREAM_TIMEOUT_SEC
- 所有上游的 AsyncClient 共享一个生命周期长的实例,避免反复建连
"""
from __future__ import annotations

import asyncio
import logging
import struct
from typing import Iterable
from urllib.parse import urlsplit, urlunsplit

import httpx
from dnslib import DNSRecord, QTYPE

from ..config import (
    DEFAULT_DOH_UPSTREAMS,
    DEFAULT_UDP_UPSTREAMS,
    DOH_HOST_IP_PINS,
    MAX_INFLIGHT_UPSTREAM,
    UPSTREAM_TIMEOUT_SEC,
)

logger = logging.getLogger("netguard.dns.upstream")


class UpstreamError(Exception):
    pass


# ---------------------------------------------------------------------------
# 单上游实现
# ---------------------------------------------------------------------------
def _pin_doh_url(url: str) -> tuple[str, str | None]:
    """把 DoH URL 的主机换成固定 IP,返回 (连接用 url, sni_hostname)。

    无 pin 配置 → 原样返回 (url, None)。这样 httpx 直接连 IP,不再 getaddrinfo 主机名,
    断开 "DNS 服务解析自身 DoH 上游 → 又走回 127.0.0.1:53" 的递归死锁。
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        ip = DOH_HOST_IP_PINS.get(host)
        if not ip:
            return url, None
        netloc = f"{ip}:{parts.port}" if parts.port else ip
        pinned = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
        return pinned, host
    except Exception:
        return url, None


async def query_doh(client: httpx.AsyncClient, url: str, wire: bytes, timeout: float) -> bytes:
    """向 DoH 服务器发送 DNS 查询, 返回原始 DNS 响应包。

    优先按固定 IP 连接(避免 getaddrinfo 递归死锁),SNI/证书仍按主机名校验。
    pin 路径异常(httpx 版本不支持 sni_hostname 扩展等)时回退到主机名直连。
    """
    headers = {"accept": "application/dns-message", "content-type": "application/dns-message"}
    real_url, sni = _pin_doh_url(url)
    resp = None
    if sni:
        try:
            req = client.build_request(
                "POST", real_url, content=wire, headers={**headers, "host": sni},
            )
            # httpcore 用该扩展做 TLS SNI + 证书主机名校验 → 连 IP 也能正确验证证书
            req.extensions = {**req.extensions, "sni_hostname": sni}
            resp = await client.send(req)
        except Exception as e:
            logger.debug("pinned DoH to %s failed (%r); fallback to hostname", real_url, e)
            resp = None
    if resp is None:
        resp = await client.post(url, content=wire, headers=headers, timeout=timeout)
    if resp.status_code != 200:
        raise UpstreamError(f"DoH {url} HTTP {resp.status_code}")
    data = resp.content
    if not data:
        raise UpstreamError(f"DoH {url} empty body")
    return data


class _UDPClient(asyncio.DatagramProtocol):
    """一次性 UDP 客户端, 收到一包就完成。"""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.future: asyncio.Future[bytes] = self.loop.create_future()
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:  # type: ignore[override]
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr) -> None:  # noqa: ARG002
        if not self.future.done():
            self.future.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self.future.done():
            self.future.set_exception(exc)

    def connection_lost(self, exc: Exception | None) -> None:
        if exc and not self.future.done():
            self.future.set_exception(exc)


async def query_udp(host: str, port: int, wire: bytes, timeout: float) -> bytes:
    loop = asyncio.get_running_loop()
    transport, protocol = await loop.create_datagram_endpoint(
        _UDPClient, remote_addr=(host, port)
    )
    try:
        transport.sendto(wire)
        return await asyncio.wait_for(protocol.future, timeout=timeout)
    finally:
        transport.close()


# ---------------------------------------------------------------------------
# 并发 resolver
# ---------------------------------------------------------------------------
class UpstreamResolver:
    """fastest-first 并发上游解析器, 全局单实例。

    自愈机制
    --------
    httpx.AsyncClient 长期复用时会因为 HTTP/2 GOAWAY、连接池中毒或网络抖动进入
    bad state(后续所有请求挂起到 timeout / 永久占着池子)。这里 **三重防线**:
    1. 强制 HTTP/1.1 + 小连接池(20)+ 显式 pool timeout(2s)→ 故障收敛快
    2. 连续失败阈值触发重建
    3. 每 5 分钟无条件主动重建(在 UDP 总赢、DoH 任务被消默杀的常态下,
       consec_fails 永远不增,光靠阈值兜不住 —— 必须有主动定期老化)
    """

    _DOH_FAIL_RESET_THRESHOLD = 6
    _PROACTIVE_RESET_INTERVAL_SEC = 300.0

    def __init__(
        self,
        doh_urls: Iterable[str] | None = None,
        udp_upstreams: Iterable[tuple[str, int]] | None = None,
        timeout: float = UPSTREAM_TIMEOUT_SEC,
    ) -> None:
        self.doh_urls = list(doh_urls) if doh_urls is not None else list(DEFAULT_DOH_UPSTREAMS)
        self.udp_upstreams = list(udp_upstreams) if udp_upstreams is not None else list(DEFAULT_UDP_UPSTREAMS)
        self.timeout = float(timeout)
        self._client: httpx.AsyncClient | None = None
        self._client_created_at: float = 0.0
        self._closed = False
        self._doh_consec_fails = 0
        self._client_lock = asyncio.Lock()
        # 并发钳位:防止海量查询瞬间炸出几千并发上游任务压垮事件循环
        self._inflight = asyncio.Semaphore(MAX_INFLIGHT_UPSTREAM)

    def _make_client(self) -> httpx.AsyncClient:
        """显式 limits + per-阶段 timeout,避免在毒化池上无限排队。"""
        limits = httpx.Limits(
            max_connections=50,
            max_keepalive_connections=20,
            keepalive_expiry=60.0,
        )
        timeout = httpx.Timeout(
            connect=self.timeout,
            read=self.timeout,
            write=self.timeout,
            pool=2.0,
        )
        return httpx.AsyncClient(http2=False, timeout=timeout, limits=limits)

    async def start(self) -> None:
        if self._client is None:
            self._client = self._make_client()
            self._client_created_at = asyncio.get_event_loop().time()

    async def close(self) -> None:
        self._closed = True
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _reset_client_if_needed(self) -> None:
        """两种触发条件之一就重建 httpx client:
        1. 连续 DoH 失败 ≥ 阈值
        2. 距上次创建 ≥ _PROACTIVE_RESET_INTERVAL_SEC(主动老化)
        """
        now = asyncio.get_event_loop().time() if self._client is not None else 0.0
        age_ok = (
            self._client is not None
            and (now - self._client_created_at) >= self._PROACTIVE_RESET_INTERVAL_SEC
        )
        fail_ok = self._doh_consec_fails >= self._DOH_FAIL_RESET_THRESHOLD
        if not (age_ok or fail_ok):
            return
        async with self._client_lock:
            # double-check
            now = asyncio.get_event_loop().time() if self._client is not None else 0.0
            age_ok = (
                self._client is not None
                and (now - self._client_created_at) >= self._PROACTIVE_RESET_INTERVAL_SEC
            )
            fail_ok = self._doh_consec_fails >= self._DOH_FAIL_RESET_THRESHOLD
            if not (age_ok or fail_ok):
                return
            reason = "proactive_age" if age_ok and not fail_ok else f"consec_fails={self._doh_consec_fails}"
            logger.info("resetting httpx client (reason=%s)", reason)
            old = self._client
            self._client = None
            self._client_created_at = 0.0
            self._doh_consec_fails = 0
            if old is not None:
                try:
                    await old.aclose()
                except Exception as e:
                    logger.debug("aclose old client error: %s", e)

    async def resolve(self, wire: bytes) -> bytes:
        """并发查所有上游, 取第一个成功响应。整体受 ``_inflight`` 信号量钳并发。"""
        await self._reset_client_if_needed()
        await self.start()
        assert self._client is not None
        async with self._inflight:
            return await self._resolve_inner(wire)

    async def _resolve_inner(self, wire: bytes) -> bytes:
        tasks: list[asyncio.Task[bytes]] = []
        doh_tasks: set[asyncio.Task] = set()
        for url in self.doh_urls:
            t = asyncio.create_task(
                query_doh(self._client, url, wire, self.timeout),
                name=f"doh:{url}",
            )
            tasks.append(t)
            doh_tasks.add(t)
        for host, port in self.udp_upstreams:
            tasks.append(asyncio.create_task(
                query_udp(host, port, wire, self.timeout),
                name=f"udp:{host}:{port}",
            ))

        if not tasks:
            raise UpstreamError("no upstream configured")

        errors: list[str] = []
        any_doh_success = False
        any_doh_fail = False
        try:
            # 整体超时:单上游 timeout + 0.5s 缓冲。DoH 毒化时由 _reset_client_if_needed 兜底重建。
            for coro in asyncio.as_completed(tasks, timeout=self.timeout + 0.5):
                try:
                    result = await coro
                    # 检测是不是 DoH 完成
                    return result
                except Exception as e:
                    errors.append(f"{type(e).__name__}: {e}")
                    continue
            raise UpstreamError(f"all upstreams failed: {' | '.join(errors[:3])}")
        finally:
            # 统计 DoH 健康:本轮中 DoH 任务是否有成功
            for t in doh_tasks:
                if t.done():
                    if t.exception() is None and not t.cancelled():
                        any_doh_success = True
                    else:
                        any_doh_fail = True
            if any_doh_success:
                self._doh_consec_fails = 0
            elif any_doh_fail:
                self._doh_consec_fails += 1
            for t in tasks:
                if not t.done():
                    t.cancel()
            # 清理残留异常
            await asyncio.gather(*tasks, return_exceptions=True)


# ---------------------------------------------------------------------------
# 主机名 → IP 的"在环内"解析(给代理用,**绝不走 getaddrinfo/线程池**)
# ---------------------------------------------------------------------------
async def resolve_host_ip(host: str, cache, resolver: "UpstreamResolver") -> str | None:
    """用我们自己的 DNS 缓存 + 异步上游把 host 解析成一个 A 记录 IP。

    为什么必须有它:代理对每条隧道/MITM 连接若用 ``asyncio.open_connection(hostname)``,
    底层 getaddrinfo 跑在**线程池**,且会发 DNS 查询回到本机 127.0.0.1:53(我们自己)。
    海量网站(几百个 CDN 主机)并发时,线程池被占满 + DNS 服务被自指查询淹没 → 事件循环
    饿死、全机断网。改走本函数:命中缓存(浏览器刚解析过,基本都命中)即时返回,纯环内,
    不占线程池、不发自指 UDP。未命中才异步查上游(DoH/UDP,也在环内)。失败返回 None,
    调用方回退到 getaddrinfo(极少触发,不会洪泛)。
    """
    qname = (host or "").rstrip(".").lower()
    if not qname:
        return None
    # host 本身就是 IPv4 字面量 → 直接用,不必解析
    try:
        import ipaddress
        ipaddress.IPv4Address(qname)
        return qname
    except (ipaddress.AddressValueError, ValueError):
        pass
    qt = int(QTYPE.A)
    wire = None
    try:
        wire = await cache.get(qname, qt)
    except Exception:
        wire = None
    if wire is None:
        try:
            q = bytes(DNSRecord.question(qname, "A").pack())
            wire = await resolver.resolve(q)
        except Exception:
            return None
        try:
            payload = bytearray(wire)
            if len(payload) >= 2:
                payload[0:2] = b"\x00\x00"
            await cache.put(qname, qt, bytes(payload), ttl=extract_min_ttl(wire))
        except Exception:
            pass
    try:
        rec = DNSRecord.parse(wire)
        for rr in rec.rr:
            if QTYPE.get(rr.rtype) == "A":
                ip = str(rr.rdata).strip()
                if ip:
                    return ip
    except Exception:
        return None
    return None


# ---------------------------------------------------------------------------
# 帮手:从 DNS wire 响应中提取最小 TTL, 用于缓存
# ---------------------------------------------------------------------------
def extract_min_ttl(wire: bytes) -> int:
    """从响应包 Answer 段里粗略取最小 TTL(解析失败返回 300)。"""
    try:
        if len(wire) < 12:
            return 300
        ancount = struct.unpack(">H", wire[6:8])[0]
        if ancount == 0:
            return 300
        # 跳过 question 段
        idx = 12
        while idx < len(wire) and wire[idx] != 0:
            idx += wire[idx] + 1
        idx += 1 + 2 + 2  # null + qtype + qclass
        min_ttl = 10 ** 9
        for _ in range(ancount):
            # name(可能是压缩指针): 遇到指针跳 2 字节
            if idx + 2 > len(wire):
                break
            if wire[idx] & 0xC0 == 0xC0:
                idx += 2
            else:
                while idx < len(wire) and wire[idx] != 0:
                    if wire[idx] & 0xC0 == 0xC0:
                        idx += 2
                        break
                    idx += wire[idx] + 1
                else:
                    idx += 1
            # type(2) + class(2)
            idx += 4
            if idx + 4 > len(wire):
                break
            ttl = struct.unpack(">I", wire[idx:idx + 4])[0]
            if ttl < min_ttl:
                min_ttl = ttl
            idx += 4
            # rdlength(2) + rdata
            if idx + 2 > len(wire):
                break
            rdlen = struct.unpack(">H", wire[idx:idx + 2])[0]
            idx += 2 + rdlen
        return max(60, min(min_ttl, 3600))
    except Exception:
        return 300

"""全异步 HTTPS MITM 代理 —— 吸取旧版教训, 严格资源管理

监听 127.0.0.1:8899, 支持 CONNECT (HTTPS) 与 plain HTTP。

避坑关键点
----------
- 所有 reader/writer 显式 close(放在 try/finally, 不靠 GC)
- 全 asyncio, 不用 threading 或 http.client
- 非 HTML 流式透传 32KB 块, HTML 上限 512KB
- 标题缓存有界 LRU (由 OrderedDict + 容量上限实现)
- 上游超时 10 秒, 不是 30
- 最大并发连接 200, 超过 refuse
- 规则引擎通过 RuleLoader.current() 拿原子快照, 无锁

未实现的高级特性
----------------
- HTTP/2 透传 (浏览器与代理间仍是 HTTP/1.1; MITM 后代理与上游也强制降级 1.1)
- WebSocket 升级(当前会直接关闭 Upgrade 请求)
"""
from __future__ import annotations

import asyncio
import gzip
import logging
import re
import secrets
import ssl
import time
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from typing import Optional
from urllib.parse import parse_qs, unquote, urlparse, urlsplit

try:
    import brotli  # type: ignore[import-not-found]
    _HAS_BROTLI = True
except ImportError:  # pragma: no cover - 依赖缺失时回退
    brotli = None  # type: ignore[assignment]
    _HAS_BROTLI = False

from .. import db
from ..audit.logger import get_audit_logger
from ..audit.stats import get_stats
from ..blockpage.template import render_block_page, reason_display
from ..config import (
    HTML_SCAN_MAX_BYTES,
    HTTP_CLIENT_TIMEOUT_SEC,
    MAX_CONCURRENT_CONNECTIONS,
    NON_HTML_STREAM_CHUNK,
    PROXY_KEEPALIVE_IDLE_SEC,
    PROXY_KEEPALIVE_MAX_REQUESTS,
    PROXY_LISTEN_HOST,
    PROXY_LISTEN_PORT,
    PROXY_UPSTREAM_POOL_ENABLED,
    PROXY_UPSTREAM_POOL_IDLE_TTL_SEC,
    PROXY_UPSTREAM_POOL_MAX_PER_HOST,
    PROXY_UPSTREAM_POOL_MAX_TOTAL,
    PROXY_UPSTREAM_POOL_SWEEP_SEC,
    PROXY_VERBOSE_CONNECT,
    STREAM_IDLE_TIMEOUT_SEC,
    TITLE_CACHE_MAX_ENTRIES,
    TITLE_CACHE_TTL_SEC,
    BlockAction,
)
from ..dns.upstream import resolve_host_ip
from ..platform.ca import build_mitm_ssl_context
from ..rules.loader import RuleLoader, get_default_loader
from .inject import inject_into_html, render_monitor_script, rewrite_csp_header

logger = logging.getLogger("netguard.proxy")

_HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade",
}

_TITLE_RE = re.compile(rb"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_CHARSET_RE = re.compile(
    rb"(?:<meta[^>]*charset[\"' =]+([\w\-]+))|(?:content=[\"'][^\"']*charset=([\w\-]+))",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# 标题缓存 (有界 LRU)
# ---------------------------------------------------------------------------
class _TitleCache:
    def __init__(self, max_entries: int = TITLE_CACHE_MAX_ENTRIES) -> None:
        self._max = int(max_entries)
        self._store: OrderedDict[str, tuple[str, float]] = OrderedDict()
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> Optional[str]:
        now = time.time()
        async with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            title, expires = entry
            if now >= expires:
                self._store.pop(key, None)
                return None
            self._store.move_to_end(key)
            return title

    async def put(self, key: str, title: str) -> None:
        now = time.time()
        async with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = (title, now + TITLE_CACHE_TTL_SEC)
            while len(self._store) > self._max:
                self._store.popitem(last=False)

    def clear(self) -> None:
        self._store.clear()


# ---------------------------------------------------------------------------
# 上游连接池 (HTTP/1.1 keep-alive 复用)
# ---------------------------------------------------------------------------
# 幂等安全方法:只对这些方法复用上游连接 —— 复用竞争(取到刚被服务端关闭的连接需重发)对
# 幂等请求安全(重发等价),对 POST/PUT/PATCH 等可能造成**重复提交**,故非安全方法一律新建+关闭。
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


def _close_writer_nowait(writer: asyncio.StreamWriter) -> None:
    """同步地把一个 writer 关掉(不 await wait_closed)—— 供池在 acquire/sweep 里即弃即关。"""
    try:
        if not writer.is_closing():
            writer.close()
    except Exception:
        pass


class _UpstreamPool:
    """按 (host, port, tls) 复用空闲的上游 HTTP/1.1 连接(keep-alive)。

    只缓存"干净读完、边界明确"的连接(由 `_forward_request` 据 `browser_keep` 判定);取用时
    丢弃过期 / 已被关闭(`is_closing` / `at_eof`)的连接;单事件循环线程访问,无需锁。
    设计目标:消掉扫描域名每个子资源对真实服务器的**互联网 TLS 握手**(felt 慢的大头)。
    """

    def __init__(self, max_per_host: int, max_total: int, idle_ttl: float) -> None:
        self._max_per_host = int(max_per_host)
        self._max_total = int(max_total)
        self._idle_ttl = float(idle_ttl)
        # key -> list[(reader, writer, deadline)]
        self._idle: dict[tuple, list[tuple]] = {}
        self._total = 0

    def _now(self) -> float:
        return time.time()

    @staticmethod
    def _dead(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bool:
        try:
            return writer.is_closing() or reader.at_eof()
        except Exception:
            return True

    def acquire(self, host: str, port: int, tls: bool):
        """取一条可用空闲连接;无则 None。过期 / 已死的连接即弃即关。"""
        key = (host, port, bool(tls))
        bucket = self._idle.get(key)
        if not bucket:
            return None
        now = self._now()
        while bucket:
            reader, writer, deadline = bucket.pop()
            self._total -= 1
            if now > deadline or self._dead(reader, writer):
                _close_writer_nowait(writer)
                continue
            if not bucket:
                self._idle.pop(key, None)
            return reader, writer
        self._idle.pop(key, None)
        return None

    def release(self, host: str, port: int, tls: bool,
                reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """把一条干净连接还池;池满 / 连接已死 → 直接关掉。"""
        if self._dead(reader, writer) or self._total >= self._max_total:
            _close_writer_nowait(writer)
            return
        key = (host, port, bool(tls))
        bucket = self._idle.setdefault(key, [])
        if len(bucket) >= self._max_per_host:
            _close_writer_nowait(writer)
            return
        bucket.append((reader, writer, self._now() + self._idle_ttl))
        self._total += 1

    def sweep(self) -> None:
        """关掉所有过期 / 已死的空闲连接(后台周期调用,防 FD 滞留)。"""
        now = self._now()
        for key in list(self._idle.keys()):
            kept: list[tuple] = []
            for reader, writer, deadline in self._idle.get(key, ()):  # noqa: B007
                if now > deadline or self._dead(reader, writer):
                    _close_writer_nowait(writer)
                    self._total -= 1
                else:
                    kept.append((reader, writer, deadline))
            if kept:
                self._idle[key] = kept
            else:
                self._idle.pop(key, None)

    def close_all(self) -> None:
        for bucket in self._idle.values():
            for reader, writer, _ in bucket:
                _close_writer_nowait(writer)
        self._idle.clear()
        self._total = 0


# ---------------------------------------------------------------------------
# HTTP 解析辅助
# ---------------------------------------------------------------------------
@dataclass
class RequestLine:
    method: str
    target: str
    version: str


async def _read_line(reader: asyncio.StreamReader, timeout: float = 10.0) -> bytes:
    return await asyncio.wait_for(reader.readuntil(b"\n"), timeout=timeout)


async def _read_headers(reader: asyncio.StreamReader, timeout: float = 10.0) -> list[tuple[str, str]]:
    headers: list[tuple[str, str]] = []
    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        remaining = max(0.1, deadline - asyncio.get_event_loop().time())
        line = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=remaining)
        if line in (b"\r\n", b"\n", b""):
            break
        raw = line.rstrip(b"\r\n").decode("latin-1", errors="replace")
        if ":" not in raw:
            continue
        k, _, v = raw.partition(":")
        headers.append((k.strip(), v.strip()))
        if len(headers) > 100:
            break
    return headers


def _get_header(headers: list[tuple[str, str]], name: str) -> Optional[str]:
    n = name.lower()
    for k, v in headers:
        if k.lower() == n:
            return v
    return None


def _filter_hop_headers(headers: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [(k, v) for k, v in headers if k.lower() not in _HOP_BY_HOP]


def _guess_charset(body: bytes, content_type: str) -> str:
    if "charset=" in content_type.lower():
        try:
            cs = content_type.lower().split("charset=")[1].split(";")[0].strip(" \"'")
            if cs:
                return cs
        except Exception:
            pass
    sample = body[:4096]
    m = _CHARSET_RE.search(sample)
    if m:
        g = m.group(1) or m.group(2)
        if g:
            cs = g.decode("ascii", errors="ignore").strip(" \"'").lower()
            if cs:
                return cs
    if sample:
        try:
            sample.decode("utf-8")
        except UnicodeDecodeError as exc:
            if exc.start < max(0, len(sample) - 4):
                return "gb18030"
    return "utf-8"


def _decompress_body(body: bytes, content_encoding: str) -> tuple[bytes, bool]:
    """根据 Content-Encoding 解压 body; 返回 (解压后字节, 是否真的解压过)。

    失败时返回 (body, False), 由调用方决定放行或其他策略。
    """
    ce = (content_encoding or "").lower().strip()
    if not ce or ce == "identity":
        return body, False
    try:
        if ce == "gzip":
            return gzip.decompress(body), True
        if ce in ("deflate", "zlib"):
            try:
                return zlib.decompress(body), True
            except zlib.error:
                # 部分服务端发的是 raw deflate
                return zlib.decompress(body, -zlib.MAX_WBITS), True
        if ce == "br":
            if not _HAS_BROTLI:
                logger.warning(
                    "cannot decompress br: brotli module unavailable; scan skipped"
                )
                return body, False
            return brotli.decompress(body), True  # type: ignore[union-attr]
        # 未知编码 → 放弃解压
        logger.debug("unknown Content-Encoding %r; skip decompress", ce)
        return body, False
    except (OSError, zlib.error, ValueError, EOFError) as e:
        # EOFError:截断的 gzip/br 流(body 被上限切断)——gzip.decompress 对不完整流抛 EOFError,
        # 不在 OSError 之列,务必一并兜住,否则 _relay_response 整个炸掉 → 浏览器拿到空响应/白屏。
        logger.warning(
            "decompress %s body failed (len=%d): %r; fall through as-is", ce, len(body), e,
        )
        return body, False


def _extract_title(body: bytes, charset: str = "utf-8") -> str:
    m = _TITLE_RE.search(body)
    if not m:
        return ""
    raw = m.group(1).strip()
    try:
        return raw.decode(charset or "utf-8", errors="replace").strip()[:500]
    except Exception:
        try:
            return raw.decode("utf-8", errors="replace").strip()[:500]
        except Exception:
            return ""


def _parse_status_code(status_line: bytes) -> int:
    try:
        parts = status_line.decode("latin-1", errors="replace").strip().split(" ", 2)
        if len(parts) >= 2 and parts[1].isdigit():
            return int(parts[1])
    except Exception:
        pass
    return 200


# ---------------------------------------------------------------------------
# 核心代理
# ---------------------------------------------------------------------------
class ProxyServer:
    def __init__(
        self,
        host: str = PROXY_LISTEN_HOST,
        port: int = PROXY_LISTEN_PORT,
        loader: RuleLoader | None = None,
        report_url: str = "/__netguard_report",
        block_url: str = "/__netguard_blocked",
        cache=None,
        resolver=None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.loader = loader or get_default_loader()
        self.report_url = report_url
        self.block_url = block_url
        # 与 DNS 服务共享的缓存 + 上游解析器:代理用它在环内把主机名解析成 IP,
        # 绝不走 getaddrinfo/线程池(否则海量站点会把事件循环饿死 → 断网)。
        self._dns_cache = cache
        self._dns_resolver = resolver
        self._server: Optional[asyncio.AbstractServer] = None
        self._title_cache = _TitleCache()
        # 上游连接池(可关):复用对真实服务器的 keep-alive 连接,消掉每子资源的互联网 TLS 握手。
        self._pool: Optional[_UpstreamPool] = (
            _UpstreamPool(
                max_per_host=PROXY_UPSTREAM_POOL_MAX_PER_HOST,
                max_total=PROXY_UPSTREAM_POOL_MAX_TOTAL,
                idle_ttl=PROXY_UPSTREAM_POOL_IDLE_TTL_SEC,
            )
            if PROXY_UPSTREAM_POOL_ENABLED else None
        )
        self._pool_sweeper: Optional[asyncio.Task] = None
        self._sem = asyncio.Semaphore(MAX_CONCURRENT_CONNECTIONS)
        self._audit = get_audit_logger()
        self._stats = get_stats()
        # 域名审计去重:同一域名在窗口内只记一条,避免单页几十条连接把审计表刷爆
        # (单事件循环线程访问,check 与 set 之间无 await,普通 dict 即可,无需锁)
        self._domain_log_seen: dict[str, float] = {}
        # 活动客户端连接跟踪(writer -> host):用于规则热重载时主动断开长连接(盲隧道/MITM keep-alive),
        # 以及跨 Python 版本(含 <3.13)的优雅/快速停机清理。
        self._active_conns: dict[asyncio.StreamWriter, str] = {}
        # 上游 TLS 上下文(用于代理→真实服务器), verify + 正常 CA
        self._upstream_ctx = ssl.create_default_context()
        # 代理→源站也只用 HTTP/1.1：我们始终以 HTTP/1.1 文本写请求,若源站按 h2 协商上来
        # 会把我们的 1.1 文本当二进制帧解析 → 连接被重置。create_default_context() 默认不设
        # ALPN(源站已会回退 1.1),此处显式固定,零风险。
        try:
            self._upstream_ctx.set_alpn_protocols(["http/1.1"])
        except (NotImplementedError, AttributeError):
            pass

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    async def start(self) -> None:
        await self.loader.start()
        self._server = await asyncio.start_server(
            self._on_client, host=self.host, port=self.port, reuse_address=True,
        )
        if self._pool is not None and self._pool_sweeper is None:
            self._pool_sweeper = asyncio.create_task(self._pool_sweep_loop())
        logger.info("proxy listening on %s:%s", self.host, self.port)

    async def _pool_sweep_loop(self) -> None:
        """周期清扫上游池里过期 / 已死的空闲连接,防 FD 滞留。"""
        try:
            while True:
                await asyncio.sleep(PROXY_UPSTREAM_POOL_SWEEP_SEC)
                if self._pool is not None:
                    self._pool.sweep()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug("pool sweep loop exited: %r", e)

    async def serve_forever(self) -> None:
        await self.start()
        assert self._server is not None
        async with self._server:
            await self._server.serve_forever()

    def _abort_active_conns(self) -> int:
        """强制中止所有已登记的活动客户端连接(兼容全部 Python 版本)。"""
        conns = getattr(self, "_active_conns", None)
        if not conns:
            return 0
        closed = 0
        for writer in list(conns.keys()):
            try:
                transport = getattr(writer, "transport", None)
                if transport is not None and not transport.is_closing():
                    transport.abort()
                else:
                    _close_writer_nowait(writer)
                closed += 1
            except Exception:
                _close_writer_nowait(writer)
        return closed

    def on_rules_reloaded(self) -> int:
        """规则热重载后立即清理缓存、上游空闲池与活动长连接。

        目的:新增黑名单/白名单/临时放行/扫描规则后，现有 HTTPS 盲隧道与 MITM keep-alive
        连接立即断开重连，浏览器下一次点击即按新规则裁决，无需重启浏览器。
        """
        pool = getattr(self, "_pool", None)
        if pool is not None:
            try:
                pool.close_all()
            except Exception as e:
                logger.debug("on_rules_reloaded pool.close_all failed: %r", e)
        tc = getattr(self, "_title_cache", None)
        if tc is not None:
            try:
                tc.clear()
            except Exception as e:
                logger.debug("on_rules_reloaded title_cache.clear failed: %r", e)
        closed = self._abort_active_conns()
        if closed:
            logger.info("proxy on_rules_reloaded: aborted %d active connection(s)", closed)
        return closed

    async def stop(self) -> None:
        # 先停清扫任务并清空上游池(关掉所有空闲连接,释放 FD)
        if self._pool_sweeper is not None:
            self._pool_sweeper.cancel()
            try:
                await asyncio.wait_for(self._pool_sweeper, timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
            self._pool_sweeper = None
        if self._pool is not None:
            self._pool.close_all()
        # 主动中止所有已跟踪的活动客户端连接(兼容全 Python 版本,不依赖 3.13+ abort_clients)
        self._abort_active_conns()
        if self._server is not None:
            srv = self._server
            self._server = None
            srv.close()  # 立即关掉监听 socket,释放 8899 端口(允许重新 bind)
            # ⚠ Python 3.13+/3.14:Server.wait_closed() 会等**所有活动连接**结束才返回。
            # 代理有长生命周期盲隧道(故意不加请求级超时),wait_closed() 会永挂 →
            # _shutdown_all 卡死并一直持有 _lifecycle_lock → 之后所有 enable/disable 全超时。
            # 3.13+ 提供 abort_clients() 强制中止活动连接;再给 wait_closed() 加超时兜底。
            if hasattr(srv, "abort_clients"):
                try:
                    srv.abort_clients()
                except Exception as e:
                    logger.debug("proxy abort_clients failed: %r", e)
            try:
                await asyncio.wait_for(srv.wait_closed(), timeout=3.0)
            except (asyncio.TimeoutError, Exception) as e:
                logger.debug("proxy wait_closed timed out/failed (ok, listener already closed): %r", e)
        conns = getattr(self, "_active_conns", None)
        if conns is not None:
            conns.clear()

    # ------------------------------------------------------------------
    # 单连接 handler
    # ------------------------------------------------------------------
    async def _on_client(self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
        peer = client_writer.get_extra_info("peername") or ("?", 0)
        # 每连接日志改 DEBUG:洪峰下同步写文件会阻塞事件循环、加剧断网。拦截事件仍记 INFO。
        logger.debug("proxy accept peer=%s", peer)
        conns = getattr(self, "_active_conns", None)
        if conns is not None:
            conns[client_writer] = ""
        try:
            async with self._sem:
                await self._handle_client(client_reader, client_writer, peer)
        except asyncio.CancelledError:
            raise
        except (ConnectionError, asyncio.IncompleteReadError, TimeoutError) as e:
            # 对端中途断开(关标签页/切页/网络抖动/WinError 64 网络名不再可用)是常态,
            # 不是本代理的故障。只记 DEBUG、不带堆栈,避免正常断连被刷成 ERROR 噪音。
            logger.debug("client connection dropped: peer=%s err=%r", peer, e)
        except Exception as e:
            logger.error("client handler failed: peer=%s err=%r", peer, e, exc_info=True)
        finally:
            if conns is not None:
                conns.pop(client_writer, None)
            await _safe_close(client_writer)

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        peer: tuple = ("?", 0),
    ) -> None:
        try:
            first_line = await _read_line(reader, timeout=10.0)
        except asyncio.TimeoutError:
            logger.warning("proxy: peer=%s closed without sending request line (timeout)", peer)
            return
        except asyncio.IncompleteReadError as e:
            # partial 里可能是 TLS ClientHello (0x16 0x03 0x0x)——浏览器把我们当 HTTPS 代理了
            partial = bytes(e.partial or b"")
            hint = ""
            if partial[:1] == b"\x16" and len(partial) >= 3 and partial[1:2] == b"\x03":
                hint = " (looks like TLS ClientHello — client tried to speak HTTPS directly to the HTTP proxy!)"
            logger.warning(
                "proxy: peer=%s closed mid-line partial=%r%s", peer, partial[:40], hint,
            )
            return
        try:
            line_text = first_line.decode("latin-1", errors="replace").strip()
            method, target, version = line_text.split(" ", 2)
        except ValueError:
            # 首字节是 0x16 → TLS
            if first_line[:1] == b"\x16":
                logger.warning(
                    "proxy: peer=%s sent TLS handshake directly (first byte 0x16); "
                    "browser sees us as HTTPS proxy, not HTTP proxy", peer,
                )
            else:
                logger.warning(
                    "proxy: peer=%s malformed request line %r", peer, first_line[:200],
                )
            return

        headers = await _read_headers(reader)

        if method.upper() == "CONNECT":
            logger.debug("proxy CONNECT %s (peer=%s)", target, peer)
            await self._handle_connect(reader, writer, target, headers)
        else:
            logger.debug("proxy %s %s (peer=%s)", method, target[:200], peer)
            await self._handle_plain_http(reader, writer, method, target, version, headers)

    # ------------------------------------------------------------------
    # CONNECT (HTTPS) 分支
    # ------------------------------------------------------------------
    async def _handle_connect(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        target: str,
        headers: list[tuple[str, str]],
    ) -> None:
        host, _, port = target.partition(":")
        port_num = int(port) if port.isdigit() else 443
        conns = getattr(self, "_active_conns", None)
        if conns is not None:
            conns[client_writer] = host

        # 规则匹配
        engine = self.loader.current()
        dom_result = engine.match_domain(host)
        if dom_result.blocked:
            logger.info(
                "BLOCK CONNECT host=%s reason=domain rule=%s (engine kw_url=%d kw_title=%d kw_body=%d)",
                host, dom_result.matched_pattern,
                len(engine.kw_url), len(engine.kw_title), len(engine.kw_body),
            )
            self._audit.log_http(
                url=f"https://{host}:{port_num}/", domain=host,
                matched_rule=dom_result.matched_pattern, blocked=True,
            )
            self._stats.bump(host, True)
            # MITM 接管 → 回我们的拦截页(而不是 403 关 CONNECT 让浏览器显示自己的错误页)。
            await self._mitm_block_connect(
                client_reader, client_writer, host, port_num, reason=reason_display("domain"),
            )
            return

        # 显式白名单(含临时放行):放行到底 —— **不 MITM、不扫关键词**,直接盲隧道直穿。
        # 否则一个既在扫描域名又命中关键词的站点(如 poki.com + 关键词 'poki'),即便临时放行
        # 了域名,仍会被关键词拦死。只有 reason=='allow'(命中白名单规则)才豁免;
        # reason=='default_allow'(没命中任何规则)仍按扫描域名逻辑走,不影响关键词扫描。
        if getattr(dom_result, "reason", "") == "allow":
            if PROXY_VERBOSE_CONNECT:
                logger.info("CONNECT host=%s:%s allow-listed → blind tunnel (no scan)", host, port_num)
            if self._should_log_domain(host):
                self._audit.log_http(
                    url=f"https://{host}:{port_num}/", domain=host, blocked=False, category="allow",
                )
            await self._blind_tunnel(client_reader, client_writer, host, port_num)
            return

        # 选择性 MITM:不在"扫描域名"集合内的主机一律盲隧道直穿(不解密、不破坏)。
        # 这是"不破网"的核心 —— 证书锁定应用 / 系统服务 / WebSocket / HTTP2/3-over-TCP
        # 全部端到端,不经我们解密。关键词扫描只对扫描域名生效。
        if not engine.should_mitm(host):
            if PROXY_VERBOSE_CONNECT:
                logger.info("CONNECT host=%s:%s mitm=False (not in scan set → blind tunnel)", host, port_num)
            else:
                logger.debug("TUNNEL CONNECT host=%s:%s (not in scan set)", host, port_num)
            # 审计:隧道不解密,但仍要把"访问了哪个域名"记下来 —— 这是浏览器域名捕获的
            # 权威点。系统代理开启后,浏览器把 hostname 交给代理(不再自己走 DNS),且本机
            # DNS 缓存会吞掉代理 getaddrinfo 的重复查询,导致 DNS server 只看到极少数域名。
            # 在 CONNECT 这里记一条,保证每次 HTTPS 访问的域名都被完整捕获(不受 DNS 缓存影响)。
            if self._should_log_domain(host):
                self._audit.log_http(
                    url=f"https://{host}:{port_num}/", domain=host, blocked=False, category="tunnel",
                )
            await self._blind_tunnel(client_reader, client_writer, host, port_num)
            return

        # 以下为扫描域名:MITM 解密 + 关键词扫描
        logger.info(
            "kwscan: MITM scan-domain host=%s:%s (kw_url=%d kw_title=%d kw_body=%d)",
            host, port_num, len(engine.kw_url), len(engine.kw_title), len(engine.kw_body),
        )
        if not await self._start_mitm(client_reader, client_writer, host):
            return
        # 现在 client_reader/writer 是明文 HTTP over TLS; 读一条或多条请求
        await self._serve_over_tls(client_reader, client_writer, host, port_num, https=True)

    async def _start_mitm(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        host: str,
    ) -> bool:
        """回 200 + 用叶证书与浏览器完成 TLS 握手,把 reader/writer 重绑到 TLS transport。
        成功返回 True(此后是明文 HTTP over TLS),失败返回 False(连接已不可用,调用方直接 return)。"""
        # 200 OK, 告诉浏览器隧道已建立
        await _write_all(client_writer, b"HTTP/1.1 200 Connection Established\r\n\r\n")

        # MITM: 代理侧用叶证书和浏览器 TLS 握手 (卸载到线程池避免阻塞事件循环)
        try:
            ssl_ctx = await asyncio.to_thread(build_mitm_ssl_context, host)
        except Exception as e:
            logger.warning("build MITM ctx for %s failed: %s", host, e)
            return False

        loop = asyncio.get_running_loop()
        transport = client_writer.transport
        # StreamWriter 在 3.14 上没有 get_protocol(), 从 transport 拿; 两处拿到的是同一个对象
        protocol = transport.get_protocol() if transport is not None else None
        if protocol is None:
            logger.error("MITM setup for %s failed: transport/protocol is None", host)
            return False
        # 从当前 StreamReader/Writer 提取底层 socket, 升级 TLS
        try:
            new_transport = await loop.start_tls(
                transport, protocol, ssl_ctx, server_side=True,
                ssl_handshake_timeout=5.0,
            )
        except (ssl.SSLError, asyncio.TimeoutError, ConnectionError) as e:
            logger.warning("TLS handshake with client failed for %s: %r", host, e)
            return False
        except Exception as e:
            logger.error(
                "TLS upgrade unexpected error for %s: %r", host, e, exc_info=True,
            )
            return False

        if new_transport is None:
            logger.warning("MITM start_tls returned None for %s", host)
            return False
        # 诊断:记录浏览器↔代理实际协商出的 ALPN。固定 http/1.1 后应为 'http/1.1';
        # 若为 'h2' 说明 ALPN 固定没生效(下面请求行会解析失败,见 _serve_over_tls 的 h2 检测)。
        try:
            _ssl_obj = new_transport.get_extra_info("ssl_object")
            _alpn = _ssl_obj.selected_alpn_protocol() if _ssl_obj else None
            logger.info("MITM TLS established host=%s alpn=%r", host, _alpn)
        except Exception as e:
            logger.debug("MITM TLS established host=%s (alpn introspect failed: %r)", host, e)
        # reader / writer 都要指向新的 TLS transport, 否则后续读的是旧的明文 FD
        client_writer._transport = new_transport  # type: ignore[attr-defined]
        try:
            client_reader._transport = new_transport  # type: ignore[attr-defined]
        except AttributeError:
            pass
        return True

    async def _mitm_block_connect(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        host: str,
        port_num: int,
        reason: str = "",
    ) -> None:
        """黑名单域名走 HTTPS 时:不再 403 关 CONNECT(浏览器只会显示自己的错误页),而是
        MITM 接管该域名的 TLS、读掉请求后回我们的拦截页(show_page/redirect/close_*)。
        与关键词拦截走同一渲染路径。MITM 起不来(CA 问题/证书锁定)→ 退回直接关闭。"""
        if not await self._start_mitm(client_reader, client_writer, host):
            return
        # 读掉浏览器的请求行 + 头(不转发上游),随即回拦截页
        try:
            await _read_line(client_reader, timeout=30.0)
            await _read_headers(client_reader)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError):
            pass
        await self._respond_block(client_writer, host, reason=reason)

    # ------------------------------------------------------------------
    # 盲隧道 (非扫描域名) —— 不解密, 双向字节流直穿
    # ------------------------------------------------------------------
    async def _open_upstream(
        self, host: str, port: int, *, ssl_ctx=None, prefer_ip: bool = True,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """连上游 —— 优先用我们自己的 DNS 缓存/解析器把 host 解析成 IP,再连 IP,
        **绕开 getaddrinfo 线程池**(代理洪峰下 getaddrinfo 会把事件循环饿死 → 断网)。
        解析不出(缓存/上游都失败)才回退到按主机名连(getaddrinfo,极少触发)。

        ``prefer_ip=False``:跳过自有解析,直接按主机名走 getaddrinfo —— 用于"单 IP 连不上"
        后的重试,让 OS 在完整 IP 列表里挑一个可用的(见 _forward_request 的 502 重试)。
        """
        ip = None
        if prefer_ip and self._dns_cache is not None and self._dns_resolver is not None:
            try:
                ip = await asyncio.wait_for(
                    resolve_host_ip(host, self._dns_cache, self._dns_resolver),
                    timeout=HTTP_CLIENT_TIMEOUT_SEC,
                )
            except (asyncio.TimeoutError, Exception):
                ip = None
        if ip:
            if ssl_ctx is not None:
                # MITM 上游:连 IP 但 SNI/证书校验仍按主机名
                return await asyncio.open_connection(ip, port, ssl=ssl_ctx, server_hostname=host)
            return await asyncio.open_connection(ip, port)
        # 回退:按主机名(走 getaddrinfo)
        if ssl_ctx is not None:
            return await asyncio.open_connection(host, port, ssl=ssl_ctx, server_hostname=host)
        return await asyncio.open_connection(host, port)

    async def _blind_tunnel(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        host: str,
        port: int,
    ) -> None:
        """CONNECT 盲隧道:直连真实服务器, 回 200 后双向 splice 原始字节。

        TLS 在浏览器与真实服务器之间端到端, 我们只搬运密文 → 证书锁定 / HTTP2 / HTTP3-
        over-TCP / WebSocket-over-TLS 全部正常。连接级超时只看护"建链", 建成后由 EOF /
        对端关闭收尾, 不强加请求级 10s 超时(否则长连接会被误杀)。
        """
        try:
            up_reader, up_writer = await asyncio.wait_for(
                self._open_upstream(host, port),
                timeout=HTTP_CLIENT_TIMEOUT_SEC,
            )
        except (asyncio.TimeoutError, OSError) as e:
            logger.debug("tunnel upstream connect to %s:%s failed: %s", host, port, e)
            await _write_all(client_writer, b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
            return

        try:
            client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await asyncio.wait_for(client_writer.drain(), timeout=HTTP_CLIENT_TIMEOUT_SEC)
        except (asyncio.TimeoutError, ConnectionError):
            await _safe_close(up_writer)
            return

        self._stats.bump(host, False)
        # 双向拷贝; 任一方向结束即整体收尾
        c2u = asyncio.create_task(self._pipe(client_reader, up_writer))
        u2c = asyncio.create_task(self._pipe(up_reader, client_writer))
        try:
            await asyncio.wait({c2u, u2c}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in (c2u, u2c):
                if not t.done():
                    t.cancel()
            await _safe_close(up_writer)

    def _should_log_domain(self, host: str, window: float = 30.0) -> bool:
        """域名审计去重:同一 host 在 window 秒内只放行一次记录。

        返回 True 表示应记审计。仅用于"放行/隧道"类高频事件去重;拦截事件不走这里。
        """
        now = time.time()
        last = self._domain_log_seen.get(host)
        if last is not None and (now - last) < window:
            return False
        self._domain_log_seen[host] = now
        if len(self._domain_log_seen) > 4096:
            cutoff = now - window
            self._domain_log_seen = {k: v for k, v in self._domain_log_seen.items() if v >= cutoff}
        return True

    @staticmethod
    async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """把 reader 的字节不断写到 writer, 直到 EOF / 连接断开。"""
        try:
            while True:
                chunk = await reader.read(NON_HTML_STREAM_CHUNK)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError, OSError):
            pass
        except asyncio.CancelledError:
            raise

    # ------------------------------------------------------------------
    # 明文 HTTP (绝对 URI 或 via Host header)
    # ------------------------------------------------------------------
    async def _handle_plain_http(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        method: str,
        target: str,
        version: str,
        headers: list[tuple[str, str]],
    ) -> None:
        if target.startswith("http://"):
            u = urlsplit(target)
            host = u.hostname or ""
            port_num = u.port or 80
            path = u.path or "/"
            if u.query:
                path += "?" + u.query
        else:
            host_hdr = _get_header(headers, "Host") or ""
            host, _, p = host_hdr.partition(":")
            port_num = int(p) if p.isdigit() else 80
            path = target
        conns = getattr(self, "_active_conns", None)
        if conns is not None:
            conns[client_writer] = host

        if (await self._maybe_handle_virtual_endpoint(client_writer, host, path, https=False)) is not None:
            return

        # 规则检查 + forwarding(HTTP over plain TCP)
        engine = self.loader.current()
        logger.debug(
            "plain HTTP %s %s host=%s (engine kw_url=%d kw_title=%d kw_body=%d block=%d allow=%d)",
            method, path[:100], host,
            len(engine.kw_url), len(engine.kw_title), len(engine.kw_body),
            len(engine.block_exact) + len(engine.block_suffix) + len(engine.block_regex),
            len(engine.allow_exact) + len(engine.allow_suffix) + len(engine.allow_regex),
        )
        dom_result = engine.match_domain(host)
        if dom_result.blocked:
            logger.info(
                "BLOCK plain host=%s reason=domain rule=%s", host, dom_result.matched_pattern,
            )
            self._audit.log_http(
                url=f"http://{host}:{port_num}{path}",
                domain=host, matched_rule=dom_result.matched_pattern, blocked=True,
            )
            self._stats.bump(host, True)
            await self._respond_block(client_writer, host, reason=reason_display("domain"))
            return

        # 路径黑名单(域名+路径前缀):明文 HTTP 的 path 直接可见,无需 MITM。
        blk = engine.match_block_request(host, path)
        if blk.blocked:
            logger.info(
                "BLOCK plain host=%s reason=path rule=%s path=%s",
                host, blk.matched_pattern, path[:100],
            )
            self._audit.log_http(
                url=f"http://{host}:{port_num}{path}", domain=host,
                matched_rule=blk.matched_pattern, blocked=True,
            )
            self._stats.bump(host, True)
            await self._respond_block(client_writer, host, reason=reason_display("path"))
            return

        # 关键词扫描只对扫描域名生效(选择性 MITM 一致策略;非扫描域名仅做域名级 block)。
        # 显式白名单(含临时放行)→ 跳过关键词扫描,直接透传(与 CONNECT 分支一致)。
        scan = (getattr(dom_result, "reason", "") != "allow") and engine.should_mitm(host) and engine.should_scan_request(host, path)
        if scan:
            # URL 关键词 —— 高精度扫描(噪参过滤 + 解码 + 词边界 + 排除词 + audit 影子模式)
            if hasattr(engine, "scan_url"):
                dec = engine.scan_url(f"http://{host}{path}")
                if dec.blocked:
                    logger.info(
                        "BLOCK plain host=%s reason=url_keyword kw=%r path=%s",
                        host, dec.matched_keyword, path[:100],
                    )
                    self._audit.log_http(
                        url=f"http://{host}:{port_num}{path}", domain=host,
                        matched_keyword=dec.matched_keyword, blocked=True,
                        extras={"hit_scope": dec.hit_scope, "score": dec.score, "snippet": dec.snippet[:120]},
                    )
                    self._stats.bump(host, True)
                    await self._respond_block(client_writer, host, reason=reason_display("url_keyword", dec.matched_keyword))
                    return
                if dec.audit_only:
                    self._audit.log_http(
                        url=f"http://{host}:{port_num}{path}", domain=host,
                        matched_keyword=dec.matched_keyword, blocked=False, category="keyword_audit",
                        extras={"hit_scope": dec.hit_scope, "score": dec.score, "snippet": dec.snippet[:120]},
                    )
            else:
                kw = _match_url_keyword_both(engine, f"http://{host}{path}")
                if kw.blocked:
                    logger.info(
                        "BLOCK plain host=%s reason=url_keyword kw=%r path=%s",
                        host, kw.matched_keyword, path[:100],
                    )
                    self._audit.log_http(
                        url=f"http://{host}:{port_num}{path}", domain=host,
                        matched_keyword=kw.matched_keyword, blocked=True,
                    )
                    self._stats.bump(host, True)
                    await self._respond_block(client_writer, host, reason=reason_display("url_keyword", kw.matched_keyword))
                    return

        # 路径黑名单 host 的前缀(供 SPA 注入哨兵)。命中路径的请求已在上面被拦,这里是
        # 该 host 上未被拦的路径 → 注入哨兵,拦截前端路由后续切到被拦路径。
        blk_paths = engine.block_paths_for_host(host)
        # 非扫描域名 且 无路径注入需求时走透传,_relay_response 不会记审计 —— 在此补记一条,
        # 保证明文 HTTP 的域名也被完整捕获(扫描域名则由 _relay_response 成功路径记录)。
        if not scan and not blk_paths and self._should_log_domain(host):
            self._audit.log_http(
                url=f"http://{host}:{port_num}{path}", domain=host, blocked=False, category="tunnel",
            )
        await self._forward_request(
            client_reader, client_writer,
            method=method, path=path, version=version, headers=headers,
            host=host, port=port_num, https=False, scan=scan, block_paths=blk_paths,
        )
        self._stats.bump(host, False)

    # ------------------------------------------------------------------
    # TLS 内的 HTTP 请求处理
    # ------------------------------------------------------------------
    async def _serve_over_tls(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        port: int,
        https: bool,
    ) -> None:
        # HTTP/1.1 keep-alive 循环:在同一条 MITM TLS 连接上**连续处理多个请求**,而不是
        # 一请求一关。以前每个子资源都强制 Connection: close → 浏览器为每个资源重开 CONNECT
        # + 重做(浏览器↔代理 + 代理↔上游)双 TLS 握手,这是扫描域名变慢的主因。续用条件:
        # 响应自带明确边界(Content-Length / chunked)且无错误且浏览器未要求 close;EOF 定界
        # 的响应(只能靠关连接定界)必须收尾。上游侧仍单次(Connection: close),靠共享
        # SSLContext 的 TLS 会话复用降低上游再握手成本;上游连接池化留作后续阶段。
        served = 0
        while served < PROXY_KEEPALIVE_MAX_REQUESTS:
            # 首个请求握手后浏览器立即发;后续请求之间允许空闲到 PROXY_KEEPALIVE_IDLE_SEC。
            try:
                line = await _read_line(reader, timeout=PROXY_KEEPALIVE_IDLE_SEC)
            except (asyncio.TimeoutError, asyncio.IncompleteReadError):
                return  # 空闲超时 / 连接已关 → 正常收尾该连接
            try:
                text = line.decode("latin-1", errors="replace").strip()
                method, path, version = text.split(" ", 2)
            except ValueError:
                # 诊断:区分"客户端在 MITM 后讲 HTTP/2(二进制帧)"与普通畸形行。h2 连接前导是
                # "PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"。ALPN 固定 http/1.1 后理论上不会出现;一旦出现
                # 即 set_alpn_protocols 没生效,本解析器(仅 HTTP/1.1)无法处理 → 流量等于绕过扫描。
                if line[:4] == b"PRI " or line[:1] == b"\x00":
                    logger.warning(
                        "MITM: client spoke HTTP/2 after TLS (alpn likely h2) host=%s — parser is "
                        "HTTP/1.1 only, dropping. ALPN pin should prevent this; if seen, "
                        "set_alpn_protocols didn't take.", host,
                    )
                else:
                    logger.warning("MITM: malformed request line host=%s line=%r", host, line[:80])
                return
            try:
                headers = await _read_headers(reader)
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
                return

            _ve_res = await self._maybe_handle_virtual_endpoint(writer, host, path, https=https)
            if _ve_res is True:
                served += 1
                continue
            if _ve_res is False:
                return

            engine = self.loader.current()
            url = f"https://{host}{path}"

            # 每次 keep-alive 请求均按最新规则引擎重新裁决:
            # - 白名单(含临时放行)优先豁免路径黑名单、关键词扫描与 JS 注入;
            # - 若规则热更新后该域名新入黑名单,立即返回拦截页并关闭连接。
            if engine.is_allowed(host):
                scan = False
                blk_paths: list[str] = []
            else:
                dom_result = engine.match_domain(host)
                if dom_result.blocked:
                    logger.info(
                        "BLOCK MITM keep-alive host=%s reason=domain rule=%s path=%s",
                        host, dom_result.matched_pattern, path[:100],
                    )
                    self._audit.log_http(url=url, domain=host, matched_rule=dom_result.matched_pattern, blocked=True)
                    self._stats.bump(host, True)
                    await self._respond_block(writer, host, reason=reason_display("domain"))
                    return  # 拦截即结束本连接

                # 路径黑名单(域名+路径前缀):独立于关键词扫描范围,只要 host 被 MITM 就先查。
                blk = engine.match_block_request(host, path)
                if blk.blocked:
                    logger.info(
                        "BLOCK MITM host=%s reason=path rule=%s path=%s",
                        host, blk.matched_pattern, path[:100],
                    )
                    self._audit.log_http(url=url, domain=host, matched_rule=blk.matched_pattern, blocked=True)
                    self._stats.bump(host, True)
                    await self._respond_block(writer, host, reason=reason_display("path"))
                    return  # 拦截即结束本连接

                scan = engine.should_scan_request(host, path)
                # 该 host 的路径黑名单前缀(供 SPA 注入哨兵);未命中路径的请求仍需注入,
                # 以便前端路由后续切到被拦路径时能在浏览器里拦下。
                blk_paths = engine.block_paths_for_host(host)
            logger.debug(
                "MITM request %s %s host=%s scan=%s block_paths=%d (engine kw_url=%d kw_title=%d kw_body=%d)",
                method, path[:100], host, scan, len(blk_paths),
                len(engine.kw_url), len(engine.kw_title), len(engine.kw_body),
            )
            if scan:
                if hasattr(engine, "scan_url"):
                    dec = engine.scan_url(url)
                    if dec.blocked:
                        logger.info(
                            "BLOCK MITM host=%s reason=url_keyword kw=%r path=%s",
                            host, dec.matched_keyword, path[:100],
                        )
                        self._audit.log_http(
                            url=url, domain=host, matched_keyword=dec.matched_keyword, blocked=True,
                            extras={"hit_scope": dec.hit_scope, "score": dec.score, "snippet": dec.snippet[:120]},
                        )
                        self._stats.bump(host, True)
                        await self._respond_block(writer, host, reason=reason_display("url_keyword", dec.matched_keyword))
                        return  # 拦截即结束本连接
                    if dec.audit_only:
                        self._audit.log_http(
                            url=url, domain=host, matched_keyword=dec.matched_keyword,
                            blocked=False, category="keyword_audit",
                            extras={"hit_scope": dec.hit_scope, "score": dec.score, "snippet": dec.snippet[:120]},
                        )
                else:
                    kw = _match_url_keyword_both(engine, url)
                    if kw.blocked:
                        logger.info(
                            "BLOCK MITM host=%s reason=url_keyword kw=%r path=%s",
                            host, kw.matched_keyword, path[:100],
                        )
                        self._audit.log_http(url=url, domain=host, matched_keyword=kw.matched_keyword, blocked=True)
                        self._stats.bump(host, True)
                        await self._respond_block(writer, host, reason=reason_display("url_keyword", kw.matched_keyword))
                        return  # 拦截即结束本连接

            try:
                keep = await self._forward_request(
                    reader, writer, method=method, path=path, version=version, headers=headers,
                    host=host, port=port, https=https, scan=scan, block_paths=blk_paths,
                )
            except (ConnectionError, asyncio.IncompleteReadError, asyncio.TimeoutError, OSError) as e:
                logger.debug("MITM forward failed host=%s path=%s: %r", host, path[:80], e)
                return
            self._stats.bump(host, False)
            served += 1

            # 浏览器请求自己声明 close(或 HTTP/1.0 未显式 keep-alive)→ 收尾;响应不可
            # keep-alive(EOF 定界 / 错误 / 罕见兜底路径)→ 收尾。否则继续复用本连接。
            if not keep or _client_wants_close(headers, version):
                return

    # ------------------------------------------------------------------
    # 请求转发 + 响应处理(关键词扫描 / JS 注入)
    # ------------------------------------------------------------------
    async def _forward_request(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        method: str, path: str, version: str,
        headers: list[tuple[str, str]],
        host: str, port: int, https: bool, scan: bool = True,
        block_paths: list[str] | None = None,
    ) -> bool:
        """转发一条请求并回传响应。返回 ``True`` 表示浏览器↔代理这条连接可被 keep-alive
        复用(响应自带 Content-Length/chunked 边界、无错误);``False`` 表示必须收尾该连接。

        上游侧:幂等安全方法(GET/HEAD/OPTIONS/TRACE)优先复用连接池里的热连接、发
        ``Connection: keep-alive``、干净读完后还池 —— 消掉每子资源对真实服务器的互联网 TLS
        握手(扫描域名 felt 慢的大头)。非幂等方法 / 池关闭 → 每次新建 + ``Connection: close``。
        """
        up_ssl = self._upstream_ctx if https else None
        upgrade_hdr = (_get_header(headers, "Upgrade") or "").strip().lower()
        is_ws_upgrade = upgrade_hdr == "websocket"
        pool = self._pool
        pool_eligible = (pool is not None) and (not is_ws_upgrade) and (method.upper() in _SAFE_METHODS)

        # 上游连接(经 _open_upstream 在环内解析,绕开 getaddrinfo 线程池)。我们的解析器只挑
        # **一个** IP;失败时用主机名经 getaddrinfo 让 OS 换一个可用 IP 再试一次(穷人版 Happy-Eyeballs)。
        async def _connect_fresh():
            try:
                return await asyncio.wait_for(
                    self._open_upstream(host, port, ssl_ctx=up_ssl, prefer_ip=True),
                    timeout=HTTP_CLIENT_TIMEOUT_SEC,
                )
            except (asyncio.TimeoutError, OSError, ssl.SSLError) as e:
                logger.info("upstream IP connect failed host=%s:%s: %r — retry by hostname", host, port, e)
                return await asyncio.wait_for(
                    self._open_upstream(host, port, ssl_ctx=up_ssl, prefer_ip=False),
                    timeout=HTTP_CLIENT_TIMEOUT_SEC,
                )

        # 读请求体(如有)+ 预组上游请求字节(陈旧重试时要原样重发,故先组好)
        body = await _read_request_body(client_reader, headers, timeout=HTTP_CLIENT_TIMEOUT_SEC)
        if is_ws_upgrade:
            out_headers = [(k, v) for k, v in headers if k.lower() not in ("proxy-connection", "keep-alive")]
        else:
            out_headers = _filter_hop_headers(headers)
            out_headers = [(k, v) for k, v in out_headers if k.lower() != "connection"]
            # 池化(安全方法)→ keep-alive 复用上游;否则用完即关。
            out_headers.append(("Connection", "keep-alive" if pool_eligible else "close"))
        # 扫描域名:把 Accept-Encoding 收敛为我们能解的 gzip/deflate(去掉 br/zstd)。否则源站回
        # zstd(浏览器默认带,微软系站点常用)我们解不开 → 在压缩字节上注入出乱码 / 只能放弃扫描。
        # 透传域名(scan=False)不动 Accept-Encoding —— 反正不碰 body,原样直穿最省事。
        # 但路径黑名单 host(scan=False + block_paths)也要注入 JS → 同样需能解压,故一并收敛。
        if scan or block_paths:
            out_headers = [(k, v) for k, v in out_headers if k.lower() != "accept-encoding"]
            out_headers.append(("Accept-Encoding", "gzip, deflate"))
        if not _get_header(out_headers, "Host"):
            out_headers.insert(0, ("Host", f"{host}:{port}" if (port not in (80, 443)) else host))
        req_line = f"{method} {path} {version}\r\n".encode("latin-1")
        hdr_bytes = b"".join(f"{k}: {v}\r\n".encode("latin-1", errors="replace") for k, v in out_headers)
        wire = req_line + hdr_bytes + b"\r\n" + (body or b"")

        up_reader = up_writer = None
        used_pool = False
        try:
            # 取连接:安全方法先试池,否则新建
            if pool_eligible:
                popped = pool.acquire(host, port, https)
                if popped is not None:
                    up_reader, up_writer = popped
                    used_pool = True
            if up_reader is None:
                try:
                    up_reader, up_writer = await _connect_fresh()
                except (asyncio.TimeoutError, OSError, ssl.SSLError) as e:
                    logger.warning("upstream connect to %s:%s failed: %r", host, port, e)
                    await _write_all(client_writer, b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
                    return False

            # 发请求 + 读状态行 —— 这是池连接"陈旧检测点":必须在给浏览器写任何字节之前。
            status_line = await self._send_and_read_status(up_reader, up_writer, wire)
            if status_line is None and used_pool:
                # 复用的池连接被服务端悄悄关闭 → 透明换新连接重发(仅安全方法走到这,无重复提交)。
                await _safe_close(up_writer)
                up_reader = up_writer = None
                used_pool = False
                try:
                    up_reader, up_writer = await _connect_fresh()
                except (asyncio.TimeoutError, OSError, ssl.SSLError) as e:
                    logger.warning("upstream reconnect to %s:%s failed: %r", host, port, e)
                    await _write_all(client_writer, b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
                    return False
                status_line = await self._send_and_read_status(up_reader, up_writer, wire)
            if status_line is None:
                await _write_all(client_writer, b"HTTP/1.1 504 Gateway Timeout\r\nConnection: close\r\n\r\n")
                return False

            # 转发响应(状态行已读,传入避免二次读)。返回浏览器侧能否 keep-alive。
            browser_keep = await self._relay_response(
                up_reader, client_writer, host=host, path=path, https=https, scan=scan,
                status_line=status_line, block_paths=block_paths,
                method=method, client_reader=client_reader, up_writer=up_writer,
            )

            # browser_keep=True ⟺ 上游响应有明确边界且被干净读完 → 上游连接也可安全复用。
            # 再确认连接仍活(未 EOF / 未在关)→ 还池;否则关。非安全方法永不还池。
            if (pool_eligible and browser_keep and up_writer is not None
                    and not up_writer.is_closing() and not up_reader.at_eof()):
                pool.release(host, port, https, up_reader, up_writer)
                up_writer = None  # 已交还池,finally 不再关
            return browser_keep
        finally:
            if up_writer is not None:
                await _safe_close(up_writer)

    async def _send_and_read_status(
        self, up_reader: asyncio.StreamReader, up_writer: asyncio.StreamWriter, wire: bytes,
    ) -> Optional[bytes]:
        """把请求字节写到上游并读回状态行。成功返回状态行;写/读失败(含池连接陈旧的 EOF)
        返回 None —— 调用方据 ``used_pool`` 决定是换新连接重发还是 502/504。"""
        try:
            up_writer.write(wire)
            await asyncio.wait_for(up_writer.drain(), timeout=HTTP_CLIENT_TIMEOUT_SEC)
            return await asyncio.wait_for(up_reader.readuntil(b"\n"), timeout=HTTP_CLIENT_TIMEOUT_SEC)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
            return None

    async def _relay_response(
        self,
        up_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        host: str, path: str, https: bool, scan: bool = True,
        status_line: Optional[bytes] = None,
        block_paths: list[str] | None = None,
        method: str = "GET",
        client_reader: Optional[asyncio.StreamReader] = None,
        up_writer: Optional[asyncio.StreamWriter] = None,
    ) -> bool:
        """把上游响应转回浏览器。返回 ``True``＝浏览器侧这条连接可 keep-alive 续用(响应
        有明确边界、无错误);``False``＝必须收尾(EOF 定界 / 错误 / 罕见兜底透传路径)。

        ``status_line`` 已由调用方预读(上游连接池的陈旧检测点在发请求后立即读状态行)→ 此处
        不再重读;为 None 时按旧路径自行读取。
        """
        # 读响应 status line + headers
        if status_line is None:
            try:
                status_line = await asyncio.wait_for(up_reader.readuntil(b"\n"), timeout=HTTP_CLIENT_TIMEOUT_SEC)
            except (asyncio.TimeoutError, asyncio.IncompleteReadError):
                await _write_all(client_writer, b"HTTP/1.1 504 Gateway Timeout\r\nConnection: close\r\n\r\n")
                return False
        resp_headers = await _read_headers(up_reader, timeout=HTTP_CLIENT_TIMEOUT_SEC)
        status_code = _parse_status_code(status_line)

        # WebSocket 101 Switching Protocols: 保留 Upgrade/Connection 并进入双向透传
        if status_code == 101:
            client_writer.write(status_line)
            for k, v in resp_headers:
                client_writer.write(f"{k}: {v}\r\n".encode("latin-1", errors="replace"))
            client_writer.write(b"\r\n")
            try:
                await asyncio.wait_for(client_writer.drain(), timeout=HTTP_CLIENT_TIMEOUT_SEC)
            except (asyncio.TimeoutError, ConnectionError):
                return False
            if client_reader is not None and up_writer is not None:
                c2u = asyncio.create_task(self._pipe(client_reader, up_writer))
                u2c = asyncio.create_task(self._pipe(up_reader, client_writer))
                try:
                    await asyncio.wait({c2u, u2c}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for t in (c2u, u2c):
                        if not t.done():
                            t.cancel()
            return False

        # RFC 9112 无正文响应(HEAD / 1xx / 204 / 304):绝不等待响应体,也绝不注入 HTML
        if method.upper() == "HEAD" or status_code in (204, 304) or (100 <= status_code < 200):
            out_headers = _filter_hop_headers(resp_headers)
            out_headers = [(k, v) for k, v in out_headers if k.lower() != "connection"]
            out_headers.append(("Connection", "keep-alive"))
            client_writer.write(status_line)
            for k, v in out_headers:
                client_writer.write(f"{k}: {v}\r\n".encode("latin-1", errors="replace"))
            client_writer.write(b"\r\n")
            try:
                await asyncio.wait_for(client_writer.drain(), timeout=HTTP_CLIENT_TIMEOUT_SEC)
            except (asyncio.TimeoutError, ConnectionError):
                return False
            return True

        content_type = (_get_header(resp_headers, "Content-Type") or "").lower()
        content_encoding = (_get_header(resp_headers, "Content-Encoding") or "").lower()

        is_redirect = status_code in (301, 302, 303, 307, 308)
        is_html = ("text/html" in content_type) and (not is_redirect)
        # 需要缓冲 HTML 做改写的条件:扫描域名(关键词) 或 路径黑名单 host(注入 SPA 哨兵)。
        want_inject = bool(scan) or bool(block_paths)

        # 非 HTML → 流式透传(含压缩, 不解压)。
        # 既非扫描域名又无路径黑名单(want_inject=False)也走透传:不缓冲、不解压、不改写。
        if not is_html or not want_inject:
            if scan and not is_html:
                logger.debug(
                    "kwscan: SKIP not-html host=%s path=%s ct=%r ce=%r",
                    host, path[:80], content_type or "(none)", content_encoding or "(none)",
                )
            out_headers = _filter_hop_headers(resp_headers)
            out_headers = [(k, v) for k, v in out_headers if k.lower() != "connection"]
            te = (_get_header(resp_headers, "Transfer-Encoding") or "").lower()
            cl = _get_header(resp_headers, "Content-Length")
            if "chunked" in te:
                out_headers.append(("Transfer-Encoding", "chunked"))
            keep = ("chunked" in te) or (cl is not None and cl.strip().isdigit())
            out_headers.append(("Connection", "keep-alive" if keep else "close"))
            client_writer.write(status_line)
            for k, v in out_headers:
                client_writer.write(f"{k}: {v}\r\n".encode("latin-1", errors="replace"))
            client_writer.write(b"\r\n")
            await self._stream_body(up_reader, client_writer, headers=resp_headers)
            return keep

        # HTML → 缓冲上限 512KB, (可能解压后) 做关键词扫描 + JS 注入。
        raw, complete = await _read_body_capped(up_reader, resp_headers, max_bytes=HTML_SCAN_MAX_BYTES)
        if not complete:
            # 超大 HTML:**绝不**在截断字节上解压/注入。
            # 若上游自带明确 Content-Length, 精确透传剩余字节以保持 keep-alive, 不再用 EOF 阻塞。
            logger.info(
                "relay: HTML too large to buffer host=%s path=%s ce=%r — pass-through",
                host, path[:80], content_encoding or "(none)",
            )
            out_headers = _filter_hop_headers(resp_headers)
            out_headers = [(k, v) for k, v in out_headers if k.lower() != "connection"]
            te = (_get_header(resp_headers, "Transfer-Encoding") or "").lower()
            cl = _get_header(resp_headers, "Content-Length")
            has_cl = (cl is not None and cl.strip().isdigit() and "chunked" not in te)
            if "chunked" in te:
                out_headers.append(("Transfer-Encoding", "chunked"))
            out_headers.append(("Connection", "keep-alive" if has_cl else "close"))
            client_writer.write(status_line)
            for k, v in out_headers:
                client_writer.write(f"{k}: {v}\r\n".encode("latin-1", errors="replace"))
            client_writer.write(b"\r\n")
            client_writer.write(raw)
            try:
                await asyncio.wait_for(client_writer.drain(), timeout=HTTP_CLIENT_TIMEOUT_SEC)
            except (asyncio.TimeoutError, ConnectionError):
                return False
            if has_cl:
                remaining = max(0, int(cl.strip()) - len(raw))
                while remaining > 0:
                    try:
                        chunk = await asyncio.wait_for(
                            up_reader.read(min(NON_HTML_STREAM_CHUNK, remaining)),
                            timeout=STREAM_IDLE_TIMEOUT_SEC,
                        )
                    except (asyncio.TimeoutError, ConnectionError, OSError):
                        return False
                    if not chunk:
                        return False
                    client_writer.write(chunk)
                    remaining -= len(chunk)
                    try:
                        await client_writer.drain()
                    except (ConnectionError, OSError):
                        return False
                return True
            await self._pipe(up_reader, client_writer)
            return False

        # 完整读到 body：chunked 需先去框,再交给扫描/注入(与 Content-Length 路径统一为明文整体)
        body = _dechunk(raw) if "chunked" in (_get_header(resp_headers, "Transfer-Encoding") or "").lower() else raw
        decoded_body, decompressed = _decompress_body(body, content_encoding)

        # 解压失败(未知编码如 zstd、br 模块缺失、或流损坏):**绝不**在压缩字节上注入,否则把
        # 乱码当 HTML 回吐 → 浏览器无法解码 → 白屏/排版乱(实机:MSN 走 zstd)。原样透传整段
        # body(此处已完整去框),用 Content-Length 重发并保留原 Content-Encoding,浏览器自行解码。
        # 注:已对扫描域名请求把 Accept-Encoding 收敛为 gzip/deflate,正常不会走到这;此处是兜底。
        if content_encoding and not decompressed:
            logger.info(
                "relay: HTML decompress-failed host=%s ce=%r body=%d — pass-through unmodified (no scan/inject)",
                host, content_encoding, len(body),
            )
            out_headers = _filter_hop_headers(resp_headers)
            drop = {"connection", "content-length"}
            out_headers = [(k, v) for k, v in out_headers if k.lower() not in drop]
            out_headers.append(("Content-Length", str(len(body))))
            out_headers.append(("Connection", "close"))
            client_writer.write(status_line)
            for k, v in out_headers:
                client_writer.write(f"{k}: {v}\r\n".encode("latin-1", errors="replace"))
            client_writer.write(b"\r\n")
            client_writer.write(body)
            try:
                await asyncio.wait_for(client_writer.drain(), timeout=HTTP_CLIENT_TIMEOUT_SEC)
            except (asyncio.TimeoutError, ConnectionError):
                pass
            # 罕见兜底(zstd 等解不开),保守收尾,不参与 keep-alive。
            return False

        engine = self.loader.current()
        charset = _guess_charset(decoded_body, content_type)
        title = _extract_title(decoded_body, charset=charset)

        logger.debug(
            "kwscan: scanning host=%s path=%s ct=%r ce=%r body=%d decompressed=%s decoded=%d charset=%s title=%r",
            host, path[:60], content_type, content_encoding or "(none)", len(body),
            decompressed, len(decoded_body), charset, title[:80],
        )

        # 关键词拦截仅对扫描域名生效(scan=True)。路径黑名单 host(scan=False)只注入路径
        # 哨兵、不做标题/正文关键词判定 —— 它不是扫描域名,套关键词会改变选择性 MITM 语义。
        if scan:
            body_text = decoded_body.decode(charset, errors="replace")
            if hasattr(engine, "scan_html_document"):
                dec = engine.scan_html_document(host, path, body_text, title=title)
                if dec.blocked:
                    logger.info(
                        "BLOCK relay host=%s scope=%s score=%d kw=%r path=%s",
                        host, dec.hit_scope, dec.score, dec.matched_keyword, path[:100],
                    )
                    if getattr(self, "_audit", None) is not None:
                        self._audit.log_http(
                            url=("https" if https else "http") + f"://{host}{path}",
                            domain=host, title=title,
                            matched_keyword=dec.matched_keyword, blocked=True,
                            extras={"hit_scope": dec.hit_scope, "score": dec.score, "snippet": dec.snippet[:120]},
                        )
                    if getattr(self, "_stats", None) is not None:
                        self._stats.bump(host, True)
                    reason_key = "title_keyword" if dec.hit_scope == "title" else "body_keyword"
                    await self._respond_block(client_writer, host, reason=reason_display(reason_key, dec.matched_keyword))
                    return False
                if dec.audit_only and getattr(self, "_audit", None) is not None:
                    self._audit.log_http(
                        url=("https" if https else "http") + f"://{host}{path}",
                        domain=host, title=title,
                        matched_keyword=dec.matched_keyword, blocked=False, category="keyword_audit",
                        extras={"hit_scope": dec.hit_scope, "score": dec.score, "snippet": dec.snippet[:120]},
                    )
            else:
                # 兼容旧版或测试打桩的轻量 Engine
                title_hit = engine.match_title_keyword(title) if title else None
                if title_hit and title_hit.blocked:
                    if getattr(self, "_audit", None) is not None:
                        self._audit.log_http(
                            url=("https" if https else "http") + f"://{host}{path}",
                            domain=host, title=title,
                            matched_keyword=title_hit.matched_keyword, blocked=True,
                        )
                    if getattr(self, "_stats", None) is not None:
                        self._stats.bump(host, True)
                    await self._respond_block(client_writer, host, reason=reason_display("title_keyword", title_hit.matched_keyword))
                    return False
                body_hit = engine.match_body_keyword(body_text)
                if body_hit.blocked:
                    if getattr(self, "_audit", None) is not None:
                        self._audit.log_http(
                            url=("https" if https else "http") + f"://{host}{path}",
                            domain=host, title=title,
                            matched_keyword=body_hit.matched_keyword, blocked=True,
                        )
                    if getattr(self, "_stats", None) is not None:
                        self._stats.bump(host, True)
                    await self._respond_block(client_writer, host, reason=reason_display("body_keyword", body_hit.matched_keyword))
                    return False

        # JS 注入 —— 透传/追加 CSP Nonce + 精准 <head ...> 插入 + 结构化规则。
        fallback_nonce = secrets.token_urlsafe(12)
        active_nonce = ""
        rewritten_headers: list[tuple[str, str]] = []
        drop = {"content-length", "connection"}
        if decompressed:
            drop.add("content-encoding")
        for k, v in _filter_hop_headers(resp_headers):
            kl = k.lower()
            if kl in drop:
                continue
            if kl == "content-security-policy":
                new_csp, used_nonce = rewrite_csp_header(v, fallback_nonce)
                if used_nonce and not active_nonce:
                    active_nonce = used_nonce
                rewritten_headers.append((k, new_csp))
            else:
                rewritten_headers.append((k, v))

        title_kws = list(getattr(engine, "kw_title", ()) or ()) if scan else []
        body_kws = list(getattr(engine, "kw_body", ()) or ()) if scan else []
        url_kws = list(getattr(engine, "kw_url", ()) or ()) if scan else []
        script = render_monitor_script(
            title_kws, body_kws,
            report_url=getattr(self, "report_url", "/__netguard_report"),
            block_url=getattr(self, "block_url", "/__netguard_blocked"),
            block_paths=list(block_paths or []),
            url_keywords=url_kws,
        )
        new_body = inject_into_html(decoded_body, script, charset, nonce=active_nonce)

        rewritten_headers.append(("Content-Length", str(len(new_body))))
        rewritten_headers.append(("Connection", "keep-alive"))

        client_writer.write(status_line)
        for k, v in rewritten_headers:
            client_writer.write(f"{k}: {v}\r\n".encode("latin-1", errors="replace"))
        client_writer.write(b"\r\n")
        client_writer.write(new_body)
        try:
            await asyncio.wait_for(client_writer.drain(), timeout=HTTP_CLIENT_TIMEOUT_SEC)
        except (asyncio.TimeoutError, ConnectionError):
            pass

        if getattr(self, "_audit", None) is not None:
            self._audit.log_http(
                url=("https" if https else "http") + f"://{host}{path}",
                domain=host, title=title, blocked=False,
            )
        return True

    async def _maybe_handle_virtual_endpoint(
        self,
        writer: asyncio.StreamWriter,
        host: str,
        path: str,
        https: bool,
    ) -> Optional[bool]:
        """就地拦截同源虚拟上报/拦截端点 (/__netguard_report, /__netguard_blocked, /__netguard/close_browser)。

        返回值: None=非虚拟端点; True=已处理并保持 keep-alive(204); False=已处理并需关闭连接。
        """
        clean_path, _, query = (path or "/").partition("?")
        if clean_path not in (
            "/__netguard_report",
            "/__netguard_v2_report",
            "/__netguard_blocked",
            "/__netguard_v2_blocked",
            "/__netguard/close_browser",
        ):
            return None

        raw_qs = parse_qs(query, keep_blank_values=True)
        params = {k: (vs[0] if vs else "") for k, vs in raw_qs.items()}
        conn_hdr = "keep-alive" if https else "close"

        if clean_path == "/__netguard/close_browser":
            try:
                from ..blockpage.server import _special_callbacks
                cb = _special_callbacks.get("/__netguard/close_browser")
                if cb:
                    cb(params)
            except Exception as e:
                logger.debug("close_browser callback error: %r", e)
            await _write_all(writer, f"HTTP/1.1 204 No Content\r\nCache-Control: no-store\r\nContent-Length: 0\r\nConnection: {conn_hdr}\r\n\r\n".encode("ascii"))
            return https

        if clean_path in ("/__netguard_report", "/__netguard_v2_report"):
            is_audit_only = params.get("audit") == "1"
            kw = params.get("kw", "")
            scope = params.get("scope", "")
            rep_url = params.get("url", "") or (("https" if https else "http") + f"://{host}{path}")
            extras = {}
            if scope:
                extras["hit_scope"] = scope
            if params.get("score"):
                extras["score"] = params.get("score", "")
            if params.get("snippet"):
                extras["snippet"] = params.get("snippet", "")[:120]
            if getattr(self, "_audit", None) is not None:
                self._audit.log_http(
                    url=rep_url, domain=host, title=kw,
                    matched_keyword=kw, blocked=not is_audit_only,
                    category="keyword_audit" if is_audit_only else "js_report",
                    extras=extras,
                )
            await _write_all(writer, f"HTTP/1.1 204 No Content\r\nCache-Control: no-store\r\nContent-Length: 0\r\nConnection: {conn_hdr}\r\n\r\n".encode("ascii"))
            return https

        # /__netguard_blocked / /__netguard_v2_blocked
        kw = params.get("kw", "")
        scope = params.get("scope", "")
        hit_path = params.get("path", "")
        target_host = params.get("host", "") or host
        is_path = scope == "path"
        if getattr(self, "_audit", None) is not None:
            self._audit.log_http(
                url=("https" if https else "http") + f"://{target_host}{hit_path or '/'}",
                domain=target_host, title=kw,
                matched_rule=(target_host + hit_path) if is_path else "",
                matched_keyword="" if is_path else kw,
                blocked=True, category="js_path" if is_path else "js_keyword",
            )
        if getattr(self, "_stats", None) is not None:
            self._stats.bump(target_host, True)
        reason = reason_display("path") if is_path else reason_display("keyword", kw)
        await self._respond_block(writer, target_host, reason=reason)
        return False

    # ------------------------------------------------------------------
    # 响应体流式/全量
    # ------------------------------------------------------------------
    async def _stream_body(
        self,
        up_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        headers: list[tuple[str, str]],
    ) -> None:
        # 块间超时用 STREAM_IDLE_TIMEOUT_SEC(默认 300s)而非 10s 连接超时:SSE / AI 对话首
        # token、长轮询的合法块间间隔可达数十秒,用 10s 会被当卡死切断 → 浏览器"请求失败"。
        te = (_get_header(headers, "Transfer-Encoding") or "").lower()
        cl = _get_header(headers, "Content-Length")
        try:
            if "chunked" in te:
                # 简易 chunked 透传 —— 直到 0\r\n\r\n
                while True:
                    line = await asyncio.wait_for(up_reader.readuntil(b"\n"), timeout=STREAM_IDLE_TIMEOUT_SEC)
                    client_writer.write(line)
                    size_hex = line.strip().split(b";")[0]
                    try:
                        size = int(size_hex, 16)
                    except ValueError:
                        break
                    if size == 0:
                        # 读尾 trailer + blank line
                        tail = await asyncio.wait_for(up_reader.readuntil(b"\r\n"), timeout=STREAM_IDLE_TIMEOUT_SEC)
                        client_writer.write(tail)
                        break
                    chunk = await asyncio.wait_for(up_reader.readexactly(size + 2), timeout=STREAM_IDLE_TIMEOUT_SEC)
                    client_writer.write(chunk)
                    await client_writer.drain()
            elif cl and cl.isdigit():
                remaining = int(cl)
                while remaining > 0:
                    chunk = await asyncio.wait_for(
                        up_reader.read(min(NON_HTML_STREAM_CHUNK, remaining)),
                        timeout=STREAM_IDLE_TIMEOUT_SEC,
                    )
                    if not chunk:
                        break
                    client_writer.write(chunk)
                    remaining -= len(chunk)
                    await client_writer.drain()
            else:
                # 按 EOF 读取
                while True:
                    chunk = await asyncio.wait_for(
                        up_reader.read(NON_HTML_STREAM_CHUNK), timeout=STREAM_IDLE_TIMEOUT_SEC,
                    )
                    if not chunk:
                        break
                    client_writer.write(chunk)
                    await client_writer.drain()
        except (asyncio.TimeoutError, ConnectionError, asyncio.IncompleteReadError):
            pass

    async def _respond_block(
        self, writer: asyncio.StreamWriter, host: str, reason: str = "",
    ) -> None:
        """渲染拦截响应 —— 每次都查 DB 的 block_action,实时生效。``reason`` 为已组合好的
        拦截原因文案(见 template.reason_display),非空时在拦截页显示一行"拦截原因"。

        历史教训:这里原来写死一段 HTML,导致教师在 WebUI 改 block_action(close_tab /
        close_browser / show_page / redirect)对走代理路径的流量(浏览器 99%)完全无效。
        现在统一走 ``blockpage/template.render_block_page``,与 DNS 拦截路径的渲染保持一致,
        改动作不必重启客户端。
        """
        action = db.get_setting("block_action", BlockAction.DEFAULT) or BlockAction.DEFAULT
        redirect_url = db.get_setting("block_redirect_url", "")
        custom_html = db.get_setting("block_custom_html", "")
        if action not in BlockAction.ALL:
            action = BlockAction.DEFAULT
        logger.info(
            "respond_block host=%s action=%s redirect=%r custom_html=%d",
            host, action, redirect_url[:80], len(custom_html),
        )
        from ..blockpage.branding import current_brand
        branding = await asyncio.to_thread(current_brand, inline_logo=True)
        status, headers, body = render_block_page(
            action=action,
            target=host or "/",
            redirect_url=redirect_url,
            custom_html=custom_html,
            host=host,
            url=host,
            reason=reason,
            **branding,
        )
        status_text = "Found" if status == 302 else ("Blocked" if status == 403 else "OK")
        # 强制 403 即可命中 close_tab/close_browser 的 JS;只有 redirect 用 302。
        if action != BlockAction.REDIRECT:
            status = 403
            status_text = "Blocked"
        # 写状态行 + 头 + body
        out: list[bytes] = [f"HTTP/1.1 {status} {status_text}\r\n".encode("latin-1")]
        # 自带 Connection 头,避免与下面 close 重复
        sent_conn = False
        for k, v in headers.items():
            if k.lower() == "connection":
                sent_conn = True
            out.append(f"{k}: {v}\r\n".encode("latin-1", errors="replace"))
        if not sent_conn:
            out.append(b"Connection: close\r\n")
        out.append(b"\r\n")
        if body:
            out.append(body)
        await _write_all(writer, b"".join(out))


# ---------------------------------------------------------------------------
# 帮手
# ---------------------------------------------------------------------------
def _client_wants_close(headers: list[tuple[str, str]], version: str) -> bool:
    """浏览器这条请求是否要求关闭连接(即不可 keep-alive 续用)。

    - 显式 ``Connection: close`` → True。
    - HTTP/1.0 且未显式 ``Connection: keep-alive`` → True(1.0 默认不保活)。
    - 其余(HTTP/1.1 默认保活)→ False。
    """
    conn = (_get_header(headers, "Connection") or "").lower()
    if "close" in conn:
        return True
    if version.upper() == "HTTP/1.0" and "keep-alive" not in conn:
        return True
    return False


def _match_url_keyword_both(engine, url: str):
    """对 URL 做双轮关键词匹配:原始串 + 百分号解码后串。

    浏览器把中文查询参数 URL-encode 成 %E6%95…,只比原串中文关键词永远 miss。
    解码后用 errors='replace',即便解码失败也不会抛。
    """
    hit = engine.match_url_keyword(url)
    if hit.blocked:
        return hit
    try:
        decoded = unquote(url, encoding="utf-8", errors="replace")
    except Exception:
        decoded = url
    if decoded != url:
        return engine.match_url_keyword(decoded)
    return hit


async def _write_all(writer: asyncio.StreamWriter, data: bytes) -> None:
    try:
        writer.write(data)
        await asyncio.wait_for(writer.drain(), timeout=HTTP_CLIENT_TIMEOUT_SEC)
    except (asyncio.TimeoutError, ConnectionError):
        pass


async def _safe_close(writer: asyncio.StreamWriter) -> None:
    try:
        if not writer.is_closing():
            writer.close()
        await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
    except (asyncio.TimeoutError, ConnectionError, OSError):
        pass
    except Exception:
        pass


async def _read_request_body(
    reader: asyncio.StreamReader,
    headers: list[tuple[str, str]],
    timeout: float,
    max_bytes: int = 16 * 1024 * 1024,
) -> bytes:
    te = (_get_header(headers, "Transfer-Encoding") or "").lower()
    cl = _get_header(headers, "Content-Length")
    try:
        if "chunked" in te:
            buf = bytearray()
            while True:
                line = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=timeout)
                size = int(line.strip().split(b";")[0], 16)
                if size == 0:
                    await asyncio.wait_for(reader.readuntil(b"\r\n"), timeout=timeout)
                    break
                if len(buf) + size > max_bytes:
                    break
                chunk = await asyncio.wait_for(reader.readexactly(size + 2), timeout=timeout)
                buf.extend(chunk[:-2])
            return bytes(buf)
        if cl and cl.isdigit():
            n = min(int(cl), max_bytes)
            if n <= 0:
                return b""
            return await asyncio.wait_for(reader.readexactly(n), timeout=timeout)
        return b""
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, ValueError):
        return b""


def _dechunk(raw: bytes) -> bytes:
    """把保留了 chunk wire framing 的字节去框为明文 body。只用于"已完整读到"的 chunked
    HTML(交给扫描/注入前)。容错:遇到非法 size 行即停,返回已解出的部分。"""
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        j = raw.find(b"\n", i)
        if j == -1:
            break
        size_line = raw[i:j].strip().split(b";")[0]
        try:
            size = int(size_line, 16)
        except ValueError:
            break
        i = j + 1
        if size == 0:
            break
        out += raw[i:i + size]
        i += size + 2  # 跳过 chunk 数据 + 其后的 CRLF
    return bytes(out)


async def _read_body_capped(
    reader: asyncio.StreamReader,
    headers: list[tuple[str, str]],
    max_bytes: int,
) -> tuple[bytes, bool]:
    """读响应 body,**保留原始 wire framing**(chunked 不去框、不解压),最多读 max_bytes。

    返回 (raw, complete)。complete=True 表示在上限内读完整个 body(可安全去框/解压/改写);
    complete=False 表示 body 超出上限(只读了前缀)—— 调用方应原样透传剩余字节,**不可**
    在截断字节上解压/注入(压缩流截断 → 解压失败 → 把乱码当 HTML 回吐 → 白屏)。
    """
    te = (_get_header(headers, "Transfer-Encoding") or "").lower()
    cl = _get_header(headers, "Content-Length")
    buf = bytearray()
    try:
        if "chunked" in te:
            while True:
                line = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=STREAM_IDLE_TIMEOUT_SEC)
                buf.extend(line)
                size = int(line.strip().split(b";")[0], 16)
                if size == 0:
                    tail = await asyncio.wait_for(reader.readuntil(b"\r\n"), timeout=STREAM_IDLE_TIMEOUT_SEC)
                    buf.extend(tail)
                    return bytes(buf), True
                chunk = await asyncio.wait_for(reader.readexactly(size + 2), timeout=STREAM_IDLE_TIMEOUT_SEC)
                buf.extend(chunk)
                if len(buf) >= max_bytes:
                    return bytes(buf), False
        if cl and cl.isdigit():
            n = int(cl)
            if n <= 0:
                return b"", True
            if n <= max_bytes:
                buf.extend(await asyncio.wait_for(reader.readexactly(n), timeout=STREAM_IDLE_TIMEOUT_SEC))
                return bytes(buf), True
            # 声明长度就超上限 → 只读前缀,标记不完整
            buf.extend(await asyncio.wait_for(reader.readexactly(max_bytes), timeout=STREAM_IDLE_TIMEOUT_SEC))
            return bytes(buf), False
        # 既无 Content-Length 也非 chunked:读到 EOF 或上限
        while len(buf) < max_bytes:
            chunk = await asyncio.wait_for(reader.read(NON_HTML_STREAM_CHUNK), timeout=STREAM_IDLE_TIMEOUT_SEC)
            if not chunk:
                return bytes(buf), True  # EOF 即读完
            buf.extend(chunk)
        return bytes(buf), False
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, ValueError):
        # 读取中断:当作"已完整"处理(用已读到的部分),避免再去 pipe 一个已坏的连接
        return bytes(buf), True


async def run_forever(
    host: str = PROXY_LISTEN_HOST,
    port: int = PROXY_LISTEN_PORT,
) -> None:
    server = ProxyServer(host=host, port=port)
    await server.serve_forever()

"""拦截页 HTTP 服务 —— 监听 127.0.0.1:80 / 443

被拦截的域名被 DNS 解析到 127.0.0.1, 浏览器访问落到这里; 我们显示拦截页。

当前实现不依赖 aiohttp, 用 asyncio.start_server 手写最简 HTTP 服务器。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Callable
from urllib.parse import urlsplit

from .. import db
from ..audit.logger import get_audit_logger
from ..config import (
    BLOCK_PAGE_HOST,
    BLOCK_PAGE_PORT,
    BLOCK_PAGE_HTTPS_PORT,
    BlockAction,
)
from ..platform.ca import build_mitm_ssl_context, build_sni_ssl_context
from .template import render_block_page, reason_display
from .branding import current_brand, brand_logo_bytes

logger = logging.getLogger("netguard.blockpage")

# 客户端模块可以注册回调, 监听特殊上报端点 (例如 close_browser 后杀浏览器进程)
_special_callbacks: dict[str, Callable[[dict], None]] = {}


def register_special_callback(path: str, cb: Callable[[dict], None]) -> None:
    """注册对特殊 GET 路径的回调(如 /__netguard/close_browser)。"""
    _special_callbacks[path] = cb


def _current_block_action() -> tuple[str, str, str]:
    action = db.get_setting("block_action", BlockAction.DEFAULT) or BlockAction.DEFAULT
    redirect_url = db.get_setting("block_redirect_url", "")
    custom_html = db.get_setting("block_custom_html", "")
    if action not in BlockAction.ALL:
        action = BlockAction.DEFAULT
    return action, redirect_url, custom_html


async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    audit = get_audit_logger()
    try:
        try:
            line = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=5.0)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError):
            return
        try:
            method, target, _version = line.decode("latin-1", errors="replace").strip().split(" ", 2)
        except ValueError:
            return

        # 读请求头:抓取 Host(被拦截域名 DNS 重定向到本机,Host 头仍带原域名),
        # 用于自定义拦截页的 {{host}} / {{url}} 占位符;其余头吞掉。
        host_hdr = ""
        while True:
            try:
                hdr_line = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=3.0)
            except (asyncio.TimeoutError, asyncio.IncompleteReadError):
                break
            if hdr_line in (b"\r\n", b"\n", b""):
                break
            try:
                decoded = hdr_line.decode("latin-1", errors="replace")
                if ":" in decoded and decoded.split(":", 1)[0].strip().lower() == "host":
                    host_hdr = decoded.split(":", 1)[1].strip()
            except Exception:
                pass

        path = target
        query = ""
        if target.startswith("http"):
            u = urlsplit(target)
            path = u.path or "/"
            query = u.query
        elif "?" in target:
            path, _, query = target.partition("?")

        if path == "/__brand_logo__":
            logo = await asyncio.to_thread(brand_logo_bytes)
            body = logo or b""
            status_line = "200 OK" if logo else "404 Not Found"
            writer.write((f"HTTP/1.1 {status_line}\r\nContent-Type: image/png\r\n"
                          f"Cache-Control: no-store\r\nContent-Length: {len(body)}\r\n\r\n").encode('ascii') + body)
            await writer.drain()
            return

        # 特殊端点: 客户端监控 JS 上报
        if path in _special_callbacks:
            params = _parse_qs(query)
            try:
                _special_callbacks[path](params)
            except Exception as e:
                logger.debug("callback %s failed: %s", path, e)
            body = b"ok"
            writer.write(
                b"HTTP/1.1 204 No Content\r\n"
                b"Cache-Control: no-store\r\n"
                b"Content-Length: 0\r\n\r\n"
            )
            await writer.drain()
            return

        if path in ("/__netguard_report", "/__netguard_v2_report"):
            params = _parse_qs(query)
            is_audit_only = params.get("audit") == "1"
            extras = {}
            if params.get("scope"):
                extras["hit_scope"] = params.get("scope", "")
            if params.get("score"):
                extras["score"] = params.get("score", "")
            if params.get("snippet"):
                extras["snippet"] = params.get("snippet", "")[:120]
            audit.log_http(
                url=params.get("url", ""),
                domain=_domain_from_url(params.get("url", "")),
                title=params.get("kw", ""),
                matched_keyword=params.get("kw", ""),
                blocked=not is_audit_only,
                category="keyword_audit" if is_audit_only else "js_report",
                extras=extras,
            )
            writer.write(b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return

        # 监控 JS 命中关键词后导航到这里:按 block_action 渲染拦截页(显示/关标签/关浏览器/跳转)
        # + 记一条审计。这是 SPA/AJAX 动态内容关键词拦截真正"生效"的落点(以前 JS 只上报不拦)。
        if path in ("/__netguard_blocked", "/__netguard_v2_blocked"):
            params = _parse_qs(query)
            kw = params.get("kw", "")
            host = params.get("host", "")
            scope = params.get("scope", "")
            hit_path = params.get("path", "")
            # 路径哨兵(SPA 前端路由切到被拦路径)命中 scope=path;关键词命中走原分支。
            is_path = scope == "path"
            audit.log_http(
                url=host, domain=host, title=kw,
                matched_rule=(host + hit_path) if is_path else "",
                matched_keyword="" if is_path else kw,
                blocked=True, category="js_path" if is_path else "js_keyword",
            )
            action, redirect_url, custom_html = _current_block_action()
            reason = reason_display("path") if is_path else reason_display("keyword", kw)
            status, headers, body = render_block_page(
                action=action, target=host or kw or "/", redirect_url=redirect_url,
                custom_html=custom_html, host=host, url=host or kw or "/",
                reason=reason,
                **(await asyncio.to_thread(current_brand)),
            )
            status_text = "Found" if status == 302 else "OK"
            resp = [f"HTTP/1.1 {status} {status_text}".encode("latin-1")]
            for k, v in headers.items():
                resp.append(f"{k}: {v}".encode("latin-1", errors="replace"))
            resp.append(b"")
            resp.append(body)
            writer.write(b"\r\n".join(resp))
            await writer.drain()
            return

        # 默认: 所有路径都显示拦截页
        action, redirect_url, custom_html = _current_block_action()
        full_url = (host_hdr + (path or "/")) if host_hdr else (path or "/")
        status, headers, body = render_block_page(
            action=action,
            target=path or "/",
            redirect_url=redirect_url,
            custom_html=custom_html,
            host=host_hdr,
            url=full_url,
            reason=reason_display("domain"),
            **(await asyncio.to_thread(current_brand)),
        )
        status_text = "Found" if status == 302 else "OK"
        resp = [f"HTTP/1.1 {status} {status_text}".encode("latin-1")]
        for k, v in headers.items():
            resp.append(f"{k}: {v}".encode("latin-1", errors="replace"))
        resp.append(b"")
        resp.append(body)
        writer.write(b"\r\n".join(resp))
        await writer.drain()
    except Exception as e:
        logger.debug("blockpage handler error: %s", e)
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


def _parse_qs(qs: str) -> dict[str, str]:
    out: dict[str, str] = {}
    if not qs:
        return out
    from urllib.parse import unquote_plus
    for part in qs.split("&"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[unquote_plus(k)] = unquote_plus(v)
        else:
            out[unquote_plus(part)] = ""
    return out


def _domain_from_url(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except Exception:
        return ""


class BlockPageServer:
    def __init__(
        self,
        host: str = BLOCK_PAGE_HOST,
        http_port: int = BLOCK_PAGE_PORT,
        https_port: int = BLOCK_PAGE_HTTPS_PORT,
    ) -> None:
        self.host = host
        self.http_port = int(http_port)
        self.https_port = int(https_port)
        self._http_server: asyncio.AbstractServer | None = None
        self._https_server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self._http_server = await asyncio.start_server(_handle, host=self.host, port=self.http_port, reuse_address=True)
        logger.info("blockpage HTTP on %s:%s", self.host, self.http_port)
        # HTTPS:用 SNI 回调动态签证书。被拦截域名 DNS 解析到 127.0.0.1,浏览器以
        # 域名为 SNI 握手,我们按 SNI 签对应叶证书 → 浏览器看到合法证书,直接渲染拦截页。
        try:
            ctx = build_sni_ssl_context("127.0.0.1")
            self._https_server = await asyncio.start_server(
                _handle, host=self.host, port=self.https_port,
                ssl=ctx, reuse_address=True,
            )
            logger.info("blockpage HTTPS on %s:%s (sni-aware)", self.host, self.https_port)
        except Exception as e:
            logger.warning("blockpage HTTPS disabled: %s", e)

    async def stop(self) -> None:
        for srv in (self._http_server, self._https_server):
            if srv is not None:
                srv.close()  # 释放 80/443 监听端口
                # 同 proxy:Python 3.13+ 的 wait_closed() 会等所有活动连接,加 abort + 超时兜底,
                # 避免某个未结束的连接把 stop() 永久挂住(进而卡死 _lifecycle_lock)。
                if hasattr(srv, "abort_clients"):
                    try:
                        srv.abort_clients()
                    except Exception:
                        pass
                try:
                    await asyncio.wait_for(srv.wait_closed(), timeout=3.0)
                except (asyncio.TimeoutError, Exception):
                    pass
        self._http_server = None
        self._https_server = None


async def run_forever(host: str = BLOCK_PAGE_HOST, port: int = BLOCK_PAGE_PORT) -> None:
    server = BlockPageServer(host=host, http_port=port)
    await server.start()
    stop = asyncio.Event()
    try:
        await stop.wait()
    finally:
        await server.stop()

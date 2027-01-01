"""NetGuard 运行时协调器 —— 把 DNS/代理/拦截页/平台层装在一个 asyncio 线程里。

客户端模块(``client/modules/netguard.py``) 在主线程持有 ``Runtime`` 实例,
所有控制命令(enable/disable/apply_rules)通过线程安全方式 dispatch 到此 loop。
"""
from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
import threading
import time
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Iterable

from . import db
from .audit.logger import get_audit_logger
from .audit.stats import get_stats
from .blockpage.server import BlockPageServer, register_special_callback
from .config import (
    BLOCK_PAGE_HOST, BLOCK_PAGE_HTTPS_PORT, BLOCK_PAGE_PORT,
    PROXY_LISTEN_HOST, PROXY_LISTEN_PORT,
    WFP_DEFAULT_ENABLED, BlockAction, now_iso,
)
from .dns.cache import DNSCache
from .dns.server import DNSServer
from .dns.upstream import UpstreamResolver
from .platform import ca as platform_ca
from .platform import windows as platform_win
from .proxy.server import ProxyServer
from .rules.engine import RuleEngine
from .rules.loader import get_default_loader

logger = logging.getLogger("netguard.runtime")


class Runtime:
    """所有后台服务的生命周期聚合。线程安全, 可从同步代码调用。"""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._resolve_executor = None  # 大线程池,loop 线程内创建
        self._started = threading.Event()
        self._stop_signal = threading.Event()

        self._dns_server: DNSServer | None = None
        self._proxy_server: ProxyServer | None = None
        self._block_server: BlockPageServer | None = None
        self._doh_refresh_task: asyncio.Task | None = None
        # 守护循环:Windows DHCP 续约 / 网络适配器变动 / 用户手动改 IPv4 设置都会把
        # 系统 DNS 改回路由器。加上 WFP 屏蔽出站 53,浏览器表现就是 DNS_PROBE_STARTED。
        # 周期检查实际 DNS 和 HKCU 代理设置,漂移就拉回来,并打 WARNING 日志便于排查。
        self._guard_task: asyncio.Task | None = None

        self._running = False
        self._last_ca_thumb: str = ""
        self._last_error: str = ""

        # 串行化 enable/disable —— 防并发:client 模块在 __init__ 的 auto_restore_intent
        # 后台线程触发 enable 的同时,服务端 sync 也可能触发 enable,两个 _enable_all 协程
        # 并发跑会导致 DNS/Proxy/BlockPage socket 重复 bind 报 WinError 10048。
        # Lock 在 loop 线程里第一次访问时再创建(在此线程没有 running loop)。
        self._lifecycle_lock: asyncio.Lock | None = None

        # 子系统启动状态 —— 弹性启动:任一失败不影响其他;诊断时可读
        # 字段:dns / proxy / blockpage / ca_trust / system_dns / wfp / system_proxy
        self._subsystems: dict[str, dict] = {}

        # 特殊上报回调
        register_special_callback("/__netguard/close_browser", self._on_close_browser_request)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def start(self) -> None:
        """在后台线程启动 asyncio 事件循环。"""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_signal.clear()
        self._started.clear()
        self._thread = threading.Thread(target=self._thread_main, name="netguard.runtime", daemon=True)
        self._thread.start()
        self._started.wait(timeout=5.0)

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        # 给本 loop 一个大线程池。getaddrinfo 跑在默认线程池(仅 ~min(32,cpu+4) 线程),
        # 系统代理开启后代理对每条连接都 getaddrinfo(host),高并发隧道会把小池占满。
        # DoH 上游已钉 IP 不再递归(见 dns/upstream._pin_doh_url),这里再加大池作冗余,
        # 确保 getaddrinfo 洪峰下 DNS 解析始终有空闲线程,不被自身流量饿死。
        from concurrent.futures import ThreadPoolExecutor
        self._resolve_executor = ThreadPoolExecutor(
            max_workers=128, thread_name_prefix="ng-resolve",
        )
        loop.set_default_executor(self._resolve_executor)
        self._loop = loop
        asyncio.set_event_loop(loop)
        self._started.set()
        try:
            loop.run_forever()
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()
            try:
                self._resolve_executor.shutdown(wait=False)
            except Exception:
                pass
            self._loop = None

    def stop(self) -> None:
        """关闭所有服务和事件循环。"""
        if self._loop is None:
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(self._shutdown_all(), self._loop)
            fut.result(timeout=10)
        except Exception as e:
            logger.warning("runtime stop error: %s", e)
        try:
            self._loop.call_soon_threadsafe(self._loop.stop)
        except Exception:
            pass
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        self._thread = None

    # ------------------------------------------------------------------
    # 同步接口(主线程调用)
    # ------------------------------------------------------------------
    def enable(self, wfp: bool | None = None) -> dict:
        """启用所有保护。

        若主线程超时:**强制 cancel 后台协程并整体回滚**(disable),防止形成"主线程
        认为失败、但后台协程仍改了系统代理/DNS"的不一致半启用状态。
        """
        if self._loop is None:
            self.start()
        assert self._loop is not None
        fut = asyncio.run_coroutine_threadsafe(self._enable_all(wfp), self._loop)
        try:
            # 90s 总预算:覆盖各平台步骤的分步超时之和(doh8+dns12+bypass20+proxy12 + CA/建服务),
            # 留足余量。分步超时已保证单步卡死不拖垮整体,这里只是兜底上限。
            return fut.result(timeout=90)
        except FuturesTimeoutError:
            self._last_error = "enable timed out; forcing rollback"
            logger.error("enable timed out → cancel + rollback")
            fut.cancel()
            try:
                rb = asyncio.run_coroutine_threadsafe(self._shutdown_all(), self._loop)
                rb.result(timeout=15)
            except Exception as e:
                logger.error("rollback after timeout failed: %s", e)
            return {"ok": False, "error": "enable timed out (rolled back)"}
        except Exception as e:
            self._last_error = f"enable failed: {e}"
            logger.exception("enable failed")
            try:
                rb = asyncio.run_coroutine_threadsafe(self._shutdown_all(), self._loop)
                rb.result(timeout=15)
            except Exception as e2:
                logger.error("rollback after error failed: %s", e2)
            return {"ok": False, "error": str(e)}

    def disable(self) -> dict:
        if self._loop is None:
            if platform_win.is_windows():
                try:
                    res = platform_win.detect_residual_hijack()
                    if res.get("has_residue"):
                        logger.warning(
                            "disable() called with loop=None but residual hijack detected: %s -> restoring",
                            res.get("reasons"),
                        )
                        platform_win.restore_all_system_changes()
                        platform_win.flush_os_dns_cache()
                except Exception as e:
                    logger.warning("disable() best-effort residual restore failed: %r", e)
            return {"ok": True, "already_disabled": True}
        try:
            fut = asyncio.run_coroutine_threadsafe(self._disable_all(), self._loop)
            return fut.result(timeout=20)
        except Exception as e:
            self._last_error = f"disable failed: {e}"
            return {"ok": False, "error": str(e)}

    def set_wfp_enabled(self, enabled: bool) -> dict:
        """运行中动态切换 WFP(防绕过防火墙/QUIC 策略), 无需重启整个 Runtime。"""
        want = bool(enabled)
        if not self._running or self._loop is None:
            return {"ok": True, "skipped": "not_running", "wfp_enabled": want}
        try:
            fut = asyncio.run_coroutine_threadsafe(
                self._set_wfp_enabled_impl(want), self._loop,
            )
            return fut.result(timeout=30)
        except Exception as e:
            logger.exception("set_wfp_enabled(%s) failed", want)
            return {"ok": False, "error": str(e)}

    async def _on_rules_applied(self) -> None:
        """规则写入 DB 后的热刷新: 重载引擎 + 清 DNS 缓存 + 断旧代理连接 + 刷 OS DNS 缓存。"""
        await get_default_loader().force_reload()
        if self._dns_server is not None:
            try:
                await self._dns_server.cache.invalidate_all()
            except Exception as e:
                logger.debug("dns cache invalidate_all failed: %r", e)
        if self._proxy_server is not None:
            try:
                self._proxy_server.on_rules_reloaded()
            except Exception as e:
                logger.debug("proxy on_rules_reloaded failed: %r", e)
        if platform_win.is_windows():
            try:
                await asyncio.to_thread(platform_win.flush_os_dns_cache)
            except Exception as e:
                logger.debug("flush_os_dns_cache failed: %r", e)

    def apply_rules(
        self,
        block_patterns: Iterable[tuple[str, ...]],   # (pattern, source) 或 (pattern, path_prefix, source)
        allow_patterns: Iterable[tuple[str, str]],
        keywords: Iterable[tuple[str, str, str]],
        rules_version: str,
        scan_patterns: Iterable[tuple[str, ...]] | None = None,
        scan_all: bool | None = None,
    ) -> dict:
        """服务端下发规则 → 覆盖写入 DB, 触发热加载。

        ``scan_all`` 为 None 表示本次下发未带该字段(保持现状,不改);True/False 显式持久化
        全量扫描开关。引擎在 force_reload 时从 DB 读取并应用。
        """
        try:
            db.replace_all_rules(
                block_patterns, allow_patterns, keywords, rules_version,
                scan_patterns=scan_patterns,
            )
            if scan_all is not None:
                db.set_setting("scan_all", "1" if scan_all else "0")
            if self._loop is not None and self._running:
                fut = asyncio.run_coroutine_threadsafe(
                    self._on_rules_applied(), self._loop,
                )
                fut.result(timeout=8)
            return {"ok": True, "rules_version": rules_version}
        except Exception as e:
            logger.exception("apply_rules failed")
            return {"ok": False, "error": str(e)}

    def set_block_action(self, action: str, redirect_url: str = "", custom_html: str = "") -> dict:
        act = (action or BlockAction.DEFAULT).strip().lower()
        if act not in BlockAction.ALL:
            return {"ok": False, "error": f"invalid action: {action}"}
        db.set_setting("block_action", act)
        if act == BlockAction.REDIRECT:
            db.set_setting("block_redirect_url", redirect_url or "")
        # 自定义拦截页 HTML(仅 show_page 渲染时用;空串即清除回落默认模板)。
        db.set_setting("block_custom_html", custom_html or "")
        return {"ok": True, "action": act}

    def refresh(self) -> dict:
        """强制重载规则并刷新 DNS/代理与系统 DNS 缓存。"""
        if self._loop is None:
            try:
                from .rules.loader import get_default_loader
                import asyncio as _asyncio
                _asyncio.run(get_default_loader().force_reload())
                return {"ok": True}
            except Exception as e:
                return {"ok": False, "error": str(e)}
        try:
            fut = asyncio.run_coroutine_threadsafe(self._on_rules_applied(), self._loop)
            fut.result(timeout=8)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def status(self, *, with_checks: bool = False) -> dict:
        s: dict = {
            "engine": "python_asyncio",
            "running": self._running,
            "admin": platform_win.is_admin(),
            "dns_on": self._dns_server is not None,
            "proxy_on": self._proxy_server is not None,
            "blockpage_on": self._block_server is not None,
            "wfp_on": platform_win.is_bypass_prevention_active(),
            "rules_version": db.get_rules_version(),
            "block_action": db.get_setting("block_action", BlockAction.DEFAULT),
            "last_error": self._last_error,
            # 弹性启动后:每个子系统的详细状态(诊断面板使用)
            "subsystems": dict(self._subsystems),
            # 派生:是否处于"降级运行"(已启用但有子项失败)
            "degraded": bool(
                self._running
                and any(not v.get("ok") for v in self._subsystems.values())
            ),
        }
        if with_checks and platform_win.is_windows():
            try:
                s["checks"] = {
                    "port_53_udp": platform_win.port_owner(53, "UDP"),
                    "port_80_tcp": platform_win.port_owner(80, "TCP"),
                    "port_443_tcp": platform_win.port_owner(443, "TCP"),
                    "port_8899_tcp": platform_win.port_owner(8899, "TCP"),
                    "ca_root_trust": platform_win.is_ca_trusted_in_root_store(),
                    "system_dns": platform_win.current_system_dns(),
                    "system_proxy": platform_win.current_system_proxy(),
                }
            except Exception as e:
                logger.warning("status checks failed: %s", e)
                s["checks"] = {"error": str(e)}
        return s

    # ------------------------------------------------------------------
    # loop 内部
    # ------------------------------------------------------------------
    async def _enable_all(self, wfp: bool | None) -> dict:
        """弹性启动:每个子系统独立 try,任一失败不影响其他;不再整体回滚。

        串行化:本协程可能被并发触发(client __init__ 的 auto_restore_intent +
        sync push_rules),用 ``_lifecycle_lock`` 强制串行。第二次进入若发现已经
        running,直接返回当前 subsystems 不重启 server,避免端口重 bind 失败。

        子系统结构:
            self._subsystems[name] = {"ok": bool, "error": str?, "skipped": str?, ...}

        判定 _running:只要 DNS / Proxy / BlockPage 中任意一个成功,即视为"已部分启用"。
        """
        if self._lifecycle_lock is None:
            self._lifecycle_lock = asyncio.Lock()
        async with self._lifecycle_lock:
            if self._running:
                return {"ok": True, "already_on": True, "subsystems": dict(self._subsystems)}
            return await self._enable_all_impl(wfp)

    async def _enable_all_impl(self, wfp: bool | None) -> dict:
        # 防御:清理上轮可能遗留的 server 实例(否则会重 bind 端口失败)。
        # ⚠ stop() 必须加超时:server.wait_closed() 在 3.13+ 会等活动连接,卡住会一直持有
        # _lifecycle_lock → 后续 enable/disable 全超时。这里兜底,server 自身 stop() 也已加超时。
        for attr in ("_dns_server", "_proxy_server", "_block_server"):
            srv = getattr(self, attr, None)
            if srv is not None:
                try:
                    await asyncio.wait_for(srv.stop(), timeout=8.0)
                except Exception as e:
                    logger.debug("leftover %s stop: %s", attr, e)
                setattr(self, attr, None)

        # 重置子系统状态(允许重试)
        self._subsystems = {}

        async def _try(name: str, coro_or_callable, *, is_coro: bool = True) -> bool:
            """统一执行 + 记录状态。返回 ok。"""
            try:
                if is_coro:
                    await coro_or_callable
                else:
                    coro_or_callable()
                self._subsystems[name] = {"ok": True}
                return True
            except Exception as e:
                logger.exception("subsystem %s start failed", name)
                self._subsystems[name] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
                return False

        # 1. CA(仅在首次或指纹变更时清空叶证书缓存, 保留热会话与缓存上下文)
        try:
            prev_thumb = getattr(self, "_last_ca_thumb", "") or platform_ca.get_root_ca_thumbprint()
            platform_ca.ensure_root_ca()
            new_thumb = platform_ca.get_root_ca_thumbprint()
            if not prev_thumb or (new_thumb and new_thumb != prev_thumb):
                platform_ca.clear_leaf_cache()
            self._last_ca_thumb = new_thumb
            self._subsystems["ca_generate"] = {"ok": True}
        except Exception as e:
            logger.exception("ca_generate failed")
            self._subsystems["ca_generate"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}

        # 2. 系统信任 CA(无 admin 失败可接受,标 degraded)
        if platform_win.is_windows():
            try:
                trust = platform_ca.install_trust_everywhere()
                sys_ok = bool(trust.get("system"))
                fx = trust.get("firefox") or {}
                self._subsystems["ca_trust"] = {
                    "ok": sys_ok,
                    "system": sys_ok,
                    "firefox": fx,
                    "admin": platform_win.is_admin(),
                }
                if not sys_ok:
                    logger.warning(
                        "CA not installed to system store (admin=%s); HTTPS will show cert errors",
                        platform_win.is_admin(),
                    )
            except Exception as e:
                logger.exception("ca_trust install failed")
                self._subsystems["ca_trust"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}

        # DNS 服务与代理**共享**同一份缓存 + 上游解析器:代理用它在环内把主机名解析成 IP,
        # 绕开 getaddrinfo 线程池与自指 DNS 查询(海量站点下这是断网的根因)。
        shared_resolver = UpstreamResolver()
        shared_cache = DNSCache()

        # 3. DNS server
        dns_srv = DNSServer(resolver=shared_resolver, cache=shared_cache)
        if await _try("dns", dns_srv.start()):
            self._dns_server = dns_srv
        else:
            self._dns_server = None

        # 4. Proxy server
        proxy_srv = ProxyServer(cache=shared_cache, resolver=shared_resolver)
        if await _try("proxy", proxy_srv.start()):
            self._proxy_server = proxy_srv
        else:
            self._proxy_server = None

        # 5. Block page
        block_srv = BlockPageServer()
        if await _try("blockpage", block_srv.start()):
            self._block_server = block_srv
        else:
            self._block_server = None

        # 6. 平台层:系统 DNS / WFP / 系统代理(各自独立)
        if platform_win.is_windows():
            admin = platform_win.is_admin()
            want_wfp = WFP_DEFAULT_ENABLED if wfp is None else bool(wfp)

            # 6a-pre. DoH 黑名单 IP 预热 —— 必须在 enable_dns_interception 之前,且用
            # to_thread 不阻塞 loop。否则 enable_dns_bypass_prevention 内部 socket.getaddrinfo
            # 会经 127.0.0.1:53 走回我们自己的 DNS server,而 loop 被同步函数阻塞 → 死锁。
            if admin and want_wfp:
                try:
                    await asyncio.wait_for(
                        asyncio.to_thread(platform_win.refresh_doh_block_ips),
                        timeout=8.0,
                    )
                    self._subsystems["doh_block_resolve"] = {"ok": True}
                except Exception as e:
                    logger.warning("doh_block_ips refresh failed: %r", e)
                    self._subsystems["doh_block_resolve"] = {
                        "ok": False, "error": f"{type(e).__name__}: {e}",
                    }

            # 6a. 系统 DNS 接管(需 admin + DNS server 已起)
            if not admin:
                self._subsystems["system_dns"] = {"ok": False, "skipped": "no_admin"}
            elif self._dns_server is None:
                self._subsystems["system_dns"] = {"ok": False, "skipped": "dns_server_not_running"}
            else:
                try:
                    saved = await asyncio.wait_for(
                        asyncio.to_thread(platform_win.enable_dns_interception), timeout=12.0,
                    )
                    self._subsystems["system_dns"] = {"ok": True, "saved": saved}
                except Exception as e:
                    logger.exception("enable_dns_interception failed")
                    self._subsystems["system_dns"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}

            # 6b. WFP(需 admin);现在 enable_dns_bypass_prevention 内部不再 getaddrinfo,
            # 只是写防火墙规则,可以安全在 loop 里同步调用。
            if not admin:
                self._subsystems["wfp"] = {"ok": False, "skipped": "no_admin"}
            else:
                if not want_wfp:
                    self._subsystems["wfp"] = {"ok": True, "enabled": False}
                else:
                    try:
                        # netsh 命令是同步子进程,通常毫秒级。但防火墙服务异常/规则爆量时
                        # 单条 netsh 可能卡很久;**必须加超时**,否则它一挂就把整个 enable 拖过
                        # 60s 上限 → 触发"enable timed out → cancel + rollback",连 DNS/代理都被
                        # 一起回滚(网络管控彻底起不来)。超时则标 wfp 失败(降级),不影响主服务。
                        await asyncio.wait_for(
                            asyncio.to_thread(platform_win.enable_dns_bypass_prevention), timeout=20.0,
                        )
                        self._subsystems["wfp"] = {"ok": True, "enabled": True}
                    except Exception as e:
                        logger.exception("enable_dns_bypass_prevention failed")
                        self._subsystems["wfp"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}

            # 6c. 系统代理(HKCU 不需 admin;WinHTTP 需 admin,内部有降级)
            if self._proxy_server is None:
                self._subsystems["system_proxy"] = {"ok": False, "skipped": "proxy_not_running"}
            else:
                try:
                    # 加超时:set_system_proxy 内部走 InternetSetOption + 遍历交互用户 hive 写注册表,
                    # 个别环境(WinINET REFRESH 广播/注册表)可能卡住,不能拖垮整个 enable。
                    res = await asyncio.wait_for(
                        asyncio.to_thread(
                            platform_win.set_system_proxy, PROXY_LISTEN_HOST, PROXY_LISTEN_PORT,
                        ),
                        timeout=12.0,
                    )
                    self._subsystems["system_proxy"] = {
                        "ok": bool(res.get("hkcu")),
                        "hkcu": bool(res.get("hkcu")),
                        "winhttp": bool(res.get("winhttp")),
                    }
                except Exception as e:
                    logger.exception("set_system_proxy failed")
                    self._subsystems["system_proxy"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}

            # 6d. DoH IP 刷新协程(admin 下才有效)
            if admin and self._doh_refresh_task is None:
                self._doh_refresh_task = asyncio.create_task(
                    self._doh_refresh_loop(), name="netguard.doh_refresh",
                )

            # 6e. 系统状态守护(每 30s 检查 DNS / 代理是否被外部改回去)
            if self._guard_task is None:
                self._guard_task = asyncio.create_task(
                    self._guard_loop(), name="netguard.guard",
                )

        # 7. 审计 / 统计(失败可接受,只是没日志)
        try:
            await get_audit_logger().start()
            self._subsystems["audit"] = {"ok": True}
        except Exception as e:
            logger.exception("audit start failed")
            self._subsystems["audit"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        try:
            await get_stats().start()
            self._subsystems["stats"] = {"ok": True}
        except Exception as e:
            logger.exception("stats start failed")
            self._subsystems["stats"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}

        # 总判定:三大主服务任一成功就算"已部分启用"
        primary_up = any(
            self._subsystems.get(k, {}).get("ok") for k in ("dns", "proxy", "blockpage")
        )
        self._running = primary_up
        # 启用完成后清理 DNS 缓存与 Windows OS DNS 缓存,避免浏览器命中启用前缓存的真实 IP
        if primary_up:
            if self._dns_server is not None:
                try:
                    await self._dns_server.cache.invalidate_all()
                except Exception:
                    pass
            if platform_win.is_windows():
                try:
                    await asyncio.to_thread(platform_win.flush_os_dns_cache)
                except Exception as e:
                    logger.debug("enable flush_os_dns_cache failed: %r", e)
        # last_error:汇总所有失败子系统(便于诊断)
        failed = [
            f"{k}={v.get('error') or v.get('skipped') or 'fail'}"
            for k, v in self._subsystems.items()
            if not v.get("ok")
        ]
        self._last_error = "; ".join(failed) if failed else ""

        if primary_up:
            logger.info(
                "netguard runtime started (degraded=%s): %s",
                bool(failed), self._subsystems,
            )
            return {"ok": True, "degraded": bool(failed), "subsystems": dict(self._subsystems)}
        else:
            logger.error(
                "netguard runtime failed to start any primary subsystem: %s", self._subsystems,
            )
            return {
                "ok": False,
                "error": "all primary subsystems failed",
                "subsystems": dict(self._subsystems),
            }

    async def _set_wfp_enabled_impl(self, enabled: bool) -> dict:
        if self._lifecycle_lock is None:
            self._lifecycle_lock = asyncio.Lock()
        async with self._lifecycle_lock:
            if not self._running:
                return {"ok": True, "skipped": "not_running", "wfp_enabled": enabled}
            if not platform_win.is_windows():
                return {"ok": True, "skipped": "non_windows", "wfp_enabled": False}
            if not platform_win.is_admin():
                self._subsystems["wfp"] = {"ok": False, "skipped": "no_admin"}
                return {"ok": False, "skipped": "no_admin", "wfp_enabled": False}
            if enabled:
                try:
                    await asyncio.wait_for(
                        asyncio.to_thread(platform_win.refresh_doh_block_ips),
                        timeout=8.0,
                    )
                except Exception as e:
                    logger.warning("set_wfp_enabled: refresh_doh_block_ips failed: %r", e)
                try:
                    await asyncio.wait_for(
                        asyncio.to_thread(platform_win.enable_dns_bypass_prevention),
                        timeout=20.0,
                    )
                    self._subsystems["wfp"] = {"ok": True, "enabled": True}
                    if self._doh_refresh_task is None:
                        self._doh_refresh_task = asyncio.create_task(
                            self._doh_refresh_loop(), name="netguard.doh_refresh",
                        )
                    return {"ok": True, "wfp_enabled": True}
                except Exception as e:
                    logger.exception("set_wfp_enabled(True) failed")
                    self._subsystems["wfp"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
                    return {"ok": False, "error": str(e)}
            else:
                try:
                    await asyncio.wait_for(
                        asyncio.to_thread(platform_win.disable_dns_bypass_prevention),
                        timeout=15.0,
                    )
                    self._subsystems["wfp"] = {"ok": True, "enabled": False}
                    return {"ok": True, "wfp_enabled": False}
                except Exception as e:
                    logger.exception("set_wfp_enabled(False) failed")
                    self._subsystems["wfp"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
                    return {"ok": False, "error": str(e)}

    async def _disable_all(self) -> dict:
        if self._lifecycle_lock is None:
            self._lifecycle_lock = asyncio.Lock()
        async with self._lifecycle_lock:
            await self._shutdown_all()
            return {"ok": True}

    async def _shutdown_all(self) -> None:
        """幂等清理; 即使 _enable_all 中途失败也保证所有已创建的资源都被释放。"""
        self._running = False

        # 0. 先停后台守护循环
        for attr in ("_doh_refresh_task", "_guard_task"):
            task = getattr(self, attr, None)
            if task is not None:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
                setattr(self, attr, None)

        # 1. 恢复系统代理 (必须做, 否则浏览器打不开任何网站)
        try:
            if platform_win.is_windows():
                await asyncio.to_thread(platform_win.restore_system_proxy)
        except Exception as e:
            logger.error("restore system proxy failed: %r", e, exc_info=True)

        # 2. 恢复系统 DNS / 移除 WFP + 清理本地/系统 DNS 缓存(防止残留 127.0.0.1 拦截解析)
        if self._dns_server is not None:
            try:
                await self._dns_server.cache.invalidate_all()
            except Exception:
                pass
        try:
            if platform_win.is_windows() and platform_win.is_admin():
                await asyncio.to_thread(platform_win.disable_dns_bypass_prevention)
                await asyncio.to_thread(platform_win.disable_dns_interception)
        except Exception as e:
            logger.error("platform DNS cleanup failed: %r", e, exc_info=True)
        if platform_win.is_windows():
            try:
                await asyncio.to_thread(platform_win.flush_os_dns_cache)
            except Exception as e:
                logger.debug("shutdown flush_os_dns_cache failed: %r", e)

        # 2. 停各服务器(任一不存在就 skip)。stop() 加超时:防止 wait_closed() 在 3.13+ 等
        # 长生命周期盲隧道而永挂 → _shutdown_all 卡死 → _lifecycle_lock 一直被占 → 之后
        # 所有 enable/disable 超时(本次 bug 根因)。server 自身 stop() 也已 abort+超时。
        for srv_attr in ("_proxy_server", "_block_server", "_dns_server"):
            srv = getattr(self, srv_attr, None)
            if srv is not None:
                try:
                    await asyncio.wait_for(srv.stop(), timeout=8.0)
                except Exception as e:
                    logger.debug("stop %s error: %s", srv_attr, e)
                setattr(self, srv_attr, None)

        # 3. 停审计(最后停, 保证日志落盘)
        try:
            await get_audit_logger().stop()
            await get_stats().stop()
        except Exception:
            pass
        logger.info("netguard runtime stopped")

    async def _doh_refresh_loop(self) -> None:
        """每 6 小时重新解析 DoH 提供商的 IP 并刷新防火墙规则。"""
        interval = 6 * 3600
        while self._running:
            try:
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                break
            try:
                await asyncio.to_thread(platform_win.refresh_doh_block_ips)
            except Exception as e:
                logger.error("doh refresh iteration failed: %r", e, exc_info=True)

    async def _guard_loop(self) -> None:
        """每 30s 健康检查:
        a) 系统 DNS / HKCU 代理漂移 → 拉回来(纯同步,run in thread)
        b) DNS 子系统存活检查:结构性检查 transport 是否还开着(不发网络包)。

        历史教训:(b) 原本是对 127.0.0.1:53 发 DNS 探活查询,先用 asyncio
        ``query_udp`` 后改阻塞 socket,**两种都在实测环境里持续误报 timeout**
        (server 日志显示真实查询一直正常,探活包却收不到响应)。误报触发不必要的
        DNS 重启,重启窗口才是真正的断网。现已改为结构性检查 —— 几乎不会误报,
        所以阈值降回 3 次(90s)即可放心重启。

        触发场景:
        - Windows DHCP 续约把 DNS 改回路由器
        - 用户手动改 IPv4 设置
        - WiFi 切换 / 网卡热插拔
        - DNS server transport 异常关闭
        """
        interval = 30
        consec_probe_fail = 0
        last_probe_error: str = ""
        # 结构性检查几乎不误报,3 次连续失败(90s)即确认 DNS 真挂了 → 重启。
        probe_restart_threshold = 3
        while self._running:
            try:
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                break
            if not platform_win.is_windows():
                continue
            # (a) 状态漂移检查 —— 同步 to_thread
            try:
                await asyncio.to_thread(self._guard_tick)
            except Exception as e:
                logger.warning("guard tick failed: %r", e)
            # (b) DNS 子系统存活检查 —— 结构性检查,不发网络包
            if self._dns_server is not None and self._subsystems.get("dns", {}).get("ok"):
                ok, err = await self._probe_local_dns_detailed()
                if ok:
                    consec_probe_fail = 0
                    last_probe_error = ""
                else:
                    consec_probe_fail += 1
                    last_probe_error = err
                    logger.warning(
                        "DNS self-probe failed (consec=%d, err=%s)",
                        consec_probe_fail, err,
                    )
                    if consec_probe_fail >= probe_restart_threshold:
                        logger.error(
                            "DNS self-probe failed %dx → restarting DNS subsystem (last err=%s)",
                            probe_restart_threshold, last_probe_error,
                        )
                        consec_probe_fail = 0
                        try:
                            await self._restart_dns_subsystem()
                        except Exception as e:
                            logger.error("DNS restart failed: %r", e, exc_info=True)

    async def _probe_local_dns(self) -> bool:
        """旧接口保留兼容:返回 bool;新代码用 _probe_local_dns_detailed。"""
        ok, _ = await self._probe_local_dns_detailed()
        return ok

    async def _probe_local_dns_detailed(self) -> tuple[bool, str]:
        """结构性存活检查 —— 不发网络探活包。

        历史教训:先后用过 asyncio ``query_udp`` 和阻塞 socket 对 127.0.0.1:53 发
        探活查询,在实测环境里**都持续误报 timeout** —— DNS server 日志显示真实
        查询一直在正常处理,探活包却收不到响应(server 端日志里连探活查询都没出现,
        包根本没到)。loopback UDP 探活在该环境下不可靠,误报触发不必要的 DNS 重启,
        而重启窗口才是真正的断网。彻底放弃网络探活。

        改为结构性检查:DNS server 对象存在且 UDP transport 未关闭即视为健康。
        asyncio loop 整体卡死的极端场景本就无法靠本机制恢复(guard loop 自身也跑
        不动),不值得为它保留一个会误报的网络探活。

        返回 ``(ok, err_str)``。
        """
        srv = self._dns_server
        if srv is None:
            return False, "no_dns_server"
        transport = getattr(srv, "_transport", None)
        if transport is None:
            return False, "no_transport"
        try:
            if transport.is_closing():
                return False, "transport_closing"
        except Exception:  # noqa: BLE001 - is_closing 不该抛,抛了也不当致命
            pass
        return True, ""

    async def _restart_dns_subsystem(self) -> None:
        """强制重启 DNS server(loop 卡死或 server 崩溃后的复活)。

        只动 DNS 子系统,不碰 proxy / blockpage / 系统状态,最小爆炸半径。
        """
        async with (self._lifecycle_lock or asyncio.Lock()):
            # 旧 DNS server 强制停
            if self._dns_server is not None:
                try:
                    await asyncio.wait_for(self._dns_server.stop(), timeout=5.0)
                except Exception as e:
                    logger.warning("stop old DNS server failed: %r", e)
                self._dns_server = None
            # 重建
            try:
                new_srv = DNSServer()
                await asyncio.wait_for(new_srv.start(), timeout=10.0)
                self._dns_server = new_srv
                # 同步把新 DNS 缓存与解析器引用更新给运行中的代理,避免代理继续读已停旧实例的陈旧缓存
                if self._proxy_server is not None:
                    self._proxy_server._dns_cache = new_srv.cache
                    self._proxy_server._dns_resolver = new_srv.resolver
                self._subsystems["dns"] = {"ok": True, "restarted_at": now_iso()}
                logger.info("DNS subsystem restarted ok")
            except Exception as e:
                logger.error("DNS subsystem restart failed: %r", e, exc_info=True)
                self._subsystems["dns"] = {"ok": False, "error": f"restart_failed: {e}"}

    def _guard_tick(self) -> None:
        """同步执行(由 _guard_loop via to_thread 调起):检查并修复系统状态漂移。"""
        # 1. 系统 DNS:遍历活跃接口,任何一个不指向 127.0.0.1 都拉回来
        if (
            platform_win.is_admin()
            and self._dns_server is not None
            and self._subsystems.get("system_dns", {}).get("ok")
        ):
            drifted: list[tuple[str, list[str]]] = []
            for iface in platform_win.list_active_interfaces():
                cur = platform_win.get_current_dns(iface)
                if cur and cur != ["127.0.0.1"]:
                    drifted.append((iface, cur))
            if drifted:
                summary = ", ".join(f"{n}={ips}" for n, ips in drifted)
                logger.warning(
                    "system DNS drifted from 127.0.0.1 → %s; restoring", summary,
                )
                for iface, _orig in drifted:
                    platform_win.set_dns_to_local(iface)

        # 2. HKCU 代理:被改回去会让所有流量绕过我们的 8899 代理 → 关键词/JS 注入失效
        if (
            self._proxy_server is not None
            and self._subsystems.get("system_proxy", {}).get("ok")
        ):
            try:
                cur = platform_win._read_current_proxy_settings()
            except Exception as e:
                logger.debug("read proxy settings failed in guard: %r", e)
                cur = {}
            want_server = f"{PROXY_LISTEN_HOST}:{PROXY_LISTEN_PORT}"
            cur_server = str(cur.get("ProxyServer") or "")
            cur_enable = int(cur.get("ProxyEnable") or 0)
            system_drifted = cur_enable != 1 or cur_server != want_server
            # 服务以 SYSTEM 运行时,浏览器读的是交互用户 hive —— 必须单独检查它有没有漂移
            # (SYSTEM hive 没漂、但用户 hive 被改或从未设过的情况)。
            try:
                user_drifted = platform_win.interactive_users_proxy_drifted(want_server)
            except Exception as e:
                logger.debug("check interactive-user proxy drift failed: %r", e)
                user_drifted = False
            if system_drifted or user_drifted:
                logger.warning(
                    "proxy drifted: system(enable=%s server=%r) user_drifted=%s want=%r; restoring",
                    cur_enable, cur_server, user_drifted, want_server,
                )
                platform_win.set_system_proxy(PROXY_LISTEN_HOST, PROXY_LISTEN_PORT)

    def _on_close_browser_request(self, _params: dict) -> None:
        """监听到 close_browser 上报 → 杀常见浏览器进程。"""
        if not platform_win.is_windows():
            return
        targets = ["chrome.exe", "msedge.exe", "firefox.exe", "iexplore.exe", "brave.exe", "opera.exe"]
        for name in targets:
            try:
                subprocess.run(
                    ["taskkill", "/F", "/IM", name, "/T"],
                    capture_output=True, timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 单实例
# ---------------------------------------------------------------------------
_default_runtime: Runtime | None = None


def get_runtime() -> Runtime:
    global _default_runtime
    if _default_runtime is None:
        _default_runtime = Runtime()
    return _default_runtime

"""P2P 中继分流客户端模块。

文件分发时，服务端把文件先发给少数几台学生机（relay，临时服务器），其余学生机
改从同网段的 relay 拉取，降低服务器出口带宽。本模块负责 relay 角色的对外文件服务：

- 轻量 asyncio HTTP 服务（仿 ``netguard/blockpage/server.py`` 的 ``asyncio.start_server``），
  绑定 ``0.0.0.0:<port>``，支持 HTTP Range（下游断点续传需要）。
- 只服务被服务端授权的文件（``register_served_file`` 注入白名单）。
- 下游请求用 HMAC token 鉴权（密钥由服务端随分发下发，relay 本地校验，不回连服务器）。
- 启服时加 Windows 防火墙入站放行规则，停服时移除。
- ``probe_serve`` / ``probe_fetch`` 供系统设置页的连通性自检。

relay 内容对下游不可信由下游的 SHA256 校验兜底，本模块不承担信任。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse, parse_qs

from .base import BaseClientModule
from ..config import load_config, get_lan_ip

logger = logging.getLogger("client.p2p_relay")

_FW_RULE_NAME = "ClassroomP2PRelay"
_DEFAULT_PORT = 8770
_READ_CHUNK = 256 * 1024
_PROBE_BLOB = b"CLASSROOM-P2P-RELAY-PROBE-OK"


def make_relay_token(session_key: str, file_id: str, ttl_sec: int) -> str:
    """生成下游 relay 下载 token（服务端用相同算法，relay 用 ``validate`` 校验）。

    格式：``<exp>.<hmac_hex>``，``hmac = HMAC-SHA256(session_key, "<file_id>|<exp>")``。
    """
    exp = int(time.time()) + int(ttl_sec)
    msg = f"{file_id}|{exp}".encode("utf-8")
    sig = hmac.new(str(session_key).encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def _is_allowed_shop_resource_key(resource_key: str) -> bool:
    key = str(resource_key or "").strip()
    if key.startswith(("shop_asset:", "shop_runtime:")):
        return bool(key.split(":", 1)[1].strip())
    if key.startswith("pet_asset:"):
        aid = key.split(":", 1)[1].strip()
        return bool(aid) and "/" not in aid and "\\" not in aid and ".." not in aid
    return False


class P2PRelayClientModule(BaseClientModule):
    module_name = "p2p_relay"

    def __init__(self):
        self._cfg = load_config()
        self._event_reporter: Optional[callable] = None
        self._port = _DEFAULT_PORT
        self._enabled_hint = False  # 由 sync 配置下发，仅作预热提示
        self._shop_assets_enabled = False
        self._shop_asset_relay_key = ""
        self._shop_peer_ttl_sec = 1800

        # 后台 asyncio 事件循环（Python 回落 HTTP 服务跑在这里）
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._server = None
        self._started = False
        self._native_active = False
        self._fw_added = False
        self._lock = threading.Lock()
        self._peer_sem: Optional[asyncio.Semaphore] = None
        self._active_peers = 0
        self._reaper_task: Optional[asyncio.Task] = None

        # file_id -> {"path": Path, "sha256": str, "size": int,
        #             "session_key": str, "expires_at": float}
        self._served: Dict[str, dict] = {}
        self._served_assets: Dict[str, dict] = {}
        self._probe_armed = False

    def _resolve_max_peers(self) -> int:
        native_cfg = getattr(getattr(self, "_cfg", None), "native", None)
        try:
            n = int(getattr(native_cfg, "p2p_relay_max_peers", 16) or 16)
        except Exception:
            n = 16
        return max(1, min(128, n))

    def _should_use_native(self) -> bool:
        if getattr(self, "_force_python_fallback", False):
            return False
        cfg = getattr(self, "_cfg", None)
        if cfg is None:
            return False
        try:
            from . import xfer_native_client
            return xfer_native_client.is_available(cfg)
        except Exception:
            return False

    # ------------------------------------------------------------------
    # 对外接口（main_new / filetransfer 调用）
    # ------------------------------------------------------------------
    def set_event_reporter(self, reporter: callable) -> None:
        self._event_reporter = reporter

    def configure(
        self,
        *,
        port: Optional[int] = None,
        enabled: Optional[bool] = None,
        shop_assets_enabled: Optional[bool] = None,
        shop_asset_relay_key: Optional[str] = None,
        shop_peer_ttl_sec: Optional[int] = None,
    ) -> None:
        if port:
            try:
                p = int(port)
                if 1024 <= p <= 65535:
                    self._port = p
            except Exception:
                pass
        if enabled is not None:
            self._enabled_hint = bool(enabled)
        if shop_assets_enabled is not None:
            self._shop_assets_enabled = bool(shop_assets_enabled)
        if shop_asset_relay_key is not None:
            self._shop_asset_relay_key = str(shop_asset_relay_key or "")
        if shop_peer_ttl_sec:
            try:
                self._shop_peer_ttl_sec = max(60, min(86400, int(shop_peer_ttl_sec)))
            except Exception:
                pass
        if getattr(self, "_native_active", False) and shop_assets_enabled is not None:
            try:
                from . import xfer_native_client
                xfer_native_client.relay_config(shop_assets_enabled=self._shop_assets_enabled)
            except Exception:
                pass

    def register_served_file(
        self,
        *,
        file_id: str,
        path: str,
        sha256: str = "",
        size: int = 0,
        session_key: str = "",
        ttl_sec: int = 3600,
        port: Optional[int] = None,
        report_ready: bool = True,
    ) -> dict:
        """登记一个文件供下游 relay 拉取，并确保 HTTP 服务已启动。

        由 filetransfer 在 relay 角色下载完成后调用。返回 {ok, lan_ip, port, error}。
        """
        fid = str(file_id or "").strip()
        p = Path(str(path or ""))
        if not fid:
            return {"ok": False, "error": "missing file_id"}
        if not p.exists() or not p.is_file():
            return {"ok": False, "error": "served file not found"}
        if port:
            self.configure(port=port)

        if not self._ensure_started():
            res = {"ok": False, "error": "relay http server failed to start"}
            if report_ready:
                self._report_relay_ready(fid, res)
            return res

        ttl = max(60, int(ttl_sec or 3600))
        sha = str(sha256 or "").lower()
        skey = str(session_key or "")
        with self._lock:
            self._served[fid] = {
                "path": p,
                "sha256": sha,
                "size": int(size or 0),
                "session_key": skey,
                "expires_at": time.time() + ttl,
            }
        if getattr(self, "_native_active", False):
            try:
                from . import xfer_native_client
                reg = xfer_native_client.relay_register(
                    token=fid,
                    key=fid,
                    route="relay",
                    file_path=str(p),
                    ttl_sec=ttl,
                    sha256=sha,
                    session_key=skey,
                )
                if not reg.get("ok"):
                    logger.warning("native relay_register failed for %s: %s", fid, reg.get("error"))
            except Exception as exc:
                logger.warning("native relay_register exception for %s: %s", fid, exc)
        lan_ip = get_lan_ip()
        logger.info(
            "relay serving file_id=%s path=%s on %s:%s (native=%s)",
            fid, p.name, lan_ip or "0.0.0.0", self._port, getattr(self, "_native_active", False),
        )
        res = {"ok": True, "lan_ip": lan_ip, "port": self._port}
        if report_ready:
            self._report_relay_ready(fid, res)
        return res

    def unregister_served_file(self, file_id: str) -> None:
        fid = str(file_id or "").strip()
        with self._lock:
            self._served.pop(fid, None)
            remaining = len(self._served) + len(self._served_assets)
        if getattr(self, "_native_active", False) and fid:
            try:
                from . import xfer_native_client
                xfer_native_client.relay_unregister(fid, route="relay", key=fid)
            except Exception:
                pass
        if remaining == 0 and not self._probe_armed:
            self._stop()

    def register_served_asset(
        self,
        *,
        resource_key: str,
        path: str,
        size: int = 0,
        sha256: str = "",
        ext: str = "",
        ttl_sec: int = 1800,
        port: Optional[int] = None,
    ) -> dict:
        key = str(resource_key or "").strip()
        p = Path(str(path or ""))
        if not key:
            return {"ok": False, "error": "missing resource_key"}
        if not _is_allowed_shop_resource_key(key):
            return {"ok": False, "error": "invalid resource_key"}
        if not self._shop_assets_enabled:
            return {"ok": False, "error": "shop assets relay disabled"}
        if not p.exists() or not p.is_file():
            return {"ok": False, "error": "served asset not found"}
        if port:
            self.configure(port=port)
        if not self._ensure_started():
            return {"ok": False, "error": "relay http server failed to start"}
        ttl = max(60, int(ttl_sec or self._shop_peer_ttl_sec or 1800))
        sha = str(sha256 or "").lower()
        skey = str(self._shop_asset_relay_key or "")
        with self._lock:
            self._served_assets[key] = {
                "path": p,
                "sha256": sha,
                "size": int(size or 0),
                "ext": str(ext or ""),
                "session_key": skey,
                "expires_at": time.time() + ttl,
            }
        if getattr(self, "_native_active", False):
            try:
                from . import xfer_native_client
                xfer_native_client.relay_config(shop_assets_enabled=self._shop_assets_enabled)
                reg = xfer_native_client.relay_register(
                    token=key,
                    key=key,
                    route="shop_asset",
                    file_path=str(p),
                    ttl_sec=ttl,
                    sha256=sha,
                    session_key=skey,
                )
                if not reg.get("ok"):
                    logger.warning("native relay_register asset failed for %s: %s", key, reg.get("error"))
            except Exception as exc:
                logger.warning("native relay_register asset exception for %s: %s", key, exc)
        return {"ok": True, "resource_key": key, "lan_ip": get_lan_ip(), "port": self._port}

    def unregister_served_asset(self, resource_key: str) -> None:
        key = str(resource_key or "").strip()
        with self._lock:
            self._served_assets.pop(key, None)
            remaining = len(self._served) + len(self._served_assets)
        if getattr(self, "_native_active", False) and key:
            try:
                from . import xfer_native_client
                xfer_native_client.relay_unregister(key, route="shop_asset", key=key)
            except Exception:
                pass
        if remaining == 0 and not self._probe_armed:
            self._stop()

    # ------------------------------------------------------------------
    # 模块标准接口
    # ------------------------------------------------------------------
    def handle_command(self, action: str, data: dict) -> dict:
        payload = data if isinstance(data, dict) else {}
        try:
            if action == "probe_serve":
                return self._cmd_probe_serve(payload)
            if action == "probe_fetch":
                return self._cmd_probe_fetch(payload)
            if action == "serve_local_file":
                return self._cmd_serve_local_file(payload)
            if action == "unserve":
                self.unregister_served_file(str(payload.get("file_id", "") or ""))
                return {"ok": True}
            if action == "stop":
                self._probe_armed = False
                self._stop()
                return {"ok": True}
            return {"ok": False, "error": f"Unknown action: {action}"}
        except Exception as exc:
            logger.exception("p2p_relay handle_command failed: action=%s", action)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def handle_sync(self, action: str, data: dict) -> dict:
        payload = data if isinstance(data, dict) else {}
        if action == "p2p_relay_config":
            self.configure(
                port=payload.get("relay_port") or payload.get("port"),
                enabled=payload.get("enabled"),
                shop_assets_enabled=payload.get("shop_assets_enabled"),
                shop_asset_relay_key=payload.get("shop_asset_relay_key"),
                shop_peer_ttl_sec=payload.get("shop_peer_ttl_sec"),
            )
            logger.info("p2p_relay config synced: enabled=%s port=%s", self._enabled_hint, self._port)
            return {"ok": True}
        return {"ok": False, "error": f"sync not supported: {action}"}

    def get_status(self) -> dict:
        with self._lock:
            served = list(self._served.keys())
        return {
            "started": self._started,
            "port": self._port,
            "served_count": len(served),
            "served_asset_count": len(getattr(self, "_served_assets", {})),
            "shop_assets_enabled": self._shop_assets_enabled,
            "lan_ip": get_lan_ip(),
        }

    def get_config(self) -> dict:
        return {"port": self._port, "enabled_hint": self._enabled_hint}

    # ------------------------------------------------------------------
    # 自检（probe）命令
    # ------------------------------------------------------------------
    def _cmd_probe_serve(self, payload: dict) -> dict:
        if payload.get("relay_port") or payload.get("port"):
            self.configure(port=payload.get("relay_port") or payload.get("port"))
        self._probe_armed = True
        if not self._ensure_started():
            return {"ok": False, "error": "relay http server failed to start"}
        return {"ok": True, "lan_ip": get_lan_ip(), "port": self._port}

    def _cmd_probe_fetch(self, payload: dict) -> dict:
        host = str(payload.get("host", "") or "").strip()
        try:
            port = int(payload.get("port", self._port) or self._port)
        except Exception:
            port = self._port
        if not host:
            return {"ok": False, "error": "missing host"}
        url = f"http://{host}:{port}/probe"
        t0 = time.time()
        try:
            import httpx
            with httpx.Client(timeout=5.0, trust_env=False) as client:
                resp = client.get(url)
            latency_ms = int((time.time() - t0) * 1000)
            if resp.status_code == 200 and _PROBE_BLOB in resp.content:
                return {"ok": True, "latency_ms": latency_ms}
            return {"ok": False, "error": f"unexpected status={resp.status_code}", "latency_ms": latency_ms}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # ------------------------------------------------------------------
    # 源机直连 P2P：把本机已有文件直接挂到局域网 HTTP 供同网段目标机拉取
    # ------------------------------------------------------------------
    _BLOCKED_SYSTEM_PREFIXES = (
        "c:/windows",
        "c:/program files",
        "c:/program files (x86)",
        "c:/programdata",
        "c:/$recycle.bin",
        "c:/system volume information",
    )

    def _cmd_serve_local_file(self, payload: dict) -> dict:
        file_id = str(payload.get("file_id", "") or "").strip()
        raw_path = str(payload.get("path", "") or "").strip()
        session_key = str(payload.get("session_key", "") or "").strip()
        if not file_id or not raw_path or not session_key:
            return {"ok": False, "error": "file_id, path, session_key are required"}
        ttl_sec = max(60, int(payload.get("ttl_sec", 1800) or 1800))
        port = payload.get("port")

        def _worker() -> None:
            import hashlib
            from ..user_paths import expand_portable_path

            try:
                expanded = expand_portable_path(raw_path)
                target = Path(expanded).resolve()
            except Exception as exc:
                self._report_relay_ready(file_id, {"ok": False, "error": f"Invalid path: {exc}"})
                return

            norm = str(target).replace("\\", "/").lower()
            for prefix in self._BLOCKED_SYSTEM_PREFIXES:
                if norm == prefix or norm.startswith(prefix + "/"):
                    self._report_relay_ready(file_id, {"ok": False, "error": "Access to system directory denied"})
                    return

            if not target.exists() or not target.is_file():
                self._report_relay_ready(file_id, {"ok": False, "error": "File does not exist"})
                return

            try:
                size = int(target.stat().st_size)
                h = hashlib.sha256()
                with open(target, "rb") as f:
                    while True:
                        blk = f.read(1024 * 1024)
                        if not blk:
                            break
                        h.update(blk)
                sha256_hex = h.hexdigest()
            except Exception as exc:
                self._report_relay_ready(file_id, {"ok": False, "error": f"Read/hash failed: {exc}"})
                return

            res = self.register_served_file(
                file_id=file_id,
                path=str(target),
                sha256=sha256_hex,
                size=size,
                session_key=session_key,
                ttl_sec=ttl_sec,
                port=int(port) if port else None,
                report_ready=False,
            )
            res = dict(res)
            res.update({"filename": target.name, "size": size, "sha256": sha256_hex})
            self._report_relay_ready(file_id, res)

        threading.Thread(
            target=_worker, daemon=True, name=f"p2p-serve-{file_id[:8]}",
        ).start()
        return {"ok": True, "accepted": True, "file_id": file_id}

    # ------------------------------------------------------------------
    # 事件上报
    # ------------------------------------------------------------------
    def _report_relay_ready(self, file_id: str, res: dict) -> None:
        if not self._event_reporter:
            return
        try:
            data = {
                "file_id": file_id,
                "ok": bool(res.get("ok")),
                "lan_ip": res.get("lan_ip", ""),
                "port": res.get("port", self._port),
                "error": res.get("error", ""),
            }
            if res.get("filename"):
                data["filename"] = str(res["filename"])
            if res.get("size") is not None:
                data["size"] = int(res["size"])
            if res.get("sha256"):
                data["sha256"] = str(res["sha256"])
            self._event_reporter({
                "type": "event",
                "module": "p2p_relay",
                "action": "relay_ready",
                "data": data,
            })
        except Exception as exc:
            logger.debug("report relay_ready failed: %s", exc)

    # ------------------------------------------------------------------
    # HTTP 服务（优先原生 C++20 Winsock2 中继，不可用时回落后台 asyncio 线程）
    # ------------------------------------------------------------------
    def _ensure_started(self) -> bool:
        with self._lock:
            if self._started:
                return True

        if self._should_use_native():
            try:
                from . import xfer_native_client
                res = xfer_native_client.relay_start(
                    host="0.0.0.0",
                    port=self._port,
                    max_peers=self._resolve_max_peers(),
                    shop_assets_enabled=self._shop_assets_enabled,
                    probe_armed=self._probe_armed,
                )
                if res.get("ok"):
                    bound = int(res.get("port") or 0)
                    if bound > 0:
                        self._port = bound
                    self._native_active = True
                    self._started = True
                    self._add_firewall_rule()
                    logger.info("native relay http listening on 0.0.0.0:%s", self._port)
                    return True
                logger.warning("native relay_start failed (%s), falling back to Python asyncio", res.get("error"))
            except Exception as exc:
                logger.warning("native relay_start exception (%s), falling back to Python asyncio", exc)

        with self._lock:
            if self._started:
                return True
            try:
                self._thread = threading.Thread(target=self._run_loop, daemon=True, name="p2p-relay")
                self._thread.start()
            except Exception:
                logger.exception("failed to start relay loop thread")
                return False
        # 等待服务真正起来（最多 ~3s）
        for _ in range(60):
            if self._started:
                self._add_firewall_rule()
                return True
            time.sleep(0.05)
        logger.error("relay http server did not come up in time")
        return False

    def _run_loop(self) -> None:
        loop = None
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            loop.run_until_complete(self._serve_forever())
        except asyncio.CancelledError:
            pass
        except RuntimeError as exc:
            if "Event loop stopped before Future completed" not in str(exc):
                logger.exception("relay loop crashed")
        except Exception:
            logger.exception("relay loop crashed")
        finally:
            self._started = False
            if loop is not None:
                try:
                    pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                    for t in pending:
                        t.cancel()
                    if pending:
                        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                except Exception:
                    pass
                try:
                    loop.close()
                except Exception:
                    pass

    def _reap_expired_entries(self) -> int:
        now = time.time()
        removed = 0
        with self._lock:
            expired_files = [k for k, v in self._served.items() if now > float(v.get("expires_at", 0))]
            for k in expired_files:
                self._served.pop(k, None)
                removed += 1
            expired_assets = [k for k, v in self._served_assets.items() if now > float(v.get("expires_at", 0))]
            for k in expired_assets:
                self._served_assets.pop(k, None)
                removed += 1
        return removed

    async def _reaper_loop(self, interval_sec: float = 15.0) -> None:
        try:
            while True:
                await asyncio.sleep(interval_sec)
                self._reap_expired_entries()
        except asyncio.CancelledError:
            return

    async def _serve_forever(self) -> None:
        max_peers = self._resolve_max_peers()
        self._peer_sem = asyncio.Semaphore(max_peers)
        self._active_peers = 0
        try:
            self._server = await asyncio.start_server(self._on_client, host="0.0.0.0", port=self._port)
        except Exception:
            logger.exception("asyncio.start_server failed on port %s", self._port)
            self._started = False
            return
        self._reaper_task = asyncio.create_task(self._reaper_loop())
        self._started = True
        logger.info("relay http listening on 0.0.0.0:%s (python fallback, max_peers=%d)", self._port, max_peers)
        try:
            async with self._server:
                await self._server.serve_forever()
        except asyncio.CancelledError:
            pass
        finally:
            reaper = getattr(self, "_reaper_task", None)
            if reaper is not None and not reaper.done():
                reaper.cancel()
                try:
                    await reaper
                except (asyncio.CancelledError, Exception):
                    pass
            self._reaper_task = None

    def _stop(self) -> None:
        if getattr(self, "_native_active", False):
            try:
                from . import xfer_native_client
                xfer_native_client.relay_stop()
            except Exception:
                pass
            self._native_active = False
            self._started = False
            self._remove_firewall_rule()
            logger.info("native relay http stopped")
            return

        loop = self._loop
        server = self._server
        reaper = getattr(self, "_reaper_task", None)
        thread = self._thread
        if loop and not loop.is_closed():
            def _graceful_shutdown():
                if reaper is not None and not reaper.done():
                    reaper.cancel()
                if server is not None:
                    server.close()
                for task in asyncio.all_tasks(loop):
                    if not task.done():
                        task.cancel()
            try:
                loop.call_soon_threadsafe(_graceful_shutdown)
            except Exception:
                pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        self._started = False
        self._server = None
        self._loop = None
        self._thread = None
        self._reaper_task = None
        self._remove_firewall_rule()
        logger.info("relay http stopped")

    async def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        max_peers = self._resolve_max_peers()
        sem = getattr(self, "_peer_sem", None)
        if sem is not None and getattr(self, "_active_peers", 0) >= max_peers:
            try:
                await self._write_simple(writer, 503, "relay busy")
            except Exception:
                pass
            finally:
                try:
                    writer.close()
                except Exception:
                    pass
            return

        if sem is not None:
            await sem.acquire()
        self._active_peers = getattr(self, "_active_peers", 0) + 1
        try:
            # 读取请求行 + 头部
            request_line = await asyncio.wait_for(reader.readline(), timeout=10.0)
            if not request_line:
                writer.close()
                return
            try:
                method, raw_target, _ = request_line.decode("latin-1").split(" ", 2)
            except ValueError:
                await self._write_simple(writer, 400, "bad request")
                return

            headers: Dict[str, str] = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=10.0)
                if line in (b"\r\n", b"\n", b""):
                    break
                try:
                    k, v = line.decode("latin-1").split(":", 1)
                    headers[k.strip().lower()] = v.strip()
                except ValueError:
                    continue

            parsed = urlparse(raw_target)
            path = parsed.path
            query = parse_qs(parsed.query)

            if method.upper() not in ("GET", "HEAD"):
                await self._write_simple(writer, 405, "method not allowed")
                return

            if path == "/probe":
                await self._write_bytes(writer, 200, _PROBE_BLOB, content_type="application/octet-stream")
                return

            if path == "/relay":
                await self._handle_relay(writer, query, headers, head_only=(method.upper() == "HEAD"))
                return
            if path == "/shop-asset":
                await self._handle_shop_asset(writer, query, headers, head_only=(method.upper() == "HEAD"))
                return

            await self._write_simple(writer, 404, "not found")
        except asyncio.TimeoutError:
            try:
                await self._write_simple(writer, 408, "request timeout")
            except Exception:
                pass
        except Exception as exc:
            logger.debug("relay client handler error: %s", exc)
        finally:
            self._active_peers = max(0, getattr(self, "_active_peers", 1) - 1)
            if sem is not None:
                sem.release()
            try:
                writer.close()
            except Exception:
                pass

    async def _handle_relay(self, writer, query: dict, headers: dict, head_only: bool) -> None:
        file_id = (query.get("file_id", [""])[0] or "").strip()
        token = (query.get("token", [""])[0] or "").strip()
        with self._lock:
            entry = dict(self._served.get(file_id, {})) if file_id else {}
        if not entry:
            await self._write_simple(writer, 404, "file not served")
            return
        if time.time() > float(entry.get("expires_at", 0)):
            self.unregister_served_file(file_id)
            await self._write_simple(writer, 410, "relay session expired")
            return
        if not self._validate_token(file_id, token, str(entry.get("session_key", ""))):
            await self._write_simple(writer, 403, "invalid token")
            return
        await self._stream_entry(writer, entry, headers, head_only=head_only)

    async def _handle_shop_asset(self, writer, query: dict, headers: dict, head_only: bool) -> None:
        key = (query.get("key", [""])[0] or "").strip()
        token = (query.get("token", [""])[0] or "").strip()
        if not self._shop_assets_enabled:
            await self._write_simple(writer, 404, "asset not served")
            return
        with self._lock:
            entry = dict(self._served_assets.get(key, {})) if key else {}
        if not entry:
            await self._write_simple(writer, 404, "asset not served")
            return
        if time.time() > float(entry.get("expires_at", 0)):
            self.unregister_served_asset(key)
            await self._write_simple(writer, 410, "asset session expired")
            return
        if not self._validate_token(key, token, str(entry.get("session_key", ""))):
            await self._write_simple(writer, 403, "invalid token")
            return
        await self._stream_entry(writer, entry, headers, head_only=head_only)

    async def _stream_entry(self, writer, entry: dict, headers: dict, head_only: bool) -> None:
        path: Path = entry["path"]
        try:
            total = int(path.stat().st_size)
        except Exception:
            await self._write_simple(writer, 404, "file missing")
            return

        # Range 解析
        start, end = 0, total - 1
        status = 200
        range_hdr = headers.get("range", "")
        if range_hdr.startswith("bytes="):
            try:
                spec = range_hdr.split("=", 1)[1].split(",", 1)[0].strip()
                s, _, e = spec.partition("-")
                s, e = s.strip(), e.strip()
                if not s and e:
                    suffix = int(e)
                    if suffix <= 0:
                        await self._write_simple(writer, 416, "range not satisfiable")
                        return
                    start = max(0, total - suffix)
                    end = total - 1
                else:
                    if s:
                        start = int(s)
                    if e:
                        end = min(int(e), total - 1)
                if start < 0 or start >= total or end >= total or start > end:
                    await self._write_simple(writer, 416, "range not satisfiable")
                    return
                status = 206
            except Exception:
                start, end, status = 0, total - 1, 200

        length = end - start + 1
        resp_headers = [
            f"Content-Length: {length}",
            "Content-Type: application/octet-stream",
            "Accept-Ranges: bytes",
            "Connection: close",
        ]
        if status == 206:
            resp_headers.append(f"Content-Range: bytes {start}-{end}/{total}")

        head = self._status_line(status) + "\r\n" + "\r\n".join(resp_headers) + "\r\n\r\n"
        writer.write(head.encode("latin-1"))
        await writer.drain()
        if head_only:
            return

        # 流式发送文件区间（磁盘读取放到线程池，避免阻塞 asyncio 事件循环）
        sent = 0
        try:
            with open(path, "rb") as f:
                f.seek(start)
                while sent < length:
                    chunk = await asyncio.to_thread(f.read, min(_READ_CHUNK, length - sent))
                    if not chunk:
                        break
                    writer.write(chunk)
                    await writer.drain()
                    sent += len(chunk)
        except (ConnectionResetError, BrokenPipeError):
            pass
        except Exception as exc:
            logger.debug("relay stream error path=%s: %s", path, exc)

    @staticmethod
    def _validate_token(file_id: str, token: str, session_key: str) -> bool:
        if not token or not session_key:
            return False
        try:
            exp_str, _, sig = token.partition(".")
            exp = int(exp_str)
        except Exception:
            return False
        if time.time() > exp:
            return False
        msg = f"{file_id}|{exp}".encode("utf-8")
        expected = hmac.new(session_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, sig)

    # ------------------------------------------------------------------
    # HTTP 响应辅助
    # ------------------------------------------------------------------
    @staticmethod
    def _status_line(code: int) -> str:
        reasons = {
            200: "OK", 206: "Partial Content", 400: "Bad Request", 403: "Forbidden",
            404: "Not Found", 405: "Method Not Allowed", 408: "Request Timeout",
            410: "Gone", 416: "Range Not Satisfiable", 503: "Service Unavailable",
        }
        return f"HTTP/1.1 {code} {reasons.get(code, 'OK')}"

    async def _write_bytes(self, writer, code: int, body: bytes, content_type: str = "text/plain") -> None:
        head = (
            self._status_line(code) + "\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"Content-Type: {content_type}\r\n"
            "Connection: close\r\n\r\n"
        )
        writer.write(head.encode("latin-1") + body)
        await writer.drain()

    async def _write_simple(self, writer, code: int, message: str) -> None:
        await self._write_bytes(writer, code, message.encode("utf-8"))

    # ------------------------------------------------------------------
    # Windows 防火墙入站放行
    # ------------------------------------------------------------------
    def _run_netsh(self, args: list) -> int:
        try:
            p = subprocess.run(
                args, capture_output=True, text=False, shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return p.returncode
        except Exception as exc:
            logger.debug("netsh failed: %s", exc)
            return -1

    def _add_firewall_rule(self) -> None:
        if self._fw_added or os.name != "nt":
            return
        rule = f"{_FW_RULE_NAME}_{self._port}"
        # 先删后加，保证幂等
        self._run_netsh(["netsh", "advfirewall", "firewall", "delete", "rule", f"name={rule}"])
        code = self._run_netsh([
            "netsh", "advfirewall", "firewall", "add", "rule",
            f"name={rule}", "dir=in", "action=allow", "protocol=TCP",
            f"localport={self._port}", "profile=any",
        ])
        if code == 0:
            self._fw_added = True
            logger.info("firewall inbound rule added: %s tcp/%s", rule, self._port)
        else:
            logger.warning("failed to add firewall rule for tcp/%s (code=%s)", self._port, code)

    def _remove_firewall_rule(self) -> None:
        if not self._fw_added or os.name != "nt":
            return
        rule = f"{_FW_RULE_NAME}_{self._port}"
        self._run_netsh(["netsh", "advfirewall", "firewall", "delete", "rule", f"name={rule}"])
        self._fw_added = False

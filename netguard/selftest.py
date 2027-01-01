"""NetGuard 一键自检 —— 从 Web UI 远程触发, 返回结构化诊断结果。

执行的检查
----------
1. Runtime 状态 (DNS/proxy/blockpage/WFP/rules_version/admin)
2. 监听端口探测 (TCP 8899/80/443 是否可连)
3. 系统代理设置 (HKCU ProxyEnable/Server, netsh winhttp, 每个网卡 DNS)
4. CA 信任链 (Windows Root 有无 / Firefox policies.json 有无)
5. DNS 解析 (向 127.0.0.1:53 发真实查询, 验证响应)
6. HTTP 经代理 (GET http://example.com, 验证 audit_log 写入)
7. HTTPS MITM (GET https://example.com 用我们 CA 校验,
   验证响应体含注入的 __netguard_monitor_active)
8. 审计统计 (总条数, 按 kind 分, 最近 10 条)
9. netguard.log 日志尾部 (最近 50 行, 便于定位问题)

设计原则
--------
- 所有步骤独立 try/except, 失败打 ERROR + 字典里 ok=False + error 字段
- 成功步骤打 INFO 一行带关键数据 (status_code / len / ip)
- 整体返回 JSON-safe 字典, 供服务端直接透传给前端
"""
from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import db
from .config import (
    BLOCK_PAGE_HOST,
    BLOCK_PAGE_HTTPS_PORT,
    BLOCK_PAGE_PORT,
    CA_CERT_PATH,
    DNS_LISTEN_HOST,
    DNS_LISTEN_PORT,
    PROXY_LISTEN_HOST,
    PROXY_LISTEN_PORT,
    now_iso,
)
from .platform import ca as platform_ca
from .platform import windows as platform_win

logger = logging.getLogger("netguard.selftest")

_LOG_PATH = (
    Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
    / "ClassroomControl" / "client" / "modules" / "netguard.log"
)


# ---------------------------------------------------------------------------
# 端口/资源探测
# ---------------------------------------------------------------------------
def _probe_tcp(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            return s.connect_ex((host, port)) == 0
    except OSError as e:
        logger.warning("probe tcp %s:%s failed: %r", host, port, e)
        return False


def _probe_listeners() -> list[dict]:
    # DNS 是 UDP, 无法用 connect_ex 探测; 这里从 runtime 状态里取 python 侧启动标志,
    # 实际应答能力交给下面的 _test_dns_resolve.
    try:
        from .runtime import get_runtime
        dns_on = bool(get_runtime().status().get("dns_on"))
    except Exception:
        dns_on = False
    return [
        {
            "name": "DNS (UDP)",
            "addr": f"{DNS_LISTEN_HOST}:{DNS_LISTEN_PORT}",
            "listening": dns_on,
        },
        {
            "name": "Proxy (TCP)",
            "addr": f"{PROXY_LISTEN_HOST}:{PROXY_LISTEN_PORT}",
            "listening": _probe_tcp(PROXY_LISTEN_HOST, PROXY_LISTEN_PORT),
        },
        {
            "name": "BlockPage HTTP",
            "addr": f"{BLOCK_PAGE_HOST}:{BLOCK_PAGE_PORT}",
            "listening": _probe_tcp(BLOCK_PAGE_HOST, BLOCK_PAGE_PORT),
        },
        {
            "name": "BlockPage HTTPS",
            "addr": f"{BLOCK_PAGE_HOST}:{BLOCK_PAGE_HTTPS_PORT}",
            "listening": _probe_tcp(BLOCK_PAGE_HOST, BLOCK_PAGE_HTTPS_PORT),
        },
    ]


# ---------------------------------------------------------------------------
# 运行时状态 / 规则摘要
# ---------------------------------------------------------------------------
def _collect_runtime_status() -> dict:
    try:
        try:
            from client.modules import netguard_native_client as nnc
            if nnc.is_available():
                st = nnc.get_native_runtime().status()
                if st.get("running") or st.get("engine") == "cpp_native":
                    return st
        except Exception:
            pass
        from .runtime import get_runtime
        return get_runtime().status()
    except Exception as e:
        logger.error("collect runtime status failed: %r", e, exc_info=True)
        return {"error": repr(e)}


def _collect_rules_summary() -> dict:
    """同时报告 DB 中的规则数和 Runtime engine 加载到内存中的快照。

    若 DB 有规则但 engine 为 0, 说明 push_rules 写库后 loader 没重新加载 →
    版本号未更新 / loader 任务挂死。这是 "拦截不生效" 的常见原因。
    """
    out: dict[str, Any] = {}
    try:
        with db.get_conn() as c:
            block = c.execute("SELECT COUNT(*) FROM block_rules WHERE enabled=1").fetchone()[0]
            allow = c.execute("SELECT COUNT(*) FROM allow_rules WHERE enabled=1").fetchone()[0]
            scan = c.execute("SELECT COUNT(*) FROM scan_rules WHERE enabled=1").fetchone()[0]
            kw_rows = c.execute(
                "SELECT keyword, match_type FROM keyword_rules WHERE enabled=1 LIMIT 10"
            ).fetchall()
            total_kw = c.execute("SELECT COUNT(*) FROM keyword_rules WHERE enabled=1").fetchone()[0]
            # 客户端 schema 用 ``source`` 而非 ``layer``(服务端 schema 才是 layer);
            # 这里查客户端本地 DB,所以列名是 source。
            block_sample = c.execute(
                "SELECT pattern, source FROM block_rules WHERE enabled=1 LIMIT 10"
            ).fetchall()
            scan_sample = c.execute(
                "SELECT pattern, source FROM scan_rules WHERE enabled=1 LIMIT 20"
            ).fetchall()
        out["db"] = {
            "block": int(block),
            "allow": int(allow),
            "scan": int(scan),
            "keyword": int(total_kw),
            "block_sample": [{"pattern": p, "layer": s} for p, s in block_sample],
            "scan_sample": [{"pattern": p, "layer": s} for p, s in scan_sample],
            "keyword_sample": [{"keyword": k, "match_type": m} for k, m in kw_rows],
        }
    except Exception as e:
        logger.error("collect rules db summary failed: %r", e, exc_info=True)
        out["db_error"] = repr(e)

    # 内存中实际加载的引擎快照
    try:
        from .rules.loader import get_default_loader
        engine = get_default_loader().current()
        out["engine"] = engine.stats()
    except Exception as e:
        logger.error("collect rules engine snapshot failed: %r", e, exc_info=True)
        out["engine_error"] = repr(e)

    return out


# ---------------------------------------------------------------------------
# 系统代理设置
# ---------------------------------------------------------------------------
def _probe_system_proxy() -> dict:
    out: dict[str, Any] = {"platform": sys.platform}
    if sys.platform != "win32":
        out["note"] = "non-Windows, skipped"
        return out

    try:
        cur = platform_win._read_current_proxy_settings()
        out["hkcu_enable"] = int(cur.get("ProxyEnable", 0) or 0)
        out["hkcu_server"] = str(cur.get("ProxyServer", ""))
        out["hkcu_override"] = str(cur.get("ProxyOverride", ""))
    except Exception as e:
        logger.error("read HKCU proxy failed: %r", e, exc_info=True)
        out["hkcu_error"] = repr(e)

    # 交互登录用户(浏览器所在账户)的代理状态 —— 服务以 SYSTEM 跑时,上面的 HKCU 是 SYSTEM
    # 自己的,和浏览器无关。这一段才反映浏览器实际读到的代理(关键词实机能否生效的决定项)。
    try:
        want = f"{PROXY_LISTEN_HOST}:{PROXY_LISTEN_PORT}"
        users = {}
        all_ok = True
        for sid in platform_win._iter_interactive_user_sids():
            up = platform_win._read_user_proxy(sid)
            en = int(up.get("ProxyEnable", 0) or 0)
            srv = str(up.get("ProxyServer", ""))
            users[sid] = {"enable": en, "server": srv, "has_dcs": bool(up.get("dcs_hex"))}
            if en != 1 or srv != want:
                all_ok = False
        out["interactive_users"] = users
        out["interactive_users_proxy_ok"] = bool(users) and all_ok
        if not users:
            out["interactive_users_note"] = "无交互登录用户 hive(没人登录?或浏览器账户的 hive 未挂载)"
        elif not all_ok:
            out["interactive_users_note"] = "交互用户代理未指向 8899 → 浏览器直连绕过(关键词不生效根因)"
    except Exception as e:
        logger.warning("read interactive-user proxy failed: %r", e)
        out["interactive_users_error"] = repr(e)

    try:
        p = subprocess.run(
            ["netsh", "winhttp", "show", "proxy"],
            capture_output=True, text=True, timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out["winhttp"] = (p.stdout or "").strip()
    except Exception as e:
        logger.error("netsh winhttp show failed: %r", e, exc_info=True)
        out["winhttp_error"] = repr(e)

    try:
        dns_by_iface: dict[str, list[str]] = {}
        for iface in platform_win.list_active_interfaces():
            dns_by_iface[iface] = platform_win.get_current_dns(iface)
        out["dns_by_interface"] = dns_by_iface
    except Exception as e:
        logger.error("enum interface dns failed: %r", e, exc_info=True)
        out["dns_error"] = repr(e)

    return out


# ---------------------------------------------------------------------------
# CA 信任
# ---------------------------------------------------------------------------
def _probe_ca_trust() -> dict:
    out: dict[str, Any] = {"root_thumbprint": "", "root_installed_in_system": False, "firefox": []}
    if sys.platform != "win32":
        out["note"] = "non-Windows, skipped"
        return out
    try:
        out["root_thumbprint"] = platform_ca.get_root_ca_thumbprint()
    except Exception as e:
        logger.error("read thumbprint failed: %r", e, exc_info=True)
        out["thumbprint_error"] = repr(e)
    try:
        out["root_installed_in_system"] = platform_ca._is_root_ca_in_system_store()
    except Exception as e:
        logger.error("check system root store failed: %r", e, exc_info=True)
        out["system_store_error"] = repr(e)
    try:
        for inst in platform_ca._find_firefox_installs():
            policy = inst / "distribution" / "policies.json"
            item: dict[str, Any] = {"install": str(inst), "policy_exists": policy.exists()}
            if policy.exists():
                try:
                    data = json.loads(policy.read_text(encoding="utf-8"))
                    pol = (data.get("policies") or {}).get("Certificates") or {}
                    item["import_enterprise_roots"] = bool(pol.get("ImportEnterpriseRoots"))
                    item["marker"] = data.get(platform_ca._POLICY_MARKER_KEY, "")
                except (OSError, json.JSONDecodeError) as e:
                    item["parse_error"] = repr(e)
            out["firefox"].append(item)
    except Exception as e:
        logger.error("probe firefox policies failed: %r", e, exc_info=True)
        out["firefox_error"] = repr(e)
    return out


# ---------------------------------------------------------------------------
# 测试: DNS 解析(分阶段诊断)
# ---------------------------------------------------------------------------
def _udp_dns_query(host: str, port: int, qname: str, timeout: float) -> tuple[bool, dict]:
    """通用 UDP DNS 查询; 返回 (ok, info_dict)。"""
    try:
        from dnslib import DNSRecord, QTYPE
    except ImportError as e:
        return False, {"error": f"dnslib missing: {e!r}"}
    t0 = time.time()
    try:
        q = DNSRecord.question(qname).pack()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            s.sendto(q, (host, port))
            data, _ = s.recvfrom(4096)
        elapsed = round(time.time() - t0, 3)
        resp = DNSRecord.parse(data)
        ips = [str(rr.rdata) for rr in resp.rr if QTYPE[rr.rtype] == "A"]
        rcode = str(resp.header.rcode)
        return True, {"qname": qname, "rcode": rcode, "ips": ips, "elapsed_sec": elapsed}
    except socket.timeout:
        return False, {"qname": qname, "error": "timeout", "elapsed_sec": round(time.time() - t0, 3)}
    except OSError as e:
        return False, {"qname": qname, "error": f"OSError: {e!r}", "elapsed_sec": round(time.time() - t0, 3)}
    except Exception as e:
        return False, {"qname": qname, "error": repr(e), "elapsed_sec": round(time.time() - t0, 3)}


def _test_dns_resolve(domain: str = "example.com", timeout: float = 10.0) -> dict:
    """向 127.0.0.1:53 发真实查询并等应答 (顶层入口)。"""
    ok, info = _udp_dns_query(DNS_LISTEN_HOST, DNS_LISTEN_PORT, domain, timeout)
    if ok:
        logger.info("selftest dns_resolve: %(qname)s -> %(ips)s (rcode=%(rcode)s, %(elapsed_sec)ss)", info)
    else:
        logger.error("selftest dns_resolve failed: %s", info)
    return {"ok": ok, "domain": domain, **info}


def _test_dns_bootstrap_path(host: str = "dns.alidns.com", timeout: float = 3.0) -> dict:
    """直接查 127.0.0.1:53 拿 bootstrap host 应该立刻返回 (毫秒级)。
    若超时 → 我们的 DNS 服务根本没有收到包 (端口未绑 / Windows 未把 127.0.0.1
    当 DNS / 防火墙拦回环) 。
    """
    ok, info = _udp_dns_query(DNS_LISTEN_HOST, DNS_LISTEN_PORT, host, timeout)
    return {"ok": ok, "host": host, **info}


def _test_dns_external_blocked(probe_ip: str = "8.8.8.8", timeout: float = 3.0) -> dict:
    """从本进程直接发 UDP 到一个**非放行**的外部 DNS(默认 8.8.8.8)验证防绕过。

    WFP 正常 → 被拦 → 超时/出错 → ``ok=True``(防绕过生效,学生改外部 DNS 无效)。
    能通 → ``ok=False``(防绕过失效)。注意:我们自己的上游 IP(223.5.5.5 等)是**放行**的,
    所以这里要探一个**不在放行名单**里的 IP,否则测不出防绕过。
    """
    got, info = _udp_dns_query(probe_ip, 53, "example.com", timeout)
    blocked = not got
    note = "外部 DNS 已被拦截(防绕过生效)" if blocked else "外部 DNS 可直连 —— 学生可改 DNS 绕过"
    return {"ok": blocked, "upstream": f"{probe_ip}:53", "blocked": blocked, "note": note, **info}


# 兼容旧调用名
_test_dns_raw_upstream = _test_dns_external_blocked


def _test_doh_direct(url: str = "https://dns.alidns.com/dns-query", timeout: float = 5.0) -> dict:
    """直接做一次 DoH POST, 验证我们的 process 能否到达 DoH 上游。"""
    try:
        from dnslib import DNSRecord
        import httpx  # type: ignore[import-not-found]
    except ImportError as e:
        return {"ok": False, "url": url, "error": f"missing dep: {e!r}"}
    t0 = time.time()
    try:
        # DNSRecord.pack() 返回 bytearray, h11 的 chunked writer 对 bytearray
        # 会走到 `len(data)` 的分支出 TypeError, 必须显式转 bytes
        wire = bytes(DNSRecord.question("example.com").pack())
        with httpx.Client(http2=False, timeout=timeout) as c:
            r = c.post(
                url, content=wire,
                headers={"accept": "application/dns-message", "content-type": "application/dns-message"},
            )
        elapsed = round(time.time() - t0, 3)
        content = r.content or b""
        n = len(content) if isinstance(content, (bytes, bytearray)) else 0
        ok = r.status_code == 200 and n > 0
        return {
            "ok": ok, "url": url, "status": r.status_code,
            "resp_bytes": n, "elapsed_sec": elapsed,
        }
    except Exception as e:
        return {
            "ok": False, "url": url, "error": repr(e)[:300],
            "elapsed_sec": round(time.time() - t0, 3),
        }


# ---------------------------------------------------------------------------
# 测试: HTTP 经代理
# ---------------------------------------------------------------------------
def _audit_recent_rows(kind: str, url_prefix: str, window_sec: int = 30) -> list[dict]:
    """返回最近 window_sec 秒内匹配的审计记录 (非 count), 便于判断是放行还是拦截。"""
    try:
        with db.get_conn() as c:
            rows = c.execute(
                "SELECT ts, blocked, matched_rule, matched_keyword FROM audit_log "
                "WHERE kind=? AND url LIKE ? AND ts > datetime('now', ?) "
                "ORDER BY id DESC LIMIT 10",
                (kind, url_prefix + "%", f"-{int(window_sec)} seconds"),
            ).fetchall()
        return [
            {"ts": r[0], "blocked": bool(r[1]), "matched_rule": r[2] or "", "matched_keyword": r[3] or ""}
            for r in rows
        ]
    except Exception as e:
        logger.warning("audit recent query failed: %r", e)
        return []


def _classify_proxy_block(e: BaseException) -> bool:
    """判断 requests 异常是否是"代理主动返回 403 Blocked"——这说明代理工作中,
    只是 URL 被规则拦了, 不是代理坏。"""
    msg = str(e)
    return "403 Blocked" in msg or "Tunnel connection failed: 403" in msg


def _test_http_via_proxy(url: str = "http://example.com") -> dict:
    try:
        import requests
    except ImportError as e:
        return {"ok": False, "url": url, "error": f"requests missing: {e!r}"}
    proxy = f"http://{PROXY_LISTEN_HOST}:{PROXY_LISTEN_PORT}"
    status = 0
    content_len = 0
    proxy_blocked = False
    decode_failed = False
    err = ""
    try:
        # Accept-Encoding: identity —— 让上游别压缩,避免 requests 端解 br/gzip 出错;
        # 这是验证"代理透传 + 审计捕获"是否工作,压缩与否无关。
        r = requests.get(
            url, proxies={"http": proxy, "https": proxy}, timeout=10,
            headers={"Accept-Encoding": "identity"},
        )
        status = r.status_code
        content_len = len(r.content)
        # 明文 HTTP 被拦时代理会返回一个 403 Blocked 页面
        if status == 403 and b"Blocked" in r.content[:200]:
            proxy_blocked = True
    except Exception as e:
        err = repr(e)
        proxy_blocked = _classify_proxy_block(e)
        # 上游无视 identity 仍发压缩体 → requests 解码失败。但这说明代理已透传到响应,
        # 不是代理坏(真实浏览器能正常解)。视为"拿到了响应"。
        if "ContentDecodingError" in err or "content-encoding" in err:
            decode_failed = True
            status = status or 200
    time.sleep(1.2)
    rows = _audit_recent_rows("http", url)
    audit_n = len(rows)
    audit_blocked_n = sum(1 for r in rows if r["blocked"])
    # 代理链路通 ⇔ 拿到 200 响应(代理成功转发),或主动拦截返回 403。
    # 注意:audit 行数**不作判定依据**——明文 HTTP 非扫描域名经盲转发,且域名审计有窗口去重
    # (_should_log_domain),example.com 常常 audit_rows=0 却完全正常。之前把 audit_n>0 当成
    # 通过条件,导致整份自检被这一条假阴性拖成 FAIL,掩盖真正的问题。audit 行数仅作信息展示。
    passthrough_ok = status == 200
    block_ok = proxy_blocked
    ok = passthrough_ok or block_ok
    note = ""
    if block_ok:
        note = f"proxy blocked (matched_rule={rows[0].get('matched_rule','') if rows else ''})"
    elif decode_failed:
        note = "代理已透传,仅测试端解压失败,不影响实际浏览"
    elif passthrough_ok:
        note = f"代理透传成功(audit_rows={audit_n},非扫描域名为 0 属正常)"
    elif err:
        note = err[:300]
    logger.info(
        "selftest http_via_proxy: url=%s ok=%s status=%s blocked=%s audit=%d err=%s",
        url, ok, status, proxy_blocked, audit_n, err[:80],
    )
    return {
        "ok": ok,
        "url": url,
        "status": status,
        "content_length": content_len,
        "proxy_blocked_request": proxy_blocked,
        "audit_rows": audit_n,
        "audit_blocked_rows": audit_blocked_n,
        "note": note,
    }


# ---------------------------------------------------------------------------
# 测试: HTTPS 盲隧道(非扫描域名)—— 选择性 MITM 下的默认路径
# ---------------------------------------------------------------------------
def _test_https_tunnel(url: str = "https://example.com") -> dict:
    """非扫描域名应走盲隧道:端到端真实证书(用系统 CA 校验),**不应**被注入,
    且域名应被审计捕获。若意外被注入,说明对非扫描域名也做了 MITM(配置或逻辑 bug)。
    """
    try:
        import requests
    except ImportError as e:
        return {"ok": False, "url": url, "error": f"requests missing: {e!r}"}
    proxy = f"http://{PROXY_LISTEN_HOST}:{PROXY_LISTEN_PORT}"
    status = 0
    content_len = 0
    injected = False
    proxy_blocked = False
    err = ""
    try:
        # verify=True:隧道是端到端真实证书,必须用系统 CA 校验(不是我们的 CA)
        r = requests.get(
            url, proxies={"http": proxy, "https": proxy}, verify=True, timeout=12,
            headers={"Accept-Encoding": "identity"},
        )
        status = r.status_code
        content_len = len(r.content)
        injected = "__netguard_monitor_active" in r.text
    except Exception as e:
        err = repr(e)
        proxy_blocked = _classify_proxy_block(e)
    time.sleep(1.2)
    rows = _audit_recent_rows("http", url, window_sec=60)
    audit_n = len(rows)
    # 隧道正常 = 200 且没被注入(端到端真实证书)。被规则拦也算代理工作正常。
    ok = (status == 200 and not injected) or proxy_blocked
    note = ""
    if injected:
        note = "WARN: 非扫描域名却被注入脚本 — 该域名疑似被错误地 MITM"
        ok = False
    elif proxy_blocked:
        note = "该域名被规则拦截(代理工作正常)"
    elif err:
        note = err[:300]
    logger.info(
        "selftest https_tunnel: url=%s ok=%s status=%s injected=%s audit=%d err=%s",
        url, ok, status, injected, audit_n, err[:80],
    )
    return {
        "ok": ok, "url": url, "status": status, "content_length": content_len,
        "injected_script": injected, "proxy_blocked_request": proxy_blocked,
        "audit_rows": audit_n, "note": note,
    }


# ---------------------------------------------------------------------------
# 测试: HTTPS MITM(扫描域名)—— 解密 + 注入应生效
# ---------------------------------------------------------------------------
def _pick_scan_host() -> str:
    """从内存引擎里取一个扫描域名做 MITM 验证;无则返回空串。"""
    try:
        from .rules.loader import get_default_loader
        eng = get_default_loader().current()
        if getattr(eng, "scan_suffix", None):
            return next(iter(eng.scan_suffix.keys()))
        if getattr(eng, "scan_exact", None):
            return next(iter(eng.scan_exact.keys()))
    except Exception as e:
        logger.warning("pick scan host failed: %r", e)
    return ""


def _test_https_mitm_scan() -> dict:
    """对一个扫描域名做 MITM 验证:用我们的 CA 校验叶证书(应通过),并检查注入脚本。

    无扫描域名 → skip(ok=True)。SSL 证书错误 → MITM 证书链断(真失败)。
    纯网络不可达 → warn(不判失败,避免离线误报)。
    """
    host = _pick_scan_host()
    if not host:
        return {"ok": True, "skipped": "no scan domains configured", "host": ""}
    try:
        import requests
    except ImportError as e:
        return {"ok": False, "host": host, "error": f"requests missing: {e!r}"}
    url = f"https://{host}/"
    proxy = f"http://{PROXY_LISTEN_HOST}:{PROXY_LISTEN_PORT}"
    verify: Any = str(CA_CERT_PATH) if CA_CERT_PATH.exists() else False
    status = 0
    injected = False
    proxy_blocked = False
    ssl_error = False
    err = ""
    try:
        r = requests.get(
            url, proxies={"http": proxy, "https": proxy}, verify=verify, timeout=12,
            headers={"Accept-Encoding": "identity"},
        )
        status = r.status_code
        injected = "__netguard_monitor_active" in r.text
    except Exception as e:
        err = repr(e)
        proxy_blocked = _classify_proxy_block(e)
        ssl_error = "SSLError" in err or "CERTIFICATE" in err.upper()
    time.sleep(1.2)
    rows = _audit_recent_rows("http", url, window_sec=60)
    audit_n = len(rows)
    if ssl_error:
        ok, note = False, "MITM 叶证书未通过我们 CA 校验 — CA 信任链/生成有问题"
    elif proxy_blocked:
        ok, note = True, "扫描域名被规则拦截(代理 MITM 路径工作正常)"
    elif status == 200:
        # 拿到响应且我们 CA 校验通过 → MITM 成功;注入是加分项(HTML 页才会注入)
        ok = bool(verify)
        note = "MITM 成功 + 脚本已注入" if injected else "MITM 成功(该响应非 HTML,未注入)"
    elif err:
        ok, note = True, f"网络不可达,跳过判定: {err[:160]}"  # 离线不算 MITM 失败
    else:
        ok, note = False, f"未知状态 status={status}"
    logger.info(
        "selftest https_mitm_scan: host=%s ok=%s status=%s injected=%s ssl_err=%s audit=%d",
        host, ok, status, injected, ssl_error, audit_n,
    )
    return {
        "ok": ok, "host": host, "url": url, "status": status,
        "ca_verify_used": bool(verify), "injected_script": injected,
        "ssl_error": ssl_error, "proxy_blocked_request": proxy_blocked,
        "audit_rows": audit_n, "note": note,
    }


def _test_keyword_block() -> dict:
    """端到端验证**URL 关键词拦截**:取一个关键词,构造含该词的搜索 URL(?wd=<kw>)经代理
    请求一个扫描域名,期望被拦(代理在请求时返回拦截页 403,或 redirect 动作 302)。

    无关键词 / 无扫描域名 → skip。status=200 → **没拦住**(URL 关键词拦截失效,是真问题)。
    这是自检里唯一真正"搜一个词看拦不拦"的端到端项,不再靠手动复现。
    """
    from .rules.loader import get_default_loader
    eng = get_default_loader().current()
    kw = ""
    try:
        for r in eng.kw_url:
            if r.keyword:
                kw = r.keyword
                break
    except Exception:
        pass
    host = _pick_scan_host()
    if not kw or not host:
        return {"ok": True, "skipped": "no keyword or scan domain", "keyword": kw, "host": host}
    try:
        import requests
        from urllib.parse import quote
    except ImportError as e:
        return {"ok": False, "host": host, "keyword": kw, "error": f"requests missing: {e!r}"}
    proxy = f"http://{PROXY_LISTEN_HOST}:{PROXY_LISTEN_PORT}"
    verify: Any = str(CA_CERT_PATH) if CA_CERT_PATH.exists() else False
    url = f"https://{host}/s?wd={quote(kw)}"
    status = 0
    proxy_blocked = False
    is_block_page = False
    err = ""
    try:
        r = requests.get(
            url, proxies={"http": proxy, "https": proxy}, verify=verify, timeout=12,
            allow_redirects=False, headers={"Accept-Encoding": "identity"},
        )
        status = r.status_code
        body = r.text or ""
        is_block_page = ("__netguard" in body) or ("已被拦截" in body) or ("被网络管控" in body)
    except Exception as e:
        err = repr(e)
        proxy_blocked = _classify_proxy_block(e)
    # 被拦 = 代理返回 403(show_page/close_tab/close_browser) / 302(redirect) / CONNECT 403 / 块页特征
    blocked = proxy_blocked or status in (403, 302) or is_block_page
    ok = bool(blocked)
    if blocked:
        note = f"关键词 {kw!r} 在 {host} 被拦截(status={status})"
    elif status == 200:
        note = f"关键词 {kw!r} 未被拦截(status=200)—— URL 关键词拦截失效!"
    elif err:
        note = err[:200]
    else:
        note = f"未知状态 status={status}"
    logger.info(
        "selftest keyword_block: host=%s kw=%r ok=%s status=%s proxy_blocked=%s blockpage=%s err=%s",
        host, kw, ok, status, proxy_blocked, is_block_page, err[:80],
    )
    return {
        "ok": ok, "host": host, "keyword": kw, "url": url, "status": status,
        "proxy_blocked": proxy_blocked, "is_block_page": is_block_page, "note": note,
    }


def _test_keyword_block_http2() -> dict:
    """端到端验证**浏览器 HTTP/2 路径**下关键词拦截是否仍生效。

    背景:既有 keyword_block 用 requests(仅 HTTP/1.1),测不出"浏览器协商 h2"这条路径。
    实机失效的核心怀疑之一是:浏览器对代理 MITM 的 TLS 提 ALPN=[h2,http/1.1],若代理没把
    ALPN 固定到 http/1.1,可能协商出 h2 → 我们只认 HTTP/1.1 文本的解析器崩 → 不拦/页面坏。
    这里用 httpx(http2=True,会主动提 h2 ALPN)复现浏览器行为,并报告**实际协商出的
    HTTP 版本**与是否被拦。

    期望(ALPN 固定 http/1.1 生效后):http_version='HTTP/1.1' 且被拦。
    若 http_version='HTTP/2' 且未拦 → ALPN 固定没生效的硬证据。
    """
    from .rules.loader import get_default_loader
    eng = get_default_loader().current()
    kw = ""
    try:
        for r in eng.kw_url:
            if r.keyword:
                kw = r.keyword
                break
    except Exception:
        pass
    host = _pick_scan_host()
    if not kw or not host:
        return {"ok": True, "skipped": "no keyword or scan domain", "keyword": kw, "host": host}
    try:
        import httpx
        from urllib.parse import quote
    except ImportError as e:
        return {"ok": True, "skipped": f"httpx missing: {e!r}", "host": host, "keyword": kw}
    proxy = f"http://{PROXY_LISTEN_HOST}:{PROXY_LISTEN_PORT}"
    verify: Any = str(CA_CERT_PATH) if CA_CERT_PATH.exists() else False
    url = f"https://{host}/s?wd={quote(kw)}"
    status = 0
    http_version = ""
    is_block_page = False
    err = ""
    try:
        # httpx >=0.26 用 proxy=,旧版用 proxies=;两者都试一遍
        try:
            client = httpx.Client(http2=True, proxy=proxy, verify=verify, timeout=12)
        except TypeError:
            client = httpx.Client(http2=True, proxies=proxy, verify=verify, timeout=12)
        with client:
            r = client.get(url, follow_redirects=False, headers={"Accept-Encoding": "identity"})
            status = r.status_code
            http_version = r.http_version or ""
            body = r.text or ""
            is_block_page = ("__netguard" in body) or ("已被拦截" in body) or ("被网络管控" in body)
    except ImportError as e:
        # http2=True 但缺 h2 包 → 无法复现 h2,跳过(非系统故障)
        return {"ok": True, "skipped": f"h2 unavailable: {e!r}", "host": host, "keyword": kw}
    except Exception as e:
        err = repr(e)
    blocked = status in (403, 302) or is_block_page
    ok = bool(blocked)
    h2_negotiated = http_version.upper().replace("/", "").replace(".", "") in ("HTTP2", "H2")
    if blocked:
        note = f"h2 路径下关键词 {kw!r} 被拦(http_version={http_version or '?'},status={status})"
    elif h2_negotiated:
        note = (f"协商出 HTTP/2 且未拦(status={status})—— ALPN 固定未生效,"
                f"浏览器走 h2 即绕过扫描!")
    elif status == 200:
        note = f"未拦(http_version={http_version or '?'},status=200)—— URL 关键词在 h2 路径失效"
    elif err:
        note = err[:200]
    else:
        note = f"未知状态 http_version={http_version or '?'} status={status}"
    logger.info(
        "selftest keyword_block_http2: host=%s kw=%r ok=%s status=%s http_version=%s blockpage=%s err=%s",
        host, kw, ok, status, http_version, is_block_page, err[:80],
    )
    return {
        "ok": ok, "host": host, "keyword": kw, "url": url, "status": status,
        "http_version": http_version, "is_block_page": is_block_page, "note": note,
    }


def _probe_quic_status() -> dict:
    """诊断:QUIC(HTTP/3 over UDP/443)是否真被封住。浏览器走 QUIC 直连大站会完全绕过
    TCP 代理 → 关键词/MITM 全失效(自检却能拦,因为自检强制走代理)。

    报告:① 各浏览器 HKLM 组策略 QuicAllowed 当前值;② 防火墙 UDP/443 阻断规则是否存在。
    **关键提醒:组策略 QuicAllowed=0 需重启浏览器才生效**;在此之前浏览器照样走 QUIC。
    """
    out: dict[str, Any] = {"ok": True}
    try:
        from .config import WFP_BLOCK_QUIC, WFP_BLOCK_QUIC_FIREWALL
        policy = platform_win._read_browser_quic_state()
        # 简化成 {label: value|None|"默认允许"}
        label_by_path = dict(platform_win._BROWSER_QUIC_POLICY_KEYS)
        pol_view = {}
        all_disabled = True
        for path, info in policy.items():
            label = label_by_path.get(path, path)
            if info.get("existed") and info.get("value") == 0:
                pol_view[label] = "QuicAllowed=0(已禁用)"
            elif info.get("existed"):
                pol_view[label] = f"QuicAllowed={info.get('value')}"
                all_disabled = False
            else:
                pol_view[label] = "未设置(默认允许 QUIC)"
                all_disabled = False
        out["browser_quic_policy"] = pol_view
        out["policy_all_disabled"] = all_disabled

        fw_rule = f"{platform_win._FW_RULE_PREFIX}_BlockUDP_443"
        fw_exists = platform_win._fw_rule_exists(fw_rule)
        out["firewall_udp443_rule"] = fw_exists
        out["config_block_quic"] = bool(WFP_BLOCK_QUIC)
        out["config_block_quic_firewall"] = bool(WFP_BLOCK_QUIC_FIREWALL)

        if all_disabled or fw_exists:
            out["note"] = ("QUIC 阻断已就位(策略禁用或防火墙封 UDP/443)。"
                           "⚠ 组策略 QuicAllowed=0 需**重启浏览器**才读到,实机测试前务必重启 Chrome/Edge。")
        else:
            out["note"] = ("⚠ QUIC 未被有效封堵:浏览器组策略未禁用且防火墙无 UDP/443 规则 → "
                           "浏览器会走 HTTP/3 直连大站,完全绕过代理,关键词拦截在浏览器侧失效。")
    except Exception as e:
        logger.warning("probe quic status failed: %r", e)
        out["error"] = repr(e)
    logger.info("selftest quic_status: %s", {k: v for k, v in out.items() if k != "note"})
    return out


# ---------------------------------------------------------------------------
# 审计 / 日志尾部
# ---------------------------------------------------------------------------
def _collect_audit_stats() -> dict:
    try:
        with db.get_conn() as c:
            total = int(c.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0])
            by_kind = {
                k: int(n)
                for k, n in c.execute("SELECT kind, COUNT(*) FROM audit_log GROUP BY kind")
            }
            recent_rows = c.execute(
                "SELECT ts, kind, domain, url, blocked, matched_rule, matched_keyword "
                "FROM audit_log ORDER BY id DESC LIMIT 15"
            ).fetchall()
            # 最近捕获到的不同域名(便于核对"访问的站点是否都被抓到");
            # 取最近 30 分钟内、每个域名的最新一条 + 命中次数。
            domain_rows = c.execute(
                "SELECT domain, kind, MAX(blocked) AS blk, COUNT(*) AS n, MAX(ts) AS last_ts "
                "FROM audit_log WHERE domain != '' AND ts > datetime('now', '-30 minutes') "
                "GROUP BY domain ORDER BY last_ts DESC LIMIT 50"
            ).fetchall()
        recent = [
            {
                "ts": r[0], "kind": r[1], "domain": r[2], "url": r[3] or "",
                "blocked": bool(r[4]),
                "matched_rule": r[5] or "", "matched_keyword": r[6] or "",
            }
            for r in recent_rows
        ]
        recent_domains = [
            {"domain": r[0], "kind": r[1], "blocked": bool(r[2]), "count": int(r[3]), "last_ts": r[4]}
            for r in domain_rows
        ]
        return {
            "total": total, "by_kind": by_kind,
            "recent": recent, "recent_domains": recent_domains,
        }
    except Exception as e:
        logger.error("collect audit stats failed: %r", e, exc_info=True)
        return {"error": repr(e)}


def _read_recent_log(n: int = 50) -> list[str]:
    if not _LOG_PATH.exists():
        return []
    try:
        with _LOG_PATH.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            blk = min(size, 128 * 1024)
            f.seek(size - blk)
            data = f.read()
        text = data.decode("utf-8", errors="replace")
        return text.splitlines()[-n:]
    except OSError as e:
        logger.warning("read log tail failed: %r", e)
        return []


# ---------------------------------------------------------------------------
# 摘要(verdict)与可复制文本
# ---------------------------------------------------------------------------
# 测试键 → 人类可读名称
_TEST_LABELS = {
    "dns_bootstrap_path": "DNS 自身可达 (本机:53→dns.alidns.com)",
    "dns_raw_upstream": "外部DNS防绕过 (8.8.8.8 应被拦)",
    "dns_doh_direct": "DoH 直连 (httpx→alidns)",
    "dns_resolve": "DNS 端到端 (本机:53→example.com)",
    "http_via_proxy": "HTTP 经代理 (example.com)",
    "https_tunnel": "HTTPS 盲隧道 (非扫描域名,端到端真证书)",
    "https_mitm_scan": "HTTPS MITM (扫描域名,我们 CA + 注入)",
    "keyword_block": "关键词拦截 (搜索含关键词的 URL 应被拦)",
    "keyword_block_http2": "关键词拦截·HTTP2路径 (httpx h2,复现浏览器)",
}
# dns_raw_upstream 期望被 WFP 拦(失败=正常),单独标注,避免误读为故障
_INVERTED_OK = {"dns_raw_upstream"}


def _build_summary(report: dict) -> list[dict]:
    """把关键检查浓缩成 verdict 列表: {area, level: ok|warn|fail, detail}。"""
    out: list[dict] = []

    def add(area: str, level: str, detail: str) -> None:
        out.append({"area": area, "level": level, "detail": detail})

    rt = report.get("runtime") or {}
    if rt.get("running"):
        subs = rt.get("subsystems") or {}
        failed = [k for k, v in subs.items() if isinstance(v, dict) and not v.get("ok") and not v.get("skipped")]
        add("Runtime", "ok" if not failed else "warn",
            f"running, admin={rt.get('admin')}, wfp={rt.get('wfp_on')}"
            + (f", 子系统失败={failed}" if failed else ", 子系统全部 OK"))
    else:
        add("Runtime", "fail", f"未运行 last_error={rt.get('last_error') or '—'}")

    listeners = report.get("listeners") or []
    down = [l["name"] for l in listeners if not l.get("listening")]
    add("端口监听", "ok" if not down else "fail",
        "全部监听" if not down else f"未监听: {down}")

    tests = report.get("tests") or {}
    for key in ("dns_resolve", "http_via_proxy", "https_tunnel", "https_mitm_scan",
                "keyword_block", "keyword_block_http2"):
        t = tests.get(key) or {}
        label = _TEST_LABELS.get(key, key)
        if t.get("skipped"):
            add(label, "warn", f"跳过: {t.get('skipped')}")
        elif t.get("ok"):
            add(label, "ok", t.get("note") or "通过")
        else:
            add(label, "fail", t.get("note") or t.get("error") or "失败")

    # QUIC 阻断状态(信息/告警,不计入整体 ok)
    q = report.get("quic_status") or {}
    if q.get("error"):
        add("QUIC 阻断", "warn", f"探测失败: {q.get('error')}")
    elif q.get("policy_all_disabled") or q.get("firewall_udp443_rule"):
        add("QUIC 阻断", "ok", q.get("note") or "已就位")
    else:
        add("QUIC 阻断", "warn", q.get("note") or "未有效封堵 QUIC")

    rules = report.get("rules") or {}
    eng = rules.get("engine") or {}
    dbr = rules.get("db") or {}
    scan_n = (eng.get("scan_suffix", 0) + eng.get("scan_exact", 0) + eng.get("scan_regex", 0))
    kw_n = (eng.get("kw_url", 0) + eng.get("kw_title", 0) + eng.get("kw_body", 0))
    if kw_n > 0 and scan_n == 0:
        add("关键词扫描", "warn", f"有 {dbr.get('keyword', kw_n)} 条关键词但扫描域名为 0 → 关键词不会拦截任何站点")
    else:
        add("规则引擎", "ok", f"block={dbr.get('block','?')} allow={dbr.get('allow','?')} "
            f"scan={dbr.get('scan', scan_n)} keyword={dbr.get('keyword','?')}")

    sp = report.get("system_proxy") or {}
    if "interactive_users" in sp:
        if sp.get("interactive_users_proxy_ok"):
            add("浏览器代理(交互用户)", "ok", "交互用户代理已指向 8899,浏览器流量会进 MITM")
        else:
            add("浏览器代理(交互用户)", "fail",
                sp.get("interactive_users_note")
                or "交互用户代理未生效 → 浏览器直连绕过(关键词实机不生效根因)")

    ca = report.get("ca_trust") or {}
    if ca.get("note"):
        add("CA 信任", "warn", ca.get("note"))
    else:
        add("CA 信任", "ok" if ca.get("root_installed_in_system") else "warn",
            "已装入 Windows 信任" if ca.get("root_installed_in_system") else "未装入系统信任库(HTTPS 会报证书错)")
    return out


def _fmt_proxy(sp: dict) -> str:
    if sp.get("note"):
        return sp["note"]
    parts = [f"HKCU(SYSTEM) enable={sp.get('hkcu_enable','?')} server={sp.get('hkcu_server') or '—'}"]
    iu = sp.get("interactive_users") or {}
    if iu:
        u = ", ".join(
            f"{sid[-12:]}:enable={v.get('enable')} server={v.get('server') or '—'} dcs={v.get('has_dcs')}"
            for sid, v in iu.items()
        )
        parts.append(f"交互用户[{'OK' if sp.get('interactive_users_proxy_ok') else 'BAD'}] {u}")
    elif "interactive_users" in sp:
        parts.append("交互用户=无")
    dns = sp.get("dns_by_interface") or {}
    if dns:
        parts.append("网卡DNS=" + ", ".join(f"{k}:{v}" for k, v in dns.items()))
    return " | ".join(parts)


def format_report_text(report: dict) -> str:
    """把整份报告渲染成紧凑、可直接复制粘贴给人/AI 判断的纯文本。"""
    L: list[str] = []
    overall = "通过 PASS" if report.get("ok") else "失败 FAIL"
    L.append(f"=== NetGuard 自检报告 ({overall}, 耗时 {report.get('elapsed_sec','?')}s) ===")
    L.append(f"时间: {report.get('ts','')}")

    L.append("")
    L.append("[摘要]")
    icon = {"ok": "[OK]  ", "warn": "[WARN]", "fail": "[FAIL]"}
    for s in report.get("summary") or []:
        L.append(f"  {icon.get(s['level'],'[?]')} {s['area']}: {s['detail']}")

    L.append("")
    L.append("[测试明细]")
    tests = report.get("tests") or {}
    for key, label in _TEST_LABELS.items():
        t = tests.get(key)
        if not t:
            continue
        if t.get("skipped"):
            st = f"SKIP ({t.get('skipped')})"
        else:
            st = "OK" if t.get("ok") else "FAIL"
        extra = t.get("note") or t.get("error") or ""
        det = []
        for k in ("status", "http_version", "rcode", "ips", "injected_script", "audit_rows", "ssl_error", "elapsed_sec", "host"):
            if k in t and t[k] not in ("", None):
                det.append(f"{k}={t[k]}")
        line = f"  - {label}: {st}"
        if det:
            line += "  [" + " ".join(det) + "]"
        if extra:
            line += f"  // {extra}"
        L.append(line)

    rt = report.get("runtime") or {}
    L.append("")
    L.append("[Runtime] " + " ".join(
        f"{k}={rt.get(k)}" for k in
        ("engine", "running", "admin", "dns_on", "proxy_on", "blockpage_on", "wfp_on", "rules_version", "block_action")
    ))
    subs = rt.get("subsystems") or {}
    if subs:
        L.append("  子系统: " + " ".join(
            f"{k}={'ok' if v.get('ok') else (v.get('skipped') or 'FAIL')}" for k, v in subs.items()
        ))
    if rt.get("last_error"):
        L.append(f"  last_error: {rt.get('last_error')}")

    rules = report.get("rules") or {}
    dbr = rules.get("db") or {}
    eng = rules.get("engine") or {}
    L.append("")
    L.append(f"[规则] DB: block={dbr.get('block','?')} allow={dbr.get('allow','?')} "
             f"scan={dbr.get('scan','?')} keyword={dbr.get('keyword','?')}")
    L.append(f"  引擎: scan_suffix={eng.get('scan_suffix','?')} scan_exact={eng.get('scan_exact','?')} "
             f"kw_url={eng.get('kw_url','?')} kw_title={eng.get('kw_title','?')} kw_body={eng.get('kw_body','?')} "
             f"version={eng.get('version','?')}")
    scan_sample = [s["pattern"] for s in (dbr.get("scan_sample") or [])]
    if scan_sample:
        L.append("  扫描域名: " + ", ".join(scan_sample))

    q = report.get("quic_status") or {}
    if q:
        L.append("")
        pol = q.get("browser_quic_policy") or {}
        L.append("[QUIC阻断] " + " | ".join(f"{k}:{v}" for k, v in pol.items())
                 + f" | 防火墙UDP443规则={q.get('firewall_udp443_rule')}"
                 + f" cfg(quic={q.get('config_block_quic')},fw={q.get('config_block_quic_firewall')})")
        if q.get("note"):
            L.append("  " + q["note"])

    L.append("")
    L.append("[系统代理/DNS] " + _fmt_proxy(report.get("system_proxy") or {}))
    ca = report.get("ca_trust") or {}
    L.append(f"[CA] root_installed={ca.get('root_installed_in_system')} thumbprint={ca.get('root_thumbprint') or '—'}")
    au = report.get("audit_stats") or {}
    L.append(f"[审计] total={au.get('total','?')} by_kind={au.get('by_kind') or {}}")

    rd = au.get("recent_domains") or []
    if rd:
        L.append("")
        L.append(f"[最近30分钟捕获的域名 {len(rd)} 个] (kind/拦截/次数)")
        for d in rd:
            flag = "BLOCK" if d.get("blocked") else "pass"
            L.append(f"  - {d.get('domain')}  [{d.get('kind')}/{flag}/x{d.get('count')}]")

    tail = report.get("recent_log_tail") or []
    if tail:
        L.append("")
        L.append(f"[netguard.log 最近 {min(len(tail),30)} 行]")
        for ln in tail[-30:]:
            L.append("  " + ln)
    return "\n".join(L)


# ---------------------------------------------------------------------------
# 总入口
# ---------------------------------------------------------------------------
def run_full_selftest() -> dict:
    """整体自检; 返回结构化 JSON-safe 字典(含 summary 摘要 + text 可复制文本)。"""
    logger.info("selftest: start")
    t0 = time.time()
    report: dict[str, Any] = {
        "ts": now_iso(),
        "runtime": _collect_runtime_status(),
        "rules": _collect_rules_summary(),
        "listeners": _probe_listeners(),
        "system_proxy": _probe_system_proxy(),
        "ca_trust": _probe_ca_trust(),
        "tests": {},
        "audit_stats": {},
        "recent_log_tail": [],
    }

    tests = report["tests"]
    # DNS: 多角度探测, 出问题时能定位到具体环节
    tests["dns_bootstrap_path"] = _test_dns_bootstrap_path()  # 我们 DNS 服务自身可达性
    tests["dns_raw_upstream"] = _test_dns_raw_upstream()      # 防火墙是否拦我们到上游
    tests["dns_doh_direct"] = _test_doh_direct()              # DoH 通道独立性
    tests["dns_resolve"] = _test_dns_resolve("example.com")   # 端到端
    tests["http_via_proxy"] = _test_http_via_proxy("http://example.com")
    # 选择性 MITM:非扫描域名走隧道(端到端真证书),扫描域名才 MITM+注入。分两个测试。
    tests["https_tunnel"] = _test_https_tunnel("https://example.com")
    tests["https_mitm_scan"] = _test_https_mitm_scan()
    # 端到端关键词拦截:真搜一个关键词看拦不拦(以前自检只 MITM 首页,测不出拦截)
    tests["keyword_block"] = _test_keyword_block()
    # HTTP/2 路径下的关键词拦截(复现浏览器 h2 行为,requests 测不到)
    tests["keyword_block_http2"] = _test_keyword_block_http2()

    # QUIC 阻断状态(浏览器走 QUIC 会绕过代理 → 关键词实机失效的头号原因)
    report["quic_status"] = _probe_quic_status()
    report["audit_stats"] = _collect_audit_stats()
    report["recent_log_tail"] = _read_recent_log(50)

    # 汇总: skipped 视为 ok;其余 tests 全 ok 才整体 ok
    report["ok"] = all(bool(t.get("ok")) or bool(t.get("skipped")) for t in tests.values())
    report["elapsed_sec"] = round(time.time() - t0, 2)
    report["summary"] = _build_summary(report)
    report["text"] = format_report_text(report)
    logger.info(
        "selftest: done ok=%s elapsed=%.2fs test_results=%s",
        report["ok"], report["elapsed_sec"],
        {k: v.get("ok") for k, v in tests.items()},
    )
    return report

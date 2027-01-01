"""Windows 平台层 —— netsh DNS + WinINET 代理 + WFP 防绕过

netsh
-----
- 枚举活跃网络接口
- 把它们的 DNS 指向 127.0.0.1
- 保存原始 DNS 以便停用时恢复

WinINET / WinHTTP 代理
----------------------
- HKCU 注册表写 ProxyEnable/ProxyServer/ProxyOverride (无需 admin)
- InternetSetOption 广播通知活跃进程 (让 Chrome/Edge 无需重启)
- netsh winhttp 覆盖 LocalSystem 服务走的 WinHTTP (需 admin, 失败只 WARN)
- 原值存盘以便禁用时回滚

WFP (Windows Filtering Platform)
--------------------------------
在当前实现中用命令行工具 ``netsh advfirewall firewall`` 加防火墙规则代替底层
WFP API(后者需要 driver/C 扩展)。功能差一点但足以阻断学生绕过:

- 阻止 UDP 53 / 853 出流量(DoT)
- 阻止 TCP 53 / 853
- 阻止到已知 DoH 主机的 TCP 443(靠 IP 黑名单, 启动时解析 + 6h 刷新)

所有操作都 idempotent, 反复调用安全。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import logging
import socket
import subprocess
import sys
from pathlib import Path
from typing import Iterable, Optional

from ..config import (
    APP_DIR,
    DNS_UPSTREAM_ALLOW_IPS,
    WFP_BLOCK_PORTS_TCP,
    WFP_BLOCK_PORTS_UDP,
    WFP_BLOCK_QUIC,
    WFP_BLOCK_QUIC_FIREWALL,
    WFP_DOH_BLOCK_HOSTS,
    ensure_dirs,
)

logger = logging.getLogger("netguard.platform.windows")

_STATE_FILE = APP_DIR / "platform_state.json"
_FW_RULE_PREFIX = "NetGuardClassroom"

# 系统代理默认 bypass 名单: 本地回环 + .local 内网 + 私网段常用前缀
_DEFAULT_PROXY_BYPASS = "<local>;127.0.0.1;localhost;*.local;10.*;172.16.*;172.17.*;172.18.*;172.19.*;172.20.*;172.21.*;172.22.*;172.23.*;172.24.*;172.25.*;172.26.*;172.27.*;172.28.*;172.29.*;172.30.*;172.31.*;192.168.*"


# ---------------------------------------------------------------------------
# 通用
# ---------------------------------------------------------------------------
def is_windows() -> bool:
    return sys.platform == "win32"


def is_admin() -> bool:
    if not is_windows():
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _run(cmd: list[str]) -> tuple[int, str]:
    """运行子进程并合并 stdout+stderr。

    用 ``text=False`` 自行解码避免 Windows 默认 GBK 在遇到外文输出时 raise;
    优先尝试 GBK / OEM 代码页,再回退 UTF-8,最终 ``errors="replace"`` 保证不抛。
    """
    try:
        p = subprocess.run(
            cmd, capture_output=True, text=False, shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out_bytes = (p.stdout or b"") + (p.stderr or b"")
        for enc in ("gbk", "cp936", "utf-8"):
            try:
                return p.returncode, out_bytes.decode(enc)
            except UnicodeDecodeError:
                continue
        return p.returncode, out_bytes.decode("utf-8", errors="replace")
    except Exception as e:
        return -1, str(e)


def _load_state() -> dict:
    try:
        return json.loads(_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    ensure_dirs()
    try:
        _STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# DNS 接管
# ---------------------------------------------------------------------------
def list_active_interfaces() -> list[str]:
    """返回已连接的网络接口名 (netsh 视角)。"""
    if not is_windows():
        return []
    code, out = _run(["netsh", "interface", "show", "interface"])
    if code != 0:
        return []
    names: list[str] = []
    for line in out.splitlines():
        if "Connected" in line or "已连接" in line:
            # 最后一列是名称
            parts = line.split()
            if len(parts) >= 4:
                names.append(" ".join(parts[3:]))
    return names


_IPV4_RE = __import__("re").compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")


def get_current_dns(iface: str) -> list[str]:
    """从 netsh 输出里提取该接口的 DNS 服务器列表。

    中文 / 英文输出格式不同,中文是 ``通过 DHCP 配置的 DNS 服务器:   192.168.1.1`` 同一行,
    英文是 ``Statically Configured DNS Servers: 8.8.8.8`` 同一行 + 后续行追加。
    所以扫每行的 IPv4 字面量,跳过 IPv6,去重保序。
    """
    code, out = _run(["netsh", "interface", "ip", "show", "dnsservers", f"name={iface}"])
    if code != 0:
        return []
    seen: set[str] = set()
    servers: list[str] = []
    for line in out.splitlines():
        for m in _IPV4_RE.findall(line):
            if m in seen:
                continue
            seen.add(m)
            servers.append(m)
    return servers


def set_dns_to_local(iface: str) -> bool:
    code, _ = _run([
        "netsh", "interface", "ip", "set", "dns",
        f"name={iface}", "static", "127.0.0.1", "primary",
    ])
    return code == 0


def restore_dns_dhcp(iface: str) -> bool:
    code, _ = _run(["netsh", "interface", "ip", "set", "dns", f"name={iface}", "dhcp"])
    return code == 0


def enable_dns_interception() -> dict[str, list[str]]:
    """把所有活跃接口的 DNS 设为 127.0.0.1, 并保存原配置。返回 {iface: [原 DNS]}."""
    if not is_windows() or not is_admin():
        logger.warning(
            "enable_dns_interception: skipped (windows=%s admin=%s)",
            is_windows(), is_admin(),
        )
        return {}
    saved = {}
    ifaces = list_active_interfaces()
    for iface in ifaces:
        cur = get_current_dns(iface)
        if cur and cur != ["127.0.0.1"]:
            saved[iface] = cur
        ok = set_dns_to_local(iface)
        logger.info(
            "DNS interception: iface=%r original=%s -> 127.0.0.1 (set_ok=%s)",
            iface, cur, ok,
        )
    state = _load_state()
    state["saved_dns"] = saved
    _save_state(state)
    logger.info(
        "DNS interception enabled on %d iface(s); saved originals for %d iface(s)",
        len(ifaces), len(saved),
    )
    return saved


def disable_dns_interception() -> None:
    if not is_windows():
        return
    state = _load_state()
    saved: dict[str, list[str]] = state.get("saved_dns", {}) or {}
    ifaces = list_active_interfaces()
    restored_dhcp: list[str] = []
    restored_static: list[str] = []
    for iface in ifaces:
        original = saved.get(iface)
        if not original:
            ok = restore_dns_dhcp(iface)
            restored_dhcp.append(f"{iface}({'ok' if ok else 'fail'})")
            continue
        # 清空再设
        _run(["netsh", "interface", "ip", "set", "dns", f"name={iface}", "static", original[0], "primary"])
        for i, server in enumerate(original[1:], start=2):
            _run(["netsh", "interface", "ip", "add", "dns", f"name={iface}", server, f"index={i}"])
        restored_static.append(f"{iface}={original}")
    state["saved_dns"] = {}
    _save_state(state)
    logger.info(
        "DNS interception disabled: dhcp=%s static=%s",
        restored_dhcp or "-", restored_static or "-",
    )


def flush_os_dns_cache() -> bool:
    """刷新 Windows 系统 DNS 解析器缓存 (DnsFlushResolverCache, <1ms)。

    规则热变更或启停管控后调用,避免 OS 缓存中残留旧解析记录(127.0.0.1 或真实 IP)。
    """
    if not is_windows():
        return False
    try:
        dnsapi = ctypes.windll.dnsapi
        dnsapi.DnsFlushResolverCache.restype = ctypes.wintypes.BOOL
        ok = bool(dnsapi.DnsFlushResolverCache())
        if ok:
            logger.debug("OS DNS resolver cache flushed")
        return ok
    except Exception as e:
        logger.debug("DnsFlushResolverCache failed: %r", e)
        return False


# ---------------------------------------------------------------------------
# WinINET 系统代理 (HKCU) + WinHTTP (LocalSystem 服务)
# ---------------------------------------------------------------------------
_WININET_SETTINGS_KEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
_INTERNET_OPTION_SETTINGS_CHANGED = 39
_INTERNET_OPTION_REFRESH = 37


def _read_current_proxy_settings() -> dict:
    """只读: 读 HKCU 当前代理设置, 失败返回空 dict。"""
    if not is_windows():
        return {}
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError as e:
        logger.warning("winreg unavailable (non-Windows?): %r", e)
        return {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WININET_SETTINGS_KEY) as k:
            def _get(name: str, default=None):
                try:
                    v, _ = winreg.QueryValueEx(k, name)
                    return v
                except FileNotFoundError:
                    return default
            return {
                "ProxyEnable": int(_get("ProxyEnable", 0) or 0),
                "ProxyServer": str(_get("ProxyServer", "") or ""),
                "ProxyOverride": str(_get("ProxyOverride", "") or ""),
                "AutoConfigURL": str(_get("AutoConfigURL", "") or ""),
            }
    except OSError as e:
        logger.warning("read current proxy settings failed: %r", e)
        return {}


def _is_our_proxy_server(server: str) -> bool:
    """该 ProxyServer 串是否指向我们自己的 MITM 监听口(127.0.0.1:8899)。

    用于避免把"我们设的代理"当成用户的原始代理存盘/恢复 —— 否则停用 NetGuard 后浏览器
    仍指向已死的 8899 → ERR_PROXY_CONNECTION_FAILED 全断网。串可能是 "127.0.0.1:8899"
    或 per-protocol 形式 "http=127.0.0.1:8899;https=127.0.0.1:8899",故用子串匹配。
    """
    if not server:
        return False
    from ..config import PROXY_LISTEN_HOST, PROXY_LISTEN_PORT
    s = str(server).strip().lower()
    port = str(int(PROXY_LISTEN_PORT))
    needles = {
        f"{str(PROXY_LISTEN_HOST).lower()}:{port}",
        f"127.0.0.1:{port}",
        f"localhost:{port}",
    }
    return any(n in s for n in needles)


def _sanitize_saved_proxy(d: dict) -> dict:
    """规整"原始代理"快照:若它其实指向我们自己的 8899(上一次非干净停止留下的残留被当成
    了原值),改写成禁用态,确保恢复时把浏览器置为直连而不是指回已死的代理。"""
    if not d:
        return d
    if _is_our_proxy_server(str(d.get("ProxyServer", "") or "")):
        out = dict(d)
        out["ProxyEnable"] = 0
        out["ProxyServer"] = ""
        out["ProxyOverride"] = ""
        if "dcs_hex" in out:
            out["dcs_hex"] = ""
        return out
    return d


def _clear_proxy_in_hive(root, prefix: str) -> bool:
    """把指定 hive(HKCU 或 HKU\\<sid>)的代理强制清为直连:ProxyEnable=0 + 删 ProxyServer/
    Override + 删 DCS blob。prefix 为 "" (HKCU) 或 "<sid>\\" (HKU)。"""
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return False
    ok = False
    try:
        with winreg.CreateKeyEx(root, f"{prefix}{_WININET_SETTINGS_KEY}", 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 0)
            for v in ("ProxyServer", "ProxyOverride"):
                try:
                    winreg.DeleteValue(k, v)
                except FileNotFoundError:
                    pass
        ok = True
    except OSError as e:
        logger.warning("clear proxy hive %s failed: %r", prefix or "HKCU(SYSTEM)", e)
    try:
        with winreg.CreateKeyEx(root, f"{prefix}{_DCS_KEY_PATH}", 0, winreg.KEY_SET_VALUE) as k:
            try:
                winreg.DeleteValue(k, _DCS_VALUE)
            except FileNotFoundError:
                pass
    except OSError:
        pass
    return ok


def _force_clear_our_proxy_everywhere() -> int:
    """安全网:把任何仍指向我们 8899 的 hive(SYSTEM 自身 HKCU + 各交互用户 HKU\\<sid>)
    强制清为直连。停用 NetGuard 后绝不能留浏览器指向已死代理(否则 ERR_PROXY_CONNECTION_FAILED
    全断网)。无论 restore 是否成功/被污染,都兜一道。返回实际清理的 hive 数。"""
    if not is_windows():
        return 0
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return 0
    cleared = 0
    cur = _read_current_proxy_settings()
    if _is_our_proxy_server(str(cur.get("ProxyServer", "") or "")):
        if _clear_proxy_in_hive(winreg.HKEY_CURRENT_USER, ""):
            cleared += 1
            logger.warning("force-cleared residual NetGuard proxy in SYSTEM HKCU")
    for sid in _iter_interactive_user_sids():
        up = _read_user_proxy(sid)
        if not _is_our_proxy_server(str(up.get("ProxyServer", "") or "")):
            continue
        if _clear_proxy_in_hive(winreg.HKEY_USERS, f"{sid}\\"):
            cleared += 1
            logger.warning("force-cleared residual NetGuard proxy in HKU\\%s", sid)
    if cleared:
        _notify_wininet_change()
    return cleared


def _write_hkcu_proxy(enable: bool, server: str, override: str) -> bool:
    if not is_windows():
        return False
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError as e:
        logger.error("winreg unavailable, cannot write HKCU proxy: %r", e)
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, _WININET_SETTINGS_KEY, 0, winreg.KEY_SET_VALUE
        ) as k:
            winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 1 if enable else 0)
            if enable:
                winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, server)
                winreg.SetValueEx(k, "ProxyOverride", 0, winreg.REG_SZ, override)
                # 写完 manual proxy 后,清掉 AutoConfigURL,避免 PAC 抢占
                for v in ("AutoConfigURL", "AutoConfigUrl"):
                    try:
                        winreg.DeleteValue(k, v)
                    except FileNotFoundError:
                        pass
            else:
                # 禁用时只关闭开关, 保留 ProxyServer 字段以免后续启用找不到默认
                try:
                    winreg.DeleteValue(k, "ProxyServer")
                except FileNotFoundError:
                    pass
                try:
                    winreg.DeleteValue(k, "ProxyOverride")
                except FileNotFoundError:
                    pass
        # **同步设置 DefaultConnectionSettings**:Chromium 标签页读代理走
        # WinHttpGetIEProxyConfigForCurrentUser(),它只认这个 blob。仅写 ProxyEnable+
        # ProxyServer 注册表值是不够的。用官方 InternetSetOption API 让 WinINET 自己
        # 序列化 blob(手搓二进制易格式错位 → 浏览器退回直连)。
        if enable:
            _save_original_dcs_once()
            _apply_per_connection_proxy(enable=True, server=server, override=override)
        return True
    except OSError as e:
        logger.error(
            "write HKCU proxy failed: enable=%s server=%s override=%s err=%r",
            enable, server, override, e, exc_info=True,
        )
        return False


# WinINET 系统代理 —— 用官方 INTERNET_PER_CONNECTION_OPTION API
# ---------------------------------------------------------------------------
# 历史 bug:旧实现手搓 DefaultConnectionSettings 二进制 blob 直接写注册表。该 blob 是
# WinINET 私有格式,手搓极易格式错位 —— 一旦 Windows 解析失败,
# WinHttpGetIEProxyConfigForCurrentUser()(Chromium/Edge 标签页读代理的入口)就拿不到
# 代理串 → 浏览器退回 WPAD/直连,8899 收不到任何标签页流量,关键词拦截全失效。
#
# 正确做法:调 InternetSetOption(INTERNET_OPTION_PER_CONNECTION_OPTION) —— 这正是
# IE/Edge "局域网设置" 对话框内部用的官方 API,由 WinINET 自己把 DCS blob 序列化好,
# 格式零风险。我们只声明 FLAGS / PROXY_SERVER / PROXY_BYPASS 三个选项。
_DCS_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings\Connections"
_DCS_VALUE = "DefaultConnectionSettings"

_INTERNET_OPTION_PER_CONNECTION_OPTION = 75
_INTERNET_PER_CONN_FLAGS = 1
_INTERNET_PER_CONN_PROXY_SERVER = 2
_INTERNET_PER_CONN_PROXY_BYPASS = 3
_PROXY_TYPE_DIRECT = 0x01
_PROXY_TYPE_PROXY = 0x02


class _IpcoValue(ctypes.Union):
    _fields_ = [
        ("dwValue", ctypes.wintypes.DWORD),
        ("pszValue", ctypes.wintypes.LPWSTR),
        ("ftValue", ctypes.wintypes.FILETIME),
    ]


class _INTERNET_PER_CONN_OPTION(ctypes.Structure):
    _fields_ = [
        ("dwOption", ctypes.wintypes.DWORD),
        ("Value", _IpcoValue),
    ]


class _INTERNET_PER_CONN_OPTION_LIST(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.wintypes.DWORD),
        ("pszConnection", ctypes.wintypes.LPWSTR),
        ("dwOptionCount", ctypes.wintypes.DWORD),
        ("dwOptionError", ctypes.wintypes.DWORD),
        ("pOptions", ctypes.POINTER(_INTERNET_PER_CONN_OPTION)),
    ]


def _save_original_dcs_once() -> None:
    """首次修改前把原始 DefaultConnectionSettings 整块存盘,disable 时原样写回。"""
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return
    state = _load_state()
    if "saved_dcs_hex" in state:
        return
    cur = b""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _DCS_KEY_PATH) as k:
            val, _ = winreg.QueryValueEx(k, _DCS_VALUE)
            cur = bytes(val)
    except FileNotFoundError:
        cur = b""
    except OSError as e:
        logger.debug("read original DCS failed: %r", e)
        return
    state["saved_dcs_hex"] = cur.hex()
    _save_state(state)


def _apply_per_connection_proxy(enable: bool, server: str, override: str) -> bool:
    """用 InternetSetOption(PER_CONNECTION_OPTION) 设置/清除 LAN 连接的系统代理。

    enable=True : FLAGS=DIRECT|PROXY, PROXY_SERVER=server, PROXY_BYPASS=override
    enable=False: FLAGS=DIRECT(纯直连)

    WinINET 收到后自己把 DefaultConnectionSettings blob 序列化好(WPAD/PAC 位自然
    清零),Chromium/Edge 标签页经 WinHttpGetIEProxyConfigForCurrentUser() 读到的
    就是正确的手动代理 —— 不再依赖手搓二进制。
    """
    if not is_windows():
        return False
    try:
        if enable:
            opts = (_INTERNET_PER_CONN_OPTION * 3)()
            opts[0].dwOption = _INTERNET_PER_CONN_FLAGS
            opts[0].Value.dwValue = _PROXY_TYPE_DIRECT | _PROXY_TYPE_PROXY
            opts[1].dwOption = _INTERNET_PER_CONN_PROXY_SERVER
            opts[1].Value.pszValue = server
            opts[2].dwOption = _INTERNET_PER_CONN_PROXY_BYPASS
            opts[2].Value.pszValue = override
            count = 3
        else:
            opts = (_INTERNET_PER_CONN_OPTION * 1)()
            opts[0].dwOption = _INTERNET_PER_CONN_FLAGS
            opts[0].Value.dwValue = _PROXY_TYPE_DIRECT
            count = 1

        lst = _INTERNET_PER_CONN_OPTION_LIST()
        lst.dwSize = ctypes.sizeof(_INTERNET_PER_CONN_OPTION_LIST)
        lst.pszConnection = None  # None = 默认 LAN 连接
        lst.dwOptionCount = count
        lst.dwOptionError = 0
        lst.pOptions = opts

        wininet = ctypes.WinDLL("wininet", use_last_error=True)
        wininet.InternetSetOptionW.argtypes = [
            ctypes.c_void_p, ctypes.wintypes.DWORD, ctypes.c_void_p, ctypes.wintypes.DWORD,
        ]
        wininet.InternetSetOptionW.restype = ctypes.wintypes.BOOL
        ok = wininet.InternetSetOptionW(
            None, _INTERNET_OPTION_PER_CONNECTION_OPTION,
            ctypes.byref(lst), ctypes.sizeof(lst),
        )
        if not ok:
            logger.warning(
                "InternetSetOption PER_CONNECTION failed: GetLastError=%s",
                ctypes.get_last_error(),
            )
            return False
        logger.info(
            "system proxy applied via InternetSetOption: enable=%s server=%s "
            "(WinINET serialized DCS; WPAD/PAC off)",
            enable, server if enable else "-",
        )
        return True
    except Exception as e:  # noqa: BLE001 - 代理设置失败不能让客户端崩
        logger.warning("_apply_per_connection_proxy failed: %r", e)
        return False


def _log_browser_proxy_policy() -> None:
    """诊断:浏览器若被组策略 ProxyMode/ProxySettings 锁定,会无视系统代理,标签页
    流量永远不进 8899。把检测到的策略打到日志,便于排查"代理已设但仍不命中"。"""
    if not is_windows():
        return
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return
    checks = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Policies\Microsoft\Edge", "Edge/HKLM"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Policies\Microsoft\Edge", "Edge/HKCU"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Policies\Google\Chrome", "Chrome/HKLM"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Policies\Google\Chrome", "Chrome/HKCU"),
    ]
    for hive, path, label in checks:
        try:
            with winreg.OpenKey(hive, path) as k:
                for name in ("ProxyMode", "ProxySettings"):
                    try:
                        v, _ = winreg.QueryValueEx(k, name)
                    except FileNotFoundError:
                        continue
                    logger.warning(
                        "browser proxy policy detected: %s %s=%r — 该浏览器可能无视系统"
                        "代理,标签页流量不会进 8899(需移除此组策略)",
                        label, name, v,
                    )
        except FileNotFoundError:
            continue
        except OSError:
            continue


def _restore_dcs_from_state() -> None:
    """禁用时恢复 DefaultConnectionSettings。

    优先把首次修改前存盘的原始 blob 原样写回(那是 Windows 自己生成的,格式必然
    合法);没有存盘记录则用官方 API 设回纯直连。
    """
    if not is_windows():
        return
    state = _load_state()
    hexstr = state.get("saved_dcs_hex")
    restored = False
    if hexstr:
        try:
            import winreg  # type: ignore[import-not-found]
            existing = _read_system_dcs_blob()
            restored_blob = _dcs_with_bumped_counter(bytes.fromhex(hexstr), existing)
            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER, _DCS_KEY_PATH, 0, winreg.KEY_SET_VALUE,
            ) as k:
                winreg.SetValueEx(
                    k, _DCS_VALUE, 0, winreg.REG_BINARY, restored_blob,
                )
            logger.info("DefaultConnectionSettings restored from saved original")
            restored = True
        except (OSError, ValueError) as e:
            logger.warning("restore DCS from saved blob failed: %r; falling back to direct", e)
    if not restored:
        # 没存盘 / 原本就没有 DCS / 写回失败 → 用官方 API 设回纯直连
        _apply_per_connection_proxy(enable=False, server="", override="")
    if "saved_dcs_hex" in state:
        state.pop("saved_dcs_hex", None)
        _save_state(state)


def _notify_wininet_change() -> None:
    """广播 InternetSetOption 让正在运行的浏览器立即重读代理设置。"""
    if not is_windows():
        return
    try:
        wininet = ctypes.windll.wininet
        wininet.InternetSetOptionW(0, _INTERNET_OPTION_SETTINGS_CHANGED, 0, 0)
        wininet.InternetSetOptionW(0, _INTERNET_OPTION_REFRESH, 0, 0)
        logger.debug("broadcasted WinINET settings-changed")
    except OSError as e:
        logger.warning("broadcast WinINET settings-changed failed: %r", e)


def _set_winhttp_proxy(host: str, port: int) -> bool:
    """通过 netsh 设置 LocalSystem 服务用的 WinHTTP 代理; 需要 admin。"""
    code, out = _run(["netsh", "winhttp", "set", "proxy", f"{host}:{port}"])
    if code == 0:
        return True
    logger.warning(
        "netsh winhttp set proxy failed (admin=%s): code=%s out=%s",
        is_admin(), code, out.strip()[:300],
    )
    return False


def _reset_winhttp_proxy() -> bool:
    code, out = _run(["netsh", "winhttp", "reset", "proxy"])
    if code == 0:
        return True
    logger.warning("netsh winhttp reset proxy failed: code=%s out=%s", code, out.strip()[:300])
    return False


# ---------------------------------------------------------------------------
# 交互登录用户(浏览器所在账户)的系统代理 —— 服务以 SYSTEM 运行时的关键修复
# ---------------------------------------------------------------------------
# 根因:nssm 把客户端以 SYSTEM 账户运行,_write_hkcu_proxy / InternetSetOption 都作用在
# **SYSTEM 自己的 HKCU**(HKU\S-1-5-18)。学生浏览器跑在交互登录用户(如 Administrator)下,
# 读的是**它自己的 HKCU**(ProxyEnable=0、无 ProxyServer)→ 浏览器直连、永不进 8899 →
# 关键词/MITM 全失效(自检却能拦,因为自检进程也是 SYSTEM,和被设代理的 hive 一致)。
#
# 修复:把代理同时写进每个交互登录用户的 hive(HKU\<S-1-5-21-...>)。DCS blob 不手搓——
# 直接复制 SYSTEM HKCU 里由官方 InternetSetOption 序列化好的那一份(内容与用户无关,只需
# 把头部的计数器 +1 让目标用户的 WinINET 认为是更新版),沿用既有"零格式风险"的思路。
def _iter_interactive_user_sids() -> list[str]:
    """枚举 HKEY_USERS 下真实交互登录用户的 SID(S-1-5-21-...,跳过 _Classes 辅助 hive
    与 SYSTEM/LocalService/NetworkService 等服务账户)。只有已登录用户的 hive 才挂载,
    所以浏览器在用 → 其 hive 必在。"""
    if not is_windows():
        return []
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return []
    sids: list[str] = []
    try:
        with winreg.OpenKey(winreg.HKEY_USERS, "", 0, winreg.KEY_ENUMERATE_SUB_KEYS) as root:
            i = 0
            while True:
                try:
                    sid = winreg.EnumKey(root, i)
                except OSError:
                    break
                i += 1
                if sid.startswith("S-1-5-21-") and not sid.endswith("_Classes"):
                    sids.append(sid)
    except OSError as e:
        logger.debug("enumerate HKU sids failed: %r", e)
    return sids


def _read_system_dcs_blob() -> bytes:
    """读 SYSTEM(当前进程)HKCU 里已由官方 API 序列化好的 DefaultConnectionSettings。"""
    if not is_windows():
        return b""
    try:
        import winreg  # type: ignore[import-not-found]
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _DCS_KEY_PATH) as k:
            val, _ = winreg.QueryValueEx(k, _DCS_VALUE)
            return bytes(val) if val else b""
    except FileNotFoundError:
        return b""
    except OSError as e:
        logger.debug("read SYSTEM DCS blob failed: %r", e)
        return b""


def _dcs_with_bumped_counter(blob: bytes, existing: bytes) -> bytes:
    """DCS blob 头部偏移 4 的小端 DWORD 是修改计数器,WinINET 只在计数器更新时重读。
    把它设为 max(本blob, 目标用户现有blob) + 1,确保目标用户的浏览器认作最新。"""
    if len(blob) < 8:
        return blob
    import struct
    try:
        ours = struct.unpack_from("<I", blob, 4)[0]
        theirs = struct.unpack_from("<I", existing, 4)[0] if len(existing) >= 8 else 0
        b = bytearray(blob)
        struct.pack_into("<I", b, 4, (max(ours, theirs) + 1) & 0xFFFFFFFF)
        return bytes(b)
    except struct.error:
        return blob


def _read_user_proxy(sid: str) -> dict:
    """读某 HKU\\<sid> 用户当前的代理值(用于首次修改前存盘以便恢复)。"""
    import winreg  # type: ignore[import-not-found]
    out = {"ProxyEnable": 0, "ProxyServer": "", "ProxyOverride": "", "dcs_hex": ""}
    try:
        with winreg.OpenKey(winreg.HKEY_USERS, f"{sid}\\{_WININET_SETTINGS_KEY}") as k:
            for name in ("ProxyEnable", "ProxyServer", "ProxyOverride"):
                try:
                    v, _ = winreg.QueryValueEx(k, name)
                    out[name] = int(v) if name == "ProxyEnable" else str(v)
                except FileNotFoundError:
                    pass
    except OSError:
        pass
    try:
        with winreg.OpenKey(winreg.HKEY_USERS, f"{sid}\\{_DCS_KEY_PATH}") as k:
            v, _ = winreg.QueryValueEx(k, _DCS_VALUE)
            out["dcs_hex"] = bytes(v).hex() if v else ""
    except OSError:
        pass
    return out


def _apply_proxy_to_interactive_users(server: str, override: str) -> int:
    """把代理写进每个交互登录用户的 hive(ProxyEnable/ProxyServer/ProxyOverride + DCS blob)。
    返回成功写入的用户数。首次修改前把每个用户的原值存进 state['saved_proxy_users']。"""
    if not is_windows():
        return 0
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return 0
    sids = _iter_interactive_user_sids()
    if not sids:
        logger.warning(
            "no interactive user hive found in HKEY_USERS; browser proxy may not apply "
            "(service runs as SYSTEM — student browser reads a different hive)",
        )
        return 0
    sys_dcs = _read_system_dcs_blob()
    state = _load_state()
    saved_users = state.setdefault("saved_proxy_users", {})
    written = 0
    for sid in sids:
        try:
            if sid not in saved_users:  # 首次修改前存原值(同样规整掉残留的 8899)
                saved_users[sid] = _sanitize_saved_proxy(_read_user_proxy(sid))
            existing = bytes.fromhex(saved_users[sid].get("dcs_hex") or "")
            with winreg.CreateKeyEx(
                winreg.HKEY_USERS, f"{sid}\\{_WININET_SETTINGS_KEY}", 0, winreg.KEY_SET_VALUE,
            ) as k:
                winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 1)
                winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, server)
                winreg.SetValueEx(k, "ProxyOverride", 0, winreg.REG_SZ, override)
                for v in ("AutoConfigURL", "AutoConfigUrl"):
                    try:
                        winreg.DeleteValue(k, v)
                    except FileNotFoundError:
                        pass
            if sys_dcs:
                blob = _dcs_with_bumped_counter(sys_dcs, existing)
                with winreg.CreateKeyEx(
                    winreg.HKEY_USERS, f"{sid}\\{_DCS_KEY_PATH}", 0, winreg.KEY_SET_VALUE,
                ) as k:
                    winreg.SetValueEx(k, _DCS_VALUE, 0, winreg.REG_BINARY, blob)
            written += 1
            logger.info("system proxy applied to interactive user HKU\\%s -> %s", sid, server)
        except OSError as e:
            logger.warning("apply proxy to HKU\\%s failed: %r", sid, e)
    _save_state(state)
    if not sys_dcs:
        logger.warning(
            "SYSTEM DCS blob empty — wrote legacy ProxyEnable/Server to user hive(s) but no DCS; "
            "Chromium may still ignore (it reads DCS). Check _apply_per_connection_proxy ran first.",
        )
    return written


def interactive_users_proxy_drifted(want_server: str) -> bool:
    """诊断/守护:任一交互登录用户的 ProxyEnable!=1 或 ProxyServer!=want_server 即视为漂移。
    供 runtime 守护循环判断是否需要重新下发(SYSTEM hive 没漂但用户 hive 被改的情况)。"""
    if not is_windows():
        return False
    try:
        import winreg  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        return False
    sids = _iter_interactive_user_sids()
    if not sids:
        return False
    for sid in sids:
        cur = _read_user_proxy(sid)
        if int(cur.get("ProxyEnable", 0) or 0) != 1 or str(cur.get("ProxyServer", "")) != want_server:
            return True
    return False


def _restore_proxy_for_interactive_users() -> None:
    """按 state['saved_proxy_users'] 把每个交互用户的代理恢复原状。

    恢复 DCS 时必须递增计数器(bytes 4..8, 与 _apply_proxy_to_interactive_users 同口径),
    否则 Chromium/Edge 看到计数器小于或等于当前值会忽略恢复、继续走已停用的 8899 直到重启。
    """
    if not is_windows():
        return
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return
    state = _load_state()
    saved_users = state.get("saved_proxy_users") or {}
    sys_dcs = _read_system_dcs_blob()
    for sid, orig in list(saved_users.items()):
        orig = _sanitize_saved_proxy(orig)  # 残留 8899 当禁用态恢复,别指回死代理
        try:
            # 先读用户当前的 DCS,以便把恢复后的计数器严格递增(> 当前值)
            existing_dcs = b""
            try:
                with winreg.OpenKey(winreg.HKEY_USERS, f"{sid}\\{_DCS_KEY_PATH}") as rk:
                    val, _ = winreg.QueryValueEx(rk, _DCS_VALUE)
                    existing_dcs = bytes(val) if val else b""
            except OSError:
                existing_dcs = b""

            with winreg.CreateKeyEx(
                winreg.HKEY_USERS, f"{sid}\\{_WININET_SETTINGS_KEY}", 0, winreg.KEY_SET_VALUE,
            ) as k:
                winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD,
                                  int(orig.get("ProxyEnable", 0) or 0))
                if orig.get("ProxyServer"):
                    winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, str(orig["ProxyServer"]))
                else:
                    try:
                        winreg.DeleteValue(k, "ProxyServer")
                    except FileNotFoundError:
                        pass
                if orig.get("ProxyOverride"):
                    winreg.SetValueEx(k, "ProxyOverride", 0, winreg.REG_SZ, str(orig["ProxyOverride"]))
                else:
                    try:
                        winreg.DeleteValue(k, "ProxyOverride")
                    except FileNotFoundError:
                        pass
            dcs_hex = orig.get("dcs_hex") or ""
            with winreg.CreateKeyEx(
                winreg.HKEY_USERS, f"{sid}\\{_DCS_KEY_PATH}", 0, winreg.KEY_SET_VALUE,
            ) as k:
                if dcs_hex:
                    blob = _dcs_with_bumped_counter(bytes.fromhex(dcs_hex), existing_dcs)
                    winreg.SetValueEx(k, _DCS_VALUE, 0, winreg.REG_BINARY, blob)
                elif sys_dcs and not int(orig.get("ProxyEnable", 0) or 0):
                    # 原先无 DCS(或旧值指向 8899 已被清洗):用已恢复为直连的 SYSTEM DCS + 递增计数器,
                    # 确保 Chromium/Edge 立刻切换到直连而非缓存旧代理。
                    blob = _dcs_with_bumped_counter(sys_dcs, existing_dcs)
                    winreg.SetValueEx(k, _DCS_VALUE, 0, winreg.REG_BINARY, blob)
                else:
                    try:
                        winreg.DeleteValue(k, _DCS_VALUE)
                    except FileNotFoundError:
                        pass
            logger.info("system proxy restored for interactive user HKU\\%s", sid)
        except OSError as e:
            logger.warning("restore proxy for HKU\\%s failed: %r", sid, e)
    state.pop("saved_proxy_users", None)
    _save_state(state)


def set_system_proxy(host: str, port: int, bypass: Optional[str] = None) -> dict:
    """启用系统代理到 host:port。

    返回 {"hkcu": bool, "winhttp": bool}。
    - HKCU: 即便无 admin 也能写, 影响 IE/Edge/Chrome (走 WinINET)
    - WinHTTP: 影响 LocalSystem 服务/后台组件, 需 admin, 失败只记 WARNING
    """
    if not is_windows():
        return {"hkcu": False, "winhttp": False}
    server = f"{host}:{int(port)}"
    override = bypass if bypass is not None else _DEFAULT_PROXY_BYPASS

    # 先存盘原状, 以便禁用时恢复。⚠ 若当前值已是我们自己的 8899(上次非干净停止的残留),
    # 必须规整为禁用态再存,否则下次恢复会把浏览器指回已死代理 → 全断网。
    state = _load_state()
    if "saved_proxy" not in state:
        state["saved_proxy"] = _sanitize_saved_proxy(_read_current_proxy_settings())
        _save_state(state)

    hkcu_ok = _write_hkcu_proxy(enable=True, server=server, override=override)
    if hkcu_ok:
        _notify_wininet_change()

    # **关键**:服务以 SYSTEM 运行时,上面只设了 SYSTEM 自己的 hive。必须把代理也写进
    # 交互登录用户(浏览器所在账户)的 hive,否则学生浏览器读自己的 HKCU(ProxyEnable=0)
    # → 直连绕过 8899 → 关键词拦截全失效。_write_hkcu_proxy 已让 SYSTEM 生成正确 DCS blob,
    # 这里复制给各交互用户。
    users_n = _apply_proxy_to_interactive_users(server=server, override=override)

    # **不再设置 WinHTTP 系统服务代理**。netsh winhttp 会把 LocalSystem 后台服务(Windows
    # 更新 / 商店 / OneDrive / 杀软)也拽进 8899 MITM,而这些服务多用证书锁定 / 不走 Windows
    # 证书库 → MITM 叶证书校验失败 → 服务异常、断网。关键词拦截只针对学生浏览器上网,HKCU
    # WinINET 代理已覆盖 Edge/Chrome/IE,足够;服务流量保持直连最稳。
    winhttp_ok = False

    if hkcu_ok:
        logger.info(
            "system proxy set -> %s (override=%s, hkcu=ok, interactive_users=%d, winhttp=not_set_by_design)",
            server, override, users_n,
        )
    else:
        logger.error(
            "system proxy set FAILED (hkcu write failed): server=%s override=%s",
            server, override,
        )
    # 诊断:若浏览器被组策略锁了代理模式,上面设的系统代理会被无视
    _log_browser_proxy_policy()
    return {"hkcu": hkcu_ok, "winhttp": winhttp_ok}


def restore_system_proxy() -> dict:
    """根据 state 里保存的原值恢复系统代理。若无原值则当作"禁用即可"。"""
    if not is_windows():
        return {"hkcu": False, "winhttp": False}
    state = _load_state()
    # 规整已落盘的"原值":若它(被污染地)指向我们的 8899,当作禁用态恢复 —— 这能自愈
    # 那些之前已被写坏 state 的机器。
    saved = _sanitize_saved_proxy(state.get("saved_proxy") or {})

    hkcu_ok = False
    try:
        orig_enable = bool(int(saved.get("ProxyEnable", 0) or 0))
        orig_server = str(saved.get("ProxyServer", "") or "")
        orig_override = str(saved.get("ProxyOverride", "") or "")
        hkcu_ok = _write_hkcu_proxy(
            enable=orig_enable, server=orig_server, override=orig_override,
        )
        # _write_hkcu_proxy(enable=True) 会改 DCS;restore 调用 enable 可能是 False,
        # 此时 DCS 仍指向 8899。**单独恢复 DCS** 以确保浏览器不再尝试 manual proxy。
        _restore_dcs_from_state()
        # 先同步恢复交互登录用户 hive(含递增 DCS 计数器),再广播 WinINET 变更通知,
        # 确保运行中的 Chromium/Edge 在收到广播时立即读到最新直连配置、无需重启浏览器。
        _restore_proxy_for_interactive_users()
        _notify_wininet_change()
    except (ValueError, TypeError) as e:
        logger.error("restore_system_proxy: saved state corrupt %r: %r", saved, e)
    except OSError as e:
        # 恢复中途抛错(如某用户 hive 写失败)绝不能让我们的代理残留 → 下面的安全网兜底。
        logger.error("restore_system_proxy: restore raised, relying on force-clear: %r", e)

    # 安全网:无论上面是否成功/被污染/中途抛错,都强制清掉任何仍指向我们 8899 的 hive。
    # 这是"停用后全断网(ERR_PROXY_CONNECTION_FAILED)"的最终防线,也能自愈已写坏的机器。
    try:
        n_forced = _force_clear_our_proxy_everywhere()
        if n_forced:
            logger.warning("restore_system_proxy: force-cleared %d residual hive(s) pointing at our proxy", n_forced)
    except Exception as e:
        logger.error("restore_system_proxy: force-clear failed: %r", e)

    winhttp_ok = False
    if is_admin():
        winhttp_ok = _reset_winhttp_proxy()

    # ⚠ 必须重新读盘:上面 _restore_dcs_from_state() 已独立 load→pop saved_dcs_hex→save。
    # 若沿用 584 行加载的旧 state(仍含 saved_dcs_hex)在这里 _save_state,会把 saved_dcs_hex
    # 写回磁盘 → 残留检测一直报 "unreverted keys: ['saved_dcs_hex']"(INCOMPLETE)。
    state = _load_state()
    state.pop("saved_proxy", None)
    state.pop("saved_dcs_hex", None)  # 双保险:即便 _restore_dcs_from_state 未能清掉也兜底
    _save_state(state)

    if hkcu_ok:
        logger.info(
            "system proxy restored (was enable=%s server=%s)",
            bool(int(saved.get("ProxyEnable", 0) or 0)),
            saved.get("ProxyServer", ""),
        )
    else:
        logger.error("system proxy restore FAILED: saved=%r", saved)
    return {"hkcu": hkcu_ok, "winhttp": winhttp_ok}


# ---------------------------------------------------------------------------
# 防火墙规则(替代 WFP)
# ---------------------------------------------------------------------------
def _fw_add_rule(name: str, args: list[str]) -> bool:
    """加防火墙规则,失败 WARN(以前是静默吞)。

    历史教训:netsh 的 ``remoteip=`` 多段 IP 范围语法(``1.0.0.0-126.255.255.255,128.0.0.0-255.255.255.255``)
    并非所有 Windows 版本都接受,若失败本函数返回 False。调用方据此决定是否兜底。
    """
    code, out = _run(["netsh", "advfirewall", "firewall", "add", "rule", f"name={name}"] + args)
    if code != 0:
        logger.warning(
            "fw add rule failed name=%s args=%s code=%d out=%s",
            name, args, code, (out or "").strip()[:300],
        )
        return False
    return True


def _fw_rule_exists(name: str) -> bool:
    """诊断:某条规则是否实际存在(netsh 视角)。"""
    code, out = _run(["netsh", "advfirewall", "firewall", "show", "rule", f"name={name}"])
    if code != 0:
        return False
    # netsh 中英文输出: "No rules match the specified criteria." / "没有规则与指定标准匹配。"
    low = (out or "").lower()
    if "no rules match" in low or "没有规则" in (out or ""):
        return False
    return True


def _fw_del_rule(name: str) -> None:
    _run(["netsh", "advfirewall", "firewall", "delete", "rule", f"name={name}"])


def _resolve_doh_hosts_to_ips() -> list[str]:
    """把 WFP_DOH_BLOCK_HOSTS 解析为去重后的 IP 列表; 单个失败不影响其他。"""
    ips: set[str] = set()
    for host in WFP_DOH_BLOCK_HOSTS:
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except OSError as e:
            logger.warning("resolve DoH host %s failed: %r", host, e)
            continue
        for info in infos:
            ip = info[4][0]
            if ip:
                ips.add(ip)
    return sorted(ips)


def _fw_rule_name_for_doh_ip(ip: str) -> str:
    safe = ip.replace(":", "_").replace(".", "_")
    return f"{_FW_RULE_PREFIX}_BlockDoH_{safe}"


def refresh_doh_block_ips() -> list[str]:
    """解析 DoH hosts -> IP, 批量写防火墙规则; 返回当前生效的 IP 列表。

    幂等: 旧规则先按 state 里记录的 IP 清理, 再写新的。
    """
    if not is_windows() or not is_admin():
        logger.debug("refresh_doh_block_ips: skip (admin=%s)", is_admin())
        return []
    state = _load_state()
    old_ips: list[str] = state.get("doh_block_ips", []) or []
    for ip in old_ips:
        _fw_del_rule(_fw_rule_name_for_doh_ip(ip))

    new_ips = _resolve_doh_hosts_to_ips()
    for ip in new_ips:
        proto = "any"  # netsh 不支持 any for protocol; 用两条规则
        _fw_add_rule(
            _fw_rule_name_for_doh_ip(ip),
            [
                "dir=out", "action=block", "protocol=TCP",
                "remoteport=443", f"remoteip={ip}",
            ],
        )
    state["doh_block_ips"] = new_ips
    _save_state(state)
    if new_ips:
        logger.info(
            "DoH block list refreshed: %d IPs (hosts=%s)",
            len(new_ips), ",".join(WFP_DOH_BLOCK_HOSTS),
        )
    else:
        logger.warning(
            "DoH block list empty (resolve failed for all hosts=%s); Chrome DoH may bypass",
            ",".join(WFP_DOH_BLOCK_HOSTS),
        )
    return new_ips


_FW_PROFILES = ("domainprofile", "privateprofile", "publicprofile")

# block 规则的 remoteip 范围:覆盖所有非 loopback 的 IPv4。
# 必须用这个常量限定 block 规则,否则 block 优先于 allow,会把 127.0.0.1 流量也挡掉,
# 造成 Windows 系统解析器(本机 → 127.0.0.1:53)失败 → 几乎所有应用 DNS_PROBE_FINISHED_NO_INTERNET。
# 0.0.0.0/8 是保留地址不用挡;127.0.0.0/8 是 loopback,要放行;128 起到 255 全挡。
_NON_LOOPBACK_IPV4 = "1.0.0.0-126.255.255.255,128.0.0.0-255.255.255.255"
# 两段分开写法 —— 当上面的"逗号多段"语法被某些 Windows 版本(常见 Win11 24H2)静默
# 拒绝时,改用两条单段规则做兜底,既绕过语法吞规则,又仍排除 loopback。
_NON_LOOPBACK_IPV4_HALVES = ("1.0.0.0-126.255.255.255", "128.0.0.0-255.255.255.255")


def _ipv4_block_ranges_excluding(allowed_ips: list[str]) -> str:
    """生成覆盖全部非 loopback IPv4、但**排除 allowed_ips** 的 remoteip 串(逗号分隔多段)。

    用于"封外部 DNS 但放行我们自己的上游 IP":DNS 服务的 UDP 上游(223.5.5.5:53 等)必须
    能出去。排除项 = 0.x 保留段 + 127.x loopback + 每个 allowed IP 单点。
    例:exclude 223.5.5.5 → "1.0.0.0-126.255.255.255,128.0.0.0-223.5.5.4,223.5.5.6-255.255.255.255"。
    """
    import ipaddress
    excl: list[tuple[int, int]] = [
        (0, int(ipaddress.IPv4Address("0.255.255.255"))),            # 0.x 保留
        (int(ipaddress.IPv4Address("127.0.0.0")),
         int(ipaddress.IPv4Address("127.255.255.255"))),             # loopback
    ]
    for ip in (allowed_ips or []):
        try:
            v = int(ipaddress.IPv4Address(str(ip).strip()))
            excl.append((v, v))
        except (ipaddress.AddressValueError, ValueError):
            continue
    excl.sort()
    merged: list[list[int]] = []
    for lo, hi in excl:
        if merged and lo <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    full_hi = int(ipaddress.IPv4Address("255.255.255.255"))
    ranges: list[tuple[int, int]] = []
    cur = 0
    for lo, hi in merged:
        if lo > cur:
            ranges.append((cur, lo - 1))
        cur = max(cur, hi + 1)
    if cur <= full_hi:
        ranges.append((cur, full_hi))
    return ",".join(
        f"{ipaddress.IPv4Address(lo)}-{ipaddress.IPv4Address(hi)}" for lo, hi in ranges
    )


def _fw_add_block_remoteip(name: str, protocol: str, port: int, remoteip: str) -> bool:
    """加一条"出向 block 指定 remoteip 的某端口"规则,带多段语法兼容兜底。

    先用整段 remoteip 写一条;若写后 ``_fw_rule_exists`` 校验不到(netsh 静默吞掉多段语法,
    Win11 24H2 常见),删掉改成每段一条单段规则兜底。返回最终是否有规则生效。
    """
    _fw_add_rule(
        name,
        ["dir=out", "action=block", f"protocol={protocol}",
         f"remoteport={port}", f"remoteip={remoteip}"],
    )
    if _fw_rule_exists(name):
        return True
    logger.warning(
        "fw rule %s missing after add (multi-range remoteip likely rejected); "
        "falling back to per-range single rules", name,
    )
    _fw_del_rule(name)
    ok_any = False
    for i, rng in enumerate(remoteip.split(",")):
        rng = rng.strip()
        if not rng:
            continue
        sub = f"{name}_r{i}"
        if _fw_add_rule(
            sub,
            ["dir=out", "action=block", f"protocol={protocol}",
             f"remoteport={port}", f"remoteip={rng}"],
        ) and _fw_rule_exists(sub):
            ok_any = True
        else:
            logger.warning("fw split rule %s also failed/missing", sub)
    return ok_any


def _fw_add_block_nonloopback(name: str, protocol: str, port: int) -> bool:
    """封"非 loopback IPv4 的某端口"(不排除上游)。用于 QUIC 等不需放行上游的场景。"""
    return _fw_add_block_remoteip(name, protocol, port, _NON_LOOPBACK_IPV4)


def _fw_add_block_port_any(name: str, protocol: str, port: int) -> bool:
    """封"出向某 protocol+port 的全部流量"(**无 remoteip 限制**)——最可靠的 QUIC 杀招。

    与 _fw_add_block_nonloopback 的区别:不带 remoteip 多段语法。那个多段范围
    (1.0.0.0-126.255... 这种)在 Win11 24H2 上常被 netsh 静默吞——规则虽"建成"
    (_fw_rule_exists=True)却不真正拦,正是浏览器 QUIC 照旧绕过的根因。整条
    ``block out protocol=UDP remoteport=443`` 是业界通用写法;loopback 不走 UDP/443,
    本机代理是 TCP,无副作用。先删同名旧规则避免重复叠加。返回是否真有规则生效。
    """
    _fw_del_rule(name)  # 清掉可能残留的旧(remoteip 版)同名规则,避免叠加
    _fw_add_rule(
        name,
        ["dir=out", "action=block", f"protocol={protocol}", f"remoteport={port}"],
    )
    return _fw_rule_exists(name)


# ---------------------------------------------------------------------------
# 浏览器 QUIC 策略禁用(HKLM,Edge / Chrome / Chromium)—— 比 firewall 更可靠
# ---------------------------------------------------------------------------
# 历史教训:仅靠 firewall 挡 UDP/443 阻断 QUIC 太脆弱(规则语法 / firewall service 状态
# / OS 版本差异都可能让规则失效),浏览器照样走 HTTP/3 绕过 8899 代理。
# 直接写组策略 ``HKLM\SOFTWARE\Policies\<vendor>\<browser>\QuicAllowed=0``,浏览器读到
# 后会**完全不发起 QUIC 连接**,任何 HTTPS 流量都走 TCP → 经 HKCU 系统代理 → 我们 MITM
# 命中关键词 / 注入 JS。
# 副作用:Edge/Chrome 在 enterprise 域里若用户已通过 GPO 设置过 QuicAllowed,我们会覆盖
# 它(disable_dns_bypass_prevention 时按读到的原值回滚)。
_BROWSER_QUIC_POLICY_KEYS: list[tuple[str, str]] = [
    (r"SOFTWARE\Policies\Microsoft\Edge", "Microsoft Edge"),
    (r"SOFTWARE\Policies\Google\Chrome", "Google Chrome"),
    (r"SOFTWARE\Policies\Chromium", "Chromium"),
]


def _read_browser_quic_state() -> dict[str, dict]:
    """枚举各浏览器策略键中 ``QuicAllowed`` 与 ``DnsOverHttpsMode`` 的当前状态;用于 disable 时回滚。"""
    if not is_windows():
        return {}
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return {}
    out: dict[str, dict] = {}
    for key_path, _label in _BROWSER_QUIC_POLICY_KEYS:
        info: dict = {
            "existed": False, "value": None,
            "doh_existed": False, "doh_value": None,
        }
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as k:
                try:
                    v, _ = winreg.QueryValueEx(k, "QuicAllowed")
                    info["existed"] = True
                    info["value"] = int(v) if isinstance(v, int) else None
                except FileNotFoundError:
                    info["existed"] = False
                try:
                    dv, _ = winreg.QueryValueEx(k, "DnsOverHttpsMode")
                    info["doh_existed"] = True
                    info["doh_value"] = str(dv)
                except FileNotFoundError:
                    info["doh_existed"] = False
        except FileNotFoundError:
            info["existed"] = False
            info["parent_missing"] = True
        except OSError as e:
            logger.debug("read %s\\QuicAllowed failed: %r", key_path, e)
        out[key_path] = info
    return out


def disable_browser_quic_via_policy() -> dict:
    """通过 HKLM 组策略禁用 Edge / Chrome / Chromium 的 QUIC 与内置 DoH。需要 admin。

    幂等:首次调用记录原状态到 ``saved_browser_quic``,重复调用不覆盖原状态。
    """
    if not is_windows() or not is_admin():
        return {"ok": False, "skipped": "no_admin"}
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return {"ok": False, "error": "winreg_unavailable"}

    state = _load_state()
    if "saved_browser_quic" not in state:
        state["saved_browser_quic"] = _read_browser_quic_state()
        _save_state(state)

    applied: list[str] = []
    for key_path, label in _BROWSER_QUIC_POLICY_KEYS:
        try:
            with winreg.CreateKeyEx(
                winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_SET_VALUE,
            ) as k:
                winreg.SetValueEx(k, "QuicAllowed", 0, winreg.REG_DWORD, 0)
                winreg.SetValueEx(k, "DnsOverHttpsMode", 0, winreg.REG_SZ, "off")
            applied.append(label)
        except OSError as e:
            logger.warning("set QuicAllowed=0/DnsOverHttpsMode=off for %s failed: %r", label, e)
    if applied:
        logger.info("browser QUIC+DoH disabled via HKLM policy: %s", ", ".join(applied))
    return {"ok": True, "applied": applied}


def restore_browser_quic_via_policy() -> None:
    """按 ``saved_browser_quic`` 回滚:原本存在则写回原值,原本不存在则删 value。"""
    if not is_windows() or not is_admin():
        return
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return
    state = _load_state()
    saved = state.get("saved_browser_quic") or {}
    for key_path, label in _BROWSER_QUIC_POLICY_KEYS:
        info = saved.get(key_path, {})
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_SET_VALUE,
            ) as k:
                if info.get("existed") and info.get("value") is not None:
                    winreg.SetValueEx(k, "QuicAllowed", 0, winreg.REG_DWORD, int(info["value"]))
                else:
                    try:
                        winreg.DeleteValue(k, "QuicAllowed")
                    except FileNotFoundError:
                        pass
                if info.get("doh_existed") and info.get("doh_value") is not None:
                    winreg.SetValueEx(k, "DnsOverHttpsMode", 0, winreg.REG_SZ, str(info["doh_value"]))
                else:
                    try:
                        winreg.DeleteValue(k, "DnsOverHttpsMode")
                    except FileNotFoundError:
                        pass
        except FileNotFoundError:
            continue
        except OSError as e:
            logger.warning("restore browser policy for %s failed: %r", label, e)
    state.pop("saved_browser_quic", None)
    _save_state(state)
    logger.info("browser QUIC+DoH policy restored")


def _get_firewall_profile_states() -> dict[str, bool]:
    """读三个 profile 当前 state(ON/OFF)。

    netsh 中英文输出:
      ``State                                 ON``  / ``状态                                ON``
    """
    out_map: dict[str, bool] = {}
    if not is_windows():
        return out_map
    for prof in _FW_PROFILES:
        code, out = _run(["netsh", "advfirewall", "show", prof, "state"])
        if code != 0:
            out_map[prof] = False
            continue
        # 简单扫"ON" / "OFF" 单词,无视语言
        is_on = False
        for line in out.splitlines():
            up = line.upper()
            if " ON" in up.replace("\t", " ") and ("STATE" in up or "状态" in line):
                is_on = True
                break
        out_map[prof] = is_on
    return out_map


def _set_firewall_profile(prof: str, on: bool) -> bool:
    code, _ = _run(["netsh", "advfirewall", "set", prof, "state", "on" if on else "off"])
    return code == 0


def enable_dns_bypass_prevention() -> bool:
    """加防火墙规则阻断非本地的 DNS/DoH/DoT 出流量。需要管理员。

    **不再**内部调 ``refresh_doh_block_ips()``。调用方必须在 ``enable_dns_interception``
    之前先用 ``await asyncio.to_thread(refresh_doh_block_ips)`` 预热(此时系统 DNS 还
    指 ISP,解析正常,不会死锁我们自己的 DNS server)。

    历史教训:这里加的所有 ``action=block`` 规则**只在 Windows Firewall 开启时才生效**。
    很多用户把 firewall 全关了(`Get-NetFirewallProfile` 显示 Enabled=False),导致 QUIC
    阻断 / DoH 黑名单全成空头支票,浏览器照样走 HTTP/3 UDP/443 绕过我们的 HTTP 代理 →
    关键词 / MITM 全失效。这里强制启用 firewall,把原状态存进 state,disable 时回滚。
    """
    if not is_windows() or not is_admin():
        logger.warning(
            "enable_dns_bypass_prevention: skipped (windows=%s admin=%s); students may bypass DNS",
            is_windows(), is_admin(),
        )
        return False

    # 0. 启用 Windows Firewall(规则前提)。原状态存进 state 以便 disable 回滚。
    state_before = _get_firewall_profile_states()
    saved_state = _load_state()
    # 只在第一次启用时记录原状态,后续重新启用不要覆盖(避免重复 enable 导致丢真实原值)
    if "fw_profiles_before" not in saved_state:
        saved_state["fw_profiles_before"] = state_before
    saved_state["fw_profiles_forced_on"] = True
    _save_state(saved_state)
    forced_profiles: list[str] = []
    for prof in _FW_PROFILES:
        if not state_before.get(prof, False):
            if _set_firewall_profile(prof, True):
                forced_profiles.append(prof)
            else:
                logger.warning("failed to force-enable firewall profile %s", prof)
    if forced_profiles:
        logger.info(
            "Windows Firewall force-enabled for profiles=%s (was off; will restore on disable)",
            forced_profiles,
        )

    # 所有 block 规则都必须用 ``_NON_LOOPBACK_IPV4`` 限定 remoteip,**不能省略**。
    # 历史教训:Windows Firewall 里 block 永远优先于 allow,如果 block 规则不限 remoteip,
    # 它会同时挡掉本机到 127.0.0.1 的流量,使我们写的"允许本地 DNS"的 allow 规则被自己
    # 的 block 盖住,Windows 系统解析器 → 127.0.0.1:53 全部失败,getaddrinfo 全报
    # WSAHOST_NOT_FOUND, 几乎所有浏览器、应用都断网 (DNS_PROBE_FINISHED_NO_INTERNET)。
    state = _load_state()
    doh_ips: list[str] = state.get("doh_block_ips", []) or []
    if not doh_ips:
        logger.warning(
            "enable_dns_bypass_prevention: doh_block_ips empty; call refresh_doh_block_ips() before "
            "interception or DoH bypass may slip through",
        )
    # 1. DoH IP 黑名单(remoteip 是具体公网 IP, 不涉及 loopback, 不需要排除)
    for ip in doh_ips:
        _fw_add_rule(
            _fw_rule_name_for_doh_ip(ip),
            ["dir=out", "action=block", "protocol=TCP", "remoteport=443", f"remoteip={ip}"],
        )

    # 2/3. 阻止出站 53(DNS)/ 853(DoT)。
    #   端口 53:**放行我们自己的上游 IP**(DNS 服务要用快速异步 UDP 上游;否则只剩 DoH 单路,
    #           易被 getaddrinfo 线程池拖死导致断网)。其它外部 DNS 仍封 → 学生改 8.8.8.8 无效。
    #   端口 853(DoT):我们不用 DoT 上游,直接封全部非 loopback。
    #   放行 loopback 始终保证本机 → 127.0.0.1:53 通。
    dns53_block_ip = _ipv4_block_ranges_excluding(DNS_UPSTREAM_ALLOW_IPS)
    for proto in ("UDP", "TCP"):
        if not _fw_add_block_remoteip(f"{_FW_RULE_PREFIX}_Block{proto}_53", proto, 53, dns53_block_ip):
            logger.warning(
                "DNS bypass rule for %s/53 not effective; students may bypass DNS via external DNS", proto,
            )
        if not _fw_add_block_nonloopback(f"{_FW_RULE_PREFIX}_Block{proto}_853", proto, 853):
            logger.warning("DoT bypass rule for %s/853 not effective", proto)

    # 4. 阻止出站 UDP/443 (QUIC / HTTP/3) —— **默认不开**。
    #    历史教训:全局封 UDP/443+UDP/80 会误伤所有 UDP/443 应用(VPN/视频/WebRTC),
    #    且 remoteip 范围语法在 Win11 24H2 半生效,是断网根源之一。QUIC 主战场改为纯组
    #    策略 QuicAllowed=0(下面第 5 步,浏览器完全不发 QUIC、回退 TCP)。仅当显式打开
    #    WFP_BLOCK_QUIC_FIREWALL 时才额外加防火墙硬封。
    quic_block_added = False
    if WFP_BLOCK_QUIC and WFP_BLOCK_QUIC_FIREWALL:
        # 用**无 remoteip 的整条 block**,确保真正生效(remoteip 多段语法在 Win11 24H2
        # 常被静默吞 → 规则存在却不拦 → 浏览器 QUIC 照旧绕过代理)。UDP/443 一封,浏览器
        # QUIC 握手立即失败 → 回退 TCP → 经 8899 代理 → MITM 关键词命中。**连"浏览器开着
        # 没重启读不到 QuicAllowed=0 组策略"的场景也能覆盖**(这是组策略治不了的死角)。
        quic_block_added = _fw_add_block_port_any(
            f"{_FW_RULE_PREFIX}_BlockUDP_443", "UDP", 443,
        )
        _fw_add_block_port_any(f"{_FW_RULE_PREFIX}_BlockUDP_80", "UDP", 80)
        if not quic_block_added:
            logger.warning(
                "QUIC firewall block for UDP/443 not effective after add — "
                "QUIC bypass may persist; relying on QuicAllowed=0 policy only",
            )

    # 5. 浏览器 QUIC 策略禁用 —— 主战场。即使上面 firewall 规则失效,只要浏览器(Edge/
    #    Chrome/Chromium)读了 HKLM\Policies\<vendor>\<browser>\QuicAllowed=0,就完全不会
    #    发起 QUIC 连接,所有 HTTPS 都走 TCP → 8899 代理 → MITM → 关键词命中。
    try:
        disable_browser_quic_via_policy()
    except Exception as e:
        logger.exception("disable_browser_quic_via_policy failed: %r", e)

    state["wfp_enabled"] = True
    state["quic_blocked"] = bool(WFP_BLOCK_QUIC) and quic_block_added
    _save_state(state)
    logger.info(
        "DNS bypass prevention installed (udp=%s tcp=%s doh_hosts=%s, doh_ips=%d, quic_fw=%s, browser_quic_policy=disabled)",
        WFP_BLOCK_PORTS_UDP, [53, 853], WFP_DOH_BLOCK_HOSTS, len(doh_ips), quic_block_added,
    )
    return True


def _list_our_fw_rules() -> list[str] | None:
    """单次 netsh 查询枚举所有 NetGuardClassroom* 前缀的出站防火墙规则。

    返回去重后的真实规则名列表(无规则时返回 ``[]``); 若 netsh 异常失败返回 ``None`` 供调用方回退。
    """
    code, out = _run(["netsh", "advfirewall", "firewall", "show", "rule", "name=all", "dir=out"])
    if code != 0:
        low = (out or "").lower()
        if "no rules match" in low or "没有规则" in (out or ""):
            return []
        return None
    found: list[str] = []
    seen: set[str] = set()
    for line in (out or "").splitlines():
        if ":" not in line:
            continue
        _, _, val = line.partition(":")
        name = val.strip()
        if name.startswith(_FW_RULE_PREFIX) and name not in seen:
            seen.add(name)
            found.append(name)
    return found


def disable_dns_bypass_prevention() -> None:
    if not is_windows() or not is_admin():
        return
    # 0. 先恢复浏览器 QUIC 策略(避免规则删完但策略仍禁用导致 QUIC 一直不可用)
    try:
        restore_browser_quic_via_policy()
    except Exception as e:
        logger.warning("restore_browser_quic_via_policy failed: %r", e)

    state = _load_state()

    # 1. 优先通过单次查询只删真实存在的 NetGuardClassroom* 规则(耗时 <1s, 替代盲删 75~90 次 netsh 的 15~25s)。
    #    若查询失败再回退到静态候选名单兜底。
    names = _list_our_fw_rules()
    if names is None:
        base_names = [f"{_FW_RULE_PREFIX}_AllowLocalDNS"]
        base_names.extend(f"{_FW_RULE_PREFIX}_BlockUDP_{p}" for p in WFP_BLOCK_PORTS_UDP)
        base_names.extend(f"{_FW_RULE_PREFIX}_BlockTCP_{p}" for p in [53, 853])
        base_names.extend([
            f"{_FW_RULE_PREFIX}_BlockUDP_443",
            f"{_FW_RULE_PREFIX}_BlockUDP_80",
        ])
        names = []
        for n in base_names:
            names.append(n)
            if "_Block" in n:
                names.extend(f"{n}_r{i}" for i in range(10))
        for ip in state.get("doh_block_ips", []) or []:
            names.append(_fw_rule_name_for_doh_ip(ip))

    if len(names) > 2:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(4, len(names)), thread_name_prefix="ng-fwdel") as pool:
            list(pool.map(_fw_del_rule, names))
    else:
        for n in names:
            _fw_del_rule(n)

    # 回滚 Windows Firewall 状态:如果是我们强制开的(原状态 off),恢复 off。
    restored: list[str] = []
    if state.get("fw_profiles_forced_on"):
        before = state.get("fw_profiles_before") or {}
        for prof in _FW_PROFILES:
            was_on = bool(before.get(prof, True))
            if not was_on:
                # 之前是 off,我们打开了,现在恢复 off
                if _set_firewall_profile(prof, False):
                    restored.append(prof)
        state.pop("fw_profiles_forced_on", None)
        state.pop("fw_profiles_before", None)
    state["wfp_enabled"] = False
    state["doh_block_ips"] = []
    _save_state(state)
    if restored:
        logger.info(
            "Windows Firewall restored to off for profiles=%s (was off before enable)",
            restored,
        )
    logger.info("DNS bypass prevention rules removed (%d rules)", len(names))


def is_bypass_prevention_active() -> bool:
    state = _load_state()
    return bool(state.get("wfp_enabled"))


# ---------------------------------------------------------------------------
# 诊断:端口占用 / 系统 DNS 现状
# ---------------------------------------------------------------------------
def port_owner(port: int, proto: str = "TCP") -> dict:
    """诊断:某端口是否被占用,占用进程是谁。

    返回:{"in_use": bool, "pid": int|None, "process": str, "raw": str}
    proto 仅做日志标识;netstat 会返回 TCP+UDP,我们按 proto 过滤显示。
    """
    if not is_windows():
        return {"in_use": False, "pid": None, "process": "", "raw": ""}
    code, out = _run(["netstat", "-ano", "-p", proto.lower()])
    if code != 0:
        # 退化为不带 -p
        code, out = _run(["netstat", "-ano"])
        if code != 0:
            return {"in_use": False, "pid": None, "process": "", "raw": out}
    hit_pid: Optional[int] = None
    raw_line = ""
    needle = f":{int(port)}"
    for line in out.splitlines():
        s = line.strip()
        if not s:
            continue
        if proto.upper() not in s.upper():
            continue
        # netstat 输出列:Proto LocalAddress ForeignAddress State PID
        # 我们只关心 LocalAddress 以 :port 结尾
        cols = s.split()
        if len(cols) < 4:
            continue
        local = cols[1]
        # LISTENING / 任何状态都算占用
        if local.endswith(needle):
            try:
                hit_pid = int(cols[-1])
                raw_line = s
                break
            except ValueError:
                continue
    if hit_pid is None:
        return {"in_use": False, "pid": None, "process": "", "raw": ""}
    # 查进程名
    proc_name = ""
    code2, out2 = _run(["tasklist", "/FI", f"PID eq {hit_pid}", "/FO", "CSV", "/NH"])
    if code2 == 0:
        for line in out2.splitlines():
            line = line.strip().strip('"')
            if not line or "INFO:" in line.upper():
                continue
            # CSV 第一列是 Image Name
            first = line.split('","', 1)[0]
            proc_name = first
            break
    return {"in_use": True, "pid": hit_pid, "process": proc_name, "raw": raw_line}


def get_root_ca_thumbprint_from_disk() -> str:
    """读 CA_CERT_PATH,算 SHA-1 指纹(certutil 格式,大写无冒号)。"""
    try:
        from ..config import CA_CERT_PATH
        from cryptography import x509
        from cryptography.hazmat.backends import default_backend
        cert = x509.load_pem_x509_certificate(CA_CERT_PATH.read_bytes(), backend=default_backend())
        from cryptography.hazmat.primitives import hashes
        thumb = cert.fingerprint(hashes.SHA1()).hex().upper()
        return thumb
    except Exception:
        return ""


def is_ca_trusted_in_root_store() -> dict:
    """检查 NetGuard 根 CA 是否真的存在于 LocalMachine\\Root。

    返回:{"ok": bool, "thumbprint": str, "checked": bool, "error": str?}
    """
    if not is_windows():
        return {"ok": False, "thumbprint": "", "checked": False, "skipped": "non_windows"}
    thumb = get_root_ca_thumbprint_from_disk()
    if not thumb:
        return {"ok": False, "thumbprint": "", "checked": False, "error": "ca_file_missing"}
    code, out = _run(["certutil", "-store", "Root", thumb])
    # certutil 命中时 exit=0,未命中 exit≠0
    return {"ok": code == 0, "thumbprint": thumb, "checked": True}


def current_system_dns() -> dict:
    """诊断:每个活跃接口的当前 DNS 服务器列表,以及是否已指向 127.0.0.1。"""
    if not is_windows():
        return {"interfaces": {}, "all_local": False}
    result: dict[str, list[str]] = {}
    for iface in list_active_interfaces():
        result[iface] = get_current_dns(iface)
    all_local = bool(result) and all(
        any(s.startswith("127.") for s in (v or [])) for v in result.values()
    )
    return {"interfaces": result, "all_local": all_local}


def current_system_proxy() -> dict:
    """诊断:HKCU 系统代理当前值。"""
    return _read_current_proxy_settings()


# ---------------------------------------------------------------------------
# 残留检测 + 统一全量还原(供退出钩子 / 启动清理 / 自检修复共用)
# ---------------------------------------------------------------------------
def detect_residual_hijack() -> dict:
    """综合判断系统是否处于 NetGuard 残留劫持态。

    两路证据:
    a) ``platform_state.json`` 里记录了尚未还原的改动(saved_dns / saved_proxy /
       saved_dcs_hex / wfp_enabled / doh_block_ips / saved_browser_quic /
       fw_profiles_forced_on)。
    b) 实测当前系统态:DNS 真的指向 127.0.0.1,或 HKCU 系统代理仍指向我们的 8899。
       —— 即便 state 文件被删/清空,实测态仍能发现残留(更可靠)。

    返回::

        {
          "has_residue": bool,
          "reasons": [str, ...],          # 人类可读的命中原因
          "state_keys": [str, ...],       # state 文件中命中的键
          "system_dns": {...},            # current_system_dns()
          "system_proxy": {...},          # current_system_proxy()
        }
    """
    out: dict = {
        "has_residue": False,
        "reasons": [],
        "state_keys": [],
        "system_dns": {},
        "system_proxy": {},
    }
    if not is_windows():
        return out

    # (a) state 文件
    state = _load_state()
    for k in (
        "saved_dns", "saved_proxy", "saved_dcs_hex", "wfp_enabled",
        "doh_block_ips", "saved_browser_quic", "fw_profiles_forced_on",
    ):
        v = state.get(k)
        if v:
            out["state_keys"].append(k)
    if out["state_keys"]:
        out["reasons"].append(f"platform_state.json has unreverted keys: {out['state_keys']}")

    # (b) 实测系统态
    try:
        dns = current_system_dns()
        out["system_dns"] = dns
        if dns.get("all_local"):
            out["reasons"].append("system DNS pinned to 127.0.0.1 on all active interfaces")
        else:
            # 部分接口指向 127.* 也算残留(多网卡只劫持了一部分)
            for iface, servers in (dns.get("interfaces") or {}).items():
                if any(str(s).startswith("127.") for s in (servers or [])):
                    out["reasons"].append(f"iface {iface!r} DNS points to {servers}")
    except Exception as e:  # noqa: BLE001 - 检测失败不能抛
        logger.debug("detect_residual_hijack: read system DNS failed: %r", e)

    try:
        proxy = current_system_proxy()
        out["system_proxy"] = proxy
        if int(proxy.get("ProxyEnable", 0) or 0) == 1 and _is_our_proxy_server(str(proxy.get("ProxyServer", ""))):
            out["reasons"].append(f"system proxy enabled -> {proxy.get('ProxyServer')}")
    except Exception as e:  # noqa: BLE001
        logger.debug("detect_residual_hijack: read system proxy failed: %r", e)

    # ⚠ 交互用户 hive 也要查:服务以 SYSTEM 跑,真正卡死学生浏览器的残留在交互用户 HKU\\<sid>,
    # 而 current_system_proxy() 只读 SYSTEM 自己的 HKCU。漏了它 → 失败的 restore 把 SYSTEM hive
    # 清成 enable=0、又把 saved_proxy 从 state 弹掉 → 启动自检报"无残留"却跳过清理,学生浏览器
    # 仍指向已死的 8899 → 全断网且永不自愈(本次 bug 根因)。
    try:
        stuck_sids = []
        for sid in _iter_interactive_user_sids():
            up = _read_user_proxy(sid)
            if int(up.get("ProxyEnable", 0) or 0) == 1 and _is_our_proxy_server(str(up.get("ProxyServer", ""))):
                stuck_sids.append(sid)
        if stuck_sids:
            out["reasons"].append(f"interactive user hive(s) proxy -> our proxy: {stuck_sids}")
            out["system_proxy"]["interactive_stuck"] = stuck_sids
    except Exception as e:  # noqa: BLE001
        logger.debug("detect_residual_hijack: read interactive user proxy failed: %r", e)

    out["has_residue"] = bool(out["reasons"])
    return out


def restore_all_system_changes() -> dict:
    """无条件还原所有 NetGuard 系统级改动(代理 / DNS / 防火墙 / QUIC 策略)。

    幂等、可重复调用。供三处共用:
    - 运行时正常停机(``Runtime._shutdown_all`` 仍走自己的细粒度路径)
    - 客户端启动时检测到残留 → 清理
    - 教师端远程触发的 ``repair`` 自检命令

    返回每一步的结果摘要,便于上报 / 日志。
    """
    result: dict = {"windows": is_windows(), "admin": is_admin(), "steps": {}}
    if not is_windows():
        return result

    before = detect_residual_hijack()
    result["before"] = {"reasons": before.get("reasons", [])}
    logger.warning("restore_all_system_changes: START (residue before=%s)", before.get("reasons"))

    # 1. 系统代理(HKCU 不需 admin;WinHTTP 需 admin)
    try:
        result["steps"]["proxy"] = restore_system_proxy()
    except Exception as e:
        logger.exception("restore_all: proxy restore failed")
        result["steps"]["proxy"] = {"error": repr(e)}

    # 2. DNS / 防火墙 / QUIC(均需 admin)
    if is_admin():
        try:
            disable_dns_bypass_prevention()  # 内部含 restore_browser_quic + 删防火墙规则
            result["steps"]["bypass_prevention"] = {"ok": True}
        except Exception as e:
            logger.exception("restore_all: disable_dns_bypass_prevention failed")
            result["steps"]["bypass_prevention"] = {"error": repr(e)}
        try:
            disable_dns_interception()
            flush_os_dns_cache()
            result["steps"]["dns"] = {"ok": True}
        except Exception as e:
            logger.exception("restore_all: disable_dns_interception failed")
            result["steps"]["dns"] = {"error": repr(e)}
    else:
        logger.warning(
            "restore_all_system_changes: no admin — cannot reset DNS/firewall/QUIC; "
            "system DNS may stay pinned to 127.0.0.1",
        )
        result["steps"]["dns"] = {"skipped": "no_admin"}
        result["steps"]["bypass_prevention"] = {"skipped": "no_admin"}

    after = detect_residual_hijack()
    result["after"] = {"reasons": after.get("reasons", [])}
    result["fully_cleared"] = not after.get("has_residue")
    logger.warning(
        "restore_all_system_changes: DONE (fully_cleared=%s residue after=%s)",
        result["fully_cleared"], after.get("reasons"),
    )
    return result

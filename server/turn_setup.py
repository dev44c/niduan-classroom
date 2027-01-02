"""Automated coturn (STUN/TURN) detection, deployment, and RFC 5389/5766 self-test.

All OS / Docker commands run shell-free via argv lists with bounded timeouts and strict
input validation. Designed to be invoked off the FastAPI event loop via asyncio.to_thread.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import hmac
import ipaddress
import logging
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

try:
    import grp
    import pwd
except ImportError:  # Windows
    grp = None  # type: ignore[assignment]
    pwd = None  # type: ignore[assignment]

from .config import get_data_dir

logger = logging.getLogger(__name__)

_setup_lock = threading.Lock()

_DOCKER_CONTAINER_NAME = "classroom-coturn"
_DOCKER_IMAGE = "coturn/coturn:latest"

_HOST_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
_USER_RE = re.compile(r"^[A-Za-z0-9._-]{1,48}$")
_PASS_RE = re.compile(r"^[A-Za-z0-9!@#$%^&*._+-]{8,64}$")
_REALM_RE = re.compile(r"^[A-Za-z0-9.-]{1,64}$")
_ZONE_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

_STUN_MAGIC_COOKIE = 0x2112A442
_STUN_BINDING_REQUEST = 0x0001
_STUN_BINDING_SUCCESS = 0x0101
_TURN_ALLOCATE_REQUEST = 0x0003
_TURN_ALLOCATE_SUCCESS = 0x0103
_TURN_ALLOCATE_ERROR = 0x0113
_TURN_REFRESH_REQUEST = 0x0004

_ATTR_MAPPED_ADDRESS = 0x0001
_ATTR_USERNAME = 0x0006
_ATTR_MESSAGE_INTEGRITY = 0x0008
_ATTR_ERROR_CODE = 0x0009
_ATTR_LIFETIME = 0x000D
_ATTR_REALM = 0x0014
_ATTR_NONCE = 0x0015
_ATTR_XOR_RELAYED_ADDRESS = 0x0016
_ATTR_REQUESTED_TRANSPORT = 0x0019
_ATTR_XOR_MAPPED_ADDRESS = 0x0020
_ATTR_FINGERPRINT = 0x8028


@dataclass(frozen=True)
class TurnSetupParams:
    mode: str  # "auto" | "native" | "docker"
    public_host: str
    external_ip: str
    local_ip: str
    port: int
    min_port: int
    max_port: int
    username: str
    password: str
    realm: str
    configure_firewall: bool
    apply_to_config: bool


def generate_turn_password(length: int = 20) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(max(12, min(64, length))))


def _is_root() -> bool:
    return getattr(os, "geteuid", lambda: -1)() == 0


def _run_cmd(
    args: list[str],
    *,
    timeout: float = 10.0,
    input_text: Optional[str] = None,
    extra_env: Optional[dict[str, str]] = None,
) -> subprocess.CompletedProcess:
    env = {**os.environ, "LC_ALL": "C"}
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        args,
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        stdin=None if input_text is not None else subprocess.DEVNULL,
    )


def _priv_prefix(is_root: bool, has_sudo: bool) -> list[str]:
    if is_root:
        return []
    if has_sudo:
        return ["sudo", "-n"]
    raise PermissionError("需要 root 或免密 sudo 权限")


def _detect_local_ip() -> str:
    # Prefer the primary outbound IPv4 via a non-transmitting UDP connect.
    for target in ("223.5.5.5", "8.8.8.8"):
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(0.5)
            sock.connect((target, 53))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            pass
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    try:
        import psutil

        stats = psutil.net_if_stats()
        candidates: list[str] = []
        for name, addrs in psutil.net_if_addrs().items():
            if name not in stats or not stats[name].isup:
                continue
            for addr in addrs:
                if addr.family != socket.AF_INET:
                    continue
                try:
                    ip_obj = ipaddress.IPv4Address(addr.address)
                except ValueError:
                    continue
                if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_unspecified:
                    continue
                if ip_obj.is_private:
                    return str(ip_obj)
                candidates.append(str(ip_obj))
        if candidates:
            return candidates[0]
    except Exception:
        pass
    return ""


def _parse_os_release() -> dict[str, str]:
    path = Path("/etc/os-release")
    info: dict[str, str] = {}
    if not path.is_file():
        return info
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            info[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return info


def _extract_host_from_request(request_host: Optional[str]) -> str:
    raw = str(request_host or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        parsed = urlparse(raw)
        host = parsed.hostname or ""
    else:
        # Strip optional :port (handling IPv6 brackets cleanly)
        if raw.startswith("["):
            end = raw.find("]")
            host = raw[1:end] if end != -1 else raw
        else:
            host = raw.split(":", 1)[0]
    host = host.strip()
    if not host or host.lower() in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return ""
    try:
        ip_obj = ipaddress.ip_address(host)
        if ip_obj.is_loopback or ip_obj.is_unspecified:
            return ""
        return str(ip_obj)
    except ValueError:
        return host if len(host) <= 253 and _HOST_RE.match(host) else ""


def _is_valid_external_ipv4(ip_obj: ipaddress.IPv4Address) -> bool:
    if (
        ip_obj.is_loopback
        or ip_obj.is_unspecified
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or str(ip_obj) == "255.255.255.255"
    ):
        return False
    return True


def _resolve_external_ipv4(public_host: str) -> str:
    try:
        ip_obj = ipaddress.ip_address(public_host)
        if not isinstance(ip_obj, ipaddress.IPv4Address):
            raise ValueError("coturn external-ip 当前仅支持 IPv4 地址或可解析为 IPv4 的域名")
        if not _is_valid_external_ipv4(ip_obj):
            raise ValueError("公网 IP 不能为回环、未指定、链路本地、组播、保留或广播地址")
        return str(ip_obj)
    except ValueError as exc:
        if "coturn" in str(exc) or "公网 IP" in str(exc):
            raise
    try:
        infos = socket.getaddrinfo(public_host, None, socket.AF_INET, socket.SOCK_DGRAM)
    except socket.gaierror as exc:
        raise ValueError(f"无法将公网域名 {public_host} 解析为 IPv4 地址：{exc}") from exc
    for info in infos:
        addr = info[4][0]
        try:
            ip_obj = ipaddress.IPv4Address(addr)
        except ValueError:
            continue
        if _is_valid_external_ipv4(ip_obj):
            return str(ip_obj)
    raise ValueError(f"域名 {public_host} 未解析到有效 IPv4 地址")


def _extract_host_from_ice_servers(ice_servers: Optional[list]) -> str:
    for item in ice_servers or []:
        if not isinstance(item, dict):
            continue
        urls = item.get("urls")
        url_list = [urls] if isinstance(urls, str) else (urls if isinstance(urls, list) else [])
        for raw_u in url_list:
            s = str(raw_u or "").strip()
            if not s.lower().startswith(("turn:", "turns:")):
                continue
            parsed = _parse_ice_url(s)
            if parsed and parsed["host"] and _HOST_RE.fullmatch(parsed["host"]):
                return parsed["host"]
    return ""


def _parse_ice_url(url: str) -> Optional[dict[str, Any]]:
    raw = str(url or "").strip()
    if not raw:
        return None
    m = re.match(
        r"^(stun|stuns|turn|turns):(?://)?(?:([^@/?#]+)@)?(\[[^\]]+\]|[^:/?#]+)(?::(\d+))?(?:\?([^#]*))?$",
        raw,
        re.IGNORECASE,
    )
    if not m:
        return None
    scheme = m.group(1).lower()
    host = m.group(3)
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    port_str = m.group(4)
    query = (m.group(5) or "").lower()
    transport = "tls" if scheme in ("turns", "stuns") else "udp"
    if "transport=tcp" in query:
        transport = "tcp"
    elif "transport=tls" in query:
        transport = "tls"
    elif "transport=udp" in query:
        transport = "udp"
    default_port = 5349 if transport == "tls" else 3478
    port = int(port_str) if port_str else default_port
    if not (1 <= port <= 65535):
        return None
    return {
        "scheme": scheme,
        "host": host,
        "port": port,
        "transport": transport,
        "is_turn": scheme in ("turn", "turns"),
    }


def _detect_linux_firewall(is_root: bool, has_sudo: bool) -> dict[str, Any]:
    can_priv = is_root or has_sudo
    info: dict[str, Any] = {
        "backend": "none",
        "active": False,
        "can_configure": False,
        "detail": "未检测到已启用的本机防火墙（仍需确认云服务器安全组）",
    }
    if not sys.platform.startswith("linux"):
        info["backend"] = sys.platform
        info["detail"] = "非 Linux 平台不支持自动配置 TURN 本机防火墙"
        return info

    has_ufw = bool(shutil.which("ufw"))
    has_fwd = bool(shutil.which("firewall-cmd"))
    if not has_ufw and not has_fwd:
        return info

    if not can_priv:
        backends = [b for b, ok in (("ufw", has_ufw), ("firewalld", has_fwd)) if ok]
        info["backend"] = "/".join(backends)
        info["detail"] = f"检测到 {'/'.join(backends)}，但无 root/免密 sudo 权限，无法自动检测或放行端口"
        return info

    prefix = _priv_prefix(is_root, has_sudo)
    active_list: list[str] = []
    if has_fwd:
        try:
            r = _run_cmd([*prefix, "firewall-cmd", "--state"], timeout=4)
            if r.returncode == 0 and r.stdout.strip() == "running":
                active_list.append("firewalld")
        except Exception:
            pass
    if has_ufw:
        try:
            r = _run_cmd([*prefix, "ufw", "status"], timeout=4)
            if r.returncode == 0 and "Status: active" in r.stdout:
                active_list.append("ufw")
        except Exception:
            pass

    if len(active_list) == 1:
        b = active_list[0]
        info.update(
            backend=b,
            active=True,
            can_configure=True,
            detail=f"检测到运行中的 {b}，可自动放行 UDP/TCP 端口",
        )
    elif len(active_list) > 1:
        info.update(
            backend="+".join(active_list),
            active=True,
            can_configure=False,
            detail="同时启用了 firewalld 与 ufw，请管理员手动统一配置防火墙",
        )
    else:
        installed = [b for b, ok in (("ufw", has_ufw), ("firewalld", has_fwd)) if ok]
        info.update(
            backend="/".join(installed),
            active=False,
            can_configure=False,
            detail=f"本机 {'/'.join(installed)} 未启用（仅需配置云服务器安全组）",
        )
    return info


def detect_turn_environment(
    request_host: Optional[str] = None,
    existing_ice_servers: Optional[list] = None,
) -> dict[str, Any]:
    """Probe OS, root/sudo/docker capabilities, existing coturn state, and recommend deployment mode."""
    plat = "linux" if sys.platform.startswith("linux") else ("windows" if sys.platform == "win32" else sys.platform)
    os_rel = _parse_os_release() if plat == "linux" else {}
    distro_id = os_rel.get("ID", "").lower()
    distro_like = os_rel.get("ID_LIKE", "").lower()
    distro_name = os_rel.get("PRETTY_NAME") or (
        "Windows" if plat == "windows" else ("macOS" if plat == "darwin" else sys.platform)
    )

    pkg_manager = ""
    if plat == "linux":
        if shutil.which("apt-get"):
            pkg_manager = "apt"
        elif shutil.which("dnf"):
            pkg_manager = "dnf"
        elif shutil.which("yum"):
            pkg_manager = "yum"
        elif shutil.which("apk"):
            pkg_manager = "apk"

    has_systemd = bool(
        plat == "linux" and shutil.which("systemctl") and Path("/run/systemd/system").is_dir()
    )
    is_root = _is_root() if plat == "linux" else False
    has_sudo = False
    if plat == "linux" and not is_root and shutil.which("sudo"):
        try:
            r = _run_cmd(["sudo", "-n", "true"], timeout=3)
            has_sudo = r.returncode == 0
        except Exception:
            has_sudo = False
    can_priv = is_root or has_sudo

    # --- Native coturn capability ---
    has_turnserver = bool(shutil.which("turnserver")) if plat == "linux" else False
    native_running = False
    if has_systemd:
        try:
            r = _run_cmd(["systemctl", "is-active", "coturn"], timeout=3)
            native_running = r.returncode == 0 and r.stdout.strip() == "active"
        except Exception:
            native_running = False

    native_supported = plat == "linux" and has_systemd and (has_turnserver or pkg_manager in ("apt", "dnf", "yum"))
    native_available = native_supported and can_priv
    if plat != "linux":
        native_reason = f"当前服务端运行在 {distro_name}，原生 coturn 自动部署仅支持 Linux（systemd）服务器"
    elif not has_systemd:
        native_reason = "当前 Linux 环境未运行 systemd（例如在容器内），无法通过原生 systemd 部署 coturn"
    elif not has_turnserver and pkg_manager not in ("apt", "dnf", "yum"):
        native_reason = "未找到 apt/dnf/yum 包管理器且未预装 coturn，请手动安装"
    elif not can_priv:
        native_reason = "当前服务端运行用户不是 root，且未配置免密 sudo，无权安装软件包或写入 /etc/turnserver.conf"
    else:
        native_reason = (
            "已检测到运行中的原生 coturn 服务，可直接更新配置并测试"
            if native_running
            else f"具备 {'root' if is_root else '免密 sudo'} 权限，可通过 {pkg_manager or '系统服务'} 自动安装配置 coturn"
        )

    # --- Docker capability ---
    docker_bin = shutil.which("docker")
    docker_installed = bool(docker_bin)
    docker_via_sudo = False
    docker_available = False
    docker_running = False
    docker_reason = ""
    if plat != "linux":
        docker_reason = (
            f"当前为 {distro_name}，Docker 不支持 Linux 原生 --network=host 暴露大段 UDP 中继端口，"
            "建议在 Linux 公网服务器部署 TURN"
        )
    elif not docker_installed:
        docker_reason = "当前服务器未安装 Docker"
    else:
        # Try direct docker first (works when service user is in docker group without root sudo!)
        try:
            r = _run_cmd(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=5)
            if r.returncode == 0:
                docker_available = True
                docker_via_sudo = False
        except Exception:
            pass
        if not docker_available and can_priv:
            try:
                r = _run_cmd([*_priv_prefix(is_root, has_sudo), "docker", "info", "--format", "{{.ServerVersion}}"], timeout=5)
                if r.returncode == 0:
                    docker_available = True
                    docker_via_sudo = not is_root
            except Exception:
                pass
        if docker_available:
            dprefix = (["sudo", "-n"] if docker_via_sudo else [])
            try:
                r = _run_cmd(
                    [*dprefix, "docker", "ps", "--filter", f"name=^{_DOCKER_CONTAINER_NAME}$", "--format", "{{.Names}}"],
                    timeout=5,
                )
                if r.returncode == 0 and _DOCKER_CONTAINER_NAME in r.stdout.splitlines():
                    docker_running = True
            except Exception:
                pass
            docker_reason = (
                f"已检测到运行中的容器 {_DOCKER_CONTAINER_NAME}，可直接更新配置并测试"
                if docker_running
                else "具备 Docker 操作权限，可使用 --network=host 自动部署 coturn 容器"
            )
        else:
            docker_reason = "已安装 Docker，但当前运行用户无权访问 Docker 守护进程（未加入 docker 组且无免密 sudo，或 Docker 未启动）"

    # --- Recommendation ---
    if native_available and docker_available:
        if docker_running and not native_running:
            recommended_mode = "docker"
            recommend_reason = f"检测到容器 {_DOCKER_CONTAINER_NAME} 已在运行，自动推荐沿用 Docker 模式"
        else:
            recommended_mode = "native"
            recommend_reason = "同时具备系统原生与 Docker 权限，优先推荐原生 coturn 服务（零容器层开销、自动配置系统防火墙与开机自启）"
    elif native_available:
        recommended_mode = "native"
        recommend_reason = "具备系统服务管理权限，推荐直接安装原生 coturn（systemd 托管）"
    elif docker_available:
        recommended_mode = "docker"
        recommend_reason = (
            "具备 Docker 权限（无需系统 root 装包），推荐使用 Docker --network=host 模式部署 coturn"
        )
    else:
        recommended_mode = "manual"
        recommend_reason = "当前服务端进程不具备原生部署或 Docker 执行权限，请参考下方针对本机环境生成的命令手动操作"

    local_ip = _detect_local_ip()
    req_host = _extract_host_from_request(request_host)
    existing_turn_host = _extract_host_from_ice_servers(existing_ice_servers)
    suggested_public_host = existing_turn_host or req_host

    firewall = _detect_linux_firewall(is_root, has_sudo)

    return {
        "platform": plat,
        "distro_id": distro_id,
        "distro_like": distro_like,
        "distro_name": distro_name,
        "pkg_manager": pkg_manager,
        "has_systemd": has_systemd,
        "is_root": is_root,
        "has_passwordless_sudo": has_sudo,
        "can_auto_setup": native_available or docker_available,
        "recommended_mode": recommended_mode,
        "recommend_reason": recommend_reason,
        "local_ip": local_ip,
        "suggested_public_host": suggested_public_host,
        "native": {
            "supported": native_supported,
            "available": native_available,
            "installed": has_turnserver,
            "running": native_running,
            "reason": native_reason,
        },
        "docker": {
            "installed": docker_installed,
            "available": docker_available,
            "via_sudo": docker_via_sudo,
            "running": docker_running,
            "container_name": _DOCKER_CONTAINER_NAME,
            "reason": docker_reason,
        },
        "firewall": firewall,
    }


_DENIED_PEER_IPS: tuple[str, ...] = (
    "0.0.0.0-0.255.255.255",
    "10.0.0.0-10.255.255.255",
    "100.64.0.0-100.127.255.255",
    "127.0.0.0-127.255.255.255",
    "169.254.0.0-169.254.255.255",
    "172.16.0.0-172.31.255.255",
    "192.168.0.0-192.168.255.255",
    "::1",
    "fc00::-fdff:ffff:ffff:ffff:ffff:ffff:ffff:ffff",
    "fe80::-febf:ffff:ffff:ffff:ffff:ffff:ffff:ffff",
    "::ffff:0.0.0.0-::ffff:0.255.255.255",
    "::ffff:10.0.0.0-::ffff:10.255.255.255",
    "::ffff:100.64.0.0-::ffff:100.127.255.255",
    "::ffff:127.0.0.0-::ffff:127.255.255.255",
    "::ffff:169.254.0.0-::ffff:169.254.255.255",
    "::ffff:172.16.0.0-::ffff:172.31.255.255",
    "::ffff:192.168.0.0-::ffff:192.168.255.255",
)


def _render_turnserver_conf(
    *,
    external_ip: str,
    local_ip: str,
    port: int,
    min_port: int,
    max_port: int,
    username: str,
    password: str,
    realm: str,
    for_docker: bool = False,
) -> str:
    ext_line = f"{external_ip}/{local_ip}" if (local_ip and local_ip != external_ip) else external_ip
    lines = [
        "# Managed by ClassroomControl automated TURN setup",
        f"listening-port={port}",
        "listening-ip=0.0.0.0",
        f"external-ip={ext_line}",
        f"min-port={min_port}",
        f"max-port={max_port}",
        "fingerprint",
        "lt-cred-mech",
        f"user={username}:{password}",
        f"realm={realm}",
        "stale-nonce=600",
        "total-quota=200",
        "user-quota=50",
        "no-tls",
        "no-dtls",
        "no-cli",
        "no-tcp-relay",
        "no-loopback-peers",
        "no-multicast-peers",
    ]
    if for_docker:
        lines.extend([
            "log-file=stdout",
            "pidfile=/tmp/turnserver.pid",
            "userdb=/tmp/turndb",
        ])
    for rng in _DENIED_PEER_IPS:
        lines.append(f"denied-peer-ip={rng}")
    lines.append("")
    return "\n".join(lines)


def build_manual_guide(
    env: dict[str, Any],
    *,
    public_host: str = "",
    external_ip: str = "",
    local_ip: str = "",
    port: int = 3478,
    min_port: int = 50000,
    max_port: int = 50500,
    username: str = "classroom",
    password: str = "<请替换为你的强密码>",
    realm: str = "classroom.local",
) -> dict[str, Any]:
    """Generate tailored copy-paste manual setup & firewall instructions."""
    pub = public_host or env.get("suggested_public_host") or "<服务器公网IP>"
    ext_ip = external_ip or pub
    loc = local_ip or env.get("local_ip") or "<服务器内网IP>"
    pkg = env.get("pkg_manager", "")
    is_rhel = pkg in ("dnf", "yum") or any(
        k in (env.get("distro_id", "") + " " + env.get("distro_like", ""))
        for k in ("centos", "rhel", "rocky", "almalinux", "fedora", "opencloudos", "anolis")
    )
    conf_path = "/etc/coturn/turnserver.conf" if is_rhel else "/etc/turnserver.conf"
    service_group = "coturn" if is_rhel else "turnserver"
    install_cmd = (
        "sudo dnf install -y epel-release && sudo dnf install -y coturn"
        if is_rhel
        else "sudo apt update && sudo apt install -y coturn"
    )

    is_ipv4_literal = False
    try:
        ipaddress.IPv4Address(ext_ip)
        is_ipv4_literal = True
    except ValueError:
        pass

    if is_ipv4_literal:
        pub_ip_line = f'PUBLIC_IP="{ext_ip}"'
    elif ext_ip.startswith("<"):
        pub_ip_line = 'PUBLIC_IP="<请替换为服务器公网IPv4>"'
    else:
        pub_ip_line = f'PUBLIC_IP=$(getent ahostsv4 "{ext_ip}" | awk \'NR==1{{print $1}}\')'

    local_ip_line = f'LOCAL_IP="{loc}"' if local_ip else "LOCAL_IP=$(hostname -I | awk '{print $1}')"
    ext_shell_expr = (
        '"${PUBLIC_IP}"'
        if (local_ip and is_ipv4_literal and local_ip == ext_ip)
        else '"${PUBLIC_IP}/${LOCAL_IP}"'
    )

    static_conf_lines = [
        f"listening-port={port}",
        "listening-ip=0.0.0.0",
        f"min-port={min_port}",
        f"max-port={max_port}",
        "fingerprint",
        "lt-cred-mech",
        f"user={username}:{password}",
        f"realm={realm}",
        "stale-nonce=600",
        "total-quota=200",
        "user-quota=50",
        "no-tls",
        "no-dtls",
        "no-cli",
        "no-tcp-relay",
        "no-loopback-peers",
        "no-multicast-peers",
        *[f"denied-peer-ip={r}" for r in _DENIED_PEER_IPS],
    ]

    native_script = "\n".join([
        install_cmd,
        pub_ip_line,
        local_ip_line,
        "{",
        f"  printf 'external-ip=%s\\n' {ext_shell_expr}",
        "  cat <<'EOF'",
        *static_conf_lines,
        "EOF",
        f"}} | sudo tee {conf_path} > /dev/null",
        f"sudo chown root:{service_group} {conf_path} 2>/dev/null || true",
        f"sudo chmod 640 {conf_path}",
        *([] if is_rhel else ["sudo sed -i 's/^#TURNSERVER_ENABLED=1/TURNSERVER_ENABLED=1/' /etc/default/coturn 2>/dev/null || true"]),
        "sudo systemctl enable --now coturn",
        "sudo systemctl status coturn --no-pager",
    ])

    docker_conf = "/opt/classroom-coturn/turnserver.conf"
    docker_script = "\n".join([
        "sudo mkdir -p /opt/classroom-coturn",
        pub_ip_line,
        local_ip_line,
        "{",
        f"  printf 'external-ip=%s\\n' {ext_shell_expr}",
        "  cat <<'EOF'",
        *static_conf_lines,
        "log-file=stdout",
        "pidfile=/tmp/turnserver.pid",
        "userdb=/tmp/turndb",
        "EOF",
        f"}} | sudo tee {docker_conf} > /dev/null",
        f"sudo chown 65534:65534 {docker_conf}",
        f"sudo chmod 600 {docker_conf}",
        f"docker rm -f {_DOCKER_CONTAINER_NAME} 2>/dev/null || true",
        f"docker run -d --name {_DOCKER_CONTAINER_NAME} --restart=always --network=host \\",
        f"  -v {docker_conf}:/etc/coturn/turnserver.conf:ro \\",
        f"  {_DOCKER_IMAGE} --log-file=stdout -c /etc/coturn/turnserver.conf",
    ])

    fw_ufw = "\n".join([
        f"sudo ufw allow {port}/udp",
        f"sudo ufw allow {port}/tcp",
        f"sudo ufw allow {min_port}:{max_port}/udp",
        "sudo ufw reload",
    ])
    fw_firewalld = "\n".join([
        f"sudo firewall-cmd --permanent --add-port={port}/udp",
        f"sudo firewall-cmd --permanent --add-port={port}/tcp",
        f"sudo firewall-cmd --permanent --add-port={min_port}-{max_port}/udp",
        "sudo firewall-cmd --reload",
    ])

    return {
        "reason": env.get("recommend_reason", ""),
        "native_label": "RHEL / CentOS / Rocky / OpenCloudOS 原生部署命令" if is_rhel else "Ubuntu / Debian 原生部署命令",
        "native_commands": native_script,
        "docker_commands": docker_script,
        "firewall_ufw": fw_ufw,
        "firewall_firewalld": fw_firewalld,
        "cloud_firewall_rules": [
            {"direction": "入站", "protocol": "UDP", "port": str(port), "source": "0.0.0.0/0", "purpose": "STUN/TURN 协商与控制（必填）"},
            {"direction": "入站", "protocol": "UDP", "port": f"{min_port}-{max_port}", "source": "0.0.0.0/0", "purpose": "TURN 媒体中继端口段（必填）"},
            {"direction": "入站", "protocol": "TCP", "port": str(port), "source": "0.0.0.0/0", "purpose": "浏览器备用（可选，原生学生端走 UDP）"},
        ],
        "notes": [
            "原生 C++ 学生端底层 libjuice 仅支持 UDP TURN（turn:地址:端口），不要配置 ?transport=tcp 或 turns:。",
            "云服务器安全组必须同时放行 UDP 监听端口和 UDP 中继端口段，仅开本机防火墙不够。",
            "若公网入口填写域名，请确保 external-ip 使用对应的公网 IPv4 地址。",
        ],
    }


def validate_turn_params(payload: dict[str, Any], env: dict[str, Any]) -> TurnSetupParams:
    mode = str(payload.get("mode") or "auto").strip().lower()
    if mode not in ("auto", "native", "docker"):
        raise ValueError("mode 必须为 auto / native / docker")

    public_host = str(payload.get("public_host") or "").strip()
    if not public_host:
        raise ValueError("请填写服务器公网 IP 或域名")
    if len(public_host) > 253:
        raise ValueError("公网 IP / 域名过长")
    # Allow IP literal or valid hostname
    try:
        ipaddress.ip_address(public_host)
    except ValueError:
        if not _HOST_RE.match(public_host):
            raise ValueError("公网 IP / 域名格式不合法")
    external_ip = _resolve_external_ipv4(public_host)

    local_ip = str(payload.get("local_ip") or env.get("local_ip") or "").strip()
    if local_ip:
        try:
            lip = ipaddress.IPv4Address(local_ip)
            if lip.is_loopback or lip.is_unspecified:
                local_ip = ""
            else:
                local_ip = str(lip)
        except ValueError as exc:
            raise ValueError("本机内网 IP 必须为合法的 IPv4 地址") from exc

    def _parse_port(val: Any, default: int, label: str) -> int:
        if val is None or val == "":
            return default
        if isinstance(val, bool):
            raise ValueError(f"{label} 必须为整数")
        try:
            p = int(val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label} 必须为整数") from exc
        if not (1024 <= p <= 65535):
            raise ValueError(f"{label} 必须在 1024–65535 之间")
        return p

    port = _parse_port(payload.get("port"), 3478, "TURN 监听端口")
    min_port = _parse_port(payload.get("min_port"), 50000, "中继起始端口")
    max_port = _parse_port(payload.get("max_port"), 50500, "中继结束端口")
    if min_port > max_port:
        raise ValueError("中继起始端口不能大于结束端口")
    if max_port - min_port < 10:
        raise ValueError("中继端口段至少需要 10 个端口")
    if max_port - min_port > 5000:
        raise ValueError("中继端口段跨度不能超过 5000（建议 50000–50500）")
    if min_port <= port <= max_port:
        raise ValueError("TURN 监听端口不能落在中继端口段范围内")

    username = str(payload.get("username") or "classroom").strip()
    if not _USER_RE.match(username):
        raise ValueError("TURN 用户名仅允许字母、数字、._-（1–48 位）")

    raw_password = str(payload.get("password") or "").strip()
    password = raw_password if raw_password else generate_turn_password()
    if not _PASS_RE.match(password):
        raise ValueError("TURN 密码需为 8–64 位，仅允许字母、数字及 !@#$%^&*._+-（不含冒号与空格）")

    realm = str(payload.get("realm") or "classroom.local").strip()
    if not _REALM_RE.match(realm):
        raise ValueError("realm 仅允许字母、数字、.-（1–64 位）")

    configure_firewall = bool(payload.get("configure_firewall", True))
    apply_to_config = bool(payload.get("apply_to_config", True))

    return TurnSetupParams(
        mode=mode,
        public_host=public_host,
        external_ip=external_ip,
        local_ip=local_ip,
        port=port,
        min_port=min_port,
        max_port=max_port,
        username=username,
        password=password,
        realm=realm,
        configure_firewall=configure_firewall,
        apply_to_config=apply_to_config,
    )


# ---------------------------------------------------------------------------
# Pure-Python RFC 5389 / RFC 5766 STUN & TURN UDP self-test
# ---------------------------------------------------------------------------


def _pack_stun_attr(attr_type: int, value: bytes) -> bytes:
    pad = (-len(value)) % 4
    return struct.pack("!HH", attr_type, len(value)) + value + (b"\x00" * pad)


def _build_stun_message(
    msg_type: int,
    attrs: list[tuple[int, bytes]],
    *,
    txn_id: Optional[bytes] = None,
    integrity_key: Optional[bytes] = None,
    with_fingerprint: bool = True,
) -> tuple[bytes, bytes]:
    tid = txn_id or os.urandom(12)
    body = b"".join(_pack_stun_attr(t, v) for t, v in attrs)
    if integrity_key is not None:
        # RFC 5389 §15.4: length field includes the 24-byte MESSAGE-INTEGRITY attribute.
        hdr_for_hmac = struct.pack("!HHI12s", msg_type, len(body) + 24, _STUN_MAGIC_COOKIE, tid)
        digest = hmac.new(integrity_key, hdr_for_hmac + body, hashlib.sha1).digest()
        body += _pack_stun_attr(_ATTR_MESSAGE_INTEGRITY, digest)
    if with_fingerprint:
        hdr_for_fp = struct.pack("!HHI12s", msg_type, len(body) + 8, _STUN_MAGIC_COOKIE, tid)
        crc = (zlib.crc32(hdr_for_fp + body) & 0xFFFFFFFF) ^ 0x5354554E
        body += _pack_stun_attr(_ATTR_FINGERPRINT, struct.pack("!I", crc))
    header = struct.pack("!HHI12s", msg_type, len(body), _STUN_MAGIC_COOKIE, tid)
    return header + body, tid


def _decode_xor_address(value: bytes, txn_id: bytes) -> Optional[tuple[str, int]]:
    if len(value) < 8:
        return None
    family = value[1]
    xport = struct.unpack("!H", value[2:4])[0]
    port = xport ^ (_STUN_MAGIC_COOKIE >> 16)
    if family == 0x01 and len(value) >= 8:
        xaddr = struct.unpack("!I", value[4:8])[0]
        ip_bytes = struct.pack("!I", xaddr ^ _STUN_MAGIC_COOKIE)
        return str(ipaddress.IPv4Address(ip_bytes)), port
    if family == 0x02 and len(value) >= 20:
        mask = struct.pack("!I", _STUN_MAGIC_COOKIE) + txn_id
        ip_bytes = bytes(a ^ b for a, b in zip(value[4:20], mask))
        return str(ipaddress.IPv6Address(ip_bytes)), port
    return None


def _decode_mapped_address(value: bytes) -> Optional[tuple[str, int]]:
    if len(value) < 8:
        return None
    family = value[1]
    port = struct.unpack("!H", value[2:4])[0]
    if family == 0x01 and len(value) >= 8:
        return str(ipaddress.IPv4Address(value[4:8])), port
    if family == 0x02 and len(value) >= 20:
        return str(ipaddress.IPv6Address(value[4:20])), port
    return None


def _parse_stun_response(data: bytes, expected_txn: bytes) -> Optional[dict[str, Any]]:
    if len(data) < 20:
        return None
    msg_type, msg_len, cookie, txn_id = struct.unpack("!HHI12s", data[:20])
    if cookie != _STUN_MAGIC_COOKIE or txn_id != expected_txn:
        return None
    if 20 + msg_len > len(data):
        return None
    attrs: dict[int, bytes] = {}
    pos = 20
    end = 20 + msg_len
    while pos + 4 <= end:
        atype, alen = struct.unpack("!HH", data[pos : pos + 4])
        pos += 4
        if pos + alen > end:
            break
        attrs[atype] = data[pos : pos + alen]
        pos += alen + ((-alen) % 4)

    result: dict[str, Any] = {"msg_type": msg_type, "attrs": attrs}
    if _ATTR_ERROR_CODE in attrs and len(attrs[_ATTR_ERROR_CODE]) >= 4:
        ev = attrs[_ATTR_ERROR_CODE]
        code = (ev[2] & 0x07) * 100 + ev[3]
        reason = ev[4:].decode("utf-8", errors="replace")
        result["error_code"] = code
        result["error_reason"] = reason
    if _ATTR_REALM in attrs:
        result["realm"] = attrs[_ATTR_REALM].decode("utf-8", errors="replace")
    if _ATTR_NONCE in attrs:
        result["nonce"] = attrs[_ATTR_NONCE].decode("utf-8", errors="replace")
    if _ATTR_XOR_MAPPED_ADDRESS in attrs:
        result["mapped"] = _decode_xor_address(attrs[_ATTR_XOR_MAPPED_ADDRESS], txn_id)
    elif _ATTR_MAPPED_ADDRESS in attrs:
        result["mapped"] = _decode_mapped_address(attrs[_ATTR_MAPPED_ADDRESS])
    if _ATTR_XOR_RELAYED_ADDRESS in attrs:
        result["relayed"] = _decode_xor_address(attrs[_ATTR_XOR_RELAYED_ADDRESS], txn_id)
    return result


def _udp_stun_exchange(
    sock: socket.socket,
    addr: tuple[str, int],
    packet: bytes,
    txn_id: bytes,
    timeout: float,
) -> tuple[Optional[dict[str, Any]], int]:
    t0 = time.monotonic()
    deadline = t0 + timeout
    attempt = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, int((time.monotonic() - t0) * 1000)
        sock.sendto(packet, addr)
        wait_slice = min(remaining, 0.5 * (2 ** min(attempt, 2)))
        slice_deadline = min(deadline, time.monotonic() + max(0.05, wait_slice))
        attempt += 1
        try:
            while True:
                inner_rem = slice_deadline - time.monotonic()
                if inner_rem <= 0:
                    break
                sock.settimeout(max(0.02, inner_rem))
                data, src = sock.recvfrom(4096)
                if src[0] != addr[0]:
                    continue
                parsed = _parse_stun_response(data, txn_id)
                if parsed is not None:
                    return parsed, int((time.monotonic() - t0) * 1000)
        except socket.timeout:
            continue


def test_stun_udp(host: str, port: int, timeout: float = 2.5) -> dict[str, Any]:
    """Send a real RFC 5389 STUN Binding Request over UDP and parse XOR-MAPPED-ADDRESS."""
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_DGRAM)
    except socket.gaierror as exc:
        return {"ok": False, "error": f"DNS 解析失败: {exc}"}
    if not infos:
        return {"ok": False, "error": "未解析到 IPv4 地址"}
    target = (infos[0][4][0], port)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        pkt, tid = _build_stun_message(_STUN_BINDING_REQUEST, [], with_fingerprint=False)
        resp, rtt_ms = _udp_stun_exchange(sock, target, pkt, tid, timeout)
        if resp is None:
            return {"ok": False, "rtt_ms": rtt_ms, "error": f"UDP {target[0]}:{port} 无响应（超时）"}
        if resp["msg_type"] != _STUN_BINDING_SUCCESS:
            code = resp.get("error_code")
            return {"ok": False, "rtt_ms": rtt_ms, "error": f"STUN 返回错误 ({code or hex(resp['msg_type'])})"}
        mapped = resp.get("mapped")
        return {
            "ok": True,
            "rtt_ms": rtt_ms,
            "mapped_address": f"{mapped[0]}:{mapped[1]}" if mapped else "",
            "mapped_ip": mapped[0] if mapped else "",
            "mapped_port": mapped[1] if mapped else 0,
        }
    except OSError as exc:
        return {"ok": False, "error": f"UDP 通信失败: {exc}"}
    finally:
        sock.close()


def test_turn_udp(
    host: str,
    port: int,
    username: str,
    password: str,
    *,
    timeout: float = 3.5,
    expected_external_ip: str = "",
    min_port: int = 0,
    max_port: int = 0,
) -> dict[str, Any]:
    """Perform a full RFC 5766 UDP TURN Allocate (401 -> Auth Allocate -> XOR-RELAYED-ADDRESS -> Refresh 0)."""
    if not username or not password:
        return {"ok": False, "error": "TURN 测试需要提供 username 和 credential"}
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_DGRAM)
    except socket.gaierror as exc:
        return {"ok": False, "error": f"DNS 解析失败: {exc}"}
    if not infos:
        return {"ok": False, "error": "未解析到 IPv4 地址"}
    target = (infos[0][4][0], port)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    t_start = time.monotonic()
    try:
        req_transport = bytes([17, 0, 0, 0])  # UDP = 17
        # Step 1: Unauthenticated Allocate -> expect 401 with REALM + NONCE
        pkt1, tid1 = _build_stun_message(
            _TURN_ALLOCATE_REQUEST,
            [(_ATTR_REQUESTED_TRANSPORT, req_transport)],
            with_fingerprint=True,
        )
        resp1, _ = _udp_stun_exchange(sock, target, pkt1, tid1, min(timeout, 2.0))
        if resp1 is None:
            return {
                "ok": False,
                "rtt_ms": int((time.monotonic() - t_start) * 1000),
                "error": f"UDP {target[0]}:{port} 无响应（服务未监听或防火墙拦截 UDP {port}）",
            }
        if resp1["msg_type"] == _TURN_ALLOCATE_SUCCESS:
            # Server didn't require auth (unusual, but handle gracefully)
            resp2 = resp1
            realm = ""
            nonce = ""
            key = b""
        elif resp1["msg_type"] == _TURN_ALLOCATE_ERROR and resp1.get("error_code") == 401:
            realm = resp1.get("realm", "")
            nonce = resp1.get("nonce", "")
            if not realm or not nonce:
                return {"ok": False, "error": "TURN 401 响应缺少 REALM 或 NONCE"}
            key = hashlib.md5(f"{username}:{realm}:{password}".encode("utf-8")).digest()
            pkt2, tid2 = _build_stun_message(
                _TURN_ALLOCATE_REQUEST,
                [
                    (_ATTR_REQUESTED_TRANSPORT, req_transport),
                    (_ATTR_USERNAME, username.encode("utf-8")),
                    (_ATTR_REALM, realm.encode("utf-8")),
                    (_ATTR_NONCE, nonce.encode("utf-8")),
                ],
                integrity_key=key,
                with_fingerprint=True,
            )
            resp2, _ = _udp_stun_exchange(sock, target, pkt2, tid2, max(1.0, timeout - (time.monotonic() - t_start)))
            if resp2 is None:
                return {
                    "ok": False,
                    "rtt_ms": int((time.monotonic() - t_start) * 1000),
                    "error": "TURN 认证 Allocate 请求超时",
                }
        else:
            code = resp1.get("error_code")
            reason = resp1.get("error_reason", "")
            return {
                "ok": False,
                "rtt_ms": int((time.monotonic() - t_start) * 1000),
                "error": f"TURN 初始 Allocate 返回异常 ({code or hex(resp1['msg_type'])} {reason})".strip(),
            }

        rtt_ms = int((time.monotonic() - t_start) * 1000)
        if resp2["msg_type"] != _TURN_ALLOCATE_SUCCESS:
            code = resp2.get("error_code")
            reason = resp2.get("error_reason", "")
            if code == 401:
                return {"ok": False, "rtt_ms": rtt_ms, "error": "TURN 鉴权失败（用户名或密码不匹配）"}
            return {
                "ok": False,
                "rtt_ms": rtt_ms,
                "error": f"TURN Allocate 失败 ({code or hex(resp2['msg_type'])} {reason})".strip(),
            }

        relayed = resp2.get("relayed")
        mapped = resp2.get("mapped")

        # Release the temporary allocation cleanly (best-effort)
        if key and realm and nonce:
            try:
                pkt_rel, _ = _build_stun_message(
                    _TURN_REFRESH_REQUEST,
                    [
                        (_ATTR_LIFETIME, struct.pack("!I", 0)),
                        (_ATTR_USERNAME, username.encode("utf-8")),
                        (_ATTR_REALM, realm.encode("utf-8")),
                        (_ATTR_NONCE, nonce.encode("utf-8")),
                    ],
                    integrity_key=key,
                    with_fingerprint=True,
                )
                sock.sendto(pkt_rel, target)
            except OSError:
                pass

        if not relayed:
            return {"ok": False, "rtt_ms": rtt_ms, "error": "TURN Allocate 成功但响应缺少 XOR-RELAYED-ADDRESS"}

        relayed_ip, relayed_port = relayed
        warnings: list[str] = []
        external_ip_matches = True
        if expected_external_ip and relayed_ip != expected_external_ip:
            external_ip_matches = False
            warnings.append(
                f"中继返回地址为 {relayed_ip}，与预期公网 IP {expected_external_ip} 不一致，请检查 coturn external-ip 配置"
            )
        else:
            try:
                if ipaddress.ip_address(relayed_ip).is_private:
                    warnings.append(
                        f"中继返回地址 {relayed_ip} 为私网 IP，跨公网连接将失败，请在 coturn 配置 external-ip=<公网IP>/<内网IP>"
                    )
            except ValueError:
                pass
        relay_port_in_range = True
        if min_port and max_port and not (min_port <= relayed_port <= max_port):
            relay_port_in_range = False
            warnings.append(f"分配的中继端口 {relayed_port} 不在预设范围 {min_port}-{max_port} 内")

        return {
            "ok": True,
            "rtt_ms": rtt_ms,
            "relayed_address": f"{relayed_ip}:{relayed_port}",
            "relayed_ip": relayed_ip,
            "relayed_port": relayed_port,
            "mapped_address": f"{mapped[0]}:{mapped[1]}" if mapped else "",
            "external_ip_matches": external_ip_matches,
            "relay_port_in_range": relay_port_in_range,
            "warnings": warnings,
        }
    except OSError as exc:
        return {"ok": False, "error": f"TURN UDP 通信失败: {exc}"}
    finally:
        sock.close()


_MAX_TEST_URLS = 16


def _probe_single_ice_url(u_str: str, username: str, credential: str) -> dict[str, Any]:
    parsed = _parse_ice_url(u_str)
    if not parsed:
        return {"urls": u_str, "kind": "unknown", "ok": False, "error": "URL 格式不合法"}
    if parsed["is_turn"]:
        if parsed["transport"] != "udp":
            return {
                "urls": u_str,
                "kind": "turn",
                "transport": parsed["transport"],
                "ok": False,
                "error": f"原生学生端底层 libjuice 仅支持 UDP TURN，不支持 {parsed['transport'].upper()} 传输；请改用 turn:{parsed['host']}:{parsed['port']}",
            }
        res = test_turn_udp(parsed["host"], parsed["port"], username, credential)
        if not res["ok"] and "无响应" in str(res.get("error", "")):
            local_res = test_turn_udp("127.0.0.1", parsed["port"], username, credential, timeout=1.5)
            if local_res.get("ok"):
                res["local_ok"] = True
                res["local_relayed_address"] = local_res.get("relayed_address", "")
                res["error"] = (
                    f"从本机访问公网地址 {parsed['host']}:{parsed['port']} 超时，"
                    f"但本机 127.0.0.1:{parsed['port']} 鉴权已通（分配中继 {local_res.get('relayed_address')}）："
                    f"可能是云服务器不支持本机回环访问公网 IP，或云安全组尚未放行 UDP {parsed['port']}"
                )
        return {"urls": u_str, "kind": "turn", "transport": "udp", **res}

    if parsed["transport"] != "udp":
        return {
            "urls": u_str,
            "kind": "stun",
            "transport": parsed["transport"],
            "ok": False,
            "error": f"原生学生端仅支持 UDP STUN，暂不支持 {parsed['transport'].upper()} 传输；请改用 stun:{parsed['host']}:{parsed['port']}",
        }
    res = test_stun_udp(parsed["host"], parsed["port"])
    if not res["ok"] and "无响应" in str(res.get("error", "")):
        local_res = test_stun_udp("127.0.0.1", parsed["port"], timeout=1.2)
        if local_res.get("ok"):
            res["local_ok"] = True
            res["error"] = (
                f"公网地址 {parsed['host']}:{parsed['port']} 无响应，但本机 127.0.0.1:{parsed['port']} 已通："
                f"请确认云安全组已放行 UDP {parsed['port']}（或云厂商限制本机回环）"
            )
    return {"urls": u_str, "kind": "stun", "transport": "udp", **res}


def test_ice_servers_list(servers: list[dict[str, Any]]) -> dict[str, Any]:
    """Test a list of configured ICE server entries concurrently (STUN Binding & UDP TURN Allocate)."""
    items: list[tuple[str, str, str]] = []
    for entry in servers or []:
        if not isinstance(entry, dict):
            continue
        raw_urls = entry.get("urls")
        url_list = [raw_urls] if isinstance(raw_urls, str) else (raw_urls if isinstance(raw_urls, list) else [])
        username = str(entry.get("username") or "").strip()
        credential = str(entry.get("credential") or "").strip()
        for u in url_list:
            u_str = str(u or "").strip()
            if u_str:
                items.append((u_str, username, credential))
                if len(items) > _MAX_TEST_URLS:
                    raise ValueError(f"单次最多测试 {_MAX_TEST_URLS} 个 STUN/TURN 地址")

    if not items:
        return {"ok": True, "has_working_turn": False, "has_working_stun": False, "results": []}

    results: list[dict[str, Any]] = []
    max_workers = min(8, len(items))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_probe_single_ice_url, u, usr, cred) for (u, usr, cred) in items]
        for fut in futs:
            results.append(fut.result())

    has_working_turn = any(r.get("kind") == "turn" and r.get("ok") for r in results)
    has_working_stun = any(r.get("kind") == "stun" and r.get("ok") for r in results)
    return {
        "ok": True,
        "has_working_turn": has_working_turn,
        "has_working_stun": has_working_stun,
        "results": results,
    }


# ---------------------------------------------------------------------------
# Automated deployment (native systemd / Docker host-network)
# ---------------------------------------------------------------------------


def _configure_turn_firewall_linux(
    params: TurnSetupParams,
    is_root: bool,
    has_sudo: bool,
    fw_info: dict[str, Any],
) -> dict[str, Any]:
    if not params.configure_firewall:
        return {"name": "firewall", "title": "配置本机防火墙", "status": "skipped", "detail": "已跳过（未勾选自动配置本机防火墙）"}
    if not fw_info.get("active"):
        return {
            "name": "firewall",
            "title": "配置本机防火墙",
            "status": "skipped",
            "detail": fw_info.get("detail") or "未检测到运行中的本机防火墙（请务必在云服务器控制台安全组放行端口）",
        }
    if not fw_info.get("can_configure"):
        return {
            "name": "firewall",
            "title": "配置本机防火墙",
            "status": "warn",
            "detail": fw_info.get("detail") or "无权限自动修改本机防火墙，请按下方命令手动放行",
        }

    prefix = _priv_prefix(is_root, has_sudo)
    backend = fw_info.get("backend")
    try:
        if backend == "ufw":
            cmds = [
                [*prefix, "ufw", "allow", f"{params.port}/udp"],
                [*prefix, "ufw", "allow", f"{params.port}/tcp"],
                [*prefix, "ufw", "allow", f"{params.min_port}:{params.max_port}/udp"],
                [*prefix, "ufw", "reload"],
            ]
            for c in cmds:
                r = _run_cmd(c, timeout=10)
                if r.returncode != 0:
                    raise RuntimeError((r.stderr or r.stdout or f"exit {r.returncode}").strip()[:300])
            return {
                "name": "firewall",
                "title": "配置本机防火墙 (ufw)",
                "status": "ok",
                "detail": f"已放行 UDP/TCP {params.port} 与 UDP {params.min_port}:{params.max_port}（仍需确认云安全组已同步放行）",
            }
        if backend == "firewalld":
            zones: list[str] = []
            r_az = _run_cmd([*prefix, "firewall-cmd", "--get-active-zones"], timeout=5)
            if r_az.returncode == 0:
                for line in r_az.stdout.splitlines():
                    if line and not line[0].isspace():
                        z = line.strip()
                        if _ZONE_RE.match(z) and z not in zones:
                            zones.append(z)
            if not zones:
                r_dz = _run_cmd([*prefix, "firewall-cmd", "--get-default-zone"], timeout=5)
                dz = r_dz.stdout.strip() if r_dz.returncode == 0 else ""
                if _ZONE_RE.match(dz):
                    zones.append(dz)
            cmds: list[list[str]] = []
            target_zones = zones if zones else [""]
            for z in target_zones:
                zflag = [f"--zone={z}"] if z else []
                cmds.extend([
                    [*prefix, "firewall-cmd", "--permanent", *zflag, f"--add-port={params.port}/udp"],
                    [*prefix, "firewall-cmd", "--permanent", *zflag, f"--add-port={params.port}/tcp"],
                    [*prefix, "firewall-cmd", "--permanent", *zflag, f"--add-port={params.min_port}-{params.max_port}/udp"],
                ])
            cmds.append([*prefix, "firewall-cmd", "--reload"])
            for c in cmds:
                r = _run_cmd(c, timeout=10)
                if r.returncode != 0:
                    raise RuntimeError((r.stderr or r.stdout or f"exit {r.returncode}").strip()[:300])
            zone_label = f"（区域 {','.join(zones)}）" if zones else ""
            return {
                "name": "firewall",
                "title": "配置本机防火墙 (firewalld)",
                "status": "ok",
                "detail": f"已放行 UDP/TCP {params.port} 与 UDP {params.min_port}-{params.max_port}{zone_label}（仍需确认云安全组已同步放行）",
            }
    except Exception as exc:
        return {
            "name": "firewall",
            "title": f"配置本机防火墙 ({backend})",
            "status": "warn",
            "detail": f"本机防火墙规则写入失败（不影响 TURN 启动，请手动放行）：{exc}",
        }
    return {"name": "firewall", "title": "配置本机防火墙", "status": "skipped", "detail": "无需本机防火墙操作"}


def _resolve_native_coturn_target(pkg: str) -> tuple[Path, Optional[str], Optional[str]]:
    """Detect systemd coturn.service config path and daemon User/Group so coturn can read the file."""
    conf_path: Optional[Path] = None
    svc_user: Optional[str] = None
    svc_group: Optional[str] = None

    try:
        r_show = _run_cmd(["systemctl", "show", "-p", "User", "-p", "Group", "coturn"], timeout=5)
        if r_show.returncode == 0:
            for ln in r_show.stdout.splitlines():
                if ln.startswith("User="):
                    val = ln.split("=", 1)[1].strip()
                    if val and val != "root":
                        svc_user = val
                elif ln.startswith("Group="):
                    val = ln.split("=", 1)[1].strip()
                    if val and val != "root":
                        svc_group = val
    except Exception:
        pass

    try:
        r_cat = _run_cmd(["systemctl", "cat", "coturn"], timeout=5)
        if r_cat.returncode == 0:
            m = re.search(r"ExecStart=.*?(?:-c\s+|--config=)(/etc/[A-Za-z0-9_./-]+)", r_cat.stdout)
            if m:
                candidate = Path(m.group(1))
                if ".." not in candidate.parts:
                    conf_path = candidate
    except Exception:
        pass

    if conf_path is None:
        if pkg in ("dnf", "yum"):
            conf_path = Path("/etc/coturn/turnserver.conf")
        elif Path("/etc/turnserver.conf").is_file() or not Path("/etc/coturn/turnserver.conf").is_file():
            conf_path = Path("/etc/turnserver.conf")
        else:
            conf_path = Path("/etc/coturn/turnserver.conf")

    if not svc_user and not svc_group and pwd is not None and grp is not None:
        for cand in ("turnserver", "coturn"):
            try:
                pwd.getpwnam(cand)
                svc_user = cand
                try:
                    grp.getgrnam(cand)
                    svc_group = cand
                except KeyError:
                    pass
                break
            except KeyError:
                continue
    elif svc_user and not svc_group and grp is not None:
        try:
            grp.getgrnam(svc_user)
            svc_group = svc_user
        except KeyError:
            pass

    return conf_path, svc_user, svc_group


def _deploy_native_linux(params: TurnSetupParams, env: dict[str, Any], steps: list[dict[str, Any]]) -> None:
    prefix = _priv_prefix(env["is_root"], env["has_passwordless_sudo"])
    pkg = env.get("pkg_manager", "")

    # 1) Install coturn if missing
    if env["native"]["installed"]:
        steps.append({"name": "install", "title": "检查 coturn 软件包", "status": "ok", "detail": "系统已安装 coturn"})
    else:
        if pkg == "apt":
            r1 = _run_cmd([*prefix, "apt-get", "update", "-qq"], timeout=90, extra_env={"DEBIAN_FRONTEND": "noninteractive"})
            if r1.returncode != 0:
                raise RuntimeError(f"apt-get update 失败: {(r1.stderr or r1.stdout).strip()[:300]}")
            r2 = _run_cmd(
                [*prefix, "apt-get", "install", "-y", "-qq", "coturn"],
                timeout=180,
                extra_env={"DEBIAN_FRONTEND": "noninteractive"},
            )
            if r2.returncode != 0:
                raise RuntimeError(f"apt-get install coturn 失败: {(r2.stderr or r2.stdout).strip()[:300]}")
        elif pkg in ("dnf", "yum"):
            # Best-effort epel-release on RHEL derivatives (ignore if already enabled / unavailable)
            _run_cmd([*prefix, pkg, "install", "-y", "-q", "epel-release"], timeout=60)
            r = _run_cmd([*prefix, pkg, "install", "-y", "-q", "coturn"], timeout=180)
            if r.returncode != 0:
                raise RuntimeError(f"{pkg} install coturn 失败: {(r.stderr or r.stdout).strip()[:300]}")
        else:
            raise RuntimeError(f"不支持的包管理器: {pkg or 'unknown'}")
        steps.append({"name": "install", "title": "安装 coturn 软件包", "status": "ok", "detail": f"已通过 {pkg} 安装 coturn"})

    # 2) Write turnserver.conf atomically with daemon-readable restricted permissions (root:<svc_group> 0640 or <svc_user> 0600)
    conf_path, svc_user, svc_group = _resolve_native_coturn_target(pkg)
    conf_text = _render_turnserver_conf(
        external_ip=params.external_ip,
        local_ip=params.local_ip,
        port=params.port,
        min_port=params.min_port,
        max_port=params.max_port,
        username=params.username,
        password=params.password,
        realm=params.realm,
    )
    if svc_group:
        perm_mode = 0o640
        owner_spec = f"root:{svc_group}"
        perm_desc = f"root:{svc_group} 0640"
    elif svc_user:
        perm_mode = 0o600
        owner_spec = f"{svc_user}:{svc_user}"
        perm_desc = f"{svc_user} 0600"
    else:
        perm_mode = 0o600
        owner_spec = "root:root"
        perm_desc = "root:root 0600"

    if env["is_root"]:
        conf_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = conf_path.parent / f".{conf_path.name}.tmp.{secrets.token_hex(6)}"
        try:
            fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            try:
                os.write(fd, conf_text.encode("utf-8"))
            finally:
                os.close(fd)
            if grp is not None and svc_group:
                try:
                    gid = grp.getgrnam(svc_group).gr_gid
                    os.chown(tmp_path, 0, gid)
                    os.chmod(tmp_path, perm_mode)
                except (KeyError, OSError):
                    os.chmod(tmp_path, 0o600)
            elif pwd is not None and svc_user:
                try:
                    pw = pwd.getpwnam(svc_user)
                    os.chown(tmp_path, pw.pw_uid, pw.pw_gid)
                    os.chmod(tmp_path, 0o600)
                except (KeyError, OSError):
                    os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, conf_path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
    else:
        r_mk = _run_cmd([*prefix, "mkdir", "-p", conf_path.parent.as_posix()], timeout=10)
        if r_mk.returncode != 0:
            raise RuntimeError(f"创建目录 {conf_path.parent.as_posix()} 失败: {(r_mk.stderr or '').strip()[:300]}")
        tmp_path = conf_path.parent / f".{conf_path.name}.tmp.{secrets.token_hex(6)}"
        moved = False
        try:
            r_inst = _run_cmd([*prefix, "install", "-m", "600", "/dev/null", tmp_path.as_posix()], timeout=10)
            if r_inst.returncode != 0:
                raise RuntimeError(f"创建临时配置失败: {(r_inst.stderr or '').strip()[:300]}")
            r_write = _run_cmd([*prefix, "tee", tmp_path.as_posix()], timeout=10, input_text=conf_text)
            if r_write.returncode != 0:
                raise RuntimeError(f"写入 {conf_path.as_posix()} 失败: {(r_write.stderr or '').strip()[:300]}")
            r_own = _run_cmd([*prefix, "chown", owner_spec, tmp_path.as_posix()], timeout=10)
            if r_own.returncode != 0:
                raise RuntimeError(f"设置配置文件属主 ({owner_spec}) 失败: {(r_own.stderr or '').strip()[:300]}")
            r_mod = _run_cmd([*prefix, "chmod", f"{perm_mode:o}", tmp_path.as_posix()], timeout=10)
            if r_mod.returncode != 0:
                raise RuntimeError(f"设置配置文件权限失败: {(r_mod.stderr or '').strip()[:300]}")
            r_mv = _run_cmd([*prefix, "mv", "-f", tmp_path.as_posix(), conf_path.as_posix()], timeout=10)
            if r_mv.returncode != 0:
                raise RuntimeError(f"原子替换 {conf_path.as_posix()} 失败: {(r_mv.stderr or '').strip()[:300]}")
            moved = True
        finally:
            if not moved:
                _run_cmd([*prefix, "rm", "-f", tmp_path.as_posix()], timeout=5)

    # Ensure Debian/Ubuntu /etc/default/coturn switch is enabled if present
    default_file = Path("/etc/default/coturn")
    if default_file.is_file():
        try:
            content = default_file.read_text(encoding="utf-8", errors="replace")
            if "TURNSERVER_ENABLED=1" not in content or "#TURNSERVER_ENABLED=1" in content:
                updated = re.sub(r"^#\s*TURNSERVER_ENABLED=1\s*$", "TURNSERVER_ENABLED=1", content, flags=re.MULTILINE)
                if "TURNSERVER_ENABLED=1" not in updated:
                    updated = updated.rstrip("\n") + "\nTURNSERVER_ENABLED=1\n"
                if env["is_root"]:
                    default_file.write_text(updated, encoding="utf-8")
                else:
                    _run_cmd([*prefix, "tee", str(default_file)], timeout=10, input_text=updated)
        except Exception:
            pass

    steps.append({"name": "config", "title": "写入 coturn 配置", "status": "ok", "detail": f"已写入 {conf_path}（{perm_desc}）"})

    # 3) Enable & restart systemd service
    r_en = _run_cmd([*prefix, "systemctl", "enable", "coturn"], timeout=15)
    if r_en.returncode != 0:
        logger.warning("systemctl enable coturn returned %d: %s", r_en.returncode, r_en.stderr)
    r_re = _run_cmd([*prefix, "systemctl", "restart", "coturn"], timeout=25)
    if r_re.returncode != 0:
        raise RuntimeError(f"启动 coturn 服务失败: {(r_re.stderr or r_re.stdout).strip()[:300]}")
    r_act = _run_cmd(["systemctl", "is-active", "coturn"], timeout=5)
    if r_act.returncode != 0 or r_act.stdout.strip() != "active":
        raise RuntimeError(f"coturn 服务未进入 active 状态: {r_act.stdout.strip() or r_act.stderr.strip()}")
    steps.append({"name": "service", "title": "启动 coturn 系统服务", "status": "ok", "detail": "systemd 服务已启动并设为开机自启"})

    # 4) Local firewall
    steps.append(_configure_turn_firewall_linux(params, env["is_root"], env["has_passwordless_sudo"], env["firewall"]))


def _deploy_docker_linux(params: TurnSetupParams, env: dict[str, Any], steps: list[dict[str, Any]]) -> None:
    dprefix = ["sudo", "-n"] if env["docker"].get("via_sudo") else []

    # 1) Write config under server data_dir/coturn/turnserver.conf (0600, avoids password in docker argv!)
    conf_dir = get_data_dir() / "coturn"
    conf_dir.mkdir(parents=True, exist_ok=True)
    conf_path = (conf_dir / "turnserver.conf").resolve()
    prev_conf_bytes: Optional[bytes] = None
    if conf_path.is_file():
        try:
            prev_conf_bytes = conf_path.read_bytes()
        except OSError:
            prev_conf_bytes = None
    conf_text = _render_turnserver_conf(
        external_ip=params.external_ip,
        local_ip=params.local_ip,
        port=params.port,
        min_port=params.min_port,
        max_port=params.max_port,
        username=params.username,
        password=params.password,
        realm=params.realm,
        for_docker=True,
    )
    tmp_path = conf_path.parent / f".{conf_path.name}.tmp.{secrets.token_hex(6)}"
    try:
        fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.write(fd, conf_text.encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp_path, conf_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    try:
        os.chmod(conf_path, 0o600)
    except OSError:
        pass

    # coturn/coturn:latest runs as nobody:nogroup (65534:65534).
    # When running as root, chown the 0600 config to 65534:65534 so only root & container nobody can read it.
    # When running as non-root (docker group), pass --user <uid>:<gid> so container UID matches config owner.
    docker_user_args: list[str] = []
    if env["is_root"]:
        try:
            os.chown(conf_path, 65534, 65534)
        except (AttributeError, OSError):
            docker_user_args = ["--user", "0:0"]
    else:
        uid = getattr(os, "getuid", lambda: 0)()
        gid = getattr(os, "getgid", lambda: 0)()
        if uid > 0:
            docker_user_args = ["--user", f"{uid}:{gid}"]

    steps.append({"name": "config", "title": "生成 coturn 配置文件", "status": "ok", "detail": f"已写入 {conf_path}（0600 只读挂载，避免密码暴露在启动参数中）"})

    # 2) Ensure image exists
    r_img = _run_cmd([*dprefix, "docker", "image", "inspect", _DOCKER_IMAGE], timeout=10)
    if r_img.returncode == 0:
        steps.append({"name": "image", "title": "检查 coturn 镜像", "status": "ok", "detail": f"本地已有镜像 {_DOCKER_IMAGE}"})
    else:
        r_pull = _run_cmd([*dprefix, "docker", "pull", _DOCKER_IMAGE], timeout=180)
        if r_pull.returncode != 0:
            raise RuntimeError(f"拉取镜像 {_DOCKER_IMAGE} 失败: {(r_pull.stderr or r_pull.stdout).strip()[:300]}")
        steps.append({"name": "image", "title": "拉取 coturn 镜像", "status": "ok", "detail": f"已拉取 {_DOCKER_IMAGE}"})

    # 3) Safely replace container with rollback if new container fails to start
    backup_name = f"{_DOCKER_CONTAINER_NAME}-prev"
    has_backup = False
    r_exists = _run_cmd([*dprefix, "docker", "inspect", "-f", "{{.State.Running}}", _DOCKER_CONTAINER_NAME], timeout=10)
    was_running = r_exists.returncode == 0 and r_exists.stdout.strip().lower() == "true"
    if r_exists.returncode == 0:
        _run_cmd([*dprefix, "docker", "rm", "-f", backup_name], timeout=10)
        if was_running:
            _run_cmd([*dprefix, "docker", "stop", _DOCKER_CONTAINER_NAME], timeout=15)
        r_ren = _run_cmd([*dprefix, "docker", "rename", _DOCKER_CONTAINER_NAME, backup_name], timeout=10)
        if r_ren.returncode == 0:
            has_backup = True
        else:
            _run_cmd([*dprefix, "docker", "rm", "-f", _DOCKER_CONTAINER_NAME], timeout=15)

    def _rollback_backup() -> None:
        if prev_conf_bytes is not None:
            try:
                rb_tmp = conf_path.parent / f".{conf_path.name}.rb.{secrets.token_hex(6)}"
                fd_rb = os.open(str(rb_tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
                try:
                    os.write(fd_rb, prev_conf_bytes)
                finally:
                    os.close(fd_rb)
                if env["is_root"]:
                    try:
                        os.chown(rb_tmp, 65534, 65534)
                    except (AttributeError, OSError):
                        pass
                os.replace(rb_tmp, conf_path)
            except OSError:
                pass
        if has_backup:
            _run_cmd([*dprefix, "docker", "rm", "-f", _DOCKER_CONTAINER_NAME], timeout=10)
            _run_cmd([*dprefix, "docker", "rename", backup_name, _DOCKER_CONTAINER_NAME], timeout=10)
            if was_running:
                _run_cmd([*dprefix, "docker", "start", _DOCKER_CONTAINER_NAME], timeout=15)

    r_run = _run_cmd(
        [
            *dprefix,
            "docker",
            "run",
            "-d",
            "--name",
            _DOCKER_CONTAINER_NAME,
            "--restart=always",
            "--network=host",
            *docker_user_args,
            "-v",
            f"{conf_path}:/etc/coturn/turnserver.conf:ro",
            _DOCKER_IMAGE,
            "--log-file=stdout",
            "-c",
            "/etc/coturn/turnserver.conf",
        ],
        timeout=30,
    )
    if r_run.returncode != 0:
        _rollback_backup()
        raise RuntimeError(f"启动 Docker 容器失败: {(r_run.stderr or r_run.stdout).strip()[:300]}")

    time.sleep(0.8)
    r_chk = _run_cmd([*dprefix, "docker", "inspect", "-f", "{{.State.Running}}", _DOCKER_CONTAINER_NAME], timeout=10)
    if r_chk.returncode != 0 or r_chk.stdout.strip().lower() != "true":
        logs = _run_cmd([*dprefix, "docker", "logs", "--tail", "15", _DOCKER_CONTAINER_NAME], timeout=5)
        detail = (logs.stdout or logs.stderr or "").strip()[:300]
        _rollback_backup()
        raise RuntimeError(f"容器 {_DOCKER_CONTAINER_NAME} 未保持运行: {detail}")

    if has_backup:
        _run_cmd([*dprefix, "docker", "rm", "-f", backup_name], timeout=10)

    steps.append({
        "name": "container",
        "title": "启动 Docker coturn 容器",
        "status": "ok",
        "detail": f"容器 {_DOCKER_CONTAINER_NAME}（--network=host）已启动并设为随宿主机自启",
    })

    # 4) Local firewall (if privileged)
    steps.append(_configure_turn_firewall_linux(params, env["is_root"], env["has_passwordless_sudo"], env["firewall"]))


def run_turn_setup(payload: dict[str, Any], request_host: Optional[str] = None) -> dict[str, Any]:
    """Validate, detect environment, deploy TURN (native or docker) if permitted, and self-test."""
    if not _setup_lock.acquire(blocking=False):
        return {
            "ok": False,
            "status": "busy",
            "message": "另一个 TURN 自动配置任务正在执行，请稍后再试",
            "steps": [],
        }
    try:
        env = detect_turn_environment(request_host)
        params = validate_turn_params(payload, env)
        effective_mode = env["recommended_mode"] if params.mode == "auto" else params.mode

        manual_guide = build_manual_guide(
            env,
            public_host=params.public_host,
            external_ip=params.external_ip,
            local_ip=params.local_ip,
            port=params.port,
            min_port=params.min_port,
            max_port=params.max_port,
            username=params.username,
            password=params.password,
            realm=params.realm,
        )

        if effective_mode == "manual":
            return {
                "ok": False,
                "status": "permission_required",
                "mode": "manual",
                "message": "当前服务端无原生服务或 Docker 执行权限，无法自动部署，请按下方生成的命令手动配置",
                "env": env,
                "steps": [],
                "manual_guide": manual_guide,
                "generated_ice_servers": [
                    {"urls": f"stun:{params.public_host}:{params.port}"},
                    {"urls": f"turn:{params.public_host}:{params.port}", "username": params.username, "credential": params.password},
                ],
            }

        if effective_mode == "native" and not env["native"]["available"]:
            return {
                "ok": False,
                "status": "permission_required" if env["native"]["supported"] else "unsupported",
                "mode": "native",
                "message": env["native"]["reason"],
                "env": env,
                "steps": [],
                "manual_guide": manual_guide,
            }
        if effective_mode == "docker" and not env["docker"]["available"]:
            return {
                "ok": False,
                "status": "permission_required" if env["docker"]["installed"] else "unsupported",
                "mode": "docker",
                "message": env["docker"]["reason"],
                "env": env,
                "steps": [],
                "manual_guide": manual_guide,
            }

        steps: list[dict[str, Any]] = []
        try:
            if effective_mode == "native":
                _deploy_native_linux(params, env, steps)
            else:
                _deploy_docker_linux(params, env, steps)
        except Exception as exc:
            logger.warning("TURN auto setup (%s) failed: %s", effective_mode, exc)
            steps.append({"name": "deploy", "title": "执行部署步骤", "status": "error", "detail": str(exc)})
            return {
                "ok": False,
                "status": "error",
                "mode": effective_mode,
                "message": f"自动部署失败：{exc}",
                "env": env,
                "steps": steps,
                "manual_guide": manual_guide,
            }

        # Self-test locally with brief retry as coturn opens UDP sockets
        local_turn_res: dict[str, Any] = {"ok": False, "error": "未测试"}
        for attempt in range(4):
            local_turn_res = test_turn_udp(
                "127.0.0.1",
                params.port,
                params.username,
                params.password,
                timeout=2.5,
                expected_external_ip=params.external_ip,
                min_port=params.min_port,
                max_port=params.max_port,
            )
            if local_turn_res.get("ok"):
                break
            if attempt < 3:
                time.sleep(0.6)

        local_stun_res = test_stun_udp("127.0.0.1", params.port, timeout=1.5)
        public_turn_res = test_turn_udp(
            params.public_host,
            params.port,
            params.username,
            params.password,
            timeout=2.0,
            expected_external_ip=params.external_ip,
            min_port=params.min_port,
            max_port=params.max_port,
        )

        if not local_turn_res.get("ok"):
            steps.append({
                "name": "self_test",
                "title": "本机 STUN/TURN 协议自测",
                "status": "error",
                "detail": local_turn_res.get("error", "TURN Allocate 失败"),
            })
            return {
                "ok": False,
                "status": "test_failed",
                "mode": effective_mode,
                "message": f"TURN 已启动但协议自测未通过：{local_turn_res.get('error', '')}",
                "env": env,
                "steps": steps,
                "test_result": {
                    "local_stun": local_stun_res,
                    "local_turn": local_turn_res,
                    "public_turn": public_turn_res,
                },
                "manual_guide": manual_guide,
            }

        relay_addr = local_turn_res.get("relayed_address", "")
        local_warnings = local_turn_res.get("warnings") or []
        test_detail = f"本机 TURN Allocate 鉴权通过（中继地址 {relay_addr}，RTT {local_turn_res.get('rtt_ms', 0)}ms）"
        if local_warnings:
            test_detail += "；警告：" + "；".join(local_warnings)
        if public_turn_res.get("ok"):
            test_detail += f"；公网地址 {params.public_host}:{params.port} 直测已通"
        else:
            test_detail += (
                f"；从本机探测公网地址 {params.public_host}:{params.port} 未回包"
                f"（常见于云主机不支持本机回环或安全组尚未放行 UDP {params.port} 与 {params.min_port}-{params.max_port}，请确认云安全组后用外网浏览器验证）"
            )
        steps.append({
            "name": "self_test",
            "title": "STUN/TURN 协议自测",
            "status": "ok" if (public_turn_res.get("ok") and not local_warnings) else "warn",
            "detail": test_detail,
        })

        ice_servers = [
            {"urls": f"stun:{params.public_host}:{params.port}"},
            {
                "urls": f"turn:{params.public_host}:{params.port}",
                "username": params.username,
                "credential": params.password,
            },
        ]

        return {
            "ok": True,
            "status": "configured",
            "mode": effective_mode,
            "apply_to_config": params.apply_to_config,
            "message": (
                "TURN 自动部署并自测通过，已就绪"
                if public_turn_res.get("ok")
                else f"TURN 已自动部署且本机鉴权通过，请确认云服务器安全组已放行 UDP {params.port} 与 UDP {params.min_port}-{params.max_port}"
            ),
            "env": detect_turn_environment(request_host, ice_servers),
            "steps": steps,
            "test_result": {
                "local_stun": local_stun_res,
                "local_turn": local_turn_res,
                "public_turn": public_turn_res,
            },
            "ice_servers": ice_servers,
            "manual_guide": manual_guide,
        }
    except ValueError as exc:
        return {"ok": False, "status": "invalid_params", "message": str(exc), "steps": []}
    finally:
        _setup_lock.release()

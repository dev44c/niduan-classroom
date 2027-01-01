"""网络唤醒(Wake-on-LAN)。

客户端在 WS 连接时上报网卡 ``[{mac, ip, mask}]``(见 ``client/config.py::get_wol_targets``),
服务端存入 ``devices.wol_targets``。老师在仪表盘点「开机」时,服务端向目标设备发送
魔术包(6×0xFF + 16×MAC,UDP 端口 9 / 7):

- ``255.255.255.255`` 从**每个本机私网 IPv4** 各发一次(多网卡教师机必须逐网卡发,
  否则 Windows 只走默认路由网卡);
- 设备子网定向广播 ``ip | ~mask``(跨网段且路由器放行定向广播时可用)。

分批发送(默认每批 10 台、间隔 2 秒),避免机房几十台同时上电浪涌跳闸。
同一时刻只跑一个唤醒任务,重复点击时把新目标并入正在跑的队列。
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import socket
import time
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

WOL_PORTS = (9, 7)
MAX_TARGETS_PER_DEVICE = 4
MAX_WOL_PARAM_LEN = 1024

_MAC_RE = re.compile(r"^[0-9A-Fa-f]{12}$")


def normalize_mac(value: str) -> Optional[bytes]:
    """解析 MAC(``:`` / ``-`` / ``.`` / 无分隔),非法、全 0、全 F、组播地址返回 None。"""
    s = re.sub(r"[:\-.\s]", "", str(value or ""))
    if not _MAC_RE.match(s):
        return None
    raw = bytes.fromhex(s)
    if raw == b"\x00" * 6 or raw == b"\xff" * 6:
        return None
    if raw[0] & 0x01:  # 组播位
        return None
    return raw


def format_mac(raw: bytes) -> str:
    return ":".join(f"{b:02X}" for b in raw)


def build_magic_packet(mac: bytes) -> bytes:
    if len(mac) != 6:
        raise ValueError("mac must be 6 bytes")
    return b"\xff" * 6 + mac * 16


def _valid_ipv4(value: str) -> str:
    try:
        ip = ipaddress.IPv4Address(str(value or "").strip())
    except (ipaddress.AddressValueError, ValueError):
        return ""
    return str(ip)


def _valid_mask(value: str) -> str:
    v = _valid_ipv4(value)
    if not v:
        return ""
    try:
        ipaddress.IPv4Network(f"0.0.0.0/{v}")
    except ValueError:
        return ""
    return v


def sanitize_wol_targets(raw: str) -> str:
    """校验客户端上报的 ``wol`` query 参数,返回规范化 JSON;非法/空返回 ``""``。"""
    text = str(raw or "").strip()
    if not text or len(text) > MAX_WOL_PARAM_LEN:
        return ""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return ""
    if not isinstance(data, list):
        return ""
    out: list[dict] = []
    seen: set[bytes] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        mac = normalize_mac(item.get("mac", ""))
        if mac is None or mac in seen:
            continue
        seen.add(mac)
        out.append({
            "mac": format_mac(mac),
            "ip": _valid_ipv4(item.get("ip", "")),
            "mask": _valid_mask(item.get("mask", "")),
        })
        if len(out) >= MAX_TARGETS_PER_DEVICE:
            break
    return json.dumps(out, separators=(",", ":")) if out else ""


def parse_wol_targets(stored: str) -> list[dict]:
    """解析 ``devices.wol_targets``,只保留 MAC 合法的条目。"""
    try:
        data = json.loads(stored or "[]")
    except (ValueError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    out = []
    for item in data:
        if isinstance(item, dict) and normalize_mac(item.get("mac", "")) is not None:
            out.append(item)
    return out


def broadcast_addrs(target: dict) -> list[str]:
    """该网卡应发往的广播地址:全局广播 + 子网定向广播(若可算)。"""
    addrs = ["255.255.255.255"]
    ip = _valid_ipv4(target.get("ip", ""))
    mask = _valid_mask(target.get("mask", ""))
    if ip and mask:
        try:
            net = ipaddress.IPv4Network(f"{ip}/{mask}", strict=False)
            if net.prefixlen < 31:
                bc = str(net.broadcast_address)
                if bc not in addrs:
                    addrs.append(bc)
        except ValueError:
            pass
    return addrs


def local_source_ips() -> list[str]:
    """本机私网 IPv4(每张网卡各发一次广播);取不到时返回 ``[""]`` 走默认网卡。"""
    try:
        from .discovery_responder import detect_local_ips, is_private_ipv4
        ips = [ip for ip in detect_local_ips() if is_private_ipv4(ip)]
    except Exception:
        ips = []
    return ips or [""]


def send_wake(devices: Iterable[list[dict]], *, repeat: int = 3, interval: float = 0.1,
              source_ips: Optional[list[str]] = None) -> int:
    """同步发送魔术包(在线程中调用)。``devices`` 为每台设备的 wol_targets 列表。

    返回成功发送的 UDP 数据报数量。
    """
    plan: list[tuple[bytes, list[str]]] = []
    for targets in devices:
        for t in targets:
            mac = normalize_mac(t.get("mac", ""))
            if mac is not None:
                plan.append((build_magic_packet(mac), broadcast_addrs(t)))
    if not plan:
        return 0
    sources = source_ips if source_ips is not None else local_source_ips()
    socks: list[socket.socket] = []
    sent = 0
    try:
        for src in sources:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                if src:
                    s.bind((src, 0))
            except OSError as exc:
                logger.debug("WOL socket bind %s failed: %s", src, exc)
                s.close()
                continue
            socks.append(s)
        for rnd in range(max(1, repeat)):
            for packet, addrs in plan:
                for s in socks:
                    for addr in addrs:
                        for port in WOL_PORTS:
                            try:
                                s.sendto(packet, (addr, port))
                                sent += 1
                            except OSError as exc:
                                logger.debug("WOL sendto %s:%s failed: %s", addr, port, exc)
            if rnd + 1 < repeat and interval > 0:
                time.sleep(interval)
    finally:
        for s in socks:
            try:
                s.close()
            except OSError:
                pass
    return sent


class WakeScheduler:
    """单任务分批唤醒:重复调用把新目标并入队列,不并发多跑。"""

    def __init__(self) -> None:
        self._queue: dict[str, list[dict]] = {}
        self._task: Optional[asyncio.Task] = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def submit(self, targets: dict[str, list[dict]], *, batch_size: int, batch_interval: float) -> int:
        for did, t in targets.items():
            self._queue[did] = t
        if not self.running:
            self._task = asyncio.create_task(
                self._run(max(1, int(batch_size)), max(0.0, float(batch_interval))),
                name="wol.wake",
            )
        return len(self._queue)

    async def _run(self, batch_size: int, batch_interval: float) -> None:
        first = True
        while self._queue:
            if not first and batch_interval > 0:
                await asyncio.sleep(batch_interval)
            first = False
            ids = list(self._queue.keys())[:batch_size]
            batch = [self._queue.pop(did) for did in ids]
            try:
                sent = await asyncio.to_thread(send_wake, batch)
                logger.info("WOL batch sent: devices=%d datagrams=%d", len(batch), sent)
            except Exception:
                logger.warning("WOL batch failed", exc_info=True)


def estimate_seconds(count: int, batch_size: int, batch_interval: float) -> int:
    if count <= 0:
        return 0
    batches = (count + max(1, batch_size) - 1) // max(1, batch_size)
    return int(round((batches - 1) * max(0.0, batch_interval)))


wake_scheduler = WakeScheduler()

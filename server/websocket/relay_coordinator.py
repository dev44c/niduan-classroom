"""P2P 中继就绪协调器。

文件分发的 relay 编排是两阶段的：先让 relay 客户端从服务器下载文件并启动对外服务，
relay 上报 ``p2p_relay/relay_ready`` 事件后，服务端再把下游设备指向 relay。

本模块提供一个进程内的 future 等待表，供 dispatch 的 Phase B 后台任务等待某个
relay 的就绪事件；WS 事件处理器收到 ``relay_ready`` 时调用 ``resolve`` 唤醒。
所有操作都在服务端的单一 asyncio 事件循环中进行。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Dict, Optional, Tuple

logger = logging.getLogger("server.websocket.relay_coordinator")

# (file_id, device_id) -> Future[dict]
_waiters: Dict[Tuple[str, str], "asyncio.Future"] = {}


def register(file_id: str, device_id: str) -> "asyncio.Future":
    """登记一个等待 relay 就绪的 future。重复登记会替换旧的。"""
    key = (str(file_id), str(device_id))
    loop = asyncio.get_running_loop()
    fut: "asyncio.Future" = loop.create_future()
    old = _waiters.get(key)
    if old is not None and not old.done():
        old.cancel()
    _waiters[key] = fut
    return fut


def resolve(file_id: str, device_id: str, result: dict) -> None:
    """relay 上报就绪/失败时唤醒等待者。"""
    key = (str(file_id), str(device_id))
    fut = _waiters.pop(key, None)
    if fut is not None and not fut.done():
        try:
            fut.set_result(result or {})
        except Exception:
            logger.debug("relay resolve set_result failed: %s", key)


def discard(file_id: str, device_id: str) -> None:
    key = (str(file_id), str(device_id))
    fut = _waiters.pop(key, None)
    if fut is not None and not fut.done():
        fut.cancel()


async def wait_for(file_id: str, device_id: str, fut: "asyncio.Future", timeout: float) -> Optional[dict]:
    """等待单个 relay 就绪，超时或失败返回 None / 结果 dict。"""
    try:
        return await asyncio.wait_for(fut, timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        discard(file_id, device_id)
        return None
    except Exception:
        discard(file_id, device_id)
        return None

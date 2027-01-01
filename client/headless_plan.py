"""无头(headless)运行时的模块计划：单一事实来源。

无人登录时 watchdog 用 `main_new.py --headless` 拉起本客户端，只跑"看屏 + 遠控"所需的
核心模块（见 CORE_KEYS）。init_server_connection 据此 gate 非核心模块的创建/注册/启动。
本模块刻意不 import 任何重依赖，便于单测廉价导入。
"""
from __future__ import annotations

# 两种模式都跑：连接命脉 + 看屏 + 远控 + 日志上报
CORE_KEYS = (
    "connector",
    "discovery",
    "screenwatch",
    "remotedesktop_webrtc",
    "remotedesktop_vnc",
    "clientlogs",
)

# 仅完整(用户态)模式跑；headless 一律跳过
FULL_ONLY_KEYS = (
    "netguard",
    "announce",
    "message",
    "classroom",
    "filetransfer",
    "p2p_relay",
    "filemanager",
    "screenbroadcast",
    "screenbroadcast_webrtc",
    "screenbroadcast_publish",
    "system_tray",
    "sysctl",
    "bulletin",
    "foreground",
)


def headless_module_plan(headless: bool) -> set[str]:
    """返回该模式下要构建的模块键集合。headless=True → 仅核心集。"""
    if headless:
        return set(CORE_KEYS)
    return set(CORE_KEYS) | set(FULL_ONLY_KEYS)

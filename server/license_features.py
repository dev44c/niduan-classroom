"""Community Edition feature catalog and module/action routing map.

Pure standard library module shared by server utilities.
"""
from __future__ import annotations

FEATURE_CATALOG: list[tuple[str, str]] = [
    ("netguard", "网络管控（DNS / 黑白名单 / 关键词）"),
    ("classroom.lock", "课堂锁屏 / 输入锁"),
    ("classroom.process", "进程保护与应用策略"),
    ("classroom.checkin", "课堂签到"),
    ("screenbroadcast", "屏幕广播"),
    ("screenwatch", "屏幕监看"),
    ("remotedesktop", "远程桌面控制"),
    ("filemanager", "文件管控（锁定 / 拦截）"),
    ("filetransfer", "文件分发与作业收取"),
    ("announce", "公告推送"),
    ("message", "临时消息"),
    ("rollcall", "点名 / 互动"),
    ("sysctl", "系统控制（电源 / 音量锁 / 打开网页）"),
    ("whiteboard", "教学白板"),
]

FEATURE_KEYS: list[str] = [k for k, _ in FEATURE_CATALOG]
FEATURE_LABEL: dict[str, str] = dict(FEATURE_CATALOG)

MODULE_TO_FEATURE: dict[str, str] = {
    "netguard": "netguard",
    "screenbroadcast": "screenbroadcast",
    "screenbroadcast_webrtc": "screenbroadcast",
    "screenbroadcast_publish": "screenbroadcast",
    "screenwatch": "screenwatch",
    "remotedesktop": "remotedesktop",
    "remotedesktop_vnc": "remotedesktop",
    "remotedesktop_webrtc": "remotedesktop",
    "filemanager": "filemanager",
    "filetransfer": "filetransfer",
    "p2p_relay": "filetransfer",
    "announce": "announce",
    "message": "message",
    "rollcall": "rollcall",
    "sysctl": "sysctl",
}

ACTION_TO_FEATURE: dict[tuple[str, str], str] = {
    ("classroom", "lock"): "classroom.lock",
    ("classroom", "unlock"): "classroom.lock",
    ("classroom", "lock_screen"): "classroom.lock",
    ("classroom", "unlock_screen"): "classroom.lock",
    ("classroom", "lock_input"): "classroom.lock",
    ("classroom", "unlock_input"): "classroom.lock",
    ("classroom", "lock_desktop"): "classroom.lock",
    ("classroom", "unlock_desktop"): "classroom.lock",
    ("classroom", "block_hotkeys"): "classroom.lock",
    ("classroom", "unblock_hotkeys"): "classroom.lock",
    ("classroom", "apply_app_policy"): "classroom.process",
    ("classroom", "push"): "classroom.process",
    ("classroom", "enforcement_report"): "classroom.process",
    ("classroom", "process_protection"): "classroom.process",
    ("classroom", "set_guardian_mode"): "classroom.process",
    ("classroom", "list_processes"): "classroom.process",
    ("classroom", "kill_process"): "classroom.process",
    ("classroom", "control_window"): "classroom.process",
    ("classroom", "protect_processes"): "classroom.process",
    ("classroom", "unprotect_processes"): "classroom.process",
    ("classroom", "checkin"): "classroom.checkin",
    ("classroom", "show_checkin"): "classroom.checkin",
    ("classroom", "class_checkin_start"): "classroom.checkin",
    ("classroom", "class_session_update"): "classroom.checkin",
    ("classroom", "class_checkin_force_cancel"): "classroom.checkin",
    ("classroom", "class_checkout_start"): "classroom.checkin",
    ("classroom", "class_checkout_close"): "classroom.checkin",
    ("classroom", "class_checkout_assigned"): "classroom.checkin",
    ("classroom", "checkout_request"): "classroom.checkin",
    ("classroom", "class_checkin_assigned"): "classroom.checkin",
    ("classroom", "class_session_close"): "classroom.checkin",
    ("classroom", "class_checkin_unbound"): "classroom.checkin",
    ("classroom", "number_bomb_start"): "classroom.checkin",
    ("classroom", "number_bomb_state"): "classroom.checkin",
    ("classroom", "number_bomb_pick"): "classroom.checkin",
    ("classroom", "number_bomb_end"): "classroom.checkin",
    ("classroom", "rollcall_start"): "rollcall",
    ("classroom", "byod_rollcall_start"): "rollcall",
    ("classroom", "byod_rollcall_close"): "rollcall",
    ("classroom", "quick_answer_start"): "rollcall",
    ("classroom", "poll_start"): "rollcall",
    ("classroom", "poll_results_show"): "rollcall",
    ("classroom", "random_pick_start"): "rollcall",
    ("classroom", "random_pick_reveal"): "rollcall",
    ("classroom", "quiz_start"): "rollcall",
    ("classroom", "quiz_results_show"): "rollcall",
    ("classroom", "interaction_close"): "rollcall",
}

ALWAYS_ALLOWED_MODULES: set[str] = {
    "heartbeat",
    "system",
    "base",
    "clientlogs",
}

ALWAYS_ALLOWED_ACTIONS: set[tuple[str, str]] = {
    ("screenwatch", "stop_stream"),
    ("remotedesktop_vnc", "stop_session"),
    ("remotedesktop_webrtc", "stop_session"),
    ("remotedesktop_webrtc", "stop_input_only"),
}


def resolve_feature(module: str, action: str | None = None) -> str | None:
    """Resolve the Community Edition feature key for a (module, action) pair.

    Returns ``None`` ONLY for explicitly allowlisted infrastructure modules/actions.
    Unknown or commercial modules/actions fail closed by returning an unmapped sentinel key.
    """
    mod = str(module or "").strip()
    if not mod:
        return "__unmapped__:empty"
    if mod in ALWAYS_ALLOWED_MODULES:
        return None
    if action is not None:
        if (mod, action) in ALWAYS_ALLOWED_ACTIONS:
            return None
        key = ACTION_TO_FEATURE.get((mod, action))
        if key:
            return key
    mapped = MODULE_TO_FEATURE.get(mod)
    if mapped:
        return mapped
    return f"__unmapped__:{mod}.{action}" if action else f"__unmapped__:{mod}"

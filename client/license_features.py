"""Community Edition client-side feature mapping."""
from __future__ import annotations

FEATURE_KEYS: list[str] = [
    "netguard",
    "classroom.lock",
    "classroom.process",
    "classroom.checkin",
    "screenbroadcast",
    "screenwatch",
    "remotedesktop",
    "filemanager",
    "filetransfer",
    "announce",
    "message",
    "rollcall",
    "sysctl",
    "whiteboard",
]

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

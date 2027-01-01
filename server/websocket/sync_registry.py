"""
持久化状态同步注册表 (Persistent Sync Registry)

提供声明式的同步 provider 注册机制，替代 auto_sync_on_connect 中的硬编码同步块。
新功能只需用 @register_sync_provider 装饰器注册即可获得连接时自动同步能力。

用法示例::

    @register_sync_provider(name="my_feature", priority=50,
                            dedup_keys={("my_module", "my_action")})
    async def sync_my_feature(device_id: str, replayed_commands: set) -> SyncProviderResult | None:
        data = load_state_from_db(device_id)
        if not data:
            return None
        return SyncProviderResult(
            messages=[{"type": "sync", "module": "my_module", "action": "push", "data": data}],
            label="my_feature",
        )
"""
import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Callable, Awaitable, Optional

from .hub import device_hub

_logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 核心数据结构
# ---------------------------------------------------------------------------

@dataclass
class SyncProviderResult:
    """Provider 返回的同步结果"""
    messages: list[dict]        # 要发送给客户端的消息列表
    label: str                  # 日志标签，如 "netguard"


@dataclass
class _SyncProviderEntry:
    """注册表中的一条记录"""
    name: str
    priority: int
    dedup_keys: set                 # {(module, action), ...}
    fn: Callable[..., Awaitable[Optional[SyncProviderResult]]]


# ---------------------------------------------------------------------------
# 全局注册表
# ---------------------------------------------------------------------------

_providers: list[_SyncProviderEntry] = []


def register_sync_provider(
    name: str,
    priority: int = 100,
    dedup_keys: set | None = None,
):
    """装饰器：注册一个同步 provider 函数。"""
    if dedup_keys is None:
        dedup_keys = set()

    def decorator(fn):
        _providers.append(_SyncProviderEntry(
            name=name,
            priority=priority,
            dedup_keys=dedup_keys,
            fn=fn,
        ))
        # 保持按 priority 排序
        _providers.sort(key=lambda e: e.priority)
        return fn
    return decorator


def _load_disabled_set() -> set[str]:
    """从数据库加载已禁用的 provider 名称集合。"""
    try:
        from ..db.crud import get_app_policy_setting
        raw = get_app_policy_setting("sync_providers_disabled")
        if raw:
            return set(json.loads(raw))
    except Exception:
        pass
    return set()


def _save_disabled_set(disabled: set[str]) -> None:
    """持久化已禁用的 provider 名称集合到数据库。"""
    from ..db.crud import set_app_policy_setting
    set_app_policy_setting("sync_providers_disabled", json.dumps(sorted(disabled)))


def get_registered_providers() -> list[dict]:
    """返回已注册 provider 的元数据列表（供 API 查询），含 enabled 状态。"""
    disabled = _load_disabled_set()
    return [
        {
            "name": p.name,
            "priority": p.priority,
            "dedup_keys": [list(k) for k in p.dedup_keys],
            "enabled": p.name not in disabled,
        }
        for p in _providers
    ]


def set_provider_enabled(name: str, enabled: bool) -> bool:
    """启用或禁用某个 provider。返回 True 表示操作成功。"""
    if not any(p.name == name for p in _providers):
        return False
    disabled = _load_disabled_set()
    if enabled:
        disabled.discard(name)
    else:
        disabled.add(name)
    _save_disabled_set(disabled)
    return True


# ---------------------------------------------------------------------------
# 主循环
# ---------------------------------------------------------------------------

async def run_all_sync_providers(
    device_id: str,
    conn,
    replayed_commands: set,
) -> dict:
    """按 priority 顺序调用所有已注册的 sync provider。"""
    if conn is None:
        conn = device_hub.get_connection(device_id)
    if not conn:
        return {"synced": [], "errors": ["device not connected"]}

    synced: list[str] = []
    errors: list[str] = []
    disabled = _load_disabled_set()

    def _conn_replaced() -> bool:
        current = device_hub.get_connection(device_id)
        return not current or current is not conn

    for entry in _providers:
        # 连接替换检查
        if _conn_replaced():
            return {"synced": synced, "errors": errors + ["connection replaced"]}

        # 管理员已禁用的 provider 跳过
        if entry.name in disabled:
            continue

        # 授权未覆盖的 provider 跳过
        from ..license_guard import is_provider_allowed
        if not is_provider_allowed(entry.name):
            _logger.info("auto_sync skip %s (feature not licensed)", entry.name)
            continue

        # 去重：如果 provider 声明的 dedup_keys 全部已被 replay，跳过
        if entry.dedup_keys and entry.dedup_keys.issubset(replayed_commands):
            _logger.debug("auto_sync skip %s (deduped by replay)", entry.name)
            continue

        try:
            result = await entry.fn(device_id, replayed_commands)
            if result is None:
                continue
            for msg in result.messages:
                await device_hub.send_to_device(conn.device_id, msg)
                # 每发送一条就刷新一次心跳：防止在长 provider 序列运行期间
                # heartbeat_checker 把本连接误判为超时
                device_hub.update_heartbeat(device_id)
            synced.append(result.label)
            _logger.debug("auto_sync %s to %s", result.label, device_id)
        except Exception as e:
            errors.append(f"{entry.name}: {e}")
            _logger.warning("auto_sync %s failed for %s: %s", entry.name, device_id, e)

    if synced:
        _logger.info("auto_sync completed for %s: synced=%s", device_id, synced)
    return {"synced": synced, "errors": errors}


async def run_sync_providers_by_names(
    device_id: str,
    conn,
    names: list[str],
) -> dict:
    """按指定 provider 名称列表执行同步（供客户端 event: sync/pull 主动拉取复用）。"""
    wanted = {str(n or "").strip() for n in (names or []) if str(n or "").strip()}
    if not wanted:
        return {"synced": [], "errors": []}
    if conn is None:
        conn = device_hub.get_connection(device_id)
    if not conn:
        return {"synced": [], "errors": ["device not connected"]}

    synced: list[str] = []
    errors: list[str] = []
    disabled = _load_disabled_set()

    def _conn_replaced() -> bool:
        current = device_hub.get_connection(device_id)
        return not current or current is not conn

    for entry in _providers:
        if entry.name not in wanted:
            continue
        if _conn_replaced():
            return {"synced": synced, "errors": errors + ["connection replaced"]}
        if entry.name in disabled:
            continue
        from ..license_guard import is_provider_allowed
        if not is_provider_allowed(entry.name):
            continue
        try:
            result = await entry.fn(device_id, set())
            if result is None:
                continue
            for msg in result.messages:
                await device_hub.send_to_device(conn.device_id, msg)
                device_hub.update_heartbeat(device_id)
            synced.append(result.label)
        except Exception as e:
            errors.append(f"{entry.name}: {e}")
            _logger.warning("pull_sync %s failed for %s: %s", entry.name, device_id, e)

    return {"synced": synced, "errors": errors}


# ---------------------------------------------------------------------------
# 内置 Provider 注册（社区版 16 个核心 Provider）
# ---------------------------------------------------------------------------


# --- 1. NetGuard 规则全量同步 (priority=10, 始终执行) ---

@register_sync_provider(name="netguard", priority=10)
async def _sync_netguard(device_id: str, replayed_commands: set):
    from ..routers.netguard import build_device_config
    try:
        config = build_device_config(device_id)
    except Exception:
        return None
    if not config:
        return None
    return SyncProviderResult(
        messages=[{
            "type": "sync",
            "module": "netguard",
            "action": "push_rules",
            "data": config,
        }],
        label="netguard",
    )


# --- 2. App Policy 推送 + 立即执行 (priority=20) ---

@register_sync_provider(
    name="classroom.app_policy",
    priority=20,
    # 注意：不设 dedup_keys。sync push 始终要发（含空策略/停用态，防止离线期间清空或停用后客户端滞留旧快照）。
)
async def _sync_app_policy(device_id: str, replayed_commands: set):
    from ..db.crud import get_app_policy_setting
    from ..routers.classroom import build_app_policy_config

    # 三层合并（global→group→device）；无条件下发，保证空规则/仅关键词/已停用态都能覆盖客户端旧快照。
    policy = build_app_policy_config(device_id)
    if not policy:
        return None

    bl_on = bool(policy.get("blacklist_enabled", True))
    wl_on = bool(policy.get("whitelist_enabled", False))
    guardian_enabled = bool(bl_on or wl_on)
    try:
        guardian_interval = int(get_app_policy_setting("guardian_interval_sec") or "5")
    except Exception:
        guardian_interval = 5

    sync_data: dict = {
        "app_policy": policy,
        "guardian_enabled": guardian_enabled,
        "guardian_interval_sec": guardian_interval,
    }

    messages: list[dict] = [{
        "type": "sync",
        "module": "classroom",
        "action": "push",
        "data": sync_data,
    }]

    # 仅在策略已启用且存在规则时附带一次 apply_app_policy（兼容旧客户端即时生效），
    # 停用或空规则时只走 sync/push 停止守护，绝不误杀进程。
    has_rules = bool(policy.get("items") or policy.get("keywords"))
    if guardian_enabled and has_rules and ("classroom", "apply_app_policy") not in replayed_commands:
        apply_data: dict = {
            "policy": policy,
            "dry_run": False,
            "guardian_enabled": True,
            "guardian_interval_sec": guardian_interval,
        }
        messages.append({
            "type": "command",
            "module": "classroom",
            "action": "apply_app_policy",
            "data": apply_data,
        })

    return SyncProviderResult(messages=messages, label="classroom.app_policy")


# --- 3. 锁屏状态同步 (priority=30) ---

@register_sync_provider(
    name="classroom.lock_screen",
    priority=30,
    dedup_keys={("classroom", "lock_screen")},
)
async def _sync_lock_screen(device_id: str, replayed_commands: set):
    from ..db.crud import get_device_lock_state, get_device_lock_options
    lock_state = get_device_lock_state(device_id)
    if lock_state != "locked":
        return None
    lock_opts = get_device_lock_options(device_id)
    return SyncProviderResult(
        messages=[{
            "type": "command",
            "module": "classroom",
            "action": "lock_screen",
            "data": lock_opts if lock_opts else {},
        }],
        label="classroom.lock_screen",
    )


# --- 4. 文件锁列表推送 (priority=40) ---

@register_sync_provider(name="filemanager.locks", priority=40)
async def _sync_file_locks(device_id: str, replayed_commands: set):
    from ..db import crud
    try:
        rows = crud.get_device_file_locks(device_id)
        cfg = crud.get_effective_intercept_config(device_id)
    except Exception as e:
        if "no such table" in str(e).lower():
            return None
        raise
    # 无论当前规则/锁列表是否为空，重连时都下发权威快照：
    # 避免设备离线期间全部解锁/清空规则或被停用后，客户端永久保留本地旧 sqlite 锁定。
    lock_items = [
        {"path": r["path"], "reason": r.get("reason", ""),
         "level": r.get("level", "readonly")}
        for r in (rows or [])
    ]
    messages = [
        {
            "type": "command",
            "module": "filemanager",
            "action": "sync_locks",
            "data": {"locks": lock_items},
        },
        {
            "type": "command",
            "module": "filemanager",
            "action": "sync_intercept_rules",
            "data": cfg if isinstance(cfg, dict) else {"enabled": False, "rules": [], "exceptions": []},
        },
    ]
    return SyncProviderResult(messages=messages, label="filemanager.locks")


# --- 4b. 文件提交窗口自动还原 (priority=45) ---

@register_sync_provider(
    name="filemanager.submission",
    priority=45,
    dedup_keys={("filemanager", "open_submission_popup")},
)
async def _sync_submission_popup(device_id: str, replayed_commands: set):
    """客户端意外重启 / 重连后，自动还原仍未提交的提交窗口。

    对每个活跃且未过期、目标包含本设备的提交会话：若本设备尚无提交记录，
    则重新下发 open_submission_popup（带生效单文件上限）。已提交的不再重弹。
    客户端 show_submission_dialog 对同一会话是幂等的，瞬时重连不会清空已选文件。
    """
    from datetime import datetime, timezone
    from ..db.crud import list_active_submission_sessions, has_submission_for_device
    from ..config import get_config

    try:
        sessions = list_active_submission_sessions(limit=200)
    except Exception as e:
        if "no such table" in str(e).lower():
            return None
        raise
    if not sessions:
        return None

    now = datetime.now(timezone.utc)
    ft = getattr(get_config(), "file_transfer", None)
    try:
        global_max = int(getattr(ft, "max_submission_file_bytes", 0) or 0)
    except (TypeError, ValueError):
        global_max = 0

    messages = []
    for s in sessions:
        try:
            target_ids = json.loads(s.get("target_device_ids_json", "[]") or "[]")
        except Exception:
            target_ids = []
        if device_id not in (target_ids or []):
            continue

        # 过期会话不再还原
        expires_at = str(s.get("expires_at", "") or "")
        if expires_at:
            try:
                exp = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                if now >= exp:
                    continue
            except Exception:
                pass

        # 已提交的不再重弹
        if has_submission_for_device(s.get("session_id", ""), device_id):
            continue

        try:
            session_max = int(s.get("max_file_bytes", 0) or 0)
        except (TypeError, ValueError):
            session_max = 0
        effective_max = session_max if session_max > 0 else global_max

        try:
            allowed_exts = json.loads(s.get("allowed_extensions_json", "[]") or "[]")
        except Exception:
            allowed_exts = []

        messages.append({
            "type": "command",
            "module": "filemanager",
            "action": "open_submission_popup",
            "data": {
                "session_id": s.get("session_id", ""),
                "title": s.get("title", ""),
                "allowed_extensions": allowed_exts,
                "max_files": int(s.get("max_files", 10) or 10),
                "expires_at": expires_at,
                "max_file_bytes": effective_max,
            },
        })

    if not messages:
        return None
    return SyncProviderResult(messages=messages, label="filemanager.submission")


# --- 5. (旧版考试模式 sync provider 已移除，新版网络管控会在后续阶段重新注册) ---


# --- 6. 课堂签到 (priority=60) ---

@register_sync_provider(
    name="classroom.checkin",
    priority=60,
    # Always reconcile against the database, even after an old queued start.
)
async def _sync_class_checkin(device_id: str, replayed_commands: set):
    # 多老师/多机房可并行开课 → 可能有多节活跃课堂；找出包含本设备的那一节。
    from ..db import list_active_class_sessions
    sessions = list_active_class_sessions()
    if not sessions:
        return None
    target_session = None
    for s in sessions:
        try:
            target_ids = json.loads(s.get("target_device_ids_json", "[]"))
        except Exception:
            target_ids = []
        if device_id in target_ids:
            target_session = s
            break
    if not target_session:
        return None
    # The single identity projection owns student + generation together.
    # Never overwrite it with an earlier detail snapshot during reassignment.
    from ..db.crud import get_device_classroom_identity, get_device_checkout_state
    from ..classroom.checkin_auth import build_checkin_command_data, build_checkout_command_data
    identity = get_device_classroom_identity(device_id=device_id,session_id=int(target_session["id"]))
    if identity["identity_valid"]:
        msgs = [{
            "type":"command","module":"classroom","action":"class_checkin_assigned",
            "data":{**identity,"class_name":str(target_session.get("class_name", ""))},
        }]
        if str(target_session.get("checkout_status") or "").strip().lower() == "open":
            co_state = get_device_checkout_state(device_id=device_id, session_id=int(target_session["id"]))
            if co_state and not str(co_state.get("checked_out_at") or "").strip():
                msgs.append({
                    "type": "command",
                    "module": "classroom",
                    "action": "class_checkout_start",
                    "data": build_checkout_command_data(
                        target_session,
                        device_id=device_id,
                        student_id=str(co_state.get("student_id") or ""),
                        student_name=str(co_state.get("student_name") or ""),
                    ),
                })
        return SyncProviderResult(messages=msgs, label="classroom.checkin")
    return SyncProviderResult(
        messages=[{
            "type": "command",
            "module": "classroom",
            "action": "class_checkin_start",
            "data": {
                **identity,
                **build_checkin_command_data(target_session, device_id=device_id),
            },
        }],
        label="classroom.checkin",
    )


# --- 6.5 数字炸弹 (priority=62) ---

@register_sync_provider(
    name="classroom.number_bomb",
    priority=62,
)
async def _sync_number_bomb(device_id: str, replayed_commands: set):
    _ = replayed_commands
    from ..number_bomb_service import number_bomb_manager
    payload = await number_bomb_manager.get_sync_payload_for_device(device_id)
    if not payload:
        return None
    return SyncProviderResult(
        messages=[{
            "type": "command",
            "module": "classroom",
            "action": "number_bomb_start",
            "data": payload,
        }],
        label="classroom.number_bomb",
    )


# --- 7. 屏幕广播 (priority=70) ---

@register_sync_provider(
    name="screenbroadcast",
    priority=70,
    dedup_keys={("screenbroadcast", "start")},
)
async def _sync_screenbroadcast(device_id: str, replayed_commands: set):
    from ..routers.screenbroadcast import (
        get_active_broadcast_session,
        is_session_alive,
        cleanup_if_stale,
        device_is_broadcast_target,
        register_autojoin_device,
    )
    session = get_active_broadcast_session()
    # "all" 模式：任何上线/开机的设备都加入广播；"selected" 模式：仅选中设备加入。
    if not session or not device_is_broadcast_target(device_id):
        return None
    # 僵尸会话保护：教师 admin WS 可能已异常断开（关标签页/崩溃/断网），
    # 但 _active_session 因没走正常 stop 流程而残留。此时不能再把上线的学生
    # 拉入一个永远不会有帧的广播窗。
    if not is_session_alive(session):
        await cleanup_if_stale()
        return None
    # 建好该设备的 pump、下发 start 并探测 v2/v3 能力（内部已下发 start，
    # 故返回 None，无需再经 message 通道重复下发）。探测能力是必须的：
    # 迟到加入 H.264 广播的设备若 supports_v3 未知，pump 会跳过所有二进制帧导致黑屏。
    await register_autojoin_device(device_id)
    return None


# --- 8. 音量锁定 (priority=25) ---

@register_sync_provider(
    name="sysctl.volume_lock",
    priority=25,
    dedup_keys={("sysctl", "volume_lock")},
)
async def _sync_volume_lock(device_id: str, replayed_commands: set):
    from ..db.crud import get_device_volume_lock
    lock_data = get_device_volume_lock(device_id)
    if not lock_data or lock_data.get("action") != "lock":
        return None
    return SyncProviderResult(
        messages=[{
            "type": "command",
            "module": "sysctl",
            "action": "volume_lock",
            "data": lock_data,
        }],
        label="sysctl.volume_lock",
    )


# --- 9. P2P 中继分流配置 (priority=57) ---

@register_sync_provider(name="filetransfer.p2p_relay", priority=57)
async def _sync_p2p_relay_config(device_id: str, replayed_commands: set):
    """下发 P2P 中继开关与端口，供客户端预热（决定是否预授权 relay 角色 / 预开防火墙）。

    relay 的具体指派仍走每次 dispatch 的命令；这里只同步全局配置。
    """
    from ..db.crud import get_p2p_relay_enabled, get_p2p_relay_config
    enabled = get_p2p_relay_enabled()
    cfg = get_p2p_relay_config()
    return SyncProviderResult(
        messages=[{
            "type": "sync",
            "module": "p2p_relay",
            "action": "p2p_relay_config",
            "data": {
                "enabled": enabled,
                "relay_port": int(cfg.get("relay_port", 8770)),
            },
        }],
        label="filetransfer.p2p_relay",
    )


# --- 10. 键鼠锁定 (priority=32, 在锁屏之后) ---

@register_sync_provider(
    name="classroom.input_lock",
    priority=32,
    dedup_keys={("classroom", "lock_input")},
)
async def _sync_input_lock(device_id: str, replayed_commands: set):
    from ..db.crud import get_device_input_lock
    lock_data = get_device_input_lock(device_id)
    if not lock_data:
        return None
    return SyncProviderResult(
        messages=[{
            "type": "command",
            "module": "classroom",
            "action": "lock_input",
            "data": lock_data,
        }],
        label="classroom.input_lock",
    )


# --- 11. 锁定到桌面 (priority=33) ---

@register_sync_provider(
    name="classroom.desktop_lock",
    priority=33,
    dedup_keys={("classroom", "lock_desktop")},
)
async def _sync_desktop_lock(device_id: str, replayed_commands: set):
    from ..db.crud import get_device_desktop_lock
    if not get_device_desktop_lock(device_id):
        return None
    return SyncProviderResult(
        messages=[{
            "type": "command",
            "module": "classroom",
            "action": "lock_desktop",
            "data": {},
        }],
        label="classroom.desktop_lock",
    )


# --- 12. 屏蔽系统热键 (priority=34) ---

@register_sync_provider(
    name="classroom.hotkey_block",
    priority=34,
    dedup_keys={("classroom", "block_hotkeys")},
)
async def _sync_hotkey_block(device_id: str, replayed_commands: set):
    from ..db.crud import get_device_hotkey_block
    if not get_device_hotkey_block(device_id):
        return None
    return SyncProviderResult(
        messages=[{
            "type": "command",
            "module": "classroom",
            "action": "block_hotkeys",
            "data": {},
        }],
        label="classroom.hotkey_block",
    )


# --- 13. 进程保护 (priority=35) ---

@register_sync_provider(name="classroom.process_protection", priority=35)
async def _sync_process_protection(device_id: str, replayed_commands: set):
    from ..db.crud import get_device_process_protection
    data = get_device_process_protection(device_id)
    if not data or not data.get("processes"):
        return None
    return SyncProviderResult(
        messages=[{
            "type": "command",
            "module": "classroom",
            "action": "protect_processes",
            "data": data,
        }],
        label="classroom.process_protection",
    )


# --- 14. 公告栏全量同步 (priority=66) ---

@register_sync_provider(name="announce.board", priority=66)
async def _sync_announce_board(device_id: str, replayed_commands: set):
    """设备重连时，推送公告栏可见性 + 全部可见公告。"""
    from ..db import get_visible_announcements
    from ..routers.announce import _get_board_visible

    messages: list[dict] = []
    # 公告栏全局显示/隐藏状态（全局设置，每个客户端都要同步）
    messages.append({
        "type": "sync",
        "module": "announce",
        "action": "board_visibility",
        "data": {"visible": _get_board_visible()},
    })
    announcements = get_visible_announcements(limit=50)
    messages.append({
        "type": "sync",
        "module": "announce",
        "action": "board_sync",
        "data": {"announcements": announcements},
    })
    return SyncProviderResult(messages=messages, label="announce.board")


# --- 15. 客户端日志有效期 (priority=95, 放靠后避开高优先级同步) ---

@register_sync_provider(name="clientlogs.retention", priority=95)
async def _sync_clientlogs_retention(device_id: str, replayed_commands: set):
    """设备上线时推送当前全局 retention_days，客户端据此清理过期本地日志。"""
    from ..routers.clientlogs import _get_retention_days
    try:
        days = _get_retention_days()
    except Exception as exc:
        _logger.warning("clientlogs.retention provider failed: %s", exc)
        return None
    return SyncProviderResult(
        messages=[{
            "type": "sync",
            "module": "clientlogs",
            "action": "set_retention",
            "data": {"retention_days": int(days)},
        }],
        label="clientlogs.retention",
    )

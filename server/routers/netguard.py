"""NetGuard v2 服务端路由 —— AdGuard 风格网络管控。

端点概览
--------
- ``/rules|/allow|/keywords``   三类规则 CRUD, 支持 layer=global/group/device + target_id
- ``/settings``                  block_action / wfp_enabled
- ``/push``                      把当前规则推给设备
- ``/enable`` / ``/disable``     远程启停设备上的保护
- ``/stats/...``                 统计聚合(转发到设备或读服务端缓存)
- ``/audit-log/...``             查询某台设备的本地审计日志
- ``/exam/...``                  考试模式
- ``/temp-allow/...``            临时放行
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..auth import get_current_user
from ..authz import require_user_feature
from ..config import ensure_data_dir
from ..db.sqlite_util import apply_pragmas
from ..db.aio import run_db
from ..db import (
    get_device,
    get_device_ids_by_group_ids,
    query_client_audit_logs,
    netguard_audit_overview,
    netguard_audit_top_domains,
    netguard_audit_timeseries,
    netguard_audit_by_device,
)
from ..scoping import assert_device_scope, is_admin, current_username
from ..license_guard import require_feature
from ..rule_dedup import enforce_no_duplicate
from ..websocket import device_hub
from ..websocket.handlers import (
    batch_send_command_nowait_or_enqueue,
    batch_send_command_or_enqueue,
    batch_sync_config,
    send_command_to_device,
)
from ..websocket.policy_sync import (
    dispatch_policy_sync_now,
    schedule_policy_sync,
    set_policy_version,
)


logger = logging.getLogger(__name__)

# 规则推送的单台响应超时:客户端应用规则本身很快(<2s),默认 30s 是给大命令的;
# 缩短后即使有僵尸连接,并发下发的总耗时也只有一台的量级。
_PUSH_SYNC_TIMEOUT = 10.0
# 全量并发下发的总超时兜底,防止意外挂起把调用方(HTTP 请求/后台任务)拖死。
_PUSH_TOTAL_TIMEOUT = 20.0

router = APIRouter(
    prefix="/api/netguard",
    tags=["netguard"],
    dependencies=[Depends(require_user_feature("netguard"))],
)


def _require_admin_scope(current_user: dict, detail: str = "admin required") -> None:
    if not is_admin(current_user):
        raise HTTPException(403, detail=detail)


async def _require_target_scope(
    current_user: dict,
    device_ids: Iterable[str] | None,
    group_ids: Iterable[int] | None,
    *,
    empty_means_global: bool = False,
) -> None:
    device_list = list(device_ids or [])
    group_list = list(group_ids or [])
    if empty_means_global and not device_list and not group_list:
        _require_admin_scope(current_user, "admin required for global netguard target")
        return
    await assert_device_scope(current_user, device_list, group_list)


async def _require_layer_scope(current_user: dict, layer: str, target_id: str) -> None:
    layer_s = str(layer or "global").strip()
    target_s = str(target_id or "").strip()
    if layer_s == "global":
        _require_admin_scope(current_user, "admin required for global netguard scope")
        return
    if layer_s == "group":
        try:
            group_id = int(target_s)
        except Exception:
            raise HTTPException(400, detail="invalid group target") from None
        await assert_device_scope(current_user, group_ids=[group_id])
        return
    if layer_s == "device":
        if not target_s:
            raise HTTPException(400, detail="invalid device target")
        await assert_device_scope(current_user, device_ids=[target_s])
        return
    raise HTTPException(400, detail="invalid layer")


def _get_rule_scope(table: str, rule_id: int) -> tuple[str, str] | None:
    with _conn() as c:
        row = c.execute(
            f"SELECT layer, target_id FROM {table} WHERE id = ?",
            (int(rule_id),),
        ).fetchone()
    if row is None:
        return None
    return str(row["layer"] or "global"), str(row["target_id"] or "")


async def _require_existing_rule_scope(current_user: dict, table: str, rule_id: int) -> None:
    scope = await run_db(_get_rule_scope, table, rule_id)
    if scope is None:
        raise HTTPException(404, detail="rule not found")
    await _require_layer_scope(current_user, scope[0], scope[1])


# ---------------------------------------------------------------------------
# DB 访问
# ---------------------------------------------------------------------------
def _db_path() -> Path:
    return ensure_data_dir() / "netguard_server.db"


@contextmanager
def _conn():
    c = sqlite3.connect(_db_path(), timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    apply_pragmas(c)
    try:
        yield c
        c.commit()
    finally:
        c.close()


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.\-]*://", re.IGNORECASE)


def _strip_scheme(s: str) -> str:
    """剥掉 URL 协议前缀(https:// / http:// / 协议相对 //)。教师常直接从地址栏粘 URL。"""
    s = _SCHEME_RE.sub("", s)
    if s.startswith("//"):
        s = s[2:]
    return s


def _split_host_path(raw: str) -> tuple[str, str]:
    """把用户输入的规则条目拆成 (host_pattern, path_prefix),并做 URL 归一化。
    - /regex/ 与 ||adblock^ 整体当 host,不支持挂路径。
    - 剥协议前缀;按第一个 '/' 拆:之前=host,从 '/' 起=path_prefix。
    - host 小写、去端口;path 去 query/fragment、保留大小写;仅 '/' → 整域(空前缀)。
    - host 为空(整串以 '/' 开头但非正则)→ 退化为 (raw, '')。
    """
    s = (raw or "").strip()
    if not s:
        return "", ""
    if (len(s) >= 2 and s.startswith("/") and s.endswith("/")) or s.startswith("||"):
        return s, ""
    s = _strip_scheme(s)
    idx = s.find("/")
    if idx == 0:          # 以 '/' 开头(无 host)
        return (raw or "").strip(), ""
    if idx < 0:
        host, path = s, ""
    else:
        host = s[:idx].strip()
        path = s[idx:].strip()
        if not host:
            return (raw or "").strip(), ""
    # host 归一化:小写 + 去端口(IPv6 字面量 [::1]:80 极少见,不处理端口)
    host = host.lower()
    if not host.startswith("["):
        h, _, port = host.rpartition(":")
        if h and port.isdigit():
            host = h
    # path 归一化:去 query / fragment;仅 '/' = 整域
    path = path.split("?", 1)[0].split("#", 1)[0]
    if path == "/":
        path = ""
    return host, path


# 语义化别名:扫描条目与黑名单条目的拆分规则相同(host + 可选路径前缀)。
_split_scan_pattern = _split_host_path
_split_block_pattern = _split_host_path


def _normalize_allow_pattern(raw: str) -> str:
    """白名单是主机级放行(放行即盲隧道,路径无意义)→ 归一化后丢弃路径只留 host。"""
    host, _path = _split_host_path(raw)
    return host


# ---------------------------------------------------------------------------
# Pydantic 模型
# ---------------------------------------------------------------------------
Layer = Literal["global", "group", "device"]


class RuleIn(BaseModel):
    pattern: str = Field(..., min_length=1, max_length=500)
    layer: Layer = "global"
    target_id: str = ""
    note: str = ""
    force: bool = False  # 跨层重复确认后重试用;同作用域重复不受此影响


class KeywordIn(BaseModel):
    keyword: str = Field(..., min_length=1, max_length=200)
    match_type: Literal["url", "title", "body", "any"] = "any"
    severity: Literal["auto", "strict", "scored", "audit"] = "auto"
    exclude_words: str = Field(default="", max_length=1000)
    threshold: int = Field(default=100, ge=20, le=500)
    layer: Layer = "global"
    target_id: str = ""
    note: str = ""
    force: bool = False  # 跨层重复确认后重试用;同作用域重复不受此影响


class SettingsIn(BaseModel):
    block_action: Literal["close_tab", "close_browser", "show_page", "redirect"] | None = None
    block_redirect_url: str | None = None
    block_custom_html: str | None = None
    wfp_enabled: bool | None = None
    # 全量扫描(实验):True = MITM 所有站(除内置 bypass + 白名单);默认关。慎用,可能让部分
    # 站点/App 失败或变慢。教师想额外放过某站 → 加白名单(allow 规则)。
    scan_all: bool | None = None


class BrowserGamesIn(BaseModel):
    edge_surf: bool = False      # True = 禁用 edge://surf
    chrome_dino: bool = False    # True = 禁用 chrome://dino


class PushRequest(BaseModel):
    device_ids: list[str] = Field(default_factory=list)
    group_ids: list[int] = Field(default_factory=list)
    # None = 不改变启用状态(用 build_device_config 算出的三层意图);True/False = 显式覆盖。
    # 历史教训:"强制同步规则" 之前固定传 False,会把正在运行的设备 disable 掉(intent→off),
    # 表现为"点了同步反而不管控了"。改成 None 默认保持当前意图。
    apply_immediately: bool | None = None
    scope: str | None = None


class EnableOverrideIn(BaseModel):
    """统一的"启用意图"写入入口。

    layer + target_id 唯一定位一条记录;enabled=None 时表示 *删除*(回到上一层默认)。
    """
    layer: Layer = "global"
    target_id: str = ""
    enabled: bool | None = None


class EnableOverrideResetTarget(BaseModel):
    layer: Literal["group", "device"]
    target_id: str = Field(..., min_length=1)


class EnableOverrideResetIn(BaseModel):
    scope: Literal["all", "groups", "devices"] = "all"
    targets: list[EnableOverrideResetTarget] = Field(default_factory=list)


class ExamStart(BaseModel):
    title: str = ""
    device_ids: list[str] = Field(default_factory=list)
    group_ids: list[int] = Field(default_factory=list)
    allowed_domains: list[str] = Field(default_factory=list)
    duration_minutes: int = 60
    wfp: bool = True


class TempAllowIn(BaseModel):
    domain: str = Field(..., min_length=1)
    reason: str = ""
    device_ids: list[str] = Field(default_factory=list)
    group_ids: list[int] = Field(default_factory=list)
    duration_minutes: int = 30


# ---------------------------------------------------------------------------
# 规则 CRUD —— 通用
# ---------------------------------------------------------------------------
def _list_rules(table: str, layer: str | None, target_id: str | None) -> list[dict]:
    with _conn() as c:
        sql = f"SELECT * FROM {table} WHERE 1=1"
        params: list = []
        if layer:
            sql += " AND layer = ?"
            params.append(layer)
        if target_id is not None:
            sql += " AND target_id = ?"
            params.append(target_id)
        sql += " ORDER BY id DESC"
        return [dict(row) for row in c.execute(sql, params).fetchall()]


def _insert_rule(table: str, *, pattern_col: str, pattern_val: str, **extras) -> int:
    cols = [pattern_col, "layer", "target_id", "note", "created_by", "created_at"]
    vals = [
        pattern_val,
        extras.get("layer", "global"),
        extras.get("target_id", ""),
        extras.get("note", ""),
        extras.get("created_by", ""),
        _now_iso(),
    ]
    extra_cols = []
    extra_vals = []
    for k, v in extras.items():
        if k in ("layer", "target_id", "note", "created_by"):
            continue
        extra_cols.append(k)
        extra_vals.append(v)
    cols += extra_cols
    vals += extra_vals
    placeholders = ", ".join(["?"] * len(cols))
    sql = f"INSERT INTO {table}({', '.join(cols)}) VALUES ({placeholders})"
    with _conn() as c:
        cur = c.execute(sql, vals)
        return int(cur.lastrowid)


# ---------------------------------------------------------------------------
# 查重(同作用域拒绝 / 继承链弹确认;语义见 server/rule_dedup.py)
# ---------------------------------------------------------------------------
def _dup_group_device_ids(gid: int) -> set:
    try:
        return set(get_device_ids_by_group_ids([int(gid)]))
    except Exception:
        return set()


def _dup_device_group_id(did: str) -> str | None:
    try:
        d = get_device(str(did))
    except Exception:
        return None
    return str(d.group_id) if d and d.group_id is not None else None


def _rows_by_identity(
    table: str, ident_sql: str, ident_params: list, exclude_id: int | None = None,
) -> list[dict]:
    sql = f"SELECT * FROM {table} WHERE {ident_sql}"
    params = list(ident_params)
    if exclude_id is not None:
        sql += " AND id != ?"
        params.append(int(exclude_id))
    with _conn() as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]


def _assert_no_dup(
    *, table: str, kind: str, ident_sql: str, ident_params: list,
    layer: str, target_id: str, force: bool, current_user: dict,
    text_of, exclude_id: int | None = None,
) -> None:
    rows = _rows_by_identity(table, ident_sql, ident_params, exclude_id)
    enforce_no_duplicate(
        kind=kind, rows=rows, layer=layer, target_id=str(target_id or ""),
        force=force, include_note=is_admin(current_user), text_of=text_of,
        group_device_ids=_dup_group_device_ids,
        device_group_id=_dup_device_group_id)


def _domain_rule_text(r: dict) -> str:
    return (r.get("pattern") or "") + (r.get("path_prefix") or "")


def _delete_rule(table: str, rule_id: int) -> bool:
    with _conn() as c:
        cur = c.execute(f"DELETE FROM {table} WHERE id = ?", (rule_id,))
        return cur.rowcount > 0


def _toggle_rule(table: str, rule_id: int, enabled: bool) -> bool:
    with _conn() as c:
        cur = c.execute(
            f"UPDATE {table} SET enabled = ? WHERE id = ?",
            (1 if enabled else 0, rule_id),
        )
        return cur.rowcount > 0


# 允许编辑的列白名单(防止通过列名做 SQL 注入)。keyword 表用 keyword+match_type+策略列,其余用 pattern。
_EDITABLE_COLS = {
    "pattern", "keyword", "match_type", "severity", "exclude_words", "threshold",
    "layer", "target_id", "note", "path_prefix",
}


def _update_rule(table: str, rule_id: int, fields: dict) -> bool:
    """就地修改一条规则的内容(pattern/keyword/match_type/layer/target_id/note)。"""
    cols = [(k, v) for k, v in fields.items() if k in _EDITABLE_COLS and v is not None]
    if not cols:
        return False
    set_clause = ", ".join(f"{k} = ?" for k, _ in cols)
    vals = [v for _, v in cols]
    vals.append(rule_id)
    with _conn() as c:
        cur = c.execute(f"UPDATE {table} SET {set_clause} WHERE id = ?", vals)
        return cur.rowcount > 0


def _bump_rules_version() -> str:
    """规则/开关/设置变更后递增唯一版本号, 同步刷新心跳 policy_versions 并触发客户端 reload。"""
    version = uuid.uuid4().hex[:12]
    with _conn() as c:
        c.execute(
            "INSERT INTO settings(k, v) VALUES ('rules_version', ?) "
            "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (version,),
        )
    set_policy_version("netguard", version)
    return version


async def _push_rules_to_all_devices(target_device_ids: Iterable[str] | None = None) -> dict:
    """非阻塞 fire-and-forget 下发最新三层合并规则给在线设备(零 ACK 等待)。

    离线设备靠重连 sync_registry 补同步;在线设备若丢帧靠 heartbeat_ack.policy_versions 自愈。
    """
    return await dispatch_policy_sync_now("netguard", target_device_ids)


async def _bump_and_push(target_device_ids: Iterable[str] | None = None) -> str:
    """规则变更统一收口:线程池递增版本号 + 非阻塞调度后台合并推送(HTTP <20ms 立即返回)。"""
    version = await run_db(_bump_rules_version)
    schedule_policy_sync("netguard", target_device_ids)
    return version


def cleanup_group_data(group_id: int) -> int:
    """删除分组时清理 NetGuard 中该分组的孤儿规则与启用意图, 并递增版本号。"""
    tid = str(int(group_id))
    deleted = 0
    with _conn() as c:
        for table in ("block_rules", "allow_rules", "scan_rules", "keyword_rules", "enable_overrides"):
            cur = c.execute(
                f"DELETE FROM {table} WHERE layer = 'group' AND target_id = ?",
                (tid,),
            )
            deleted += int(cur.rowcount or 0)
    _bump_rules_version()
    return deleted


def cleanup_device_data(device_id: str) -> int:
    """删除设备时清理 NetGuard 中该设备的孤儿规则与启用意图, 并递增版本号。"""
    tid = str(device_id or "").strip()
    if not tid:
        return 0
    deleted = 0
    with _conn() as c:
        for table in ("block_rules", "allow_rules", "scan_rules", "keyword_rules", "enable_overrides"):
            cur = c.execute(
                f"DELETE FROM {table} WHERE layer = 'device' AND target_id = ?",
                (tid,),
            )
            deleted += int(cur.rowcount or 0)
    _bump_rules_version()
    return deleted


# ---------------------------------------------------------------------------
# 端点: 黑名单
# ---------------------------------------------------------------------------
@router.get("/rules")
def list_block_rules(
    layer: str | None = Query(None),
    target_id: str | None = Query(None),
):
    return {"ok": True, "rules": _list_rules("block_rules", layer, target_id)}


@router.post("/rules")
async def add_block_rule(body: RuleIn, current_user: dict = Depends(get_current_user)):
    await _require_layer_scope(current_user, body.layer, body.target_id)
    # URL 归一化 + 拆路径:教师粘完整网址(https://x.com/video?a=1)也能按预期生效;
    # path_prefix 非空 = 「域名+路径前缀」拦截(仅拦该路径,不整域拦)。
    host, path_prefix = _split_block_pattern(body.pattern)
    created_by = str(current_user.get("sub", "") or "")

    def _work() -> int:
        _assert_no_dup(
            table="block_rules", kind="block",
            ident_sql="lower(pattern)=lower(?) AND COALESCE(path_prefix,'')=?",
            ident_params=[host, path_prefix],
            layer=body.layer, target_id=body.target_id, force=body.force,
            current_user=current_user, text_of=_domain_rule_text,
        )
        return _insert_rule(
            "block_rules",
            pattern_col="pattern", pattern_val=host,
            layer=body.layer, target_id=body.target_id, note=body.note,
            created_by=created_by, path_prefix=path_prefix,
        )

    rid = await run_db(_work)
    await _bump_and_push()
    return {"ok": True, "id": rid}


@router.delete("/rules/{rule_id}")
async def remove_block_rule(rule_id: int, current_user: dict = Depends(get_current_user)):
    await _require_existing_rule_scope(current_user, "block_rules", rule_id)
    ok = await run_db(_delete_rule, "block_rules", rule_id)
    if not ok:
        raise HTTPException(404, detail="rule not found")
    await _bump_and_push()
    return {"ok": True}


@router.post("/rules/{rule_id}/toggle")
async def toggle_block_rule(
    rule_id: int,
    enabled: bool = Query(...),
    current_user: dict = Depends(get_current_user),
):
    await _require_existing_rule_scope(current_user, "block_rules", rule_id)
    await run_db(_toggle_rule, "block_rules", rule_id, enabled)
    await _bump_and_push()
    return {"ok": True}


@router.put("/rules/{rule_id}")
async def update_block_rule(rule_id: int, body: RuleIn, current_user: dict = Depends(get_current_user)):
    await _require_existing_rule_scope(current_user, "block_rules", rule_id)
    await _require_layer_scope(current_user, body.layer, body.target_id)
    host, path_prefix = _split_block_pattern(body.pattern)

    def _work() -> bool:
        _assert_no_dup(
            table="block_rules", kind="block",
            ident_sql="lower(pattern)=lower(?) AND COALESCE(path_prefix,'')=?",
            ident_params=[host, path_prefix],
            layer=body.layer, target_id=body.target_id, force=body.force,
            current_user=current_user, text_of=_domain_rule_text,
            exclude_id=rule_id,
        )
        return _update_rule("block_rules", rule_id, {
            "pattern": host, "path_prefix": path_prefix, "layer": body.layer,
            "target_id": body.target_id, "note": body.note,
        })

    ok = await run_db(_work)
    if not ok:
        raise HTTPException(404, detail="rule not found")
    await _bump_and_push()
    return {"ok": True}


# ---------------------------------------------------------------------------
# 端点: 白名单
# ---------------------------------------------------------------------------
@router.get("/allow")
def list_allow_rules(
    layer: str | None = Query(None),
    target_id: str | None = Query(None),
):
    return {"ok": True, "rules": _list_rules("allow_rules", layer, target_id)}


@router.post("/allow")
async def add_allow_rule(body: RuleIn, current_user: dict = Depends(get_current_user)):
    await _require_layer_scope(current_user, body.layer, body.target_id)
    normalized = _normalize_allow_pattern(body.pattern)
    created_by = str(current_user.get("sub", "") or "")

    def _work() -> int:
        _assert_no_dup(
            table="allow_rules", kind="allow",
            ident_sql="lower(pattern)=lower(?)", ident_params=[normalized],
            layer=body.layer, target_id=body.target_id, force=body.force,
            current_user=current_user, text_of=lambda r: r.get("pattern") or "",
        )
        return _insert_rule(
            "allow_rules",
            pattern_col="pattern", pattern_val=normalized,
            layer=body.layer, target_id=body.target_id, note=body.note,
            created_by=created_by,
        )

    rid = await run_db(_work)
    await _bump_and_push()
    return {"ok": True, "id": rid}


@router.delete("/allow/{rule_id}")
async def remove_allow_rule(rule_id: int, current_user: dict = Depends(get_current_user)):
    await _require_existing_rule_scope(current_user, "allow_rules", rule_id)
    ok = await run_db(_delete_rule, "allow_rules", rule_id)
    if not ok:
        raise HTTPException(404, detail="rule not found")
    await _bump_and_push()
    return {"ok": True}


@router.post("/allow/{rule_id}/toggle")
async def toggle_allow_rule(
    rule_id: int,
    enabled: bool = Query(...),
    current_user: dict = Depends(get_current_user),
):
    await _require_existing_rule_scope(current_user, "allow_rules", rule_id)
    await run_db(_toggle_rule, "allow_rules", rule_id, enabled)
    await _bump_and_push()
    return {"ok": True}


@router.put("/allow/{rule_id}")
async def update_allow_rule(rule_id: int, body: RuleIn, current_user: dict = Depends(get_current_user)):
    await _require_existing_rule_scope(current_user, "allow_rules", rule_id)
    await _require_layer_scope(current_user, body.layer, body.target_id)
    normalized = _normalize_allow_pattern(body.pattern)

    def _work() -> bool:
        _assert_no_dup(
            table="allow_rules", kind="allow",
            ident_sql="lower(pattern)=lower(?)", ident_params=[normalized],
            layer=body.layer, target_id=body.target_id, force=body.force,
            current_user=current_user, text_of=lambda r: r.get("pattern") or "",
            exclude_id=rule_id,
        )
        return _update_rule("allow_rules", rule_id, {
            "pattern": normalized, "layer": body.layer,
            "target_id": body.target_id, "note": body.note,
        })

    ok = await run_db(_work)
    if not ok:
        raise HTTPException(404, detail="rule not found")
    await _bump_and_push()
    return {"ok": True}


# ---------------------------------------------------------------------------
# 端点: 扫描域名(选择性 MITM —— 只有这些域名才会被解密做关键词扫描)
# ---------------------------------------------------------------------------
@router.get("/scan")
def list_scan_rules(
    layer: str | None = Query(None),
    target_id: str | None = Query(None),
):
    return {"ok": True, "rules": _list_rules("scan_rules", layer, target_id)}


@router.post("/scan")
async def add_scan_rule(body: RuleIn, current_user: dict = Depends(get_current_user)):
    await _require_layer_scope(current_user, body.layer, body.target_id)
    host, path_prefix = _split_scan_pattern(body.pattern)
    created_by = str(current_user.get("sub", "") or "")

    def _work() -> int:
        _assert_no_dup(
            table="scan_rules", kind="scan",
            ident_sql="lower(pattern)=lower(?) AND COALESCE(path_prefix,'')=?",
            ident_params=[host, path_prefix],
            layer=body.layer, target_id=body.target_id, force=body.force,
            current_user=current_user, text_of=_domain_rule_text,
        )
        return _insert_rule(
            "scan_rules",
            pattern_col="pattern", pattern_val=host,
            layer=body.layer, target_id=body.target_id, note=body.note,
            created_by=created_by, path_prefix=path_prefix,
        )

    rid = await run_db(_work)
    await _bump_and_push()
    return {"ok": True, "id": rid}


@router.delete("/scan/{rule_id}")
async def remove_scan_rule(rule_id: int, current_user: dict = Depends(get_current_user)):
    await _require_existing_rule_scope(current_user, "scan_rules", rule_id)
    ok = await run_db(_delete_rule, "scan_rules", rule_id)
    if not ok:
        raise HTTPException(404, detail="rule not found")
    await _bump_and_push()
    return {"ok": True}


@router.post("/scan/{rule_id}/toggle")
async def toggle_scan_rule(
    rule_id: int,
    enabled: bool = Query(...),
    current_user: dict = Depends(get_current_user),
):
    await _require_existing_rule_scope(current_user, "scan_rules", rule_id)
    await run_db(_toggle_rule, "scan_rules", rule_id, enabled)
    await _bump_and_push()
    return {"ok": True}


@router.put("/scan/{rule_id}")
async def update_scan_rule(rule_id: int, body: RuleIn, current_user: dict = Depends(get_current_user)):
    await _require_existing_rule_scope(current_user, "scan_rules", rule_id)
    await _require_layer_scope(current_user, body.layer, body.target_id)
    host, path_prefix = _split_scan_pattern(body.pattern)

    def _work() -> bool:
        _assert_no_dup(
            table="scan_rules", kind="scan",
            ident_sql="lower(pattern)=lower(?) AND COALESCE(path_prefix,'')=?",
            ident_params=[host, path_prefix],
            layer=body.layer, target_id=body.target_id, force=body.force,
            current_user=current_user, text_of=_domain_rule_text,
            exclude_id=rule_id,
        )
        return _update_rule("scan_rules", rule_id, {
            "pattern": host, "path_prefix": path_prefix, "layer": body.layer,
            "target_id": body.target_id, "note": body.note,
        })

    ok = await run_db(_work)
    if not ok:
        raise HTTPException(404, detail="rule not found")
    await _bump_and_push()
    return {"ok": True}


# ---------------------------------------------------------------------------
# 端点: 关键词
# ---------------------------------------------------------------------------
@router.get("/keywords")
def list_keywords(
    layer: str | None = Query(None),
    target_id: str | None = Query(None),
):
    return {"ok": True, "rules": _list_rules("keyword_rules", layer, target_id)}


@router.post("/keywords")
async def add_keyword(body: KeywordIn, current_user: dict = Depends(get_current_user)):
    await _require_layer_scope(current_user, body.layer, body.target_id)
    created_by = str(current_user.get("sub", "") or "")

    def _work() -> int:
        _assert_no_dup(
            table="keyword_rules", kind="keyword",
            ident_sql="lower(keyword)=lower(?) AND match_type=?",
            ident_params=[body.keyword, body.match_type],
            layer=body.layer, target_id=body.target_id, force=body.force,
            current_user=current_user, text_of=lambda r: r.get("keyword") or "",
        )
        return _insert_rule(
            "keyword_rules",
            pattern_col="keyword", pattern_val=body.keyword,
            layer=body.layer, target_id=body.target_id, note=body.note,
            created_by=created_by, match_type=body.match_type,
            severity=body.severity, exclude_words=body.exclude_words.strip(),
            threshold=int(body.threshold),
        )

    rid = await run_db(_work)
    await _bump_and_push()
    return {"ok": True, "id": rid}


@router.delete("/keywords/{rule_id}")
async def remove_keyword(rule_id: int, current_user: dict = Depends(get_current_user)):
    await _require_existing_rule_scope(current_user, "keyword_rules", rule_id)
    ok = await run_db(_delete_rule, "keyword_rules", rule_id)
    if not ok:
        raise HTTPException(404, detail="keyword not found")
    await _bump_and_push()
    return {"ok": True}


@router.post("/keywords/{rule_id}/toggle")
async def toggle_keyword(
    rule_id: int,
    enabled: bool = Query(...),
    current_user: dict = Depends(get_current_user),
):
    await _require_existing_rule_scope(current_user, "keyword_rules", rule_id)
    await run_db(_toggle_rule, "keyword_rules", rule_id, enabled)
    await _bump_and_push()
    return {"ok": True}


@router.put("/keywords/{rule_id}")
async def update_keyword(rule_id: int, body: KeywordIn, current_user: dict = Depends(get_current_user)):
    await _require_existing_rule_scope(current_user, "keyword_rules", rule_id)
    await _require_layer_scope(current_user, body.layer, body.target_id)

    def _work() -> bool:
        _assert_no_dup(
            table="keyword_rules", kind="keyword",
            ident_sql="lower(keyword)=lower(?) AND match_type=?",
            ident_params=[body.keyword, body.match_type],
            layer=body.layer, target_id=body.target_id, force=body.force,
            current_user=current_user, text_of=lambda r: r.get("keyword") or "",
            exclude_id=rule_id,
        )
        return _update_rule("keyword_rules", rule_id, {
            "keyword": body.keyword, "match_type": body.match_type,
            "severity": body.severity, "exclude_words": body.exclude_words.strip(),
            "threshold": int(body.threshold),
            "layer": body.layer, "target_id": body.target_id, "note": body.note,
        })

    ok = await run_db(_work)
    if not ok:
        raise HTTPException(404, detail="keyword not found")
    await _bump_and_push()
    return {"ok": True}


# ---------------------------------------------------------------------------
# 全量扫描(scan_all)的内置 bypass 名单 —— **仅供 WebUI 只读展示**
# ---------------------------------------------------------------------------
# ⚠ 这是 netguard/config.py::DEFAULT_SCAN_BYPASS_DOMAINS 的**镜像**。权威源在客户端
# (服务端打包不含 netguard 客户端包,无法 import),故此处复制一份给 WebUI 展示用。
# **改客户端那份必须同步改这里**,否则 WebUI 显示的名单与客户端实际行为不一致。
# 仅用于展示,不参与任何下发/判定(客户端用自己的硬编码名单)。
_SCAN_BYPASS_DOMAINS_DISPLAY = [
    "msftconnecttest.com", "msftncsi.com",
    "microsoft.com", "windows.com", "windowsupdate.com", "update.microsoft.com",
    "live.com", "office.com", "officecdn.microsoft.com", "delivery.mp.microsoft.com",
    "apple.com", "icloud.com", "mzstatic.com", "push.apple.com",
    "mozilla.org", "mozilla.net", "firefox.com",
    "ocsp.digicert.com", "ocsp.pki.goog", "crl.microsoft.com",
    "alipay.com", "alipayobjects.com", "tenpay.com", "unionpay.com", "95516.com",
    "paypal.com",
    "360safe.com", "kaspersky.com", "huorong.cn",
]


# ---------------------------------------------------------------------------
# 端点: 设置
# ---------------------------------------------------------------------------
def _get_settings_dict() -> dict:
    with _conn() as c:
        rows = c.execute("SELECT k, v FROM settings").fetchall()
    s = {row["k"]: row["v"] for row in rows}
    return {
        "block_action": s.get("block_action", "show_page"),
        "block_redirect_url": s.get("block_redirect_url", ""),
        "block_custom_html": s.get("block_custom_html", ""),
        "wfp_enabled": s.get("wfp_enabled", "1") == "1",
        "scan_all": s.get("scan_all", "0") == "1",
        "rules_version": s.get("rules_version", "0"),
    }


@router.get("/settings")
def get_settings():
    return {"ok": True, **_get_settings_dict()}


@router.get("/scan-bypass")
def get_scan_bypass():
    """全量扫描(scan_all)时**始终直连不解密**的内置 bypass 名单 —— 供 WebUI 只读展示。
    权威源在客户端 netguard/config.py;此处为展示镜像(见 _SCAN_BYPASS_DOMAINS_DISPLAY)。"""
    return {"ok": True, "domains": list(_SCAN_BYPASS_DOMAINS_DISPLAY)}


@router.post("/settings")
async def set_settings(body: SettingsIn, current_user: dict = Depends(get_current_user)):
    """更新 block_action / wfp_enabled / scan_all 等设置。

    写完 DB 递增 rules_version 并调度非阻塞 policy_sync, HTTP 立即返回(<20ms)。
    """
    _require_admin_scope(current_user, "admin required for global netguard settings")
    changed_settings = (
        body.block_action is not None
        or body.block_redirect_url is not None
        or body.block_custom_html is not None
        or body.wfp_enabled is not None
        or body.scan_all is not None
    )

    def _work() -> dict:
        with _conn() as c:
            if body.block_action is not None:
                c.execute(
                    "INSERT INTO settings(k, v) VALUES ('block_action', ?) "
                    "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                    (body.block_action,),
                )
            if body.block_redirect_url is not None:
                c.execute(
                    "INSERT INTO settings(k, v) VALUES ('block_redirect_url', ?) "
                    "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                    (body.block_redirect_url,),
                )
            if body.block_custom_html is not None:
                # 软上限:自定义 HTML 会随每次 sync push 下发给所有设备,过大徒增带宽。
                custom_html = body.block_custom_html[:262144]  # 256KB
                c.execute(
                    "INSERT INTO settings(k, v) VALUES ('block_custom_html', ?) "
                    "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                    (custom_html,),
                )
            if body.wfp_enabled is not None:
                c.execute(
                    "INSERT INTO settings(k, v) VALUES ('wfp_enabled', ?) "
                    "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                    ("1" if body.wfp_enabled else "0",),
                )
            if body.scan_all is not None:
                c.execute(
                    "INSERT INTO settings(k, v) VALUES ('scan_all', ?) "
                    "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                    ("1" if body.scan_all else "0",),
                )
        if changed_settings:
            _bump_rules_version()
        return _get_settings_dict()

    settings = await run_db(_work)
    if changed_settings:
        schedule_policy_sync("netguard")
    return {"ok": True, **settings}


# ---------------------------------------------------------------------------
# 下发 —— 把三层规则合并后 push 到设备
# ---------------------------------------------------------------------------
def _resolve_targets(device_ids: list[str], group_ids: list[int]) -> list[str]:
    targets: list[str] = []
    seen: set[str] = set()
    for d in (device_ids or []):
        did = str(d or "").strip()
        if not did or did in seen:
            continue
        seen.add(did)
        targets.append(did)
    if group_ids:
        for did in get_device_ids_by_group_ids(group_ids):
            s = str(did)
            if s and s not in seen:
                seen.add(s)
                targets.append(s)
    return targets


# 兼容旧测试名
_resolve_target_device_ids = _resolve_targets


def _resolve_enabled(device_id: str, group_id: int | None) -> bool:
    """三层"运行意图"解析:device > group > global,默认 False。

    与三层规则继承同构;任一层缺失就回退到上一层。
    """
    with _conn() as c:
        # device
        row = c.execute(
            "SELECT enabled FROM enable_overrides WHERE layer='device' AND target_id=?",
            (str(device_id or ""),),
        ).fetchone()
        if row is not None:
            return bool(int(row["enabled"]))
        # group
        if group_id is not None:
            row = c.execute(
                "SELECT enabled FROM enable_overrides WHERE layer='group' AND target_id=?",
                (str(int(group_id)),),
            ).fetchone()
            if row is not None:
                return bool(int(row["enabled"]))
        # global
        row = c.execute(
            "SELECT enabled FROM enable_overrides WHERE layer='global' AND target_id=''"
        ).fetchone()
        if row is not None:
            return bool(int(row["enabled"]))
    return False


def _upsert_enable_override(
    layer: str, target_id: str, enabled: bool | None, *, actor: str = ""
) -> None:
    """enabled=None 表示删除(回退到上一层)。"""
    with _conn() as c:
        if enabled is None:
            c.execute(
                "DELETE FROM enable_overrides WHERE layer=? AND target_id=?",
                (layer, str(target_id or "")),
            )
            return
        c.execute(
            "INSERT INTO enable_overrides(layer, target_id, enabled, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(layer, target_id) DO UPDATE SET "
            "enabled=excluded.enabled, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
            (layer, str(target_id or ""), 1 if enabled else 0, _now_iso(), actor),
        )


def _branding_for_push() -> dict:
    return {}


def build_device_config(device_id: str) -> dict:
    """汇总某设备适用的规则 + 设置, 形成客户端 sync 的 payload。"""
    # 教室大屏:不受网络管控。返回"空规则 + 不启用"的禁用配置,
    # 让 sync/全量推送/demote 推给大屏的永远是同一份收敛态。
    from ..db import crud as _crud
    try:
        _is_bigscreen = _crud.is_device_bigscreen(device_id)
    except Exception:
        logger.exception("bigscreen check failed; building normal netguard config")
        _is_bigscreen = False
    if _is_bigscreen:
        settings = _get_settings_dict()
        return {
            "rules_version": settings["rules_version"],
            "block": [], "allow": [], "scan": [],
            "scan_all": False, "keywords": [],
            "block_action": {
                "action": settings["block_action"],
                "redirect_url": settings["block_redirect_url"],
                "custom_html": settings["block_custom_html"],
            },
            "wfp_enabled": False,
            "apply_immediately": False,
        }

    # 查设备所在组
    group_id = None
    try:
        from ..db import get_device
        dev = get_device(device_id)
        if dev is not None:
            gid = getattr(dev, "group_id", None)
            if gid:
                group_id = int(gid)
    except Exception:
        pass

    def _collect(table: str, pattern_col: str, extra_cols: tuple[str, ...] = ()) -> list[dict]:
        out: list[dict] = []
        with _conn() as c:
            # global
            rows = c.execute(
                f"SELECT * FROM {table} WHERE enabled = 1 AND layer = 'global'"
            ).fetchall()
            for r in rows:
                item = {"pattern" if pattern_col == "pattern" else "keyword": r[pattern_col], "source": "global"}
                for col in extra_cols:
                    item[col] = r[col]
                out.append(item)
            # group
            if group_id is not None:
                rows = c.execute(
                    f"SELECT * FROM {table} WHERE enabled = 1 AND layer = 'group' AND target_id = ?",
                    (str(group_id),),
                ).fetchall()
                for r in rows:
                    item = {"pattern" if pattern_col == "pattern" else "keyword": r[pattern_col], "source": "group"}
                    for col in extra_cols:
                        item[col] = r[col]
                    out.append(item)
            # device
            rows = c.execute(
                f"SELECT * FROM {table} WHERE enabled = 1 AND layer = 'device' AND target_id = ?",
                (device_id,),
            ).fetchall()
            for r in rows:
                item = {"pattern" if pattern_col == "pattern" else "keyword": r[pattern_col], "source": "device"}
                for col in extra_cols:
                    item[col] = r[col]
                out.append(item)
        return out

    settings = _get_settings_dict()
    # 附加临时放行(未过期、未撤销、目标匹配)
    allow_rules = _collect("allow_rules", "pattern")
    for ta in _list_active_temp_allow(device_id, group_id):
        allow_rules.append({"pattern": ta["domain"], "source": "temp_allow"})

    # 三层启用意图 → apply_immediately:让 sync 自动达到目标状态
    apply_immediately = _resolve_enabled(device_id, group_id)

    return {
        "rules_version": settings["rules_version"],
        "branding": _branding_for_push(),
        "block": _collect("block_rules", "pattern", extra_cols=("path_prefix",)),
        "allow": allow_rules,
        "scan": _collect("scan_rules", "pattern", extra_cols=("path_prefix",)),
        "scan_all": settings["scan_all"],
        "keywords": _collect("keyword_rules", "keyword", extra_cols=("match_type", "severity", "exclude_words", "threshold")),
        "block_action": {
            "action": settings["block_action"],
            "redirect_url": settings["block_redirect_url"],
            "custom_html": settings["block_custom_html"],
        },
        "wfp_enabled": settings["wfp_enabled"],
        "apply_immediately": apply_immediately,
    }


def _list_active_temp_allow(device_id: str | None, group_id: int | None) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM temp_allow_rules "
            "WHERE expired = 0 AND revoked = 0 AND expires_at > ?",
            (_now_iso(),),
        ).fetchall()
    out = []
    for r in rows:
        try:
            devs = json.loads(r["target_device_ids"] or "[]")
            grps = json.loads(r["target_group_ids"] or "[]")
        except Exception:
            devs, grps = [], []
        if device_id and device_id in devs:
            out.append(dict(r))
            continue
        if group_id is not None and int(group_id) in grps:
            out.append(dict(r))
            continue
        if not devs and not grps:
            # 空目标 = 全部
            out.append(dict(r))
    return out


def _override_apply_immediately(cfg: dict, device_id: str,
                                requested, bigscreen_ids: set) -> None:
    """手动 push 的 apply_immediately 覆盖。

    requested=None → 保持 build_device_config 算出的启用意图(不误关管控);
    大屏设备不受覆盖——保持禁用配置的 apply_immediately=False(大屏不受网络管控)。
    """
    if requested is None:
        return
    if device_id in bigscreen_ids:
        return
    cfg["apply_immediately"] = requested


@router.post("/push")
async def push_rules(body: PushRequest, current_user: dict = Depends(get_current_user)):
    await _require_target_scope(current_user, body.device_ids, body.group_ids)
    targets = await run_db(_resolve_targets, body.device_ids, body.group_ids)
    if not targets:
        return {"ok": True, "results": {}, "note": "no targets", "pushed": _push_summary(None)}

    online_set = set(device_hub.get_online_devices())

    if body.apply_immediately is None:
        # 标准路径: 使用统一非阻塞 policy_sync(按每台设备三层意图 build_device_config, fire-and-forget)
        dispatch = await dispatch_policy_sync_now("netguard", targets)

        def _pick_summary() -> dict | None:
            try:
                from ..db import crud as _crud
                bigscreen_ids = _crud.get_bigscreen_device_ids()
            except Exception:
                bigscreen_ids = set()
            sample_id = next((d for d in targets if d not in bigscreen_ids), targets[0])
            return build_device_config(sample_id)

        summary_cfg = await run_db(_pick_summary)
        results = {
            did: ({"ok": True} if did in online_set else {"ok": True, "queued": True})
            for did in targets
        }
        return {
            "ok": True,
            "notified": dispatch.get("notified", 0),
            "online_count": dispatch.get("online_count", 0),
            "results": results,
            "pushed": _push_summary(summary_cfg),
        }

    # 显式传入 apply_immediately (兼容旧调用):同样走非阻塞 fire-and-forget,
    # 绝不等待 10s ACK,并遵守大屏保护与非大屏摘要选择。
    def _build_all() -> tuple[dict, set]:
        try:
            from ..db import crud as _crud
            bigscreen_ids = _crud.get_bigscreen_device_ids()
        except Exception:
            logger.exception("load bigscreen ids failed; apply_immediately override applies to all targets")
            bigscreen_ids = set()
        out: dict = {}
        for device_id in targets:
            cfg = build_device_config(device_id)
            _override_apply_immediately(cfg, device_id, body.apply_immediately, bigscreen_ids)
            out[device_id] = cfg
        return out, bigscreen_ids

    configs, bigscreen_ids = await run_db(_build_all)
    online_targets = [d for d in targets if d in online_set and configs.get(d) is not None]

    async def _send_one(did: str) -> bool:
        try:
            return bool(await device_hub.send_to_device(did, {
                "type": "sync",
                "module": "netguard",
                "action": "push_rules",
                "data": configs[did],
            }))
        except Exception as exc:
            logger.debug("push_rules fire-and-forget failed device=%s err=%s", did, exc)
            return False

    send_res = await asyncio.gather(*(_send_one(d) for d in online_targets), return_exceptions=True)
    sent_map = {d: (r is True) for d, r in zip(online_targets, send_res)}
    results: dict[str, dict] = {}
    for did in targets:
        if did in sent_map:
            results[did] = {"ok": sent_map[did]}
        else:
            results[did] = {"ok": True, "queued": True}

    sample_id = next((d for d in targets if d not in bigscreen_ids and configs.get(d)), None)
    summary_cfg = configs.get(sample_id) if sample_id else configs.get(targets[0])
    notified = sum(1 for v in sent_map.values() if v)
    return {
        "ok": True,
        "notified": notified,
        "online_count": len(online_targets),
        "results": results,
        "pushed": _push_summary(summary_cfg),
    }


def _push_summary(cfg: dict | None) -> dict:
    """从一份 build_device_config 结果里提炼计数,供前端展示"实际下发了什么"。"""
    if not cfg:
        return {"block": 0, "allow": 0, "scan": 0, "keyword": 0, "rules_version": "", "apply_immediately": None}
    return {
        "block": len(cfg.get("block") or []),
        "allow": len(cfg.get("allow") or []),
        "scan": len(cfg.get("scan") or []),
        "keyword": len(cfg.get("keywords") or []),
        "rules_version": cfg.get("rules_version", ""),
        "apply_immediately": cfg.get("apply_immediately"),
    }


@router.post("/enable")
async def enable_on_devices(body: PushRequest, current_user: dict = Depends(get_current_user)):
    """启用网络管控:按三层语义写入持久化意图,递增版本并调度非阻塞 policy_sync。

    - 无 device_ids/group_ids 或 scope=="global":仅更新 ('global', '', 1),绝不覆盖/污染
      已有的 group/device 覆盖项;所有继承全局的在线设备即时生效。
    - 指定 group_ids:更新 ('group', gid, 1),按每台设备最终解析后的三层配置下发(保留设备级覆盖与大屏豁免)。
    - 指定 device_ids:排除大屏设备后更新 ('device', did, 1),按三层配置下发。
    """
    is_global = (not body.device_ids and not body.group_ids) or body.scope == "global"
    if is_global:
        _require_admin_scope(current_user, "admin required for global netguard target")
    else:
        await _require_target_scope(
            current_user, body.device_ids, body.group_ids, empty_means_global=True,
        )
    actor = current_username(current_user) or "api.enable"

    if is_global:
        def _work_global() -> None:
            _upsert_enable_override("global", "", True, actor=actor)
            _bump_rules_version()

        await run_db(_work_global)
        sched = schedule_policy_sync("netguard")
        return {
            "ok": True,
            "scope": "global",
            "scheduled": bool(sched.get("scheduled")),
            "online_count": int(sched.get("online_count", 0)),
            "results": {},
        }

    def _work_scoped() -> list[str]:
        try:
            from ..db import crud as _crud
            bigscreen_ids = _crud.get_bigscreen_device_ids()
        except Exception:
            bigscreen_ids = set()
        for gid in (body.group_ids or []):
            _upsert_enable_override("group", str(int(gid)), True, actor=actor)
        valid_device_ids: list[str] = []
        for did in (body.device_ids or []):
            did_s = str(did or "").strip()
            if not did_s or did_s in bigscreen_ids:
                continue
            _upsert_enable_override("device", did_s, True, actor=actor)
            valid_device_ids.append(did_s)
        _bump_rules_version()
        return _resolve_targets(valid_device_ids, body.group_ids)

    targets = await run_db(_work_scoped)
    if not targets:
        return {"ok": True, "scheduled": False, "online_count": 0, "results": {}}
    sched = schedule_policy_sync("netguard", targets)
    online_set = set(device_hub.get_online_devices())
    results = {
        did: ({"ok": True} if did in online_set else {"ok": True, "queued": True})
        for did in targets
    }
    return {
        "ok": True,
        "scheduled": bool(sched.get("scheduled")),
        "online_count": int(sched.get("online_count", 0)),
        "results": results,
    }


@router.post("/disable")
async def disable_on_devices(body: PushRequest, current_user: dict = Depends(get_current_user)):
    """禁用网络管控:按三层语义写入持久化意图,递增版本并调度非阻塞 policy_sync。"""
    is_global = (not body.device_ids and not body.group_ids) or body.scope == "global"
    if is_global:
        _require_admin_scope(current_user, "admin required for global netguard target")
    else:
        await _require_target_scope(
            current_user, body.device_ids, body.group_ids, empty_means_global=True,
        )
    actor = current_username(current_user) or "api.disable"

    if is_global:
        def _work_global() -> None:
            _upsert_enable_override("global", "", False, actor=actor)
            _bump_rules_version()

        await run_db(_work_global)
        sched = schedule_policy_sync("netguard")
        return {
            "ok": True,
            "scope": "global",
            "scheduled": bool(sched.get("scheduled")),
            "online_count": int(sched.get("online_count", 0)),
            "results": {},
        }

    def _work_scoped() -> list[str]:
        for gid in (body.group_ids or []):
            _upsert_enable_override("group", str(int(gid)), False, actor=actor)
        for did in (body.device_ids or []):
            did_s = str(did or "").strip()
            if did_s:
                _upsert_enable_override("device", did_s, False, actor=actor)
        _bump_rules_version()
        return _resolve_targets(body.device_ids, body.group_ids)

    targets = await run_db(_work_scoped)
    if not targets:
        return {"ok": True, "scheduled": False, "online_count": 0, "results": {}}
    sched = schedule_policy_sync("netguard", targets)
    online_set = set(device_hub.get_online_devices())
    results = {
        did: ({"ok": True} if did in online_set else {"ok": True, "queued": True})
        for did in targets
    }
    return {
        "ok": True,
        "scheduled": bool(sched.get("scheduled")),
        "online_count": int(sched.get("online_count", 0)),
        "results": results,
    }


@router.get("/browser-games")
def get_browser_games():
    """读取全局浏览器内置小游戏禁用策略（Edge 冲浪 / Chrome 恐龙）。"""
    from ..db.crud import get_browser_games_policy
    return {"ok": True, "policy": get_browser_games_policy()}


@router.post("/browser-games")
async def set_browser_games(body: BrowserGamesIn, current_user: dict = Depends(get_current_user)):
    """保存全局浏览器小游戏禁用策略并下发到所有在线设备。
    True=禁用对应游戏（写 HKLM 组策略 DWORD=0），False=恢复默认。重启浏览器后生效；
    离线设备靠 syspolicy.browser_games sync provider 在重连时补发。"""
    _require_admin_scope(current_user, "admin required for global browser policy")
    from ..db.crud import set_browser_games_policy, get_all_device_ids
    policy = {"edge_surf": bool(body.edge_surf), "chrome_dino": bool(body.chrome_dino)}
    set_browser_games_policy(policy)

    targets = _online_subset(list(get_all_device_ids() or []))
    res = {}
    if targets:
        res = await batch_send_command_nowait_or_enqueue(
            targets, "syspolicy", "browser_games_apply", policy,
        )
    return {"ok": True, "policy": policy, "results": res}


@router.get("/enable-overrides")
def list_enable_overrides():
    """返回三层启用意图的当前快照,供 Web Settings 页渲染。"""
    with _conn() as c:
        rows = c.execute(
            "SELECT layer, target_id, enabled, updated_at, updated_by FROM enable_overrides ORDER BY layer, target_id"
        ).fetchall()
    items = [dict(r) for r in rows]
    for it in items:
        it["enabled"] = bool(int(it["enabled"]))
    # 派生:全局值(默认 false)
    global_enabled = next(
        (it["enabled"] for it in items if it["layer"] == "global" and it["target_id"] == ""),
        False,
    )
    return {"ok": True, "global_enabled": global_enabled, "overrides": items}


@router.post("/enable-overrides")
async def set_enable_override(body: EnableOverrideIn, current_user: dict = Depends(get_current_user)):
    """写/删一条启用意图。enabled=null 表示清除该层(回退到上一层), 写完立即非阻塞下发。"""
    await _require_layer_scope(current_user, body.layer, body.target_id)
    actor = current_username(current_user) or "api.override"

    def _work() -> list[str] | None:
        _upsert_enable_override(body.layer, body.target_id, body.enabled, actor=actor)
        _bump_rules_version()
        if body.layer == "device":
            tid = str(body.target_id or "").strip()
            return [tid] if tid else []
        if body.layer == "group":
            try:
                gid = int(str(body.target_id or "").strip())
            except ValueError:
                return []
            return _resolve_targets([], [gid])
        return None

    targets = await run_db(_work)
    sched = schedule_policy_sync("netguard", targets)
    return {
        "ok": True,
        "scheduled": bool(sched.get("scheduled")),
        "online_count": int(sched.get("online_count", 0)),
    }


@router.post("/enable-overrides/reset")
async def reset_enable_overrides(
    body: EnableOverrideResetIn | None = None,
    current_user: dict = Depends(get_current_user),
):
    """一键清除分组/设备级启用意图覆盖(绝不触碰 global 开关), 使设备回归继承链并即时下发。"""
    req = body or EnableOverrideResetIn()
    if req.targets:
        for t in req.targets:
            await _require_layer_scope(current_user, t.layer, t.target_id)
    else:
        _require_admin_scope(current_user, "admin required to reset all netguard overrides")

    def _work() -> tuple[int, list[str] | None]:
        cleared = 0
        sync_targets: list[str] | None = None
        with _conn() as c:
            if req.targets:
                dev_ids: list[str] = []
                grp_ids: list[int] = []
                for t in req.targets:
                    tid = str(t.target_id or "").strip()
                    if not tid or t.layer not in ("group", "device"):
                        continue
                    cur = c.execute(
                        "DELETE FROM enable_overrides WHERE layer = ? AND target_id = ?",
                        (t.layer, tid),
                    )
                    cleared += int(cur.rowcount or 0)
                    if t.layer == "device":
                        dev_ids.append(tid)
                    elif t.layer == "group":
                        try:
                            grp_ids.append(int(tid))
                        except ValueError:
                            pass
                sync_targets = _resolve_targets(dev_ids, grp_ids)
            else:
                if req.scope == "groups":
                    cur = c.execute("DELETE FROM enable_overrides WHERE layer = 'group'")
                elif req.scope == "devices":
                    cur = c.execute("DELETE FROM enable_overrides WHERE layer = 'device'")
                else:
                    cur = c.execute("DELETE FROM enable_overrides WHERE layer IN ('group', 'device')")
                cleared = int(cur.rowcount or 0)
                sync_targets = None
        _bump_rules_version()
        return cleared, sync_targets

    cleared, sync_targets = await run_db(_work)
    schedule_policy_sync("netguard", sync_targets)
    return {"ok": True, "cleared": cleared}


def _build_effective_device_config(device_id: str) -> dict:
    """构建某设备三层合并后的完整有效规则预览(含来源层/开关来源/大屏状态)。"""
    from ..db import crud as _crud
    try:
        is_bigscreen = bool(_crud.is_device_bigscreen(device_id))
    except Exception:
        is_bigscreen = False

    group_id: int | None = None
    try:
        dev = get_device(device_id)
        if dev is not None:
            gid = getattr(dev, "group_id", None)
            if gid:
                group_id = int(gid)
    except Exception:
        pass

    settings = _get_settings_dict()

    if is_bigscreen:
        return {
            "device_id": device_id,
            "group_id": group_id,
            "is_bigscreen": True,
            "enabled": False,
            "enable_source": "bigscreen",
            "rules_version": settings["rules_version"],
            "block_rules": [],
            "allow_rules": [],
            "scan_rules": [],
            "keyword_rules": [],
            "temp_allow": [],
            "settings": settings,
        }

    # 解析启用意图及命中层
    enabled = False
    enable_source = "global"
    with _conn() as c:
        r_dev = c.execute(
            "SELECT enabled FROM enable_overrides WHERE layer='device' AND target_id=?",
            (device_id,),
        ).fetchone()
        if r_dev is not None:
            enabled = bool(int(r_dev["enabled"]))
            enable_source = "device"
        else:
            r_grp = None
            if group_id is not None:
                r_grp = c.execute(
                    "SELECT enabled FROM enable_overrides WHERE layer='group' AND target_id=?",
                    (str(group_id),),
                ).fetchone()
            if r_grp is not None:
                enabled = bool(int(r_grp["enabled"]))
                enable_source = "group"
            else:
                r_glb = c.execute(
                    "SELECT enabled FROM enable_overrides WHERE layer='global' AND target_id=''"
                ).fetchone()
                enabled = bool(int(r_glb["enabled"])) if r_glb is not None else False
                enable_source = "global"

        def _collect_detailed(table: str, fields: tuple[str, ...]) -> list[dict]:
            out: list[dict] = []
            queries: list[tuple[str, tuple]] = [
                (f"SELECT * FROM {table} WHERE enabled = 1 AND layer = 'global' ORDER BY id DESC", ()),
            ]
            if group_id is not None:
                queries.append((
                    f"SELECT * FROM {table} WHERE enabled = 1 AND layer = 'group' AND target_id = ? ORDER BY id DESC",
                    (str(group_id),),
                ))
            queries.append((
                f"SELECT * FROM {table} WHERE enabled = 1 AND layer = 'device' AND target_id = ? ORDER BY id DESC",
                (device_id,),
            ))
            for sql, params in queries:
                for row in c.execute(sql, params).fetchall():
                    item = {
                        "id": int(row["id"]),
                        "layer": str(row["layer"] or "global"),
                        "target_id": str(row["target_id"] or ""),
                        "note": str(row["note"] or ""),
                    }
                    for col in fields:
                        item[col] = row[col]
                    out.append(item)
            return out

        block_rules = _collect_detailed("block_rules", ("pattern", "path_prefix"))
        allow_rules = _collect_detailed("allow_rules", ("pattern",))
        scan_rules = _collect_detailed("scan_rules", ("pattern", "path_prefix"))
        keyword_rules = _collect_detailed("keyword_rules", ("keyword", "match_type", "severity", "exclude_words", "threshold"))

    temp_allow = [
        {
            "id": int(ta["id"]),
            "domain": ta["domain"],
            "expires_at": ta.get("expires_at", ""),
            "reason": ta.get("reason", ""),
        }
        for ta in _list_active_temp_allow(device_id, group_id)
    ]

    return {
        "device_id": device_id,
        "group_id": group_id,
        "is_bigscreen": False,
        "enabled": enabled,
        "enable_source": enable_source,
        "rules_version": settings["rules_version"],
        "block_rules": block_rules,
        "allow_rules": allow_rules,
        "scan_rules": scan_rules,
        "keyword_rules": keyword_rules,
        "temp_allow": temp_allow,
        "settings": settings,
    }


@router.get("/effective")
async def get_effective_netguard(
    device_id: str = Query(..., min_length=1),
    current_user: dict = Depends(get_current_user),
):
    """返回指定设备三层合并后的有效网络管控配置(含规则来源、开关来源与大屏豁免状态)。"""
    await assert_device_scope(current_user, device_ids=[device_id])
    cfg = await run_db(_build_effective_device_config, device_id)
    return {"ok": True, "config": cfg}


@router.get("/device/{device_id}/effective-enabled")
async def device_effective_enabled(
    device_id: str,
    current_user: dict = Depends(get_current_user),
):
    """诊断用:返回某设备最终生效的 enabled 值 + 继承链。"""
    await assert_device_scope(current_user, device_ids=[device_id])
    group_id = None
    try:
        from ..db import get_device
        dev = get_device(device_id)
        if dev is not None:
            gid = getattr(dev, "group_id", None)
            if gid:
                group_id = int(gid)
    except Exception:
        pass
    chain: list[dict] = []
    with _conn() as c:
        for layer, tid in (("device", device_id), ("group", str(group_id) if group_id else ""), ("global", "")):
            if layer == "group" and not tid:
                continue
            r = c.execute(
                "SELECT enabled FROM enable_overrides WHERE layer=? AND target_id=?",
                (layer, tid),
            ).fetchone()
            chain.append({
                "layer": layer,
                "target_id": tid,
                "set": r is not None,
                "value": bool(int(r["enabled"])) if r is not None else None,
            })
    return {
        "ok": True,
        "device_id": device_id,
        "group_id": group_id,
        "effective": _resolve_enabled(device_id, group_id),
        "chain": chain,
    }


# ---------------------------------------------------------------------------
# 统计 / 审计日志(转发到设备本地)
# ---------------------------------------------------------------------------
@router.get("/device/{device_id}/status")
async def device_status(device_id: str, current_user: dict = Depends(get_current_user)):
    await assert_device_scope(current_user, device_ids=[device_id])
    res = await send_command_to_device(device_id, "netguard", "status", {}, timeout=5)
    return {"ok": True, "status": res}


@router.get("/device/{device_id}/diagnostics")
async def device_diagnostics(device_id: str, current_user: dict = Depends(get_current_user)):
    """返回客户端 NetGuard 的完整诊断:子系统状态 + 端口占用 + CA 信任 + 系统 DNS/代理。

    比 ``/status`` 慢(客户端会跑 netstat / certutil / netsh),只在 Web 端"诊断"面板按需调用。
    """
    await assert_device_scope(current_user, device_ids=[device_id])
    res = await send_command_to_device(
        device_id, "netguard", "diagnostics", {}, timeout=15,
    )
    return {"ok": True, "diagnostics": res}


@router.post("/device/{device_id}/self-test")
async def device_self_test(device_id: str, current_user: dict = Depends(get_current_user)):
    """触发客户端一键自检, 返回结构化诊断报告。

    多角度 DNS + HTTP/HTTPS 探测,DNS 异常时每项可跑满各自超时,整体最坏约 60s,
    故命令超时给 90s(以前 30s 在 DNS 慢时会"拿不到结果")。
    """
    await assert_device_scope(current_user, device_ids=[device_id])
    res = await send_command_to_device(
        device_id, "netguard", "self_test", {}, timeout=90,
    )
    return {"ok": True, "report": res}


@router.get("/device/{device_id}/stats/summary")
async def device_stats_summary(
    device_id: str,
    since_hours: int = Query(24, ge=1, le=720),
    current_user: dict = Depends(get_current_user),
):
    await assert_device_scope(current_user, device_ids=[device_id])
    res = await send_command_to_device(
        device_id, "netguard", "stats_summary", {"since_hours": since_hours}, timeout=8,
    )
    return {"ok": True, "result": res}


@router.get("/device/{device_id}/stats/top-domains")
async def device_stats_top(
    device_id: str,
    since_hours: int = Query(24, ge=1, le=720),
    limit: int = Query(20, ge=1, le=200),
    blocked_only: bool = Query(False),
    current_user: dict = Depends(get_current_user),
):
    await assert_device_scope(current_user, device_ids=[device_id])
    res = await send_command_to_device(
        device_id, "netguard", "stats_top_domains",
        {"since_hours": since_hours, "limit": limit, "blocked_only": blocked_only},
        timeout=8,
    )
    return {"ok": True, "result": res}


@router.get("/device/{device_id}/audit-log")
async def device_audit_log(
    device_id: str,
    limit: int = Query(200, ge=1, le=5000),
    kind: str | None = Query(None),
    blocked_only: bool = Query(False),
    current_user: dict = Depends(get_current_user),
):
    await assert_device_scope(current_user, device_ids=[device_id])
    res = await send_command_to_device(
        device_id, "netguard", "audit_query",
        {"limit": limit, "kind": kind, "blocked_only": blocked_only},
        timeout=10,
    )
    return {"ok": True, "result": res}


# ---------------------------------------------------------------------------
# 服务端缓存的审计日志 + 统计（客户端增量自动上报，离线也可查，不卡客户端）
# ---------------------------------------------------------------------------
def _visible_device_ids(current_user: dict):
    """返回当前用户可见设备 id 白名单：admin → None(不过滤)；teacher → 其班级下设备列表。

    teacher 无可见设备时返回空列表（下游 CRUD 据此返回空结果）。
    """
    if is_admin(current_user):
        return None
    from ..db.crud import get_user_by_username, list_devices_for_teacher
    try:
        u = get_user_by_username(current_username(current_user))
        uid = int(u.id) if u is not None else None
    except Exception:
        uid = None
    if uid is None:
        return []
    return list(list_devices_for_teacher(uid) or [])


def _since_iso(since_hours: int) -> str:
    """把"最近 N 小时"换算成与客户端 ts 同格式（本地时区 ISO）的下界。"""
    dt = datetime.now() - timedelta(hours=max(1, int(since_hours)))
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


@router.get("/audit/logs", dependencies=[Depends(require_feature("netguard"))])
async def cached_audit_logs(
    device_id: str = Query("", description="留空=全部可见设备"),
    log_type: str = Query("", description="dns / proxy"),
    blocked_only: bool = Query(False),
    domain: str = Query(""),
    since_hours: int = Query(0, ge=0, le=8760, description="0=不限时间"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    """从服务端缓存查询审计日志（客户端自动上报，不依赖设备在线）。"""
    visible = _visible_device_ids(current_user)
    if device_id and visible is not None and device_id not in visible:
        raise HTTPException(403, detail="无权查看该设备")
    start_time = _since_iso(since_hours) if since_hours else ""
    rows = await asyncio.to_thread(
        query_client_audit_logs,
        device_id=device_id,
        log_type=log_type,
        blocked_only=blocked_only,
        domain=domain,
        start_time=start_time,
        limit=limit,
        offset=offset,
        device_ids=None if device_id else visible,
    )
    return {"ok": True, "logs": rows, "count": len(rows)}


@router.get("/stats/overview", dependencies=[Depends(require_feature("netguard"))])
async def cached_stats_overview(
    device_id: str = Query(""),
    since_hours: int = Query(24, ge=1, le=8760),
    current_user: dict = Depends(get_current_user),
):
    visible = _visible_device_ids(current_user)
    if device_id and visible is not None and device_id not in visible:
        raise HTTPException(403, detail="无权查看该设备")
    ids = [device_id] if device_id else visible
    summary = await asyncio.to_thread(
        netguard_audit_overview, _since_iso(since_hours), ids,
    )
    # 在线设备数（参考值）
    try:
        online = set(device_hub.get_online_devices())
        if ids is not None:
            online = online & set(ids)
        summary["online_devices"] = len(online)
    except Exception:
        summary["online_devices"] = 0
    return {"ok": True, **summary}


@router.get("/stats/top-domains", dependencies=[Depends(require_feature("netguard"))])
async def cached_stats_top_domains(
    device_id: str = Query(""),
    since_hours: int = Query(24, ge=1, le=8760),
    limit: int = Query(20, ge=1, le=200),
    blocked_only: bool = Query(False),
    current_user: dict = Depends(get_current_user),
):
    visible = _visible_device_ids(current_user)
    if device_id and visible is not None and device_id not in visible:
        raise HTTPException(403, detail="无权查看该设备")
    ids = [device_id] if device_id else visible
    domains = await asyncio.to_thread(
        netguard_audit_top_domains, _since_iso(since_hours), ids, limit, blocked_only,
    )
    return {"ok": True, "domains": domains}


@router.get("/stats/timeseries", dependencies=[Depends(require_feature("netguard"))])
async def cached_stats_timeseries(
    device_id: str = Query(""),
    since_hours: int = Query(24, ge=1, le=8760),
    bucket: Literal["hour", "day"] = Query("hour"),
    current_user: dict = Depends(get_current_user),
):
    visible = _visible_device_ids(current_user)
    if device_id and visible is not None and device_id not in visible:
        raise HTTPException(403, detail="无权查看该设备")
    ids = [device_id] if device_id else visible
    series = await asyncio.to_thread(
        netguard_audit_timeseries, _since_iso(since_hours), ids, bucket,
    )
    return {"ok": True, "series": series}


@router.get("/stats/by-device", dependencies=[Depends(require_feature("netguard"))])
async def cached_stats_by_device(
    since_hours: int = Query(24, ge=1, le=8760),
    limit: int = Query(50, ge=1, le=500),
    current_user: dict = Depends(get_current_user),
):
    visible = _visible_device_ids(current_user)
    rows = await asyncio.to_thread(
        netguard_audit_by_device, _since_iso(since_hours), visible, limit,
    )
    # 附设备名（从在线/设备表）
    try:
        from ..db import get_device
        for r in rows:
            try:
                d = get_device(r["device_id"])
                r["device_name"] = (d.get("name") if isinstance(d, dict) else getattr(d, "name", "")) or r["device_id"]
            except Exception:
                r["device_name"] = r["device_id"]
    except Exception:
        for r in rows:
            r["device_name"] = r["device_id"]
    return {"ok": True, "devices": rows}


# ---------------------------------------------------------------------------
# 临时放行
# ---------------------------------------------------------------------------
def _temp_allow_push_targets(targets: list[str]) -> list[str]:
    """临时放行的下推目标:指定了设备/分组就推给它们;**空目标 = 对所有设备生效**,
    此时取所有设备——否则"对全部临时放行"创建后要等设备重连才生效(_list_active_temp_allow
    的'空目标=全部'语义只在重连补同步时才被读到)。这是"临时放行创建后仍被拦截"的根因。"""
    if targets:
        return targets
    try:
        from ..db.crud import get_all_device_ids
        return list(get_all_device_ids() or [])
    except Exception:
        return []


def _online_subset(device_ids: list[str]) -> list[str]:
    """只保留当前在线的设备。离线设备靠重连 auto_sync 补,不必在请求里等它们——
    sync_config_to_device 对在线但无响应的设备会等满 30s,逐台串等会把请求拖到前端超时。"""
    try:
        online = set(device_hub.get_online_devices())
    except Exception:
        return list(device_ids)
    return [d for d in device_ids if d in online]


async def _push_temp_allow_async(device_ids: list[str]) -> None:
    """后台非阻塞 fire-and-forget 下发最新 netguard 配置(不覆盖 apply_immediately)。"""
    await dispatch_policy_sync_now("netguard", device_ids)


@router.post("/temp-allow")
async def create_temp_allow(
    body: TempAllowIn,
    background: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
):
    await _require_target_scope(
        current_user, body.device_ids, body.group_ids, empty_means_global=True,
    )
    actor = str(current_user.get("sub", "") or "")

    def _work() -> tuple[int, list[str]]:
        targets = _resolve_targets(body.device_ids, body.group_ids)
        now = datetime.now(timezone.utc).astimezone()
        expires = now + timedelta(minutes=int(body.duration_minutes))
        with _conn() as c:
            cur = c.execute(
                "INSERT INTO temp_allow_rules("
                "domain, reason, target_device_ids, target_group_ids, "
                "duration_minutes, created_by, created_at, expires_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    body.domain.strip(), body.reason, json.dumps(targets),
                    json.dumps(body.group_ids), body.duration_minutes, actor,
                    now.isoformat(timespec="seconds"),
                    expires.isoformat(timespec="seconds"),
                ),
            )
            rule_id = int(cur.lastrowid)
        _bump_rules_version()
        return rule_id, targets

    rule_id, targets = await run_db(_work)
    _ = background
    schedule_policy_sync("netguard", targets or None)
    return {"ok": True, "id": rule_id}


@router.get("/temp-allow")
def list_temp_allow():
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM temp_allow_rules ORDER BY id DESC LIMIT 500"
        ).fetchall()
    return {"ok": True, "rules": [dict(r) for r in rows]}


@router.delete("/temp-allow/{rule_id}")
async def revoke_temp_allow(
    rule_id: int,
    background: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
):
    def _load() -> dict | None:
        with _conn() as c:
            r = c.execute("SELECT * FROM temp_allow_rules WHERE id = ?", (rule_id,)).fetchone()
            return dict(r) if r is not None else None

    row = await run_db(_load)
    if not row:
        raise HTTPException(404, detail="not found")
    try:
        devs_for_scope = json.loads(row["target_device_ids"] or "[]")
    except Exception:
        devs_for_scope = []
    try:
        grps_for_scope = json.loads(row["target_group_ids"] or "[]")
    except Exception:
        grps_for_scope = []
    await _require_target_scope(
        current_user, devs_for_scope, grps_for_scope, empty_means_global=True,
    )

    def _delete_work() -> tuple[bool, list[str]]:
        with _conn() as c:
            r = c.execute("SELECT * FROM temp_allow_rules WHERE id = ?", (rule_id,)).fetchone()
            if not r:
                raise HTTPException(404, detail="not found")
            was_active = int(r["expired"] or 0) == 0 and int(r["revoked"] or 0) == 0
            try:
                devs = json.loads(r["target_device_ids"] or "[]")
            except Exception:
                devs = []
            try:
                grps = json.loads(r["target_group_ids"] or "[]")
            except Exception:
                grps = []
            c.execute("DELETE FROM temp_allow_rules WHERE id = ?", (rule_id,))
        targets = _resolve_targets(devs, grps) if (devs or grps) else []
        if was_active:
            _bump_rules_version()
        return was_active, targets

    was_active, targets = await run_db(_delete_work)
    _ = background
    if was_active:
        schedule_policy_sync("netguard", targets or None)
    return {"ok": True}


def _expire_temp_allow_task() -> int:
    """由定时任务调用, 标记到期的 temp_allow。返回标记了多少条。"""
    now = _now_iso()
    with _conn() as c:
        cur = c.execute(
            "UPDATE temp_allow_rules SET expired = 1 "
            "WHERE expired = 0 AND revoked = 0 AND expires_at <= ?",
            (now,),
        )
        expired = int(cur.rowcount or 0)
    if expired > 0:
        _bump_rules_version()
    return expired

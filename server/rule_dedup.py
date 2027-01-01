"""规则查重共享助手 —— 统一 409 载荷与三层继承链判定。

三大管控（网络/应用/文件）的 create/update 端点在写库前调用 enforce_no_duplicate：
- 同作用域完全重复 → 409 code=duplicate（无视 force——同作用域加一模一样的规则永远无意义）；
- 同一继承链其他层重复 → 409 code=cross_layer_duplicate（force=True 跳过，前端确认后重试）；
- 兄弟作用域（班级A vs 班级B）永不命中。

行字典须含 id/layer/target_id/enabled 键；note/created_by/created_at 可缺省。
前端契约见 web/src/utils/ruleDedup.ts。
"""
from __future__ import annotations

from typing import Callable, Optional

from fastapi import HTTPException

_LAYER_ORDER = {"global": 0, "group": 1, "device": 2}


def make_existing_entry(kind: str, row: dict, text: str, include_note: bool) -> dict:
    """把一条规则行转成 409 载荷里的 existing 条目。include_note=False 用于 teacher 脱敏。"""
    return {
        "id": int(row["id"]),
        "kind": kind,
        "layer": str(row.get("layer") or "global"),
        "target_id": str(row.get("target_id") or ""),
        "text": text,
        "enabled": int(row.get("enabled") or 0),
        "note": str(row.get("note") or "") if include_note else "",
        "created_by": str(row.get("created_by") or ""),
        "created_at": str(row.get("created_at") or ""),
    }


def filter_inheritance_chain(
    layer: str,
    target_id: str,
    rows: list[dict],
    *,
    group_device_ids: Callable[[int], set],
    device_group_id: Callable[[str], Optional[str]],
) -> list[dict]:
    """返回与 (layer, target_id) 同一继承链上的行（不含同作用域本身），按 全局→班级→设备 排序。

    group_device_ids(gid) -> 该班级下全部 device_id 集合；
    device_group_id(did) -> 设备所属班级 id 字符串（无班级返回 None）。
    """
    tid = str(target_id or "")
    out: list[dict] = []
    if layer == "global":
        out = [r for r in rows if str(r.get("layer") or "global") in ("group", "device")]
    elif layer == "group":
        try:
            gid_int = int(tid)
        except (TypeError, ValueError):
            gid_int = None
        devs = {str(d) for d in group_device_ids(gid_int)} if gid_int is not None else set()
        for r in rows:
            rl = str(r.get("layer") or "global")
            if rl == "global":
                out.append(r)
            elif rl == "device" and str(r.get("target_id") or "") in devs:
                out.append(r)
    elif layer == "device":
        gid = device_group_id(tid)
        for r in rows:
            rl = str(r.get("layer") or "global")
            if rl == "global":
                out.append(r)
            elif rl == "group" and gid is not None and str(r.get("target_id") or "") == str(gid):
                out.append(r)
    out.sort(key=lambda r: _LAYER_ORDER.get(str(r.get("layer") or "global"), 9))
    return out


def enforce_no_duplicate(
    *,
    kind: str,
    rows: list[dict],
    layer: str,
    target_id: str,
    force: bool,
    include_note: bool,
    text_of: Callable[[dict], str],
    group_device_ids: Callable[[int], set],
    device_group_id: Callable[[str], Optional[str]],
) -> None:
    """rows = 与新规则「身份相同」的全部已有行（调用方按各自归一化查出；编辑时须排除自身 id）。"""
    if not rows:
        return
    tid = str(target_id or "")
    same = [
        r for r in rows
        if str(r.get("layer") or "global") == layer
        and str(r.get("target_id") or "") == tid
    ]
    if same:
        raise HTTPException(409, detail={
            "code": "duplicate",
            "message": "同作用域已有相同规则",
            "existing": [make_existing_entry(kind, r, text_of(r), include_note)
                         for r in same[:1]],
        })
    if force:
        return
    chain = filter_inheritance_chain(
        layer, tid, rows,
        group_device_ids=group_device_ids, device_group_id=device_group_id)
    if chain:
        raise HTTPException(409, detail={
            "code": "cross_layer_duplicate",
            "message": "同一继承链的其他层已有相同规则",
            "existing": [make_existing_entry(kind, r, text_of(r), include_note)
                         for r in chain],
        })

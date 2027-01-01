"""Shared random-pick round decisions; no database or transport effects."""
import json
import random
from typing import List

PICK_ERROR_MESSAGES = {
    'random_pick_waiting_offline':'本轮剩余学生当前都不在线，轮次已保留；等其重新上线后可继续抽',
    'random_pick_no_candidates':'本轮没有可抽的学生',
    'random_pick_designated_unavailable':'指定学生不在本轮可抽范围内（可能已在本轮抽过或当前离线）',
}

def _json_str_list(raw: object) -> List[str]:
    """JSON 数组文本（或已是列表）→ 去重 str 列表；解析失败 → []。"""
    if isinstance(raw, list):
        items = raw
    else:
        try:
            items = json.loads(str(raw or "[]"))
        except (ValueError, TypeError):
            return []
    out: List[str] = []
    seen = set()
    for v in items if isinstance(items, list) else []:
        s = str(v or "").strip()
        if not s or s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


def _decide_random_pick_round(round_no: int, pool: List[str], picked: List[str], online: List[str]) -> dict:
    """随机选人「一轮制」纯决策（可单测，不碰 DB/IO）。

    语义：一轮的花名册（pool）在轮首固定；已抽中（picked）本轮不再参与。
    - 名单抽完 → 自动以当前在线目标开新一轮（reset='exhausted'）；
    - 剩余人选全离线 → **保留本轮等待回归**（reset='waiting_offline'，
      不清 picked）——学生临时掉线不能让老师丢掉整轮进度；
    - 无进行中一轮（首次发起）→ 以当前在线目标建轮。

    返回 {round_no, pool, picked, draw_pool, reset, reset_reason}：
    - draw_pool   本次可抽的 device_id 集合（未抽中且在线；waiting_offline 时为空 → 报错）
    - reset       本次触发了新一轮开启（WebUI 据此提示教师）
    - reset_reason '' | 'exhausted' | 'waiting_offline'
    """
    online_list = _json_str_list(online)
    online_set = set(online_list)
    pool_list = _json_str_list(pool)
    picked_list = _json_str_list(picked)
    picked_set = set(picked_list)
    try:
        round_no = int(round_no)
    except (ValueError, TypeError):
        round_no = 1
    if round_no < 1:
        round_no = 1

    draw_pool = [d for d in pool_list if d not in picked_set and d in online_set]
    remaining = [d for d in pool_list if d not in picked_set]

    reset_reason = ""
    if not draw_pool:
        if not pool_list:
            # 首次发起：以当前在线目标建轮
            pool_list = list(online_list)
            draw_pool = list(online_list)
        elif remaining:
            # 剩余人选全离线：保留本轮（不清 picked），等离线者回来继续
            reset_reason = "waiting_offline"
        else:
            # 名单抽完 → 开新一轮
            reset_reason = "exhausted"
            round_no += 1
            pool_list = list(online_list)
            picked_list = []
            draw_pool = list(online_list)

    return {
        "round_no": round_no,
        "pool": pool_list,
        "picked": picked_list,
        "draw_pool": draw_pool,
        "reset": reset_reason == "exhausted",
        "reset_reason": reset_reason,
    }


def select_draw(row, online, pick_count, *, new_round=False, designated=None):
    if new_round:
        info = _decide_random_pick_round(int((row or {}).get('round_no', 0)) + 1, [], [], online)
    elif row:
        info = _decide_random_pick_round(row.get('round_no', 1), _json_str_list(row.get('pool_json')), _json_str_list(row.get('picked_json')), online)
    else:
        info = _decide_random_pick_round(1, [], [], online)
    if not info['draw_pool']:
        raise ValueError('random_pick_waiting_offline' if info['reset_reason'] == 'waiting_offline' else 'random_pick_no_candidates')
    if designated:
        draw_ids = [d for d in designated if d in set(info['draw_pool'])][:pick_count]
        if not draw_ids:
            raise ValueError('random_pick_designated_unavailable')
    else:
        draw_ids = random.sample(info['draw_pool'], min(pick_count, len(info['draw_pool'])))
    picked_after = info['picked'] + [d for d in draw_ids if d not in set(info['picked'])]
    return {'info':info, 'draw_ids':draw_ids, 'picked_after':picked_after}

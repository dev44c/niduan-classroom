"""NetGuard v2 客户端模块 —— 对接 ConnectorHub

支持的命令/同步
---------------
command:
  - enable                 启用所有防护
  - disable                停用所有防护
  - set_block_action       设置拦截动作(close_tab/close_browser/show_page/redirect)
  - status                 查询状态
  - test_resolve           测试 DNS(用于诊断)
sync:
  - push_rules / push      服务端下发整批规则 (含版本号 + apply_immediately 意图)。
                           push_rules=重连 sync provider;push=实时 batch_sync_config。两者都接。

启用意图持久化
--------------
本地 settings 表存一个 ``apply_intent`` key(``"on"|"off"``):
- 每次 sync 收到 ``apply_immediately`` 时覆盖该值
- 模块 __init__ 时若发现 ``apply_intent="on"`` 就在后台线程 enable
这样实现"开机/重连自动续启",即使服务端暂时不可达也能恢复上次状态。
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Optional

from netguard.runtime import get_runtime
from netguard import db as ng_db
from netguard.config import BlockAction

from .base import BaseClientModule
from . import netguard_native_client

logger = logging.getLogger("client.modules.netguard")

_INTENT_KEY = "apply_intent"
_INTENT_WFP_KEY = "apply_intent_wfp"

# 审计增量上报
_AUDIT_WATERMARK_KEY = "audit_report_watermark"   # 已上报到服务端的最大 audit_log.id
_REPORT_INTERVAL_SEC = 60                          # 上报周期
_REPORT_BATCH = 500                                # 单批最多行数(与服务端落库上限一致)
_REPORT_MAX_BATCHES_PER_CYCLE = 20                 # 单周期最多排空 20 批(1万行),防积压


class NetGuardClientModule(BaseClientModule):
    name = "netguard"

    def __init__(self) -> None:
        super().__init__()
        self._runtime = self._create_runtime()
        # 确保数据库已建(也触发 ensure_dirs)
        ng_db.init_db()
        try:
            self._last_applied_version: str = str(ng_db.get_setting("rules_version", "") or "").strip()
        except Exception:
            self._last_applied_version = ""
        self._auto_restore_intent()
        # 审计增量上报
        self._event_reporter: Optional[Callable[[dict], Any]] = None
        self._reporter_stop = threading.Event()
        self._reporter_thread: Optional[threading.Thread] = None

    @staticmethod
    def _create_runtime() -> Any:
        if netguard_native_client.is_available():
            try:
                return netguard_native_client.get_native_runtime()
            except Exception as exc:
                logger.warning("init native netguard runtime failed, fallback to Python: %r", exc)
        return get_runtime()

    def get_applied_version(self) -> str:
        """返回客户端本地已生效的 NetGuard 规则版本,供心跳自愈比对。"""
        ver = str(getattr(self, "_last_applied_version", "") or "").strip()
        if ver:
            return ver
        try:
            return str(ng_db.get_setting("rules_version", "") or "").strip()
        except Exception:
            return ""

    # ------------------------------------------------------------------
    # 审计日志增量上报(自动上报 → 服务端缓存,WebUI 离线可查、不卡客户端)
    # ------------------------------------------------------------------
    def set_event_reporter(self, fn: Callable[[dict], Any]) -> None:
        """注入事件上报回调(通常为 hub.send_sync,走 outbox,断网缓存、联网补发)。

        首次注入即启动后台上报线程。
        """
        self._event_reporter = fn
        if self._reporter_thread is None or not self._reporter_thread.is_alive():
            self._reporter_stop.clear()
            self._reporter_thread = threading.Thread(
                target=self._audit_reporter_loop,
                name="netguard-audit-reporter",
                daemon=True,
            )
            self._reporter_thread.start()

    def stop_audit_reporter(self) -> None:
        self._reporter_stop.set()

    def _audit_reporter_loop(self) -> None:
        """周期性把 netguard 本地 audit_log 的新增行批量上报到服务端。"""
        # 启动后稍等,让连接器先建立(避免首批全进 outbox 也无妨,这里仅为减少冷启抖动)
        if self._reporter_stop.wait(15):
            return
        while not self._reporter_stop.is_set():
            try:
                self._report_audit_once()
            except Exception:
                logger.exception("netguard audit report cycle failed")
            self._reporter_stop.wait(_REPORT_INTERVAL_SEC)

    def _report_audit_once(self) -> None:
        reporter = self._event_reporter
        if reporter is None:
            return
        try:
            watermark = int(ng_db.get_setting(_AUDIT_WATERMARK_KEY, "0") or "0")
        except Exception:
            watermark = 0
        for _ in range(_REPORT_MAX_BATCHES_PER_CYCLE):
            if self._reporter_stop.is_set():
                return
            try:
                rows = ng_db.fetch_audit_since(watermark, _REPORT_BATCH)
            except Exception:
                logger.exception("fetch_audit_since failed (watermark=%s)", watermark)
                return
            if not rows:
                return
            payload_logs = [
                {
                    "ts": r["ts"], "kind": r["kind"], "domain": r["domain"],
                    "url": r["url"], "title": r["title"],
                    "matched_rule": r["matched_rule"], "matched_keyword": r["matched_keyword"],
                    "blocked": r["blocked"], "qtype": r["qtype"], "rcode": r["rcode"],
                }
                for r in rows
            ]
            try:
                reporter({
                    "type": "event",
                    "module": "netguard",
                    "action": "audit_report",
                    "data": {"logs": payload_logs},
                })
            except Exception:
                logger.exception("netguard audit report send failed")
                return  # 不推进水位,下个周期重试
            watermark = int(rows[-1]["id"])
            try:
                ng_db.set_setting(_AUDIT_WATERMARK_KEY, str(watermark))
            except Exception:
                logger.exception("persist audit watermark failed")
                return
            if len(rows) < _REPORT_BATCH:
                return  # 已排空

    def _auto_restore_intent(self) -> None:
        """读本地 apply_intent;若为 on 则在后台线程发起 enable,不阻塞主进程启动。

        关键根治:若 intent != on(管控应处于关闭态),仍要在后台**检测系统是否有
        NetGuard 残留劫持**(上次进程被强杀 / 崩溃 / 升级替换未走正常 disable,
        导致系统 DNS 仍钉在 127.0.0.1、系统代理仍指向 8899、防火墙规则 / QUIC 策略
        未清),发现残留就清理掉。否则会出现"管控明明没开却全程断网"。
        """
        try:
            intent = ng_db.get_setting(_INTENT_KEY, "off")
        except Exception as e:
            logger.warning("read apply_intent failed: %s", e)
            intent = "off"
        if intent != "on":
            # 不启用,但后台检测+清理残留(检测含 netsh/reg 读取,放后台线程不阻塞启动)
            threading.Thread(
                target=self._cleanup_residual_if_any,
                args=(intent,),
                name="netguard-residual-cleanup",
                daemon=True,
            ).start()
            return
        wfp_pref = ng_db.get_setting(_INTENT_WFP_KEY, "")
        wfp: bool | None
        if wfp_pref == "1":
            wfp = True
        elif wfp_pref == "0":
            wfp = False
        else:
            wfp = None

        def _bg():
            try:
                logger.info("netguard auto-restore: enabling (wfp=%s)", wfp)
                res = self._runtime.enable(wfp=wfp)
                logger.info("netguard auto-restore: result=%s", res)
            except Exception as e:
                logger.exception("netguard auto-restore failed: %s", e)

        threading.Thread(target=_bg, name="netguard-auto-restore", daemon=True).start()

    def _cleanup_residual_if_any(self, intent: str) -> None:
        """后台线程:intent 非 on 时,检测并清理上轮遗留的系统级劫持。"""
        try:
            from netguard.platform import windows as pw
            if not pw.is_windows():
                logger.info("netguard auto-restore: intent=%s, non-windows, skip", intent)
                return
            detect = pw.detect_residual_hijack()
            if not detect.get("has_residue"):
                logger.info(
                    "netguard auto-restore: intent=%s, no residual hijack detected (skip)",
                    intent,
                )
                return
            logger.warning(
                "netguard auto-restore: intent=%s BUT residual hijack detected: %s "
                "-> cleaning up (admin=%s)",
                intent, detect.get("reasons"), pw.is_admin(),
            )
            res = pw.restore_all_system_changes()
            if res.get("fully_cleared"):
                logger.warning("netguard residual cleanup: SUCCESS — system fully restored")
            else:
                logger.error(
                    "netguard residual cleanup: INCOMPLETE — remaining=%s (admin=%s); "
                    "may need manual tools/netguard_emergency_restore.ps1",
                    res.get("after", {}).get("reasons"), pw.is_admin(),
                )
        except Exception:
            logger.exception("netguard residual check/cleanup failed")

    # ------------------------------------------------------------------
    # BaseClientModule 接口
    # ------------------------------------------------------------------
    def handle_command(self, action: str, data: dict[str, Any]) -> dict:
        action = (action or "").strip()
        if action == "enable":
            wfp = data.get("wfp") if isinstance(data, dict) else None
            try:
                ng_db.set_setting(_INTENT_KEY, "on")
                if wfp is True:
                    ng_db.set_setting(_INTENT_WFP_KEY, "1")
                elif wfp is False:
                    ng_db.set_setting(_INTENT_WFP_KEY, "0")
            except Exception as e:
                logger.warning("persist apply_intent on enable failed: %s", e)
            return self._runtime.enable(wfp=wfp)
        if action == "disable":
            try:
                ng_db.set_setting(_INTENT_KEY, "off")
            except Exception as e:
                logger.warning("persist apply_intent on disable failed: %s", e)
            return self._runtime.disable()
        if action == "set_block_action":
            return self._runtime.set_block_action(
                action=str(data.get("action", "") or ""),
                redirect_url=str(data.get("redirect_url", "") or ""),
            )
        if action == "status":
            return {"ok": True, **self._runtime.status()}
        if action == "diagnostics":
            # 诊断:带端口占用 / CA 信任 / 系统 DNS / 代理 等慢检查
            return {"ok": True, **self._runtime.status(with_checks=True)}
        if action == "detect_residual":
            # 自检:系统是否处于 NetGuard 残留劫持态(不做任何修改)
            try:
                if hasattr(self._runtime, "detect_residual"):
                    return self._runtime.detect_residual()
                from netguard.platform import windows as pw
                return {"ok": True, "residual": pw.detect_residual_hijack()}
            except Exception as e:
                return {"ok": False, "error": str(e)}
        if action == "repair":
            # 一键修复:把本地意图设为 off,停掉运行时(若在跑),再无条件还原所有系统改动
            try:
                ng_db.set_setting(_INTENT_KEY, "off")
            except Exception as e:
                logger.warning("repair: persist intent off failed: %s", e)
            try:
                if hasattr(self._runtime, "repair"):
                    return self._runtime.repair()
                if self._runtime.status().get("running"):
                    self._runtime.disable()
            except Exception as e:
                logger.warning("repair: runtime disable failed: %s", e)
            try:
                from netguard.platform import windows as pw
                res = pw.restore_all_system_changes()
                logger.warning("netguard repair: %s", res)
                return {"ok": bool(res.get("fully_cleared", False)), "repair": res}
            except Exception as e:
                logger.exception("netguard repair failed")
                return {"ok": False, "error": str(e)}
        if action == "refresh":
            # 强制从 DB 重读规则并刷新 DNS/代理缓存
            try:
                if hasattr(self._runtime, "refresh"):
                    return self._runtime.refresh()
                from netguard.rules.loader import get_default_loader
                import asyncio as _asyncio
                loop = self._runtime._loop
                if loop is not None:
                    coro = (
                        self._runtime._on_rules_applied()
                        if hasattr(self._runtime, "_on_rules_applied")
                        else get_default_loader().force_reload()
                    )
                    fut = _asyncio.run_coroutine_threadsafe(coro, loop)
                    fut.result(timeout=8)
            except Exception as e:
                return {"ok": False, "error": str(e)}
            return {"ok": True}
        if action == "stats_summary":
            from netguard.audit.stats import query_summary
            since = int((data or {}).get("since_hours", 24))
            return {"ok": True, **query_summary(since_hours=since)}
        if action == "stats_top_domains":
            from netguard.audit.stats import query_top_domains
            return {
                "ok": True,
                "domains": query_top_domains(
                    limit=int((data or {}).get("limit", 20)),
                    since_hours=int((data or {}).get("since_hours", 24)),
                    blocked_only=bool((data or {}).get("blocked_only", False)),
                ),
            }
        if action == "stats_hourly":
            from netguard.audit.stats import query_hourly
            return {"ok": True, "series": query_hourly(since_hours=int((data or {}).get("since_hours", 24)))}
        if action == "stats_daily":
            from netguard.audit.stats import query_daily
            return {"ok": True, "series": query_daily(since_days=int((data or {}).get("since_days", 7)))}
        if action == "audit_query":
            return {"ok": True, "logs": self._audit_query(data or {})}
        if action == "self_test":
            from netguard.selftest import run_full_selftest
            return run_full_selftest()
        return {"ok": False, "error": f"unknown action: {action}"}

    # ------------------------------------------------------------------
    # 辅助命令
    # ------------------------------------------------------------------
    def _audit_query(self, data: dict) -> list[dict]:
        import json as _json
        from netguard import db as ng_db
        limit = int(data.get("limit", 200))
        kind = data.get("kind") or None
        blocked_only = bool(data.get("blocked_only", False))
        sql = (
            "SELECT id, ts, kind, domain, url, title, matched_rule, matched_keyword, "
            "blocked, category, extras_json "
            "FROM audit_log WHERE 1=1"
        )
        params: list = []
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        if blocked_only:
            sql += " AND blocked = 1"
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with ng_db.get_conn() as c:
            rows = c.execute(sql, params).fetchall()
        cols = [
            "id", "ts", "kind", "domain", "url", "title",
            "matched_rule", "matched_keyword", "blocked", "category", "extras_json",
        ]
        out: list[dict] = []
        for r in rows:
            d = dict(zip(cols, r))
            raw = d.pop("extras_json", "") or ""
            try:
                d["extras"] = _json.loads(raw) if raw else {}
            except ValueError:
                d["extras"] = {}
            out.append(d)
        return out

    def handle_sync(self, action: str, data: dict[str, Any]) -> dict:
        action = (action or "").strip()
        # "push_rules" = 重连时 sync provider 用的 action;"push" = 实时下发
        # (server batch_sync_config → sync_config_to_device 用的 action)。两者 data 都是
        # build_device_config 的产物,必须都接 —— 否则 WebUI 改规则/拦截动作只能等客户端
        # 重启(重连才走 push_rules)才生效。历史 bug:这里只认 push_rules,实时 push 被丢弃。
        if action in ("push_rules", "push"):
            return self._apply_rules_from_server(data or {})
        return {"ok": False, "error": f"unknown sync action: {action}"}

    def get_status(self) -> dict:
        return self._runtime.status()

    def get_config(self) -> dict:
        """返回当前 DB 中的规则摘要, 供服务端 pull。"""
        return {
            "rules_version": ng_db.get_rules_version(),
            "block_count": len(ng_db.list_enabled_block_patterns()),
            "allow_count": len(ng_db.list_enabled_allow_patterns()),
            "keyword_count": len(ng_db.list_enabled_keywords()),
            "scan_count": len(ng_db.list_enabled_scan_patterns()),
            "block_action": ng_db.get_setting("block_action", BlockAction.DEFAULT),
        }

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    def _apply_rules_from_server(self, data: dict) -> dict:
        """data 结构(服务端 sync 约定):
        {
            "rules_version": "<hash-or-timestamp>",
            "block": [{"pattern": "...", "source": "global|group|device"}, ...],
            "allow": [...],
            "keywords": [{"keyword": "...", "match_type": "url|title|body|any", "source": "..."}, ...],
            "block_action": {"action": "show_page", "redirect_url": ""},
            "wfp_enabled": true,
            "apply_immediately": true
        }
        """
        try:
            version = str(data.get("rules_version", "") or "").strip() or str(int(__import__("time").time()))
            # 黑名单三元组 (pattern, path_prefix, source):path_prefix 非空 = 「域名+路径前缀」
            # 拦截(该 host 强制 MITM,请求级拦路径);旧服务端不发 path_prefix → 空串,纯域名拦截。
            block_list = [
                (
                    str(r.get("pattern", "")).strip(),
                    str(r.get("path_prefix", "") or ""),
                    str(r.get("source", "global") or "global"),
                )
                for r in (data.get("block") or [])
                if str(r.get("pattern", "")).strip()
            ]
            allow_list = [
                (str(r.get("pattern", "")).strip(), str(r.get("source", "global") or "global"))
                for r in (data.get("allow") or [])
                if str(r.get("pattern", "")).strip()
            ]
            kw_list: list[tuple[str, ...]] = []
            for r in (data.get("keywords") or []):
                kw_val = str(r.get("keyword", "")).strip()
                if not kw_val:
                    continue
                mtype = str(r.get("match_type", "any") or "any")
                src = str(r.get("source", "global") or "global")
                if any(k in r for k in ("severity", "exclude_words", "threshold")):
                    sev = str(r.get("severity", "auto") or "auto")
                    excl = str(r.get("exclude_words", "") or "")
                    try:
                        th = int(r.get("threshold", 100) or 100)
                    except (TypeError, ValueError):
                        th = 100
                    kw_list.append((kw_val, mtype, src, sev, excl, th))
                else:
                    kw_list.append((kw_val, mtype, src))
            # 扫描域名(选择性 MITM):服务端**省略 scan 键** → 用内置默认(搜索引擎),保证关键词
            # 在搜索场景可用;服务端**显式下发空 [] ** → 尊重为"不扫任何域名"(全隧道)。
            scan_raw = data.get("scan")
            if scan_raw is None:
                from netguard.config import DEFAULT_SCAN_DOMAINS
                scan_list = [(d, "", "global") for d in DEFAULT_SCAN_DOMAINS]
            else:
                scan_list = [
                    (
                        str(r.get("pattern", "")).strip(),
                        str(r.get("path_prefix", "") or ""),
                        str(r.get("source", "global") or "global"),
                    )
                    for r in scan_raw
                    if str(r.get("pattern", "")).strip()
                ]

            # 全量扫描实验开关:服务端**省略 scan_all 键** → None(不改本地现状);显式 true/false
            # → 持久化并应用。开 = MITM 所有站(除内置 bypass + 白名单)。
            scan_all_raw = data.get("scan_all")
            scan_all = None if scan_all_raw is None else bool(scan_all_raw)

            logger.info(
                "push_rules: version=%s block=%d allow=%d keywords=%d scan=%d scan_all=%r (sample_kw=%r)",
                version, len(block_list), len(allow_list), len(kw_list), len(scan_list), scan_all,
                [k[0] for k in kw_list[:5]],
            )

            result = self._runtime.apply_rules(
                block_list, allow_list, kw_list, version, scan_patterns=scan_list,
                scan_all=scan_all,
            )
            if isinstance(result, dict) and result.get("ok"):
                self._last_applied_version = version

            # 同时更新拦截动作(如有)
            ba = data.get("block_action") or {}
            if isinstance(ba, dict) and ba.get("action"):
                self._runtime.set_block_action(
                    action=str(ba.get("action")),
                    redirect_url=str(ba.get("redirect_url", "") or ""),
                    custom_html=str(ba.get("custom_html", "") or ""),
                )

            # 服务端意图收敛:apply_immediately 既写入本地持久化(下次启动续启),
            # 也用来 enable / disable runtime(并在运行中动态同步 wfp_enabled),使运行态向服务端意图靠拢。
            apply_immediately = bool(data.get("apply_immediately", False))
            wfp = data.get("wfp_enabled")
            try:
                ng_db.set_setting(_INTENT_KEY, "on" if apply_immediately else "off")
                if wfp is True:
                    ng_db.set_setting(_INTENT_WFP_KEY, "1")
                elif wfp is False:
                    ng_db.set_setting(_INTENT_WFP_KEY, "0")
            except Exception as e:
                logger.warning("persist apply_intent failed: %s", e)

            status = self._runtime.status() or {}
            running = bool(status.get("running"))
            if apply_immediately and not running:
                self._runtime.enable(wfp=wfp)
            elif (not apply_immediately) and running:
                self._runtime.disable()
            elif apply_immediately and running and wfp is not None:
                current_wfp = bool(status.get("wfp_on"))
                if bool(wfp) != current_wfp and hasattr(self._runtime, "set_wfp_enabled"):
                    self._runtime.set_wfp_enabled(bool(wfp))

            return result
        except Exception as e:
            logger.exception("push_rules failed")
            return {"ok": False, "error": str(e)}

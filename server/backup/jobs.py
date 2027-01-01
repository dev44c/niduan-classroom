"""全局单任务编排:备份/导入的进度、取消、文件收集与文件阶段。

状态驻内存(同 storage/migration.py 模式);全站同时只允许一个备份或导入任务。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import zipfile
from datetime import datetime
from pathlib import Path

from ..db.aio import run_db
from . import domains as dm
from . import dump, restore

logger = logging.getLogger("server.backup.jobs")

_state: dict = {
    "running": False, "kind": "", "phase": "", "domains": [],
    "source_file": "", "safety_file": "",
    "current": "", "tables_done": 0, "tables_total": 0,
    "files_done": 0, "files_total": 0,
    "bytes_done": 0, "bytes_total": 0,
    "progress_pct": 0,
    "warnings": [],
    "started_at": "", "finished_at": "", "error": "", "result_file": "",
    "detail": {},
}
_cancel = False
_lock = asyncio.Lock()


def job_status() -> dict:
    out = dict(_state)
    out["warnings"] = list(_state["warnings"])[-100:]
    out["domains"] = list(_state["domains"])
    out["detail"] = dict(_state["detail"])
    return out


def is_file_in_use(file_name: str) -> bool:
    return (
        bool(_state["running"])
        and _state["kind"] == "restore"
        and bool(file_name)
        and _state["source_file"] == file_name
    )


def request_cancel() -> None:
    global _cancel
    _cancel = True


def _is_cancelled() -> bool:
    return _cancel


def reset_for_tests() -> None:
    global _cancel
    _cancel = False
    _state.update(running=False, kind="", phase="", domains=[],
                  source_file="", safety_file="",
                  current="", tables_done=0, tables_total=0,
                  files_done=0, files_total=0,
                  bytes_done=0, bytes_total=0,
                  progress_pct=0,
                  warnings=[], started_at="",
                  finished_at="", error="", result_file="", detail={})


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _warn(msg: str) -> None:
    _state["warnings"].append(msg)


def _recompute_pct() -> int:
    phase = _state["phase"]
    if phase == "done":
        return 100
    if phase == "post":
        return 97
    if phase == "server_config":
        return 92 if _state["files_total"] == 0 else 55
    if phase == "safety_backup":
        return max(8, min(18, _state["progress_pct"]))
    if phase == "collect":
        return 5
    base = 20 if (_state["kind"] == "restore" and _state["safety_file"]) else 5
    has_files = _state["files_total"] > 0
    db_span = 35 if has_files else (92 - base)
    files_span = (95 - base - db_span) if has_files else 0
    if phase == "db":
        ratio = min(1.0, _state["tables_done"] / max(1, _state["tables_total"]))
        return base + int(db_span * ratio)
    if phase == "files":
        if _state["bytes_total"] > 0:
            f_ratio = min(1.0, _state["bytes_done"] / _state["bytes_total"])
        elif _state["files_total"] > 0:
            f_ratio = min(1.0, _state["files_done"] / _state["files_total"])
        else:
            f_ratio = 1.0
        return base + db_span + int(files_span * f_ratio)
    return _state["progress_pct"]


def _progress_cb(d: dict) -> None:
    if "phase" in d:
        _state["phase"] = d["phase"]
    if "current" in d:
        _state["current"] = d["current"]
    if "table_step" in d:
        _state["tables_done"] += int(d["table_step"])
    elif d.get("phase") == "db" and "current" in d:
        _state["tables_done"] += 1
    if "bytes_delta" in d:
        _state["bytes_done"] += int(d["bytes_delta"])
        _state["files_done"] += 1
    _state["progress_pct"] = max(_state["progress_pct"], _recompute_pct())


def _db_paths() -> tuple[Path, Path]:
    from ..db import models
    from ..routers.netguard import _db_path as ng_db_path
    if models.DB_PATH is None:
        raise dump.BackupError("数据库未初始化")
    return Path(models.DB_PATH), Path(ng_db_path())


def _area_excluded(area: str, rel: str) -> bool:
    """备份/还原范围排除前缀内的文件不进备份、不参与整域覆盖删除/写回。"""
    from ..storage.areas import backup_exclude_prefixes_of
    try:
        prefixes = backup_exclude_prefixes_of(area)
    except Exception:
        return False
    return any(rel.startswith(p) for p in prefixes)


def _area_external_excluded(area: str, rel: str) -> bool:
    """存储区 exclude_prefixes 范围内的文件不参与外部队列同步。"""
    from ..storage.areas import get_area
    try:
        prefixes = get_area(area).exclude_prefixes
    except Exception:
        return False
    return any(rel.startswith(p) for p in prefixes)


async def _collect_file_entries(doms, svc, is_cancelled=None) -> "list[tuple[str, str, Path | None]]":
    """枚举选中域的本地文件资产。"""
    from ..storage.areas import is_transient_relpath as _is_transient

    def _check_cancel() -> None:
        if is_cancelled and is_cancelled():
            raise dump.BackupCancelled("备份已取消")

    entries: "list[tuple[str, str, Path | None]]" = []
    for dom in doms:
        for sel in dom.file_selectors:
            _check_cancel()
            try:
                local = await asyncio.to_thread(svc._local.list_files, sel.area)
            except Exception as exc:
                msg = f"{sel.area}: 枚举失败 {exc}"
                _warn(msg)
                logger.warning("backup list area %s failed: %s", sel.area, exc)
                raise dump.BackupError(msg) from exc
            _check_cancel()
            local_set = {r for r in local
                         if not _is_transient(r) and not _area_excluded(sel.area, r)}
            if sel.prefixes:
                local_set = {r for r in local_set
                             if any(r.startswith(p) for p in sel.prefixes)}
            for r in sorted(local_set):
                entries.append((sel.area, r, svc._local.path_of(sel.area, r)))
            _check_cancel()
    return entries


async def _backup_to_zip(domain_names: list[str], doms, svc,
                         cdb: Path, ndb: Path, mode: str, note: str,
                         progress_cb=None) -> Path:
    entries = await _collect_file_entries(doms, svc, _is_cancelled)
    if progress_cb is None:
        _state["tables_total"] = sum(len(d.tables) for d in doms)
        _state["files_total"] = len(entries)
        total_bytes = 0
        for _, _, p in entries:
            if p is not None:
                try:
                    total_bytes += int(p.stat().st_size)
                except OSError:
                    pass
        _state["bytes_total"] = total_bytes
        _state["progress_pct"] = max(_state["progress_pct"], 8)
    cb = progress_cb or _progress_cb
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return await asyncio.to_thread(
        dump.create_backup_sync,
        domain_names=domain_names, out_dir=dump.get_backups_dir(),
        classroom_db=cdb, netguard_db=ndb, file_entries=entries,
        timestamp=ts, mode=mode, note=note,
        progress=cb, is_cancelled=_is_cancelled,
        remote_fetch=None,
        warn=_warn)


async def start_backup(domain_names: list[str], mode: str = "manual",
                       note: str = "") -> bool:
    async with _lock:
        if _state["running"]:
            return False
        reset_for_tests()
        _state.update(running=True, kind="backup", domains=list(domain_names),
                      started_at=_now())
    asyncio.create_task(_run_backup(list(domain_names), mode, note))
    return True


async def _run_backup(domain_names: list[str], mode: str, note: str) -> None:
    from ..storage.service import get_storage
    try:
        doms = [dm.get_domain(n) for n in domain_names]
        cdb, ndb = _db_paths()
        _state["phase"] = "collect"
        _state["progress_pct"] = max(_state["progress_pct"], 5)
        path = await _backup_to_zip(domain_names, doms, get_storage(),
                                    cdb, ndb, mode, note)
        _state["result_file"] = path.name
        _state["current"] = ""
        _state["phase"] = "done"
        _state["progress_pct"] = 100
        logger.info("backup job done: %s", path.name)
    except dump.BackupCancelled:
        _state["error"] = "已取消"
        logger.info("backup job cancelled")
    except Exception as exc:
        _state["error"] = str(exc)
        logger.exception("backup job failed")
    finally:
        _state["running"] = False
        _state["finished_at"] = _now()


def _count_restore_files(zip_path: Path, selectors) -> tuple[int, int]:
    from ..storage import areas as st_areas
    from ..storage.backend import StorageError

    by_area: dict[str, list] = {}
    for sel in selectors:
        by_area.setdefault(sel.area, []).append(sel)
    if not by_area:
        return 0, 0
    count = 0
    total_bytes = 0
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if info.is_dir() or info.filename.endswith("/"):
                continue
            member = info.filename
            if not member.startswith("files/"):
                continue
            try:
                _, area, rel = member.split("/", 2)
            except ValueError:
                continue
            sels = by_area.get(area)
            if not sels:
                continue
            if not any((not s.prefixes) or any(rel.startswith(p) for p in s.prefixes)
                       for s in sels):
                continue
            try:
                rel = st_areas.safe_relpath(rel)
            except StorageError:
                continue
            if _area_excluded(area, rel):
                continue
            count += 1
            total_bytes += int(info.file_size or 0)
    return count, total_bytes


async def start_restore(file_name: str, domain_names: list[str],
                        safety_backup: bool = True) -> bool:
    async with _lock:
        if _state["running"]:
            return False
        reset_for_tests()
        _state.update(running=True, kind="restore", domains=list(domain_names),
                      source_file=file_name, started_at=_now())
    asyncio.create_task(
        _run_restore(file_name, list(domain_names), safety_backup))
    return True


async def _run_restore(file_name: str, domain_names: list[str],
                       safety_backup: bool) -> None:
    from ..storage.service import get_storage
    svc = get_storage()
    try:
        _state["source_file"] = file_name
        doms = [dm.get_domain(n) for n in domain_names]
        cdb, ndb = _db_paths()
        zip_path = dump.get_backups_dir() / file_name
        man = await asyncio.to_thread(restore.read_manifest, zip_path)

        def _read_vers() -> tuple[int, int]:
            return (
                dump.migration_version(cdb, "schema_migrations"),
                dump.migration_version(ndb, "netguard_v2_migrations"),
            )

        c_ver, n_ver = await run_db(_read_vers)
        errs = restore.compat_errors(man, c_ver, n_ver)
        if errs:
            raise dump.BackupError("; ".join(errs))

        missing = restore.missing_domains(man, domain_names)
        if missing:
            raise dump.BackupError(f"备份包不含所选域,拒绝导入(防误清空): {missing}")

        for dep_warn in restore.restore_dependency_warnings(man, domain_names):
            _warn(dep_warn)

        safety_file = ""
        if safety_backup:
            _state["phase"] = "safety_backup"
            _state["progress_pct"] = max(_state["progress_pct"], 5)
            _safety_steps = {"n": 0}

            def _safety_cb(d: dict) -> None:
                _state["phase"] = "safety_backup"
                if "current" in d:
                    _state["current"] = f"保护备份: {d['current']}"
                _safety_steps["n"] += 1
                _state["progress_pct"] = max(
                    _state["progress_pct"], min(18, 5 + _safety_steps["n"] // 2)
                )

            safety_path = await _backup_to_zip(
                domain_names, doms, svc, cdb, ndb,
                "safety", f"导入 {file_name} 前自动备份",
                progress_cb=_safety_cb,
            )
            safety_file = safety_path.name
            _state["safety_file"] = safety_file
            _state["progress_pct"] = max(_state["progress_pct"], 20)

        per_db: dict[str, list[str]] = {}
        for dom in doms:
            for db_key, table in dom.tables:
                per_db.setdefault(db_key, []).append(table)
        if "server_config" in domain_names:
            # A file-only configuration restore still changes execution
            # assumptions. Revoke old assistant authority before replacing it;
            # an empty table list runs only the atomic invalidation transaction.
            per_db.setdefault("classroom", [])
        selectors = [sel for dom in doms for sel in dom.file_selectors]
        files_total, bytes_total = await asyncio.to_thread(
            _count_restore_files, zip_path, selectors)
        _state["tables_done"] = 0
        _state["tables_total"] = sum(len(tbls) for tbls in per_db.values())
        _state["files_done"] = 0
        _state["files_total"] = files_total
        _state["bytes_done"] = 0
        _state["bytes_total"] = bytes_total
        _state["phase"] = "db"
        _state["current"] = ""
        _state["progress_pct"] = max(_state["progress_pct"], _recompute_pct())

        db_paths = {"classroom": cdb, "netguard": ndb}
        detail: dict = {}
        if safety_file:
            detail["safety_file"] = safety_file
        committed = 0
        try:
            for db_key, tables in per_db.items():
                detail[db_key] = await run_db(
                    restore.restore_db_sync, zip_path=zip_path,
                    db_path=db_paths[db_key], db_key=db_key, tables=tables,
                    is_cancelled=_is_cancelled, progress=_progress_cb)
                committed += 1
        except dump.BackupCancelled:
            # 跨库域(如 netguard)逐库事务:第一库已 commit 后取消 → 半导入,必须显式告知
            if committed:
                _warn(f"取消时已有 {committed} 个库完成导入,其余未动——可用后悔药备份回退")
            raise
        _state["detail"] = detail

        # ---- server_config 特殊域:写回配置文件(spec §4.1 跨机导入替换目标机身份) ----
        if "server_config" in domain_names:
            _state["phase"] = "server_config"
            _state["current"] = "config/server_config.yaml"
            _state["progress_pct"] = max(_state["progress_pct"], _recompute_pct())
            from ..config import CONFIG_PATH
            replaced = await asyncio.to_thread(
                restore.restore_server_config_sync, zip_path, Path(CONFIG_PATH))
            if replaced:
                _warn("已替换 server_config.yaml(含 secret_key/JWT 密钥),如涉及端口/密钥/数据目录变更请重启服务端生效")
            else:
                _warn("所选备份包不含 config/server_config.yaml,配置未变")

        # ---- 文件阶段:DB 已提交;此后失败/取消只记警告,不再回滚(spec §9) ----
        _state["phase"] = "files"
        _state["current"] = ""
        if selectors:
            try:
                stats = await asyncio.to_thread(
                    _restore_files_sync, zip_path, selectors,
                    man.get("file_hashes") or {}, svc, _is_cancelled, _warn,
                    _progress_cb)
                _state["detail"]["files"] = stats
            except dump.BackupCancelled:
                _warn("文件阶段被取消:DB 已导入,文件部分完成——可用后悔药备份回退")
                raise

        _state["phase"] = "post"
        _state["current"] = "刷新系统状态与策略版本"
        _state["progress_pct"] = max(_state["progress_pct"], 97)
        await _post_restore_refresh(domain_names)
        _state["phase"] = "done"
        _state["current"] = ""
        _state["progress_pct"] = 100
        logger.info("restore job done: %s domains=%s",
                    file_name, ",".join(domain_names))
    except dump.BackupCancelled:
        _state["error"] = "已取消"
        logger.info("restore job cancelled")
    except Exception as exc:
        _state["error"] = str(exc)
        logger.exception("restore job failed")
    finally:
        _state["running"] = False
        _state["finished_at"] = _now()


def _restore_files_sync(zip_path: Path, selectors, hashes: dict, svc,
                        is_cancelled, warn, progress=None) -> dict:
    """整域覆盖本地文件(纯同步,跑在 to_thread)。"""
    from ..storage import areas as st_areas
    from ..storage.areas import is_transient_relpath as _is_transient
    from ..storage.backend import StorageError

    stats = {"deleted": 0, "restored": 0, "hash_failed": 0}

    for sel in selectors:
        try:
            local = svc._local.list_files(sel.area)
        except Exception as exc:
            warn(f"{sel.area}: 枚举失败 {exc}")
            continue
        rels = {r for r in local if not _is_transient(r)}
        if sel.prefixes:
            rels = {r for r in rels if any(r.startswith(p) for p in sel.prefixes)}
        # exclude_prefixes 范围(在途暂存等)不参与整域覆盖删除
        rels = {r for r in rels if not _area_excluded(sel.area, r)}
        for rel in sorted(rels):
            if is_cancelled():
                raise dump.BackupCancelled("导入已取消")
            if progress:
                progress({"phase": "files", "current": f"清理旧文件 {sel.area}/{rel}"})
            try:
                svc.delete_sync(sel.area, rel)
                stats["deleted"] += 1
            except Exception as exc:
                warn(f"删除 {sel.area}/{rel} 失败: {exc}")

    by_area: dict[str, list] = {}
    for sel in selectors:
        by_area.setdefault(sel.area, []).append(sel)

    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.namelist():
            if not member.startswith("files/") or member.endswith("/"):
                continue
            try:
                _, area, rel = member.split("/", 2)
            except ValueError:
                continue
            sels = by_area.get(area)
            if not sels:
                continue  # 包里有但本次未选中该域
            if not any((not s.prefixes)
                       or any(rel.startswith(p) for p in s.prefixes)
                       for s in sels):
                continue
            if is_cancelled():
                raise dump.BackupCancelled("导入已取消")
            try:
                rel = st_areas.safe_relpath(rel)  # zip-slip 防线
            except StorageError as exc:
                warn(f"跳过越界路径 {member}: {exc}")
                continue
            if _area_excluded(area, rel):
                warn(f"跳过排除前缀 {member}")
                continue
            dest = svc._local.path_of(area, rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".part")
            size = 0
            digest = hashlib.sha256()
            try:
                with zf.open(member) as f_in, open(tmp, "wb") as f_out:
                    while True:
                        if is_cancelled():
                            raise dump.BackupCancelled("导入已取消")
                        chunk = f_in.read(1024 * 1024)
                        if not chunk:
                            break
                        digest.update(chunk)
                        f_out.write(chunk)
                        size += len(chunk)
                actual_sha = digest.hexdigest()
                expected_sha = str(hashes.get(member) or "").strip().lower()
                if expected_sha and actual_sha != expected_sha:
                    tmp.unlink(missing_ok=True)
                    warn(f"文件校验失败，已跳过 {member}: SHA256 不匹配")
                    stats["hash_failed"] += 1
                    continue
                tmp.replace(dest)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            if not _area_external_excluded(area, rel):
                try:
                    svc.register_existing_sync(area, rel, size=size, sha256=actual_sha)
                except Exception as exc:
                    warn(f"登记 {area}/{rel} 失败: {exc}")
            stats["restored"] += 1
            if progress:
                progress({"phase": "files", "current": f"{area}/{rel}", "bytes_delta": size})
    return stats


async def _post_restore_refresh(domain_names: list[str]) -> None:
    """导入后刷新:策略版本号 bump + 推送、宠物目录重载、jti 缓存重载、配置重载。"""
    if "netguard" in domain_names:
        try:
            from ..routers.netguard import _bump_rules_version
            from ..websocket.policy_sync import schedule_policy_sync
            await run_db(_bump_rules_version)
            schedule_policy_sync("netguard")
        except Exception as exc:
            _warn(f"netguard 规则版本刷新失败: {exc}")
            logger.warning("post-restore netguard bump failed: %s", exc)
    if "app_policy" in domain_names:
        try:
            from ..routers.classroom import _bump_policy_version
            from ..websocket.policy_sync import schedule_policy_sync
            await run_db(_bump_policy_version)
            schedule_policy_sync("app_policy")
        except Exception as exc:
            _warn(f"app_policy 策略版本刷新失败: {exc}")
            logger.warning("post-restore app_policy bump failed: %s", exc)
    if "file_transfer" in domain_names:
        try:
            from ..db import crud
            from ..websocket.policy_sync import schedule_policy_sync, set_policy_version
            ver = await run_db(crud.bump_file_control_version)
            set_policy_version("filemanager", ver)
            schedule_policy_sync("filemanager")
        except Exception as exc:
            _warn(f"file_transfer 策略版本刷新失败: {exc}")
            logger.warning("post-restore file_transfer bump failed: %s", exc)
    if "accounts" in domain_names:
        try:
            from .. import auth_sessions
            await asyncio.to_thread(auth_sessions.reload_cache)
        except Exception as exc:
            _warn(f"会话吊销缓存重载失败: {exc}")
            logger.warning("post-restore jti cache reload failed: %s", exc)
    if "server_config" in domain_names:
        try:
            from .. import config as srv_cfg
            from ..storage.service import get_storage
            await asyncio.to_thread(srv_cfg.reload_config)
            svc = get_storage()
            reconf = getattr(svc, "reconfigure", None)
            if callable(reconf):
                reconf()
        except Exception as exc:
            _warn(f"服务端内存配置重载失败: {exc}")
            logger.warning("post-restore server_config reload failed: %s", exc)

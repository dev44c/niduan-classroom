"""数据备份/导入路由(/api/backup/*,全部 admin-only)。

License 说明:手动备份/导入是数据自由,不挂 require_feature;
system.backup 只在 scheduler 里门控定时任务(spec §10)。
"""
from __future__ import annotations

import hmac
import logging
import os
import re
import secrets
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from ..auth import get_current_user_optional, require_password_changed, security
from ..backup import domains as dm
from ..backup import dump, jobs, restore
from ..db.aio import run_db

logger = logging.getLogger("server.routers.backup")

router = APIRouter(prefix="/api/backup", tags=["backup"])

_UPLOAD_NAME_RE = re.compile(r"^[A-Za-z0-9_\-.]{1,120}\.zip$")
_DOWNLOAD_TOKENS: dict[str, tuple[str, float]] = {}
_DOWNLOAD_TOKEN_TTL_SEC = 120.0
_DOWNLOAD_TOKEN_MAX = 200


def _prune_download_tokens(now: float) -> None:
    expired = [k for k, (_, exp) in _DOWNLOAD_TOKENS.items() if exp <= now]
    for k in expired:
        _DOWNLOAD_TOKENS.pop(k, None)
    if len(_DOWNLOAD_TOKENS) > _DOWNLOAD_TOKEN_MAX:
        oldest = sorted(_DOWNLOAD_TOKENS.items(), key=lambda kv: kv[1][1])
        for k, _ in oldest[: len(_DOWNLOAD_TOKENS) - _DOWNLOAD_TOKEN_MAX]:
            _DOWNLOAD_TOKENS.pop(k, None)


def _issue_download_token(fname: str) -> str:
    now = time.monotonic()
    _prune_download_tokens(now)
    tok = secrets.token_urlsafe(24)
    _DOWNLOAD_TOKENS[tok] = (fname, now + _DOWNLOAD_TOKEN_TTL_SEC)
    return tok


def _verify_download_token(tok: str, fname: str) -> bool:
    if not tok:
        return False
    now = time.monotonic()
    _prune_download_tokens(now)
    matched = False
    for k, (bound_file, exp) in list(_DOWNLOAD_TOKENS.items()):
        if hmac.compare_digest(k, tok) and hmac.compare_digest(bound_file, fname) and exp > now:
            matched = True
    return matched


def _require_admin(current_user: dict = Depends(require_password_changed)) -> dict:
    if str(current_user.get("role") or "") != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="仅管理员可访问")
    return current_user


def _validate_backup_name(name: str) -> str:
    s = str(name or "")
    if "/" in s or "\\" in s or ".." in s or not _UPLOAD_NAME_RE.fullmatch(s):
        raise HTTPException(status_code=400, detail=f"非法备份文件名: {name!r}")
    return s


def _domain_names_valid(names: list[str]) -> None:
    if not names:
        raise HTTPException(status_code=400, detail="至少选择一个备份域")
    bad = [n for n in names if n not in dm.DOMAINS]
    if bad:
        raise HTTPException(status_code=400, detail=f"未知备份域: {bad}")


class CreateRequest(BaseModel):
    domains: list[str] = Field(..., min_length=1)
    note: str = ""


class InspectRequest(BaseModel):
    file: str


class RestoreRequest(BaseModel):
    file: str
    domains: list[str] = Field(..., min_length=1)
    confirm: str = ""
    safety_backup: bool = True


class ScheduleRequest(BaseModel):
    enabled: bool = False
    days: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])
    time: str = "02:30"
    domains: list[str] = Field(default_factory=list)
    retain: int = 7


@router.get("/domains")
async def list_domains(user: dict = Depends(_require_admin)):
    return [{
        "name": d.name, "label": d.label, "heavy": d.heavy,
        "table_count": len(d.tables),
        "areas": [s.area for s in d.file_selectors],
        "depends_on": list(getattr(d, "depends_on", ())),
        "description": getattr(d, "description", ""),
        "category": getattr(d, "category", ""),
    } for d in dm.DOMAINS.values()]


# 预估只是备份前的体积预览。COUNT(*) 是 O(总行数)、文件区扫描是 O(文件数),
# 两者都随服务器运行时间无界增长——精确统计注定在某天超过前端超时。给它一个
# 墙钟预算,超时就返回"部分预估"(partial=True),而不是让 UI 干等到超时。
_ESTIMATE_BUDGET_SEC = 25.0
_EST_SAMPLE_ROWS = 64


def _table_est(conn, table: str) -> tuple[int, int]:
    """(rows, est_bytes):表数据备份体积外推。

    抽样前 N 行按 dump.py 的实际落包编码(encode_row + 换行)算平均行宽,
    × COUNT(*) 外推。整数运算,行数 ≤ 抽样窗时结果就是精确值;BLOB 的
    base64 膨胀(4/3)由 encode_row 自然计入。conn 需 row_factory=Row。
    """
    import sqlite3

    from ..backup.ndjson import encode_row
    try:
        rows = int(conn.execute(
            f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
    except sqlite3.OperationalError:
        return 0, 0  # 表尚不存在(老库),按 0 计
    if rows <= 0:
        return 0, 0
    sample = conn.execute(
        f'SELECT * FROM "{table}" LIMIT {_EST_SAMPLE_ROWS}').fetchall()
    if not sample:
        return rows, 0
    sample_bytes = sum(len(encode_row(r).encode("utf-8")) + 1 for r in sample)
    return rows, sample_bytes * rows // len(sample)


def _area_file_stats(area: str, prefixes: tuple,
                     deadline: float | None = None) -> tuple[int, int, bool]:
    """单遍 scandir 统计文件区 (files, bytes, truncated)。

    DirEntry.stat 复用目录读缓存,免每文件双 stat(rglob+is_file 再 stat
    在真机几万文件下是 estimate 超时的根因之一,实测 47 倍差距)。
    过滤口径与备份收集一致:_is_transient + 存储区 exclude_prefixes。
    deadline(time.monotonic 时刻)到点则停止并返回 truncated=True。
    """
    from ..storage.areas import backup_exclude_prefixes_of, get_area, is_transient_relpath as _is_transient
    spec = get_area(area)
    base = spec.base_dir()
    if not base.is_dir():
        return 0, 0, False
    ex_prefixes = tuple(backup_exclude_prefixes_of(area) or ())
    base_str = str(base)
    skip = len(base_str) + 1
    files = 0
    size = 0
    seen = 0
    truncated = False
    stack = [base_str]
    while stack:
        if deadline is not None and time.monotonic() > deadline:
            truncated = True
            break
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for entry in it:
                    seen += 1
                    if (seen % 4096 == 0 and deadline is not None
                            and time.monotonic() > deadline):
                        truncated = True
                        break
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    rel = entry.path[skip:].replace("\\", "/")
                    if prefixes and not any(rel.startswith(p) for p in prefixes):
                        continue
                    if _is_transient(rel) or any(
                            rel.startswith(p) for p in ex_prefixes):
                        continue
                    files += 1
                    size += int(entry.stat(follow_symlinks=False).st_size)
        except OSError as exc:
            logger.warning("estimate walk %s failed: %s", d, exc)
        if truncated:
            break
    return files, size, truncated


@router.post("/estimate")
async def estimate(req: CreateRequest, user: dict = Depends(_require_admin)):
    _domain_names_valid(req.domains)

    def _work() -> dict:
        import sqlite3
        from ..db import models
        from ..routers.netguard import _db_path as ng_db_path
        db_paths = {"classroom": Path(models.DB_PATH),
                    "netguard": Path(ng_db_path())}
        started = time.monotonic()
        deadline = started + _ESTIMATE_BUDGET_SEC
        out = {}
        conns: dict[str, sqlite3.Connection] = {}
        try:
            for name in req.domains:
                dom = dm.get_domain(name)
                d0 = time.monotonic()
                rows = 0
                db_bytes = 0
                partial = False
                for db_key, table in dom.tables:
                    if time.monotonic() > deadline:
                        partial = True
                        break
                    conn = conns.get(db_key)
                    if conn is None:
                        conn = conns[db_key] = sqlite3.connect(
                            db_paths[db_key], timeout=10)
                        conn.row_factory = sqlite3.Row
                    r, b = _table_est(conn, table)
                    rows += r
                    db_bytes += b
                files = 0
                size = 0
                for sel in dom.file_selectors:
                    if time.monotonic() > deadline:
                        partial = True
                        break
                    try:
                        f, s, trunc = _area_file_stats(
                            sel.area, sel.prefixes, deadline)
                        files += f
                        size += s
                        partial = partial or trunc
                    except Exception as exc:
                        logger.warning("estimate area %s failed: %s",
                                       sel.area, exc)
                if name == "server_config":
                    # 无表无存储区,dump.py 特判打包配置文件本体,预估同口径
                    from ..config import CONFIG_PATH
                    if CONFIG_PATH.is_file():
                        files += 1
                        size += CONFIG_PATH.stat().st_size
                out[name] = {"rows": rows, "files": files, "bytes": size,
                             "db_bytes": db_bytes, "partial": partial}
                logger.info(
                    "estimate domain=%s rows=%d db_bytes=%d files=%d "
                    "bytes=%d partial=%s elapsed=%.2fs", name, rows, db_bytes,
                    files, size, partial, time.monotonic() - d0)
        finally:
            for conn in conns.values():
                conn.close()
        logger.info("estimate done: domains=%d elapsed=%.1fs",
                    len(req.domains), time.monotonic() - started)
        return out

    return await run_db(_work)


@router.post("/create")
async def create_backup(req: CreateRequest, user: dict = Depends(_require_admin)):
    _domain_names_valid(req.domains)
    started = await jobs.start_backup(req.domains, mode="manual", note=req.note)
    if not started:
        raise HTTPException(status_code=409, detail="已有备份/导入任务在执行")
    logger.info("backup started by %s: %s", user.get("sub"), req.domains)
    return {"ok": True}


def _backup_sort_ts(created_at: str, fname: str, mtime: float) -> float:
    if created_at:
        try:
            return datetime.fromisoformat(created_at).timestamp()
        except ValueError:
            pass
    m = re.search(r"(\d{8}_\d{6})", fname)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y%m%d_%H%M%S").timestamp()
        except ValueError:
            pass
    return mtime


@router.get("/list")
async def list_backups(user: dict = Depends(_require_admin)):
    def _work() -> list[dict]:
        out = []
        for p in dump.get_backups_dir().glob("*.zip"):
            st = p.stat()
            item = {
                "file": p.name, "bytes": st.st_size,
                "mode": "", "created_at": "", "note": "",
                "domains": [], "readable": True,
                "total_rows": 0, "total_files": 0, "server_version": "",
                "_sort_ts": 0.0, "_mtime": st.st_mtime,
            }
            try:
                man = restore.read_manifest(p)
                doms = man.get("domains") or []
                created_at = str(man.get("created_at") or "")
                item.update(
                    mode=str(man.get("mode") or ""),
                    created_at=created_at,
                    note=str(man.get("note") or ""),
                    domains=[d.get("name") for d in doms],
                    total_rows=sum(
                        int(t.get("rows") or 0)
                        for d in doms
                        for t in (d.get("tables") or [])
                    ),
                    total_files=sum(
                        int(f.get("count") or 0)
                        for d in doms
                        for f in (d.get("files") or [])
                    ),
                    server_version=str(man.get("server_version") or ""),
                )
            except dump.BackupError:
                item["readable"] = False
            item["_sort_ts"] = _backup_sort_ts(
                item["created_at"], p.name, st.st_mtime)
            out.append(item)
        out.sort(key=lambda x: (x["_sort_ts"], x["_mtime"], x["file"]), reverse=True)
        for item in out:
            item.pop("_sort_ts", None)
            item.pop("_mtime", None)
        return out

    return await run_db(_work)


@router.post("/download-token/{name}")
async def create_download_token(name: str, user: dict = Depends(_require_admin)):
    fname = _validate_backup_name(name)
    path = dump.get_backups_dir() / fname
    if not path.is_file():
        raise HTTPException(status_code=404, detail="备份不存在")
    return {"token": _issue_download_token(fname), "file": fname}


@router.get("/download/{name}")
async def download_backup(
    name: str,
    token: str = Query(""),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    request: Request = None,
):
    fname = _validate_backup_name(name)
    if token:
        if not _verify_download_token(token, fname):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                                detail="无效或过期的下载令牌")
    else:
        user = await get_current_user_optional(credentials, request)
        if user is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                                detail="未登录")
        if bool(user.get("must_change_password", False)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="检测到默认/初始管理员密码仍在使用，请先前往“系统设置”修改密码",
            )
        if str(user.get("role") or "") != "admin":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                detail="仅管理员可访问")
    path = dump.get_backups_dir() / fname
    if not path.is_file():
        raise HTTPException(status_code=404, detail="备份不存在")
    return FileResponse(path, filename=fname, media_type="application/zip")


@router.delete("/{name}")
async def delete_backup(name: str, user: dict = Depends(_require_admin)):
    fname = _validate_backup_name(name)
    if jobs.is_file_in_use(fname):
        raise HTTPException(status_code=409, detail="该备份包正在还原中，无法删除")
    path = dump.get_backups_dir() / fname

    def _work() -> None:
        if not path.is_file():
            raise HTTPException(status_code=404, detail="备份不存在")
        path.unlink()

    await run_db(_work)
    logger.info("backup deleted by %s: %s", user.get("sub"), fname)
    return {"ok": True}


_MIN_FREE_BYTES = 1 * 1024 * 1024 * 1024   # 落盘后磁盘剩余低于 1GB → 拒绝(spec §10)
_FREE_CHECK_EVERY_CHUNKS = 64              # 每写 64MB 复查一次剩余空间


def _sanitize_upload_name(raw_name: str, backups_dir: Path) -> tuple[str, bool]:
    base = os.path.basename(str(raw_name or "").replace("\\", "/")).strip()
    if not base or not base.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="仅支持 .zip 备份包")
    stem = base[:-4]
    if _UPLOAD_NAME_RE.fullmatch(base) and ".." not in base:
        clean_stem = stem
    else:
        clean_stem = re.sub(r"[^A-Za-z0-9_\-.]+", "_", stem)
        while ".." in clean_stem:
            clean_stem = clean_stem.replace("..", "_")
        clean_stem = re.sub(r"_+", "_", clean_stem).strip("._-")
        if len(clean_stem) < 2 or not re.search(r"[A-Za-z0-9]", clean_stem):
            clean_stem = f"backup_upload_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    clean_stem = clean_stem[:96]
    candidate = f"{clean_stem}.zip"
    if (backups_dir / candidate).exists():
        for idx in range(2, 100):
            trial = f"{clean_stem}_{idx}.zip"
            if not (backups_dir / trial).exists():
                candidate = trial
                break
        else:
            candidate = f"{clean_stem}_{datetime.now().strftime('%H%M%S')}_{secrets.token_hex(2)}.zip"
    _validate_backup_name(candidate)
    return candidate, (candidate != base)


@router.post("/upload")
async def upload_backup(file: UploadFile, user: dict = Depends(_require_admin)):
    backups_dir = dump.get_backups_dir()
    fname, renamed = _sanitize_upload_name(file.filename or "", backups_dir)
    dest = backups_dir / fname
    tmp = dest.with_name(dest.name + f".part.{secrets.token_hex(4)}")

    def _free() -> int:
        return shutil.disk_usage(str(dest.parent)).free

    def _save() -> None:
        if _free() < _MIN_FREE_BYTES:
            raise HTTPException(status_code=507, detail="磁盘剩余空间不足,已拒绝上传")
        try:
            with open(tmp, "wb") as f_out:
                n = 0
                while True:
                    chunk = file.file.read(1024 * 1024)
                    if not chunk:
                        break
                    f_out.write(chunk)
                    n += 1
                    if (n % _FREE_CHECK_EVERY_CHUNKS == 0
                            and _free() < _MIN_FREE_BYTES):
                        raise HTTPException(status_code=507,
                                            detail="磁盘剩余空间不足,上传中止")
            if _free() < _MIN_FREE_BYTES:
                raise HTTPException(status_code=507,
                                    detail="磁盘剩余空间不足,已拒绝保存")
            try:
                restore.read_manifest(tmp)
            except dump.BackupError as exc:
                raise HTTPException(status_code=400, detail=f"无效的备份包: {exc}") from exc
            tmp.replace(dest)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    await run_db(_save)
    logger.info("backup uploaded by %s: %s (renamed=%s)", user.get("sub"), fname, renamed)
    return {"ok": True, "file": fname, "renamed": renamed}


@router.post("/inspect")
async def inspect_backup(req: InspectRequest,
                         user: dict = Depends(_require_admin)):
    fname = _validate_backup_name(req.file)
    path = dump.get_backups_dir() / fname

    def _work() -> dict:
        import sqlite3
        from ..db import models
        from ..routers.netguard import _db_path as ng_db_path
        if not path.is_file():
            raise HTTPException(status_code=404, detail="备份不存在")
        try:
            man = restore.read_manifest(path)
        except dump.BackupError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        errs = restore.compat_errors(
            man,
            dump.migration_version(Path(models.DB_PATH), "schema_migrations"),
            dump.migration_version(Path(ng_db_path()), "netguard_v2_migrations"))
        warnings = []
        names = {d.get("name") for d in (man.get("domains") or [])}
        if "accounts" in names:
            warnings.append("导入「账号与安全」后当前登录将失效,需重新登录")
        if "server_config" in names:
            warnings.append("导入「服务器配置文件」会替换本机 secret_key/JWT 密钥,"
                            "所有客户端与登录会话都需重新配置/登录")
        unknown = [n for n in names if n and n not in dm.DOMAINS]
        if unknown:
            warnings.append(f"包内含本服务器不认识的域(将被忽略): {unknown}")
        missing_deps = restore.missing_dependency_domains(man)
        warnings.extend(
            restore.restore_dependency_warnings(
                man, [str(n) for n in names if n]
            )
        )
        target_counts: dict[str, dict[str, int]] = {}
        cdb_path = Path(models.DB_PATH) if models.DB_PATH else None
        ndb_path = Path(ng_db_path())
        conns: dict[str, sqlite3.Connection] = {}
        deadline = time.monotonic() + 5.0
        try:
            for dom_info in (man.get("domains") or []):
                dname = str(dom_info.get("name") or "")
                dom = dm.DOMAINS.get(dname)
                if dom is None:
                    continue
                cur_rows = 0
                for db_key, table in dom.tables:
                    if time.monotonic() > deadline:
                        break
                    p = cdb_path if db_key == "classroom" else ndb_path
                    if p is None or not p.is_file():
                        continue
                    conn = conns.get(db_key)
                    if conn is None:
                        conn = conns[db_key] = sqlite3.connect(p, timeout=5)
                    try:
                        cur_rows += int(conn.execute(
                            f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
                    except sqlite3.Error:
                        pass
                target_counts[dname] = {"rows": cur_rows}
        finally:
            for c in conns.values():
                c.close()
        return {
            "manifest": man,
            "compat_errors": errs,
            "warnings": warnings,
            "missing_dependencies": missing_deps,
            "complete_restore": not bool(missing_deps),
            "target_counts": target_counts,
        }

    return await run_db(_work)


@router.post("/restore")
async def restore_backup(req: RestoreRequest,
                         user: dict = Depends(_require_admin)):
    if req.confirm != "IMPORT":
        raise HTTPException(status_code=400,
                            detail='确认字段必须输入 "IMPORT"')
    fname = _validate_backup_name(req.file)
    _domain_names_valid(req.domains)
    started = await jobs.start_restore(fname, req.domains,
                                       safety_backup=req.safety_backup)
    if not started:
        raise HTTPException(status_code=409, detail="已有备份/导入任务在执行")
    logger.info("restore started by %s: %s domains=%s safety=%s",
                user.get("sub"), fname, req.domains, req.safety_backup)
    return {"ok": True}


@router.get("/jobs/current")
async def current_job(user: dict = Depends(_require_admin)):
    return jobs.job_status()


@router.post("/jobs/cancel")
async def cancel_job(user: dict = Depends(_require_admin)):
    jobs.request_cancel()
    logger.info("backup job cancel requested by %s", user.get("sub"))
    return {"ok": True}

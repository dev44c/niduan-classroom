"""客户端运行日志远程查看路由。

流程：
1. 教师端发起 fetch → 服务端通过 WebSocket 命令客户端上传日志
2. 客户端读取本地日志文件，通过 HTTP POST 上传到服务端
3. 教师端浏览 / 查看 / 搜索 / 删除已上传的日志文件
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import secrets
import shutil
import time
import threading
import tempfile
import zipfile

from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ..auth import require_password_changed
from ..audit import write_audit
from ..config import get_config
from ..websocket.handlers import send_command_to_device

try:
    import multipart  # type: ignore  # noqa: F401
    _MULTIPART_OK = True
except Exception:
    _MULTIPART_OK = False

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/client-logs", tags=["客户端日志"])

# ===== 存储目录 =====

_STORAGE_BASE: Optional[Path] = None


def _get_storage_dir() -> Path:
    global _STORAGE_BASE
    if _STORAGE_BASE is None:
        env_override = os.environ.get("CLASSROOM_CLIENT_LOGS_DIR")
        if env_override:
            _STORAGE_BASE = Path(env_override)
        else:
            from ..config import get_data_dir
            _STORAGE_BASE = get_data_dir() / "client_logs"
    _STORAGE_BASE.mkdir(parents=True, exist_ok=True)
    return _STORAGE_BASE


def cleanup_old_client_logs(max_age_days: int = 30, max_total_mb: int = 1024) -> dict:
    """清理 client_logs 目录：

    - 先按 mtime 删掉 max_age_days 天之前的文件（经存储门面：mode!=local 时同时打墓碑）
    - 若剩余总大小仍超过 max_total_mb，按 mtime 从老到新继续删，直到低于上限
    - 删完后尝试删除空的 device 子目录
    - 第三轮：登记表孤儿龄期清理，避免超期日志残留。

    调用方在异步上下文中必须 to_thread 卸载（本函数现在会碰 sqlite）。
    返回统计字典，便于调用方写入日志/审计。
    """
    from ..file_transfer_utils import rel_under
    from ..storage.service import get_storage

    base = _get_storage_dir()
    stats = {"deleted_old": 0, "deleted_size_limit": 0, "empty_dirs_removed": 0, "total_mb_before": 0.0, "total_mb_after": 0.0}
    if not base.exists():
        return stats
    svc = get_storage()

    def _delete_local(p: Path) -> bool:
        rel = rel_under(base, p)
        try:
            if rel is not None:
                svc.delete_sync("client_logs", rel)
            else:
                p.unlink()
            return True
        except OSError:
            logger.warning("client_logs cleanup: failed to delete %s", p)
            return False

    now = time.time()
    max_age_sec = max_age_days * 86400

    # 收集全部文件 (path, mtime, size)
    files: list[tuple[Path, float, int]] = []
    try:
        for p in base.rglob("*"):
            if p.is_file() and not p.name.endswith(".part"):
                try:
                    st = p.stat()
                    files.append((p, st.st_mtime, st.st_size))
                except Exception:
                    continue
    except Exception:
        return stats

    total_bytes = sum(sz for _, _, sz in files)
    stats["total_mb_before"] = round(total_bytes / (1024 * 1024), 2)

    # 1. 按时间过滤
    survivors: list[tuple[Path, float, int]] = []
    for p, mtime, size in files:
        if now - mtime > max_age_sec:
            if _delete_local(p):
                stats["deleted_old"] += 1
                total_bytes -= size
            else:
                survivors.append((p, mtime, size))
        else:
            survivors.append((p, mtime, size))

    # 2. 按总大小上限过滤（老优先）
    limit_bytes = max_total_mb * 1024 * 1024
    if total_bytes > limit_bytes:
        survivors.sort(key=lambda x: x[1])  # mtime 小的在前
        for p, _, size in survivors:
            if total_bytes <= limit_bytes:
                break
            if _delete_local(p):
                stats["deleted_size_limit"] += 1
                total_bytes -= size

    stats["total_mb_after"] = round(total_bytes / (1024 * 1024), 2)

    # 3. 清理空 device 目录
    try:
        for d in sorted(base.iterdir()):
            if d.is_dir():
                try:
                    d.rmdir()  # 仅空目录才会成功
                    stats["empty_dirs_removed"] += 1
                except OSError:
                    pass
    except Exception:
        pass

    # 4. 登记表孤儿龄期(第三轮)：已驱逐(local_state=0)对象没有本地文件可被前两轮枚举到，
    #    但仍须按保留期删。mode=local 零开销(不查表)。
    return stats


# ===== 上传 token 管理（内存，短期） =====

_upload_tokens: dict[str, dict] = {}
_token_lock = threading.Lock()


def _issue_upload_token(device_id: str, ttl_sec: float = 120.0) -> str:
    token = secrets.token_urlsafe(32)
    with _token_lock:
        # 清理过期
        now = time.time()
        expired = [k for k, v in _upload_tokens.items() if v["expires_at"] < now]
        for k in expired:
            _upload_tokens.pop(k, None)
        _upload_tokens[token] = {
            "device_id": device_id,
            "expires_at": now + ttl_sec,
        }
    return token


def _validate_upload_token(token: str) -> Optional[str]:
    """验证 token，返回 device_id 或 None。"""
    if not token:
        return None
    now = time.time()
    with _token_lock:
        item = _upload_tokens.get(token)
        if item is None:
            return None
        if item["expires_at"] < now:
            _upload_tokens.pop(token, None)
            return None
        return item["device_id"]


# ===== Pydantic Models =====

class FetchLogsRequest(BaseModel):
    device_ids: List[str] = Field(..., min_length=1)
    categories: List[str] = Field(default_factory=list)


class DeleteLogsRequest(BaseModel):
    device_id: str
    filenames: List[str] = Field(..., min_length=1)


class TailRequest(BaseModel):
    device_id: str
    categories: List[str] = Field(default_factory=list)
    interval: float = Field(default=2.0, ge=1.0, le=10.0)


class RetentionSettingRequest(BaseModel):
    retention_days: int = Field(..., ge=1, le=365)


# ===== retention 配置持久化（复用 classroom_app_policy_settings 键值表）=====

_RETENTION_KEY = "clientlogs_retention_days"
_DEFAULT_RETENTION_DAYS = 30


def _get_retention_days() -> int:
    try:
        from ..db.crud import get_app_policy_setting
        raw = get_app_policy_setting(_RETENTION_KEY)
        if raw:
            v = int(raw)
            if 1 <= v <= 365:
                return v
    except Exception as exc:
        logger.warning("get retention_days failed: %s", exc)
    return _DEFAULT_RETENTION_DAYS


def _set_retention_days(days: int) -> int:
    days = max(1, min(365, int(days)))
    from ..db.crud import set_app_policy_setting
    set_app_policy_setting(_RETENTION_KEY, str(days))
    return days


# ===== 日志类别定义 =====

LOG_CATEGORIES = {
    "connector": "连接器日志",
    "announce": "公告日志",
    "watchdog": "看门狗日志",
    "startup": "启动日志",
    "updater": "更新日志",
}


# ===== 工具函数 =====

_SAFE_FILENAME_RE = re.compile(r'^[\w\-. ]+$')


def _sanitize_device_id(device_id: str) -> str:
    """确保 device_id 安全用作目录名。"""
    safe = re.sub(r'[^\w\-.]', '_', str(device_id).strip())
    if not safe or safe in (".", ".."):
        raise HTTPException(status_code=400, detail="无效的 device_id")
    return safe


def _device_log_dir(device_id: str) -> Path:
    return _get_storage_dir() / _sanitize_device_id(device_id)


# ===== 端点 =====

# Tasks live on the server loop; completed entries expire and active work is bounded.
_fetch_tasks: dict[str, dict] = {}
_fetch_workers: dict[str, asyncio.Task] = {}


async def _run_fetch(task_id: str, req: FetchLogsRequest):
    task = _fetch_tasks[task_id]
    try:
        for device_id in dict.fromkeys(req.device_ids):
            token = _issue_upload_token(device_id, ttl_sec=3600)
            _upload_tokens[token]["task_id"] = task_id
            try:
                result = await send_command_to_device(
                    device_id=device_id, module="clientlogs", action="upload",
                    data={"token": token, "categories": req.categories,
                          "stream_upload": True, "timeout": 120},
                    timeout=1800, log_message="fetch client logs",
                )
                task["results"][device_id] = result
            except Exception as exc:
                task["results"][device_id] = {"ok": False, "error": str(exc)}
            finally:
                _upload_tokens.pop(token, None)
        task["status"] = "completed" if all(
            r.get("ok") and not r.get("errors") for r in task["results"].values()
        ) else "failed"
    finally:
        task["finished_at"] = time.time()
        _fetch_workers.pop(task_id, None)


@router.post("/fetch")
async def fetch_logs(req: FetchLogsRequest, request: Request,
                     current_user: dict = Depends(require_password_changed)):
    now = time.time()
    for key, task in list(_fetch_tasks.items()):
        if task.get("finished_at", now) < now - 3600:
            _fetch_tasks.pop(key, None)
    device_ids = list(dict.fromkeys(d.strip() for d in req.device_ids if d.strip()))
    if not device_ids or len(device_ids) > 100:
        raise HTTPException(400, "请选择 1 到 100 台设备")
    for device_id in device_ids:
        _sanitize_device_id(device_id)
    if len(_fetch_workers) >= 8 or len(_fetch_tasks) >= 256:
        raise HTTPException(429, "日志任务过多，请稍后重试")
    if any(set(device_ids) & set(t["device_ids"]) for t in _fetch_tasks.values() if t["status"] == "running"):
        raise HTTPException(409, "该设备正在获取日志，请等待当前任务完成")
    task_id = secrets.token_urlsafe(18)
    _fetch_tasks[task_id] = {
        "task_id": task_id, "status": "running", "device_ids": device_ids,
        "results": {}, "progress": {}, "started_at": now,
    }
    _fetch_workers[task_id] = asyncio.create_task(_run_fetch(
        task_id, FetchLogsRequest(device_ids=device_ids, categories=req.categories)))
    await asyncio.to_thread(write_audit, "client_logs.fetch", "success", current_user, request,
                            detail=f"devices={len(device_ids)}")
    return {"ok": True, "task_id": task_id}


@router.get("/fetch/{task_id}")
async def fetch_status(task_id: str, current_user: dict = Depends(require_password_changed)):
    task = _fetch_tasks.get(task_id)
    if task is None:
        raise HTTPException(404, "日志任务已过期，请重新获取")
    return dict(task)


@router.post("/upload-stream")
async def upload_log_stream(request: Request, token: str, category: str, filename: str,
                            file_index: int = Query(1, ge=1), file_count: int = Query(1, ge=1),
                            total_bytes: int = Query(0, ge=0), completed_bytes: int = Query(0, ge=0)):
    device_id = _validate_upload_token(token)
    if device_id is None:
        raise HTTPException(401, "无效或过期的上传 token")
    task = _fetch_tasks.get(_upload_tokens[token].get("task_id"))
    progress = {"filename": f"{category}/{filename}", "file_index": file_index,
                "file_count": file_count, "total_bytes": total_bytes,
                "received_bytes": completed_bytes, "updated_at": time.time()}
    if task is not None:
        task["progress"][device_id] = progress
    stream = request.stream().__aiter__()

    class StreamFile:
        async def read(self, _size):
            chunk = await asyncio.wait_for(anext(stream, b""), timeout=120)
            progress["received_bytes"] += len(chunk)
            progress["updated_at"] = time.time()
            return chunk

        async def close(self):
            await stream.aclose()

    return await _upload_log_impl(token, category, filename, StreamFile(), max_bytes=1024 * 1024 * 1024)


async def _upload_log_impl(
    token: str = None,
    category: str = None,
    filename: str = None,
    file = None,
    max_bytes: int = 10 * 1024 * 1024,
):
    """客户端上传日志文件（token 鉴权，非 JWT）。"""
    device_id = _validate_upload_token(token)
    if device_id is None:
        raise HTTPException(status_code=401, detail="无效或过期的上传 token")

    # 安全校验文件名 / 类别 —— 与读取端点(read_log_content)使用同一正则,写入前先做
    # 一致性硬化(此前只有文件名 sanitize,类别未 sanitize 就落盘,读端却假定已安全)。
    safe_name = re.sub(r'[^\w\-. ]', '_', str(filename).strip()) or "unknown.log"
    if len(safe_name) > 200:
        safe_name = safe_name[:200]
    safe_cat = re.sub(r'[^\w\-. ]', '_', str(category).strip()) or "unknown"

    if safe_cat in (".", "..") or safe_name in (".", ".."):
        raise HTTPException(400, "无效的日志路径")
    dest_dir = _device_log_dir(device_id) / safe_cat
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / safe_name
    tmp_path = dest_path.with_name(dest_path.name + ".part")

    hasher = hashlib.sha256()
    size = 0
    try:
        try:
            with open(tmp_path, "wb") as f:
                while True:
                    chunk = await file.read(64 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise HTTPException(status_code=413, detail="日志文件超过上传大小限制")
                    hasher.update(chunk)
                    await asyncio.to_thread(f.write, chunk)
        finally:
            try:
                await file.close()
            except Exception:
                pass

        from ..storage.service import get_storage
        rel = f"{dest_dir.parent.name}/{safe_cat}/{safe_name}"
        await asyncio.to_thread(
            get_storage().commit_file_sync, "client_logs", rel, tmp_path,
            size=size, sha256=hasher.hexdigest(),
        )
    except BaseException:
        # 413/校验失败/任何异常：清理半成品 .part,不留孤儿临时文件
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        raise

    logger.info("Received log %s/%s/%s (%d bytes)", device_id, safe_cat, safe_name, size)
    return {"ok": True, "device_id": device_id, "category": safe_cat, "filename": safe_name, "size": size}


def _iso_to_epoch(s: str) -> float:
    """登记表 updated_at(ISO 字符串) → 与本地 st_mtime 同口径的 epoch 秒,转换失败退 0.0。"""
    try:
        return datetime.fromisoformat(str(s)).timestamp()
    except Exception:
        return 0.0


def _scan_log_devices() -> list[dict]:
    """`/devices` 的同步扫描体:本地目录树 ∪ 登记表(mode!=local 时补已驱逐设备/文件的字节数)。

    本地已在场的文件以本地统计为准;登记表仅补"本地已看不到"的行(PENDING/VERIFIED,
    跳过 .part/TOMBSTONE/FAILED),避免同一份文件被本地+登记表重复计数。
    """
    base = _get_storage_dir()
    stats: dict[str, dict] = {}
    local_files: set[str] = set()

    if base.exists():
        for d in sorted(base.iterdir()):
            if not d.is_dir():
                continue
            file_count = 0
            total_size = 0
            for f in d.rglob("*"):
                if not f.is_file() or f.name.endswith(".part"):
                    continue
                try:
                    total_size += f.stat().st_size
                except Exception:
                    continue
                file_count += 1
                local_files.add(f.relative_to(base).as_posix())
            stats[d.name] = {"device_id": d.name, "file_count": file_count, "total_size": total_size}

    from ..storage.service import get_storage
    return sorted(stats.values(), key=lambda x: x["device_id"])


def _scan_log_files(device_id: str) -> list[dict]:
    """`/files` 的同步扫描体:本地目录 ∪ 登记表(mode!=local),单设备清单。

    登记独有(已驱逐)条目标 `evicted: True`——下载时经 read_log_content 的
    ensure_local 拉回;本地已有的条目以本地为准,不重复出现。
    """
    base = _device_log_dir(device_id)
    files: list[dict] = []
    seen: set[tuple[str, str]] = set()

    if base.exists():
        for cat_dir in sorted(base.iterdir()):
            if not cat_dir.is_dir():
                continue
            category = cat_dir.name
            for f in sorted(cat_dir.iterdir()):
                if not f.is_file() or f.name.endswith(".part"):
                    continue
                try:
                    stat = f.stat()
                except Exception:
                    continue
                seen.add((category, f.name))
                files.append({
                    "category": category,
                    "filename": f.name,
                    "size": stat.st_size,
                    "modified_at": stat.st_mtime,
                    "category_label": LOG_CATEGORIES.get(category, category),
                })

    from ..storage.service import get_storage
    return files


@router.get("/devices")
async def list_log_devices(
    current_user: dict = Depends(require_password_changed),
):
    """列出所有有日志的设备。"""
    devices = await asyncio.to_thread(_scan_log_devices)
    return {"ok": True, "devices": devices}


@router.get("/files")
async def list_log_files(
    device_id: str = Query(...),
    current_user: dict = Depends(require_password_changed),
):
    """列出某设备已上传的日志文件。"""
    safe_device_id = _sanitize_device_id(device_id)
    files = await asyncio.to_thread(_scan_log_files, safe_device_id)
    return {"ok": True, "files": files}


@router.get("/export")
async def export_logs(device_id: str, current_user: dict = Depends(require_password_changed)):
    safe_id = _sanitize_device_id(device_id)
    files = await asyncio.to_thread(_scan_log_files, safe_id)
    if not files:
        raise HTTPException(404, "当前设备没有已获取的日志")
    from ..storage.service import get_storage
    from ..storage.backend import ObjectNotFound, StorageUnavailable
    fd, name = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    archive_path = Path(name)

    def append_file(path, arcname):
        with zipfile.ZipFile(archive_path, "a", zipfile.ZIP_DEFLATED) as archive:
            archive.write(path, arcname)

    try:
        for item in files:
            arcname = f"{item['category']}/{item['filename']}"
            path = await get_storage().ensure_local("client_logs", f"{safe_id}/{arcname}")
            await asyncio.to_thread(append_file, path, arcname)
        return FileResponse(archive_path, media_type="application/zip", filename=f"logs-{safe_id}.zip",
                            background=BackgroundTask(archive_path.unlink, missing_ok=True))
    except BaseException as exc:
        archive_path.unlink(missing_ok=True)
        if isinstance(exc, ObjectNotFound):
            raise HTTPException(404, "日志已被删除，请刷新列表后重试") from exc
        if isinstance(exc, StorageUnavailable):
            raise HTTPException(503, "日志存储暂不可用，请稍后重试") from exc
        raise


@router.get("/content")
async def read_log_content(
    device_id: str = Query(...),
    category: str = Query(...),
    filename: str = Query(...),
    offset: int = Query(0, ge=0),
    limit: int = Query(2000, ge=1, le=10000),
    search: str = Query("", max_length=200),
    current_user: dict = Depends(require_password_changed),
):
    """读取日志文件内容（按行分页，支持搜索）。"""
    safe_name = re.sub(r'[^\w\-. ]', '_', filename.strip())
    safe_cat = re.sub(r'[^\w\-. ]', '_', category.strip())
    safe_device_id = _sanitize_device_id(device_id)
    rel = f"{safe_device_id}/{safe_cat}/{safe_name}"

    from ..storage.backend import ObjectNotFound, StorageUnavailable
    from ..storage.service import get_storage
    try:
        file_path = await get_storage().ensure_local("client_logs", rel)
    except ObjectNotFound:
        raise HTTPException(status_code=404, detail="日志文件不存在")
    except StorageUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"存储暂不可用: {exc}")

    return await asyncio.to_thread(_read_log_lines, file_path, offset, limit, search)


def _read_log_lines(file_path: Path, offset: int, limit: int, search: str) -> dict:
    lines: list[dict] = []
    total_lines = 0
    matched_lines = 0
    search_lower = search.strip().lower() if search else ""

    try:
        # 尝试 utf-8，失败则回退 gbk（中文 Windows 常见编码）
        encoding = "utf-8"
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                f.read(4096)
        except UnicodeDecodeError:
            encoding = "gbk"
        with open(file_path, "r", encoding=encoding, errors="replace") as f:
            for i, raw_line in enumerate(f):
                total_lines = i + 1
                line = raw_line.rstrip("\n\r")

                if search_lower and search_lower not in line.lower():
                    continue

                matched_lines += 1

                if matched_lines <= offset:
                    continue
                if len(lines) >= limit:
                    continue  # keep counting matched_lines

                lines.append({
                    "no": i + 1,
                    "text": line,
                })
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取失败: {e}")

    return {
        "ok": True,
        "total_lines": total_lines,
        "matched_lines": matched_lines,
        "offset": offset,
        "limit": limit,
        "lines": lines,
    }


def _delete_client_log_files(device_id: str, filenames: list[str]) -> list[str]:
    """`/files` DELETE 的同步删除体:facade delete_sync 无条件调用(不做 exists 门控)——
    即使本地已被驱逐、只剩登记表 VERIFIED 行,也照样打墓碑,否则联合清单里的"驱逐条目"
    永远删不掉。delete_sync 内部 unlink 用 missing_ok=True,本地缺失不是错误;仅当本地
    unlink 因占用等原因抛 OSError 时才记日志继续(DB 墓碑已在异常之前落定,删除意图不丢)。
    """
    base = _device_log_dir(device_id)
    from ..storage.service import get_storage
    svc = get_storage()
    deleted: list[str] = []
    touched_parents: set[Path] = set()
    for fn in filenames:
        # filenames 格式: "category/filename"
        parts = fn.split("/", 1)
        if len(parts) != 2:
            continue
        safe_cat = re.sub(r'[^\w\-. ]', '_', parts[0].strip())
        safe_name = re.sub(r'[^\w\-. ]', '_', parts[1].strip())
        rel = f"{base.name}/{safe_cat}/{safe_name}"
        try:
            svc.delete_sync("client_logs", rel)
        except OSError:
            logger.warning("client_logs delete: local unlink failed for %s", rel)
        deleted.append(fn)
        touched_parents.add(base / safe_cat)

    # 清理已变空的 category 子目录
    for parent in touched_parents:
        try:
            if parent.exists() and not any(parent.iterdir()):
                parent.rmdir()
        except Exception:
            pass

    # 如果设备目录为空则清理
    try:
        if base.exists() and not any(base.iterdir()):
            base.rmdir()
    except Exception:
        pass

    return deleted


def _delete_device_log_prefix(device_id: str) -> None:
    """`/device` DELETE 的同步删除体:整设备前缀经 facade 批量打墓碑 + 本地兜底 rmtree。"""
    base = _device_log_dir(device_id)
    from ..storage.service import get_storage
    try:
        get_storage().delete_prefix_sync("client_logs", f"{base.name}/")
    except Exception:
        logger.warning("client_logs delete_device: delete_prefix_sync failed for %s", base.name)
    if base.exists():
        shutil.rmtree(base, ignore_errors=True)


@router.delete("/files")
async def delete_log_files(
    req: DeleteLogsRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """删除指定设备的日志文件。"""
    deleted = await asyncio.to_thread(_delete_client_log_files, req.device_id, req.filenames)

    write_audit(
        "client_logs.delete",
        "success",
        current_user,
        request,
        detail=f"device={req.device_id} deleted={len(deleted)}",
    )
    return {"ok": True, "deleted": deleted}


@router.delete("/device")
async def delete_device_logs(
    device_id: str = Query(...),
    clear_client: bool = Query(False, description="是否同时清空客户端本地日志"),
    keep_recent_hours: float = Query(1.0, ge=0.0, le=168.0, description="清空客户端时保留最近 N 小时"),
    request: Request = None,
    current_user: dict = Depends(require_password_changed),
):
    """删除某设备的全部日志（服务端副本）。

    若 clear_client=true，会额外向该设备下发 clear_local_logs 命令，清空客户端本地日志，
    保留最近 keep_recent_hours 小时内的日志行（当前正在发生的问题仍可查）。
    """
    await asyncio.to_thread(_delete_device_log_prefix, device_id)

    client_result = None
    if clear_client:
        try:
            client_result = await send_command_to_device(
                device_id=device_id,
                module="clientlogs",
                action="clear_local_logs",
                data={"keep_recent_hours": float(keep_recent_hours)},
                timeout=15.0,
                log_message="clear client local logs",
            )
        except Exception as e:
            logger.warning("clear_local_logs dispatch failed for %s: %s", device_id, e)
            client_result = {"ok": False, "error": str(e)}

    detail = f"device={device_id}"
    if clear_client:
        detail += f" clear_client=1 keep_hours={keep_recent_hours}"
    write_audit(
        "client_logs.delete_all",
        "success",
        current_user,
        request,
        detail=detail,
    )
    return {"ok": True, "client_result": client_result}


@router.get("/retention")
async def get_retention(
    current_user: dict = Depends(require_password_changed),
):
    """读取全局客户端日志有效期（天）。"""
    return {"ok": True, "retention_days": _get_retention_days()}


@router.post("/retention")
async def set_retention(
    req: RetentionSettingRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """设置全局客户端日志有效期；向所有在线客户端下发新值。

    超过该天数的日志由客户端自身后台清理。
    """
    days = _set_retention_days(req.retention_days)
    logger.info("retention_days set to %d by %s", days, current_user.get("username", ""))

    # 向所有在线客户端广播新 retention（离线设备会在下次连接时通过 sync provider 同步）
    broadcast_count = 0
    broadcast_ok = 0
    try:
        from ..websocket.hub import device_hub
        conns = device_hub.get_all_connections()
        online_ids = list(conns.keys())
        broadcast_count = len(online_ids)
        if online_ids:
            msg = {
                "type": "sync",
                "module": "clientlogs",
                "action": "set_retention",
                "data": {"retention_days": days},
            }
            results = await device_hub.send_to_devices(online_ids, msg)
            broadcast_ok = sum(1 for v in results.values() if v)
            logger.info(
                "retention push: %d/%d devices delivered",
                broadcast_ok, broadcast_count,
            )
    except Exception as e:
        logger.warning("broadcast retention update failed: %s", e)

    write_audit(
        "client_logs.retention_set",
        "success",
        current_user,
        request,
        detail=f"retention_days={days}",
    )
    return {
        "ok": True,
        "retention_days": days,
        "broadcast": {"delivered": broadcast_ok, "total_online": broadcast_count},
    }


# ===== 实时 tail =====

@router.post("/start-tail")
async def start_tail(
    req: TailRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """命令客户端开始实时推送日志。"""
    try:
        resp = await send_command_to_device(
            device_id=req.device_id,
            module="clientlogs",
            action="start_tail",
            data={
                "categories": req.categories,
                "interval": req.interval,
            },
            timeout=10.0,
            log_message="start log tail",
        )
        return {"ok": True, "result": resp}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@router.post("/stop-tail")
async def stop_tail(
    device_id: str = Query(...),
    request: Request = None,
    current_user: dict = Depends(require_password_changed),
):
    """命令客户端停止实时推送日志。"""
    try:
        resp = await send_command_to_device(
            device_id=device_id,
            module="clientlogs",
            action="stop_tail",
            timeout=10.0,
            log_message="stop log tail",
        )
        return {"ok": True, "result": resp}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ===== 条件注册 multipart 上传路由 =====

if _MULTIPART_OK:
    from fastapi import UploadFile, File, Form

    async def _upload_log_route(
        token: str = Form(...),
        category: str = Form(...),
        filename: str = Form(...),
        file: UploadFile = File(...),
    ):
        return await _upload_log_impl(token=token, category=category, filename=filename, file=file)

    router.post("/upload")(_upload_log_route)
else:
    @router.post("/upload")
    async def _upload_log_unavailable():
        raise HTTPException(status_code=500, detail='python-multipart is not installed')

"""文件下发与作业回收（基础流程）。"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from email.message import Message
from pathlib import Path
from typing import List, Optional
from urllib.parse import unquote, unquote_to_bytes, urlparse

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field

from ..audit import write_audit
from ..auth import require_password_changed
from ..authz import require_admin
from ..scoping import assert_device_scope, creator_filter_for, current_username, is_admin, visible_device_ids
from ..config import ensure_data_dir, get_config
from ..db import get_command_target_ids_by_group_ids
from ..db import crud
from ..db.aio import run_db
from ..db.crud import (
    now_iso,
    create_file_dispatch_history,
    list_file_dispatch_history,
    # 文件库（下发文件资产）
    get_file_asset_by_file_id,
    get_file_asset_by_hash,
    create_file_asset,
    update_file_asset_created_at,
    touch_file_asset_usage,
    list_file_assets,
    delete_file_assets,
    get_file_dispatch_device_statuses_by_file,
    get_latest_dispatch_id_by_file,
    list_active_file_dispatches,
    cancel_dispatch_device_statuses,
    cancel_pending_file_dispatch_commands,
    cancel_unsettled_dispatch_rows_by_file,
    get_unsettled_dispatch_device_ids_by_file,
    update_dispatch_device_status_by_file,
    # 设备 + P2P 中继配置
    get_device,
    get_p2p_relay_enabled,
    get_p2p_relay_config,
    # 文件锁定
    create_file_lock,
    delete_file_lock,
    get_device_file_locks,
    list_all_file_locks,
    batch_create_file_locks,
    batch_delete_file_locks,
    # 提交会话
    create_file_submission_session,
    get_file_submission_session,
    close_file_submission_session,
    list_active_submission_sessions,
    list_all_submission_sessions,
    # 提交记录
    create_file_submission,
    get_file_submission,
    list_pending_submissions,
    list_submissions_by_session,
    approve_file_submission,
    reject_file_submission,
    mark_submission_uploaded,
    expire_old_submissions,
)
from ..file_transfer_listing import (
    bundle_submissions,
    delete_collection as delete_submission_collection,
    delete_submission,
    get_submission_file_path,
    list_collections as list_submission_collections,
    list_submissions as list_submission_items,
)
from ..file_transfer_tokens import file_transfer_tokens, make_relay_download_token
from ..websocket import relay_coordinator
from ..file_transfer_utils import (
    rel_under as _rel_under,
    sanitize_collection as _sanitize_collection,
    sanitize_filename as _sanitize_filename,
    validate_file_id as _validate_file_id,
)
from ..websocket.handlers import (
    replay_pending_commands,
    send_command_to_device,
    send_command_or_enqueue,
    send_command_nowait_or_enqueue,
)
from ..websocket import device_hub
from ..storage.backend import ObjectNotFound, StorageUnavailable
from ..storage.service import get_storage
from ..rule_dedup import enforce_no_duplicate

from ..license_guard import require_feature
router = APIRouter(prefix="/api/files", tags=["文件下发/作业回收"], dependencies=[Depends(require_feature("filetransfer"))])
logger = logging.getLogger(__name__)

# 保持对后台任务的强引用，避免 asyncio 在任务完成前回收（Phase B 中继派发 / 下发前 prewarm 预热）
_background_tasks: set = set()

# FastAPI 的 UploadFile/FormData 依赖 python-multipart；为了让“仅运行部分单元测试”的环境也能 import，
# 这里做一次软检测：未安装时仍可使用分片上传、回收记录查询等接口，但 /upload 与 /submit(multipart) 会报错。
try:
    import multipart  # type: ignore  # noqa: F401

    _MULTIPART_OK = True
except Exception:
    _MULTIPART_OK = False


class FileDispatchRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    file_id: str
    save_as: str = ""  # 客户端保存文件名（可选）
    save_dir: str = ""  # 客户端保存目录（可选，如 desktop/documents/downloads_system 或绝对路径）
    overwrite: bool = False  # 如果文件已存在是否覆盖
    post_action: str = "none"  # 下发完毕后的操作：none / run / run_admin / open_dir / extract
    extract_dir: str = ""  # 解压目标目录（仅 post_action=extract 时使用）
    run_args: str = ""  # 运行参数（仅 post_action=run / run_admin 时使用，批量静默安装）


class DirectUrlDispatchRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    url: str  # 直链下载地址（http/https）
    filename: str = ""  # 客户端保存文件名（可选，默认从 URL 推断）
    save_dir: str = ""
    overwrite: bool = False
    post_action: str = "none"
    extract_dir: str = ""
    run_args: str = ""  # 运行参数（仅 post_action=run / run_admin 时使用，批量静默安装）


def _filename_from_content_disposition(value: str) -> str:
    """解析 Content-Disposition 的 filename / RFC 5987 filename*。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    # email.message 在同时存在 filename= 与 filename*= 时会偏向前者；HTTP 的
    # RFC 5987 规则要求优先使用 filename*，因此先显式解析它。
    match = re.search(r"(?:^|;)\s*filename\*\s*=\s*(\"[^\"]*\"|[^;]*)", raw, re.IGNORECASE)
    if match:
        encoded = match.group(1).strip().strip('"')
        charset = "utf-8"
        payload = encoded
        rfc5987_parts = encoded.split("'", 2)
        if len(rfc5987_parts) == 3:
            charset, _language, payload = rfc5987_parts
            charset = charset or "utf-8"
        try:
            return unquote_to_bytes(payload).decode(charset, errors="replace").strip()
        except Exception:
            try:
                return unquote(payload).strip()
            except Exception:
                pass
    try:
        msg = Message()
        msg["Content-Disposition"] = raw
        return str(msg.get_filename() or "").strip()
    except Exception:
        return ""


def _url_path_filename(url: str) -> str:
    try:
        parsed = urlparse(str(url or ""))
        return unquote(parsed.path.rsplit("/", 1)[-1]) if parsed.path else ""
    except Exception:
        return ""


def _response_size(headers: httpx.Headers) -> int:
    content_encoding = str(headers.get("content-encoding", "") or "").strip().lower()
    if content_encoding and content_encoding != "identity":
        # httpx.iter_bytes 会透明解压，压缩后的 Content-Length 不能拿来做落盘
        # 文件大小校验，否则客户端下载成功后会被误判 size mismatch。
        return 0
    content_range = str(headers.get("content-range", "") or "")
    if "/" in content_range:
        tail = content_range.rsplit("/", 1)[-1].strip()
        if tail.isdigit():
            return int(tail)
    try:
        return max(0, int(headers.get("content-length", "0") or "0"))
    except Exception:
        return 0


async def _probe_direct_url_metadata(url: str) -> tuple[str, int]:
    """只读取响应头，获取直链服务器声明的真实文件名和大小。

    优先 HEAD；部分下载站只在 GET 响应里返回 Content-Disposition，因此缺少
    文件名时再发一个 Range GET，并在读取正文前关闭响应。
    """
    timeout = httpx.Timeout(connect=8.0, read=10.0, write=10.0, pool=8.0)
    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=True,
        trust_env=False,
        verify=False,
    ) as client:
        filename = ""
        size = 0
        final_url = url
        try:
            response = await client.head(url)
            if response.status_code < 400:
                filename = _filename_from_content_disposition(
                    response.headers.get("content-disposition", "")
                )
                size = _response_size(response.headers)
                final_url = str(response.url)
        except Exception:
            pass

        if not filename:
            try:
                async with client.stream("GET", url, headers={"Range": "bytes=0-0"}) as response:
                    if response.status_code < 400:
                        filename = _filename_from_content_disposition(
                            response.headers.get("content-disposition", "")
                        )
                        size = _response_size(response.headers) or size
                        final_url = str(response.url)
            except Exception:
                pass

        return filename or _url_path_filename(final_url), size


class LocalBrowseRequest(BaseModel):
    """本机文件浏览 (仅 localhost 访问)。path 为空时返回驱动器列表。"""
    path: str = ""


class LocalRegisterRequest(BaseModel):
    """登记一个服务端本机绝对路径,作为下发文件源 (不复制)。"""
    path: str


class FileCollectRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    collection: str  # 作业回收批次/目录名（服务端会做安全清洗）
    scope: Optional[dict] = None  # 透传给客户端，用于更细粒度回收范围（MVP：dict 结构校验由客户端负责）
    source_dir: str = ""  # 回收源目录（预设标识如 desktop/documents 或绝对路径），留空则使用客户端默认 homework_dir
    source_paths: Optional[List[str]] = None  # 指定回收的文件/目录路径列表（远程浏览选定），优先于 source_dir+scope


class SubmissionsCollectionsResponse(BaseModel):
    ok: bool = True
    collections: list[dict]


class SubmissionsListResponse(BaseModel):
    ok: bool = True
    submissions: list[dict]


class SubmissionsBundleItem(BaseModel):
    device_id: str
    filename: str


class SubmissionsBundleRequest(BaseModel):
    collection: str
    items: list[SubmissionsBundleItem] = Field(default_factory=list)
    bundle_name: str = ""


class SubmitCompleteRequest(BaseModel):
    total_size: int = 0
    sha256: str = ""


class DispatchHistoryResponse(BaseModel):
    ok: bool = True
    history: list[dict]


class FilePrecheckRequest(BaseModel):
    """上传前去重预检：浏览器先算好哈希来问服务端是否已有同内容文件。"""
    sha256: str
    size: int = 0
    quick_key: str = ""
    filename: str = ""


class LibraryDeleteRequest(BaseModel):
    file_ids: List[str] = Field(default_factory=list)


# ========== 远程文件管理 ==========


class BrowseDirectoryRequest(BaseModel):
    device_id: str
    path: str = ""
    page: int = 1
    page_size: int = 50


class DeleteFilesRequest(BaseModel):
    device_id: str
    paths: List[str] = Field(default_factory=list)


_FUSE_PREFIXES = (
    "c:/windows", "c:/program files", "c:/program files (x86)", "c:/programdata",
)


def _is_fuse_path(path: str) -> bool:
    """deny_all 不允许施加的系统路径：盘根 / Windows / Program Files / ProgramData。"""
    p = str(path or "").replace("\\", "/").rstrip("/").casefold()
    if len(p) <= 2:          # "c:"（盘根）或空
        return True
    return any(p == f or p.startswith(f + "/") for f in _FUSE_PREFIXES)


class LockFilesRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    paths: List[str] = Field(default_factory=list)
    reason: str = ""
    level: str = "readonly"          # readonly | deny_all


class InterceptRuleBody(BaseModel):
    rule_type: str                   # ext | keyword
    pattern: str
    layer: str = "global"            # global | group | device
    target_id: str = ""
    note: str = ""
    force: bool = False               # 继承链跨层重复时，前端确认后置 True 跳过阻断


class InterceptRuleUpdateBody(BaseModel):
    pattern: Optional[str] = None
    enabled: Optional[bool] = None
    note: Optional[str] = None
    force: bool = False


class InterceptExceptionBody(BaseModel):
    dir_path: str
    layer: str = "global"
    target_id: str = ""
    note: str = ""
    force: bool = False               # 继承链跨层重复时，前端确认后置 True 跳过阻断


class InterceptExceptionUpdateBody(BaseModel):
    dir_path: Optional[str] = None
    enabled: Optional[bool] = None
    note: Optional[str] = None
    force: bool = False


class UnlockFilesRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    paths: List[str] = Field(default_factory=list)


class FileLockResponse(BaseModel):
    ok: bool = True
    locks: list[dict] = Field(default_factory=list)


class FileControlEnableOverrideBody(BaseModel):
    layer: str = "global"             # global | group | device
    target_id: str = ""
    enabled: Optional[bool] = None    # None = clear override (inherit parent)


class FileControlResetOverridesBody(BaseModel):
    scope: str = "all"                # all | groups | devices
    targets: Optional[List[dict]] = None


class FileControlSyncBody(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)


# ========== 学生提交会话 ==========


class StartSubmissionSessionRequest(BaseModel):
    title: str = ""
    allowed_extensions: List[str] = Field(default_factory=list)
    max_files: int = 10
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    expires_minutes: int = 30
    # 单文件上限（字节）。0 = 继承服务端全局默认 max_submission_file_bytes。
    max_file_bytes: int = 0


class SubmissionSessionResponse(BaseModel):
    ok: bool = True
    session: dict = Field(default_factory=dict)
    delivered: int = 0
    failed: int = 0


class SubmissionSessionsListResponse(BaseModel):
    ok: bool = True
    sessions: list[dict] = Field(default_factory=list)


class PendingSubmissionsResponse(BaseModel):
    ok: bool = True
    submissions: list[dict] = Field(default_factory=list)


class ApproveSubmissionRequest(BaseModel):
    submission_id: int


class RejectSubmissionRequest(BaseModel):
    submission_id: int
    reason: str = ""


def _sanitize_device_ids(device_ids: List[str]) -> List[str]:
    cleaned: List[str] = []
    seen = set()
    for device_id in device_ids or []:
        if not isinstance(device_id, str):
            continue
        value = device_id.strip()
        if not value or len(value) > 64:
            continue
        if value in seen:
            continue
        seen.add(value)
        cleaned.append(value)
    return cleaned


def _sanitize_group_ids(group_ids: List[int]) -> List[int]:
    cleaned: List[int] = []
    seen = set()
    for group_id in group_ids or []:
        try:
            value = int(group_id)
        except Exception:
            continue
        if value <= 0 or value in seen:
            continue
        seen.add(value)
        cleaned.append(value)
    return cleaned


def _resolve_target_device_ids(device_ids: List[str], group_ids: List[int]) -> List[str]:
    targets: List[str] = []
    seen = set()

    for device_id in _sanitize_device_ids(device_ids):
        if device_id in seen:
            continue
        seen.add(device_id)
        targets.append(device_id)

    clean_groups = _sanitize_group_ids(group_ids)
    if clean_groups:
        for device_id in get_command_target_ids_by_group_ids(clean_groups):
            if device_id in seen:
                continue
            seen.add(device_id)
            targets.append(device_id)

    return targets

def _ensure_file_transfer_dirs() -> tuple[Path, Path, Path]:
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    if not bool(getattr(ft_cfg, "enabled", True)):
        raise HTTPException(status_code=403, detail="文件下发/作业回收功能已禁用")

    # 动态应用 max_tokens，避免配置修改后不生效
    try:
        file_transfer_tokens.configure(max_tokens=int(getattr(ft_cfg, "max_tokens", 5000) or 5000))
    except Exception:
        pass

    data_dir = ensure_data_dir()
    base_dir_name = _sanitize_filename(str(getattr(ft_cfg, "base_dir_name", "file_transfer") or "file_transfer"), fallback="file_transfer")
    outgoing_dir_name = _sanitize_filename(str(getattr(ft_cfg, "outgoing_dir_name", "outgoing") or "outgoing"), fallback="outgoing")
    submissions_dir_name = _sanitize_filename(str(getattr(ft_cfg, "submissions_dir_name", "submissions") or "submissions"), fallback="submissions")

    base_dir = data_dir / base_dir_name
    outgoing_dir = base_dir / outgoing_dir_name
    submissions_dir = base_dir / submissions_dir_name
    outgoing_dir.mkdir(parents=True, exist_ok=True)
    submissions_dir.mkdir(parents=True, exist_ok=True)
    return base_dir, outgoing_dir, submissions_dir


def _ft_relpath(p: Path) -> str:
    """把 file_transfer 区内的绝对路径转成存储门面用的区内相对路径。"""
    base_dir, _, _ = _ensure_file_transfer_dirs()
    return p.relative_to(base_dir).as_posix()


def _should_prewarm(strategy: str, use_direct: bool, mode: str) -> bool:
    """是否在下发时后台把冷文件从远端拉回本地(仅当客户端最终会从本服务端下载时才值得)。"""
    if mode == "local":
        return False
    if strategy == "stream_through":
        return False
    if use_direct:
        return False
    return True


def _direct_link_payload(common: dict, link: str, file_id: str) -> dict:
    """把通用 payload 改造成「直链下发」形态:换 download_path、指向直链刷新端点。
    sha256/size 沿用 common(来自 meta)→ 客户端会校验,直连也不怕坏字节/超大。
    """
    p = dict(common)
    p["download_path"] = link
    p["token_refresh_path"] = f"/api/files/download/direct-link?file_id={file_id}"
    return p


# ========== 远程大文件拉取登记表 (remote-pull) ==========


class _RemotePullRegistry:
    """内存登记表：transfer_id -> 学生端→服务端拉取任务状态。带 TTL 清理。

    服务端重启会丢失（与 file_transfer_tokens 一致，MVP 可接受：重新发起即可）。
    状态机：pending -> uploading -> ready -> (fetch 后清理) / error
    """

    def __init__(self, ttl_sec: float = 3600.0):
        self._ttl = float(ttl_sec)
        self._lock = threading.Lock()
        self._items: dict[str, dict] = {}

    def create(self, *, transfer_id: str, device_id: str, path: str, folder: Path, fetch_token: str) -> dict:
        with self._lock:
            item = {
                "transfer_id": transfer_id,
                "device_id": device_id,
                "path": path,
                "display_name": Path(path).name or "file.bin",
                "folder": str(folder),
                "dest": "",
                "fetch_token": fetch_token,
                "status": "pending",
                "filename": "",
                "size": 0,
                "sha256": "",
                "progress": 0.0,
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "error": "",
                "created_at": time.time(),
                "updated_at": time.time(),
            }
            self._items[transfer_id] = item
            return dict(item)

    def get(self, transfer_id: str) -> Optional[dict]:
        with self._lock:
            item = self._items.get(transfer_id)
            return dict(item) if item else None

    def update(self, transfer_id: str, **fields) -> Optional[dict]:
        with self._lock:
            item = self._items.get(transfer_id)
            if not item:
                return None
            item.update(fields)
            item["updated_at"] = time.time()
            return dict(item)

    def remove(self, transfer_id: str) -> Optional[dict]:
        with self._lock:
            return self._items.pop(transfer_id, None)

    def sweep(self) -> list[str]:
        """删除超时项，返回需要清理磁盘的 folder 路径列表。"""
        now = time.time()
        stale: list[str] = []
        with self._lock:
            for tid in list(self._items.keys()):
                item = self._items[tid]
                if now - float(item.get("created_at", now)) > self._ttl:
                    stale.append(str(item.get("folder", "")))
                    self._items.pop(tid, None)
        return stale


remote_pull_registry = _RemotePullRegistry()


class _DeviceCopyRegistry:
    """内存登记表：copy_id -> 跨设备直接复制两阶段任务状态（pulling → dispatching / failed）。"""

    def __init__(self, ttl_sec: float = 21600.0):
        self._ttl = float(ttl_sec)
        self._lock = threading.Lock()
        self._items: dict[str, dict] = {}

    def create(
        self,
        *,
        copy_id: str,
        batch_id: str,
        source_device_id: str,
        source_path: str,
        filename: str,
        target_device_ids: list[str],
        save_dir: str,
        overwrite: bool,
        save_to_library: bool,
        post_action: str,
        extract_dir: str,
        run_args: str,
        origin: str,
        creator: str,
        current_user: dict,
        is_dir: bool = False,
        transport: str = "server_relay",
    ) -> dict:
        with self._lock:
            now = time.time()
            item = {
                "copy_id": copy_id,
                "batch_id": batch_id,
                "source_device_id": source_device_id,
                "source_path": source_path,
                "filename": filename or Path(source_path).name or "file.bin",
                "is_dir": bool(is_dir),
                "transport": str(transport or "server_relay"),
                "target_device_ids": list(target_device_ids),
                "save_dir": save_dir,
                "overwrite": bool(overwrite),
                "save_to_library": bool(save_to_library),
                "post_action": post_action,
                "extract_dir": extract_dir,
                "run_args": run_args,
                "origin": origin,
                "creator": creator,
                "current_user": dict(current_user or {}),
                "stage": "pulling",
                "dispatch_started": False,
                "pull_progress": 0.0,
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "file_id": "",
                "save_as": "",
                "size": 0,
                "sha256": "",
                "results": {},
                "queued_count": 0,
                "error": "",
                "created_at": now,
                "updated_at": now,
            }
            self._items[copy_id] = item
            return dict(item)

    def get(self, copy_id: str) -> Optional[dict]:
        with self._lock:
            item = self._items.get(copy_id)
            return dict(item) if item else None

    def update(self, copy_id: str, **fields) -> Optional[dict]:
        with self._lock:
            item = self._items.get(copy_id)
            if not item:
                return None
            item.update(fields)
            item["updated_at"] = time.time()
            return dict(item)

    def claim_dispatch(self, copy_id: str) -> Optional[dict]:
        """原子认领阶段 2 下发权，避免客户端重发 /finish 时重复派发。"""
        with self._lock:
            item = self._items.get(copy_id)
            if not item or item.get("dispatch_started"):
                return None
            item["dispatch_started"] = True
            item["updated_at"] = time.time()
            return dict(item)

    def sweep(self) -> int:
        now = time.time()
        removed = 0
        with self._lock:
            for cid in list(self._items.keys()):
                item = self._items[cid]
                if now - float(item.get("created_at", now)) > self._ttl:
                    self._items.pop(cid, None)
                    removed += 1
        return removed


device_copy_registry = _DeviceCopyRegistry()


def _remote_pull_folder(base_dir: Path, transfer_id: str) -> Path:
    safe = _sanitize_filename(transfer_id, fallback="transfer")
    return base_dir / "remote_pull" / safe


def _sweep_ephemeral_outgoing(outgoing_dir: Path, ttl_sec: float = 21600.0) -> None:
    """机会式清理超过 TTL 且无进行中下发的临时跨机复制中转目录（ephemeral=true）。"""
    try:
        if not outgoing_dir.is_dir():
            return
        cutoff = time.time() - float(ttl_sec)
        for child in outgoing_dir.iterdir():
            if not child.is_dir():
                continue
            meta_path = child / "meta.json"
            if not meta_path.is_file():
                continue
            try:
                if meta_path.stat().st_mtime >= cutoff:
                    continue
                with open(meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f) or {}
                if not meta.get("ephemeral"):
                    continue
                if _file_id_has_active_dispatch(child.name):
                    continue
                shutil.rmtree(child, ignore_errors=True)
            except Exception:
                continue
    except Exception:
        pass


def _sweep_remote_pull(base_dir: Path) -> None:
    """机会式清理：删除登记表中超时项及其暂存目录，同时清理过期临时中转 outgoing。"""
    device_copy_registry.sweep()
    for folder in remote_pull_registry.sweep():
        try:
            if folder:
                shutil.rmtree(folder, ignore_errors=True)
        except Exception:
            pass
    # 兜底：删除磁盘上无主的 remote_pull 子目录（>TTL 未更新）
    try:
        root = base_dir / "remote_pull"
        if root.is_dir():
            cutoff = time.time() - 3600.0
            for child in root.iterdir():
                try:
                    if child.is_dir() and child.stat().st_mtime < cutoff:
                        shutil.rmtree(child, ignore_errors=True)
                except Exception:
                    pass
    except Exception:
        pass
    _sweep_ephemeral_outgoing(base_dir / "outgoing")


def _load_outgoing_meta(outgoing_dir: Path, file_id: str) -> tuple[dict, Path]:
    folder = outgoing_dir / file_id
    meta_path = folder / "meta.json"
    if not meta_path.exists():
        raise FileNotFoundError("meta.json not found")
    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f) or {}
    filename = _sanitize_filename(str(meta.get("filename", "") or ""), fallback="file.bin")

    # external_path: 本机文件下发模式 — meta 仅是登记,文件本体留在用户磁盘原位置不复制
    ext_path_raw = str(meta.get("external_path") or "").strip()
    if ext_path_raw:
        file_path = Path(ext_path_raw)
        if not file_path.is_file():
            raise FileNotFoundError("external file not found")
    else:
        file_path = folder / filename
        if not file_path.exists() and get_storage().mode == "local":
            # mode!=local 时本地缺失可能只是被驱逐到远端(meta.json 已确认记录存在)——
            # 留给调用方经 _ensured_outgoing_path -> ensure_local 判定是否可拉回;
            # 本函数只读 meta 不读字节,不在此处过早判定 404。
            raise FileNotFoundError("file not found")

    meta["filename"] = filename
    meta["file_id"] = file_id
    return meta, file_path


async def _ensured_outgoing_path(meta: dict, file_path: Path) -> Path:
    """外部注册文件原样返回；区内文件确保本地(被驱逐时从远端拉回)。"""
    if str(meta.get("external_path") or "").strip():
        return file_path
    return await get_storage().ensure_local("file_transfer", _ft_relpath(file_path))


def _remove_outgoing_folder(outgoing_dir: Path, file_id: str) -> None:
    """删除某个 outgoing/{file_id} 目录（去重命中或删除文件库时调用）。

    同步函数——调用方在 async 上下文时必须自行 `await asyncio.to_thread(...)`。
    """
    try:
        fid = _validate_file_id(file_id)
    except Exception:
        return
    folder = outgoing_dir / fid
    try:
        get_storage().delete_prefix_sync("file_transfer", _ft_relpath(folder) + "/")
    except Exception as exc:
        logger.warning("remove outgoing folder failed: file_id=%s err=%s", file_id, exc)


_backfill_done = False
_backfill_lock = threading.Lock()


def _extract_meta_uploaded_at(meta: dict, meta_path: Path) -> str:
    """提取 outgoing meta.json 的原始上传时间；缺失时退回 meta.json mtime。"""
    uploaded_at = str(meta.get("uploaded_at") or "").strip()
    if uploaded_at:
        return uploaded_at
    try:
        from datetime import datetime as _dt
        return _dt.fromtimestamp(meta_path.stat().st_mtime).isoformat(timespec="seconds")
    except Exception:
        return ""


def _backfill_assets_once(outgoing_dir: Path) -> None:
    """进程内一次性把磁盘上已有的 outgoing/*/meta.json 回填进资产表。

    让迁移之前上传的老文件也能出现在文件库里、可删除、可参与去重。
    历史 meta.json 没有创建者信息，回填行 created_by='' —— 仅 admin 可见，
    符合 creator-scoping 约定（教师不会突然看到来历不明的文件）。
    同时按原始 uploaded_at 排序入库，并校正早期回填行遗失的原始上传时间。
    """
    global _backfill_done
    if _backfill_done:
        return
    with _backfill_lock:
        if _backfill_done:
            return
        try:
            missing: list[tuple[str, str, dict]] = []
            for child in outgoing_dir.iterdir():
                if not child.is_dir():
                    continue
                file_id = child.name
                meta_path = child / "meta.json"
                existing = get_file_asset_by_file_id(file_id)
                if existing is not None:
                    # 早期回填行（created_by=''）曾统一用回填时刻写入 created_at，
                    # 若 meta.json 记录了更早的原始 uploaded_at，则一次性校正回来。
                    if not str(existing.get("created_by") or ""):
                        try:
                            meta, _fp = _load_outgoing_meta(outgoing_dir, file_id)
                            uploaded_at = _extract_meta_uploaded_at(meta, meta_path)
                            cur_created_at = str(existing.get("created_at") or "")
                            if uploaded_at and (not cur_created_at or uploaded_at < cur_created_at):
                                update_file_asset_created_at(file_id, uploaded_at)
                        except Exception:
                            pass
                    continue
                try:
                    meta, _fp = _load_outgoing_meta(outgoing_dir, file_id)
                except Exception:
                    continue
                if meta.get("ephemeral"):
                    continue
                uploaded_at = _extract_meta_uploaded_at(meta, meta_path)
                missing.append((uploaded_at, file_id, meta))

            missing.sort(key=lambda item: (item[0], item[1]))
            for uploaded_at, file_id, meta in missing:
                try:
                    create_file_asset(
                        file_id=file_id,
                        sha256=str(meta.get("sha256", "") or ""),
                        size_bytes=int(meta.get("size", 0) or 0),
                        filename=str(meta.get("filename", "") or ""),
                        content_type=str(meta.get("content_type", "") or ""),
                        external_path=str(meta.get("external_path", "") or ""),
                        created_by="",
                        created_at=uploaded_at or None,
                    )
                except Exception as exc:
                    logger.warning("backfill asset failed: file_id=%s err=%s", file_id, exc)
        except Exception as exc:
            logger.warning("backfill assets scan failed: %s", exc)
        finally:
            _backfill_done = True


def _file_id_has_active_dispatch(file_id: str) -> bool:
    """是否存在仍在进行中的下发（pending/queued/downloading）——删除文件库时的保护。"""
    try:
        rows = get_file_dispatch_device_statuses_by_file(file_id)
    except Exception:
        return False
    unsettled = {"pending", "queued", "downloading"}
    return any(str(r.get("status", "")).strip().lower() in unsettled for r in rows)


def _resolve_cfg_bytes(ft_cfg, attr: str, default: int) -> int:
    """读取文件大小上限配置，返回 0 表示不限制。属性未设置时返回 default。"""
    raw = getattr(ft_cfg, attr, None)
    if raw is None:
        return int(default)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return int(default)


def _ip_is_loopback_or_private(ip: str) -> bool:
    """判断 IP 是否为回环 / 私网地址 (即局域网范围)。"""
    ip = (ip or "").strip().strip("[]")
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return addr.is_loopback or addr.is_private


def _is_local_request(request: Request) -> bool:
    """请求是否来自本机 / 本地局域网部署 (用于放开文件大小限制)。

    本机或局域网部署没有带宽成本,文件下发不该受体积限制。满足其一即视为本地:
    1. 部署模式显式为 local;
    2. Host 头主机名是 localhost / 回环地址 (教师在本机访问);
    3. 非 remote 部署下,请求来源 IP 为回环 / 私网地址 (教师在局域网内访问)。

    remote (公网) 部署始终按配置上限执行,避免反代回环 IP 被误判为本地。
    """
    try:
        mode = str(getattr(getattr(get_config(), "deployment", None), "mode", "auto") or "auto").lower()
    except Exception:
        mode = "auto"
    if mode == "local":
        return True

    if mode != "remote":
        client_ip = getattr(getattr(request, "client", None), "host", "") or ""
        if _ip_is_loopback_or_private(client_ip):
            return True
    return False


async def _save_upload_file(
    upload: UploadFile,
    *,
    dest_path: Path,
    max_bytes: int,
) -> tuple[int, str]:
    # max_bytes <= 0 表示不限制
    max_n = int(max_bytes)
    tmp_path = Path(str(dest_path) + ".uploading")
    hasher = hashlib.sha256()
    total = 0

    try:
        with open(tmp_path, "wb") as f:
            while True:
                chunk = await upload.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if max_n > 0 and total > max_n:
                    raise HTTPException(status_code=413, detail=f"文件过大（>{max_n} bytes）")
                hasher.update(chunk)
                f.write(chunk)
                f.flush()
    except HTTPException:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    except Exception as exc:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=f"保存文件失败: {exc}")

    os.replace(str(tmp_path), str(dest_path))
    return total, hasher.hexdigest()


async def _finalize_outgoing(
    *, request, current_user: dict, outgoing_dir: Path, file_id: str, folder: Path, dest_path: Path,
    safe_name: str, original_name: str, content_type: str, size: int, sha256: str,
) -> dict:
    """Register a file already written to ``dest_path`` as a dispatchable outgoing file
    (storage registry, per-teacher dedup, meta.json, file asset row, audit)."""
    await asyncio.to_thread(
        get_storage().register_existing_sync, "file_transfer", _ft_relpath(dest_path),
        size=size, sha256=sha256)

    creator = current_username(current_user)

    # 去重：同一教师已上传过相同内容 → 复用既有 file_id，删除刚落盘的副本，节省空间
    existing = get_file_asset_by_hash(sha256, creator)
    if existing is not None:
        try:
            ex_meta, _ex_fp = _load_outgoing_meta(outgoing_dir, str(existing.get("file_id") or ""))
        except Exception:
            ex_meta = None
        if ex_meta is not None:
            await asyncio.to_thread(_remove_outgoing_folder, outgoing_dir, file_id)
            write_audit(
                action="files.upload",
                result="success",
                request=request,
                current_user=current_user,
                detail=f"dedup_hit reuse={existing.get('file_id')};name={safe_name};size={size}",
            )
            return {"ok": True, "file": ex_meta, "deduped": True}
        # 既有资产的磁盘文件已丢失（被手动删过）→ 当作新文件继续

    meta = {
        "file_id": file_id,
        "filename": safe_name,
        "original_filename": original_name,
        "size": size,
        "sha256": sha256,
        "content_type": content_type,
        "uploaded_at": now_iso(),
    }
    try:
        await asyncio.to_thread(
            get_storage().save_bytes_sync, "file_transfer", _ft_relpath(folder / "meta.json"),
            json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
    except Exception as exc:
        logger.warning("write meta.json failed: file_id=%s err=%s", file_id, exc)

    try:
        create_file_asset(
            file_id=file_id,
            sha256=sha256,
            size_bytes=size,
            filename=safe_name,
            content_type=content_type,
            created_by=creator,
            created_at=meta["uploaded_at"],
        )
    except Exception as exc:
        logger.warning("register file asset failed: file_id=%s err=%s", file_id, exc)

    write_audit(
        action="files.upload",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"file_id={file_id};name={safe_name};size={size}",
    )
    return {"ok": True, "file": meta}


async def _upload_outgoing_file_impl(
    request: Request,
    current_user: dict = Depends(require_password_changed),
    file: UploadFile = File(...),
):
    """
    教师端上传待下发文件。
    返回 file_id，随后可调用 /dispatch 下发到设备。
    """
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    _ = current_user

    _base_dir, outgoing_dir, _submissions_dir = _ensure_file_transfer_dirs()

    if file is None:
        raise HTTPException(status_code=400, detail="缺少 file")

    original_name = str(getattr(file, "filename", "") or "").strip()
    safe_name = _sanitize_filename(original_name or "file.bin", fallback="file.bin")

    file_id = uuid.uuid4().hex
    folder = outgoing_dir / file_id
    folder.mkdir(parents=True, exist_ok=True)
    dest_path = folder / safe_name

    max_bytes = _resolve_cfg_bytes(ft_cfg, "max_outgoing_file_bytes", 1024 * 1024 * 1024)
    # 本机访问 (localhost) 时放开上限: 教师在自己机器上下发,没有带宽/体积成本
    if _is_local_request(request):
        max_bytes = 0
    try:
        size, sha256 = await _save_upload_file(file, dest_path=dest_path, max_bytes=max_bytes)
    finally:
        try:
            await file.close()
        except Exception:
            pass

    return await _finalize_outgoing(
        request=request, current_user=current_user, outgoing_dir=outgoing_dir, file_id=file_id,
        folder=folder, dest_path=dest_path, safe_name=safe_name, original_name=original_name,
        content_type=str(getattr(file, "content_type", "") or ""), size=size, sha256=sha256)


async def import_outgoing_bytes(raw: bytes, filename: str, content_type: str, current_user: dict) -> dict:
    """Register in-memory bytes (e.g. an assistant screenshot) exactly like an upload.

    Same per-teacher dedup, storage registry and audit; returns {"ok", "file", ...}.
    """
    _base_dir, outgoing_dir, _submissions_dir = _ensure_file_transfer_dirs()
    safe_name = _sanitize_filename(filename or "file.bin", fallback="file.bin")
    file_id = uuid.uuid4().hex
    folder = outgoing_dir / file_id
    dest_path = folder / safe_name

    def _write():
        folder.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    sha256 = await asyncio.to_thread(_write)
    return await _finalize_outgoing(
        request=None, current_user=current_user, outgoing_dir=outgoing_dir, file_id=file_id,
        folder=folder, dest_path=dest_path, safe_name=safe_name, original_name=filename or safe_name,
        content_type=content_type, size=len(raw), sha256=sha256)


if _MULTIPART_OK:
    # 注册 multipart 上传路由
    router.post("/upload")(_upload_outgoing_file_impl)
else:

    @router.post("/upload")
    async def upload_outgoing_file_unavailable():
        raise HTTPException(
            status_code=500,
            detail='Form data requires "python-multipart" to be installed. Please run: pip install python-multipart',
        )


@router.get("/upload-limits")
async def get_upload_limits(
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """返回当前请求生效的下发单文件上限（字节，0 = 不限制）。

    与 /upload 的实际拦截口径完全一致：本机/局域网访问放开上限，其余按
    file_transfer.max_outgoing_file_bytes 执行。供前端文件选择器同步限额，
    避免前端写死的值与系统设置漂移。
    """
    _ = current_user
    ft_cfg = getattr(get_config(), "file_transfer", None)
    max_bytes = _resolve_cfg_bytes(ft_cfg, "max_outgoing_file_bytes", 1024 * 1024 * 1024)
    if _is_local_request(request):
        max_bytes = 0
    return {"ok": True, "outgoing_max_bytes": max_bytes}


def _subnet24(ip: str) -> str:
    """返回私网 IPv4 的 /24 前缀（如 192.168.1.x → "192.168.1"）；非私网/非法返回空。"""
    try:
        addr = ipaddress.ip_address(str(ip or "").strip())
    except Exception:
        return ""
    if addr.version != 4 or not addr.is_private:
        return ""
    parts = str(addr).split(".")
    return ".".join(parts[:3]) if len(parts) == 4 else ""


def _plan_relays(targets: List[str], cfg: dict) -> dict:
    """为一次分发规划 relay 编排。

    返回 {relays:[(device_id, session_key)], downstream:[(device_id, relay_id, key, relay_lan_ip)],
          direct:[device_id]}，三者并集恰好覆盖 targets。

    规则：按 lan_ip 的 /24 分组；组内在线机充裕时挑 relay_count 台当 relay，其余在线机
    轮询挂到这些 relay；离线机（relay 短期 token 会过期）与小组/无网段的机器走直连。
    """
    import secrets as _secrets

    relay_count = max(1, int(cfg.get("relay_count", 4)))

    info: dict[str, dict] = {}
    for did in targets:
        dev = get_device(did)
        lan = ""
        if dev is not None:
            lan = (getattr(dev, "lan_ip", "") or "").strip() or (getattr(dev, "ip", "") or "").strip()
        info[did] = {
            "lan_ip": lan,
            "online": device_hub.get_connection(did) is not None,
            "subnet": _subnet24(lan),
        }

    groups: dict[str, List[str]] = {}
    for did in targets:
        groups.setdefault(info[did]["subnet"], []).append(did)

    relays: list[tuple[str, str]] = []
    downstream: list[tuple[str, str, str, str]] = []
    direct: list[str] = []

    for subnet, members in groups.items():
        online_members = [d for d in members if info[d]["online"]]
        # 无有效网段 / 组太小 / 在线机不够 → 整组直连，relay 没有收益
        if not subnet or len(members) <= relay_count + 1 or len(online_members) <= relay_count:
            direct.extend(members)
            continue
        chosen = online_members[:relay_count]
        chosen_set = set(chosen)
        relay_keys = {r: _secrets.token_urlsafe(24) for r in chosen}
        relays.extend((r, relay_keys[r]) for r in chosen)
        idx = 0
        for d in members:
            if d in chosen_set:
                continue
            if not info[d]["online"]:
                direct.append(d)  # 离线机走直连（重连重放）
                continue
            r = chosen[idx % len(chosen)]
            idx += 1
            downstream.append((d, r, relay_keys[r], info[r]["lan_ip"]))

    return {"relays": relays, "downstream": downstream, "direct": direct}


async def _dispatch_file_to_targets(
    *,
    file_id: str,
    targets: list[str],
    save_as: str = "",
    save_dir: str = "",
    overwrite: bool = False,
    post_action: str = "none",
    extract_dir: str = "",
    run_args: str = "",
    origin: str = "remote",
    current_user: dict,
    request: Optional[Request] = None,
    audit_action: str = "files.dispatch",
    touch_library: bool = True,
    cleanup_archive: bool = False,
) -> dict:
    """把已落盘到 outgoing/{file_id} 的文件分发到指定设备群（含 P2P Relay、下发历史、状态记录）。"""
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    _base_dir, outgoing_dir, _submissions_dir = _ensure_file_transfer_dirs()

    try:
        meta, _file_path = _load_outgoing_meta(outgoing_dir, file_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="文件不存在或已被删除")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"读取文件元信息失败: {exc}")

    resolved_save_as = _sanitize_filename(
        save_as or meta.get("filename", ""),
        fallback=str(meta.get("filename") or "file.bin"),
    )
    ttl = float(getattr(ft_cfg, "download_token_ttl_sec", 3600.0) or 3600.0)

    clean_post_action = post_action.strip().lower() if post_action else "none"
    if clean_post_action not in ("none", "run", "run_admin", "open_dir", "extract"):
        clean_post_action = "none"
    clean_extract_dir = extract_dir.strip() if clean_post_action == "extract" else ""
    clean_run_args = (
        run_args.strip()[:2048]
        if (run_args and clean_post_action in ("run", "run_admin"))
        else ""
    )
    clean_save_dir = str(save_dir or "").strip()

    svc = get_storage()
    strategy = svc.serve_strategy
    is_external = bool(str(meta.get("external_path") or "").strip())

    direct_link = None
    if strategy == "direct_link" and not is_external and svc.mode != "local":
        try:
            direct_link = await svc.resolve_direct_link("file_transfer", _ft_relpath(_file_path))
        except Exception as exc:
            logger.info("direct-link resolve failed, fallback relay: %s (%s)",
                        _ft_relpath(_file_path), exc)
    use_direct = bool(direct_link)
    if use_direct:
        logger.info("dispatch via direct link: file_id=%s host=%s",
                    file_id, urlparse(direct_link).netloc)

    if not is_external and _should_prewarm(strategy, use_direct, svc.mode):
        prewarm_rel = _ft_relpath(_file_path)

        async def _prewarm():
            try:
                await svc.ensure_local("file_transfer", prewarm_rel)
            except Exception as exc:
                logger.info("dispatch prewarm skipped: %s (%s)", prewarm_rel, exc)

        _pw_task = asyncio.create_task(_prewarm())
        _background_tasks.add(_pw_task)
        _pw_task.add_done_callback(_background_tasks.discard)

    def _common_payload() -> dict:
        d = {
            "file_id": file_id,
            "filename": meta.get("filename", ""),
            "save_as": resolved_save_as,
            "save_dir": clean_save_dir,
            "overwrite": bool(overwrite),
            "size": int(meta.get("size", 0) or 0),
            "sha256": str(meta.get("sha256", "") or ""),
            "token_refresh_path": f"/api/files/download/token?file_id={file_id}",
            "post_action": clean_post_action,
            "extract_dir": clean_extract_dir,
            "run_args": clean_run_args,
            "origin": origin,
        }
        if cleanup_archive:
            d["cleanup_archive"] = True
        return d

    def _server_payload(device_id: str, extra: Optional[dict] = None) -> dict:
        token = file_transfer_tokens.issue_download_token(device_id=device_id, file_id=file_id, ttl_sec=ttl)
        payload = _common_payload()
        payload["download_path"] = f"/api/files/download?token={token}"
        if extra:
            payload.update(extra)
        return payload

    def _direct_payload(device_id: str) -> dict:
        return _direct_link_payload(_common_payload(), direct_link, file_id)

    def _downstream_payload(device_id: str, relay_lan_ip: str, relay_port: int, session_key: str) -> dict:
        relay_token = make_relay_download_token(session_key, file_id, ttl)
        fb_token = file_transfer_tokens.issue_download_token(device_id=device_id, file_id=file_id, ttl_sec=ttl)
        payload = _common_payload()
        payload["download_path"] = (
            f"http://{relay_lan_ip}:{relay_port}/relay?file_id={file_id}&token={relay_token}"
        )
        payload["fallback_download_path"] = f"/api/files/download?token={fb_token}"
        payload["relay_mode"] = True
        return payload

    async def _send(device_id: str, payload: dict) -> tuple[str, dict]:
        try:
            res = await send_command_nowait_or_enqueue(
                device_id,
                module="filetransfer",
                action="download_file",
                data=payload,
                ttl_sec=14400,
                log_message=f"filetransfer:download file_id={file_id} save_as={resolved_save_as}",
            )
            return device_id, res if isinstance(res, dict) else {"ok": False, "error": "invalid response"}
        except Exception as exc:
            return device_id, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # === P2P 中继分流决策 ===
    p2p_cfg = get_p2p_relay_config()
    use_p2p = bool(get_p2p_relay_enabled()) and len(targets) >= int(p2p_cfg.get("min_targets", 10))
    if use_direct:
        use_p2p = False
    relay_plan = _plan_relays(targets, p2p_cfg) if use_p2p else None
    if relay_plan and not relay_plan["relays"]:
        use_p2p = False
        relay_plan = None

    if not use_p2p:
        _payload_for = _direct_payload if use_direct else _server_payload
        raw_results = await asyncio.gather(*[_send(did, _payload_for(did)) for did in targets])
    else:
        relay_port = int(p2p_cfg.get("relay_port", 8770))
        # Register waiters BEFORE Phase A send so fast relay_ready events are never dropped.
        relay_waiters = {}
        for (rid, _skey) in relay_plan["relays"]:
            try:
                relay_waiters[rid] = relay_coordinator.register(file_id, rid)
            except Exception:
                relay_waiters[rid] = None

        phase_a_tasks = []
        for (rid, skey) in relay_plan["relays"]:
            extra = {
                "relay_serve": True,
                "relay_session_key": skey,
                "relay_port": relay_port,
                "relay_ttl_sec": int(ttl),
            }
            phase_a_tasks.append(_send(rid, _server_payload(rid, extra)))
        for did in relay_plan["direct"]:
            phase_a_tasks.append(_send(did, _server_payload(did)))
        phase_a_results = await asyncio.gather(*phase_a_tasks)

        downstream_results = [
            (d, {"ok": False, "queued": True, "status": "pending_relay"})
            for (d, _rid, _skey, _lan) in relay_plan["downstream"]
        ]
        raw_results = list(phase_a_results) + downstream_results

        async def _phase_b():
            timeout = float(p2p_cfg.get("ready_timeout_sec", 60))
            ready: dict[str, dict] = {}

            async def _await_relay(rid, fut):
                if fut is None:
                    return
                res = await relay_coordinator.wait_for(file_id, rid, fut, timeout)
                if res and res.get("ok") and res.get("lan_ip"):
                    ready[rid] = res

            await asyncio.gather(*[_await_relay(rid, fut) for rid, fut in relay_waiters.items()])

            for (d, rid, skey, plan_lan) in relay_plan["downstream"]:
                if rid in ready:
                    lan_ip = ready[rid].get("lan_ip") or plan_lan
                    port = int(ready[rid].get("port") or relay_port)
                    payload = _downstream_payload(d, lan_ip, port, skey)
                    via = f"relay:{rid}"
                else:
                    payload = _server_payload(d)
                    via = "direct(relay-timeout)"
                _did, res = await _send(d, payload)
                logger.info("p2p downstream dispatch device=%s via=%s ok=%s", d, via, res.get("ok"))
                try:
                    if res.get("ok"):
                        st = "downloading"
                    elif res.get("queued"):
                        st = "queued"
                    else:
                        st = "failed"
                    update_dispatch_device_status_by_file(
                        file_id=file_id, device_id=d, status=st,
                        error_message=str(res.get("error", "")),
                    )
                except Exception as exc:
                    logger.debug("update downstream dispatch status failed: %s", exc)

        _pb_task = asyncio.create_task(_phase_b())
        _background_tasks.add(_pb_task)
        _pb_task.add_done_callback(_background_tasks.discard)
        logger.info(
            "p2p dispatch file_id=%s relays=%d downstream=%d direct=%d",
            file_id, len(relay_plan["relays"]), len(relay_plan["downstream"]), len(relay_plan["direct"]),
        )

    results: dict[str, dict] = {}
    ok_count = 0
    queued_count = 0
    for device_id, res in raw_results:
        results[device_id] = res
        if bool(res.get("ok")):
            ok_count += 1
        elif bool(res.get("queued")):
            queued_count += 1

    write_audit(
        action=audit_action,
        result="success",
        request=request,
        current_user=current_user,
        detail=f"file_id={file_id};targets={len(targets)};ok={ok_count};queued={queued_count}",
    )

    creator_name = current_username(current_user) or str(current_user.get("username", "") or "")

    def _record_dispatch_db() -> None:
        from ..db.crud import create_file_dispatch_device_statuses
        dispatch_record = create_file_dispatch_history(
            file_id=file_id,
            filename=meta.get("filename", ""),
            size_bytes=int(meta.get("size", 0) or 0),
            sha256=str(meta.get("sha256", "") or ""),
            save_as=resolved_save_as,
            target_count=len(targets),
            success_count=ok_count,
            fail_count=len(targets) - ok_count - queued_count,
            created_by=creator_name,
        )
        dispatch_id = dispatch_record.get("id") if isinstance(dispatch_record, dict) else 0
        if dispatch_id:
            device_statuses = []
            for did, res in results.items():
                if res.get("ok"):
                    status = "downloading"
                elif res.get("queued"):
                    status = "queued"
                else:
                    status = "failed"
                device_statuses.append({
                    "device_id": did,
                    "status": status,
                    "error_message": str(res.get("error", "")),
                })
            create_file_dispatch_device_statuses(dispatch_id, device_statuses)
        if touch_library:
            try:
                touch_file_asset_usage(file_id)
            except Exception:
                pass

    try:
        await run_db(_record_dispatch_db)
    except Exception as exc:
        logger.warning("write dispatch history failed: %s", exc)

    return {
        "ok": True,
        "file": {
            "file_id": file_id,
            "filename": meta.get("filename", ""),
            "size": int(meta.get("size", 0) or 0),
            "sha256": str(meta.get("sha256", "") or ""),
        },
        "save_as": resolved_save_as,
        "target_device_ids": targets,
        "results": results,
        "queued_count": queued_count,
    }


@router.post("/dispatch")
async def dispatch_outgoing_file(
    req: FileDispatchRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """
    将已上传文件下发到设备：服务端通过 WS 命令通知客户端下载。
    """
    try:
        file_id = _validate_file_id(req.file_id)
    except ValueError as e:
        write_audit(
            action="files.dispatch",
            result="failed",
            request=request,
            current_user=current_user,
            detail=str(e),
        )
        raise HTTPException(status_code=400, detail=str(e))

    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        write_audit(
            action="files.dispatch",
            result="failed",
            request=request,
            current_user=current_user,
            detail="empty targets",
        )
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    is_local = _is_local_request(request)
    return await _dispatch_file_to_targets(
        file_id=file_id,
        targets=targets,
        save_as=req.save_as or "",
        save_dir=req.save_dir or "",
        overwrite=req.overwrite,
        post_action=req.post_action or "none",
        extract_dir=req.extract_dir or "",
        run_args=req.run_args or "",
        origin="local" if is_local else "remote",
        current_user=current_user,
        request=request,
        audit_action="files.dispatch",
        touch_library=True,
    )


@router.post("/dispatch-url")
async def dispatch_direct_url(
    req: DirectUrlDispatchRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """
    直链下发：教师提供外部下载 URL，服务端将 URL 分发给客户端，客户端直接从外部源下载。
    服务端不承担文件传输流量。
    """
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    _ = current_user

    url = (req.url or "").strip()
    if not url or not (url.startswith("http://") or url.startswith("https://")):
        write_audit(
            action="files.dispatch_url",
            result="failed",
            request=request,
            current_user=current_user,
            detail="invalid url",
        )
        raise HTTPException(status_code=400, detail="URL 必须以 http:// 或 https:// 开头")

    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        write_audit(
            action="files.dispatch_url",
            result="failed",
            request=request,
            current_user=current_user,
            detail="empty targets",
        )
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    # 用户未显式指定“另存为”时，以直链服务器 Content-Disposition 声明的
    # filename/filename* 为准；只有探测失败才退回 URL 路径。探测只读响应头，
    # 不把文件流经服务端。
    probed_filename = ""
    probed_size = 0
    if not str(req.filename or "").strip():
        try:
            probed_filename, probed_size = await _probe_direct_url_metadata(url)
        except Exception as exc:
            logger.info("direct URL metadata probe failed: %s", exc)
    source_filename = req.filename or probed_filename or _url_path_filename(url)
    save_as = _sanitize_filename(source_filename or "", fallback="download.bin")

    # 用 URL 的 sha256 前缀作为 file_id（用于客户端去重和 part 文件命名）
    file_id = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]

    post_action = req.post_action.strip().lower() if req.post_action else "none"
    if post_action not in ("none", "run", "run_admin", "open_dir", "extract"):
        post_action = "none"
    extract_dir = req.extract_dir.strip() if post_action == "extract" else ""
    run_args = req.run_args.strip()[:2048] if (req.run_args and post_action in ("run", "run_admin")) else ""

    is_local = _is_local_request(request)

    async def _send_one(device_id: str) -> tuple[str, dict]:
        try:
            payload = {
                "file_id": file_id,
                "filename": save_as,
                "save_as": save_as,
                "save_dir": req.save_dir.strip(),
                "overwrite": req.overwrite,
                "size": probed_size,
                "sha256": "",
                "download_path": url,
                "token_refresh_path": "",
                "post_action": post_action,
                "extract_dir": extract_dir,
                "run_args": run_args,
                "origin": "local" if is_local else "remote",
            }
            res = await send_command_nowait_or_enqueue(
                device_id,
                module="filetransfer",
                action="download_file",
                data=payload,
                ttl_sec=14400,
                log_message=f"filetransfer:download_url save_as={save_as} url={url[:80]}",
            )
            return device_id, res if isinstance(res, dict) else {"ok": False, "error": "invalid response"}
        except Exception as exc:
            return device_id, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    raw_results = await asyncio.gather(*[_send_one(did) for did in targets])

    results: dict[str, dict] = {}
    ok_count = 0
    queued_count = 0
    for device_id, res in raw_results:
        results[device_id] = res
        if bool(res.get("ok")):
            ok_count += 1
        elif bool(res.get("queued")):
            queued_count += 1

    write_audit(
        action="files.dispatch_url",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"url={url[:120]};targets={len(targets)};ok={ok_count};queued={queued_count}",
    )

    # 写入下发历史记录
    try:
        from ..db.crud import create_file_dispatch_device_statuses
        dispatch_record = create_file_dispatch_history(
            file_id=file_id,
            filename=save_as,
            size_bytes=probed_size,
            sha256="",
            save_as=save_as,
            target_count=len(targets),
            success_count=ok_count,
            fail_count=len(targets) - ok_count - queued_count,
            created_by=str(current_user.get("username", "") or ""),
        )
        dispatch_id = dispatch_record.get("id") if isinstance(dispatch_record, dict) else 0
        if dispatch_id:
            device_statuses = []
            for did, res in results.items():
                if res.get("ok"):
                    status = "downloading"  # 客户端已接受，后台下载中
                elif res.get("queued"):
                    status = "queued"
                else:
                    status = "failed"
                device_statuses.append({
                    "device_id": did,
                    "status": status,
                    "error_message": str(res.get("error", "")),
                })
            create_file_dispatch_device_statuses(dispatch_id, device_statuses)
    except Exception as exc:
        logger.warning("write dispatch history failed: %s", exc)

    return {
        "ok": True,
        "file": {
            "file_id": file_id,
            "filename": save_as,
            "size": probed_size,
            "sha256": "",
            "url": url,
        },
        "save_as": save_as,
        "target_device_ids": targets,
        "results": results,
        "queued_count": queued_count,
    }


# ========== 本机文件下发 (仅 localhost 访问) ==========


def _resolve_local_shortcut(token: str) -> str:
    """把 ~desktop/~documents/~downloads/~pictures/~home 解析为绝对路径。"""
    home = Path.home()
    mapping = {
        "~desktop": str(home / "Desktop"),
        "~documents": str(home / "Documents"),
        "~downloads": str(home / "Downloads"),
        "~pictures": str(home / "Pictures"),
        "~home": str(home),
    }
    return mapping.get(token, token)


def _list_drives_windows() -> list[dict]:
    """列出 Windows 上的可用驱动器。"""
    import string
    out: list[dict] = []
    for ch in string.ascii_uppercase:
        drive = f"{ch}:\\"
        if os.path.exists(drive):
            usage: dict | None = None
            try:
                import shutil as _shutil
                u = _shutil.disk_usage(drive)
                usage = {"total": u.total, "used": u.used, "free": u.free}
            except Exception:
                usage = None
            out.append({
                "name": f"{ch}:",
                "path": drive,
                "is_dir": True,
                "size": 0,
                "modified_at": "",
                "usage": usage,
            })
    return out


@router.post("/local-browse")
async def local_browse(
    req: LocalBrowseRequest,
    request: Request,
    current_user: dict = Depends(require_admin),
):
    """浏览服务端本机文件系统。仅在通过 localhost 访问时可用。"""
    _ = current_user
    if not _is_local_request(request):
        raise HTTPException(status_code=403, detail="本机文件浏览仅在 localhost 访问时可用")

    raw = (req.path or "").strip()
    if raw.startswith("~"):
        raw = _resolve_local_shortcut(raw)

    # 空路径: Windows 列驱动器, 其他系统直接进 /
    if not raw:
        if os.name == "nt":
            entries = _list_drives_windows()
            return {
                "ok": True,
                "path": "",
                "parent": None,
                "entries": entries,
                "total": len(entries),
                "page": 1,
                "page_size": len(entries),
                "has_more": False,
            }
        raw = "/"

    try:
        p = Path(raw).resolve()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"路径无效: {exc}")
    if not p.exists():
        raise HTTPException(status_code=404, detail="路径不存在")
    if not p.is_dir():
        raise HTTPException(status_code=400, detail="路径不是目录")

    from datetime import datetime as _dt
    entries: list[dict] = []
    try:
        with os.scandir(str(p)) as it:
            for entry in it:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    st = entry.stat(follow_symlinks=False)
                    entries.append({
                        "name": entry.name,
                        "path": str(Path(entry.path)),
                        "is_dir": is_dir,
                        "size": 0 if is_dir else int(st.st_size),
                        "modified_at": _dt.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                    })
                except (OSError, PermissionError):
                    continue
    except PermissionError:
        raise HTTPException(status_code=403, detail="无权限访问此目录")
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"读取目录失败: {exc}")

    # 目录优先, 名称大小写不敏感
    entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))

    # Windows 上 C:\ 的 parent 是 C:\ 自己, 此时返回空字符串让前端跳到驱动器列表
    parent_path: str | None
    if p.parent == p:
        parent_path = "" if os.name == "nt" else None
    else:
        parent_path = str(p.parent)

    return {
        "ok": True,
        "path": str(p),
        "parent": parent_path,
        "entries": entries,
        "total": len(entries),
        "page": 1,
        "page_size": len(entries),
        "has_more": False,
    }


def _hash_local_file_sync(path: Path) -> tuple[int, str]:
    """同步读完整个文件计算 sha256 + size。在 to_thread 中调用。"""
    h = hashlib.sha256()
    total = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            h.update(chunk)
    return total, h.hexdigest()


@router.post("/local-register")
async def local_register(
    req: LocalRegisterRequest,
    request: Request,
    current_user: dict = Depends(require_admin),
):
    """登记一个本机绝对路径作为下发文件源 (不复制), 返回与 /upload 同形的 file 字段。

    后续走 /dispatch 即可,_load_outgoing_meta 会按 external_path 直接读原文件。
    """
    if not _is_local_request(request):
        raise HTTPException(status_code=403, detail="本机文件登记仅在 localhost 访问时可用")

    raw_path = (req.path or "").strip()
    if not raw_path:
        raise HTTPException(status_code=400, detail="path 不能为空")

    try:
        p = Path(raw_path).resolve()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"路径无效: {exc}")
    if not p.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")

    _base_dir, outgoing_dir, _submissions_dir = _ensure_file_transfer_dirs()

    try:
        size, sha256 = await asyncio.to_thread(_hash_local_file_sync, p)
    except PermissionError:
        raise HTTPException(status_code=403, detail="无权限读取此文件")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"读取文件失败: {exc}")

    creator = current_username(current_user)

    # 去重：同内容已登记/上传过 → 直接复用
    existing = get_file_asset_by_hash(sha256, creator)
    if existing is not None:
        try:
            ex_meta, _ex_fp = _load_outgoing_meta(outgoing_dir, str(existing.get("file_id") or ""))
        except Exception:
            ex_meta = None
        if ex_meta is not None:
            write_audit(
                action="files.local_register",
                result="success",
                request=request,
                current_user=current_user,
                detail=f"dedup_hit reuse={existing.get('file_id')};name={p.name}",
            )
            return {"ok": True, "file": ex_meta, "deduped": True}

    file_id = uuid.uuid4().hex
    folder = outgoing_dir / file_id
    folder.mkdir(parents=True, exist_ok=True)

    safe_name = _sanitize_filename(p.name, fallback="file.bin")

    meta = {
        "file_id": file_id,
        "filename": safe_name,
        "original_filename": p.name,
        "external_path": str(p),
        "size": size,
        "sha256": sha256,
        "content_type": "",
        "uploaded_at": now_iso(),
    }

    try:
        await asyncio.to_thread(
            get_storage().save_bytes_sync, "file_transfer", _ft_relpath(folder / "meta.json"),
            json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"写入 meta.json 失败: {exc}")

    try:
        create_file_asset(
            file_id=file_id,
            sha256=sha256,
            size_bytes=size,
            filename=safe_name,
            external_path=str(p),
            created_by=creator,
            created_at=meta["uploaded_at"],
        )
    except Exception as exc:
        logger.warning("register local file asset failed: file_id=%s err=%s", file_id, exc)

    write_audit(
        action="files.local_register",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"file_id={file_id};name={safe_name};size={size};external",
    )
    return {"ok": True, "file": meta}


@router.get("/dispatch/history", response_model=DispatchHistoryResponse)
async def get_dispatch_history(
    q: str = Query("", alias="query"),
    limit: int = Query(100),
    offset: int = Query(0),
    current_user: dict = Depends(require_password_changed),
):
    """
    查询文件下发历史记录。教师只看自己发起的;admin 看全部。
    """
    _ensure_file_transfer_dirs()

    query = str(q or "").strip()[:120]
    safe_limit = max(1, min(int(limit or 100), 500))
    safe_offset = max(0, int(offset or 0))

    history = list_file_dispatch_history(
        query=query,
        limit=safe_limit,
        offset=safe_offset,
        created_by=creator_filter_for(current_user),
    )
    return {"ok": True, "history": history}


@router.post("/precheck")
async def precheck_file(
    req: FilePrecheckRequest,
    current_user: dict = Depends(require_password_changed),
):
    """上传前去重预检：浏览器先算好 sha256，命中则返回既有 file_id，跳过上传直接下发。"""
    _base_dir, outgoing_dir, _submissions_dir = _ensure_file_transfer_dirs()

    sha = str(req.sha256 or "").strip().lower()
    if not sha or len(sha) != 64:
        raise HTTPException(status_code=400, detail="sha256 无效")

    existing = get_file_asset_by_hash(sha, current_username(current_user))
    if existing is None:
        return {"ok": True, "exists": False}

    # 资产存在但磁盘文件可能已被删 → 校验后再回报命中
    try:
        meta, _fp = _load_outgoing_meta(outgoing_dir, str(existing.get("file_id") or ""))
    except Exception:
        return {"ok": True, "exists": False}

    return {
        "ok": True,
        "exists": True,
        "file": {
            "file_id": str(existing.get("file_id") or ""),
            "filename": meta.get("filename", ""),
            "size": int(meta.get("size", 0) or 0),
            "sha256": str(meta.get("sha256", "") or ""),
        },
    }


@router.get("/library")
async def list_library(
    q: str = Query("", alias="query"),
    limit: int = Query(50),
    offset: int = Query(0),
    sort_by: str = Query("created_at"),
    sort_order: str = Query("desc"),
    current_user: dict = Depends(require_password_changed),
):
    """文件库列表：已上传/登记过的待下发文件，可复用、可删除。教师只见自己的，admin 见全部。"""
    _base_dir, outgoing_dir, _submissions_dir = _ensure_file_transfer_dirs()

    query = str(q or "").strip()[:120]
    safe_limit = max(1, min(int(limit or 50), 500))
    safe_offset = max(0, int(offset or 0))
    show_creator = is_admin(current_user)
    effective_sort_by = str(sort_by or "created_at").strip().lower()
    if not show_creator and effective_sort_by == "created_by":
        effective_sort_by = "created_at"
    effective_sort_order = str(sort_order or "desc").strip().lower()
    creator_filter = creator_filter_for(current_user)

    def _work():
        _backfill_assets_once(outgoing_dir)
        return list_file_assets(
            query=query,
            limit=safe_limit,
            offset=safe_offset,
            created_by=creator_filter,
            sort_by=effective_sort_by,
            sort_order=effective_sort_order,
        )

    items, total = await run_db(_work)
    out = []
    for r in items:
        out.append({
            "file_id": r.get("file_id", ""),
            "filename": r.get("filename", ""),
            "size": int(r.get("size_bytes", 0) or 0),
            "sha256": r.get("sha256", ""),
            "is_external": bool(str(r.get("external_path", "") or "")),
            "use_count": int(r.get("use_count", 0) or 0),
            "last_used_at": r.get("last_used_at", ""),
            "created_at": r.get("created_at", ""),
            "created_by": r.get("created_by", "") if show_creator else "",
        })
    return {"ok": True, "items": out, "total": total}


@router.post("/library/delete")
async def delete_library_files(
    req: LibraryDeleteRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """删除 / 批量删除文件库文件：删 DB 行 + 删磁盘目录。

    - 正在下发中的文件被跳过（保护客户端正在进行的下载）。
    - 本机登记文件 (external_path) 仅解除登记，绝不删除服务器上的源文件。
    - 教师只能删自己的；admin 不受限。
    """
    _base_dir, outgoing_dir, _submissions_dir = _ensure_file_transfer_dirs()

    file_ids = [str(f or "").strip() for f in (req.file_ids or []) if str(f or "").strip()]
    if not file_ids:
        raise HTTPException(status_code=400, detail="file_ids 不能为空")
    if len(file_ids) > 500:
        raise HTTPException(status_code=400, detail="单次最多删除 500 个")

    skipped: list[dict] = []
    deletable: list[str] = []
    for fid in file_ids:
        if _file_id_has_active_dispatch(fid):
            skipped.append({"file_id": fid, "reason": "正在下发中"})
        else:
            deletable.append(fid)

    deleted_rows = delete_file_assets(deletable, created_by=creator_filter_for(current_user))
    deleted_ids = []
    for row in deleted_rows:
        fid = str(row.get("file_id") or "")
        deleted_ids.append(fid)
        # external_path 文件不删源，仅删除我们建的登记目录（meta.json）
        await asyncio.to_thread(_remove_outgoing_folder, outgoing_dir, fid)

    # created_by 不匹配 → delete_file_assets 不返回该行；归入 skipped
    not_deleted = set(deletable) - set(deleted_ids)
    for fid in not_deleted:
        skipped.append({"file_id": fid, "reason": "无权限或文件不存在"})

    write_audit(
        action="files.library_delete",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"deleted={len(deleted_ids)};skipped={len(skipped)}",
    )
    return {"ok": True, "deleted": deleted_ids, "skipped": skipped}


@router.get("/dispatch/status/{file_id}")
async def get_dispatch_device_statuses(
    file_id: str,
    current_user: dict = Depends(require_password_changed),
):
    """
    查询指定 file_id 最近一次下发的各设备状态。
    用于前端 WebSocket 断连后刷新下载进度。
    """
    _ = current_user
    fid = str(file_id or "").strip()
    if not fid:
        raise HTTPException(status_code=400, detail="file_id 不能为空")
    rows = get_file_dispatch_device_statuses_by_file(fid)
    return {
        "ok": True,
        "file_id": fid,
        "devices": [
            {
                "device_id": r.get("device_id", ""),
                "status": r.get("status", ""),
                "error_message": r.get("error_message", ""),
                "updated_at": r.get("updated_at", ""),
            }
            for r in rows
        ],
    }


@router.get("/dispatch/active")
async def get_active_dispatches(
    current_user: dict = Depends(require_password_changed),
):
    """
    列出当前仍有设备未完成（pending/downloading/queued/paused）的下发任务。
    前端刷新页面后用此接口重建右侧"任务进度"抽屉。
    """
    _ = current_user
    history_rows = list_active_file_dispatches()
    dispatches = []
    for h in history_rows:
        fid = str(h.get("file_id") or "")
        if not fid:
            continue
        device_rows = get_file_dispatch_device_statuses_by_file(fid)
        dispatches.append({
            "dispatch_id": int(h.get("id") or 0),
            "file_id": fid,
            "filename": str(h.get("filename") or ""),
            "size_bytes": int(h.get("size_bytes") or 0),
            "sha256": str(h.get("sha256") or ""),
            "save_as": str(h.get("save_as") or ""),
            "target_count": int(h.get("target_count") or 0),
            "created_at": str(h.get("created_at") or ""),
            "created_by": str(h.get("created_by") or ""),
            "devices": [
                {
                    "device_id": r.get("device_id", ""),
                    "status": r.get("status", ""),
                    "error_message": r.get("error_message", ""),
                    "updated_at": r.get("updated_at", ""),
                }
                for r in device_rows
            ],
        })
    return {"ok": True, "dispatches": dispatches}


async def _set_dispatch_pause_impl(
    file_id: str,
    device_ids: Optional[List[str]],
    *,
    paused: bool,
    request: Request,
    current_user: dict,
) -> dict:
    """暂停/恢复某个下发任务；离线下载命令同步冻结/解冻。"""
    fid = str(file_id or "").strip().lower()
    if not fid:
        raise HTTPException(status_code=400, detail="file_id 不能为空")
    if len(fid) < 8 or len(fid) > 64 or not all(c in "0123456789abcdef" for c in fid):
        raise HTTPException(status_code=400, detail="file_id 格式非法")

    existing = await run_db(get_file_dispatch_device_statuses_by_file, fid)
    if not existing:
        raise HTTPException(status_code=404, detail="未找到该下发任务")

    allowed = {"pending", "downloading", "queued"} if paused else {"paused"}
    candidates = [r for r in existing if str(r.get("status") or "") in allowed]
    if device_ids:
        wanted = {str(d or "").strip() for d in device_ids if str(d or "").strip()}
        candidates = [r for r in candidates if str(r.get("device_id") or "") in wanted]
    target_ids = [str(r.get("device_id") or "") for r in candidates if r.get("device_id")]
    if not target_ids:
        return {
            "ok": True,
            "file_id": fid,
            "paused": paused,
            "changed_device_ids": [],
            "queued_device_ids": [],
            "sent_count": 0,
        }

    # 尚未送达客户端的 download_file 命令直接在数据库里冻结；恢复时重新进入
    # pending 队列，保证设备在暂停期间上线也不会偷偷开始下载。
    queued_changed = await run_db(
        crud.set_pending_file_dispatch_commands_paused,
        fid,
        target_ids,
        paused=paused,
    )
    queued_set = set(queued_changed)
    control_ids = [did for did in target_ids if did not in queued_set]
    resumed_online: set[str] = set()
    if not paused and queued_changed:
        async def _replay_resumed(did: str) -> None:
            conn = device_hub.get_connection(did)
            if conn is None:
                return
            try:
                _delivered, keys = await replay_pending_commands(did, conn=conn)
                if ("filetransfer", "download_file") in keys:
                    resumed_online.add(did)
            except Exception as exc:
                logger.debug("replay resumed download failed device=%s: %s", did, exc)

        await asyncio.gather(*[_replay_resumed(did) for did in queued_changed])
    still_queued = [did for did in queued_changed if did not in resumed_online]
    action = "pause_download" if paused else "resume_download"
    sent_count = 0

    async def _send_control(did: str) -> None:
        nonlocal sent_count
        try:
            res = await send_command_or_enqueue(
                did,
                module="filetransfer",
                action=action,
                data={"file_id": fid},
                timeout=5.0,
                ttl_sec=14400,
                log_message=f"filetransfer:{action} file_id={fid}",
            )
            if isinstance(res, dict) and (res.get("ok") or res.get("queued")):
                sent_count += 1
        except Exception as exc:
            logger.debug("%s send failed device=%s: %s", action, did, exc)

    await asyncio.gather(*[_send_control(did) for did in control_ids])

    dispatch_id = await run_db(get_latest_dispatch_id_by_file, fid)
    db_updated = 0
    if dispatch_id:
        db_updated = await run_db(
            crud.set_file_dispatch_devices_paused,
            dispatch_id,
            target_ids,
            paused=paused,
            queued_device_ids=still_queued if not paused else None,
        )

    try:
        await device_hub._notify_subscribers({
            "type": "dispatch_pause_changed",
            "file_id": fid,
            "device_ids": target_ids,
            "queued_device_ids": still_queued if not paused else [],
            "paused": paused,
        })
    except Exception as exc:
        logger.debug("broadcast dispatch_pause_changed failed: %s", exc)

    write_audit(
        action="files.dispatch_pause" if paused else "files.dispatch_resume",
        result="success",
        request=request,
        current_user=current_user,
        detail=(
            f"file_id={fid};targets={len(target_ids)};sent={sent_count};"
            f"queued_changed={len(queued_changed)};db_updated={db_updated}"
        ),
    )
    return {
        "ok": True,
        "file_id": fid,
        "paused": paused,
        "changed_device_ids": target_ids,
        "queued_device_ids": still_queued if not paused else [],
        "sent_count": sent_count,
        "db_updated_count": db_updated,
    }


@router.post("/dispatch/{file_id}/pause")
async def pause_dispatch_all(
    file_id: str,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    return await _set_dispatch_pause_impl(
        file_id, None, paused=True, request=request, current_user=current_user,
    )


@router.post("/dispatch/{file_id}/resume")
async def resume_dispatch_all(
    file_id: str,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    return await _set_dispatch_pause_impl(
        file_id, None, paused=False, request=request, current_user=current_user,
    )


@router.post("/dispatch/{file_id}/pause/{device_id}")
async def pause_dispatch_one_device(
    file_id: str,
    device_id: str,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    return await _set_dispatch_pause_impl(
        file_id, [device_id], paused=True, request=request, current_user=current_user,
    )


@router.post("/dispatch/{file_id}/resume/{device_id}")
async def resume_dispatch_one_device(
    file_id: str,
    device_id: str,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    return await _set_dispatch_pause_impl(
        file_id, [device_id], paused=False, request=request, current_user=current_user,
    )


async def _cancel_dispatch_impl(
    file_id: str,
    device_ids: Optional[List[str]],
    request: Request,
    current_user: dict,
) -> dict:
    """共用实现：取消指定 file_id 的下发任务（全部或指定设备）。"""
    fid = str(file_id or "").strip().lower()
    if not fid:
        raise HTTPException(status_code=400, detail="file_id 不能为空")
    # 仅允许 hex 格式（上传文件 32 位、直链 16 位），防止后续 LIKE 匹配被滥用
    if len(fid) < 8 or len(fid) > 64 or not all(c in "0123456789abcdef" for c in fid):
        raise HTTPException(status_code=400, detail="file_id 格式非法")

    existing = get_file_dispatch_device_statuses_by_file(fid)
    if not existing:
        raise HTTPException(status_code=404, detail="未找到该下发任务")

    # 找出仍在进行中的设备
    unsettled = {"pending", "downloading", "queued", "paused"}
    candidates_all = [r for r in existing if str(r.get("status") or "") in unsettled]
    if device_ids:
        wanted = {str(d or "").strip() for d in device_ids if str(d or "").strip()}
        target_rows = [r for r in candidates_all if str(r.get("device_id") or "") in wanted]
    else:
        target_rows = candidates_all

    target_device_ids = [str(r.get("device_id") or "") for r in target_rows if r.get("device_id")]
    if not target_device_ids:
        write_audit(
            action="files.dispatch_cancel",
            result="success",
            request=request,
            current_user=current_user,
            detail=f"file_id={fid};nothing_to_cancel",
        )
        return {
            "ok": True,
            "file_id": fid,
            "cancelled_device_ids": [],
            "sent_count": 0,
            "queue_removed_count": 0,
            "db_updated_count": 0,
        }

    dispatch_id = get_latest_dispatch_id_by_file(fid)

    # 1. 先清离线队列，避免设备刚好上线就被补发
    queue_removed = 0
    try:
        queue_removed = cancel_pending_file_dispatch_commands(fid, target_device_ids)
    except Exception as exc:
        logger.warning("cancel pending file dispatch commands failed: %s", exc)

    # 2. DB 里标记为 cancelled（后续客户端上报 download_result 会被守卫保留）
    db_updated = 0
    if dispatch_id:
        try:
            db_updated = cancel_dispatch_device_statuses(dispatch_id, target_device_ids)
        except Exception as exc:
            logger.warning("cancel dispatch device statuses failed: %s", exc)

    # 3. 给在线客户端发 cancel_download（不重新入队；离线设备没必要）
    sent_count = 0
    async def _send_cancel(did: str):
        nonlocal sent_count
        if device_hub.get_connection(did) is None:
            return
        try:
            res = await send_command_to_device(
                did,
                module="filetransfer",
                action="cancel_download",
                data={"file_id": fid},
                timeout=5.0,
                log_message=f"filetransfer:cancel file_id={fid}",
            )
            if isinstance(res, dict) and res.get("ok"):
                sent_count += 1
        except Exception as exc:
            logger.debug("cancel_download send failed device=%s: %s", did, exc)

    await asyncio.gather(*[_send_cancel(d) for d in target_device_ids])

    # 4. 广播给所有管理端，让其它浏览器标签/窗口也能实时同步
    try:
        await device_hub._notify_subscribers({
            "type": "dispatch_cancelled",
            "file_id": fid,
            "device_ids": target_device_ids,
        })
    except Exception as exc:
        logger.debug("broadcast dispatch_cancelled failed: %s", exc)

    write_audit(
        action="files.dispatch_cancel",
        result="success",
        request=request,
        current_user=current_user,
        detail=(
            f"file_id={fid};targets={len(target_device_ids)};"
            f"sent={sent_count};queue_removed={queue_removed};db_updated={db_updated}"
        ),
    )

    return {
        "ok": True,
        "file_id": fid,
        "cancelled_device_ids": target_device_ids,
        "sent_count": sent_count,
        "queue_removed_count": queue_removed,
        "db_updated_count": db_updated,
    }


@router.post("/dispatch/{file_id}/cancel")
async def cancel_dispatch_all(
    file_id: str,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """取消整个下发任务的全部未完成设备。"""
    return await _cancel_dispatch_impl(file_id, None, request, current_user)


@router.post("/dispatch/{file_id}/cancel/{device_id}")
async def cancel_dispatch_one_device(
    file_id: str,
    device_id: str,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """取消下发任务中某台设备的下载。"""
    return await _cancel_dispatch_impl(file_id, [device_id], request, current_user)


@router.post("/dispatch/{file_id}/dismiss")
async def dismiss_dispatch(
    file_id: str,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """把任务从"任务进度"抽屉里永久移除。

    同一文件重复下发(秒传/文件库复用)共用 file_id 会产生多条历史批次,而
    download_result 落库与取消只写最新批次 → 旧批次可能残留
    pending/downloading/queued 僵尸行,使 /dispatch/active 永远返回该任务
    (前端本地移除后刷新页面又回来)。这里把该 file_id 名下所有批次的未结算行
    标记为 cancelled,并作废对应的离线待补发命令。幂等:无残留时是纯 no-op。
    """
    fid = str(file_id or "").strip().lower()
    if not fid:
        raise HTTPException(status_code=400, detail="file_id 不能为空")
    if len(fid) < 8 or len(fid) > 64 or not all(c in "0123456789abcdef" for c in fid):
        raise HTTPException(status_code=400, detail="file_id 格式非法")

    stale_device_ids = get_unsettled_dispatch_device_ids_by_file(fid)
    queue_removed = 0
    db_updated = 0
    if stale_device_ids:
        # 先清离线队列,避免设备刚好上线又被补发一次早已无人关心的下载
        try:
            queue_removed = cancel_pending_file_dispatch_commands(fid, stale_device_ids)
        except Exception as exc:
            logger.warning("dismiss dispatch: cancel pending commands failed: %s", exc)
        try:
            db_updated = cancel_unsettled_dispatch_rows_by_file(fid, error_message="已从任务列表移除")
        except Exception as exc:
            logger.warning("dismiss dispatch: settle stale rows failed: %s", exc)
        write_audit(
            action="files.dispatch_dismiss",
            result="success",
            request=request,
            current_user=current_user,
            detail=(
                f"file_id={fid};stale_devices={len(stale_device_ids)};"
                f"queue_removed={queue_removed};db_updated={db_updated}"
            ),
        )
    return {
        "ok": True,
        "file_id": fid,
        "stale_device_ids": stale_device_ids,
        "queue_removed_count": queue_removed,
        "db_updated_count": db_updated,
    }


@router.post("/collect")
async def collect_homework(
    req: FileCollectRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """
    回收作业：服务端通过 WS 命令通知客户端打包并上传到服务端。
    """
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    _ = current_user

    base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()

    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        write_audit(
            action="files.collect",
            result="failed",
            request=request,
            current_user=current_user,
            detail="empty targets",
        )
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    try:
        collection = _sanitize_collection(req.collection)
    except ValueError as e:
        write_audit(
            action="files.collect",
            result="failed",
            request=request,
            current_user=current_user,
            detail=str(e),
        )
        raise HTTPException(status_code=400, detail=str(e))

    # 确保目录存在（指定目录即该路径）
    collection_dir = submissions_dir / collection
    collection_dir.mkdir(parents=True, exist_ok=True)

    ttl = float(getattr(ft_cfg, "upload_token_ttl_sec", 3600.0) or 3600.0)
    timeout = float(getattr(ft_cfg, "command_timeout_sec", 60.0) or 60.0)
    timeout = max(5.0, min(timeout, 300.0))

    is_local = _is_local_request(request)

    async def _send_one(device_id: str) -> tuple[str, dict]:
        try:
            token = file_transfer_tokens.issue_upload_token(device_id=device_id, collection=collection, ttl_sec=ttl)
            payload = {
                "collection": collection,
                # 兼容旧客户端：保留 multipart 上传入口
                "upload_path": f"/api/files/submit?token={token}",
                # 新客户端：分片上传 + 断点续传
                "upload_chunk_path": f"/api/files/submit-chunk?token={token}",
                "upload_status_path": f"/api/files/submit-status?token={token}",
                "upload_complete_path": f"/api/files/submit-complete?token={token}",
                "origin": "local" if is_local else "remote",
            }
            if isinstance(req.scope, dict) and req.scope:
                payload["scope"] = req.scope
            if req.source_dir and req.source_dir.strip():
                payload["source_dir"] = req.source_dir.strip()
            if req.source_paths and isinstance(req.source_paths, list) and len(req.source_paths) > 0:
                payload["source_paths"] = [str(p).strip() for p in req.source_paths if str(p).strip()]
            res = await send_command_to_device(
                device_id,
                module="filetransfer",
                action="upload_homework",
                data=payload,
                timeout=timeout,
                log_message=f"filetransfer:upload collection={collection}",
            )
            return device_id, res if isinstance(res, dict) else {"ok": False, "error": "invalid response"}
        except Exception as exc:
            return device_id, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    raw_results = await asyncio.gather(*[_send_one(did) for did in targets])

    results: dict[str, dict] = {}
    ok_count = 0
    for device_id, res in raw_results:
        results[device_id] = res
        if bool(res.get("ok")):
            ok_count += 1

    write_audit(
        action="files.collect",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"collection={collection};targets={len(targets)};ok={ok_count}",
    )

    # 返回相对路径，避免暴露宿主机绝对路径
    rel_dir = str(Path(base_dir.name) / Path(submissions_dir.name) / collection).replace("\\", "/")
    return {
        "ok": True,
        "collection": collection,
        "submissions_dir": rel_dir,
        "target_device_ids": targets,
        "results": results,
    }


async def _stream_through_response(rel: str, range_header: "str | None") -> StreamingResponse:
    """stream_through:边从 WebDAV 拉边转发给客户端,不落盘。转发 Range 保 206 续传。"""
    dav = get_storage().webdav()
    if dav is None:
        raise HTTPException(status_code=503, detail="存储不可用: 未配置 WebDAV")
    resp = await dav.open_stream(rel, range_header)
    passthrough = {k: resp.headers[k] for k in
                   ("content-length", "content-range", "accept-ranges", "content-type")
                   if k in resp.headers}

    async def _body():
        try:
            async for chunk in resp.aiter_bytes(512 * 1024):
                yield chunk
        finally:
            await resp.aclose()

    return StreamingResponse(_body(), status_code=resp.status_code, headers=passthrough)


@router.get("/download")
# request 必须是裸 `Request`(FastAPI 特判此类型做依赖注入);写成 Optional[Request]/
# Request|None 会被 FastAPI 当成响应/请求体字段 → FastAPIError。`= None` 只为放行单测直调。
async def download_outgoing_file(token: str = Query(...), request: Request = None):
    """
    学生端下载下发文件（通过短期 token 鉴权，不需要 JWT）。
    """
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    _base_dir, outgoing_dir, _submissions_dir = _ensure_file_transfer_dirs()

    item = file_transfer_tokens.validate(token=token, purpose="download", consume=False)
    if item is None:
        raise HTTPException(status_code=403, detail="无效或过期的下载 token")

    file_id = str(item.file_id or "").strip().lower()
    if not file_id:
        raise HTTPException(status_code=403, detail="无效的下载 token")

    try:
        meta, file_path = _load_outgoing_meta(outgoing_dir, file_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="文件不存在或已被删除")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"读取文件失败: {exc}")

    svc = get_storage()
    is_external = bool(str(meta.get("external_path") or "").strip())
    if (not is_external and svc.mode != "local"
            and svc.serve_strategy == "stream_through"):
        rel = _ft_relpath(file_path)
        if svc.local_path_if_present_sync("file_transfer", rel) is None:
            # 本地无副本 → 纯代理;有副本则落入下方 FileResponse(直服更快)
            return await _stream_through_response(f"file_transfer/{rel}",
                                                  request.headers.get("range") if request else None)

    try:
        file_path = await _ensured_outgoing_path(meta, file_path)
    except ObjectNotFound:
        raise HTTPException(status_code=404, detail="文件不存在或已被删除")
    except StorageUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"存储不可用: {exc}")

    filename = _sanitize_filename(str(meta.get("filename", "") or ""), fallback="file.bin")
    return FileResponse(
        path=str(file_path),
        filename=filename,
        media_type="application/octet-stream",
    )


@router.get("/download/token")
async def refresh_download_token(
    file_id: str = Query(..., description="文件 ID"),
    device_id: str = Query(..., description="设备 ID"),
):
    """
    设备请求新的下载 token。用于离线队列命令中 token 已过期的场景。
    仅允许当前已连接的设备调用。
    """
    if not device_hub.get_connection(device_id):
        raise HTTPException(status_code=403, detail="设备未连接")

    _base_dir, outgoing_dir, _submissions_dir = _ensure_file_transfer_dirs()
    try:
        _load_outgoing_meta(outgoing_dir, _validate_file_id(file_id))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="文件不存在或已被删除")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"读取文件元信息失败: {exc}")

    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    ttl = float(getattr(ft_cfg, "download_token_ttl_sec", 3600.0) or 3600.0)
    token = file_transfer_tokens.issue_download_token(device_id=device_id, file_id=file_id, ttl_sec=ttl)
    return {
        "ok": True,
        "token": token,
        "download_path": f"/api/files/download?token={token}",
    }


@router.get("/download/direct-link")
async def refresh_direct_link(
    file_id: str = Query(..., description="文件 ID"),
    device_id: str = Query(..., description="设备 ID"),
):
    """direct_link 下发:客户端遇 401/403(直链过期)时重新解析签名直链。
    解析失败 → 回落发一个服务端下载 token,保证仍能下完。
    """
    if not device_hub.get_connection(device_id):
        raise HTTPException(status_code=403, detail="设备未连接")
    _base_dir, outgoing_dir, _submissions_dir = _ensure_file_transfer_dirs()
    fid = _validate_file_id(file_id)
    try:
        meta, file_path = _load_outgoing_meta(outgoing_dir, fid)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="文件不存在或已被删除")

    if not str(meta.get("external_path") or "").strip():
        try:
            link = await get_storage().resolve_direct_link("file_transfer", _ft_relpath(file_path))
        except Exception:
            link = None
        if link:
            return {"ok": True, "download_path": link}

    # 回落:服务端下载 token(direct_link 的固定 fallback = cache_local 中继)
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    ttl = float(getattr(ft_cfg, "download_token_ttl_sec", 3600.0) or 3600.0)
    token = file_transfer_tokens.issue_download_token(device_id=device_id, file_id=fid, ttl_sec=ttl)
    return {"ok": True, "download_path": f"/api/files/download?token={token}"}


def _validate_upload_id(upload_id: str) -> str:
    value = str(upload_id or "").strip().lower()
    if not (8 <= len(value) <= 64):
        raise ValueError("upload_id 不合法")
    for ch in value:
        if ch not in "0123456789abcdef":
            raise ValueError("upload_id 不合法")
    return value


def _build_chunked_names(filename: str, upload_id: str) -> tuple[str, str]:
    base = _sanitize_filename(filename or "homework.zip", fallback="homework.zip")
    stem = Path(base).stem
    suffix = Path(base).suffix
    if not suffix:
        suffix = ".zip"
    final_name = f"{stem}__{upload_id}{suffix}"
    part_name = f"{final_name}.part"
    return final_name, part_name


@router.get("/submit-status")
async def submit_status(token: str = Query(...), upload_id: str = Query(...), filename: str = Query("homework.zip")):
    """
    分片上传：查询当前已上传偏移（断点续传）。
    """
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()

    item = file_transfer_tokens.validate(token=token, purpose="upload", consume=False)
    if item is None:
        raise HTTPException(status_code=403, detail="无效或过期的上传 token")

    try:
        safe_upload_id = _validate_upload_id(upload_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    device_id = str(item.device_id or "").strip()
    collection = str(item.collection or "").strip()
    if not device_id or not collection:
        raise HTTPException(status_code=403, detail="无效的上传 token")

    safe_device_id = _sanitize_filename(device_id, fallback="device")
    try:
        safe_collection = _sanitize_collection(collection)
    except ValueError:
        raise HTTPException(status_code=403, detail="无效的上传 token")

    folder = submissions_dir / safe_collection / safe_device_id
    folder.mkdir(parents=True, exist_ok=True)

    final_name, part_name = _build_chunked_names(filename, safe_upload_id)
    part_path = folder / part_name
    offset = 0
    try:
        if part_path.exists():
            offset = int(part_path.stat().st_size)
    except Exception:
        offset = 0

    max_bytes = _resolve_cfg_bytes(ft_cfg, "max_submission_file_bytes", 1024 * 1024 * 1024)
    rel_part = str(Path(base_dir.name) / Path(submissions_dir.name) / safe_collection / safe_device_id / part_name).replace(
        "\\", "/"
    )
    return {"ok": True, "upload_id": safe_upload_id, "filename": final_name, "offset": offset, "max_bytes": max_bytes, "part_path": rel_part}


@router.post("/submit-chunk")
async def submit_chunk(
    request: Request,
    token: str = Query(...),
    upload_id: str = Query(...),
    offset: int = Query(...),
    filename: str = Query("homework.zip"),
):
    """
    分片上传：写入一个 chunk（通过短期 token 鉴权，不需要 JWT）。
    - offset 必须等于服务端当前已接收字节数；否则返回 expected_offset 便于断点续传。
    """
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    _base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()

    item = file_transfer_tokens.validate(token=token, purpose="upload", consume=False)
    if item is None:
        raise HTTPException(status_code=403, detail="无效或过期的上传 token")

    try:
        safe_upload_id = _validate_upload_id(upload_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    try:
        safe_offset = int(offset)
    except Exception:
        raise HTTPException(status_code=400, detail="offset 不合法")
    if safe_offset < 0:
        raise HTTPException(status_code=400, detail="offset 不合法")

    device_id = str(item.device_id or "").strip()
    collection = str(item.collection or "").strip()
    if not device_id or not collection:
        raise HTTPException(status_code=403, detail="无效的上传 token")

    safe_device_id = _sanitize_filename(device_id, fallback="device")
    try:
        safe_collection = _sanitize_collection(collection)
    except ValueError:
        raise HTTPException(status_code=403, detail="无效的上传 token")

    folder = submissions_dir / safe_collection / safe_device_id
    folder.mkdir(parents=True, exist_ok=True)

    final_name, part_name = _build_chunked_names(filename, safe_upload_id)
    part_path = folder / part_name

    try:
        current = int(part_path.stat().st_size) if part_path.exists() else 0
    except Exception:
        current = 0

    if current != safe_offset:
        return JSONResponse(
            status_code=409,
            content={"ok": False, "error": "offset mismatch", "expected_offset": current, "filename": final_name},
        )

    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="chunk 不能为空")

    # 避免异常大 chunk 占用内存（客户端默认 1MB，可重试）
    if len(body) > 4 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="chunk 过大（>4MB）")

    max_bytes = _resolve_cfg_bytes(ft_cfg, "max_submission_file_bytes", 1024 * 1024 * 1024)
    if max_bytes > 0 and current + len(body) > max_bytes:
        raise HTTPException(status_code=413, detail=f"文件过大（>{max_bytes} bytes）")

    try:
        with open(part_path, "ab") as f:
            f.write(body)
            f.flush()
        next_offset = current + len(body)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"写入 chunk 失败: {exc}")

    return {"ok": True, "upload_id": safe_upload_id, "filename": final_name, "offset": next_offset, "received": len(body)}


@router.post("/submit-complete")
async def submit_complete(
    req: SubmitCompleteRequest,
    token: str = Query(...),
    upload_id: str = Query(...),
    filename: str = Query("homework.zip"),
):
    """
    分片上传：完成上传并落盘为最终文件。
    """
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()

    item = file_transfer_tokens.validate(token=token, purpose="upload", consume=False)
    if item is None:
        raise HTTPException(status_code=403, detail="无效或过期的上传 token")

    try:
        safe_upload_id = _validate_upload_id(upload_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    device_id = str(item.device_id or "").strip()
    collection = str(item.collection or "").strip()
    if not device_id or not collection:
        raise HTTPException(status_code=403, detail="无效的上传 token")

    safe_device_id = _sanitize_filename(device_id, fallback="device")
    try:
        safe_collection = _sanitize_collection(collection)
    except ValueError:
        raise HTTPException(status_code=403, detail="无效的上传 token")

    folder = submissions_dir / safe_collection / safe_device_id
    folder.mkdir(parents=True, exist_ok=True)

    final_name, part_name = _build_chunked_names(filename, safe_upload_id)
    part_path = folder / part_name
    dest_path = folder / final_name

    if not part_path.exists():
        raise HTTPException(status_code=400, detail="未找到待完成的上传文件（part）")

    try:
        actual_size = int(part_path.stat().st_size)
    except Exception:
        actual_size = 0

    expected_size = int(req.total_size or 0)
    if expected_size <= 0:
        raise HTTPException(status_code=400, detail="total_size 不合法")
    if actual_size != expected_size:
        return JSONResponse(
            status_code=409,
            content={
                "ok": False,
                "error": "size mismatch",
                "expected_size": expected_size,
                "actual_size": actual_size,
                "filename": final_name,
            },
        )

    # 校验 sha256（可选但推荐）。整文件哈希是 CPU/IO 重活，卸到线程池避免独占事件循环。
    sha256_expected = str(req.sha256 or "").strip().lower()
    sha256_got = ""
    try:
        _size, sha256_got = await asyncio.to_thread(_hash_local_file_sync, Path(part_path))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"计算 sha256 失败: {exc}")

    if sha256_expected and sha256_got != sha256_expected:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": "sha256 mismatch", "sha256": sha256_got, "filename": final_name},
        )

    try:
        os.replace(str(part_path), str(dest_path))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"保存最终文件失败: {exc}")

    await asyncio.to_thread(
        get_storage().register_existing_sync, "file_transfer", _ft_relpath(dest_path),
        size=actual_size, sha256=sha256_got)

    uploaded_at = now_iso()
    try:
        await asyncio.to_thread(
            get_storage().save_bytes_sync, "file_transfer",
            _ft_relpath(folder / f"{final_name}.meta.json"),
            json.dumps(
                {
                    "collection": safe_collection,
                    "device_id": safe_device_id,
                    "filename": final_name,
                    "size": int(actual_size),
                    "sha256": sha256_got,
                    "uploaded_at": uploaded_at,
                    "upload_id": safe_upload_id,
                    "source": "chunked",
                },
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8"))
    except Exception as exc:
        logger.warning("write submission meta failed: %s", exc)

    # 成功后撤销 token（允许失败重试）
    try:
        file_transfer_tokens.revoke(token)
    except Exception:
        pass

    rel_path = str(Path(base_dir.name) / Path(submissions_dir.name) / safe_collection / safe_device_id / final_name).replace(
        "\\", "/"
    )
    return {
        "ok": True,
        "collection": safe_collection,
        "device_id": safe_device_id,
        "filename": final_name,
        "size": actual_size,
        "sha256": sha256_got,
        "saved_path": rel_path,
        "uploaded_at": uploaded_at,
    }


async def _submit_homework_impl(token: str = Query(...), file: UploadFile = File(...)):
    """
    学生端上传作业回收文件（通过短期 token 鉴权，不需要 JWT）。
    """
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()

    item = file_transfer_tokens.validate(token=token, purpose="upload", consume=False)
    if item is None:
        raise HTTPException(status_code=403, detail="无效或过期的上传 token")

    device_id = str(item.device_id or "").strip()
    collection = str(item.collection or "").strip()
    if not device_id or not collection:
        raise HTTPException(status_code=403, detail="无效的上传 token")

    safe_device_id = _sanitize_filename(device_id, fallback="device")
    try:
        safe_collection = _sanitize_collection(collection)
    except ValueError:
        raise HTTPException(status_code=403, detail="无效的上传 token")

    folder = submissions_dir / safe_collection / safe_device_id
    folder.mkdir(parents=True, exist_ok=True)

    original_name = str(getattr(file, "filename", "") or "").strip()
    safe_name = _sanitize_filename(original_name or "homework.zip", fallback="homework.zip")
    dest_path = folder / safe_name
    if dest_path.exists():
        dest_path = folder / f"{dest_path.stem}__{uuid.uuid4().hex[:8]}{dest_path.suffix}"
        safe_name = dest_path.name

    max_bytes = _resolve_cfg_bytes(ft_cfg, "max_submission_file_bytes", 1024 * 1024 * 1024)
    try:
        size, sha256 = await _save_upload_file(file, dest_path=dest_path, max_bytes=max_bytes)
    finally:
        try:
            await file.close()
        except Exception:
            pass

    await asyncio.to_thread(
        get_storage().register_existing_sync, "file_transfer", _ft_relpath(dest_path),
        size=size, sha256=sha256)

    # 成功后撤销 token（允许失败重试）
    try:
        file_transfer_tokens.revoke(token)
    except Exception:
        pass

    uploaded_at = now_iso()
    try:
        await asyncio.to_thread(
            get_storage().save_bytes_sync, "file_transfer",
            _ft_relpath(folder / f"{safe_name}.meta.json"),
            json.dumps(
                {
                    "collection": safe_collection,
                    "device_id": safe_device_id,
                    "filename": safe_name,
                    "size": int(size),
                    "sha256": sha256,
                    "uploaded_at": uploaded_at,
                    "original_filename": original_name,
                    "source": "multipart",
                },
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8"))
    except Exception as exc:
        logger.warning("write submission meta failed: %s", exc)

    rel_path = str(Path(base_dir.name) / Path(submissions_dir.name) / safe_collection / safe_device_id / safe_name).replace(
        "\\", "/"
    )
    logger.info(
        "homework submitted: device_id=%s collection=%s name=%s size=%s",
        safe_device_id,
        safe_collection,
        safe_name,
        size,
    )

    return {
        "ok": True,
        "collection": safe_collection,
        "device_id": safe_device_id,
        "filename": safe_name,
        "size": size,
        "sha256": sha256,
        "saved_path": rel_path,
        "uploaded_at": uploaded_at,
    }


if _MULTIPART_OK:
    router.post("/submit")(_submit_homework_impl)
else:

    @router.post("/submit")
    async def submit_homework_unavailable():
        raise HTTPException(
            status_code=500,
            detail='Form data requires "python-multipart" to be installed. Please run: pip install python-multipart',
        )


# ===== 回收记录查询与下载（教师端） =====


@router.get("/submissions/collections", response_model=SubmissionsCollectionsResponse)
async def list_collections_api(
    q: str = Query("", alias="query"),
    limit: int = Query(100),
    current_user: dict = Depends(require_password_changed),
):
    _ = current_user
    _base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()

    query = str(q or "").strip()[:80]
    safe_limit = max(1, min(int(limit or 100), 500))

    # 目录扫描 + (dual/webdav 模式)登记表同步 sqlite 查询 —— 卸到线程,别堵事件循环
    cols = await asyncio.to_thread(
        list_submission_collections, submissions_dir, query=query, limit=safe_limit)
    return {"ok": True, "collections": [c.__dict__ for c in cols]}


@router.get("/submissions/list", response_model=SubmissionsListResponse)
async def list_submissions_api(
    collection: str = Query(...),
    q: str = Query("", alias="query"),
    device_id: str = Query(""),
    limit: int = Query(200),
    current_user: dict = Depends(require_password_changed),
):
    _ = current_user
    _base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()

    try:
        safe_collection = _sanitize_collection(collection)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    query = str(q or "").strip()[:120]
    did = str(device_id or "").strip()[:80]
    safe_limit = max(1, min(int(limit or 200), 1000))

    # 目录扫描 + (dual/webdav 模式)登记表同步 sqlite 查询 —— 卸到线程,别堵事件循环
    rows = await asyncio.to_thread(
        list_submission_items,
        submissions_dir,
        collection=safe_collection,
        query=query,
        device_id=did,
        limit=safe_limit,
    )
    return {"ok": True, "submissions": [r.__dict__ for r in rows]}


@router.get("/submissions/download")
async def download_submission_api(
    collection: str = Query(...),
    device_id: str = Query(...),
    filename: str = Query(...),
    current_user: dict = Depends(require_password_changed),
):
    _ = current_user
    _base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()

    try:
        safe_collection = _sanitize_collection(collection)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    path = get_submission_file_path(
        submissions_dir,
        collection=safe_collection,
        device_id=device_id,
        filename=filename,
    )
    if path is None:
        raise HTTPException(status_code=404, detail="回收文件不存在")

    rel = _rel_under(submissions_dir.parent, path)
    if rel is None:
        # 前缀不匹配(junction/短名等 resolve 差异且双向重试仍失败):按本地文件服务,不 500;
        # 但 mode!=local 下 get_submission_file_path 可能返回"本地不存在待拉回"的路径,
        # 此处无法拉回(求不出 rel),如实 404 而不是让 FileResponse 500。
        logger.warning("submission path outside area after resolve retry: %s", path)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="回收文件不存在")
    else:
        try:
            path = await get_storage().ensure_local("file_transfer", rel)
        except ObjectNotFound:
            raise HTTPException(status_code=404, detail="回收文件不存在")
        except StorageUnavailable as exc:
            raise HTTPException(status_code=503, detail=f"存储不可用: {exc}")

    safe_name = _sanitize_filename(path.name, fallback="submission.zip")
    return FileResponse(path=str(path), filename=safe_name, media_type="application/zip")


@router.post("/submissions/bundle")
async def bundle_submissions_api(
    req: SubmissionsBundleRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    _ = current_user
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()

    try:
        safe_collection = _sanitize_collection(req.collection)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    items = []
    for it in req.items or []:
        did = str(it.device_id or "").strip()
        fname = str(it.filename or "").strip()
        if not did or not fname:
            continue
        items.append((did, fname))

    if not items:
        raise HTTPException(status_code=400, detail="items 不能为空")

    # 0 = 不限制（bundle_submissions 里按 <=0 放行）；未设置时用默认值。
    # 注意：不能用 `getattr(...) or 默认值`——那样配置成 0 会被当假值退回默认，等于设不了“不限制”。
    raw_max_files = getattr(ft_cfg, "max_bundle_files", None)
    try:
        max_files = int(raw_max_files) if raw_max_files is not None else 200
    except (TypeError, ValueError):
        max_files = 200
    max_total = _resolve_cfg_bytes(ft_cfg, "max_bundle_total_bytes", 500 * 1024 * 1024)

    # 生成临时 zip，响应结束后删除
    bundles_dir = base_dir / "bundles"
    bundle_name = _sanitize_filename(
        req.bundle_name or f"submissions_{safe_collection}_{now_iso()}.zip",
        fallback="submissions.zip",
    )
    tmp_path = bundles_dir / f"{uuid.uuid4().hex}_{bundle_name}"

    # bundle_submissions 是纯本地目录打包，被驱逐到远端的成员需先经 ensure_local 拉回；
    # 单个成员拉取失败(未注册/远端不可用)不阻断整体打包，交给 bundle_submissions 既有的
    # "跳过缺失文件" 逻辑处理(仍找不到就还是打不进去)。
    for did, fname in items:
        p = get_submission_file_path(
            submissions_dir, collection=safe_collection, device_id=did, filename=fname
        )
        if p is None:
            continue
        rel = _rel_under(submissions_dir.parent, p)
        if rel is None:
            continue  # 树外路径:本地已在(get_submission_file_path 命中),打包直接用本地文件
        try:
            await get_storage().ensure_local("file_transfer", rel)
        except (ObjectNotFound, StorageUnavailable) as exc:
            logger.warning("bundle member unavailable: collection=%s device=%s file=%s err=%s",
                           safe_collection, did, fname, exc)
        except Exception as exc:
            logger.warning("bundle member ensure_local failed: collection=%s device=%s file=%s err=%s",
                           safe_collection, did, fname, exc)

    try:
        file_count, total_bytes = bundle_submissions(
            submissions_dir,
            collection=safe_collection,
            items=items,
            dest_zip_path=tmp_path,
            max_files=max_files,
            max_total_bytes=max_total,
        )
    except Exception as exc:
        write_audit(
            action="files.submissions.bundle",
            result="failed",
            request=request,
            current_user=current_user,
            detail=f"collection={safe_collection};err={type(exc).__name__}:{exc}",
        )
        raise HTTPException(status_code=500, detail=f"打包失败: {exc}")

    if file_count <= 0:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise HTTPException(status_code=400, detail="没有可打包的回收文件（可能已被删除）")

    write_audit(
        action="files.submissions.bundle",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"collection={safe_collection};files={file_count};bytes={total_bytes}",
    )

    def _cleanup() -> None:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass

    return FileResponse(
        path=str(tmp_path),
        filename=bundle_name,
        media_type="application/zip",
        background=BackgroundTask(_cleanup),
    )


# ========== 回收记录删除 ==========


class DeleteSubmissionsRequest(BaseModel):
    collection: str
    items: list[SubmissionsBundleItem] = Field(default_factory=list)


class DeleteCollectionRequest(BaseModel):
    collection: str


@router.post("/submissions/delete")
async def delete_submissions_api(
    req: DeleteSubmissionsRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """删除指定的回收文件。"""
    _base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()

    try:
        safe_collection = _sanitize_collection(req.collection)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if not req.items:
        raise HTTPException(status_code=400, detail="items 不能为空")

    # delete_submission 经存储门面删除,dual/webdav 模式下有 sqlite 写 —— 整个循环
    # 打包成一次线程跳跃,绝不让同步 DB/磁盘工作卡住事件循环。
    def _work() -> tuple[int, int]:
        ok_count = 0
        fail_count = 0
        for it in req.items:
            did = str(it.device_id or "").strip()
            fname = str(it.filename or "").strip()
            if not did or not fname:
                fail_count += 1
                continue
            if delete_submission(submissions_dir, collection=safe_collection, device_id=did, filename=fname):
                ok_count += 1
            else:
                fail_count += 1
        return ok_count, fail_count

    ok_count, fail_count = await asyncio.to_thread(_work)

    write_audit(
        action="files.submissions.delete",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"collection={safe_collection};deleted={ok_count};failed={fail_count}",
    )

    return {"ok": True, "deleted": ok_count, "failed": fail_count}


@router.post("/submissions/delete-collection")
async def delete_collection_api(
    req: DeleteCollectionRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """删除整个回收批次。"""
    _base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()

    try:
        safe_collection = _sanitize_collection(req.collection)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # delete_collection 经存储门面打墓碑,dual/webdav 模式下有 sqlite 写 → 卸到线程池。
    ok = await asyncio.to_thread(
        delete_submission_collection, submissions_dir, collection=safe_collection)
    if not ok:
        raise HTTPException(status_code=404, detail="批次不存在或删除失败")

    write_audit(
        action="files.submissions.delete-collection",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"collection={safe_collection}",
    )

    return {"ok": True, "collection": safe_collection}


# ========== 远程目录浏览 ==========


@router.post("/browse")
async def browse_device_directory(
    req: BrowseDirectoryRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """浏览学生端目录。"""
    username = current_user.get("sub", "")

    device_id = str(req.device_id or "").strip()
    if not device_id:
        raise HTTPException(status_code=400, detail="device_id 不能为空")

    result = await send_command_to_device(
        device_id,
        "filemanager",
        "browse_directory",
        {
            "path": req.path,
            "page": req.page,
            "page_size": req.page_size,
        },
    )

    if result and result.get("ok"):
        write_audit(
            action="files.browse",
            result="success",
            request=request,
            current_user=username,
            detail=f"device={device_id};path={req.path}",
        )
    return result or {"ok": False, "error": "设备无响应"}


@router.post("/delete")
async def delete_remote_files(
    req: DeleteFilesRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """删除学生端文件。"""
    username = current_user.get("sub", "")

    device_id = str(req.device_id or "").strip()
    if not device_id:
        raise HTTPException(status_code=400, detail="device_id 不能为空")
    if not req.paths:
        raise HTTPException(status_code=400, detail="paths 不能为空")

    result = await send_command_to_device(
        device_id,
        "filemanager",
        "delete_files",
        {"paths": req.paths},
    )

    write_audit(
        action="files.delete",
        result="success" if result and result.get("ok") else "failed",
        request=request,
        current_user=username,
        detail=f"device={device_id};paths={len(req.paths)}",
    )
    return result or {"ok": False, "error": "设备无响应"}


# ========== 远程文件操作（重命名/新建文件夹/下载/上传） ==========


class RenameFileRequest(BaseModel):
    device_id: str
    old_path: str
    new_name: str


class MkdirRequest(BaseModel):
    device_id: str
    path: str
    name: str


class DownloadRemoteRequest(BaseModel):
    device_id: str
    path: str


class UploadRemoteRequest(BaseModel):
    device_id: str
    path: str
    filename: str
    content_base64: str
    overwrite: bool = False


@router.post("/rename")
async def rename_remote_file(
    req: RenameFileRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """重命名学生端文件/目录。"""
    username = current_user.get("sub", "")
    device_id = str(req.device_id or "").strip()
    if not device_id:
        raise HTTPException(status_code=400, detail="device_id 不能为空")
    if not req.old_path or not req.new_name.strip():
        raise HTTPException(status_code=400, detail="old_path 和 new_name 不能为空")

    result = await send_command_to_device(
        device_id, "filemanager", "rename_file",
        {"old_path": req.old_path, "new_name": req.new_name.strip()},
    )
    write_audit(
        action="files.rename",
        result="success" if result and result.get("ok") else "failed",
        request=request, current_user=username,
        detail=f"device={device_id};path={req.old_path};new_name={req.new_name}",
    )
    return result or {"ok": False, "error": "设备无响应"}


@router.post("/mkdir")
async def mkdir_remote(
    req: MkdirRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """在学生端创建文件夹。"""
    username = current_user.get("sub", "")
    device_id = str(req.device_id or "").strip()
    if not device_id:
        raise HTTPException(status_code=400, detail="device_id 不能为空")
    if not req.path or not req.name.strip():
        raise HTTPException(status_code=400, detail="path 和 name 不能为空")

    result = await send_command_to_device(
        device_id, "filemanager", "create_folder",
        {"path": req.path, "name": req.name.strip()},
    )
    write_audit(
        action="files.mkdir",
        result="success" if result and result.get("ok") else "failed",
        request=request, current_user=username,
        detail=f"device={device_id};path={req.path}/{req.name}",
    )
    return result or {"ok": False, "error": "设备无响应"}


@router.post("/download-remote")
async def download_remote_file(
    req: DownloadRemoteRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """从学生端下载文件（base64，最大 10MB）。"""
    username = current_user.get("sub", "")
    device_id = str(req.device_id or "").strip()
    if not device_id:
        raise HTTPException(status_code=400, detail="device_id 不能为空")
    if not req.path:
        raise HTTPException(status_code=400, detail="path 不能为空")

    result = await send_command_to_device(
        device_id, "filemanager", "download_file",
        {"path": req.path},
        timeout=60.0,
    )
    write_audit(
        action="files.download-remote",
        result="success" if result and result.get("ok") else "failed",
        request=request, current_user=username,
        detail=f"device={device_id};path={req.path}",
    )
    return result or {"ok": False, "error": "设备无响应"}


@router.post("/upload-remote")
async def upload_remote_file(
    req: UploadRemoteRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """上传文件到学生端指定路径（base64，最大 10MB）。"""
    username = current_user.get("sub", "")
    device_id = str(req.device_id or "").strip()
    if not device_id:
        raise HTTPException(status_code=400, detail="device_id 不能为空")
    if not req.path or not req.filename.strip() or not req.content_base64:
        raise HTTPException(status_code=400, detail="path, filename, content_base64 不能为空")

    result = await send_command_to_device(
        device_id, "filemanager", "upload_file",
        {
            "path": req.path,
            "filename": req.filename.strip(),
            "content_base64": req.content_base64,
            "overwrite": req.overwrite,
        },
        timeout=60.0,
    )
    write_audit(
        action="files.upload-remote",
        result="success" if result and result.get("ok") else "failed",
        request=request, current_user=username,
        detail=f"device={device_id};path={req.path}/{req.filename}",
    )
    return result or {"ok": False, "error": "设备无响应"}


class SaveRemoteRequest(BaseModel):
    device_id: str
    path: str
    content_base64: str
    expected_modified_at: str = ""


@router.post("/save-remote")
async def save_remote_file(
    req: SaveRemoteRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """写回编辑后的文件内容到学生端（base64，最大 10MB）。"""
    username = current_user.get("sub", "")
    device_id = str(req.device_id or "").strip()
    if not device_id:
        raise HTTPException(status_code=400, detail="device_id 不能为空")
    if not req.path or not req.content_base64:
        raise HTTPException(status_code=400, detail="path 和 content_base64 不能为空")

    result = await send_command_to_device(
        device_id, "filemanager", "write_file",
        {
            "path": req.path,
            "content_base64": req.content_base64,
            "expected_modified_at": req.expected_modified_at,
        },
        timeout=60.0,
    )
    write_audit(
        action="files.save-remote",
        result="success" if result and result.get("ok") else "failed",
        request=request, current_user=username,
        detail=f"device={device_id};path={req.path}",
    )
    return result or {"ok": False, "error": "设备无响应"}


# ========== 远程大文件传输 (remote-pull / remote-push) ==========
#
# 下载（学生机 → Web）走两跳中转，绕开 base64+WS 的 10MB 限制：
#   1) Web   POST /remote-pull/start  → 服务端建 transfer_id + 暂存目录，下发 filemanager.pull_file
#   2) 学生机 分块上传 /remote-pull/{status,chunk,finish}（断点续传 + sha256）
#   3) Web   GET  /remote-pull/fetch  → FileResponse 流式回传后清理暂存
# 上传（Web → 学生机）复用现成文件下发管线：见 /remote-push。


class RemotePullStartRequest(BaseModel):
    device_id: str
    path: str


class RemotePullFinishRequest(BaseModel):
    total_size: int = 0
    sha256: str = ""


def _resolve_remote_pull_context(upload_token: str) -> tuple[str, Path]:
    """校验 upload_token 并返回 (transfer_id, folder)。"""
    item = file_transfer_tokens.validate(token=upload_token, purpose="upload", consume=False)
    if item is None:
        raise HTTPException(status_code=403, detail="无效或过期的上传 token")
    transfer_id = str(item.collection or "").strip()
    if not transfer_id:
        raise HTTPException(status_code=403, detail="无效的上传 token")
    base_dir, _outgoing, _submissions = _ensure_file_transfer_dirs()
    folder = _remote_pull_folder(base_dir, transfer_id)
    folder.mkdir(parents=True, exist_ok=True)
    return transfer_id, folder


@router.post("/remote-pull/start")
async def remote_pull_start(
    req: RemotePullStartRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """发起从学生机拉取一个文件（任意大小）。返回 transfer_id，随后用 /remote-pull/fetch 取回。"""
    username = current_user.get("sub", "")
    device_id = str(req.device_id or "").strip()
    if not device_id:
        raise HTTPException(status_code=400, detail="device_id 不能为空")
    if not req.path:
        raise HTTPException(status_code=400, detail="path 不能为空")
    if not device_hub.get_connection(device_id):
        raise HTTPException(status_code=403, detail="设备未连接")

    base_dir, _outgoing, _submissions = _ensure_file_transfer_dirs()
    _sweep_remote_pull(base_dir)  # 机会式清理废弃任务

    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    ttl = float(getattr(ft_cfg, "download_token_ttl_sec", 3600.0) or 3600.0)

    transfer_id = uuid.uuid4().hex
    folder = _remote_pull_folder(base_dir, transfer_id)
    folder.mkdir(parents=True, exist_ok=True)

    upload_token = file_transfer_tokens.issue_upload_token(
        device_id=device_id, collection=transfer_id, ttl_sec=ttl,
    )
    fetch_token = file_transfer_tokens.issue_download_token(
        device_id=device_id, file_id=transfer_id, ttl_sec=ttl,
    )
    remote_pull_registry.create(
        transfer_id=transfer_id, device_id=device_id, path=req.path,
        folder=folder, fetch_token=fetch_token,
    )

    is_local = _is_local_request(request)
    payload = {
        "transfer_id": transfer_id,
        "path": req.path,
        "upload_token": upload_token,
        "status_path": "/api/files/remote-pull/status",
        "chunk_path": "/api/files/remote-pull/chunk",
        "finish_path": "/api/files/remote-pull/finish",
        "origin": "local" if is_local else "remote",
    }
    res = await send_command_nowait_or_enqueue(
        device_id,
        module="filemanager",
        action="pull_file",
        data=payload,
        ttl_sec=600,
        log_message=f"filemanager:pull transfer_id={transfer_id} path={req.path}",
    )
    res = res if isinstance(res, dict) else {}

    write_audit(
        action="files.remote-pull",
        result="success",
        request=request, current_user=username,
        detail=f"device={device_id};path={req.path};transfer_id={transfer_id}",
    )
    return {"ok": True, "transfer_id": transfer_id, "queued": bool(res.get("queued"))}


@router.get("/remote-pull/status")
async def remote_pull_status(
    upload_token: str = Query(...),
    upload_id: str = Query(...),
    filename: str = Query("file.bin"),
):
    """学生机分块上传：查询当前已上传偏移（断点续传）。"""
    transfer_id, folder = _resolve_remote_pull_context(upload_token)

    try:
        safe_upload_id = _validate_upload_id(upload_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    final_name, part_name = _build_chunked_names(filename, safe_upload_id)
    part_path = folder / part_name
    offset = 0
    try:
        if part_path.exists():
            offset = int(part_path.stat().st_size)
    except Exception:
        offset = 0

    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    # 拉取默认不限大小（用户要求无限制）；如需限制可配置 max_remote_pull_bytes
    max_bytes = _resolve_cfg_bytes(ft_cfg, "max_remote_pull_bytes", 0)
    return {
        "ok": True,
        "transfer_id": transfer_id,
        "upload_id": safe_upload_id,
        "filename": final_name,
        "offset": offset,
        "max_bytes": max_bytes,
    }


@router.post("/remote-pull/chunk")
async def remote_pull_chunk(
    request: Request,
    upload_token: str = Query(...),
    upload_id: str = Query(...),
    offset: int = Query(...),
    filename: str = Query("file.bin"),
):
    """学生机分块上传：写入一个 chunk。"""
    transfer_id, folder = _resolve_remote_pull_context(upload_token)

    try:
        safe_upload_id = _validate_upload_id(upload_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    try:
        safe_offset = int(offset)
    except Exception:
        raise HTTPException(status_code=400, detail="offset 不合法")
    if safe_offset < 0:
        raise HTTPException(status_code=400, detail="offset 不合法")

    final_name, part_name = _build_chunked_names(filename, safe_upload_id)
    part_path = folder / part_name

    try:
        current = int(part_path.stat().st_size) if part_path.exists() else 0
    except Exception:
        current = 0

    if current != safe_offset:
        return JSONResponse(
            status_code=409,
            content={"ok": False, "error": "offset mismatch", "expected_offset": current, "filename": final_name},
        )

    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="chunk 不能为空")

    # chunk 上限 16MB（本地 8MB 分块也能容纳），防止单次内存占用过大
    if len(body) > 16 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="chunk 过大（>16MB）")

    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    max_bytes = _resolve_cfg_bytes(ft_cfg, "max_remote_pull_bytes", 0)
    if max_bytes > 0 and current + len(body) > max_bytes:
        raise HTTPException(status_code=413, detail=f"文件过大（>{max_bytes} bytes）")

    try:
        with open(part_path, "ab") as f:
            f.write(body)
            f.flush()
        next_offset = current + len(body)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"写入 chunk 失败: {exc}")

    remote_pull_registry.update(transfer_id, status="uploading", downloaded_bytes=next_offset)
    return {"ok": True, "upload_id": safe_upload_id, "filename": final_name, "offset": next_offset, "received": len(body)}


@router.post("/remote-pull/finish")
async def remote_pull_finish(
    req: RemotePullFinishRequest,
    upload_token: str = Query(...),
    upload_id: str = Query(...),
    filename: str = Query("file.bin"),
):
    """学生机分块上传：完成并落盘，校验 size + sha256。"""
    transfer_id, folder = _resolve_remote_pull_context(upload_token)

    try:
        safe_upload_id = _validate_upload_id(upload_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    final_name, part_name = _build_chunked_names(filename, safe_upload_id)
    part_path = folder / part_name
    dest_path = folder / final_name

    expected_size = int(req.total_size or 0)
    if expected_size < 0:
        raise HTTPException(status_code=400, detail="total_size 不合法")

    # 空文件：客户端不会上传任何 chunk，直接创建空目标文件
    if expected_size == 0:
        sha256_expected = str(req.sha256 or "").strip().lower()
        sha256_got = hashlib.sha256(b"").hexdigest()
        if sha256_expected and sha256_got != sha256_expected:
            return JSONResponse(
                status_code=400,
                content={"ok": False, "error": "sha256 mismatch", "sha256": sha256_got, "filename": final_name},
            )
        try:
            dest_path.write_bytes(b"")
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"保存空文件失败: {exc}")
        remote_pull_registry.update(
            transfer_id, status="ready", filename=final_name, dest=str(dest_path),
            size=0, sha256=sha256_got, progress=100.0, downloaded_bytes=0, total_bytes=0,
        )
        if device_copy_registry.get(transfer_id) is not None:
            _dc_task = asyncio.create_task(_complete_device_copy_and_dispatch(transfer_id))
            _background_tasks.add(_dc_task)
            _dc_task.add_done_callback(_background_tasks.discard)
        return {"ok": True, "transfer_id": transfer_id, "filename": final_name, "size": 0, "sha256": sha256_got}

    if not part_path.exists():
        raise HTTPException(status_code=400, detail="未找到待完成的上传文件（part）")

    try:
        actual_size = int(part_path.stat().st_size)
    except Exception:
        actual_size = 0

    if actual_size != expected_size:
        return JSONResponse(
            status_code=409,
            content={"ok": False, "error": "size mismatch", "expected_size": expected_size,
                     "actual_size": actual_size, "filename": final_name},
        )

    # 整文件哈希卸到线程池，避免独占事件循环。
    sha256_expected = str(req.sha256 or "").strip().lower()
    sha256_got = ""
    try:
        _size, sha256_got = await asyncio.to_thread(_hash_local_file_sync, Path(part_path))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"计算 sha256 失败: {exc}")

    if sha256_expected and sha256_got != sha256_expected:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": "sha256 mismatch", "sha256": sha256_got, "filename": final_name},
        )

    try:
        os.replace(str(part_path), str(dest_path))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"保存最终文件失败: {exc}")

    remote_pull_registry.update(
        transfer_id, status="ready", filename=final_name, dest=str(dest_path),
        size=actual_size, sha256=sha256_got, progress=100.0,
        downloaded_bytes=actual_size, total_bytes=actual_size,
    )
    if device_copy_registry.get(transfer_id) is not None:
        _dc_task = asyncio.create_task(_complete_device_copy_and_dispatch(transfer_id))
        _background_tasks.add(_dc_task)
        _dc_task.add_done_callback(_background_tasks.discard)
    return {
        "ok": True,
        "transfer_id": transfer_id,
        "filename": final_name,
        "size": actual_size,
        "sha256": sha256_got,
    }


@router.get("/remote-pull/admin-status")
async def remote_pull_admin_status(
    transfer_id: str = Query(...),
    current_user: dict = Depends(require_password_changed),
):
    """管理端轮询拉取进度（WS 断线兜底）。ready 时返回 fetch_token。"""
    _ = current_user
    item = remote_pull_registry.get(transfer_id)
    if not item:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    ready = item.get("status") == "ready"
    return {
        "ok": True,
        "transfer_id": transfer_id,
        "status": item.get("status", ""),
        "progress": item.get("progress", 0.0),
        "downloaded_bytes": item.get("downloaded_bytes", 0),
        "total_bytes": item.get("total_bytes", 0),
        "filename": item.get("display_name") or item.get("filename", ""),
        "size": item.get("size", 0),
        "error": item.get("error", ""),
        "fetch_token": item.get("fetch_token", "") if ready else "",
    }


@router.get("/remote-pull/fetch")
async def remote_pull_fetch(
    transfer_id: str = Query(...),
    token: str = Query(...),
):
    """管理端通过 fetch_token 流式下载已暂存的文件，返回后清理暂存。"""
    item = remote_pull_registry.get(transfer_id)
    if not item:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")

    tok = file_transfer_tokens.validate(token=token, purpose="download", consume=False)
    if tok is None or str(tok.file_id) != str(transfer_id):
        raise HTTPException(status_code=403, detail="无效或过期的下载 token")

    if item.get("status") != "ready":
        raise HTTPException(status_code=409, detail="文件尚未准备好")

    dest = Path(item.get("dest", ""))
    if not dest.exists():
        raise HTTPException(status_code=404, detail="文件不存在")

    folder = item.get("folder", "")
    display = item.get("display_name") or dest.name

    def _cleanup():
        try:
            if folder:
                shutil.rmtree(folder, ignore_errors=True)
        except Exception:
            pass
        remote_pull_registry.remove(transfer_id)
        file_transfer_tokens.revoke(token)

    logger.info("serving remote-pull file: transfer_id=%s size=%s", transfer_id, item.get("size"))
    return FileResponse(
        path=str(dest),
        filename=display,
        media_type="application/octet-stream",
        background=BackgroundTask(_cleanup),
    )


# ========== Web → 学生机 大文件上传（复用文件下发管线） ==========


class RemotePushRequest(BaseModel):
    device_id: str
    file_id: str  # 由 /api/files/upload 返回
    save_dir: str  # 目标目录（绝对路径）
    filename: str = ""  # 保存文件名，留空用原名
    overwrite: bool = False


@router.post("/remote-push")
async def remote_push_file(
    req: RemotePushRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """把已上传到服务端 outgoing 的文件投递到指定学生机目录（任意大小，复用 filetransfer 下载管线）。"""
    username = current_user.get("sub", "")
    device_id = str(req.device_id or "").strip()
    if not device_id:
        raise HTTPException(status_code=400, detail="device_id 不能为空")
    if not req.save_dir.strip():
        raise HTTPException(status_code=400, detail="save_dir 不能为空")
    if not device_hub.get_connection(device_id):
        raise HTTPException(status_code=403, detail="设备未连接")

    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    _base_dir, outgoing_dir, _submissions = _ensure_file_transfer_dirs()

    try:
        file_id = _validate_file_id(req.file_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    try:
        meta, _file_path = _load_outgoing_meta(outgoing_dir, file_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="文件不存在或已被删除")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"读取文件元信息失败: {exc}")

    save_as = _sanitize_filename(req.filename or meta.get("filename", ""),
                                 fallback=str(meta.get("filename") or "file.bin"))
    ttl = float(getattr(ft_cfg, "download_token_ttl_sec", 3600.0) or 3600.0)
    is_local = _is_local_request(request)

    token = file_transfer_tokens.issue_download_token(device_id=device_id, file_id=file_id, ttl_sec=ttl)
    payload = {
        "file_id": file_id,
        "filename": meta.get("filename", ""),
        "save_as": save_as,
        "save_dir": req.save_dir.strip(),
        "overwrite": req.overwrite,
        "size": int(meta.get("size", 0) or 0),
        "sha256": str(meta.get("sha256", "") or ""),
        "download_path": f"/api/files/download?token={token}",
        "token_refresh_path": f"/api/files/download/token?file_id={file_id}",
        "post_action": "none",
        "extract_dir": "",
        "run_args": "",
        "origin": "local" if is_local else "remote",
    }
    res = await send_command_nowait_or_enqueue(
        device_id,
        module="filetransfer",
        action="download_file",
        data=payload,
        ttl_sec=14400,
        log_message=f"filetransfer:remote-push file_id={file_id} save_as={save_as} dir={req.save_dir}",
    )
    res = res if isinstance(res, dict) else {"ok": False, "error": "invalid response"}

    write_audit(
        action="files.remote-push",
        result="success" if res.get("ok") or res.get("queued") else "failed",
        request=request, current_user=username,
        detail=f"device={device_id};file_id={file_id};dir={req.save_dir};save_as={save_as}",
    )

    # 写入下发历史 + 单设备状态，和正规文件下发一致（见 dispatch_outgoing_file）。
    # 这样：①GET /dispatch/status/{file_id} 轮询能返回行；②刷新页面后 /dispatch/active
    # 能重建右侧任务面板；③客户端上报 download_result 时经 update_dispatch_device_status_by_file
    # （按 file_id+device_id）自动落库为 completed/failed。
    if res.get("ok"):
        dev_status = "downloading"   # 客户端已接受，后台下载中
    elif res.get("queued"):
        dev_status = "queued"
    else:
        dev_status = "failed"
    try:
        from ..db.crud import create_file_dispatch_device_statuses
        dispatch_record = create_file_dispatch_history(
            file_id=file_id,
            filename=meta.get("filename", ""),
            size_bytes=int(meta.get("size", 0) or 0),
            sha256=str(meta.get("sha256", "") or ""),
            save_as=save_as,
            target_count=1,
            success_count=1 if res.get("ok") else 0,
            fail_count=1 if dev_status == "failed" else 0,
            created_by=username,
        )
        dispatch_id = dispatch_record.get("id") if isinstance(dispatch_record, dict) else 0
        if dispatch_id:
            create_file_dispatch_device_statuses(dispatch_id, [{
                "device_id": device_id,
                "status": dev_status,
                "error_message": str(res.get("error", "")),
            }])
    except Exception as exc:
        logger.warning("write remote-push dispatch history failed: %s", exc)

    return {
        "ok": True,
        "file_id": file_id,
        "filename": meta.get("filename", ""),
        "save_as": save_as,
        "size": int(meta.get("size", 0) or 0),
        "device_id": device_id,
        "result": res,
        "queued": bool(res.get("queued")),
    }


# ========== 跨设备直接复制 & 多设备批量同步文件操作 ==========

_PROTECTED_PORTABLE_ROOTS = frozenset({
    "~home",
    "~user",
    "~desktop",
    "~documents",
    "~downloads",
    "~downloads_system",
    "~music",
    "~pictures",
    "~videos",
})

_PROTECTED_WIN_SYSTEM_PREFIXES = (
    "c:/windows",
    "c:/program files",
    "c:/program files (x86)",
    "c:/programdata",
    "c:/$recycle.bin",
    "c:/system volume information",
)


def _validate_portable_or_abs_path(raw: str) -> str:
    """基础路径校验：禁止空路径、控制字符和可移植路径中的 '..' 穿越。"""
    text = str(raw or "").strip()
    if not text or "\x00" in text:
        raise HTTPException(status_code=400, detail="路径不能为空或包含非法字符")
    if text.startswith("~"):
        norm = text.replace("\\", "/")
        parts = [seg for seg in norm.split("/")[1:] if seg]
        if any(seg == ".." for seg in parts):
            raise HTTPException(status_code=400, detail="可移植路径不允许包含 '..'")
    return text


def _validate_batch_delete_path(raw: str) -> str:
    """批量删除路径红线：禁止盘符根目录、受保护用户根目录以及系统目录。"""
    text = _validate_portable_or_abs_path(raw)
    norm = text.replace("\\", "/").rstrip("/")
    low = norm.lower()
    if not low or low in ("/", ".") or re.fullmatch(r"[a-z]:", low):
        raise HTTPException(status_code=400, detail=f"禁止批量删除根目录: {text}")
    if low in _PROTECTED_PORTABLE_ROOTS:
        raise HTTPException(status_code=400, detail=f"禁止批量删除用户核心目录本身: {text}")
    for prefix in _PROTECTED_WIN_SYSTEM_PREFIXES:
        if low == prefix or low.startswith(prefix + "/"):
            raise HTTPException(status_code=400, detail=f"禁止操作受保护系统路径: {text}")
    return text


class DeviceCopySourceItem(BaseModel):
    path: str
    is_dir: bool = False


class DeviceCopyRequest(BaseModel):
    source_device_id: str
    source_paths: List[str] = Field(default_factory=list)
    source_items: List[DeviceCopySourceItem] = Field(default_factory=list)
    target_device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    save_dir: str = ""
    overwrite: bool = True
    save_to_library: bool = False
    prefer_p2p: bool = True
    post_action: str = "none"
    extract_dir: str = ""
    run_args: str = ""


class BatchProbeRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    paths: List[str]
    check_new_name: str = ""


class BatchDeleteRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    paths: List[str]
    skip_missing: bool = True


class BatchRenameItem(BaseModel):
    old_path: str
    new_name: str


class BatchRenameRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    old_path: str = ""
    new_name: str = ""
    items: List[BatchRenameItem] = Field(default_factory=list)
    on_conflict: str = "skip"  # skip | overwrite


class BatchMkdirRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    path: str
    name: str
    exist_ok: bool = True
    queue_offline: bool = False


class BatchPushRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    file_id: str
    save_dir: str
    filename: str = ""
    overwrite: bool = False


async def _complete_device_copy_and_dispatch(copy_id: str) -> None:
    """跨设备复制阶段 2：源机文件落盘校验完成后，零拷贝移入 outgoing 并自动下发至目标设备群。"""
    job = device_copy_registry.claim_dispatch(copy_id)
    if not job:
        return

    pull_item = remote_pull_registry.get(copy_id)
    if not pull_item or pull_item.get("status") != "ready":
        err = "源设备文件尚未就绪或已过期"
        device_copy_registry.update(copy_id, stage="failed", error=err)
        await device_hub._notify_subscribers({
            "type": "device_copy_failed",
            "copy_id": copy_id,
            "batch_id": job.get("batch_id", ""),
            "source_device_id": job.get("source_device_id", ""),
            "filename": job.get("filename", ""),
            "error": err,
        })
        return

    _base_dir, outgoing_dir, _submissions = _ensure_file_transfer_dirs()
    src_dest = Path(str(pull_item.get("dest", "") or ""))
    pull_folder = Path(str(pull_item.get("folder", "") or ""))
    filename = _sanitize_filename(
        str(pull_item.get("filename") or job.get("filename") or "file.bin"),
        fallback="file.bin",
    )
    size = int(pull_item.get("size", 0) or 0)
    sha256 = str(pull_item.get("sha256", "") or "").lower()
    save_to_library = bool(job.get("save_to_library", False))
    creator = str(job.get("creator", "") or "")

    try:
        file_id = ""
        if save_to_library and sha256:
            existing = await run_db(get_file_asset_by_hash, sha256, creator)
            if existing is not None:
                try:
                    ex_fid = str(existing.get("file_id") or "")
                    _load_outgoing_meta(outgoing_dir, ex_fid)
                    file_id = ex_fid
                except Exception:
                    file_id = ""

        if not file_id:
            file_id = uuid.uuid4().hex
            out_folder = outgoing_dir / file_id
            out_dest = out_folder / filename

            def _move_into_outgoing() -> None:
                out_folder.mkdir(parents=True, exist_ok=True)
                try:
                    os.replace(str(src_dest), str(out_dest))
                except OSError:
                    shutil.move(str(src_dest), str(out_dest))
                get_storage().register_existing_sync(
                    "file_transfer", _ft_relpath(out_dest), size=size, sha256=sha256
                )
                meta = {
                    "file_id": file_id,
                    "filename": filename,
                    "original_filename": filename,
                    "size": size,
                    "sha256": sha256,
                    "content_type": "",
                    "uploaded_at": now_iso(),
                    "ephemeral": not save_to_library,
                    "source_device_id": job.get("source_device_id", ""),
                }
                get_storage().save_bytes_sync(
                    "file_transfer",
                    _ft_relpath(out_folder / "meta.json"),
                    json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"),
                )
                if save_to_library:
                    create_file_asset(
                        file_id=file_id,
                        sha256=sha256,
                        size_bytes=size,
                        filename=filename,
                        content_type="",
                        created_by=creator,
                        created_at=meta["uploaded_at"],
                    )

            await asyncio.to_thread(_move_into_outgoing)

        # 清理阶段 1 暂存目录与登记项
        remote_pull_registry.remove(copy_id)
        if pull_folder.exists():
            await asyncio.to_thread(shutil.rmtree, str(pull_folder), True)

        is_dir_job = bool(job.get("is_dir", False))
        # 文件夹跨机复制：使用不冲突的临时 zip 文件名下载到目标目录，解压还原原目录后再自动删除临时 zip
        dispatch_save_as = f".__cc_dircopy_{file_id[:8]}.zip" if is_dir_job else filename
        dispatch_post_action = "extract" if is_dir_job else str(job.get("post_action") or "none")
        dispatch_extract_dir = str(job.get("save_dir") or "") if is_dir_job else str(job.get("extract_dir") or "")
        display_filename = f"{job.get('filename', filename)} (文件夹)" if is_dir_job else filename

        dispatch_res = await _dispatch_file_to_targets(
            file_id=file_id,
            targets=list(job.get("target_device_ids") or []),
            save_as=dispatch_save_as,
            save_dir=str(job.get("save_dir") or ""),
            overwrite=True if is_dir_job else bool(job.get("overwrite", True)),
            post_action=dispatch_post_action,
            extract_dir=dispatch_extract_dir,
            run_args="" if is_dir_job else str(job.get("run_args") or ""),
            origin=str(job.get("origin") or "remote"),
            current_user=job.get("current_user") or {"sub": creator},
            request=None,
            audit_action="files.device_copy_dispatch",
            touch_library=save_to_library and not is_dir_job,
            cleanup_archive=is_dir_job,
        )

        device_copy_registry.update(
            copy_id,
            stage="dispatching",
            pull_progress=100.0,
            file_id=file_id,
            save_as=dispatch_res.get("save_as", dispatch_save_as),
            size=size,
            sha256=sha256,
            results=dispatch_res.get("results", {}),
            queued_count=int(dispatch_res.get("queued_count", 0) or 0),
        )

        await device_hub._notify_subscribers({
            "type": "device_copy_dispatched",
            "copy_id": copy_id,
            "batch_id": job.get("batch_id", ""),
            "source_device_id": job.get("source_device_id", ""),
            "transport": "server_relay",
            "is_dir": is_dir_job,
            "file_id": file_id,
            "filename": display_filename,
            "save_as": dispatch_res.get("save_as", dispatch_save_as),
            "size": size,
            "sha256": sha256,
            "target_device_ids": dispatch_res.get("target_device_ids", []),
            "results": dispatch_res.get("results", {}),
            "queued_count": dispatch_res.get("queued_count", 0),
        })
    except Exception as exc:
        logger.exception("device_copy stage 2 failed: copy_id=%s", copy_id)
        err = f"分发失败: {exc}"
        device_copy_registry.update(copy_id, stage="failed", error=err)
        await device_hub._notify_subscribers({
            "type": "device_copy_failed",
            "copy_id": copy_id,
            "batch_id": job.get("batch_id", ""),
            "source_device_id": job.get("source_device_id", ""),
            "filename": filename,
            "error": err,
        })


def _device_lan_subnet(device_id: str) -> tuple[str, str]:
    """返回设备的 (lan_ip, /24 子网前缀)。"""
    dev = get_device(device_id)
    if dev is None:
        return "", ""
    lan = (getattr(dev, "lan_ip", "") or "").strip() or (getattr(dev, "ip", "") or "").strip()
    return lan, _subnet24(lan)


def _can_use_source_p2p(
    source_id: str,
    targets: list[str],
    *,
    is_dir: bool,
    save_to_library: bool,
    prefer_p2p: bool = True,
) -> bool:
    """判定本次跨机复制是否满足「同 /24 局域网源机直连 P2P」快通道条件。"""
    if not prefer_p2p or is_dir or save_to_library:
        return False
    if not bool(get_p2p_relay_enabled()):
        return False
    if not device_hub.get_connection(source_id):
        return False
    _src_ip, src_sub = _device_lan_subnet(source_id)
    if not src_sub:
        return False
    for tid in targets:
        if not device_hub.get_connection(tid):
            return False
        _tip, t_sub = _device_lan_subnet(tid)
        if t_sub != src_sub:
            return False
    return True


async def _start_pull_stage_for_copy(copy_id: str) -> tuple[bool, str]:
    """启动跨机复制的「服务端中转」阶段 1（源机分块拉取到服务端）；也供 P2P 直连失败回退调用。"""
    job = device_copy_registry.get(copy_id)
    if not job:
        return False, "复制任务不存在"

    base_dir, _outgoing, _submissions = _ensure_file_transfer_dirs()
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    ttl = float(getattr(ft_cfg, "download_token_ttl_sec", 3600.0) or 3600.0)

    source_id = str(job["source_device_id"])
    src_path = str(job["source_path"])
    is_dir = bool(job.get("is_dir", False))
    origin = str(job.get("origin") or "remote")
    targets = list(job.get("target_device_ids") or [])

    folder = _remote_pull_folder(base_dir, copy_id)
    folder.mkdir(parents=True, exist_ok=True)
    upload_token = file_transfer_tokens.issue_upload_token(
        device_id=source_id, collection=copy_id, ttl_sec=ttl,
    )
    fetch_token = file_transfer_tokens.issue_download_token(
        device_id=source_id, file_id=copy_id, ttl_sec=ttl,
    )
    remote_pull_registry.create(
        transfer_id=copy_id, device_id=source_id, path=src_path,
        folder=folder, fetch_token=fetch_token,
    )
    payload = {
        "transfer_id": copy_id,
        "path": src_path,
        "upload_token": upload_token,
        "status_path": "/api/files/remote-pull/status",
        "chunk_path": "/api/files/remote-pull/chunk",
        "finish_path": "/api/files/remote-pull/finish",
        "origin": origin,
        "archive_dir": is_dir,
    }
    res = await send_command_nowait_or_enqueue(
        source_id,
        module="filemanager",
        action="pull_file",
        data=payload,
        ttl_sec=600,
        log_message=f"filemanager:device-copy copy_id={copy_id} path={src_path} is_dir={is_dir} targets={len(targets)}",
    )
    res = res if isinstance(res, dict) else {}
    if not res.get("ok") and not res.get("queued"):
        err = str(res.get("error") or "源设备拒绝读取文件")
        device_copy_registry.update(copy_id, stage="failed", error=err)
        return False, err
    return True, ""


async def _run_p2p_source_copy(copy_id: str) -> None:
    """Phase 3 源机直连 P2P：让源机直接对同网段目标机提供 HTTP 只读服务；失败自动回退服务端中转。"""
    import secrets as _secrets

    job = device_copy_registry.get(copy_id)
    if not job:
        return

    source_id = str(job["source_device_id"])
    targets = list(job.get("target_device_ids") or [])
    p2p_cfg = get_p2p_relay_config()
    relay_port = int(p2p_cfg.get("relay_port", 8770))
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    ttl = float(getattr(ft_cfg, "download_token_ttl_sec", 3600.0) or 3600.0)
    session_key = _secrets.token_hex(16)

    async def _fallback_to_server(reason: str) -> None:
        logger.info("device_copy p2p_direct fallback to server_relay: copy_id=%s reason=%s", copy_id, reason)
        device_copy_registry.update(copy_id, transport="server_relay")
        ok, err = await _start_pull_stage_for_copy(copy_id)
        if not ok:
            await device_hub._notify_subscribers({
                "type": "device_copy_failed",
                "copy_id": copy_id,
                "batch_id": job.get("batch_id", ""),
                "source_device_id": source_id,
                "filename": job.get("filename", ""),
                "error": err,
            })

    fut = relay_coordinator.register(copy_id, source_id)
    try:
        cmd_res = await send_command_to_device(
            source_id,
            "p2p_relay",
            "serve_local_file",
            {
                "file_id": copy_id,
                "path": job["source_path"],
                "session_key": session_key,
                "ttl_sec": int(ttl),
                "port": relay_port,
            },
            timeout=10.0,
        )
    except Exception as exc:
        relay_coordinator.discard(copy_id, source_id)
        await _fallback_to_server(f"serve_local_file send error: {exc}")
        return

    if not isinstance(cmd_res, dict) or not cmd_res.get("ok"):
        relay_coordinator.discard(copy_id, source_id)
        err_msg = str((cmd_res or {}).get("error") or "serve_local_file rejected")
        await _fallback_to_server(err_msg)
        return

    timeout = min(20.0, float(p2p_cfg.get("ready_timeout_sec", 60)))
    ready = await relay_coordinator.wait_for(copy_id, source_id, fut, timeout)
    if not ready or not ready.get("ok") or not ready.get("lan_ip"):
        reason = str((ready or {}).get("error") or "relay_ready timeout")
        await _fallback_to_server(reason)
        return

    claimed = device_copy_registry.claim_dispatch(copy_id)
    if not claimed:
        return

    lan_ip = str(ready.get("lan_ip") or "")
    port = int(ready.get("port") or relay_port)
    filename = _sanitize_filename(
        str(ready.get("filename") or job.get("filename") or "file.bin"),
        fallback="file.bin",
    )
    size = int(ready.get("size", 0) or 0)
    sha256 = str(ready.get("sha256", "") or "").lower()
    relay_token = make_relay_download_token(session_key, copy_id, ttl)
    download_url = f"http://{lan_ip}:{port}/relay?file_id={copy_id}&token={relay_token}"

    common_payload = {
        "file_id": copy_id,
        "filename": filename,
        "save_as": filename,
        "save_dir": str(job.get("save_dir") or ""),
        "overwrite": bool(job.get("overwrite", True)),
        "size": size,
        "sha256": sha256,
        "download_path": download_url,
        "fallback_download_path": "",
        "relay_mode": True,
        "post_action": str(job.get("post_action") or "none"),
        "extract_dir": str(job.get("extract_dir") or ""),
        "run_args": str(job.get("run_args") or ""),
        "origin": str(job.get("origin") or "remote"),
    }

    async def _send_direct(did: str) -> tuple[str, dict]:
        try:
            r = await send_command_nowait_or_enqueue(
                did,
                module="filetransfer",
                action="download_file",
                data=dict(common_payload),
                ttl_sec=int(ttl),
                log_message=f"filetransfer:p2p-device-copy file_id={copy_id} from={source_id}",
            )
            return did, r if isinstance(r, dict) else {"ok": False, "error": "invalid response"}
        except Exception as exc:
            return did, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    raw_results = await asyncio.gather(*[_send_direct(did) for did in targets])
    results: dict[str, dict] = {}
    ok_count = 0
    queued_count = 0
    for did, res in raw_results:
        results[did] = res
        if res.get("ok"):
            ok_count += 1
        elif res.get("queued"):
            queued_count += 1

    creator = str(job.get("creator") or "")

    def _record_p2p_db() -> None:
        from ..db.crud import create_file_dispatch_device_statuses
        rec = create_file_dispatch_history(
            file_id=copy_id,
            filename=filename,
            size_bytes=size,
            sha256=sha256,
            save_as=filename,
            target_count=len(targets),
            success_count=ok_count,
            fail_count=len(targets) - ok_count - queued_count,
            created_by=creator,
        )
        did_rec = rec.get("id") if isinstance(rec, dict) else 0
        if did_rec:
            statuses = []
            for dev_id, r in results.items():
                st = "downloading" if r.get("ok") else ("queued" if r.get("queued") else "failed")
                statuses.append({
                    "device_id": dev_id,
                    "status": st,
                    "error_message": str(r.get("error", "")),
                })
            create_file_dispatch_device_statuses(did_rec, statuses)

    try:
        await run_db(_record_p2p_db)
    except Exception as exc:
        logger.warning("write p2p device-copy dispatch history failed: %s", exc)

    write_audit(
        action="files.device_copy_p2p",
        result="success",
        request=None,
        current_user=job.get("current_user") or {"sub": creator},
        detail=f"source={source_id};file_id={copy_id};targets={len(targets)};ok={ok_count};lan={lan_ip}:{port}",
    )

    device_copy_registry.update(
        copy_id,
        stage="dispatching",
        transport="p2p_direct",
        pull_progress=100.0,
        file_id=copy_id,
        save_as=filename,
        size=size,
        sha256=sha256,
        results=results,
        queued_count=queued_count,
    )

    await device_hub._notify_subscribers({
        "type": "device_copy_dispatched",
        "copy_id": copy_id,
        "batch_id": job.get("batch_id", ""),
        "source_device_id": source_id,
        "transport": "p2p_direct",
        "is_dir": False,
        "file_id": copy_id,
        "filename": filename,
        "save_as": filename,
        "size": size,
        "sha256": sha256,
        "target_device_ids": targets,
        "results": results,
        "queued_count": queued_count,
    })


@router.post("/device-copy")
async def start_device_copy(
    req: DeviceCopyRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """跨设备直接复制文件或文件夹：支持同网段源机直连 P2P 加速与服务端中转自动回退。"""
    source_id = str(req.source_device_id or "").strip()
    if not source_id:
        raise HTTPException(status_code=400, detail="source_device_id 不能为空")

    source_entries: list[tuple[str, bool]] = []
    if req.source_items:
        for item in req.source_items:
            p = _validate_portable_or_abs_path(item.path)
            source_entries.append((p, bool(item.is_dir)))
    else:
        for p in (req.source_paths or []):
            if str(p or "").strip():
                source_entries.append((_validate_portable_or_abs_path(p), False))

    if not source_entries:
        raise HTTPException(status_code=400, detail="source_paths 不能为空")
    if len(source_entries) > 50:
        raise HTTPException(status_code=400, detail="单次最多同时复制 50 个项目")

    targets = _resolve_target_device_ids(req.target_device_ids, req.group_ids)
    if not targets:
        raise HTTPException(status_code=400, detail="请至少选择一个目标设备")

    await assert_device_scope(current_user, [source_id] + list(targets), req.group_ids)

    if not device_hub.get_connection(source_id):
        raise HTTPException(status_code=409, detail="源设备当前未在线，无法读取文件")

    base_dir, _outgoing, _submissions = _ensure_file_transfer_dirs()
    await asyncio.to_thread(_sweep_remote_pull, base_dir)

    is_local = _is_local_request(request)
    origin = "local" if is_local else "remote"
    creator = current_username(current_user)
    batch_id = f"copy_{uuid.uuid4().hex[:12]}" if len(source_entries) > 1 else ""

    save_dir = str(req.save_dir or "").strip()
    if save_dir:
        save_dir = _validate_portable_or_abs_path(save_dir)

    post_action = str(req.post_action or "none").strip().lower()
    if post_action not in ("none", "run", "run_admin", "open_dir", "extract"):
        post_action = "none"
    if len(source_entries) > 1 and post_action == "extract":
        post_action = "none"

    tasks_out = []
    for src_path, is_dir in source_entries:
        copy_id = uuid.uuid4().hex
        display_name = Path(src_path.replace("\\", "/")).name or ("folder" if is_dir else "file.bin")

        use_source_p2p = await run_db(
            lambda _is_dir=is_dir: _can_use_source_p2p(
                source_id,
                targets,
                is_dir=_is_dir,
                save_to_library=bool(req.save_to_library),
                prefer_p2p=bool(req.prefer_p2p),
            )
        )
        transport = "p2p_direct" if use_source_p2p else "server_relay"

        device_copy_registry.create(
            copy_id=copy_id,
            batch_id=batch_id,
            source_device_id=source_id,
            source_path=src_path,
            filename=display_name,
            target_device_ids=targets,
            save_dir=save_dir,
            overwrite=req.overwrite,
            save_to_library=req.save_to_library and not is_dir,
            post_action=post_action,
            extract_dir=req.extract_dir or "",
            run_args=req.run_args or "",
            origin=origin,
            creator=creator,
            current_user=current_user,
            is_dir=is_dir,
            transport=transport,
        )

        if use_source_p2p:
            _p2p_task = asyncio.create_task(_run_p2p_source_copy(copy_id))
            _background_tasks.add(_p2p_task)
            _p2p_task.add_done_callback(_background_tasks.discard)
            tasks_out.append({
                "copy_id": copy_id,
                "source_path": src_path,
                "filename": display_name,
                "is_dir": is_dir,
                "transport": "p2p_direct",
                "stage": "pulling",
                "error": "",
                "target_device_ids": targets,
            })
        else:
            ok, err = await _start_pull_stage_for_copy(copy_id)
            tasks_out.append({
                "copy_id": copy_id,
                "source_path": src_path,
                "filename": display_name,
                "is_dir": is_dir,
                "transport": "server_relay",
                "stage": "pulling" if ok else "failed",
                "error": "" if ok else err,
                "target_device_ids": targets,
            })

    write_audit(
        action="files.device_copy",
        result="success",
        request=request,
        current_user=current_user,
        detail=(
            f"source={source_id};items={len(source_entries)};targets={len(targets)};"
            f"save_dir={save_dir};save_to_library={req.save_to_library}"
        ),
    )
    return {
        "ok": True,
        "batch_id": batch_id,
        "source_device_id": source_id,
        "target_device_ids": targets,
        "tasks": tasks_out,
    }


@router.get("/device-copy/{copy_id}")
async def get_device_copy_status(
    copy_id: str,
    current_user: dict = Depends(require_password_changed),
):
    """查询跨设备复制任务两阶段进度（WS 断线兜底轮询）。"""
    job = device_copy_registry.get(copy_id)
    if not job:
        raise HTTPException(status_code=404, detail="复制任务不存在或已过期")
    await assert_device_scope(
        current_user,
        [str(job.get("source_device_id") or "")] + list(job.get("target_device_ids") or []),
    )
    return {
        "ok": True,
        "copy_id": copy_id,
        "batch_id": job.get("batch_id", ""),
        "source_device_id": job.get("source_device_id", ""),
        "filename": job.get("filename", ""),
        "is_dir": bool(job.get("is_dir", False)),
        "transport": job.get("transport", "server_relay"),
        "stage": job.get("stage", ""),
        "pull_progress": job.get("pull_progress", 0.0),
        "downloaded_bytes": job.get("downloaded_bytes", 0),
        "total_bytes": job.get("total_bytes", 0),
        "file_id": job.get("file_id", ""),
        "save_as": job.get("save_as", ""),
        "size": job.get("size", 0),
        "sha256": job.get("sha256", ""),
        "target_device_ids": job.get("target_device_ids", []),
        "results": job.get("results", {}),
        "queued_count": job.get("queued_count", 0),
        "error": job.get("error", ""),
    }


async def _run_batch_filemanager_command(
    device_ids: list[str],
    action: str,
    payload: dict,
    *,
    timeout_sec: float = 15.0,
    concurrency: int = 20,
    allow_queue_offline: bool = False,
) -> list[tuple[str, bool, dict]]:
    """并发向多台设备发送 filemanager 命令（信号量限流 + 离线快速分流）。"""
    sem = asyncio.Semaphore(max(1, int(concurrency)))

    async def _one(did: str) -> tuple[str, bool, dict]:
        if not device_hub.get_connection(did):
            if allow_queue_offline:
                try:
                    qres = await send_command_nowait_or_enqueue(
                        did,
                        module="filemanager",
                        action=action,
                        data=dict(payload),
                        ttl_sec=14400,
                        log_message=f"filemanager:batch_{action}",
                    )
                    return did, False, (qres if isinstance(qres, dict) else {"ok": False, "error": "排队失败"})
                except Exception as exc:
                    return did, False, {"ok": False, "code": "error", "error": str(exc)}
            return did, False, {"ok": False, "code": "offline", "error": "设备离线"}

        async with sem:
            try:
                res = await send_command_to_device(
                    did, "filemanager", action, dict(payload), timeout=timeout_sec
                )
                return did, True, (res if isinstance(res, dict) else {"ok": False, "code": "timeout", "error": "设备无响应"})
            except Exception as exc:
                return did, True, {"ok": False, "code": "error", "error": f"{type(exc).__name__}: {exc}"}

    return list(await asyncio.gather(*[_one(did) for did in device_ids]))


@router.post("/batch/probe")
async def batch_probe_paths(
    req: BatchProbeRequest,
    current_user: dict = Depends(require_password_changed),
):
    """批量只读探测各目标设备的文件存在性、锁定状态及重命名冲突（执行前 Dry-run 预检）。"""
    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        raise HTTPException(status_code=400, detail="请至少选择一个目标设备")
    await assert_device_scope(current_user, targets, req.group_ids)

    paths = [_validate_portable_or_abs_path(p) for p in (req.paths or []) if str(p or "").strip()]
    if not paths:
        raise HTTPException(status_code=400, detail="paths 不能为空")
    if len(paths) > 100:
        raise HTTPException(status_code=400, detail="单次最多探测 100 个路径")

    payload: dict = {"paths": paths}
    if req.check_new_name and req.check_new_name.strip():
        payload["check_new_name"] = req.check_new_name.strip()

    raw = await _run_batch_filemanager_command(targets, "probe_paths", payload, timeout_sec=10.0)

    devices_out = []
    summary = {
        "total": len(targets),
        "online": 0,
        "offline": 0,
        "ready": 0,
        "missing": 0,
        "locked": 0,
        "conflict": 0,
        "error": 0,
    }
    for did, online, res in raw:
        if not online:
            summary["offline"] += 1
            devices_out.append({
                "device_id": did,
                "online": False,
                "status": "offline",
                "items": [],
                "error": "设备离线",
            })
            continue
        summary["online"] += 1
        if not res.get("ok"):
            err = str(res.get("error") or "探测失败")
            # 兼容尚未升级的老版客户端（Unknown action: probe_paths）
            status = "unsupported" if "Unknown action" in err else "error"
            summary["error"] += 1
            devices_out.append({
                "device_id": did,
                "online": True,
                "status": status,
                "items": [],
                "error": "客户端版本过旧，不支持预检" if status == "unsupported" else err,
            })
            continue

        items = res.get("items") or []
        has_locked = any(it.get("code") in ("locked", "parent_locked") for it in items)
        has_conflict = any(it.get("code") == "conflict" for it in items)
        has_error = any(not it.get("ok", True) for it in items)
        any_exists = any(it.get("exists") for it in items)
        if has_error:
            st = "error"
            summary["error"] += 1
        elif has_locked:
            st = "locked"
            summary["locked"] += 1
        elif has_conflict:
            st = "conflict"
            summary["conflict"] += 1
        elif not any_exists:
            st = "missing"
            summary["missing"] += 1
        else:
            st = "ready"
            summary["ready"] += 1
        devices_out.append({
            "device_id": did,
            "online": True,
            "status": st,
            "items": items,
            "error": "",
        })

    return {"ok": True, "summary": summary, "devices": devices_out}


@router.post("/batch/delete")
async def batch_delete_files(
    req: BatchDeleteRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """多设备同步删除文件/目录（仅对在线设备立即执行，区分成功 / 跳过不存在 / 失败）。"""
    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        raise HTTPException(status_code=400, detail="请至少选择一个目标设备")
    await assert_device_scope(current_user, targets, req.group_ids)

    paths = [_validate_batch_delete_path(p) for p in (req.paths or []) if str(p or "").strip()]
    if not paths:
        raise HTTPException(status_code=400, detail="paths 不能为空")
    if len(paths) > 100:
        raise HTTPException(status_code=400, detail="单次最多同步删除 100 项")

    payload = {
        "paths": paths,
        "skip_missing": bool(req.skip_missing),
        "protect_roots": True,
    }
    raw = await _run_batch_filemanager_command(targets, "delete_files", payload, timeout_sec=20.0)

    results_out = []
    summary = {"total": len(targets), "ok": 0, "skipped": 0, "failed": 0, "offline": 0}
    for did, online, res in raw:
        if not online:
            summary["offline"] += 1
            summary["failed"] += 1
            results_out.append({
                "device_id": did,
                "online": False,
                "status": "offline",
                "code": "offline",
                "success_count": 0,
                "skipped_count": 0,
                "fail_count": len(paths),
                "items": [],
                "error": "设备离线（删除操作不自动排队）",
            })
            continue

        items = res.get("results") or []
        # 兼容旧客户端未返回 skipped_count / code 字段的情况
        ok_cnt = 0
        skip_cnt = 0
        fail_cnt = 0
        first_err = ""
        first_code = "ok"
        if items:
            for it in items:
                code = str(it.get("code") or "")
                err_txt = str(it.get("error") or "")
                if it.get("skipped") or (req.skip_missing and not it.get("ok") and (code == "not_found" or "does not exist" in err_txt.lower())):
                    skip_cnt += 1
                elif it.get("ok"):
                    ok_cnt += 1
                else:
                    fail_cnt += 1
                    if not first_err:
                        first_err = err_txt or "删除失败"
                        first_code = code or "error"
        else:
            if res.get("ok"):
                ok_cnt = int(res.get("success_count", len(paths)) or 0)
            else:
                fail_cnt = len(paths)
                first_err = str(res.get("error") or "删除失败")
                first_code = str(res.get("code") or "error")

        if fail_cnt > 0:
            st = "failed"
            summary["failed"] += 1
        elif ok_cnt > 0:
            st = "ok"
            summary["ok"] += 1
        else:
            st = "skipped"
            summary["skipped"] += 1
            first_code = "not_found"
            first_err = "文件不存在，已跳过"

        results_out.append({
            "device_id": did,
            "online": True,
            "status": st,
            "code": first_code,
            "success_count": ok_cnt,
            "skipped_count": skip_cnt,
            "fail_count": fail_cnt,
            "items": items,
            "error": first_err,
        })

    write_audit(
        action="files.batch_delete",
        result="success" if summary["failed"] == 0 else "partial",
        request=request,
        current_user=current_user,
        detail=(
            f"targets={len(targets)};paths={len(paths)};"
            f"ok={summary['ok']};skipped={summary['skipped']};failed={summary['failed']}"
        ),
    )
    return {"ok": True, "summary": summary, "results": results_out}


@router.post("/batch/rename")
async def batch_rename_files(
    req: BatchRenameRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """多设备同步重命名文件/目录（同时支持单条重命名与多文件规则批量重命名）。"""
    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        raise HTTPException(status_code=400, detail="请至少选择一个目标设备")
    await assert_device_scope(current_user, targets, req.group_ids)

    overwrite = str(req.on_conflict or "skip").strip().lower() == "overwrite"

    def _validate_new_name(name: str) -> str:
        n = str(name or "").strip()
        if not n or "/" in n or "\\" in n or "\x00" in n or n in (".", ".."):
            raise HTTPException(status_code=400, detail=f"新文件名不合法: {name}")
        return n

    if req.items:
        if len(req.items) > 100:
            raise HTTPException(status_code=400, detail="单次最多同时重命名 100 项")
        cleaned_items: list[dict] = []
        target_keys: set[tuple[str, str]] = set()
        for it in req.items:
            op = _validate_batch_delete_path(it.old_path)
            nn = _validate_new_name(it.new_name)
            norm_parent = str(Path(op.replace("\\", "/")).parent).lower()
            key = (norm_parent, nn.lower())
            if key in target_keys:
                raise HTTPException(status_code=400, detail=f"批量改名结果存在重名冲突: {nn}")
            target_keys.add(key)
            cleaned_items.append({"old_path": op, "new_name": nn})

        sem = asyncio.Semaphore(20)

        async def _rename_many_one_device(did: str) -> tuple[str, bool, dict]:
            if not device_hub.get_connection(did):
                return did, False, {"ok": False, "code": "offline", "error": "设备离线"}
            async with sem:
                try:
                    res = await send_command_to_device(
                        did, "filemanager", "batch_rename_files",
                        {"items": cleaned_items, "overwrite": overwrite},
                        timeout=25.0,
                    )
                    if isinstance(res, dict) and not res.get("ok") and "Unknown action" in str(res.get("error") or ""):
                        sub_results = []
                        ok_c = skip_c = fail_c = 0
                        for item in cleaned_items:
                            r1 = await send_command_to_device(
                                did, "filemanager", "rename_file",
                                {"old_path": item["old_path"], "new_name": item["new_name"], "overwrite": overwrite},
                                timeout=15.0,
                            )
                            r1 = r1 if isinstance(r1, dict) else {"ok": False, "error": "无响应"}
                            err1 = str(r1.get("error") or "")
                            code1 = str(r1.get("code") or "")
                            if r1.get("ok"):
                                ok_c += 1
                                sub_results.append({"old_path": item["old_path"], "new_name": item["new_name"], "ok": True, "skipped": False, "code": "ok", "error": ""})
                            elif code1 == "not_found" or "does not exist" in err1.lower():
                                skip_c += 1
                                sub_results.append({"old_path": item["old_path"], "new_name": item["new_name"], "ok": True, "skipped": True, "code": "not_found", "error": err1})
                            else:
                                fail_c += 1
                                sub_results.append({"old_path": item["old_path"], "new_name": item["new_name"], "ok": False, "skipped": False, "code": code1 or "error", "error": err1})
                        res = {
                            "ok": fail_c == 0 and (ok_c > 0 or skip_c > 0),
                            "results": sub_results,
                            "success_count": ok_c,
                            "skipped_count": skip_c,
                            "fail_count": fail_c,
                        }
                    return did, True, (res if isinstance(res, dict) else {"ok": False, "code": "timeout", "error": "设备无响应"})
                except Exception as exc:
                    return did, True, {"ok": False, "code": "error", "error": f"{type(exc).__name__}: {exc}"}

        raw_multi = await asyncio.gather(*[_rename_many_one_device(did) for did in targets])
        results_out = []
        summary = {"total": len(targets), "ok": 0, "skipped": 0, "failed": 0, "offline": 0}
        for did, online, res in raw_multi:
            if not online:
                summary["offline"] += 1
                summary["failed"] += 1
                results_out.append({
                    "device_id": did,
                    "online": False,
                    "status": "offline",
                    "code": "offline",
                    "success_count": 0,
                    "skipped_count": 0,
                    "fail_count": len(cleaned_items),
                    "items": [],
                    "error": "设备离线（重命名不自动排队）",
                })
                continue

            sub_items = res.get("results") or []
            ok_cnt = int(res.get("success_count", 0) or 0)
            skip_cnt = int(res.get("skipped_count", 0) or 0)
            fail_cnt = int(res.get("fail_count", 0) or 0)
            first_err = ""
            first_code = "ok"
            for si in sub_items:
                if not si.get("ok"):
                    first_err = str(si.get("error") or "重命名失败")
                    first_code = str(si.get("code") or "error")
                    break
            if not sub_items and not res.get("ok"):
                fail_cnt = len(cleaned_items)
                first_err = str(res.get("error") or "重命名失败")
                first_code = str(res.get("code") or "error")

            if fail_cnt > 0:
                st = "failed"
                summary["failed"] += 1
            elif ok_cnt > 0:
                st = "ok"
                summary["ok"] += 1
            else:
                st = "skipped"
                summary["skipped"] += 1
                first_code = "not_found"
                first_err = "源文件均不存在，已跳过"

            results_out.append({
                "device_id": did,
                "online": True,
                "status": st,
                "code": first_code,
                "success_count": ok_cnt,
                "skipped_count": skip_cnt,
                "fail_count": fail_cnt,
                "items": sub_items,
                "error": first_err,
            })

        write_audit(
            action="files.batch_rename",
            result="success" if summary["failed"] == 0 else "partial",
            request=request,
            current_user=current_user,
            detail=(
                f"targets={len(targets)};items={len(cleaned_items)};"
                f"ok={summary['ok']};skipped={summary['skipped']};failed={summary['failed']}"
            ),
        )
        return {"ok": True, "summary": summary, "results": results_out}

    old_path = _validate_batch_delete_path(req.old_path)
    new_name = _validate_new_name(req.new_name)
    payload = {
        "old_path": old_path,
        "new_name": new_name,
        "overwrite": overwrite,
    }
    raw = await _run_batch_filemanager_command(targets, "rename_file", payload, timeout_sec=15.0)

    results_out = []
    summary = {"total": len(targets), "ok": 0, "skipped": 0, "failed": 0, "offline": 0}
    for did, online, res in raw:
        if not online:
            summary["offline"] += 1
            summary["failed"] += 1
            results_out.append({
                "device_id": did,
                "online": False,
                "status": "offline",
                "code": "offline",
                "error": "设备离线（重命名不自动排队）",
            })
            continue

        code = str(res.get("code") or "")
        err_txt = str(res.get("error") or "")
        if res.get("ok"):
            summary["ok"] += 1
            results_out.append({
                "device_id": did,
                "online": True,
                "status": "ok",
                "code": "ok",
                "new_path": res.get("new_path", ""),
                "error": "",
            })
        elif code == "not_found" or "does not exist" in err_txt.lower():
            summary["skipped"] += 1
            results_out.append({
                "device_id": did,
                "online": True,
                "status": "skipped",
                "code": "not_found",
                "error": "源文件不存在，已跳过",
            })
        else:
            summary["failed"] += 1
            results_out.append({
                "device_id": did,
                "online": True,
                "status": "failed",
                "code": code or ("conflict" if "already exists" in err_txt.lower() else "error"),
                "error": err_txt or "重命名失败",
            })

    write_audit(
        action="files.batch_rename",
        result="success" if summary["failed"] == 0 else "partial",
        request=request,
        current_user=current_user,
        detail=(
            f"targets={len(targets)};old_path={old_path};new_name={new_name};"
            f"ok={summary['ok']};skipped={summary['skipped']};failed={summary['failed']}"
        ),
    )
    return {"ok": True, "summary": summary, "results": results_out}


@router.post("/batch/mkdir")
async def batch_mkdir_folders(
    req: BatchMkdirRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """多设备同步新建文件夹。"""
    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        raise HTTPException(status_code=400, detail="请至少选择一个目标设备")
    await assert_device_scope(current_user, targets, req.group_ids)

    parent_path = _validate_portable_or_abs_path(req.path)
    folder_name = str(req.name or "").strip()
    if not folder_name or "/" in folder_name or "\\" in folder_name or "\x00" in folder_name or folder_name in (".", ".."):
        raise HTTPException(status_code=400, detail="文件夹名称不合法")

    payload = {
        "path": parent_path,
        "name": folder_name,
        "exist_ok": bool(req.exist_ok),
    }
    raw = await _run_batch_filemanager_command(
        targets,
        "create_folder",
        payload,
        timeout_sec=15.0,
        allow_queue_offline=bool(req.queue_offline),
    )

    results_out = []
    summary = {"total": len(targets), "ok": 0, "skipped": 0, "failed": 0, "offline": 0, "queued": 0}
    for did, online, res in raw:
        if not online:
            if req.queue_offline and res.get("queued"):
                summary["queued"] += 1
                summary["skipped"] += 1
                results_out.append({
                    "device_id": did,
                    "online": False,
                    "status": "skipped",
                    "code": "queued",
                    "error": "设备离线，已排队上线后创建",
                })
            else:
                summary["offline"] += 1
                summary["failed"] += 1
                results_out.append({
                    "device_id": did,
                    "online": False,
                    "status": "offline",
                    "code": "offline",
                    "error": "设备离线",
                })
            continue

        code = str(res.get("code") or "")
        err_txt = str(res.get("error") or "")
        if res.get("skipped") or (req.exist_ok and (code == "already_exists" or "already exists" in err_txt.lower())):
            summary["skipped"] += 1
            results_out.append({
                "device_id": did,
                "online": True,
                "status": "skipped",
                "code": "already_exists",
                "path": res.get("path", ""),
                "error": "文件夹已存在，已跳过",
            })
        elif res.get("ok"):
            summary["ok"] += 1
            results_out.append({
                "device_id": did,
                "online": True,
                "status": "ok",
                "code": "ok",
                "path": res.get("path", ""),
                "error": "",
            })
        else:
            summary["failed"] += 1
            results_out.append({
                "device_id": did,
                "online": True,
                "status": "failed",
                "code": code or "error",
                "error": err_txt or "创建失败",
            })

    write_audit(
        action="files.batch_mkdir",
        result="success" if summary["failed"] == 0 else "partial",
        request=request,
        current_user=current_user,
        detail=(
            f"targets={len(targets)};path={parent_path}/{folder_name};"
            f"ok={summary['ok']};skipped={summary['skipped']};failed={summary['failed']}"
        ),
    )
    return {"ok": True, "summary": summary, "results": results_out}


@router.post("/batch/push")
async def batch_push_file(
    req: BatchPushRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """多设备同步上传推送：将已上传的 outgoing 文件推送到多台设备的指定目录（复用 P2P Relay 管线）。"""
    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        raise HTTPException(status_code=400, detail="请至少选择一个目标设备")
    await assert_device_scope(current_user, targets, req.group_ids)

    try:
        file_id = _validate_file_id(req.file_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    save_dir = _validate_portable_or_abs_path(req.save_dir)
    is_local = _is_local_request(request)
    return await _dispatch_file_to_targets(
        file_id=file_id,
        targets=targets,
        save_as=req.filename or "",
        save_dir=save_dir,
        overwrite=req.overwrite,
        post_action="none",
        origin="local" if is_local else "remote",
        current_user=current_user,
        request=request,
        audit_action="files.batch_push",
        touch_library=True,
    )


# ========== 文件锁定 ==========


@router.post("/lock")
async def lock_remote_files(
    req: LockFilesRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """锁定学生端文件（防止删除）。"""
    username = current_user.get("sub", "")

    if req.level not in ("readonly", "deny_all"):
        raise HTTPException(status_code=400, detail="level 必须是 readonly 或 deny_all")
    if req.level == "deny_all":
        for p in req.paths:
            if _is_fuse_path(p):
                raise HTTPException(
                    status_code=400,
                    detail=f"系统关键路径不允许完全禁止：{p}")

    device_ids = _sanitize_device_ids(req.device_ids)
    if req.group_ids:
        group_device_ids = await run_db(get_command_target_ids_by_group_ids, req.group_ids)
        for did in group_device_ids:
            if did not in device_ids:
                device_ids.append(did)

    if not device_ids:
        raise HTTPException(status_code=400, detail="没有有效的设备")
    if not req.paths:
        raise HTTPException(status_code=400, detail="paths 不能为空")

    await assert_device_scope(current_user, device_ids=device_ids)

    # 存入数据库并推进版本号
    def _save_locks():
        res = batch_create_file_locks(
            device_ids=device_ids, paths=req.paths, reason=req.reason,
            created_by=username, level=req.level)
        crud.bump_file_control_version()
        return res

    db_result = await run_db(_save_locks)

    # 非阻塞后台 fire-and-forget 通知在线设备同步（离线设备上线后自动拉取）
    from ..websocket.policy_sync import schedule_policy_sync
    sync_info = schedule_policy_sync("filemanager", device_ids)
    online_set = set(device_hub.get_online_devices())
    sync_results = [
        {"device_id": did, "ok": did in online_set, "online": did in online_set, "scheduled": True}
        for did in device_ids
    ]

    write_audit(
        action="files.lock",
        result="success",
        request=request,
        current_user=username,
        detail=f"devices={len(device_ids)};paths={len(req.paths)};created={db_result.get('created', 0)};level={req.level}",
    )
    return {
        "ok": True,
        "created": db_result.get("created", 0),
        "skipped": db_result.get("skipped", 0),
        "scheduled": True,
        "online_count": sync_info.get("online_count", 0),
        "sync_results": sync_results,
    }


@router.post("/unlock")
async def unlock_remote_files(
    req: UnlockFilesRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """解除文件锁定。"""
    username = current_user.get("sub", "")

    device_ids = _sanitize_device_ids(req.device_ids)
    if req.group_ids:
        group_device_ids = await run_db(get_command_target_ids_by_group_ids, req.group_ids)
        for did in group_device_ids:
            if did not in device_ids:
                device_ids.append(did)

    if not device_ids:
        raise HTTPException(status_code=400, detail="没有有效的设备")
    if not req.paths:
        raise HTTPException(status_code=400, detail="paths 不能为空")

    await assert_device_scope(current_user, device_ids=device_ids)

    # 从数据库删除并推进版本号
    def _del_locks():
        n = batch_delete_file_locks(device_ids=device_ids, paths=req.paths)
        crud.bump_file_control_version()
        return n

    deleted = await run_db(_del_locks)

    # 非阻塞后台通知在线设备同步
    from ..websocket.policy_sync import schedule_policy_sync
    sync_info = schedule_policy_sync("filemanager", device_ids)
    online_set = set(device_hub.get_online_devices())
    sync_results = [
        {"device_id": did, "ok": did in online_set, "online": did in online_set, "scheduled": True}
        for did in device_ids
    ]

    write_audit(
        action="files.unlock",
        result="success",
        request=request,
        current_user=username,
        detail=f"devices={len(device_ids)};paths={len(req.paths)};deleted={deleted}",
    )
    return {
        "ok": True,
        "deleted": deleted,
        "scheduled": True,
        "online_count": sync_info.get("online_count", 0),
        "sync_results": sync_results,
    }


@router.get("/locks", response_model=FileLockResponse)
async def list_file_locks(
    device_id: str = Query(default=""),
    limit: int = Query(default=500, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(require_password_changed),
):
    """获取文件锁定列表（按教师权限范围过滤）。"""
    if device_id:
        await assert_device_scope(current_user, device_ids=[device_id])
        locks = await run_db(get_device_file_locks, device_id)
    else:
        locks = await run_db(lambda: list_all_file_locks(limit=limit, offset=offset))
    return {"ok": True, "locks": locks}


# ========== 文件拦截规则 / 例外目录 ==========


async def _require_layer_scope(current_user: dict, layer: str, target_id: str) -> None:
    layer_s = str(layer or "global").strip()
    target_s = str(target_id or "").strip()
    if layer_s == "global":
        if not is_admin(current_user):
            raise HTTPException(403, detail="全局层规则仅管理员可管理")
        return
    if layer_s == "group":
        try:
            gid = int(target_s)
        except Exception:
            raise HTTPException(400, detail="invalid group target") from None
        await assert_device_scope(current_user, group_ids=[gid])
        return
    if layer_s == "device":
        if not target_s:
            raise HTTPException(400, detail="invalid device target")
        await assert_device_scope(current_user, device_ids=[target_s])
        return
    raise HTTPException(400, detail="invalid layer")


async def _affected_devices(layer: str, target_id: str) -> list[str]:
    """规则变更后需要推送的在线设备集合（global 层排除大屏）。"""
    online = set(device_hub.get_online_devices())
    if layer == "device":
        return [target_id] if target_id in online else []
    if layer == "group":
        try:
            ids = await run_db(get_command_target_ids_by_group_ids, [int(target_id)])
        except Exception:
            return []
        return [d for d in ids if d in online]
    bigscreens = await run_db(crud.get_bigscreen_device_ids)
    return [d for d in online if d not in bigscreens]


async def _push_intercept_to_devices(device_ids: list[str]) -> None:
    """推进文件管控版本并安排非阻塞后台 fire-and-forget 同步。"""
    try:
        await run_db(crud.bump_file_control_version)
    except Exception:
        logger.debug("bump_file_control_version failed", exc_info=True)
    if not device_ids:
        return
    try:
        from ..websocket.policy_sync import schedule_policy_sync
        schedule_policy_sync("filemanager", device_ids)
    except Exception:
        logger.exception("schedule filemanager policy sync failed")


def _dup_group_device_ids(gid: int) -> set:
    try:
        return set(crud.get_device_ids_by_group_ids([int(gid)]))
    except Exception:
        return set()


def _dup_device_group_id(did: str) -> Optional[str]:
    try:
        d = crud.get_device(str(did))
    except Exception:
        return None
    return str(d.group_id) if d and d.group_id is not None else None


def _check_intercept_dup_sync(*, kind: str, rows: list, layer: str, target_id: str,
                              force: bool, include_note: bool, text_key: str) -> None:
    """同步查重(在 run_db 线程里跑,内部还会查 devices 表)。"""
    enforce_no_duplicate(
        kind=kind, rows=rows, layer=layer, target_id=str(target_id or ""),
        force=force, include_note=include_note,
        text_of=lambda r: str(r.get(text_key) or ""),
        group_device_ids=_dup_group_device_ids,
        device_group_id=_dup_device_group_id)


def _normalize_rule_pattern(rule_type: str, pattern: str) -> str:
    p = str(pattern or "").strip()
    if rule_type == "ext":
        p = p.lstrip(".").lower()
        if not p or "/" in p or "\\" in p or " " in p:
            raise HTTPException(400, detail="扩展名不合法（不含点、分隔符、空格）")
    else:
        if len(p) < 2:
            # 单字关键词命中面过宽（可命中海量文件名），会在客户端刷爆 icacls/句柄
            raise HTTPException(400, detail="关键词至少 2 个字符")
    return p


@router.get("/intercept/rules")
async def list_intercept_rules(
    layer: Optional[str] = Query(None),
    target_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_password_changed),
):
    norm_tid = "" if layer == "global" else target_id
    rules = await run_db(crud.list_intercept_rules, layer, norm_tid)
    return {"ok": True, "rules": rules}


@router.post("/intercept/rules")
async def create_intercept_rule(
    body: InterceptRuleBody,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    if body.rule_type not in ("ext", "keyword"):
        raise HTTPException(400, detail="rule_type 必须是 ext 或 keyword")
    pattern = _normalize_rule_pattern(body.rule_type, body.pattern)
    target_id = "" if body.layer == "global" else str(body.target_id or "").strip()
    await _require_layer_scope(current_user, body.layer, target_id)

    def _dup_check():
        rows = crud.find_intercept_rule_dups(body.rule_type, pattern)
        _check_intercept_dup_sync(
            kind="rule", rows=rows, layer=body.layer, target_id=target_id,
            force=body.force, include_note=is_admin(current_user), text_key="pattern")
    await run_db(_dup_check)
    row = await run_db(lambda: crud.create_intercept_rule(
        rule_type=body.rule_type, pattern=pattern, layer=body.layer,
        target_id=target_id, note=body.note,
        created_by=current_user.get("sub", "")))
    if row is None:
        raise HTTPException(409, detail={
            "code": "duplicate", "message": "同作用域下已有相同规则", "existing": []})
    await _push_intercept_to_devices(await _affected_devices(body.layer, target_id))
    write_audit(action="files.intercept_rule.add", result="success", request=request,
                current_user=current_user.get("sub", ""),
                detail=f"{body.rule_type}:{pattern};layer={body.layer}:{target_id}")
    return {"ok": True, "rule": row}


@router.put("/intercept/rules/{rule_id}")
async def update_intercept_rule(
    rule_id: int,
    body: InterceptRuleUpdateBody,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    row = await run_db(crud.get_intercept_rule, rule_id)
    if row is None:
        raise HTTPException(404, detail="rule not found")
    await _require_layer_scope(current_user, row["layer"], row["target_id"])
    pattern = None
    if body.pattern is not None:
        pattern = _normalize_rule_pattern(row["rule_type"], body.pattern)

        def _dup_check():
            rows = crud.find_intercept_rule_dups(
                row["rule_type"], pattern, exclude_id=rule_id)
            _check_intercept_dup_sync(
                kind="rule", rows=rows, layer=row["layer"], target_id=row["target_id"],
                force=body.force, include_note=is_admin(current_user), text_key="pattern")
        await run_db(_dup_check)
    ok = await run_db(lambda: crud.update_intercept_rule(
        rule_id, pattern=pattern, enabled=body.enabled, note=body.note))
    if ok:
        await _push_intercept_to_devices(
            await _affected_devices(row["layer"], row["target_id"]))
        write_audit(action="files.intercept_rule.update", result="success",
                    request=request, current_user=current_user.get("sub", ""),
                    detail=f"id={rule_id}")
    return {"ok": ok}


@router.delete("/intercept/rules/{rule_id}")
async def delete_intercept_rule(
    rule_id: int,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    row = await run_db(crud.get_intercept_rule, rule_id)
    if row is None:
        raise HTTPException(404, detail="rule not found")
    await _require_layer_scope(current_user, row["layer"], row["target_id"])
    ok = await run_db(crud.delete_intercept_rule, rule_id)
    if ok:
        await _push_intercept_to_devices(
            await _affected_devices(row["layer"], row["target_id"]))
        write_audit(action="files.intercept_rule.delete", result="success",
                    request=request, current_user=current_user.get("sub", ""),
                    detail=f"id={rule_id}")
    return {"ok": ok}


def _normalize_exception_dir(dir_path: str) -> str:
    p = str(dir_path or "").strip()
    if len(p) < 3:
        raise HTTPException(400, detail="目录路径不合法")
    return p


@router.get("/intercept/exceptions")
async def list_intercept_exceptions(
    layer: Optional[str] = Query(None),
    target_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_password_changed),
):
    norm_tid = "" if layer == "global" else target_id
    exceptions = await run_db(crud.list_intercept_exceptions, layer, norm_tid)
    return {"ok": True, "exceptions": exceptions}


@router.post("/intercept/exceptions")
async def create_intercept_exception(
    body: InterceptExceptionBody,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    dir_path = _normalize_exception_dir(body.dir_path)
    target_id = "" if body.layer == "global" else str(body.target_id or "").strip()
    await _require_layer_scope(current_user, body.layer, target_id)

    def _dup_check():
        rows = crud.find_intercept_exception_dups(dir_path)
        _check_intercept_dup_sync(
            kind="exception", rows=rows, layer=body.layer, target_id=target_id,
            force=body.force, include_note=is_admin(current_user), text_key="dir_path")
    await run_db(_dup_check)
    row = await run_db(lambda: crud.create_intercept_exception(
        dir_path=dir_path, layer=body.layer,
        target_id=target_id, note=body.note,
        created_by=current_user.get("sub", "")))
    if row is None:
        raise HTTPException(409, detail={
            "code": "duplicate", "message": "同作用域下已有相同例外目录", "existing": []})
    await _push_intercept_to_devices(await _affected_devices(body.layer, target_id))
    write_audit(action="files.intercept_exception.add", result="success", request=request,
                current_user=current_user.get("sub", ""),
                detail=f"{dir_path};layer={body.layer}:{target_id}")
    return {"ok": True, "exception": row}


@router.put("/intercept/exceptions/{exc_id}")
async def update_intercept_exception(
    exc_id: int,
    body: InterceptExceptionUpdateBody,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    row = await run_db(crud.get_intercept_exception, exc_id)
    if row is None:
        raise HTTPException(404, detail="exception not found")
    await _require_layer_scope(current_user, row["layer"], row["target_id"])
    dir_path = None
    if body.dir_path is not None:
        dir_path = _normalize_exception_dir(body.dir_path)

        def _dup_check():
            rows = crud.find_intercept_exception_dups(dir_path, exclude_id=exc_id)
            _check_intercept_dup_sync(
                kind="exception", rows=rows, layer=row["layer"], target_id=row["target_id"],
                force=body.force, include_note=is_admin(current_user), text_key="dir_path")
        await run_db(_dup_check)
    ok = await run_db(lambda: crud.update_intercept_exception(
        exc_id, dir_path=dir_path, enabled=body.enabled, note=body.note))
    if ok:
        await _push_intercept_to_devices(
            await _affected_devices(row["layer"], row["target_id"]))
        write_audit(action="files.intercept_exception.update", result="success",
                    request=request, current_user=current_user.get("sub", ""),
                    detail=f"id={exc_id}")
    return {"ok": ok}


@router.delete("/intercept/exceptions/{exc_id}")
async def delete_intercept_exception(
    exc_id: int,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    row = await run_db(crud.get_intercept_exception, exc_id)
    if row is None:
        raise HTTPException(404, detail="exception not found")
    await _require_layer_scope(current_user, row["layer"], row["target_id"])
    ok = await run_db(crud.delete_intercept_exception, exc_id)
    if ok:
        await _push_intercept_to_devices(
            await _affected_devices(row["layer"], row["target_id"]))
        write_audit(action="files.intercept_exception.delete", result="success",
                    request=request, current_user=current_user.get("sub", ""),
                    detail=f"id={exc_id}")
    return {"ok": ok}


# ========== 文件管控三层开关 / 生效预览 / 通知同步 ==========


@router.get("/control/enable-overrides")
async def get_file_control_enable_overrides_api(
    current_user: dict = Depends(require_password_changed),
):
    """获取文件管控三层开关状态与覆盖列表。"""
    data = await run_db(crud.get_file_control_enable_overrides)
    return {"ok": True, **data}


@router.post("/control/enable-overrides")
async def set_file_control_enable_override_api(
    body: FileControlEnableOverrideBody,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """设置文件管控某层的启停开关（enabled=None 表示清除该层覆盖、恢复继承）。"""
    layer = str(body.layer or "global").strip()
    target_id = "" if layer == "global" else str(body.target_id or "").strip()
    await _require_layer_scope(current_user, layer, target_id)

    def _save():
        crud.upsert_file_control_enable_override(
            layer=layer,
            target_id=target_id,
            enabled=body.enabled,
            actor=current_user.get("sub", ""),
        )
        crud.bump_file_control_version()

    await run_db(_save)
    affected = await _affected_devices(layer, target_id)
    from ..websocket.policy_sync import schedule_policy_sync
    sync_info = schedule_policy_sync("filemanager", affected if layer != "global" else None)
    write_audit(
        action="files.control_enable.set",
        result="success",
        request=request,
        current_user=current_user.get("sub", ""),
        detail=f"layer={layer}:{target_id};enabled={body.enabled}",
    )
    return {"ok": True, **sync_info}


@router.post("/control/enable-overrides/reset")
async def reset_file_control_enable_overrides_api(
    body: FileControlResetOverridesBody,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """批量清除分组/设备的文件管控单独开关，恢复继承（绝不改动全局默认开关）。"""
    if body.targets:
        for item in body.targets:
            await _require_layer_scope(
                current_user,
                str(item.get("layer") or ""),
                str(item.get("target_id") or ""),
            )
    else:
        if not is_admin(current_user):
            raise HTTPException(403, detail="全量清除覆盖仅管理员可执行")

    def _reset():
        cleared = crud.reset_file_control_enable_overrides(
            scope=body.scope, targets=body.targets,
        )
        crud.bump_file_control_version()
        return cleared

    cleared = await run_db(_reset)
    from ..websocket.policy_sync import schedule_policy_sync
    sync_info = schedule_policy_sync("filemanager")
    write_audit(
        action="files.control_enable.reset",
        result="success",
        request=request,
        current_user=current_user.get("sub", ""),
        detail=f"scope={body.scope};cleared={cleared}",
    )
    return {"ok": True, "cleared": cleared, **sync_info}


@router.get("/control/effective")
async def get_file_control_effective_api(
    device_id: str = Query(...),
    current_user: dict = Depends(require_password_changed),
):
    """预览某设备三层合并后的最终生效文件管控配置（含规则来源与单文件锁定）。"""
    did = str(device_id or "").strip()
    if not did:
        raise HTTPException(400, detail="device_id 不能为空")
    await assert_device_scope(current_user, device_ids=[did])
    cfg = await run_db(crud.get_effective_intercept_preview, did)
    return {"ok": True, "config": cfg}


@router.post("/control/sync")
async def sync_file_control_now_api(
    body: FileControlSyncBody,
    current_user: dict = Depends(require_password_changed),
):
    """非阻塞通知在线设备重新同步文件管控配置（不等待客户端逐台 ACK）。"""
    targets: Optional[List[str]] = None
    dids = _sanitize_device_ids(body.device_ids)
    if body.group_ids:
        gids_devs = await run_db(get_command_target_ids_by_group_ids, body.group_ids)
        for d in gids_devs:
            if d not in dids:
                dids.append(d)
    if dids:
        await assert_device_scope(current_user, device_ids=dids)
        targets = dids
    from ..websocket.policy_sync import dispatch_policy_sync_now
    return await dispatch_policy_sync_now("filemanager", targets)


# ========== 学生提交会话 ==========


@router.post("/submission/start", response_model=SubmissionSessionResponse)
async def start_submission_session(
    req: StartSubmissionSessionRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """发起文件提交会话，向学生弹窗。"""
    from datetime import datetime, timedelta, timezone

    username = current_user.get("sub", "")

    device_ids = _sanitize_device_ids(req.device_ids)
    if req.group_ids:
        try:
            group_device_ids = get_command_target_ids_by_group_ids(req.group_ids)
            for did in group_device_ids:
                if did not in device_ids:
                    device_ids.append(did)
        except Exception as e:
            logger.warning("get_command_target_ids_by_group_ids failed: %s", e)

    if not device_ids:
        raise HTTPException(status_code=400, detail="没有有效的设备")

    # 参数边界校验
    max_files = max(1, min(int(req.max_files or 10), 100))
    expires_minutes = max(1, min(int(req.expires_minutes or 30), 1440))
    max_file_bytes = max(0, int(req.max_file_bytes or 0))

    # 生效单文件上限：会话值 >0 用会话值，否则用全局默认
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    global_max = _resolve_cfg_bytes(ft_cfg, "max_submission_file_bytes", 1024 * 1024 * 1024)
    effective_max_bytes = max_file_bytes if max_file_bytes > 0 else global_max

    session_id = uuid.uuid4().hex
    expires_at = (datetime.now(timezone.utc) + timedelta(minutes=expires_minutes)).isoformat()

    try:
        session = create_file_submission_session(
            session_id=session_id,
            title=req.title,
            allowed_extensions=req.allowed_extensions,
            max_files=max_files,
            target_device_ids=device_ids,
            target_group_ids=list(req.group_ids or []),
            expires_at=expires_at,
            created_by=username,
            max_file_bytes=max_file_bytes,
        )
    except Exception as e:
        logger.error("create_file_submission_session failed: %s", e)
        raise HTTPException(status_code=500, detail=f"创建会话失败: {e}")

    # 向设备发送弹窗命令（统计在线送达 / 离线未送达）。
    # 离线设备直接跳过，避免逐台等待超时；在线设备并发下发。
    try:
        online_set = set(device_hub.get_online_devices())
    except Exception:
        online_set = set(device_ids)
    online_targets = [d for d in device_ids if d in online_set]
    failed = len(device_ids) - len(online_targets)

    popup_data = {
        "session_id": session_id,
        "title": req.title,
        "allowed_extensions": req.allowed_extensions,
        "max_files": max_files,
        "expires_at": expires_at,
        "max_file_bytes": effective_max_bytes,
    }

    async def _send_popup(device_id: str) -> bool:
        try:
            res = await send_command_to_device(
                device_id, "filemanager", "open_submission_popup", dict(popup_data), timeout=15.0,
            )
            return bool(res and res.get("ok"))
        except Exception as e:
            logger.warning("send open_submission_popup to %s failed: %s", device_id, e)
            return False

    delivered = 0
    if online_targets:
        results = await asyncio.gather(*(_send_popup(d) for d in online_targets))
        delivered = sum(1 for ok in results if ok)
        failed += len(online_targets) - delivered

    write_audit(
        action="files.submission.start",
        result="success",
        request=request,
        current_user=username,
        detail=f"session={session_id};devices={len(device_ids)};delivered={delivered};failed={failed}",
    )
    return {"ok": True, "session": session, "delivered": delivered, "failed": failed}


@router.post("/submission/close")
async def close_submission_session_endpoint(
    session_id: str = Query(...),
    request: Request = None,
    current_user: dict = Depends(require_password_changed),
):
    """关闭提交会话；同时通知所有目标设备关闭弹窗。"""
    username = current_user.get("sub", "")

    session = get_file_submission_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="会话不存在")

    close_file_submission_session(session_id)
    expire_old_submissions(session_id)

    # 通知所有目标设备关闭客户端弹窗
    try:
        device_ids_raw = session.get("target_device_ids_json", "[]")
        device_ids = json.loads(device_ids_raw) if isinstance(device_ids_raw, str) else []
        if not isinstance(device_ids, list):
            device_ids = []
    except Exception:
        device_ids = []

    for device_id in device_ids:
        try:
            await send_command_to_device(
                device_id,
                "filemanager",
                "close_submission_popup",
                {"session_id": session_id, "reason": "teacher_closed"},
            )
        except Exception as exc:
            logger.debug("send close_submission_popup to %s failed: %s", device_id, exc)

    # 通知管理端列表刷新
    try:
        from ..websocket import device_hub
        await device_hub._notify_subscribers({
            "type": "submission_session_closed",
            "session_id": session_id,
        })
    except Exception as exc:
        logger.debug("notify submission_session_closed failed: %s", exc)

    write_audit(
        action="files.submission.close",
        result="success",
        request=request,
        current_user=username,
        detail=f"session={session_id};devices={len(device_ids)}",
    )
    return {"ok": True}


@router.post("/submission/delete")
async def delete_submissions_endpoint(
    payload: dict,
    request: Request = None,
    current_user: dict = Depends(require_password_changed),
):
    """批量删除提交（软删除：设 deleted_at，并尝试清理磁盘上的文件）。"""
    from ..db.crud import delete_file_submissions, get_submission_server_paths, get_file_submission

    _base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()
    username = current_user.get("sub", "")
    raw_ids = payload.get("submission_ids") or payload.get("ids") or []
    try:
        ids = [int(x) for x in raw_ids if x]
    except Exception:
        raise HTTPException(status_code=400, detail="submission_ids 格式不合法")
    if not ids:
        raise HTTPException(status_code=400, detail="没有要删除的提交")

    # 先收集磁盘文件路径（软删后也要清理）
    files_to_remove: List[Path] = []
    for sid in ids:
        try:
            for entry in get_submission_server_paths(sid):
                p = (entry.get("path") or "").strip() if isinstance(entry, dict) else str(entry or "")
                if p:
                    files_to_remove.append(Path(p))
            # meta 文件同目录中的 {filename}.meta.json
            sub = get_file_submission(sid)
            if sub:
                for meta_p in files_to_remove:
                    meta = meta_p.with_name(meta_p.name + ".meta.json")
                    if meta.exists() and meta not in files_to_remove:
                        files_to_remove.append(meta)
        except Exception as exc:
            logger.debug("collect submission files failed: sid=%s err=%s", sid, exc)

    affected = delete_file_submissions(ids)

    removed = 0
    for fp in files_to_remove:
        try:
            rel = _rel_under(submissions_dir.parent, fp)
            if rel is not None:
                # 无条件走门面:已驱逐(本地无文件)的对象也必须落墓碑,删除意图不得丢
                await asyncio.to_thread(get_storage().delete_sync, "file_transfer", rel)
                removed += 1
            elif fp.exists() and fp.is_file():
                # 不在 file_transfer 区内（历史/异常绝对路径）→ 退回裸删
                fp.unlink()
                removed += 1
        except Exception as exc:
            logger.warning("remove submission file failed: %s - %s", fp, exc)

    # 通知管理端刷新
    try:
        from ..websocket import device_hub
        await device_hub._notify_subscribers({
            "type": "submissions_deleted",
            "submission_ids": ids,
        })
    except Exception as exc:
        logger.debug("notify submissions_deleted failed: %s", exc)

    write_audit(
        action="files.submission.delete",
        result="success",
        request=request,
        current_user=username,
        detail=f"ids={ids};removed_files={removed}",
    )
    return {"ok": True, "deleted": affected, "files_removed": removed}


@router.get("/submission/search")
async def search_submissions_endpoint(
    keyword: str = Query(default=""),
    status: str = Query(default=""),
    session_id: str = Query(default=""),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(require_password_changed),
):
    """关键词搜索提交记录。"""
    from ..db.crud import search_submissions
    statuses = [s.strip() for s in status.split(",") if s.strip()] if status else []
    submissions = search_submissions(
        keyword=keyword,
        statuses=statuses,
        session_id=session_id,
        limit=limit,
        offset=offset,
    )
    return {"ok": True, "submissions": submissions}


@router.get("/submission/sessions", response_model=SubmissionSessionsListResponse)
async def list_submission_sessions_endpoint(
    active_only: bool = Query(default=True),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: str = Depends(require_password_changed),
):
    """获取提交会话列表。"""
    if active_only:
        sessions = list_active_submission_sessions(limit=limit)
    else:
        sessions = list_all_submission_sessions(limit=limit, offset=offset)
    return {"ok": True, "sessions": sessions}


@router.get("/submission/pending", response_model=PendingSubmissionsResponse)
async def list_pending_submissions_endpoint(
    session_id: str = Query(default=""),
    limit: int = Query(default=100, ge=1, le=500),
    current_user: str = Depends(require_password_changed),
):
    """获取待审批的提交记录。"""
    if session_id:
        submissions = list_pending_submissions(session_id=session_id, limit=limit)
    else:
        submissions = list_pending_submissions(limit=limit)
    return {"ok": True, "submissions": submissions}


@router.get("/submission/all", response_model=PendingSubmissionsResponse)
async def list_all_submissions_endpoint(
    status: str = Query(default=""),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(require_password_changed),
):
    """获取所有提交记录（支持按状态筛选）。"""
    from ..db.crud import list_submissions_by_status
    statuses = [s.strip() for s in status.split(",") if s.strip()] if status else []
    submissions = list_submissions_by_status(statuses=statuses, limit=limit, offset=offset)
    return {"ok": True, "submissions": submissions}


@router.get("/submission/by-session")
async def list_submissions_by_session_endpoint(
    session_id: str = Query(...),
    limit: int = Query(default=500, ge=1, le=1000),
    current_user: str = Depends(require_password_changed),
):
    """获取指定会话的所有提交记录。"""
    submissions = list_submissions_by_session(session_id, limit=limit)
    return {"ok": True, "submissions": submissions}


@router.post("/submission/approve")
async def approve_submission_endpoint(
    req: ApproveSubmissionRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """批准文件提交。"""
    username = current_user.get("sub", "")

    submission = get_file_submission(req.submission_id)
    if not submission:
        raise HTTPException(status_code=404, detail="提交记录不存在")
    if submission.get("status") != "pending":
        raise HTTPException(status_code=400, detail="只能批准待审批的提交")

    # 生成上传 token
    upload_token = uuid.uuid4().hex

    ok = approve_file_submission(
        req.submission_id,
        approved_by=username,
        upload_token=upload_token,
    )

    if ok:
        # 通知设备开始上传
        device_id = submission.get("device_id", "")
        if device_id:
            await send_command_to_device(
                device_id,
                "filemanager",
                "submission_approved",
                {
                    "submission_id": req.submission_id,
                    "upload_token": upload_token,
                    "session_id": submission.get("session_id", ""),
                },
            )

        write_audit(
            action="files.submission.approve",
            result="success",
            request=request,
            current_user=username,
            detail=f"submission={req.submission_id};device={device_id}",
        )
        return {"ok": True, "upload_token": upload_token}
    else:
        raise HTTPException(status_code=500, detail="批准失败")


@router.post("/submission/reject")
async def reject_submission_endpoint(
    req: RejectSubmissionRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """拒绝文件提交。"""
    username = current_user.get("sub", "")

    submission = get_file_submission(req.submission_id)
    if not submission:
        raise HTTPException(status_code=404, detail="提交记录不存在")
    if submission.get("status") != "pending":
        raise HTTPException(status_code=400, detail="只能拒绝待审批的提交")

    ok = reject_file_submission(req.submission_id, rejected_reason=req.reason)

    if ok:
        # 通知设备
        device_id = submission.get("device_id", "")
        if device_id:
            await send_command_to_device(
                device_id,
                "filemanager",
                "submission_rejected",
                {
                    "submission_id": req.submission_id,
                    "reason": req.reason,
                    "session_id": submission.get("session_id", ""),
                },
            )

        write_audit(
            action="files.submission.reject",
            result="success",
            request=request,
            current_user=username,
            detail=f"submission={req.submission_id};reason={req.reason[:50]}",
        )
        return {"ok": True}
    else:
        raise HTTPException(status_code=500, detail="拒绝失败")


# ========== 学生提交文件上传 ==========


async def _submission_upload_impl(
    upload_token: str = Query(...),
    file: UploadFile = File(...),
):
    """
    学生端上传已批准的提交文件（通过 upload_token 鉴权）。
    """
    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()

    # 验证 token 并获取 submission
    from ..db.crud import get_file_submission_by_token, mark_submission_uploaded, get_file_submission_session
    submission = get_file_submission_by_token(upload_token)
    if not submission:
        raise HTTPException(status_code=403, detail="无效或过期的上传 token")

    if submission.get("status") not in ("approved", "uploaded"):
        raise HTTPException(status_code=400, detail="提交状态不正确")

    session_id = submission.get("session_id", "")
    device_id = submission.get("device_id", "")
    device_name = submission.get("device_name", "") or device_id
    submission_id = submission.get("id")

    # 获取会话信息以生成集合名称
    session = get_file_submission_session(session_id)
    session_title = (session.get("title", "") if session else "") or "手动提交"
    session_created = session.get("created_at", "") if session else ""

    # 生成集合名称: "学生手动提交_标题_日期时间"
    from datetime import datetime
    try:
        if session_created:
            dt = datetime.fromisoformat(session_created.replace("Z", "+00:00"))
            time_str = dt.strftime("%Y%m%d_%H%M")
        else:
            time_str = datetime.now().strftime("%Y%m%d_%H%M")
    except Exception:
        time_str = datetime.now().strftime("%Y%m%d_%H%M")

    collection_name = f"学生手动提交_{session_title}_{time_str}"
    safe_collection = _sanitize_filename(collection_name, fallback="学生手动提交")
    safe_device_id = _sanitize_filename(device_name, fallback=device_id)

    # 创建保存目录: submissions/{collection}/{device}/
    folder = submissions_dir / safe_collection / safe_device_id
    folder.mkdir(parents=True, exist_ok=True)

    original_name = str(getattr(file, "filename", "") or "").strip()
    safe_name = _sanitize_filename(original_name or "file.bin", fallback="file.bin")
    dest_path = folder / safe_name
    if dest_path.exists():
        dest_path = folder / f"{dest_path.stem}__{uuid.uuid4().hex[:8]}{dest_path.suffix}"
        safe_name = dest_path.name

    global_max = _resolve_cfg_bytes(ft_cfg, "max_submission_file_bytes", 1024 * 1024 * 1024)
    try:
        session_max = int(session.get("max_file_bytes", 0) or 0) if session else 0
    except (TypeError, ValueError):
        session_max = 0
    max_bytes = session_max if session_max > 0 else global_max
    try:
        size, sha256 = await _save_upload_file(file, dest_path=dest_path, max_bytes=max_bytes)
    finally:
        try:
            await file.close()
        except Exception:
            pass

    await asyncio.to_thread(
        get_storage().register_existing_sync, "file_transfer", _ft_relpath(dest_path),
        size=size, sha256=sha256)

    # 写入 meta
    uploaded_at = now_iso()
    try:
        await asyncio.to_thread(
            get_storage().save_bytes_sync, "file_transfer",
            _ft_relpath(folder / f"{safe_name}.meta.json"),
            json.dumps(
                {
                    "collection": safe_collection,
                    "session_id": session_id,
                    "device_id": device_id,
                    "submission_id": submission_id,
                    "filename": safe_name,
                    "original_filename": original_name,
                    "size": int(size),
                    "sha256": sha256,
                    "uploaded_at": uploaded_at,
                },
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8"))
    except Exception as exc:
        logger.warning("write submission meta failed: %s", exc)

    # 更新提交状态
    rel_path = str(folder / safe_name).replace("\\", "/")
    abs_path = str(dest_path.resolve()).replace("\\", "/")
    logger.info(
        "saving submission path: submission_id=%s rel_path=%s abs_path=%s dest_path=%s exists=%s size_on_disk=%s",
        submission_id, rel_path, abs_path, dest_path, dest_path.exists(),
        dest_path.stat().st_size if dest_path.exists() else 0
    )
    mark_submission_uploaded(
        submission_id,
        server_path=abs_path,
        original_name=original_name or safe_name,
        size=int(size),
    )

    logger.info(
        "student submission uploaded: submission_id=%s device_id=%s name=%s size=%s",
        submission_id,
        safe_device_id,
        safe_name,
        size,
    )

    # 通知管理端：有新文件入库
    try:
        from ..websocket import device_hub
        await device_hub._notify_subscribers({
            "type": "submission_uploaded",
            "submission_id": submission_id,
            "device_id": submission.get("device_id", ""),
            "filename": safe_name,
        })
    except Exception as exc:
        logger.debug("notify submission_uploaded failed: %s", exc)

    return {
        "ok": True,
        "submission_id": submission_id,
        "filename": safe_name,
        "size": size,
        "sha256": sha256,
        "uploaded_at": uploaded_at,
    }


if _MULTIPART_OK:
    router.post("/submission/upload")(_submission_upload_impl)
else:

    @router.post("/submission/upload")
    async def submission_upload_unavailable():
        raise HTTPException(
            status_code=500,
            detail='Form data requires "python-multipart" to be installed.',
        )


def _resolve_submission_upload_context(upload_token: str):
    """
    验证 submission upload_token 并返回 (submission, folder, ft_cfg, max_bytes)。
    用于分块上传端点的公共逻辑。多文件提交共享一个 token，
    因此第一次上传后 status 会变成 'uploaded'，后续文件仍须放行。
    max_bytes 为生效单文件上限：会话 max_file_bytes>0 用会话值，否则用全局默认。
    """
    from ..db.crud import get_file_submission_by_token, get_file_submission_session

    submission = get_file_submission_by_token(upload_token)
    if not submission:
        raise HTTPException(status_code=403, detail="无效或过期的上传 token")
    if submission.get("status") not in ("approved", "uploaded"):
        raise HTTPException(status_code=400, detail="提交状态不正确")

    session_id = submission.get("session_id", "")
    device_id = submission.get("device_id", "")
    device_name = submission.get("device_name", "") or device_id

    cfg = get_config()
    ft_cfg = getattr(cfg, "file_transfer", None)
    _base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()

    session = get_file_submission_session(session_id)
    session_title = (session.get("title", "") if session else "") or "手动提交"
    session_created = session.get("created_at", "") if session else ""

    # 生效单文件上限
    global_max = _resolve_cfg_bytes(ft_cfg, "max_submission_file_bytes", 1024 * 1024 * 1024)
    try:
        session_max = int(session.get("max_file_bytes", 0) or 0) if session else 0
    except (TypeError, ValueError):
        session_max = 0
    effective_max_bytes = session_max if session_max > 0 else global_max

    from datetime import datetime
    try:
        if session_created:
            dt = datetime.fromisoformat(session_created.replace("Z", "+00:00"))
            time_str = dt.strftime("%Y%m%d_%H%M")
        else:
            time_str = datetime.now().strftime("%Y%m%d_%H%M")
    except Exception:
        time_str = datetime.now().strftime("%Y%m%d_%H%M")

    collection_name = f"学生手动提交_{session_title}_{time_str}"
    safe_collection = _sanitize_filename(collection_name, fallback="学生手动提交")
    safe_device_id = _sanitize_filename(device_name, fallback=device_id)

    folder = submissions_dir / safe_collection / safe_device_id
    folder.mkdir(parents=True, exist_ok=True)

    return submission, folder, ft_cfg, effective_max_bytes


@router.get("/submission/submit-status")
async def submission_submit_status(
    upload_token: str = Query(...),
    upload_id: str = Query(...),
    filename: str = Query("file.bin"),
):
    """
    学生手动提交 - 分片上传：查询当前已上传偏移（断点续传）。
    """
    submission, folder, ft_cfg, max_bytes = _resolve_submission_upload_context(upload_token)

    try:
        safe_upload_id = _validate_upload_id(upload_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    final_name, part_name = _build_chunked_names(filename, safe_upload_id)
    part_path = folder / part_name
    offset = 0
    try:
        if part_path.exists():
            offset = int(part_path.stat().st_size)
    except Exception:
        offset = 0

    return {
        "ok": True,
        "upload_id": safe_upload_id,
        "filename": final_name,
        "offset": offset,
        "max_bytes": max_bytes,
    }


@router.post("/submission/submit-chunk")
async def submission_submit_chunk(
    request: Request,
    upload_token: str = Query(...),
    upload_id: str = Query(...),
    offset: int = Query(...),
    filename: str = Query("file.bin"),
):
    """
    学生手动提交 - 分片上传：写入一个 chunk。
    """
    submission, folder, ft_cfg, max_bytes = _resolve_submission_upload_context(upload_token)

    try:
        safe_upload_id = _validate_upload_id(upload_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    try:
        safe_offset = int(offset)
    except Exception:
        raise HTTPException(status_code=400, detail="offset 不合法")
    if safe_offset < 0:
        raise HTTPException(status_code=400, detail="offset 不合法")

    final_name, part_name = _build_chunked_names(filename, safe_upload_id)
    part_path = folder / part_name

    try:
        current = int(part_path.stat().st_size) if part_path.exists() else 0
    except Exception:
        current = 0

    if current != safe_offset:
        return JSONResponse(
            status_code=409,
            content={"ok": False, "error": "offset mismatch", "expected_offset": current, "filename": final_name},
        )

    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="chunk 不能为空")

    if len(body) > 4 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="chunk 过大（>4MB）")

    if max_bytes > 0 and current + len(body) > max_bytes:
        raise HTTPException(status_code=413, detail=f"文件过大（>{max_bytes} bytes）")

    try:
        with open(part_path, "ab") as f:
            f.write(body)
            f.flush()
        next_offset = current + len(body)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"写入 chunk 失败: {exc}")

    return {"ok": True, "upload_id": safe_upload_id, "filename": final_name, "offset": next_offset, "received": len(body)}


@router.post("/submission/submit-complete")
async def submission_submit_complete(
    req: SubmitCompleteRequest,
    upload_token: str = Query(...),
    upload_id: str = Query(...),
    filename: str = Query("file.bin"),
):
    """
    学生手动提交 - 分片上传：完成上传并落盘。
    """
    from ..db.crud import mark_submission_uploaded

    submission, folder, ft_cfg, _max_bytes = _resolve_submission_upload_context(upload_token)
    submission_id = submission.get("id")

    try:
        safe_upload_id = _validate_upload_id(upload_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    final_name, part_name = _build_chunked_names(filename, safe_upload_id)
    part_path = folder / part_name
    dest_path = folder / final_name

    if not part_path.exists():
        raise HTTPException(status_code=400, detail="未找到待完成的上传文件（part）")

    try:
        actual_size = int(part_path.stat().st_size)
    except Exception:
        actual_size = 0

    expected_size = int(req.total_size or 0)
    if expected_size <= 0:
        raise HTTPException(status_code=400, detail="total_size 不合法")
    if actual_size != expected_size:
        return JSONResponse(
            status_code=409,
            content={
                "ok": False,
                "error": "size mismatch",
                "expected_size": expected_size,
                "actual_size": actual_size,
                "filename": final_name,
            },
        )

    # 校验 sha256。整文件哈希是 CPU/IO 重活，卸到线程池避免独占事件循环。
    sha256_expected = str(req.sha256 or "").strip().lower()
    sha256_got = ""
    try:
        _size, sha256_got = await asyncio.to_thread(_hash_local_file_sync, part_path)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"计算 sha256 失败: {exc}")

    if sha256_expected and sha256_got != sha256_expected:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": "sha256 mismatch", "sha256": sha256_got, "filename": final_name},
        )

    try:
        os.replace(str(part_path), str(dest_path))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"保存最终文件失败: {exc}")

    await asyncio.to_thread(
        get_storage().register_existing_sync, "file_transfer", _ft_relpath(dest_path),
        size=actual_size, sha256=sha256_got)

    uploaded_at = now_iso()
    try:
        await asyncio.to_thread(
            get_storage().save_bytes_sync, "file_transfer",
            _ft_relpath(folder / f"{final_name}.meta.json"),
            json.dumps(
                {
                    "session_id": submission.get("session_id", ""),
                    "device_id": submission.get("device_id", ""),
                    "submission_id": submission_id,
                    "filename": final_name,
                    "original_filename": filename,
                    "size": int(actual_size),
                    "sha256": sha256_got,
                    "uploaded_at": uploaded_at,
                    "upload_id": safe_upload_id,
                    "source": "chunked",
                },
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8"))
    except Exception as exc:
        logger.warning("write submission meta failed: %s", exc)

    # 更新提交状态
    abs_path = str(dest_path.resolve()).replace("\\", "/")
    mark_submission_uploaded(
        submission_id,
        server_path=abs_path,
        original_name=filename,
        size=int(actual_size),
    )

    # 通知管理端
    try:
        from ..websocket import device_hub
        await device_hub._notify_subscribers({
            "type": "submission_uploaded",
            "submission_id": submission_id,
            "device_id": submission.get("device_id", ""),
            "filename": final_name,
        })
    except Exception as exc:
        logger.debug("notify submission_uploaded failed: %s", exc)

    return {
        "ok": True,
        "submission_id": submission_id,
        "filename": final_name,
        "size": actual_size,
        "sha256": sha256_got,
        "uploaded_at": uploaded_at,
    }


@router.get("/submission/download/{submission_id}")
async def download_submission_file(
    submission_id: int,
    token: str = Query(default=""),
    current_user: dict = Depends(require_password_changed),
):
    """下载学生提交的文件。"""
    _ = current_user  # 已通过 JWT 或 token 验证
    return await _do_download_submission(submission_id)


@router.get("/submission/download-by-token")
async def download_submission_file_by_token(
    submission_id: int = Query(...),
    token: str = Query(...),
):
    """通过临时 token 下载学生提交的文件（用于前端 blob 下载）。"""
    # 验证 token
    from ..db.crud import validate_download_token
    if not validate_download_token(submission_id, token):
        raise HTTPException(status_code=403, detail="无效或过期的下载 token")
    return await _do_download_submission(submission_id)


@router.post("/submission/download-token")
async def generate_submission_download_token(
    submission_id: int = Query(...),
    current_user: dict = Depends(require_password_changed),
):
    """生成临时下载 token。"""
    _ = current_user
    submission = get_file_submission(submission_id)
    if not submission:
        raise HTTPException(status_code=404, detail="提交记录不存在")
    if submission.get("status") != "uploaded":
        raise HTTPException(status_code=400, detail="文件尚未上传")

    from ..db.crud import create_download_token
    token = create_download_token(submission_id)
    return {"ok": True, "token": token, "expires_in": 300}


def _resolve_submission_path(raw_path: str) -> Optional[Path]:
    """把 server_path 解析为 Path；老数据绝对路径失效时尝试相对 submissions_dir 查找。

    mode!=local 时，「路径确实落在当前 submissions 树内、只是本地被驱逐」也放行返回——
    是否真能取到交给调用方经 ensure_local 判定(本地+登记表都没有才是真的 404)。
    local 模式维持原行为：本地没有就是没有，不做任何猜测。
    """
    if not raw_path:
        return None
    file_path = Path(raw_path)
    if file_path.exists():
        return file_path

    try:
        _base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()
    except Exception as exc:
        logger.warning("resolve submission path failed: %s", exc, exc_info=True)
        return None

    remote_capable = False
    try:
        remote_capable = get_storage().mode != "local"
    except Exception:
        pass

    if remote_capable:
        try:
            if submissions_dir.resolve() in file_path.resolve().parents:
                return file_path
        except Exception:
            pass

    try:
        parts = raw_path.replace("\\", "/").split("/")
        for i, part in enumerate(parts):
            if part == "submissions" and i + 1 < len(parts):
                alt_path = submissions_dir / "/".join(parts[i + 1:])
                if alt_path.exists():
                    return alt_path
                if remote_capable:
                    return alt_path
    except Exception as exc:
        logger.warning("resolve submission path failed: %s", exc)
    return None


async def _do_download_submission(submission_id: int):
    """执行下载逻辑。单文件直接返回；多文件打包 zip。"""
    from ..db.crud import get_submission_server_paths

    submission = get_file_submission(submission_id)
    if not submission:
        raise HTTPException(status_code=404, detail="提交记录不存在")

    if submission.get("status") != "uploaded":
        raise HTTPException(status_code=400, detail="文件尚未上传")

    entries = get_submission_server_paths(submission_id)
    if not entries:
        raise HTTPException(status_code=404, detail="文件路径不存在")

    try:
        _base_dir, _outgoing_dir, submissions_dir = _ensure_file_transfer_dirs()
    except Exception:
        submissions_dir = None

    resolved: List[tuple] = []  # [(Path, display_name)]
    saw_unavailable = False
    for entry in entries:
        raw = entry.get("path") if isinstance(entry, dict) else str(entry or "")
        fp = _resolve_submission_path(raw)
        if fp is None:
            continue
        if submissions_dir is not None:
            # 树外的历史绝对路径 → rel 为 None,原样当本地文件用,不经 ensure_local
            rel = _rel_under(submissions_dir.parent, fp)
            if rel:
                try:
                    fp = await get_storage().ensure_local("file_transfer", rel)
                except StorageUnavailable as exc:
                    saw_unavailable = True
                    logger.warning("submission member unavailable (storage): id=%s path=%s err=%s",
                                   submission_id, raw, exc)
                    continue
                except ObjectNotFound as exc:
                    logger.warning("submission member missing: id=%s path=%s err=%s",
                                   submission_id, raw, exc)
                    continue
        display = (entry.get("name") or "").strip() if isinstance(entry, dict) else ""
        resolved.append((fp, display or fp.name))

    if not resolved:
        if saw_unavailable:
            # 远端存储暂不可达 ≠ 数据不存在:给 503 而不是误导性的 404
            raise HTTPException(status_code=503, detail="存储暂不可用,请稍后重试")
        raise HTTPException(status_code=404, detail="所有文件均不存在")

    device_name = submission.get("device_name", "") or submission.get("device_id", "")
    student_name = (submission.get("student_name", "") or "").strip()
    prefix = (student_name or device_name or "submission").strip()

    if len(resolved) == 1:
        file_path, display_name = resolved[0]
        filename = f"{prefix}_{display_name}"
        logger.info("serving single submission file: %s size=%s", file_path, file_path.stat().st_size)
        return FileResponse(
            path=str(file_path),
            filename=filename,
            media_type="application/octet-stream",
        )

    # 多文件 → 打包 zip，写到临时文件后流式返回
    import tempfile, zipfile

    tmp = tempfile.NamedTemporaryFile(prefix="submission_", suffix=".zip", delete=False)
    tmp_path = Path(tmp.name)
    tmp.close()
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            used_names: set = set()
            for file_path, display_name in resolved:
                arcname = display_name
                # 同名去重
                if arcname in used_names:
                    stem, suffix = Path(arcname).stem, Path(arcname).suffix
                    idx = 1
                    while f"{stem}_{idx}{suffix}" in used_names:
                        idx += 1
                    arcname = f"{stem}_{idx}{suffix}"
                used_names.add(arcname)
                zf.write(str(file_path), arcname=arcname)
    except Exception as exc:
        try:
            tmp_path.unlink()
        except Exception:
            pass
        logger.error("zip submission files failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"打包失败: {exc}")

    filename = f"{prefix}_提交文件.zip"
    logger.info("serving bundled submission zip: %s files=%s", tmp_path, len(resolved))
    return FileResponse(
        path=str(tmp_path),
        filename=filename,
        media_type="application/zip",
        background=BackgroundTask(lambda: tmp_path.unlink(missing_ok=True)),
    )


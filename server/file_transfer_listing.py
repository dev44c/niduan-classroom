"""作业回收记录的目录扫描与打包（不依赖 FastAPI，便于单元测试）。"""
from __future__ import annotations

import json
import logging
import shutil
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from .file_transfer_utils import rel_under, sanitize_filename

logger = logging.getLogger(__name__)


def _now_ts() -> float:
    return datetime.now().timestamp()


def _safe_int(value: object, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return int(default)


def _safe_text(value: object, default: str = "") -> str:
    try:
        s = str(value)
    except Exception:
        return default
    return s


def _read_json(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _meta_path_for_submission(file_path: Path) -> Path:
    # 与 server/routers/files.py 的写入逻辑保持一致：<filename>.meta.json
    return file_path.parent / f"{file_path.name}.meta.json"


def _uploaded_at_for_submission(file_path: Path) -> str:
    meta = _read_json(_meta_path_for_submission(file_path))
    ts = meta.get("uploaded_at")
    if isinstance(ts, str) and ts.strip():
        return ts.strip()
    try:
        return datetime.fromtimestamp(file_path.stat().st_mtime).isoformat(timespec="seconds")
    except Exception:
        return ""


def _match_query(text: str, query: str) -> bool:
    if not query:
        return True
    return query.lower() in (text or "").lower()


@dataclass(frozen=True)
class SubmissionItem:
    collection: str
    device_id: str
    filename: str
    size: int
    sha256: str
    uploaded_at: str
    saved_path: str
    evicted: bool = False  # True = 仅登记表可见(本地已被驱逐),需经 ensure_local 拉回才能下载


def registry_submission_names(prefix: str) -> dict[str, dict]:
    """社区版仅支持本地磁盘存储，无远端对象登记表。"""
    return {}


@dataclass(frozen=True)
class SubmissionCollectionItem:
    name: str
    device_count: int
    file_count: int
    total_bytes: int
    last_uploaded_at: str


def list_collections(submissions_dir: Path, *, query: str = "", limit: int = 100) -> list[SubmissionCollectionItem]:
    safe_limit = max(1, min(int(limit or 100), 500))
    items: list[SubmissionCollectionItem] = []
    local_names: set[str] = set()

    if submissions_dir.exists() and submissions_dir.is_dir():
        for collection_dir in submissions_dir.iterdir():
            try:
                if not collection_dir.is_dir():
                    continue
            except Exception:
                continue

            name = collection_dir.name
            local_names.add(name)
            if query and not _match_query(name, query):
                continue

            device_ids = set()
            file_count = 0
            total_bytes = 0
            last_uploaded_at = ""

            try:
                for device_dir in collection_dir.iterdir():
                    if not device_dir.is_dir():
                        continue
                    device_ids.add(device_dir.name)

                    for f in device_dir.iterdir():
                        if not f.is_file():
                            continue
                        # 仅统计 zip，避免把 meta/part 等当作记录
                        if f.suffix.lower() != ".zip":
                            continue
                        file_count += 1
                        try:
                            total_bytes += int(f.stat().st_size)
                        except Exception:
                            pass
                        ts = _uploaded_at_for_submission(f)
                        if ts and (not last_uploaded_at or ts > last_uploaded_at):
                            last_uploaded_at = ts
            except Exception:
                pass

            items.append(
                SubmissionCollectionItem(
                    name=name,
                    device_count=len(device_ids),
                    file_count=file_count,
                    total_bytes=total_bytes,
                    last_uploaded_at=last_uploaded_at,
                )
            )

    # 登记表兜底：补上本地目录已彻底缺失(整棵目录被清理/迁移过)但登记表仍有记录的批次，
    # 否则驱逐/清理后教师界面连收件箱入口都进不去。本地已有的名字以本地统计为准，不重复计入。
    reg = registry_submission_names(submissions_dir.name + "/")
    reg_stats: dict[str, dict] = {}
    for rel, info in reg.items():
        # 与本地扫描口径一致:只统计 .zip(排除 .part 半成品/.meta.json 边车/杂散文件)
        if not rel.endswith(".zip"):
            continue
        parts = rel.split("/")
        if len(parts) < 3:
            continue
        name = parts[0]
        if name in local_names:
            continue
        st = reg_stats.setdefault(
            name, {"device_ids": set(), "file_count": 0, "total_bytes": 0, "last_uploaded_at": ""}
        )
        st["device_ids"].add(parts[1])
        st["file_count"] += 1
        st["total_bytes"] += int(info.get("size") or 0)
        ts = str(info.get("updated_at") or "")
        if ts and (not st["last_uploaded_at"] or ts > st["last_uploaded_at"]):
            st["last_uploaded_at"] = ts

    for name, st in reg_stats.items():
        if query and not _match_query(name, query):
            continue
        items.append(
            SubmissionCollectionItem(
                name=name,
                device_count=len(st["device_ids"]),
                file_count=st["file_count"],
                total_bytes=st["total_bytes"],
                last_uploaded_at=st["last_uploaded_at"],
            )
        )

    items.sort(key=lambda x: (x.last_uploaded_at or "", x.name), reverse=True)
    return items[:safe_limit]


def list_submissions(
    submissions_dir: Path,
    *,
    collection: str,
    query: str = "",
    device_id: str = "",
    limit: int = 200,
) -> list[SubmissionItem]:
    safe_limit = max(1, min(int(limit or 200), 1000))
    col = str(collection or "").strip()
    base = submissions_dir / col

    out: list[SubmissionItem] = []
    seen_keys: set[tuple[str, str]] = set()
    device_filter = str(device_id or "").strip()

    if base.exists() and base.is_dir():
        for device_dir in base.iterdir():
            try:
                if not device_dir.is_dir():
                    continue
            except Exception:
                continue

            did = device_dir.name
            if device_filter and did != device_filter:
                continue

            for f in device_dir.iterdir():
                if not f.is_file():
                    continue
                if f.suffix.lower() != ".zip":
                    continue
                seen_keys.add((did, f.name))
                if query and not (_match_query(did, query) or _match_query(f.name, query)):
                    continue

                meta = _read_json(_meta_path_for_submission(f))
                try:
                    size = int(f.stat().st_size)
                except Exception:
                    size = _safe_int(meta.get("size"), 0)
                sha256 = _safe_text(meta.get("sha256", ""), "")
                uploaded_at = _uploaded_at_for_submission(f)
                saved_path = str(Path(submissions_dir.name) / col / did / f.name).replace("\\", "/")

                out.append(
                    SubmissionItem(
                        collection=col,
                        device_id=did,
                        filename=f.name,
                        size=size,
                        sha256=sha256,
                        uploaded_at=uploaded_at,
                        saved_path=saved_path,
                    )
                )

    # 登记表联合：本地已被驱逐(body 缺失)但登记表仍有记录的提交也要出现，标 evicted=True，
    # 下载时经 files.py 的 ensure_local 拉回。sidecar meta.json 是 pinned 的、总在本地，
    # 仍可用于补全 sha256/uploaded_at。本地已有的条目(seen_keys)以本地为准，不重复。
    prefix = f"{submissions_dir.name}/{col}/"
    reg = registry_submission_names(prefix)
    for rel, info in reg.items():
        if rel.endswith(".part") or rel.endswith(".meta.json"):
            continue
        parts = rel.split("/", 1)
        if len(parts) != 2:
            continue
        did, fname = parts
        if not fname.lower().endswith(".zip"):
            continue
        if device_filter and did != device_filter:
            continue
        if (did, fname) in seen_keys:
            continue
        if query and not (_match_query(did, query) or _match_query(fname, query)):
            continue

        meta = _read_json(_meta_path_for_submission(base / did / fname))
        sha256 = _safe_text(meta.get("sha256", ""), "")
        uploaded_at = ""
        ts = meta.get("uploaded_at")
        if isinstance(ts, str) and ts.strip():
            uploaded_at = ts.strip()
        if not uploaded_at:
            uploaded_at = str(info.get("updated_at") or "")
        saved_path = str(Path(submissions_dir.name) / col / did / fname).replace("\\", "/")

        out.append(
            SubmissionItem(
                collection=col,
                device_id=did,
                filename=fname,
                size=_safe_int(info.get("size"), 0),
                sha256=sha256,
                uploaded_at=uploaded_at,
                saved_path=saved_path,
                evicted=True,
            )
        )

    out.sort(key=lambda x: (x.uploaded_at or "", x.device_id, x.filename), reverse=True)
    return out[:safe_limit]


def get_submission_file_path(
    submissions_dir: Path,
    *,
    collection: str,
    device_id: str,
    filename: str,
) -> Optional[Path]:
    """解析回收文件路径(带安全包含校验)。

    mode!=local 时本地缺失可能只是被驱逐到远端——不在此处判定"不存在"，交给调用方
    经 storage 门面 ensure_local 判定(真正不存在会在那里抛 ObjectNotFound)。
    local 模式维持原行为：本地没有就是没有。
    """
    col = str(collection or "").strip()
    did = sanitize_filename(device_id, fallback="device")
    fname = sanitize_filename(filename, fallback="homework.zip")

    path = (submissions_dir / col / did / fname).resolve()
    try:
        if path.exists():
            if not path.is_file():
                return None  # 目录/特殊文件:任何模式都不是合法回收文件
        else:
            from .storage.service import get_storage
            if get_storage().mode == "local":
                return None  # 本地没有就是没有;mode!=local 交给调用方 ensure_local 判定
    except Exception:
        return None

    try:
        if submissions_dir.resolve() not in path.parents:
            return None
    except Exception:
        return None

    return path


def bundle_submissions(
    submissions_dir: Path,
    *,
    collection: str,
    items: Iterable[tuple[str, str]],
    dest_zip_path: Path,
    max_files: int,
    max_total_bytes: int,
) -> tuple[int, int]:
    """
    将指定 items 打包为 zip。
    返回 (file_count, total_bytes)。
    """
    # <= 0 表示不限制（文件数 / 总字节）
    safe_max_files = int(max_files)
    safe_max_bytes = int(max_total_bytes)
    unlimited_files = safe_max_files <= 0
    unlimited_bytes = safe_max_bytes <= 0

    selected: list[tuple[str, str, Path]] = []
    total = 0

    for device_id, filename in items:
        if not unlimited_files and len(selected) >= safe_max_files:
            break
        p = get_submission_file_path(
            submissions_dir, collection=collection, device_id=device_id, filename=filename
        )
        if p is None:
            continue
        try:
            sz = int(p.stat().st_size)
        except Exception:
            sz = 0
        if sz <= 0:
            continue
        if not unlimited_bytes and total + sz > safe_max_bytes:
            break
        total += sz
        selected.append((sanitize_filename(device_id, fallback="device"), p.name, p))

    dest_zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for did, fname, p in selected:
            arcname = f"{did}/{fname}"
            zf.write(p, arcname=arcname)

    return len(selected), total


def _facade_delete(submissions_dir: Path, p: Path) -> None:
    """经存储门面删除单个对象(mode!=local 时同时打墓碑)；任何异常退回裸删。"""
    rel = rel_under(submissions_dir.parent, p)
    if rel is None:
        p.unlink(missing_ok=True)   # 树外路径:仅本地兜底
        return
    try:
        from .storage.service import get_storage
        get_storage().delete_sync("file_transfer", rel)
    except Exception:
        p.unlink(missing_ok=True)   # 兜底:任何 facade 异常退回裸删,删除意图不落空


def _facade_delete_prefix(submissions_dir: Path, p: Path) -> None:
    """经存储门面删除整个前缀(本地目录 + mode!=local 时批量打墓碑)；异常交给调用方紧随其后的本地清理兜底。"""
    rel = rel_under(submissions_dir.parent, p)
    if rel is None:
        return
    try:
        from .storage.service import get_storage
        get_storage().delete_prefix_sync("file_transfer", rel + "/")
    except Exception:
        pass


def delete_submission(
    submissions_dir: Path,
    *,
    collection: str,
    device_id: str,
    filename: str,
) -> bool:
    """删除单个回收文件及其 meta.json。成功返回 True。"""
    path = get_submission_file_path(
        submissions_dir, collection=collection, device_id=device_id, filename=filename
    )
    if path is None:
        return False
    try:
        _facade_delete(submissions_dir, path)
        meta = _meta_path_for_submission(path)
        if meta.exists():
            _facade_delete(submissions_dir, meta)
        # 如果设备子目录已空则清理
        device_dir = path.parent
        if device_dir.exists() and not any(device_dir.iterdir()):
            device_dir.rmdir()
        return True
    except Exception as exc:
        logger.warning("delete_submission failed: %s", exc)
        return False


def delete_collection(submissions_dir: Path, *, collection: str) -> bool:
    """删除整个回收批次目录。成功返回 True。"""
    col = str(collection or "").strip()
    if not col:
        return False
    col_dir = (submissions_dir / col).resolve()
    # 安全检查：必须在 submissions_dir 下
    try:
        if submissions_dir.resolve() not in col_dir.parents and col_dir != submissions_dir.resolve():
            return False
    except Exception:
        return False
    if not col_dir.exists() or not col_dir.is_dir():
        return False
    try:
        _facade_delete_prefix(submissions_dir, col_dir)
        if col_dir.exists():
            shutil.rmtree(col_dir)
        return True
    except Exception as exc:
        logger.warning("delete_collection failed: %s", exc)
        return False


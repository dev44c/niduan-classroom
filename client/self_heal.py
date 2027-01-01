"""客户端启动自愈：核对 installed_manifest 中的文件是否齐全，缺失则从纯净母本恢复。

设计见 docs/private-python-runtime-design.md（§7 自愈）。

为什么需要
----------
自带私有 Python 运行时后，解释器与依赖都在安装目录的 runtime/ 下。安装目录已被
install_acl.bat 锁成 Users 只读（非管理员学生删不掉），这是第一道防线。本模块是
第二道：万一文件被删/损坏（管理员误操作、杀软隔离、磁盘坏块），启动前自动补回。

两条不同作用域的清单（务必区分）
--------------------------------
- 签名完整性清单 manifest.bin：防篡改，只覆盖自有 .py/.pyd（不含第三方 runtime）。
- 安装清单 installed_manifest.json：本模块使用，**全量**覆盖 runtime + 业务文件，
  用于"缺啥补啥"的恢复。

纯净母本
--------
``<install>/.pristine/pristine.zip`` —— 由 refresh_pristine_if_needed() 在主进程
启动时（版本变化或缺失时）从当前 installed_manifest 列出的文件压缩生成。压缩后约
50MB，落在安装目录内（Users 只读，学生删不掉）。watchdog 在每次拉起主进程前调
verify_and_repair()，发现缺失即从该 zip 提取对应条目补回。

本模块只用标准库（os/json/zipfile/hashlib/threading），**不**引入 client.config /
PyYAML / cp314 专用 .pyd —— 因为存量机迁移期 watchdog 可能仍跑在系统 Python 下，
那里这些依赖未必齐全。
"""
from __future__ import annotations

import json
import logging
import os
import zipfile
from pathlib import Path
from typing import Optional

logger = logging.getLogger("client.self_heal")

_PRISTINE_DIRNAME = ".pristine"
_PRISTINE_ZIP = "pristine.zip"
_PRISTINE_MARKER = ".version"

# 自愈时跳过的"非程序文件"前缀：这些是运行期产物，不该恢复，也不该进母本。
_SKIP_RELS = ("installed_manifest.json",)


def _programdata_legacy_manifest() -> Path:
    return Path(os.getenv("PROGRAMDATA", "C:/ProgramData")) / "NetGuard" / "installed_manifest.json"


def _load_manifest(base_dir: Path) -> Optional[dict]:
    """读取 installed_manifest.json（优先安装目录，回退 ProgramData）。纯 json，无副作用。"""
    for path in (base_dir / "installed_manifest.json", _programdata_legacy_manifest()):
        try:
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8") or "{}")
                if isinstance(data, dict) and isinstance(data.get("files"), dict):
                    return data
        except Exception as exc:
            logger.warning("读取清单失败 %s: %s", path, exc)
    return None


def _manifest_rels(manifest: dict) -> list[str]:
    rels = []
    for rel in manifest.get("files", {}).keys():
        rel_posix = str(rel).replace("\\", "/")
        if rel_posix in _SKIP_RELS:
            continue
        rels.append(rel_posix)
    return rels


def _pristine_dir(base_dir: Path) -> Path:
    return base_dir / _PRISTINE_DIRNAME


def _pristine_zip_path(base_dir: Path) -> Path:
    return _pristine_dir(base_dir) / _PRISTINE_ZIP


# ---------------------------------------------------------------------------
# 母本生成（主进程启动时调用）
# ---------------------------------------------------------------------------

def refresh_pristine_if_needed(base_dir: Path | str) -> dict:
    """若母本缺失或版本与当前安装清单不一致，则重建 pristine.zip。

    幂等且廉价：先比对版本标记，命中直接返回。重建会读取并压缩清单列出的全部
    文件（约 150MB → ~50MB），耗时数秒，建议放后台线程调用。
    """
    base_dir = Path(base_dir).resolve()
    result = {"rebuilt": False, "reason": "", "files": 0, "missing_sources": 0}
    try:
        manifest = _load_manifest(base_dir)
        if not manifest:
            result["reason"] = "no manifest yet"
            return result
        version = str(manifest.get("version", "0.0.0") or "0.0.0")

        pdir = _pristine_dir(base_dir)
        zpath = _pristine_zip_path(base_dir)
        marker = pdir / _PRISTINE_MARKER

        if zpath.exists() and marker.exists():
            try:
                if marker.read_text(encoding="utf-8").strip() == version:
                    result["reason"] = "up-to-date"
                    return result
            except Exception:
                pass

        rels = _manifest_rels(manifest)
        pdir.mkdir(parents=True, exist_ok=True)
        tmp = zpath.with_suffix(".zip.tmp")
        missing_sources = 0
        written = 0
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for rel in rels:
                src = base_dir / rel
                if not src.is_file():
                    missing_sources += 1
                    continue
                try:
                    zf.write(src, arcname=rel)
                    written += 1
                except Exception as exc:
                    logger.warning("写入母本失败 %s: %s", rel, exc)
                    missing_sources += 1
        os.replace(str(tmp), str(zpath))
        marker.write_text(version, encoding="utf-8")

        result.update(rebuilt=True, files=written, missing_sources=missing_sources,
                      reason=f"rebuilt for version {version}")
        logger.info("纯净母本已重建: version=%s files=%d missing_src=%d → %s",
                    version, written, missing_sources, zpath)
    except Exception:
        logger.exception("重建纯净母本失败（不影响启动）")
    return result


def refresh_pristine_async(base_dir: Path | str) -> None:
    """后台线程重建母本，不阻塞主进程启动。"""
    import threading
    try:
        threading.Thread(
            target=refresh_pristine_if_needed, args=(base_dir,),
            name="self-heal-pristine", daemon=True,
        ).start()
    except Exception:
        logger.exception("启动母本重建线程失败")


# ---------------------------------------------------------------------------
# 校验 + 恢复（watchdog 拉起主进程前调用）
# ---------------------------------------------------------------------------

def verify_and_repair(base_dir: Path | str) -> dict:
    """核对清单中文件是否存在；缺失的从母本恢复。只做存在性检查，保持轻量。

    返回 {checked, missing, restored, unrecoverable, ...}。任何异常都被吞掉并
    返回部分结果——自愈绝不能阻断 watchdog 拉起主进程。
    """
    base_dir = Path(base_dir).resolve()
    summary = {"checked": 0, "missing": 0, "restored": 0, "unrecoverable": [], "ok": True}
    try:
        manifest = _load_manifest(base_dir)
        if not manifest:
            return summary
        rels = _manifest_rels(manifest)
        summary["checked"] = len(rels)

        missing = [rel for rel in rels if not (base_dir / rel).exists()]
        summary["missing"] = len(missing)
        if not missing:
            return summary

        logger.warning("自愈：检测到 %d 个文件缺失，尝试从母本恢复", len(missing))
        restored, unrecoverable = _repair_from_pristine(base_dir, missing)
        summary["restored"] = len(restored)
        summary["unrecoverable"] = unrecoverable
        summary["ok"] = not unrecoverable
        if unrecoverable:
            logger.error("自愈：%d 个文件无法恢复（母本缺失或母本内无此条目）: %s",
                         len(unrecoverable), unrecoverable[:10])
        else:
            logger.info("自愈：已恢复全部 %d 个缺失文件", len(restored))
    except Exception:
        logger.exception("自愈校验/恢复异常（不阻断启动）")
    return summary


def _repair_from_pristine(base_dir: Path, missing: list[str]) -> tuple[list[str], list[str]]:
    """从 pristine.zip 提取缺失条目。返回 (restored, unrecoverable)。"""
    zpath = _pristine_zip_path(base_dir)
    if not zpath.exists():
        return [], list(missing)

    restored: list[str] = []
    unrecoverable: list[str] = []
    try:
        with zipfile.ZipFile(zpath, "r") as zf:
            names = set(zf.namelist())
            for rel in missing:
                if rel not in names:
                    unrecoverable.append(rel)
                    continue
                dst = (base_dir / rel).resolve()
                # 防越界：恢复目标必须在 base_dir 内
                if base_dir != dst and base_dir not in dst.parents:
                    unrecoverable.append(rel)
                    continue
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(rel, "r") as src, open(dst, "wb") as out:
                        out.write(src.read())
                    restored.append(rel)
                except Exception as exc:
                    logger.warning("自愈恢复失败 %s: %s", rel, exc)
                    unrecoverable.append(rel)
    except Exception:
        logger.exception("打开母本失败")
        return restored, [m for m in missing if m not in restored]
    return restored, unrecoverable

from __future__ import annotations
from collections.abc import Iterable
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

PRODUCT = 'ClassroomControlServer'
_LINK_TAGS = {
    getattr(stat, 'IO_REPARSE_TAG_SYMLINK', 0xA000000C),
    getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', 0xA0000003),
}


class AlreadyRunningError(RuntimeError):
    """A second launcher must not change the live instance's status."""


def metadata(root: Path) -> dict:
    path = root / 'server-release.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


def resolve_python(root: Path, require_runtime: bool = False) -> Path:
    private = root / 'runtime/python.exe'
    if private.is_file():
        return private
    if require_runtime or metadata(root).get('runtime_required'):
        raise FileNotFoundError('缺少 runtime\\python.exe，请使用完整安装包修复。')
    candidate = shutil.which('python')
    if not candidate:
        raise FileNotFoundError('此 ZIP 不含运行时，请安装 Python 和 requirements.txt，或使用 EXE/--zipfull。')
    result = subprocess.run([candidate, '-c', 'import sys; print(sys.executable)'],
                            capture_output=True, text=True, check=True, timeout=30)
    resolved = Path(result.stdout.strip().splitlines()[-1])
    if not resolved.is_file():
        raise FileNotFoundError(f'Python 不可用：{resolved}')
    return resolved


def config(root: Path) -> dict:
    import yaml
    path = root / 'server_config.yaml'
    value = yaml.safe_load(path.read_text(encoding='utf-8')) if path.exists() else {}
    if value is not None and not isinstance(value, dict):
        raise ValueError('server_config.yaml 必须是配置对象')
    return value or {}


def data_dir(root: Path) -> Path:
    value = str(config(root).get('data_dir') or '').strip()
    path = Path(value) if value else root / 'data'
    return (path if path.is_absolute() else root / path).resolve()


def control_dir(root: Path) -> Path:
    return root / '.server-control'


def is_reparse_link(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or getattr(st, 'st_reparse_tag', 0) in _LINK_TAGS


def assert_no_reparse_tree(root: Path, subtree: Path) -> None:
    if is_reparse_link(root) or is_reparse_link(subtree):
        raise ValueError(f'不支持目录联接：{subtree}')
    if not subtree.exists():
        return
    for current, dirnames, filenames in os.walk(subtree, followlinks=False):
        base = Path(current)
        for name in (*dirnames, *filenames):
            candidate = base / name
            if is_reparse_link(candidate):
                raise ValueError(f'不支持目录联接：{candidate}')


def _validate_rel_parts(relative: str) -> tuple[str, ...]:
    if not relative or ':' in relative:
        raise ValueError(f'非法发布路径：{relative}')
    rel = Path(relative)
    if rel.is_absolute() or rel.drive or not rel.parts or any(p in ('..', '.') for p in rel.parts):
        raise ValueError(f'非法发布路径：{relative}')
    return rel.parts


def safe_child(root: Path, relative: str) -> Path:
    parts = _validate_rel_parts(relative)
    resolved_root = root.resolve()
    if is_reparse_link(root):
        raise ValueError(f'不支持目录联接：{root}')
    current = resolved_root
    for segment in parts[:-1]:
        current = current / segment
        try:
            st = os.lstat(current)
        except OSError:
            return resolved_root.joinpath(*parts)
        if stat.S_ISLNK(st.st_mode) or getattr(st, 'st_reparse_tag', 0) in _LINK_TAGS:
            raise ValueError(f'不支持目录联接：{current}')
    leaf = current / parts[-1]
    if is_reparse_link(leaf):
        raise ValueError(f'不支持目录联接：{leaf}')
    return leaf


def safe_children(root: Path, relatives: Iterable[str]) -> dict[str, Path]:
    """Batch version of safe_child that checks shared ancestor directories once."""
    resolved_root = root.resolve()
    if is_reparse_link(root):
        raise ValueError(f'不支持目录联接：{root}')
    checked_existing_dirs: set[Path] = set()
    missing_dirs: set[Path] = set()
    resolved_map: dict[str, Path] = {}
    for relative in relatives:
        parts = _validate_rel_parts(relative)
        current = resolved_root
        parent_missing = False
        for segment in parts[:-1]:
            current = current / segment
            if parent_missing or current in missing_dirs:
                parent_missing = True
                continue
            if current in checked_existing_dirs:
                continue
            try:
                st = os.lstat(current)
            except OSError:
                missing_dirs.add(current)
                parent_missing = True
                continue
            if stat.S_ISLNK(st.st_mode) or getattr(st, 'st_reparse_tag', 0) in _LINK_TAGS:
                raise ValueError(f'不支持目录联接：{current}')
            checked_existing_dirs.add(current)
        leaf = current / parts[-1] if not parent_missing else resolved_root.joinpath(*parts)
        if not parent_missing and is_reparse_link(leaf):
            raise ValueError(f'不支持目录联接：{leaf}')
        resolved_map[relative] = leaf
    return resolved_map


def hidden_run(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(args, creationflags=0x08000000 if os.name == 'nt' else 0,
                          capture_output=True, text=True, errors='replace', timeout=60, **kwargs)

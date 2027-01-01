"""File transaction; callers MUST stop all server writers before preparing/restoring."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
import hashlib
import json
import os
import re
import shutil
import sqlite3
from pathlib import Path
from .paths import PRODUCT, assert_no_reparse_tree, data_dir, is_reparse_link, metadata, safe_child, safe_children

PROTECTED = {'server_config.yaml'}
_PRODUCT_PYCACHE_DIRS = ('server', 'tools', 'runtime')
_IO_WORKERS = min(16, max(4, (os.cpu_count() or 4) * 2))


def sha256(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _parallel_copy_pairs(pairs: list[tuple[Path, Path]]) -> None:
    if not pairs:
        return
    parents = sorted({dst.parent for _, dst in pairs}, key=lambda p: len(p.parts))
    for folder in parents:
        folder.mkdir(parents=True, exist_ok=True)
    if len(pairs) < 32:
        for src, dst in pairs:
            shutil.copyfile(src, dst)
        return
    def _copy_one(item: tuple[Path, Path]) -> None:
        shutil.copyfile(item[0], item[1])
    with ThreadPoolExecutor(max_workers=_IO_WORKERS) as pool:
        for _ in pool.map(_copy_one, pairs):
            pass


def _parallel_copy_tree(source: Path, destination: Path) -> None:
    pairs: list[tuple[Path, Path]] = []
    empty_dirs: list[Path] = []
    for current, dirnames, filenames in os.walk(source, followlinks=False):
        cur_path = Path(current)
        rel_dir = cur_path.relative_to(source)
        target_dir = destination / rel_dir if rel_dir != Path('.') else destination
        if not dirnames and not filenames:
            empty_dirs.append(target_dir)
        for name in filenames:
            pairs.append((cur_path / name, target_dir / name))
    for folder in empty_dirs:
        folder.mkdir(parents=True, exist_ok=True)
    _parallel_copy_pairs(pairs)


def verify_payload(payload: Path) -> dict:
    release = metadata(payload)
    files_map = release.get('files')
    if release.get('product') != PRODUCT or not isinstance(files_map, dict) or not files_map:
        raise ValueError('无效的服务端发布包')
    for rel in files_map:
        if rel in PROTECTED or Path(rel).parts[:1] in (('data',), ('.server-control',)):
            raise ValueError(f'发布包不得包含业务数据：{rel}')
    resolved = safe_children(payload, files_map)
    items = [(rel, resolved[rel], expected) for rel, expected in files_map.items()]

    def _verify_one(entry: tuple[str, Path, str]) -> str | None:
        rel, file, expected = entry
        if not file.is_file() or sha256(file) != expected:
            return rel
        return None

    if len(items) < 32:
        for item in items:
            bad = _verify_one(item)
            if bad is not None:
                raise ValueError(f'发布文件校验失败：{bad}')
    else:
        with ThreadPoolExecutor(max_workers=_IO_WORKERS) as pool:
            for bad in pool.map(_verify_one, items):
                if bad is not None:
                    raise ValueError(f'发布文件校验失败：{bad}')
    return release


def validate_root(root: Path) -> None:
    if is_reparse_link(root) or root.resolve() == Path(root.anchor):
        raise ValueError('不支持此安装目录')
    if root.exists() and any(root.iterdir()) and not (root / 'server/app.py').is_file():
        retained = root / '.server-control/retained-installation.json'
        if retained.is_file():
            identity = json.loads(retained.read_text(encoding='utf-8'))
            if identity.get('product') == PRODUCT and Path(identity.get('root', '')).resolve() == root.resolve():
                return
        # Inno creates its own uninstaller before invoking this helper.
        others = [p for p in root.iterdir() if not p.name.startswith('unins') and p.name != '.server-control']
        if others:
            raise ValueError('目标目录不是已有服务端，请选择空目录或正确的旧服务端目录。')


def database_files(root: Path) -> list[Path]:
    folder = data_dir(root)
    if not folder.exists():
        return []
    return sorted(p for p in folder.rglob('*') if p.is_file() and p.suffix in ('.db', '.sqlite', '.sqlite3'))


def prepare_update(
    root: Path,
    payload: Path,
    recovery: Path,
    *,
    release: dict | None = None,
    move_trees: bool = False,
) -> dict:
    release = release if release is not None and 'files' in release else verify_payload(payload)
    validate_root(root)
    if recovery.exists():
        raise ValueError('恢复目录已存在，保留上次恢复现场。')
    recovery.mkdir(parents=True)
    incoming = list(release['files']) + ['server-release.json']
    previous = metadata(root).get('files', {})
    replaced = sorted(set(incoming) | set(previous) | PROTECTED)
    state = {'root': str(root.resolve()), 'files': [], 'incoming': incoming,
             'replaced': replaced, 'trees': [], 'moved_trees': [],
             'databases': [], 'database_dir': str(data_dir(root))}
    moved_now: list[tuple[Path, Path]] = []
    try:
        if root.exists():
            # Determine which whole trees exist and validate them before modifying root.
            tree_targets: list[tuple[str, Path, Path]] = []
            for name in ('web', 'runtime'):
                if name == 'runtime' and not (payload / name).exists():
                    continue
                source = safe_child(root, name)
                if source.exists():
                    assert_no_reparse_tree(root, source)
                    tree_targets.append((name, source, recovery / 'files' / name))
            tree_names = {name for name, _, _ in tree_targets}

            # Back up non-tree files and SQLite databases FIRST while root is untouched.
            root_paths = safe_children(root, replaced)
            copy_pairs: list[tuple[Path, Path]] = []
            recovery_files = (recovery / 'files').resolve()
            for rel in replaced:
                if Path(rel).parts[0] in tree_names:
                    continue
                source = root_paths[rel]
                if source.is_file():
                    state['files'].append(rel)
                    copy_pairs.append((source, recovery_files.joinpath(*Path(rel).parts)))
            _parallel_copy_pairs(copy_pairs)

            for index, db in enumerate(database_files(root)):
                destination = recovery / f'db-{index}.sqlite'
                with closing(sqlite3.connect(db)) as source, closing(sqlite3.connect(destination)) as target:
                    source.backup(target)
                state['databases'].append({'path': str(db), 'backup': destination.name})

            # Move or copy whole trees LAST so any earlier failure leaves root intact.
            for name, source, target in tree_targets:
                target.parent.mkdir(parents=True, exist_ok=True)
                moved = False
                if move_trees:
                    try:
                        os.replace(source, target)
                        moved = True
                        moved_now.append((target, source))
                    except OSError:
                        moved = False
                if not moved:
                    _parallel_copy_tree(source, target)
                state['trees'].append(name)
                if moved:
                    state['moved_trees'].append(name)
        (recovery / 'transaction.json').write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        return state
    except BaseException:
        # Always restore any trees already moved out of root before propagating.
        for backup_tree, original_tree in reversed(moved_now):
            if backup_tree.exists() and not original_tree.exists():
                with suppress(OSError):
                    os.replace(backup_tree, original_tree)
        raise


def remove_tree(root: Path, name: str) -> None:
    path = safe_child(root, name)
    if path.exists():
        assert_no_reparse_tree(root, path)
        shutil.rmtree(path)


def apply_payload(root: Path, payload: Path, *, release: dict | None = None) -> None:
    release = release if release is not None and 'files' in release else verify_payload(payload)
    root.mkdir(parents=True, exist_ok=True)
    remove_tree(root, 'web')
    if (payload / 'runtime').exists():
        remove_tree(root, 'runtime')
    src_map = safe_children(payload, release['files'])
    dst_map = safe_children(root, release['files'])
    pairs = [(src_map[rel], dst_map[rel]) for rel in release['files']]
    _parallel_copy_pairs(pairs)
    shutil.copyfile(payload / 'server-release.json', root / 'server-release.json')


def rollback_files(root: Path, recovery: Path) -> None:
    state = json.loads((recovery / 'transaction.json').read_text(encoding='utf-8'))
    if Path(state['root']).resolve() != root.resolve():
        raise ValueError('恢复记录属于其他安装目录')
    # Collect paths while the new config is still present, before restoring it.
    current_dbs = database_files(root)
    incoming_map = safe_children(root, state['incoming'])
    for rel in state['incoming']:
        incoming_map[rel].unlink(missing_ok=True)
    moved_trees = set(state.get('moved_trees') or ())
    for name in ('web', 'runtime'):
        if name == 'runtime' and not any(rel.startswith('runtime/') for rel in state['incoming']):
            continue
        remove_tree(root, name)
        if name in state['trees']:
            backup_tree = recovery / 'files' / name
            if name in moved_trees and backup_tree.exists():
                try:
                    os.replace(backup_tree, root / name)
                    continue
                except OSError:
                    pass
            _parallel_copy_tree(backup_tree, root / name)
    non_tree_files = [rel for rel in state['files'] if Path(rel).parts[0] not in state['trees']]
    if non_tree_files:
        src_map = safe_children(recovery / 'files', non_tree_files)
        dst_map = safe_children(root, non_tree_files)
        _parallel_copy_pairs([(src_map[rel], dst_map[rel]) for rel in non_tree_files])
    original = {Path(item['path']).resolve() for item in state['databases']}
    old_data = Path(state['database_dir']).resolve()
    for db in current_dbs:
        if db.resolve().is_relative_to(old_data) and db.resolve() not in original:
            for path in (db, Path(str(db) + '-wal'), Path(str(db) + '-shm')):
                path.unlink(missing_ok=True)
    for item in state['databases']:
        db = Path(item['path'])
        if not db.resolve().is_relative_to(old_data):
            raise ValueError('数据库恢复路径非法')
        for suffix in ('-wal', '-shm'):
            Path(str(db) + suffix).unlink(missing_ok=True)
        shutil.copyfile(safe_child(recovery, item['backup']), db)


def _cleanup_pycache(root: Path) -> None:
    for top in _PRODUCT_PYCACHE_DIRS:
        base = root / top
        if not base.is_dir() or is_reparse_link(base):
            continue
        for current, dirnames, _ in os.walk(base, topdown=False, followlinks=False):
            cur = Path(current)
            for name in dirnames:
                if name == '__pycache__':
                    cache_dir = cur / name
                    if not is_reparse_link(cache_dir):
                        shutil.rmtree(cache_dir, ignore_errors=True)


def _prune_empty_dirs(root: Path) -> None:
    if not root.exists():
        return
    for folder in sorted(root.rglob('*'), key=lambda p: len(p.parts), reverse=True):
        if folder.is_dir() and not is_reparse_link(folder):
            with suppress(OSError):
                folder.rmdir()


def cleanup_fresh_install(root: Path, release: dict) -> None:
    """Undo files created during a failed brand-new installation so retry can reuse root."""
    if not root.exists():
        return
    files_map = release.get('files') or {}
    if files_map:
        target_map = safe_children(root, files_map)
        for rel in files_map:
            with suppress(OSError):
                target_map[rel].unlink(missing_ok=True)
    with suppress(OSError):
        (root / 'server-release.json').unlink(missing_ok=True)
    for tree in ('web', 'runtime'):
        if any(rel.startswith(tree + '/') for rel in files_map):
            with suppress(OSError, ValueError):
                remove_tree(root, tree)
    # Remove any newly initialized DB files & control files created during failed startup
    # (only invoked on brand-new installations with no pre-existing data/state).
    default_data = (root / 'data').resolve()
    if data_dir(root) == default_data and default_data.exists():
        for db in database_files(root):
            for candidate in (db, Path(str(db) + '-wal'), Path(str(db) + '-shm')):
                with suppress(OSError):
                    candidate.unlink(missing_ok=True)
    with suppress(OSError, ValueError):
        remove_tree(root, '.server-control')
    _cleanup_pycache(root)
    _prune_empty_dirs(root)


def cleanup_legacy_recoveries(root: Path) -> None:
    """Remove leftover sibling .recovery-* / .upgrade-tmp-* directories owned by root."""
    resolved_root = root.resolve()
    parent = resolved_root.parent
    if not parent.is_dir() or is_reparse_link(parent):
        return
    legacy_re = re.compile(
        r'^(?:' + re.escape(resolved_root.name) + r'\.recovery-[0-9a-f]{12}|\.' + re.escape(resolved_root.name) + r'\.upgrade-tmp-[0-9a-f]{10})$',
        re.IGNORECASE,
    )
    for entry in parent.iterdir():
        if not legacy_re.fullmatch(entry.name) or is_reparse_link(entry) or not entry.is_dir():
            continue
        tx_file = entry / 'transaction.json'
        if not tx_file.is_file() or is_reparse_link(tx_file):
            continue
        try:
            tx = json.loads(tx_file.read_text(encoding='utf-8'))
            tx_root = tx.get('root')
            if not isinstance(tx_root, str) or not tx_root.strip():
                continue
            if Path(tx_root).resolve() != resolved_root:
                continue
            assert_no_reparse_tree(parent, entry)
        except (OSError, ValueError):
            continue
        shutil.rmtree(entry, ignore_errors=True)


def remove_installation(root: Path, delete_data: bool = False) -> None:
    release = metadata(root)
    if release.get('product') != PRODUCT:
        raise ValueError('未找到本安装器的发布记录，拒绝删除')
    if not delete_data:
        marker = root / '.server-control/retained-installation.json'
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({'product': PRODUCT, 'root': str(root.resolve())}), encoding='utf-8')
    target_map = safe_children(root, release['files'])
    for rel in release['files']:
        target_map[rel].unlink(missing_ok=True)
    (root / 'server-release.json').unlink(missing_ok=True)
    _cleanup_pycache(root)
    if delete_data:
        # External data is never deleted, even if explicitly selected in the UI.
        if data_dir(root) == (root / 'data').resolve():
            remove_tree(root, 'data')
        for rel in PROTECTED:
            safe_child(root, rel).unlink(missing_ok=True)
        remove_tree(root, '.server-control')
    cleanup_legacy_recoveries(root)
    # Remove only empty directories; preserve unknown user files by default.
    _prune_empty_dirs(root)

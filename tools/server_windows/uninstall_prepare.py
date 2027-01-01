"""Copy an independent removal environment in a background worker."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import sys
import threading
import time
import traceback

try:
    from .paths import assert_no_reparse_tree, safe_child
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from server_windows.paths import assert_no_reparse_tree, safe_child

_IO_WORKERS = min(16, max(4, (os.cpu_count() or 4) * 2))
_SKIP_RUNTIME_TOP = {'include', 'libs', 'scripts', 'share', 'tcl'}
_SKIP_STDLIB_DIRS = {'test', 'idlelib', 'tkinter', 'turtledemo', 'ensurepip', 'venv', 'pydoc_data', '__pycache__'}
_KEEP_SITE_PACKAGES = {
    'psutil', 'yaml', '_yaml',
    'win32', 'win32com', 'win32comext', 'pywin32_system32', 'pywin32.pth', 'pythoncom.py',
}
_KEEP_SITE_PREFIXES = ('pywintypes', 'pythoncom')


def _keep_site_entry(name: str) -> bool:
    low = name.lower()
    return low in _KEEP_SITE_PACKAGES or low.startswith(_KEEP_SITE_PREFIXES)


def _collect_runtime_pairs(source: Path, target: Path) -> list[tuple[Path, Path]]:
    pairs: list[tuple[Path, Path]] = []
    for current, dirnames, filenames in os.walk(source, followlinks=False):
        cur_path = Path(current)
        rel_dir = cur_path.relative_to(source)
        parts_low = tuple(p.lower() for p in rel_dir.parts)
        if not parts_low:
            dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_RUNTIME_TOP and d != '__pycache__']
        elif parts_low == ('lib',):
            dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_STDLIB_DIRS]
        elif parts_low == ('lib', 'site-packages'):
            dirnames[:] = [d for d in dirnames if _keep_site_entry(d)]
            filenames = [f for f in filenames if _keep_site_entry(f)]
        else:
            dirnames[:] = [d for d in dirnames if d != '__pycache__']
        dst_dir = target / rel_dir if rel_dir != Path('.') else target
        for fname in filenames:
            if not fname.endswith('.pyc'):
                pairs.append((cur_path / fname, dst_dir / fname))
    return pairs


def prepare(root: Path, destination: Path, report) -> None:
    root, destination = root.resolve(), destination.resolve()
    if destination == root or destination.is_relative_to(root) or root.is_relative_to(destination):
        raise ValueError('卸载工作目录必须位于安装目录之外')
    if destination.exists():
        raise ValueError('卸载工作目录已存在，请重新运行卸载程序')
    for rel in ('runtime/python.exe', 'tools/server_manage.py'):
        if not (root / rel).is_file():
            raise FileNotFoundError(f'缺少 {rel}，请先使用安装包修复')
    report('[10%] 正在准备精简卸载环境')
    pairs: list[tuple[Path, Path]] = []
    rt_source = safe_child(root, 'runtime')
    assert_no_reparse_tree(root, rt_source)
    pairs.extend(_collect_runtime_pairs(rt_source, destination / 'runtime'))
    source_tools = safe_child(root, 'tools/server_windows')
    assert_no_reparse_tree(root, source_tools)
    target_tools = destination / 'tools/server_windows'
    for current, dirnames, filenames in os.walk(source_tools, followlinks=False):
        dirnames[:] = [d for d in dirnames if d != '__pycache__']
        cur_path = Path(current)
        rel_dir = cur_path.relative_to(source_tools)
        dst_dir = target_tools / rel_dir if rel_dir != Path('.') else target_tools
        for fname in filenames:
            if not fname.endswith('.pyc'):
                pairs.append((cur_path / fname, dst_dir / fname))
    pairs.append((safe_child(root, 'tools/server_manage.py'), destination / 'tools/server_manage.py'))

    for folder in sorted({dst.parent for _, dst in pairs}, key=lambda p: len(p.parts)):
        folder.mkdir(parents=True, exist_ok=True)

    lock = threading.Lock()
    count = 0
    total = max(1, len(pairs))
    previous = time.monotonic()

    def _copy_one(item: tuple[Path, Path]) -> None:
        nonlocal count, previous
        shutil.copyfile(item[0], item[1])
        with lock:
            count += 1
            now = time.monotonic()
            if now - previous >= 0.5:
                pct = 10 + min(18, int(18 * count / total))
                report(f'[{pct}%] 正在准备卸载环境：已复制 {count}/{total} 个文件')
                previous = now

    if len(pairs) < 32:
        for item in pairs:
            _copy_one(item)
    else:
        with ThreadPoolExecutor(max_workers=_IO_WORKERS) as pool:
            for _ in pool.map(_copy_one, pairs):
                pass
    report(f'[28%] 卸载环境准备完成（共 {count} 个文件）')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--log', type=Path, required=True)
    args = parser.parse_args()
    def report(text):
        with args.log.open('a', encoding='utf-8') as file:
            file.write(time.strftime('%H:%M:%S ') + text + '\n')
    try:
        prepare(args.root, args.destination, report)
    except Exception:
        report(traceback.format_exc())
        raise SystemExit(1)

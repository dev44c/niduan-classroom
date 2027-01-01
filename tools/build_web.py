"""构建 WebUI（web/dist），带"源未变则跳过"缓存。

为什么
------
`vite build` 因为 monaco-editor / echarts / element-plus 等重依赖，每次都从零打包很
慢。多数服务端打包其实没改前端，却每次都重编。本脚本按 (web/src + 配置 + lockfile)
的内容哈希缓存 web/dist：哈希不变且 dist 存在就直接跳过 npm build。

用法
----
    python tools/build_web.py            # 命中缓存则跳过，否则 npm run build
    python tools/build_web.py --force    # 忽略缓存，强制重编

退出码：0 成功（或命中缓存跳过）；非 0 表示构建失败。
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB = PROJECT_ROOT / "web"
DIST = WEB / "dist"
HASH_FILE = DIST / ".web_src_hash"

# 影响构建产物的输入：源码目录 + 静态资源 + 配置 + 依赖锁。任一变化都应重编。
_INPUT_DIRS = ["src", "public"]
_INPUT_FILES = [
    "index.html", "package.json", "package-lock.json",
    "vite.config.ts", "vite.config.js",
    "tsconfig.json", "tsconfig.app.json", "tsconfig.node.json",
    "env.d.ts", ".env", ".env.production",
]
# 哈希时跳过的目录名
_SKIP_DIRNAMES = {"node_modules", "dist", "__pycache__", ".git"}


def _log(msg: str) -> None:
    print(f"[build_web] {msg}", flush=True)


def _file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _compute_inputs_hash() -> str:
    """对全部构建输入做确定性哈希：sorted([(rel, filehash), ...])。"""
    entries: list[tuple[str, str]] = []

    for d in _INPUT_DIRS:
        base = WEB / d
        if not base.is_dir():
            continue
        for fp in base.rglob("*"):
            if not fp.is_file():
                continue
            if any(part in _SKIP_DIRNAMES for part in fp.relative_to(WEB).parts):
                continue
            rel = fp.relative_to(WEB).as_posix()
            try:
                entries.append((rel, _file_sha(fp)))
            except OSError:
                pass

    for name in _INPUT_FILES:
        fp = WEB / name
        if fp.is_file():
            try:
                entries.append((name, _file_sha(fp)))
            except OSError:
                pass

    entries.sort()
    h = hashlib.sha256()
    for rel, fh in entries:
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(fh.encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()


def _is_cached(want_hash: str) -> bool:
    if not DIST.is_dir() or not any(DIST.iterdir()):
        return False
    if not HASH_FILE.exists():
        return False
    try:
        return HASH_FILE.read_text(encoding="utf-8").strip() == want_hash
    except OSError:
        return False


def _run_npm_build() -> int:
    if not (WEB / "node_modules").is_dir():
        _log("[WARN] web/node_modules 不存在，npm build 可能失败；请先在 web/ 下 npm install")
    _log("运行 npm run build ...")
    # shell=True：Windows 上 npm 实为 npm.cmd，需经 shell 解析。输出直接透传，便于看进度。
    proc = subprocess.run("npm run build", shell=True, cwd=str(WEB))
    return proc.returncode


def main() -> int:
    ap = argparse.ArgumentParser(description="构建 WebUI（带源未变跳过缓存）")
    ap.add_argument("--force", action="store_true", help="忽略缓存强制重编")
    args = ap.parse_args()

    if not WEB.is_dir():
        _log(f"[ERROR] web 目录不存在: {WEB}")
        return 1

    want = _compute_inputs_hash()

    if not args.force and _is_cached(want):
        _log("WebUI 源未变，命中缓存，跳过 npm build（web/dist 复用）。")
        return 0

    rc = _run_npm_build()
    if rc != 0:
        _log(f"[ERROR] npm run build 失败 (exit {rc})")
        return rc

    # 写入哈希标记（构建成功后）
    try:
        HASH_FILE.write_text(want, encoding="utf-8")
    except OSError as exc:
        _log(f"[WARN] 写缓存标记失败（不影响产物）: {exc}")
    _log("WebUI 构建完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

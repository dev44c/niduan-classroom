"""客户端日志初始化（分模块、分文件、带滚转）。

日志目录约定（跨升级保持稳定）：
    {PROGRAMDATA}/ClassroomControl/client/
    ├── client-startup.log        # main_new.py 自己 tee 的 stdout/stderr（含 print + C 扩展 stderr）
    ├── client-all.log            # 聚合日志：WARN+ （跨模块快速定位严重问题）
    ├── watchdog.log              # watchdog 自身
    ├── watchdog-main-stdout.log  # watchdog 拉起 main 时的 stdout/stderr（见 main_new.py 自重定向）
    └── modules/
        ├── connector.log
        ├── netguard.log
        ├── filetransfer.log
        ├── updater.log
        ├── ...

使用方式：
    1. main_new.py 在启动早期调用 setup_client_logging(config)
    2. 各模块照常使用 logging.getLogger("client.xxx") 即可；无需单独 import
    3. clientlogs 模块可通过 list_module_log_paths() / MODULES_DIR 列出文件
"""
from __future__ import annotations

import logging
import os
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Dict, Iterable, List, Optional

LOG_DIR = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "ClassroomControl" / "client"
MODULES_DIR = LOG_DIR / "modules"

_FORMATTER = logging.Formatter(
    fmt="%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

# 分组锚点（anchor）名册。
# 自 2026-06 起日志改为「按 logger 名自动路由」：任何 client.* / netguard.* 的 logger
# 都会自动落到 modules/<短名>.log，无需预先登记（解决历史上漏登记 → 日志全跑进
# client-startup.log 的问题）。本名册的唯一作用是**分组锚点**：当某 logger 是这里某项的
# 子 logger（如 client.connector.remote 之于 client.connector）时，归并到锚点的文件
# （connector.log）而非拆成单独文件，从而保持既有文件名与 clientlogs 上传分组稳定。
# 因此这里只需登记「有子 logger 需要归并」或「希望固定文件名」的项；遗漏不再导致丢失分类。
MODULE_LOGGERS: List[str] = [
    "client.announce",
    "client.message",
    "client.classroom",
    "client.clientlogs",
    "client.filemanager",
    "client.filetransfer",
    "client.p2p_relay",
    "client.screenbroadcast",
    "client.screenbroadcast_webrtc",
    "client.screenwatch",
    "client.modules.remotedesktop_vnc",
    "client.modules.remotedesktop_webrtc",
    "client.system_tray",
    "client.modules.sysctl",
    "client.connector",
    "client.connector_hub",
    "client.discovery",
    "client.desktop_bulletin",
    "client.feature_lock",
    "client.input_lock",
    "client.interaction_popup",
    "client.license_guard",
    "client.process_policy",
    "client.process_protect",
    "client.file_submission_popup",
    # netguard v2 — 顶层 logger，子 logger 通过 propagate 汇入同一文件
    "netguard",
]

_default_level: str = "INFO"
_default_max_bytes: int = 2_000_000
_default_backup_count: int = 3
_module_levels: Dict[str, str] = {}
_module_max_bytes: Dict[str, int] = {}
_module_backup_count: Dict[str, int] = {}

# 分组锚点短名集合（由 setup 从 MODULE_LOGGERS 填充）；_route_short 用它把子 logger 归并。
_ANCHOR_SHORTS: set[str] = set()
# 自动路由 handler（单例，挂在 client / netguard 父 logger 上）
_router: Optional["_ModuleRoutingHandler"] = None
_router_attached: set[str] = set()
_aggregate_configured: bool = False


def _short_name(logger_name: str) -> str:
    """client.foo.bar → foo-bar; client.modules.X → X。用于生成日志文件名。"""
    name = logger_name
    if name.startswith("client."):
        name = name[len("client."):]
    if name.startswith("modules."):
        name = name[len("modules."):]
    return name.replace(".", "-") or "root"


def configure_defaults(log_config) -> None:
    """从 ClientConfig.log 读取默认级别与滚转参数，按模块覆盖通过 modules 字典传入。"""
    global _default_level, _default_max_bytes, _default_backup_count
    if log_config is None:
        return
    _default_level = str(getattr(log_config, "level", "INFO") or "INFO").upper()
    _default_max_bytes = max(1024, int(getattr(log_config, "max_bytes", 0) or 2_000_000))
    _default_backup_count = max(0, int(getattr(log_config, "backup_count", 0) or 3))

    modules = getattr(log_config, "modules", None) or {}
    if isinstance(modules, dict):
        for name, cfg in modules.items():
            if not isinstance(cfg, dict):
                continue
            if "level" in cfg:
                _module_levels[str(name)] = str(cfg["level"] or "INFO").upper()
            if "max_bytes" in cfg:
                try:
                    _module_max_bytes[str(name)] = max(1024, int(cfg["max_bytes"]))
                except (TypeError, ValueError):
                    pass
            if "backup_count" in cfg:
                try:
                    _module_backup_count[str(name)] = max(0, int(cfg["backup_count"]))
                except (TypeError, ValueError):
                    pass


def _route_short(logger_name: str) -> str:
    """把 logger 名映射到目标文件短名。

    优先归并到「最长的锚点祖先」：client.connector.remote → connector（锚点存在）；
    没有任何祖先是锚点时，用该 logger 自身的短名（未登记模块也能各自成文件）。
    """
    parts = logger_name.split(".")
    for i in range(len(parts), 0, -1):
        s = _short_name(".".join(parts[:i]))
        if s in _ANCHOR_SHORTS:
            return s
    return _short_name(logger_name)


class _ModuleRoutingHandler(logging.Handler):
    """按 record 的 logger 名把日志派发到 modules/<短名>.log。

    挂在 client / netguard 父 logger 上，子 logger 经 propagate 自动归类——无需把每个
    模块名预登记。每个短名对应一个懒创建的 RotatingFileHandler（按 _module_* 配置）。
    propagate 保持 True，故 WARN+ 仍继续上浮到 root（client-all.log + 控制台）。
    """

    def __init__(self) -> None:
        super().__init__(level=logging.NOTSET)  # 级别在各子文件 handler 上判定
        self._handlers: Dict[str, RotatingFileHandler] = {}
        self._lock = threading.Lock()

    def _target_for(self, short: str) -> Optional[RotatingFileHandler]:
        h = self._handlers.get(short)
        if h is not None:
            return h
        with self._lock:
            h = self._handlers.get(short)
            if h is not None:
                return h
            try:
                MODULES_DIR.mkdir(parents=True, exist_ok=True)
                level_name = _module_levels.get(short, _default_level)
                fh = RotatingFileHandler(
                    str(MODULES_DIR / f"{short}.log"),
                    maxBytes=_module_max_bytes.get(short, _default_max_bytes),
                    backupCount=_module_backup_count.get(short, _default_backup_count),
                    encoding="utf-8",
                )
                fh.setFormatter(_FORMATTER)
                fh.setLevel(getattr(logging, level_name, logging.INFO))
                fh._classroom_module = short
                self._handlers[short] = fh
                return fh
            except Exception:
                # 文件/目录创建失败时静默降级（该条仅靠 root 的聚合/控制台）
                return None

    def emit(self, record: logging.LogRecord) -> None:
        try:
            target = self._target_for(_route_short(record.name))
            if target is not None:
                target.handle(record)  # 由 target.level 决定是否真正写入
        except Exception:
            self.handleError(record)

    def flush(self) -> None:
        with self._lock:
            handlers = list(self._handlers.values())
        for h in handlers:
            try:
                h.flush()
            except Exception:
                pass


def _min_level_value() -> int:
    """父 logger 应放行的最低级别 = 默认级别与所有按模块覆盖级别中的最小值。

    父 logger 太严会在记录到达路由 handler 前就被过滤掉（如某模块配 DEBUG 但父是 INFO）。
    真正的「每模块级别」由各子文件 handler 的 setLevel 把关。
    """
    vals = [getattr(logging, _default_level, logging.INFO)]
    for lv in _module_levels.values():
        vals.append(getattr(logging, lv, logging.INFO))
    return min(vals) if vals else logging.INFO


def _install_routing() -> None:
    """在 client / netguard 父 logger 上安装自动路由 handler（幂等）。"""
    global _router
    if _router is None:
        _router = _ModuleRoutingHandler()
    min_level = _min_level_value()
    for parent in ("client", "netguard"):
        lg = logging.getLogger(parent)
        if parent not in _router_attached:
            lg.addHandler(_router)
            _router_attached.add(parent)
        # 设为最低配置级别，保证 INFO/DEBUG 能传到路由 handler；propagate 保持默认 True
        lg.setLevel(min_level)


def _demote_console_handlers() -> None:
    """把 root 上的控制台 StreamHandler 抬到 WARNING。

    main_new.py 用 logging.basicConfig(stream=sys.stdout) 给 root 挂了 INFO 级控制台
    handler，而 sys.stdout 已被 _TeeWriter 接管 → 所有 INFO+ 会被复制进 client-startup.log
    （firehose）。常规 INFO 现已分流到 modules/*.log，故控制台/startup 只需回显 WARN+。
    仅针对纯 StreamHandler，排除 FileHandler 子类（client-all.log 等不能动）。
    """
    root = logging.getLogger()
    for h in root.handlers:
        if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler):
            if h.level < logging.WARNING:
                h.setLevel(logging.WARNING)


def setup_module_logger(logger_name: str) -> logging.Logger:
    """登记一个分组锚点（兼容旧入口）。

    日志改为自动路由后，无需再为每个 logger 单独挂 handler——此函数只把该名字的短名
    登记为锚点（用于子 logger 归并），并返回对应 logger。
    """
    _ANCHOR_SHORTS.add(_short_name(logger_name))
    return logging.getLogger(logger_name)


def setup_aggregate_handler() -> None:
    """为 root logger 增加 client-all.log（WARN+），作为跨模块的严重问题快速定位入口。"""
    global _aggregate_configured
    if _aggregate_configured:
        return
    root = logging.getLogger()
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(
            str(LOG_DIR / "client-all.log"),
            maxBytes=5_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        fh.setFormatter(_FORMATTER)
        fh.setLevel(logging.WARNING)
        fh._classroom_aggregate = True
        root.addHandler(fh)
        _aggregate_configured = True
    except Exception:
        pass


def setup_client_logging(config, extra_loggers: Optional[Iterable[str]] = None) -> None:
    """入口：配置聚合 handler + 注册所有已知模块 logger 到各自的文件。

    config: ClientConfig；从 config.log 读取默认参数。
    extra_loggers: 可选，补充名册（例如后续新增模块名未写进 MODULE_LOGGERS 时）。
    """
    try:
        log_cfg = getattr(config, "log", None)
    except Exception:
        log_cfg = None
    configure_defaults(log_cfg)

    # 从锚点名册填充 _ANCHOR_SHORTS（决定子 logger 如何归并到既有文件名）
    names = list(MODULE_LOGGERS)
    if extra_loggers:
        for n in extra_loggers:
            if n and n not in names:
                names.append(n)
    for n in names:
        _ANCHOR_SHORTS.add(_short_name(n))

    setup_aggregate_handler()   # client-all.log（root, WARN+）
    _install_routing()          # client/netguard 父 logger 自动路由到 modules/*.log
    _demote_console_handlers()  # root 控制台抬到 WARN+，消除 client-startup.log firehose


def list_module_log_paths() -> List[Path]:
    """列出 modules/ 目录下所有日志文件（含滚转备份 .1 .2 …）。供上传模块消费。"""
    result: List[Path] = []
    try:
        if not MODULES_DIR.exists():
            return result
        for f in sorted(MODULES_DIR.glob("*.log*")):
            if f.is_file():
                result.append(f)
    except Exception:
        pass
    return result


def list_module_log_paths_by_name(short_name: str) -> List[Path]:
    """列出指定短名的所有日志文件（主文件 + 滚转备份）。"""
    result: List[Path] = []
    try:
        if not MODULES_DIR.exists():
            return result
        for f in sorted(MODULES_DIR.glob(f"{short_name}.log*")):
            if f.is_file():
                result.append(f)
    except Exception:
        pass
    return result

"""
课堂管控系统 - 学生客户端入口
同时启动 Web UI 供本地管理使用
"""
import asyncio
import json
import os
import subprocess
import atexit
import time
import sys
import threading

# --- 抑制 Windows 崩溃错误对话框（"python.exe 应用程序错误"）---
# 由 watchdog 负责监控和重启，无需弹窗阻塞进程退出
if sys.platform == "win32":
    import ctypes
    # SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX
    _SEM_FLAGS = 0x0001 | 0x0002 | 0x8000
    ctypes.windll.kernel32.SetErrorMode(_SEM_FLAGS)
    # 同时禁用 CRT 无效参数弹窗（针对 UCRT/MSVCRT）
    try:
        ctypes.windll.msvcrt._set_abort_behavior(0, 0x02)  # _WRITE_ABORT_MSG = 0x02
    except Exception:
        pass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs


# --- 私有运行时自纠正守卫 ---
# 若当前不是用安装目录内的私有 Python 启动（被系统 python / 错误版本拉起），
# 且 runtime/ 存在，则用私有解释器重新执行自己。
# 为什么 os.execv 在这里是安全的：watchdog 已改用私有解释器拉起 main（见
# watchdog._private_runtime_python），所以 watchdog 路径下本守卫不会触发；只有
# "直接用错误解释器手动启动 main"才会进来，此时没有监管者跟踪本进程 PID，
# Windows 伪 exec 产生的新进程作为孤儿运行即可，不会与 watchdog 抢 PID。
# runtime/ 缺失则按原样运行（兼容旧包 / 迁移过程中）。
def _ensure_private_runtime() -> None:
    try:
        _rt = (Path(__file__).resolve().parent / "runtime").resolve()
        # 私有解释器布局按平台不同：Windows 为 runtime/python.exe，
        # Linux(python-build-standalone) 为 runtime/bin/python3。
        if sys.platform == "win32":
            _py = _rt / "python.exe"
        else:
            _py = _rt / "bin" / "python3"
        if not _py.exists():
            return
        if Path(sys.executable).resolve().parent == _py.parent:
            return  # 已在私有解释器下（Win: runtime/；Linux: runtime/bin/）
        os.execv(str(_py), [str(_py), str(Path(__file__).resolve()), *sys.argv[1:]])
    except Exception:
        # 守卫不应阻断启动；任何异常都退回当前解释器继续跑
        pass


_ensure_private_runtime()


# --- 老版本 netguard.py 兼容层文件自动清理 ---
# 旧版部署在同级目录会有一个 netguard.py 文件作为导入 shim,
# 新版改成了 netguard/ 包, 两者并存时 Python 可能先加载老文件导致导入失败
# (ModuleNotFoundError: No module named 'netguard.cli')。启动前改名隔离。
_legacy_ng = Path(__file__).resolve().parent / "netguard.py"
if _legacy_ng.is_file():
    try:
        _legacy_ng.rename(_legacy_ng.with_suffix(".py.legacy"))
    except Exception:
        try:
            _legacy_ng.unlink()
        except Exception:
            pass

# --- 最早期的日志重定向：始终写入文件，无论是否有控制台 ---
_EARLY_LOG_DIR = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "ClassroomControl" / "client"
try:
    _EARLY_LOG_DIR.mkdir(parents=True, exist_ok=True)
    _EARLY_LOG_PATH = _EARLY_LOG_DIR / "client-startup.log"
    # 启动前手动滚转：若上次运行残留的 startup 日志超过 5MB，则重命名为 .1（丢弃更老的备份）。
    # 无法在运行过程中滚转——stdout 一直持有句柄；拉起新实例正是唯一能安全重命名的时机。
    _STARTUP_LOG_MAX_BYTES = 5 * 1024 * 1024
    try:
        if _EARLY_LOG_PATH.exists() and _EARLY_LOG_PATH.stat().st_size >= _STARTUP_LOG_MAX_BYTES:
            _bak = _EARLY_LOG_PATH.with_suffix(".log.1")
            try:
                if _bak.exists():
                    _bak.unlink()
            except Exception:
                pass
            try:
                _EARLY_LOG_PATH.replace(_bak)
            except Exception:
                pass
    except Exception:
        pass
    # 检测是否有可用控制台（服务模式下 sys.stdout 可能是 None 或不可写）
    _has_console = sys.stdout is not None and hasattr(sys.stdout, "write")
    try:
        if _has_console:
            sys.stdout.write("")
    except Exception:
        _has_console = False
    # 始终写入启动日志文件（即使有控制台），以便诊断崩溃
    import io as _io
    class _TeeWriter(_io.TextIOBase):
        """同时写入原始流和日志文件"""
        def __init__(self, orig, log_file):
            self._orig = orig
            self._log = log_file
        @property
        def encoding(self):
            try:
                return self._orig.encoding if self._orig else "utf-8"
            except Exception:
                return "utf-8"
        @property
        def errors(self):
            try:
                return self._orig.errors if self._orig else "replace"
            except Exception:
                return "replace"
        def writable(self):
            return True
        def write(self, s):
            try:
                if self._orig:
                    self._orig.write(s)
            except Exception:
                pass
            try:
                self._log.write(s)
                self._log.flush()
            except Exception:
                pass
            return len(s)
        def flush(self):
            try:
                if self._orig:
                    self._orig.flush()
            except Exception:
                pass
            try:
                self._log.flush()
            except Exception:
                pass
    _startup_log = open(str(_EARLY_LOG_PATH), "a", encoding="utf-8", errors="replace")
    _startup_log.write(f"\n{'='*60}\n")
    _startup_log.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 客户端启动 PID={os.getpid()}, Python={sys.executable}\n")
    _startup_log.flush()
    if not _has_console:
        sys.stdout = _startup_log
        sys.stderr = _startup_log
    else:
        sys.stdout = _TeeWriter(sys.stdout, _startup_log)
        sys.stderr = _TeeWriter(sys.stderr, _startup_log)
    del _io
except Exception:
    pass

# 清除所有可能影响 websockets 库的代理环境变量
for _proxy_var in ['HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY', 'all_proxy', 'WS_PROXY', 'WSS_PROXY']:
    os.environ.pop(_proxy_var, None)
os.environ['NO_PROXY'] = '*'
os.environ['no_proxy'] = '*'

# __pycache__ 清理:仅在"已安装版本变化"时删一次(更新后可能残留旧 .pyc)。
# 平时跳过——Python mtime 失效已够用,天天全删 ~1s 纯浪费。见 client/startup_maint.py。
def _maybe_wipe_pycache() -> None:
    import json as _json
    import shutil as _shutil
    from client.startup_maint import should_wipe_pycache, record_pycache_wipe

    _base = Path(__file__).resolve().parent
    _state = _EARLY_LOG_DIR / ".pycache_wipe_version"

    # 直接读 installed_manifest.json 取版本;**不**走 client.version.get_installed_version(),
    # 后者在 manifest 缺失时会全盘扫描文件(昂贵),不能放在启动最早期。
    _ver = ""
    for _p in (_base / "installed_manifest.json",
               Path(os.getenv("PROGRAMDATA", "C:/ProgramData")) / "NetGuard" / "installed_manifest.json"):
        try:
            if _p.exists():
                _ver = str((_json.loads(_p.read_text(encoding="utf-8")) or {}).get("version", "") or "")
                break
        except Exception as exc:
            import logging
            logging.getLogger("client.startup").debug("pycache gate: read %s failed: %s", _p, exc)

    # 前提:正常发布会在 installed_manifest.json 里 bump "version"。若某次更新替换了
    # .py 却没 bump version,本门控会跳过全删,退回 Python 自带的 mtime 失效(仍会重编译
    # 改动过的文件,只是不做全量清理)——异常发布场景,可接受。
    if not should_wipe_pycache(_ver, _state):
        return
    for _cache_dir in _base.rglob("__pycache__"):
        try:
            _shutil.rmtree(_cache_dir)
        except Exception as exc:
            import logging
            logging.getLogger("client.startup").debug("pycache gate: rmtree %s failed: %s", _cache_dir, exc)
    record_pycache_wipe(_ver, _state)

_maybe_wipe_pycache()
del _maybe_wipe_pycache

import logging

# 配置全局日志输出：使 logger.* 与 print() 走同一个流（控制台或服务模式日志文件）。
# force=True 确保即使第三方库已初始化过 logging 也会重新应用此配置。
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    stream=sys.stdout,
    force=True,
)
# 标记 logging 已由入口脚本配置，防止 connector.py 再次添加重复的 StreamHandler
logging.root._client_logging_configured = True

try:
    from community_wire import derive_community_comm_secret
    from client.connector import ServerConnector
    from client.connector_hub import ConnectorHub
    from client.discovery_scanner import DiscoveryScanner
    from client.config import load_config, save_config, ClientConfig, get_config_load_error
    from client.modules.netguard import NetGuardClientModule
    from client.modules.announce import AnnounceClientModule
    from client.modules.message import MessageClientModule
    from client.desktop_bulletin import DesktopBulletinController
    from client.modules.classroom import ClassroomClientModule
    from client.modules.screenwatch import ScreenWatchClientModule
    from client.modules.filetransfer import FileTransferClientModule
    from client.modules.p2p_relay import P2PRelayClientModule
    from client.modules.filemanager import FileManagerClientModule
    from client.modules.remotedesktop_webrtc import RemoteDesktopWebRTCModule
    from client.modules.remotedesktop_vnc import RemoteDesktopVNCModule
    from client.modules.screenbroadcast import ScreenBroadcastClientModule
    from client.modules.screenbroadcast_webrtc import ScreenBroadcastWebRTCClientModule
    from client.modules.screenbroadcast_publish import ScreenBroadcastPublishClientModule
    from client.modules.clientlogs import ClientLogsModule
    from client.modules.sysctl import SysctlClientModule
except Exception as _import_err:
    import traceback as _tb
    _msg = f"[FATAL] 模块导入失败: {_import_err}\n{_tb.format_exc()}"
    print(_msg, file=sys.stderr)
    try:
        sys.stderr.flush()
    except Exception:
        pass
    raise

BASE_DIR = Path(__file__).resolve().parent

# 客户端日志基础设施：为每个已知模块挂独立 RotatingFileHandler → modules/<name>.log，
# 并为 root logger 追加一个 WARN+ 聚合文件 client-all.log。stdout 仍由本文件开头的
# _TeeWriter 汇到 client-startup.log，故 print/第三方 C 扩展 stderr 不会丢失。
try:
    from client.logging_setup import setup_client_logging as _setup_client_logging
    _setup_client_logging(load_config())
except Exception as _log_setup_err:
    print(f"[WARN] 客户端日志初始化失败: {_log_setup_err}", file=sys.stderr)

logger = logging.getLogger(__name__)

# 配置加载若有问题（未知键被忽略 / 某段回退默认 / 顶层解析失败），load_config() 在
# 日志就绪前跑，只能落到早期 stderr tee。此处日志已配置，补记一条 WARN 到 client-all.log，
# 便于运维发现"照抄 example / 手改 yaml 打错字段"导致部分配置未生效。
try:
    _cfg_load_err = get_config_load_error()
    if _cfg_load_err:
        logger.warning("client_config.yaml 已容错加载，但存在问题：%s", _cfg_load_err)
except Exception:
    pass

# 自愈：后台刷新"纯净母本"（仅在版本变化/缺失时重建）。watchdog 拉起主进程前会
# 用该母本恢复被删/损坏的文件。见 client/self_heal.py。
try:
    from client import self_heal as _self_heal
    _self_heal.refresh_pristine_async(Path(__file__).resolve().parent)
except Exception as _sh_err:
    logger.warning("self-heal 母本刷新启动失败: %s", _sh_err)

# fail-open：启动时清除上次残留的"无障碍逃逸锁定"（防崩溃/强杀后无障碍被永久禁用）。
# 若锁屏/投屏仍在生效，服务器重连会重新下发、再次锁定。
try:
    from client import secure_lockdown as _secure_lockdown
    _secure_lockdown.revert_on_startup()
except Exception as _sl_err:
    logger.warning("secure_lockdown 启动复位失败: %s", _sl_err)

try:
    from client import fullscreen_shell_guard as _fullscreen_shell_guard
    _fullscreen_shell_guard.revert_on_startup()
except Exception as _fsg_err:
    logger.warning("fullscreen shell guard 启动复位失败: %s", _fsg_err)

# 服务端连接相关全局变量
_connector: ServerConnector = None
_local_connector: ServerConnector = None
_hub: ConnectorHub = None
_discovery_scanner: DiscoveryScanner = None
_netguard_module: NetGuardClientModule = None
_announce_module: AnnounceClientModule = None
_message_module: MessageClientModule = None
_bulletin_controller: DesktopBulletinController = None
_classroom_module: ClassroomClientModule = None
_screenwatch_module: ScreenWatchClientModule = None
_filetransfer_module: FileTransferClientModule = None
_p2p_relay_module: "P2PRelayClientModule" = None
_filemanager_module: FileManagerClientModule = None
_remotedesktop_webrtc_module: RemoteDesktopWebRTCModule = None
_remotedesktop_vnc_module: RemoteDesktopVNCModule = None
_screenbroadcast_module: ScreenBroadcastClientModule = None
_screenbroadcast_webrtc_module: ScreenBroadcastWebRTCClientModule = None
_screenbroadcast_publish_module: ScreenBroadcastPublishClientModule = None
_clientlogs_module: ClientLogsModule = None
_system_tray = None
_sysctl_module: SysctlClientModule = None
_comm_secret: str = ""  # 社区版由 secret_key 派生的通信密钥，供远程与本地连接复用
_headless_mode = False  # 是否 headless(无人登录登录屏)模式；供本地连接器构造时同样上报
_gateway_client = None  # Session 0 C++ classroom_service.exe 网关客户端（启用时替代直连 WS）
_using_native_gateway = False


def _is_admin() -> bool:
    """检测当前进程是否以管理员权限运行（Windows）。"""
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# (旧版 netguard 相关的 ServiceWatchdog、代理/DNS 子进程管理、定时计划调度器、
#  审计日志上传线程均已移除。新版网络管控模块会在后续阶段重新接入。)


# ===== 服务端连接 =====


def init_server_connection(headless: bool = False):
    """初始化服务端连接。headless=True 时只构建看屏/远控核心模块（无人登录登录屏宿主）。"""
    global _connector, _netguard_module, _announce_module, _message_module, _classroom_module, _screenwatch_module, _filetransfer_module, _p2p_relay_module, _filemanager_module, _remotedesktop_webrtc_module, _remotedesktop_vnc_module, _screenbroadcast_module, _screenbroadcast_webrtc_module, _screenbroadcast_publish_module, _clientlogs_module, _sysctl_module, _comm_secret, _headless_mode

    config = load_config()
    _headless_mode = bool(headless)

    from client.headless_plan import headless_module_plan
    _plan = headless_module_plan(headless)
    def _enabled(key: str) -> bool:
        return key in _plan

    if not config.server.secret_key:
        print("未配置服务端密钥，跳过服务端连接")
        return

    comm_secret = derive_community_comm_secret(config.server.secret_key)
    _comm_secret = comm_secret

    if _enabled("netguard"):
        _netguard_module = NetGuardClientModule()

    # 桌面公告栏
    global _bulletin_controller
    _bulletin_controller = None
    if _enabled("bulletin"):
        if getattr(config.announce, "board_enabled", True):
            try:
                _bulletin_controller = DesktopBulletinController(
                    enabled=True,
                    width_ratio=getattr(config.announce, "board_width_ratio", 0.27),
                    position=getattr(config.announce, "board_position", "right"),
                    db_path=BASE_DIR / "announce_board.db",
                )
            except Exception as _e:
                print(f"[WARN] 公告栏初始化失败: {_e}")

    if _enabled("announce"):
        _announce_module = AnnounceClientModule(config, BASE_DIR, bulletin=_bulletin_controller)
    if _enabled("message"):
        _message_module = MessageClientModule()
    if _enabled("classroom"):
        _classroom_module = ClassroomClientModule()
    _screenwatch_module = ScreenWatchClientModule()
    if _enabled("filetransfer"):
        _filetransfer_module = FileTransferClientModule()
    if _enabled("p2p_relay"):
        _p2p_relay_module = P2PRelayClientModule()
    # filetransfer 在 relay 角色下载完成后通过此引用启动对外服务
    try:
        if _filetransfer_module and _p2p_relay_module:
            _filetransfer_module.set_relay_module(_p2p_relay_module)
    except Exception:
        pass
    if _enabled("filemanager"):
        _filemanager_module = FileManagerClientModule({
            "access_mode": config.filemanager.access_mode,
            "blocked_paths": list(config.filemanager.blocked_paths or []),
            "allowed_roots": list(config.filemanager.allowed_roots or []),
            "max_entries_per_page": config.filemanager.max_entries_per_page,
        })
    if _enabled("screenbroadcast"):
        _screenbroadcast_module = ScreenBroadcastClientModule()
    if _enabled("screenbroadcast_webrtc"):
        try:
            _screenbroadcast_webrtc_module = ScreenBroadcastWebRTCClientModule()
        except Exception as _e:
            print(f"[WARN] 屏幕广播 WebRTC 模块初始化失败: {_e}")
            _screenbroadcast_webrtc_module = None
    if _enabled("screenbroadcast_publish"):
        try:
            _screenbroadcast_publish_module = ScreenBroadcastPublishClientModule()
            _screenbroadcast_publish_module.set_config(config)
        except Exception as _e:
            print(f"[WARN] 屏幕广播发布模块初始化失败: {_e}")
            _screenbroadcast_publish_module = None
    _clientlogs_module = ClientLogsModule()
    if _enabled("sysctl"):
        _sysctl_module = SysctlClientModule()
    try:
        _remotedesktop_webrtc_module = RemoteDesktopWebRTCModule()
        _remotedesktop_webrtc_module.configure(config.remotedesktop, native_cfg=config.native)
    except Exception as _e:
        print(f"[WARN] 远程桌面 WebRTC 模块初始化失败: {_e}")
        _remotedesktop_webrtc_module = None
    try:
        _remotedesktop_vnc_module = RemoteDesktopVNCModule()
        _remotedesktop_vnc_module.configure(
            config.remotedesktop,
            server_url=config.server.url,
            secret_key=config.server.secret_key,
            native_cfg=config.native,
        )
    except Exception as _e:
        print(f"[WARN] 远程桌面 VNC 模块初始化失败: {_e}")
        _remotedesktop_vnc_module = None
    global _gateway_client, _using_native_gateway
    _gateway_client = None
    _using_native_gateway = False

    if (not headless and sys.platform == "win32"
            and os.environ.get("CLASSROOM_DISABLE_NATIVE_SERVICE", "").strip() != "1"):
        try:
            from client.gateway_connector import (
                DEFAULT_GATEWAY_PIPE,
                GatewayClient,
                ensure_native_service_started,
            )
            _gw_pipe = os.environ.get("CLASSROOM_GATEWAY_PIPE", "").strip() or DEFAULT_GATEWAY_PIPE
            try:
                from client.config import get_device_id as _get_dev_id_gw
                _gw_dev_id = _get_dev_id_gw()
            except Exception:
                _gw_dev_id = ""
            if ensure_native_service_started(
                BASE_DIR,
                pipe_name=_gw_pipe,
                comm_secret=comm_secret,
                device_id=_gw_dev_id,
                wait_ms=2500,
            ):
                _sw_interval = float(getattr(config.server, "status_report_interval", 60) or 60)
                _gateway_client = GatewayClient(
                    pipe_name=_gw_pipe,
                    on_local_discovered=_on_gateway_local_discovered,
                    status_interval_sec=_sw_interval,
                    config=config,
                )
                _connector = _gateway_client.remote_connector
                _using_native_gateway = True
                print(f"[native-gateway] 已启用 Session 0 C++ 网关通道: {_gw_pipe}")
        except Exception as _gw_exc:
            print(f"[WARN] 初始化 Session 0 网关通道失败，回退 Python 直连模式: {_gw_exc}")
            _gateway_client = None
            _using_native_gateway = False

    if not _using_native_gateway:
        _connector = ServerConnector(origin="remote", headless=headless)
    _connector.set_comm_secret(comm_secret)

    # 多连接管理器：将所有出站调用扇出到 remote + local 两条连接
    global _hub
    _hub = ConnectorHub()
    _hub.add(_connector)

    try:
        if _filemanager_module:
            _filemanager_module.set_connector(_connector)
    except Exception:
        pass
    try:
        if _remotedesktop_vnc_module:
            _remotedesktop_vnc_module.set_connector(_connector)
    except Exception:
        pass

    # 课堂互动：注入同步请求函数，供 GUI 弹窗提交响应并获取回执
    # 所有事件出站都走 hub，自动扇出到 remote + local 两条连接
    try:
        if _classroom_module:
            _classroom_module.set_event_requester(_hub.request_sync)
            _classroom_module.set_identity_transport(_hub)
    except Exception:
        pass
    try:
        if _classroom_module:
            def _on_student_identified(sid: str, sname: str) -> None:
                s_class = str(getattr(_classroom_module, "_last_checkin_class_name", "") or "").strip()
                _notify_checkin_identified(sid, sname, s_class)

            _classroom_module.set_on_student_identified(_on_student_identified)
    except Exception:
        pass
    try:
        if _announce_module:
            _announce_module.set_event_reporter(_hub.send_sync)
    except Exception:
        pass
    try:
        if _netguard_module:
            # 审计日志增量上报(自动上报 → 服务端缓存)
            _netguard_module.set_event_reporter(_hub.send_sync)
    except Exception:
        pass
    # 公告栏启动 + 已读回调
    try:
        if _bulletin_controller:
            _bulletin_controller.set_on_read_callback(
                lambda aid: _announce_module._on_bulletin_read(aid) if _announce_module else None
            )
            _bulletin_controller.start()
    except Exception:
        pass
    try:
        if _filetransfer_module:
            _filetransfer_module.set_event_reporter(_hub.send_sync)
    except Exception:
        pass
    try:
        if _p2p_relay_module:
            _p2p_relay_module.set_event_reporter(_hub.send_sync)
    except Exception:
        pass
    try:
        if _screenwatch_module:
            _screenwatch_module.set_event_reporter(_hub.send_sync)
            _screenwatch_module.set_frame_sender(_hub.send_binary_frame)
    except Exception:
        pass
    try:
        if _clientlogs_module:
            _clientlogs_module.set_event_reporter(_hub.send_sync)
    except Exception:
        pass

    # 注册消息处理器（通过 hub 注册：以后新加入的 local 连接器会自动获得同样的处理器）
    _hub.register_handler("command", _handle_command)
    _hub.register_handler("sync", _handle_sync)
    _hub.register_handler("heartbeat_ack", _handle_heartbeat_ack)

    # 屏幕广播二进制帧 (H.264) 路由
    if _screenbroadcast_module is not None:
        try:
            _screenbroadcast_module.set_connector(_hub)
            _hub.register_binary_frame_handler(
                "screenbroadcast", _screenbroadcast_module.handle_binary_frame,
            )
        except Exception as _bf_err:
            print(f"[WARN] 屏幕广播 binary frame handler 注册失败: {_bf_err}")

    # 屏幕广播 WebRTC 接收端: 注入 hub 用于 WS 信令
    if _screenbroadcast_webrtc_module is not None:
        try:
            _screenbroadcast_webrtc_module.set_connector(_hub)
        except Exception as _sbwr_err:
            print(f"[WARN] 屏幕广播 WebRTC 接收模块 set_connector 失败: {_sbwr_err}")

    # 屏幕广播发布端: 注入 hub 用于 WS 信令
    if _screenbroadcast_publish_module is not None:
        try:
            _screenbroadcast_publish_module.set_connector(_hub)
        except Exception as _sbp_err:
            print(f"[WARN] 屏幕广播发布模块 set_connector 失败: {_sbp_err}")

    # 周期性状态上报（可通过 client_config.yaml 的 server.status_report_interval 控制）
    # 通过 hub 注册：local 连接器加入时会自动获得同样的 provider
    try:
        # 前台窗口（学生当前开着什么程序）——纯被动采集，随周期上报
        if _enabled("foreground"):
            try:
                from client.foreground_probe import get_foreground_status as _get_foreground_status
                _hub.register_status_provider("foreground", _get_foreground_status)
            except Exception as _fg_err:
                print(f"[WARN] 前台窗口采集 provider 注册失败: {_fg_err}")
        if _enabled("netguard") and _netguard_module:
            _hub.register_status_provider("netguard", _netguard_module.get_status)
        if _enabled("classroom") and _classroom_module:
            _hub.register_origin_status_provider("classroom", _classroom_module.get_status_for_origin)
        if _enabled("message") and _message_module:
            # 消息窗口打开数：周期上报 + 开/关即时推送（服务端据此显示"关闭消息窗口"入口）
            _hub.register_status_provider("message", _message_module.get_status)
            _message_module.set_status_reporter(
                lambda st: _hub.report_status("message", st)
            )
        if not _using_native_gateway:
            _hub.register_status_provider("screenwatch", _screenwatch_module.get_status)
        from client.platform_caps import capabilities as _platform_caps
        _hub.register_status_provider("platform", _platform_caps)
        try:
            from client.student_ui_host import get_native_ui_status as _get_native_ui_status
            _hub.register_status_provider("native_ui", lambda: _get_native_ui_status(config))
        except Exception as _nui_err:
            print(f"[WARN] native_ui 状态上报 provider 注册失败: {_nui_err}")
        if _enabled("filetransfer") and _filetransfer_module:
            _hub.register_status_provider("filetransfer", _filetransfer_module.get_status)
        if _p2p_relay_module:
            _hub.register_status_provider("p2p_relay", _p2p_relay_module.get_status)
        if _enabled("filemanager") and _filemanager_module:
            _hub.register_status_provider("filemanager", _filemanager_module.get_status)
        if not _using_native_gateway:
            if _remotedesktop_webrtc_module:
                _hub.register_status_provider("remotedesktop_webrtc", _remotedesktop_webrtc_module.get_status)
            if _remotedesktop_vnc_module:
                _hub.register_status_provider("remotedesktop_vnc", _remotedesktop_vnc_module.get_status)
        if _enabled("screenbroadcast") and _screenbroadcast_module:
            _hub.register_status_provider("screenbroadcast", _screenbroadcast_module.get_status)
        if _screenbroadcast_webrtc_module:
            _hub.register_status_provider("screenbroadcast_webrtc", _screenbroadcast_webrtc_module.get_status)
        if _screenbroadcast_publish_module:
            _hub.register_status_provider("screenbroadcast_publish", _screenbroadcast_publish_module.get_status)
        # 功能互斥锁状态：服务端可据此在 WebUI 上显示"被本地端占用"
        try:
            from client.feature_lock import get_lock as _get_flock
            _hub.register_status_provider(
                "feature_lock",
                lambda: {"locks": _get_flock().snapshot()},
            )
            # 锁状态变化时主动上报
            _get_flock().set_on_change(
                lambda snap: _hub.report_status("feature_lock", {"locks": snap})
            )
        except Exception:
            pass
    except Exception:
        pass

    # 状态回调（通过 hub 设置：自动应用到所有 connector）
    _hub.set_on_connected(_on_connected)
    _hub.set_on_error(_on_error)
    # disconnected 需要按 origin 区分以释放对应的功能锁，
    # 直接覆盖到具体 connector 上（hub 的 set_on_disconnected 会广播到所有，不区分来源）
    _connector.on_disconnected = lambda: _on_origin_disconnected("remote")

    _connector.start()
    print(f"正在连接服务端: {config.server.url}")

    # 启动局域网发现扫描器（持续扫描本地老师机，扫到后建立第二条连接）
    # 启用 Session 0 网关时，局域网发现由 classroom_service.exe 常驻执行并通过管道回调
    global _discovery_scanner
    if not _using_native_gateway and getattr(config, "discovery", None) and getattr(config.discovery, "enabled", True):
        try:
            _discovery_scanner = DiscoveryScanner(
                secret_key=config.server.secret_key,
                port=int(getattr(config.discovery, "port", 8079) or 8079),
                interval_sec=float(getattr(config.discovery, "interval_sec", 5.0) or 5.0),
                response_wait_sec=float(getattr(config.discovery, "response_wait_sec", 1.5) or 1.5),
                on_found=_on_local_server_discovered,
                is_connected=lambda: bool(_local_connector and _local_connector.connected),
            )
            _discovery_scanner.start()
        except Exception as _e:
            print(f"[WARN] 启动局域网发现扫描器失败: {_e}")

    # 系统托盘
    global _system_tray
    if _enabled("system_tray") and sys.platform == "win32" and _system_tray is None:
        try:
            from client.system_tray import SystemTrayController
            _system_tray = SystemTrayController()
            _system_tray.start()
        except Exception as _e:
            print(f"[WARN] 系统托盘启动失败: {_e}")


# 不会阻塞事件循环的模块（GUI 流式传输、纯内存操作等），可安全在事件循环内直接调用
_NON_BLOCKING_MODULES = {
    "screenwatch",          # 截屏帧回调，纯内存
    "screenbroadcast",      # 接收广播帧，GUI 操作在独立线程
    "screenbroadcast_webrtc",  # WebRTC 接收，aiortc 自带事件循环 + GUI 在独立线程
    "screenbroadcast_publish",  # WebRTC 发布，aiortc 事件循环在独立线程
    "remotedesktop_webrtc", # WebRTC 信令，不涉及子进程
    "remotedesktop_vnc",    # VNC 信令
    "announce",             # 弹窗在独立线程
    "message",              # 弹窗在独立线程
}


def _handle_reset_device_id(cmd_data: dict) -> dict:
    """服务端判定本机 device_id 与另一台在线设备冲突 → 删除缓存并重启进程。

    删文件后由 watchdog/nssm 拉起主进程,重连时 get_device_id() 重新计算;
    由于当前 hostname / MAC 与"冒名那位"不同(否则服务端也检测不出冲突),
    重算结果一定与旧 id 不同,从而拿到独立的新 id。
    """
    import os as _os
    import threading as _threading
    import time as _time
    from client.config import reset_device_id_file

    reason = str((cmd_data or {}).get("reason", "") or "").strip() or "server requested reset"
    logger.warning("[SYSTEM] server requested device_id reset: %s", reason)
    try:
        reset_device_id_file()
    except Exception as e:
        logger.exception("[SYSTEM] failed to delete device_id file: %s", e)
        return {"ok": False, "error": f"delete device_id failed: {e}"}

    def _delayed_exit():
        # 留一点时间把 ack 写回 ws,再退出让 watchdog 拉起
        _time.sleep(1.5)
        logger.warning("[SYSTEM] exiting to restart with fresh device_id")
        _os._exit(0)

    t = _threading.Thread(target=_delayed_exit, name="device-id-reset-exit", daemon=True)
    t.start()
    return {"ok": True, "message": "device_id reset, exiting for restart"}


def _notify_checkin_identified(sid: str, sname: str = "", class_name: str = "",
                               origin: str = "") -> None:
    """学生身份确认（自签到 / 教师指定 / 重连同步）→ 同步到公告模块。"""
    sid = str(sid or "").strip()
    sname = str(sname or "").strip()
    if not sid:
        return

    def _needs_update(mod) -> bool:
        cur_sid = str(getattr(mod, "_student_id", "") or "").strip()
        cur_active = bool(mod.is_active()) if hasattr(mod, "is_active") else bool(getattr(mod, "_active", False))
        if not cur_active or cur_sid != sid:
            return True
        if sname and not str(getattr(mod, "_student_name", "") or "").strip():
            return True
        return False

    try:
        if _announce_module and _needs_update(_announce_module):
            _announce_module.set_checkin_state(True, sid, sname)
    except Exception:
        logger.debug("checkin fanout failed for announce", exc_info=True)


def _notify_signout_cleanup() -> None:
    """学生登出（下课 / 教师解绑・移除签到）→ 公告模块清退。"""
    if _announce_module is not None:
        try:
            _announce_module.set_checkin_state(False)
        except Exception:
            logger.exception("signout cleanup failed for %s", type(_announce_module).__name__)


async def _handle_command(data: dict) -> dict:
    """Handle command request.

    除 _NON_BLOCKING_MODULES 外，
    所有模块的 handle_command 统一放到线程池执行，避免阻塞事件循环导致心跳超时。
    """
    module = data.get("module", "")
    action = data.get("action", "")
    cmd_data = data.get("data", {})
    origin = data.get("__origin__", "remote")
    # 把 origin 透传给模块(模块通过 cmd_data.get("__origin__") 读取以选择 remote/local HTTP 基址)
    if isinstance(cmd_data, dict):
        cmd_data = dict(cmd_data)
        cmd_data['__origin__'] = origin
        cmd_data['__binding__'] = data.get('__binding__')
        cmd_data.pop('__channel__', None)
    logger.info("[CMD] received: module=%s action=%s origin=%s data=%s", module, action, origin, cmd_data)

    # === 系统维护命令: 服务端检测到本机 device_id 与别的机器冲突(镜像克隆场景)
    if module == "system" and action == "reset_device_id":
        return _handle_reset_device_id(cmd_data)

    # === 社区版模块白名单校验 ===
    from client.license_guard import is_allowed as _lic_allowed, reject_response as _lic_reject
    if not _lic_allowed(module, action):
        return _lic_reject(module, action)

    # === 功能互斥锁（remote/local 双连接共存防冲突） ===
    from client.feature_lock import get_lock as _get_flock, lookup as _flock_lookup, reject_response as _flock_reject
    feat, kind = _flock_lookup(module, action)
    if feat is not None and kind == "acquire":
        flock = _get_flock()
        if origin == "local":
            # 本地端有抢占权
            ok, prev = flock.force_acquire(feat, "local")
            if prev and prev != "local":
                logger.info("[LOCK] %s preempted by local (was %s)", feat, prev)
        else:
            ok, owner = flock.try_acquire(feat, origin)
            if not ok:
                logger.warning("[LOCK] %s denied for %s (held by %s)", feat, origin, owner)
                return _flock_reject(feat, owner or "unknown")

    # --- 查找目标模块实例 ---
    _MODULE_MAP = {
        "netguard": _netguard_module,
        "announce": _announce_module,
        "message": _message_module,
        "classroom": _classroom_module,
        "screenwatch": _screenwatch_module,
        "filetransfer": _filetransfer_module,
        "p2p_relay": _p2p_relay_module,
        "filemanager": _filemanager_module,
        "remotedesktop_webrtc": _remotedesktop_webrtc_module,
        "remotedesktop_vnc": _remotedesktop_vnc_module,
        "screenbroadcast": _screenbroadcast_module,
        "screenbroadcast_webrtc": _screenbroadcast_webrtc_module,
        "screenbroadcast_publish": _screenbroadcast_publish_module,
        "clientlogs": _clientlogs_module,
        "sysctl": _sysctl_module,
    }

    try:
        mod_instance = _MODULE_MAP.get(module)
        if mod_instance is None:
            logger.warning("[CMD] unknown module: %s", module)
            return {"ok": False, "error": f"Unknown module: {module}"}

        # 不阻塞的模块直接调用
        if module in _NON_BLOCKING_MODULES:
            result = mod_instance.handle_command(action, cmd_data)
            logger.info("[CMD] result: module=%s action=%s => %s", module, action, result)
        else:
            # 其余模块（含子进程调用、文件/网络 I/O）放线程池执行
            result = await asyncio.to_thread(mod_instance.handle_command, action, cmd_data)
            logger.info("[CMD] result: module=%s action=%s => %s", module, action, result)

        # 签到状态变化 → 同步到公告模块（控制已读按钮显示）
        if module == "classroom" and not (isinstance(result, dict) and result.get("identity_rejected")):
            try:
                if action == "class_checkin_assigned":
                    s_id = str(cmd_data.get("student_id", "") or "").strip()
                    s_name = str(cmd_data.get("student_name", "") or "").strip()
                    s_class = str(cmd_data.get("class_name", "") or "").strip()
                    _notify_checkin_identified(s_id, s_name, s_class, origin=origin)
                elif action in ("class_session_close", "class_checkin_unbound"):
                    _notify_signout_cleanup()
            except Exception:
                pass

        return result
    finally:
        # release 类动作：执行完成后释放锁（无论 ok 与否，避免泄漏）
        if feat is not None and kind == "release":
            from client.feature_lock import get_lock as _get_flock2
            _get_flock2().release(feat, origin)


_policy_pull_seen_versions: dict = {}


def _handle_heartbeat_ack(data: dict) -> None:
    """心跳回包附带服务端各管控域版本号：检测到漂移时由客户端主动 pull 自愈。"""
    if not isinstance(data, dict):
        return
    versions = data.get("policy_versions")
    if not isinstance(versions, dict) or not versions:
        return
    origin = str(data.get("__origin__", "remote") or "remote")
    if _hub is None:
        return

    drifted: list = []
    mod_map = {
        "netguard": _netguard_module,
        "app_policy": _classroom_module,
        "filemanager": _filemanager_module,
    }
    for domain, srv_ver in versions.items():
        srv_ver_s = str(srv_ver or "").strip()
        if not srv_ver_s or domain not in mod_map:
            continue
        key = (origin, domain)
        # 仅当本连接上看到的 server 版本变化（或模块本地已应用版本与 server 不一致且尚未请求过该版本）时触发一次 pull
        mod = mod_map.get(domain)
        local_ver = ""
        if mod is not None and hasattr(mod, "get_applied_version"):
            try:
                local_ver = str(mod.get_applied_version() or "").strip()
            except Exception:
                local_ver = ""
        if _policy_pull_seen_versions.get(key) != srv_ver_s:
            _policy_pull_seen_versions[key] = srv_ver_s
            if local_ver != srv_ver_s:
                drifted.append(domain)

    if drifted:
        try:
            conn = _hub.get_by_origin(origin)
            if conn is not None:
                conn.send_sync({
                    "type": "event",
                    "module": "sync",
                    "action": "pull",
                    "data": {"domains": drifted},
                })
        except Exception:
            pass


async def _handle_sync(data: dict) -> dict:
    """处理同步请求

    sync handler 可能涉及子进程/注册表/文件操作（如 syspolicy bcdedit、uwf uwfmgr），
    统一放线程池执行，避免阻塞心跳。
    """
    module = data.get("module", "")
    action = data.get("action", "")
    sync_data = data.get("data", {})
    origin = data.get("__origin__", "remote")
    if isinstance(sync_data, dict):
        sync_data = dict(sync_data)
        sync_data['__origin__'] = origin
        sync_data['__binding__'] = data.get('__binding__')
        sync_data.pop('__channel__', None)

    from client.license_guard import is_allowed as _lic_allowed, reject_response as _lic_reject
    if not _lic_allowed(module, action):
        return _lic_reject(module, action)

    _SYNC_MODULE_MAP = {
        "netguard": _netguard_module,
        "announce": _announce_module,
        "classroom": _classroom_module,
        "filemanager": _filemanager_module,
        "p2p_relay": _p2p_relay_module,
        "clientlogs": _clientlogs_module,
    }

    mod_instance = _SYNC_MODULE_MAP.get(module)
    if mod_instance is None:
        return {"ok": False, "error": f"Unknown module: {module}"}

    return await asyncio.to_thread(mod_instance.handle_sync, action, sync_data)

def _on_connected():
    print("已连接服务端")
    # 连接后立即上报状态
    if _connector and _netguard_module:
        _connector.report_status("netguard", _netguard_module.get_status())
    if _connector and _classroom_module:
        _connector.report_status("classroom", _classroom_module.get_status())
    if _connector and _screenwatch_module and not _using_native_gateway:
        _connector.report_status("screenwatch", _screenwatch_module.get_status())
    if _connector and _filetransfer_module:
        _connector.report_status("filetransfer", _filetransfer_module.get_status())
    if _connector and _filemanager_module:
        _connector.report_status("filemanager", _filemanager_module.get_status())
    if _using_native_gateway and _hub:
        try:
            _hub.send_sync({"type": "event", "module": "system", "action": "worker_ready", "data": {}})
        except Exception:
            pass


def _on_disconnected():
    print("与服务端断开连接，正在重连...")
    # 断线时停止屏幕监看流
    try:
        if _screenwatch_module:
            _screenwatch_module.stop()
    except Exception:
        pass


def _on_error(error: str):
    print(f"连接错误: {error}")


def _on_origin_disconnected(origin: str):
    """某条连接断开 → 释放该 origin 持有的全部功能锁，避免锁泄漏。"""
    print(f"连接断开: origin={origin}")
    try:
        from client.feature_lock import get_lock
        released = get_lock().release_all(origin)
        if released:
            print(f"[LOCK] {origin} 断开释放: {released}")
    except Exception:
        pass
    # 兼容旧的 _on_disconnected 行为
    try:
        _on_disconnected()
    except Exception:
        pass


def _notify_modules_local_http_base(new_url: str) -> None:
    """通知所有出站 HTTP 模块本地老师机服务端地址。"""
    for _mod in (_filetransfer_module, _filemanager_module, _clientlogs_module,
                 _screenbroadcast_module, _classroom_module):
        if _mod and hasattr(_mod, "set_local_http_base"):
            try:
                _mod.set_local_http_base(new_url)
            except Exception:
                pass


def _on_gateway_local_discovered(new_url: str) -> None:
    """Session 0 网关发现本地老师机时，把 local 逻辑连接器挂入 _hub 并更新 HTTP 基址。"""
    global _local_connector, _hub, _gateway_client
    if not new_url or _hub is None or _gateway_client is None:
        return
    try:
        lc = _gateway_client.get_or_create_local_connector(new_url)
        if _local_connector is None:
            _hub.add(lc)
            lc.on_disconnected = lambda: _on_origin_disconnected("local")
            _local_connector = lc
        _notify_modules_local_http_base(new_url)
    except Exception as exc:
        print(f"[WARN] 注册网关本地连接器失败: {exc}")


def _on_local_server_discovered(info: dict):
    """局域网扫描器发现本地老师机后的回调（在扫描线程中调用）。

    info: {host, port, scheme, server_id, url, ...}
    行为：
      - 第一次发现：实例化 _local_connector 加入 hub 并 start
      - 已存在但 URL 变化：热更新 _local_connector 的 url_override 触发重连
    """
    global _local_connector, _hub
    if _hub is None:
        return
    new_url = info.get("url", "")
    if not new_url:
        return
    try:
        if _local_connector is None:
            print(f"[discovery] 发现本地老师机，建立本地连接: {new_url}")
            lc = ServerConnector(url_override=new_url, origin="local", headless=_headless_mode)
            if _comm_secret:
                lc.set_comm_secret(_comm_secret)
            _hub.add(lc)
            # 覆盖 disconnected 以注入 origin（hub.add 会先用 hub 的 cb 覆盖一次，这里再覆盖）
            lc.on_disconnected = lambda: _on_origin_disconnected("local")
            _local_connector = lc
            lc.start()
        else:
            # 已有本地连接：若 URL 变化则热切换
            if getattr(_local_connector, "_url_override", None) != new_url:
                print(f"[discovery] 本地服务端地址变化，切换到: {new_url}")
                _local_connector.update_url_override(new_url)
        # 通知各模块本地服务端的 HTTP 地址，供 HTTP 请求时选择正确的服务端
        _notify_modules_local_http_base(new_url)
    except Exception as exc:
        print(f"[WARN] 创建本地连接失败: {exc}")
        raise  # Let discovery retry instead of accepting a failed callback.


def stop_server_connection():
    """Stop server connection."""
    global _connector, _local_connector, _discovery_scanner, _hub
    global _system_tray
    if _system_tray is not None:
        try:
            _system_tray.stop()
        except Exception:
            pass
        _system_tray = None
    if _filemanager_module is not None:
        try:
            _filemanager_module.stop()
        except Exception:
            pass
    if _discovery_scanner:
        try:
            _discovery_scanner.stop()
        except Exception:
            pass
        _discovery_scanner = None
    if _hub:
        try:
            _hub.stop_all()
        except Exception:
            pass
        _hub = None
    if _connector:
        _connector.stop()
        _connector = None
    if _local_connector:
        try:
            _local_connector.stop()
        except Exception:
            pass
        _local_connector = None


# ===== 主入口 =====


def _cleanup_netguard() -> None:
    """进程退出时: 关闭 netguard 运行时, 恢复系统 DNS。"""
    try:
        from netguard.runtime import get_runtime
        get_runtime().stop()
    except Exception:
        pass


atexit.register(_cleanup_netguard)
atexit.register(stop_server_connection)


def _headless_user_present_watch():
    """headless 模式:控制台会话一旦有用户登录就让位退出。仅 Windows 实现;
    Linux 的会话切换让位在 systemd 会话跟随任务中处理(Phase 1 后)。"""
    import time as _t
    if sys.platform != "win32":
        return
    import ctypes
    from watchdog import _is_user_logged_in
    while True:
        try:
            session = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId()
            if _is_user_logged_in(session):
                logger.warning("[headless] 检测到用户登录,headless 让位退出")
                os._exit(0)
        except Exception:
            logger.debug("[headless] user-present 探测失败", exc_info=True)
        _t.sleep(2.0)


def main(headless: bool = False):
    """主入口：初始化服务端连接，阻塞直至进程退出。"""
    init_server_connection(headless=headless)
    if headless:
        threading.Thread(target=_headless_user_present_watch,
                         name="headless-user-watch", daemon=True).start()
    # 主线程在此阻塞；各子模块已在独立线程中运行
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    # 0. 单实例保护(跨平台):Windows 命名互斥体 / Linux flock
    from client.single_instance import acquire as _acquire_instance
    _HEADLESS = "--headless" in sys.argv
    _inst_name = (
        "ClassroomControlClientHeadless_SingleInstance" if _HEADLESS
        else "ClassroomControlClient_SingleInstance"
    )
    _instance_handle = _acquire_instance(_inst_name)
    if _instance_handle is None:
        print(f"[单实例] 已有同模式进程在运行，本实例退出 (PID={os.getpid()}, headless={_HEADLESS})")
        sys.exit(0)
    print(f"[单实例] 实例锁已获取 (PID={os.getpid()}, headless={_HEADLESS})")

    # 0.5 进程级活性心跳:watchdog 借心跳文件在进程外检测「进程活着但整体冻死」
    # (2026-07-14 事故:跨线程死锁使全部 Python 线程停摆,GUI 假死哨兵一并冻结,
    # 只有进程外能自愈)。必须在拿到实例锁**之后**才启动——注定退出的重复实例若在
    # import 期就写心跳,会用自己的 pid 覆盖 client_alive.hb,而冻结的主实例永远
    # 无法再写回,watchdog 的冻结检测从此对不上 pid 被永久屏蔽。见 client/liveness.py。
    try:
        from client.liveness import start_liveness_heartbeat as _start_liveness_hb
        _start_liveness_hb()
    except Exception as _lv_err:
        print(f"[WARN] 活性心跳启动失败: {_lv_err}", file=sys.stderr)

    # 1. 启用进程自保护（修改 DACL，阻止普通用户终止本进程）
    try:
        if sys.platform != "win32":
            print("[保护] 非 Windows，跳过进程 DACL 保护")
        else:
            from client.process_protect import protect_current_process, hide_from_tasklist
            if protect_current_process():
                print("[保护] 进程 DACL 保护已启用")
            else:
                print("[保护] 进程 DACL 保护启用失败（可能非管理员运行）")
            hide_from_tasklist()
    except Exception as _e:
        print(f"[保护] 进程保护模块加载失败: {_e}")

    if not _HEADLESS:
        # 2. 恢复 watchdog 守护
        try:
            from watchdog import resume_watchdog
            resume_watchdog()
        except Exception:
            pass

        # 3. 确保守护进程在运行（双进程互保）
        try:
            from watchdog import start_watchdog_from_main
            _wpid = start_watchdog_from_main()
            if _wpid:
                print(f"[守护] watchdog 进程已运行: PID={_wpid}")
        except Exception as _e:
            print(f"[守护] watchdog 启动失败: {_e}")

    # 3b. 持续监控 watchdog：被「干净 sc stop」或「同时杀光」后，由 main(持 SYSTEM
    #     token)在数秒内 sc start 服务/兜底 spawn。补 watchdog 单向互保的缺口。
    def _watchdog_monitor_loop():
        import time as _t
        from watchdog import ensure_watchdog_running as _ensure

        while True:
            try:
                _ensure()
            except Exception:
                import logging as _logging
                _logging.getLogger("watchdog").debug(
                    "watchdog 监控循环异常", exc_info=True
                )
            _t.sleep(5)

    if not _HEADLESS:
        try:
            threading.Thread(
                target=_watchdog_monitor_loop, name="watchdog-monitor", daemon=True
            ).start()
            print("[守护] watchdog 持续监控线程已启动")
        except Exception as _e:
            print(f"[守护] watchdog 监控线程启动失败: {_e}")

    try:
        main(headless=_HEADLESS)
    except Exception as _e:
        import traceback
        print(f"[FATAL] 客户端主循环异常退出: {_e}")
        traceback.print_exc()
        sys.exit(1)

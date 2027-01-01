"""学生端配置"""
import json
import os
import logging
import socket
import sys
import platform
from pathlib import Path
from typing import Optional
from dataclasses import dataclass, field, fields

import yaml

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "client_config.yaml"


@dataclass
class LogConfig:
    level: str = "INFO"
    # `file` 已废弃（历史遗留）：新版日志一律写入
    # {PROGRAMDATA}/ClassroomControl/client/modules/<module>.log + client-all.log。
    # 保留字段仅为向后兼容旧 YAML，不再被读取。
    file: str = "client-connector.log"
    max_bytes: int = 2_000_000
    backup_count: int = 3
    # 按模块覆盖：key 为短名（例如 "netguard"、"filetransfer"），value 允许 level/max_bytes/backup_count
    modules: dict = field(default_factory=dict)


@dataclass
class ServerConfig:
    url: str = "ws://127.0.0.1:8080/ws/client"
    secret_key: str = ""
    reconnect_interval: int = 5
    heartbeat_interval: int = 30
    reconnect_backoff_base: float = 1.0
    reconnect_backoff_factor: float = 2.0
    reconnect_backoff_max: float = 30.0
    reconnect_backoff_jitter: float = 0.2
    reconnect_max_attempts: int = 0
    outbox_max_messages: int = 200
    status_report_interval: int = 60


@dataclass
class AnnounceConfig:
    title_max_length: int = 100
    message_max_length: int = 2000
    board_enabled: bool = True
    board_width_ratio: float = 0.27
    board_position: str = "right"


@dataclass
class ClassroomLockConfig:
    enabled: bool = True
    overlay_message: str = "课堂已锁屏，请等待老师解锁"
    topmost: bool = True
    unlock_token: str = ""


@dataclass
class ClassroomProcessPolicyConfig:
    enabled: bool = True
    execution_timeout_sec: int = 8
    start_verify_wait_sec: float = 1.0
    max_items: int = 200
    guardian_enabled: bool = False
    guardian_interval_sec: float = 5.0


@dataclass
class ClassroomInteractionConfig:
    # 课堂互动（点名/抢答/投票）
    enabled: bool = True
    # 弹窗 GUI（推荐）：收到互动命令后弹出窗口供学生响应
    popup_enabled: bool = True
    popup_topmost: bool = True
    popup_auto_close_sec: float = 0.0

    # 兼容旧字段（已弃用）：不再自动打开本地 Web UI
    auto_open_ui: bool = False
    ui_url: str = ""


@dataclass
class ScreenWatchClientConfig:
    enabled: bool = True
    # 采集命令超时（秒）——仅用于单次截图
    capture_timeout_sec: float = 4.0
    # 流式推送默认参数
    default_width: int = 320
    default_height: int = 180
    default_quality: int = 45
    default_fps: float = 1.0
    # 流式推送上限
    max_width: int = 1920
    max_height: int = 1080
    max_quality: int = 90
    max_fps: float = 5.0
    # 高清单次截图上限（点击放大用）
    highres_max_width: int = 1920
    highres_max_height: int = 1080
    highres_max_quality: int = 90


@dataclass
class FileTransferClientConfig:
    enabled: bool = True
    # 下发文件保存目录（相对 BASE_DIR 或绝对路径，或 desktop/documents/downloads_system 等预设）
    download_dir: str = "desktop"
    # 作业回收目录：回收时将该目录打包上传（相对 BASE_DIR 或绝对路径，或 desktop/documents 等预设）
    homework_dir: str = "desktop"
    # 临时目录：用于生成 zip/下载临时文件（相对 BASE_DIR 或绝对路径）
    temp_dir: str = field(default_factory=lambda: str(Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "ClassroomControl" / "client" / "filetransfer"))
    # HTTP 超时（秒）
    http_timeout_sec: float = 30.0
    # 分片大小（字节）：用于作业回收上传（断点续传 + 重试）
    chunk_size_bytes: int = 1 * 1024 * 1024
    # 重试策略
    download_retry_attempts: int = 3
    upload_retry_attempts: int = 3
    retry_backoff_base_sec: float = 1.0
    retry_backoff_factor: float = 2.0
    retry_backoff_jitter: float = 0.2
    # 下载/上传大小上限（字节）
    max_download_bytes: int = 50 * 1024 * 1024
    # 作业回收上传上限：0 = 不限制，交给服务端 max_submission_file_bytes 把关
    #（客户端不应比服务端更严；回收整个作业目录很容易超过几十 MB）
    max_upload_bytes: int = 0


@dataclass
class FileManagerConfig:
    # 是否启用文件管理功能
    enabled: bool = True
    # 访问模式：full（全盘，需配置 blocked_paths）或 restricted（白名单）
    access_mode: str = "full"
    # 禁止访问的路径（全盘模式下生效，支持环境变量）
    blocked_paths: list[str] = field(default_factory=lambda: [
        "%USERPROFILE%/AppData",
    ])
    # 受限模式下的允许目录（支持环境变量）
    allowed_roots: list[str] = field(default_factory=lambda: [
        "%USERPROFILE%/Documents",
        "%USERPROFILE%/Desktop",
        "%USERPROFILE%/Downloads",
    ])
    # 每页最大条目数
    max_entries_per_page: int = 100


@dataclass
class RemoteDesktopConfig:
    enabled: bool = True
    # WebRTC 设置
    webrtc_enabled: bool = True
    webrtc_max_fps: int = 30
    webrtc_max_width: int = 1920
    webrtc_max_height: int = 1080
    webrtc_audio_enabled: bool = True
    webrtc_hw_encode: str = "auto"
    webrtc_use_native_capture: bool = True
    # VNC-over-WebSocket 设置
    vnc_enabled: bool = True
    vnc_max_fps: int = 15
    vnc_jpeg_quality: int = 60
    vnc_max_width: int = 1920
    vnc_max_height: int = 1080
    vnc_use_native_capture: bool = True
    # 输入控制
    input_enabled: bool = True


@dataclass
class DiscoveryConfig:
    """局域网自动发现本地老师机的配置。"""
    enabled: bool = True
    # 额外 UDP 广播目标端口；同时始终探测固定入口 8079
    port: int = 8079
    # 广播间隔（秒），扫到也持续广播以便老师机切换 IP 时及时跟进
    interval_sec: float = 5.0
    # 单次广播发出后等待应答的时间
    response_wait_sec: float = 1.5


@dataclass
class NativeEngineConfig:
    """Feature flags for Plan A -> Plan B native C++ engines & WebView2 UI host."""
    ui_webview_enabled: bool = True
    media_renderer_enabled: bool = True
    media_capture_enabled: bool = True
    xfer_engine_enabled: bool = True
    xfer_max_concurrent: int = 3
    p2p_relay_max_peers: int = 16
    netguard_engine_enabled: bool = True
    netguard_strict_browser_wfp: bool = False


@dataclass
class ClientConfig:
    server: ServerConfig = field(default_factory=ServerConfig)
    log: LogConfig = field(default_factory=LogConfig)
    announce: AnnounceConfig = field(default_factory=AnnounceConfig)
    classroom_lock: ClassroomLockConfig = field(default_factory=ClassroomLockConfig)
    classroom_process_policy: ClassroomProcessPolicyConfig = field(default_factory=ClassroomProcessPolicyConfig)
    classroom_interaction: ClassroomInteractionConfig = field(default_factory=ClassroomInteractionConfig)
    screenwatch: ScreenWatchClientConfig = field(default_factory=ScreenWatchClientConfig)
    filetransfer: FileTransferClientConfig = field(default_factory=FileTransferClientConfig)
    filemanager: FileManagerConfig = field(default_factory=FileManagerConfig)
    remotedesktop: RemoteDesktopConfig = field(default_factory=RemoteDesktopConfig)
    discovery: DiscoveryConfig = field(default_factory=DiscoveryConfig)
    native: NativeEngineConfig = field(default_factory=NativeEngineConfig)
    device_id: str = ""
    device_name: str = ""


_config: Optional[ClientConfig] = None
# 上一次 load_config() 记录的配置问题（未知键 / 段解析失败 / 顶层解析失败）；
# 无问题为 None。镜像服务端 server/config.py::get_config_load_error()。
_config_load_error: Optional[str] = None


def _read_machine_guid() -> str:
    """读取 Windows ``HKLM\\SOFTWARE\\Microsoft\\Cryptography\\MachineGuid``。

    这个值在 Windows 安装 / sysprep 时生成，正规部署流程里每台机器唯一，
    是识别"不同物理机"的首选 Windows 本地身份源。读取失败或非 Windows
    返回空串，由上层回落到 MAC+hostname。
    """
    if sys.platform != "win32":
        return ""
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
            0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            value, _ = winreg.QueryValueEx(key, "MachineGuid")
            return str(value).strip()
    except Exception:
        return ""


def _compute_device_id() -> str:
    """根据 MachineGuid + 主机名 + MAC 计算设备 ID（内部辅助）。

    老算法只用 ``MAC + hostname``，对"系统镜像克隆到多台学生机"完全
    无防御：克隆后 MAC（VM/虚拟交换机）和 hostname 都可能相同，算出
    的 device_id 一致，多台学生机抢同一条 ws 连接把对方踢下线。

    改用三源混合：
    - ``MachineGuid``：最稳定，sysprep 后必然不同
    - ``hostname``：第二道防线，克隆后手动改名也能区分
    - ``uuid.getnode()`` (MAC)：兜底
    """
    import hashlib
    import uuid

    mac = uuid.getnode()
    hostname = socket.gethostname()
    machine_guid = _read_machine_guid()
    unique = f"{machine_guid}|{hostname}|{mac}"
    return hashlib.md5(unique.encode()).hexdigest()[:16]


# 持久化 device_id 的文件路径
_DEVICE_ID_FILE = Path(r"C:\ProgramData\NetGuard\device_id")


def get_device_id() -> str:
    """获取设备唯一标识（首次生成后持久化到本地文件）。

    文件格式从 v2 起为 JSON：``{"device_id": "...", "machine_guid": "..."}``。
    老版本纯文本文件在升级时会**就地迁移**——保留原 id，仅追加当前
    MachineGuid 作为指纹，不影响服务端已有的设备关联。

    读取流程：
    1. JSON 格式 + machine_guid 匹配 → 直接返回缓存 id（正常路径）
    2. JSON 格式 + machine_guid 不匹配 → 磁盘被克隆到其他机器，重新算 id
    3. 老版纯文本 → 保留旧 id，补写 machine_guid 升级为 JSON（无感迁移）
    4. 文件不存在 → 首次安装，用新算法生成
    """
    current_mg = _read_machine_guid()

    # 1. 尝试读取持久化数据
    try:
        if _DEVICE_ID_FILE.exists():
            raw = _DEVICE_ID_FILE.read_text(encoding="utf-8").strip()
            if raw:
                try:
                    data = json.loads(raw)
                    saved_id = str(data.get("device_id", "") or "").strip()
                    saved_mg = str(data.get("machine_guid", "") or "").strip()
                    if saved_id and saved_mg == current_mg:
                        # 指纹匹配 → 缓存有效
                        return saved_id
                    # 指纹不匹配 → 克隆场景，走到下面重新生成
                except (json.JSONDecodeError, ValueError):
                    # ── 老版本纯文本格式：就地迁移 ──
                    # 保留旧 id 不变，仅在旁边盖上当前 MachineGuid 作为戳，
                    # 这样：
                    #   - 原机器：id 不变，服务端关联不断
                    #   - 将来被克隆到别的机器：MachineGuid 不同 → 触发重算
                    legacy_id = raw
                    _write_device_id_file(legacy_id, current_mg)
                    return legacy_id
    except Exception:
        pass

    # 2. 首次安装 或 克隆场景：用新算法计算
    new_id = _compute_device_id()
    _write_device_id_file(new_id, current_mg)
    return new_id


def _write_device_id_file(device_id: str, machine_guid: str) -> None:
    """将 device_id + machine_guid 写入持久化文件（JSON 格式）。"""
    try:
        _DEVICE_ID_FILE.parent.mkdir(parents=True, exist_ok=True)
        _DEVICE_ID_FILE.write_text(
            json.dumps(
                {"device_id": device_id, "machine_guid": machine_guid},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    except Exception:
        pass


def reset_device_id_file() -> None:
    """删除持久化 device_id 文件，使下次调用 get_device_id() 重新生成。

    仅由"服务端下发重置指令"一条路径触发，其他地方不要乱删。
    """
    try:
        if _DEVICE_ID_FILE.exists():
            _DEVICE_ID_FILE.unlink()
    except Exception:
        pass


def get_device_name() -> str:
    """获取设备名称"""
    return socket.gethostname()


def get_os_info() -> str:
    """获取系统信息"""
    return f"{platform.system()} {platform.release()}"


def get_lan_ip() -> str:
    """获取本机主网卡的局域网 IPv4。

    用 UDP socket "connect" 到一个外部地址（不会真的发包），读取内核为该路由
    选定的本地出口地址，即主网卡 IP。供服务端按网段分组 P2P 中继使用。
    失败返回空字符串（服务端会回退到 WS 连接来源 IP）。
    """
    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        return str(ip) if ip and not ip.startswith("127.") else ""
    except Exception:
        return ""
    finally:
        if s is not None:
            try:
                s.close()
            except Exception:
                pass


_WOL_VIRTUAL_NIC_MARKERS = (
    "vmware", "virtualbox", "hyper-v", "vethernet", "loopback", "tap-", "tap ",
    "wireguard", "bluetooth", "zerotier", "tailscale", "npcap", "docker", "wsl",
)
_WOL_WIRELESS_MARKERS = ("wi-fi", "wifi", "wlan", "wireless", "无线")


def get_wol_targets(max_items: int = 4) -> list:
    """收集可用于网络唤醒(WOL)的物理网卡信息,随 WS 连接上报给服务端。

    返回 ``[{"mac": "AA:BB:CC:DD:EE:FF", "ip": "192.168.1.23", "mask": "255.255.255.0"}]``,
    主网卡(与 ``get_lan_ip()`` 相同 IP)排第一,无线网卡排最后(WOL 对 Wi-Fi
    基本无效但仍上报)。任何异常返回空列表,绝不影响连接。
    """
    try:
        import psutil  # type: ignore
    except Exception:
        return []
    try:
        primary_ip = get_lan_ip()
        addrs = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
        link_family = getattr(psutil, "AF_LINK", None)
        items = []
        for nic, entries in addrs.items():
            name_l = str(nic or "").lower()
            if any(m in name_l for m in _WOL_VIRTUAL_NIC_MARKERS):
                continue
            st = stats.get(nic)
            if st is not None and not st.isup:
                continue
            mac = ""
            ipv4 = ""
            mask = ""
            for e in entries:
                if e.family == socket.AF_INET:
                    ip = str(e.address or "")
                    if ip and not ip.startswith("127.") and not ip.startswith("169.254.") and not ipv4:
                        ipv4 = ip
                        mask = str(e.netmask or "")
                elif link_family is not None and e.family == link_family:
                    mac = str(e.address or "")
            mac = mac.replace("-", ":").upper()
            hexonly = mac.replace(":", "")
            if len(hexonly) != 12 or not ipv4 or hexonly in ("000000000000", "FFFFFFFFFFFF"):
                continue
            wireless = any(m in name_l for m in _WOL_WIRELESS_MARKERS)
            rank = 0 if ipv4 == primary_ip else (2 if wireless else 1)
            items.append((rank, {"mac": mac, "ip": ipv4, "mask": mask}))
        items.sort(key=lambda x: x[0])
        seen = set()
        out = []
        for _, it in items:
            if it["mac"] in seen:
                continue
            seen.add(it["mac"])
            out.append(it)
            if len(out) >= max_items:
                break
        return out
    except Exception:
        return []


def _build_section(cls, data, name: str, errors: list):
    """从 YAML 子段构造一个配置 dataclass，容错处理未知键与构造失败。

    - 未知键（dataclass 里不存在的字段，例如从旧版 yaml 遗留 / example 未同步）
      被**丢弃**并记录，绝不让一个陌生键把整段——乃至整份配置——打回默认。
    - 该段构造仍然失败时，只回退**这一段**到默认值并记录原因，其它段不受影响。

    镜像服务端 Pydantic 的宽容行为（未知键静默忽略），但额外把"忽略了什么"
    记录到 errors 里，避免像旧版那样纯静默。
    """
    data = data or {}
    if not isinstance(data, dict):
        errors.append(f"{name}: 不是映射(mapping)，忽略并使用该段默认值")
        return cls()
    known = {f.name for f in fields(cls)}
    unknown = sorted(k for k in data if k not in known)
    filtered = {k: v for k, v in data.items() if k in known}
    try:
        obj = cls(**filtered)
    except Exception as exc:
        errors.append(f"{name}: {type(exc).__name__}: {exc} -> 使用该段默认值")
        obj = cls()
    if unknown:
        errors.append(f"{name}: 忽略未知配置项 {unknown}")
    return obj


def load_config() -> ClientConfig:
    global _config, _config_load_error
    if _config is not None:
        return _config

    _config_load_error = None

    if CONFIG_PATH.exists():
        errors: list = []
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            if not isinstance(data, dict):
                raise ValueError(f"顶层不是映射(mapping)，实际为 {type(data).__name__}")

            _config = ClientConfig(
                server=_build_section(ServerConfig, data.get("server"), "server", errors),
                log=_build_section(LogConfig, data.get("log"), "log", errors),
                announce=_build_section(AnnounceConfig, data.get("announce"), "announce", errors),
                classroom_lock=_build_section(ClassroomLockConfig, data.get("classroom_lock"), "classroom_lock", errors),
                classroom_process_policy=_build_section(ClassroomProcessPolicyConfig, data.get("classroom_process_policy"), "classroom_process_policy", errors),
                classroom_interaction=_build_section(ClassroomInteractionConfig, data.get("classroom_interaction"), "classroom_interaction", errors),
                screenwatch=_build_section(ScreenWatchClientConfig, data.get("screenwatch"), "screenwatch", errors),
                filetransfer=_build_section(FileTransferClientConfig, data.get("filetransfer"), "filetransfer", errors),
                filemanager=_build_section(FileManagerConfig, data.get("filemanager"), "filemanager", errors),
                remotedesktop=_build_section(RemoteDesktopConfig, data.get("remotedesktop"), "remotedesktop", errors),
                discovery=_build_section(DiscoveryConfig, data.get("discovery"), "discovery", errors),
                native=_build_section(NativeEngineConfig, data.get("native"), "native", errors),
                # device_id / device_name 不从 yaml 取:yaml 会被"拷贝安装目录"
                # 连同母盘的 id 一起带到每台克隆机,且 yaml 路径没有任何防克隆
                # 校验。唯一可信来源是 get_device_id()(带 machine_guid 指纹戳的
                # C:\ProgramData\NetGuard\device_id),device_name 实时取主机名。
                device_id=get_device_id(),
                device_name=get_device_name(),
            )
        except Exception as exc:
            # 顶层解析失败（YAML 语法错误 / 非映射等）——只有到这一步才退回全默认，
            # 且记录原因，不再像旧版那样静默把整份配置吞掉。
            errors.append(f"<top-level>: {type(exc).__name__}: {exc} -> 使用全部默认配置")
            _config = ClientConfig(device_id=get_device_id(), device_name=get_device_name())

        if errors:
            _config_load_error = "; ".join(errors)
            logger.warning("client_config.yaml 加载存在问题：%s", _config_load_error)
    else:
        _config = ClientConfig(device_id=get_device_id(), device_name=get_device_name())
        save_config(_config)

    return _config


def get_config_load_error() -> Optional[str]:
    """返回上一次 load_config() 记录的配置问题描述（未知键 / 段解析失败 /
    顶层解析失败）；无问题返回 None。镜像 server/config.py::get_config_load_error()。
    """
    return _config_load_error


def _section_overrides(section) -> dict:
    """返回该配置段中值 != 其 dataclass 默认值的字段（用于稀疏持久化）。

    列表/字典按值比较；无差异返回空 dict。
    """
    default = type(section)()
    return {
        f.name: getattr(section, f.name)
        for f in fields(section)
        if getattr(section, f.name) != getattr(default, f.name)
    }


def save_config(config: ClientConfig):
    """按差异持久化：server 段永远完整写出；其余段只写与默认不同的字段，
    无差异整段省略。device_id/device_name 不写（防克隆，见 load_config 注释）。

    历史上这里手写全字段字典 → 每台机器落一份厚 yaml，且手写列表易与 dataclass
    漂移。改为从 dataclass 生成，单一真相源，装机只需 server.url + secret_key。
    """
    data: dict = {
        "server": {f.name: getattr(config.server, f.name)
                   for f in fields(config.server)},
    }
    for f in fields(config):
        name = f.name
        if name in ("server", "device_id", "device_name"):
            continue
        overrides = _section_overrides(getattr(config, name))
        if overrides:
            data[name] = overrides

    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as fp:
        yaml.dump(data, fp, allow_unicode=True, default_flow_style=False)

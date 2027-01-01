"""服务端配置"""
import logging
import os
import secrets
import shutil
from pathlib import Path
from typing import Optional
from pydantic import BaseModel
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "server_config.yaml"

# 数据目录：默认位于项目根的 ./data/ 下，跨平台一致
# 旧版本曾使用 C:\ProgramData\ClassroomControl\server，启动时会自动迁移
_DEFAULT_DATA_DIR = BASE_DIR / "data"
_LEGACY_DATA_DIR = Path(os.getenv("PROGRAMDATA", "C:/ProgramData")) / "ClassroomControl" / "server"

# 兼容旧代码中 `from .config import DATA_DIR` 的导入；
# 实际值在首次调用 ensure_data_dir() 时根据配置确定。新代码请使用 get_data_dir()
DATA_DIR = _DEFAULT_DATA_DIR


class AuthMfaConfig(BaseModel):
    """二次验证 (Multi-Factor Authentication) 配置。"""
    # 全局开关：关闭后所有 MFA 相关端点直接返回 403，已绑定也不强制
    enabled: bool = True
    # 是否允许 TOTP（动态口令）
    totp_enabled: bool = True
    # 这些角色登录必须 MFA（强制绑定 TOTP）。默认空 = 不强制任何角色，
    # TOTP 完全为可选项（用户可在「账号安全」里自愿绑定）。
    totp_required_for_role: list[str] = []
    # 备份码数量
    backup_code_count: int = 10
    # 接受 ±N 个 30 秒窗口（容忍时钟漂移）
    totp_window: int = 1
    # mfa_token 中间态有效期（秒），用户从输完密码到输完 OTP 的时间
    mfa_token_ttl_sec: int = 300


class AuthWebauthnConfig(BaseModel):
    """通行密钥 (Passkey / WebAuthn) 配置。

    rp_id 必须与浏览器实际访问的域名完全一致（不带协议/端口）。
    本地开发 ``localhost`` 是 WebAuthn 的特例，允许在 HTTP 下使用；
    生产环境必须配合 HTTPS。
    """
    enabled: bool = True
    rp_id: str = "localhost"
    rp_name: str = "拟端电子教室"
    # 浏览器允许的源 origin 列表（带协议端口），用于 verify 时校验
    allowed_origins: list[str] = ["http://localhost:3000", "http://localhost:8080"]
    # UV (user verification) 是否强制需要（生物识别 / PIN）
    require_user_verification: bool = True
    # 注册/登录挑战的有效期（秒）
    challenge_ttl_sec: int = 300


class AuthLockoutConfig(BaseModel):
    """登录失败锁定 + IP 限流。"""
    enabled: bool = True
    # 同用户在 N 分钟内 K 次失败 → 锁该账号 M 分钟
    user_max_failures: int = 5
    user_window_minutes: int = 15
    user_lockout_minutes: int = 30
    # 同 IP 在 N 分钟内 K 次失败 → 拉黑该 IP M 分钟
    ip_max_failures: int = 20
    ip_window_minutes: int = 1
    ip_block_minutes: int = 10
    # 失败记录保留时长（清理用）
    retention_days: int = 7


class AuthSessionConfig(BaseModel):
    """JWT jti + 活跃会话管理 + 可信设备。"""
    # 是否启用 jti 与吊销列表（开启后 JWT 会被半状态化）
    jti_enabled: bool = True
    # 可信设备 cookie 有效期（天）
    trusted_device_days: int = 30
    # 同一用户允许的最大并发会话数（0 表示无限制；超过时回收最旧的）
    max_sessions_per_user: int = 10


class AuthConfig(BaseModel):
    jwt_secret: str = secrets.token_hex(32)
    token_expire_hours: int = 24
    admin_username: str = "admin"
    admin_password: str = "admin123"  # 首次运行后应修改

    # 密码策略
    min_password_length: int = 8
    # 当使用默认管理员密码登录时，标记 must_change_password（不阻止登录）
    force_password_change_on_default: bool = True

    # 登录安全（MFA / Passkey / 锁定 / 会话）
    mfa: AuthMfaConfig = AuthMfaConfig()
    webauthn: AuthWebauthnConfig = AuthWebauthnConfig()
    lockout: AuthLockoutConfig = AuthLockoutConfig()
    session: AuthSessionConfig = AuthSessionConfig()


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8080
    secret_key: str = secrets.token_hex(16)  # 学生端连接密钥
    # SSL/TLS（留空则不启用 HTTPS）
    ssl_certfile: str = ""   # 证书文件路径，如 /etc/ssl/cert.pem
    ssl_keyfile: str = ""    # 私钥文件路径，如 /etc/ssl/key.pem
    # 证书不可用（缺失/损坏/加密私钥/不成对/只配了一半）时的策略：
    #   fallback - 记录 ERROR + 降级为 HTTP 继续启动，修复后重启恢复 HTTPS
    #   fail     - 打印可操作的诊断后拒绝启动（适合"宁可停服也不能明文"）
    # 详见 server/ssl_cert_check.py
    ssl_on_error: str = "fallback"
    # 进程托管方式 (用于 WebUI 重启服务器决定走哪条路径)：
    #   auto       - 自动探测 (默认)
    #   none       - 没有 supervisor (cmd / bat / schtasks 一次性启动)，需要自托管 helper 拉起新进程
    #   systemd    - Linux systemd 服务，退出后由 systemd 自动拉起 (需 Restart=always|on-failure)
    #   nssm       - Windows NSSM 服务，退出后由 nssm 自动拉起
    #   supervisord- supervisord / 宝塔进程守护
    #   pm2        - PM2 进程管理
    #   docker     - Docker 容器，需启用 --restart 策略
    supervised_by: str = "auto"
    cors_allowed_origins: list[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8080",
        "http://127.0.0.1:8080",
    ]


class DeploymentConfig(BaseModel):
    """部署模式与本地局域网发现配置。"""
    # 部署模式：
    #   auto   - 自动判定（绑定到私网段则视为 local，否则 remote）
    #   local  - 强制本地（启用 UDP 发现应答）
    #   remote - 强制远程（不启用 UDP 发现应答）
    mode: str = "auto"
    # UDP 发现端口（服务端监听 / 客户端广播目标）
    discovery_port: int = 8079


class WolConfig(BaseModel):
    """网络唤醒(开机):分批发送魔术包,避免机房同时上电浪涌跳闸。"""
    batch_size: int = 10
    batch_interval_sec: float = 2.0


class AnnounceConfig(BaseModel):
    # 服务器端也做一层保护，避免异常大消息导致内存/日志压力
    title_max_length: int = 100
    message_max_length: int = 2000


class ScreenWatchConfig(BaseModel):
    # 功能开关
    enabled: bool = True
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
    # 高清截图上限（点击放大）
    highres_max_width: int = 1920
    highres_max_height: int = 1080
    highres_max_quality: int = 90
    # 命令超时（秒）
    command_timeout_sec: float = 6.0
    # 防止异常大 payload 占用内存（base64 字符串长度）
    max_image_base64_length: int = 900000
    # 帧缓存上限（设备数）
    max_cached_devices: int = 200


class FileTransferConfig(BaseModel):
    # 功能开关：文件下发 + 作业回收
    enabled: bool = True
    # 存储目录：位于数据目录（ensure_data_dir）下
    base_dir_name: str = "file_transfer"
    outgoing_dir_name: str = "outgoing"  # 教师端上传的待下发文件
    submissions_dir_name: str = "submissions"  # 学生端回收上来的作业文件

    # 上传/回收大小上限（字节）。设为 0 表示不限制（本地部署时推荐）。
    # 远程部署默认 1 GB，兼顾带宽与急救场景。
    max_outgoing_file_bytes: int = 1024 * 1024 * 1024
    max_submission_file_bytes: int = 1024 * 1024 * 1024

    # 等待设备执行（下载/上传）并回执的超时（秒）
    command_timeout_sec: float = 60.0

    # 打包下载限制（避免过大压缩导致资源压力）
    max_bundle_files: int = 200
    max_bundle_total_bytes: int = 500 * 1024 * 1024

    # 下载/上传 token 有效期（秒）
    download_token_ttl_sec: float = 3600.0
    upload_token_ttl_sec: float = 3600.0
    # token 内存上限（避免异常占用内存）
    max_tokens: int = 5000


class StartupConfig(BaseModel):
    # 严格模式：存在错误时终止启动（推荐）
    strict: bool = True
    # 启动前检查监听端口是否可用
    check_port_conflict: bool = True
    # 检查数据目录可创建且可写
    check_data_dir_writable: bool = True


class RemoteDesktopConfig(BaseModel):
    # 额外的 ICE 服务器(STUN/TURN)。为空时前端回退公网 Google STUN。
    # 每项形如: {"urls": "turn:turn.example.com:3478", "username": "u", "credential": "p"}
    # 或:        {"urls": "stun:stun.example.com:3478"}
    ice_servers: list = []


class DeviceDisplayConfig(BaseModel):
    """WebUI 设备标签里"设备 id"的展示方式（全局策略，管理员可调）。

    计算机名与"签到学生姓名"始终显示；本配置只控制 id 部分：
    - full   : 显示完整 16 位 id            计算机名(a3f9c2b1d4e5f607)
    - short  : 只显示前 id_short_len 位       计算机名(a3f9c2b1)
    - hidden : 完全不显示 id                  计算机名
    """
    id_mode: str = "full"          # full | short | hidden
    id_short_len: int = 8          # short 模式下显示的前缀长度（1-16）


class Config(BaseModel):
    server: ServerConfig = ServerConfig()
    deployment: DeploymentConfig = DeploymentConfig()
    wol: WolConfig = WolConfig()
    auth: AuthConfig = AuthConfig()
    announce: AnnounceConfig = AnnounceConfig()
    screenwatch: ScreenWatchConfig = ScreenWatchConfig()
    file_transfer: FileTransferConfig = FileTransferConfig()
    startup: StartupConfig = StartupConfig()
    remote_desktop: RemoteDesktopConfig = RemoteDesktopConfig()
    device_display: DeviceDisplayConfig = DeviceDisplayConfig()
    # 数据目录覆盖（留空则使用项目根 ./data/）
    data_dir: str = ""
    # 备份包存放目录(空 = {data_dir}/backups;可指向其他盘/NAS 本地挂载路径)
    backups_dir: str = ""


_config: Optional[Config] = None
_config_load_error: Optional[str] = None


def get_config() -> Config:
    global _config, _config_load_error
    if _config is not None:
        return _config

    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            _config = Config(**data)
            _config_load_error = None
        except Exception as exc:
            _config = Config()
            _config_load_error = f"{type(exc).__name__}: {exc}"
    else:
        _config = Config()
        _config_load_error = None
        save_config(_config)

    return _config


def reload_config() -> Config:
    """从 CONFIG_PATH 重新加载配置，并原位刷新全局 _config 实例。

    还原 server_config.yaml 后必须调用，否则已持有 get_config() 引用的模块
    仍看到旧配置，且任何后续 save_config(get_config()) 会把旧内存配置写回覆盖。
    """
    global _config, _config_load_error
    if not CONFIG_PATH.exists():
        return get_config()
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    fresh = Config(**data)
    if _config is None:
        _config = fresh
    else:
        for field_name in Config.model_fields:
            setattr(_config, field_name, getattr(fresh, field_name))
    _config_load_error = None
    return _config


def get_config_load_error() -> Optional[str]:
    return _config_load_error


def save_config(config: Config):
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.dump(config.model_dump(), f, allow_unicode=True, default_flow_style=False)


_data_dir_resolved: Optional[Path] = None
_logger = logging.getLogger(__name__)


def get_data_dir() -> Path:
    """返回当前生效的数据目录（解析配置中的 data_dir 覆盖）。"""
    global _data_dir_resolved, DATA_DIR
    if _data_dir_resolved is not None:
        return _data_dir_resolved

    cfg = get_config()
    override = (cfg.data_dir or "").strip()
    if override:
        path = Path(override)
        if not path.is_absolute():
            path = BASE_DIR / path
    else:
        path = _DEFAULT_DATA_DIR

    _data_dir_resolved = path
    DATA_DIR = path  # 同步给老的 `from .config import DATA_DIR` 引用
    return path


def _migrate_legacy_data_dir(target: Path) -> None:
    """首次创建新数据目录时，从旧的 ProgramData 路径一次性迁移数据。"""
    marker = target / ".migrated_from_programdata"
    if marker.exists():
        return
    if not _LEGACY_DATA_DIR.exists() or _LEGACY_DATA_DIR.resolve() == target.resolve():
        return
    try:
        copied = 0
        for item in _LEGACY_DATA_DIR.iterdir():
            dst = target / item.name
            if dst.exists():
                continue
            if item.is_dir():
                shutil.copytree(item, dst)
            else:
                shutil.copy2(item, dst)
            copied += 1
        marker.write_text(
            f"migrated_from={_LEGACY_DATA_DIR}\nitems={copied}\n",
            encoding="utf-8",
        )
        _logger.warning(
            "已从旧数据目录 %s 迁移 %d 个项目到 %s（旧目录未删除，可手动备份后清理）",
            _LEGACY_DATA_DIR, copied, target,
        )
    except Exception as exc:
        _logger.error("从旧数据目录迁移失败：%s", exc)


def ensure_data_dir() -> Path:
    path = get_data_dir()
    first_create = not path.exists()
    path.mkdir(parents=True, exist_ok=True)
    if first_create:
        _migrate_legacy_data_dir(path)
    return path


def reset_data_dir_cache() -> None:
    """配置发生变更时强制重新解析数据目录。"""
    global _data_dir_resolved
    _data_dir_resolved = None

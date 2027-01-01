"""服务端启动自检与诊断。"""
from __future__ import annotations

import errno
import socket
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

from .config import Config, ensure_data_dir, get_config_load_error
from .db.migrations.runner import MigrationResult


@dataclass
class StartupIssue:
    code: str
    message: str
    location: str
    hint: str = ""


@dataclass
class StartupReport:
    ok: bool
    strict: bool
    checked_at: str
    errors: list[StartupIssue] = field(default_factory=list)
    warnings: list[StartupIssue] = field(default_factory=list)
    migrations: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "ok": True,
            "healthy": self.ok,
            "strict": self.strict,
            "checked_at": self.checked_at,
            "errors": [asdict(item) for item in self.errors],
            "warnings": [asdict(item) for item in self.warnings],
            "migrations": list(self.migrations),
        }


_latest_report: Optional[StartupReport] = None


def _now_iso() -> str:
    from datetime import datetime

    return datetime.now().isoformat(timespec="seconds")


def _add_error(errors: list[StartupIssue], code: str, message: str, location: str, hint: str = "") -> None:
    errors.append(StartupIssue(code=code, message=message, location=location, hint=hint))


def _safe_int(value: object, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except Exception:
        return default


def _check_required_secret(
    *,
    value: str,
    location: str,
    label: str,
    min_len: int,
    errors: list[StartupIssue],
) -> None:
    text = str(value or "").strip()
    if not text:
        _add_error(
            errors,
            code=f"{location}.missing",
            message=f"{label} 不能为空",
            location=location,
            hint=f"请在配置文件中设置 {location}",
        )
        return
    if len(text) < int(min_len):
        _add_error(
            errors,
            code=f"{location}.too_short",
            message=f"{label} 长度不足，当前 {len(text)}，至少 {min_len}",
            location=location,
            hint=f"建议使用随机字符串，长度不少于 {min_len}",
        )


def _check_port_bind(host: str, port: int, errors: list[StartupIssue]) -> None:
    try:
        infos = socket.getaddrinfo(host, int(port), type=socket.SOCK_STREAM)
    except Exception as exc:
        _add_error(
            errors,
            code="server.host.invalid",
            message=f"监听地址解析失败: {exc}",
            location="server.host",
            hint="请使用有效的 IP 地址或主机名",
        )
        return

    last_error: Optional[Exception] = None
    for family, socktype, proto, _canon, sockaddr in infos:
        try:
            with socket.socket(family, socktype, proto) as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(sockaddr)
            return
        except OSError as exc:
            last_error = exc
            continue

    if isinstance(last_error, OSError):
        err_no = int(last_error.errno or 0)
        if err_no in (errno.EADDRINUSE, 10048):
            _add_error(
                errors,
                code="server.port.in_use",
                message=f"端口已被占用: {host}:{port}",
                location="server.port",
                hint="请修改 server.port 或释放占用端口的进程",
            )
            return
        if err_no in (errno.EACCES, 10013):
            _add_error(
                errors,
                code="server.port.permission_denied",
                message=f"无权限监听端口: {host}:{port}",
                location="server.port",
                hint="请使用有权限的端口或提升运行权限",
            )
            return
        _add_error(
            errors,
            code="server.port.bind_failed",
            message=f"端口监听检查失败: {host}:{port} ({last_error})",
            location="server.port",
            hint="请检查端口配置与系统网络权限",
        )


def _check_data_dir_writable(data_dir: Path, errors: list[StartupIssue]) -> None:
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        probe = data_dir / f".startup_write_probe_{uuid.uuid4().hex}.tmp"
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        # 某些受限环境禁止删除文件但允许写入，这里只校验“可创建且可写”。
        try:
            probe.unlink()
        except OSError:
            pass
    except PermissionError as exc:
        _add_error(
            errors,
            code="server.data_dir.permission_denied",
            message=f"数据目录不可写: {data_dir} ({exc})",
            location="data_dir",
            hint="请为当前运行用户授予目录写权限",
        )
    except OSError as exc:
        _add_error(
            errors,
            code="server.data_dir.unavailable",
            message=f"数据目录不可用: {data_dir} ({exc})",
            location="data_dir",
            hint="请确认磁盘路径存在且可访问",
        )


def _check_ssl(
    config: Config,
    errors: list[StartupIssue],
    warnings: list[StartupIssue],
) -> None:
    """证书可用性并入启动自检报告（WebUI 能直接看到原因和修复命令）。

    严重程度跟随 ``server.ssl_on_error``：``fail`` → 错误（严格模式拒启动），
    ``fallback``（默认）→ 警告（启动后降级为 HTTP 继续服务）。
    """
    from .ssl_cert_check import policy_is_fail, resolve_ssl

    certfile = str(getattr(config.server, "ssl_certfile", "") or "").strip()
    keyfile = str(getattr(config.server, "ssl_keyfile", "") or "").strip()
    if not certfile and not keyfile:
        return

    on_error = getattr(config.server, "ssl_on_error", "fallback")
    decision = resolve_ssl(certfile, keyfile, on_error)
    problem = decision.problem
    if problem is None:
        return

    issue = StartupIssue(
        code=problem.code,
        message=problem.title,
        location="server.ssl_certfile / server.ssl_keyfile",
        hint=problem.hint,
    )
    if policy_is_fail(on_error):
        errors.append(issue)
    else:
        warnings.append(issue)


def run_startup_self_check(
    config: Config,
    *,
    check_port: Optional[bool] = None,
    check_data_dir: Optional[bool] = None,
    data_dir: Optional[Path] = None,
) -> StartupReport:
    errors: list[StartupIssue] = []
    warnings: list[StartupIssue] = []

    cfg_error = get_config_load_error()
    if cfg_error:
        _add_error(
            errors,
            code="config.load_error",
            message=f"配置文件解析失败，已回退默认值: {cfg_error}",
            location="server_config.yaml",
            hint="请修复 YAML 格式后重启服务",
        )

    host = str(getattr(config.server, "host", "") or "").strip()
    port = _safe_int(getattr(config.server, "port", 0), 0)

    if not host:
        _add_error(
            errors,
            code="server.host.missing",
            message="server.host 不能为空",
            location="server.host",
            hint="请配置服务监听地址，例如 0.0.0.0",
        )
    if not (1 <= port <= 65535):
        _add_error(
            errors,
            code="server.port.invalid",
            message=f"server.port 不合法: {port}",
            location="server.port",
            hint="请配置 1-65535 之间的端口",
        )

    _check_required_secret(
        value=getattr(config.server, "secret_key", ""),
        location="server.secret_key",
        label="连接密钥",
        min_len=16,
        errors=errors,
    )
    _check_required_secret(
        value=getattr(config.auth, "jwt_secret", ""),
        location="auth.jwt_secret",
        label="JWT 密钥",
        min_len=32,
        errors=errors,
    )
    _check_required_secret(
        value=getattr(config.auth, "admin_password", ""),
        location="auth.admin_password",
        label="管理员密码",
        min_len=6,
        errors=errors,
    )

    admin_username = str(getattr(config.auth, "admin_username", "") or "").strip()
    if not admin_username:
        _add_error(
            errors,
            code="auth.admin_username.missing",
            message="管理员用户名不能为空",
            location="auth.admin_username",
            hint="请在配置文件中设置 auth.admin_username",
        )

    token_expire_hours = _safe_int(getattr(config.auth, "token_expire_hours", 0), 0)
    if token_expire_hours <= 0:
        _add_error(
            errors,
            code="auth.token_expire_hours.invalid",
            message=f"token_expire_hours 不合法: {token_expire_hours}",
            location="auth.token_expire_hours",
            hint="请设置大于 0 的小时数",
        )

    min_password_length = _safe_int(getattr(config.auth, "min_password_length", 0), 0)
    if min_password_length < 6:
        _add_error(
            errors,
            code="auth.min_password_length.invalid",
            message=f"min_password_length 过小: {min_password_length}",
            location="auth.min_password_length",
            hint="建议不少于 6，推荐 8 或以上",
        )

    should_check_dir = (
        bool(getattr(config.startup, "check_data_dir_writable", True))
        if check_data_dir is None
        else bool(check_data_dir)
    )
    if should_check_dir:
        _check_data_dir_writable(data_dir or ensure_data_dir(), errors)

    should_check_port = (
        bool(getattr(config.startup, "check_port_conflict", True))
        if check_port is None
        else bool(check_port)
    )
    if should_check_port and host and (1 <= port <= 65535):
        _check_port_bind(host, port, errors)

    _check_ssl(config, errors, warnings)

    report = StartupReport(
        ok=len(errors) == 0,
        strict=bool(getattr(config.startup, "strict", True)),
        checked_at=_now_iso(),
        errors=errors,
        warnings=warnings,
        migrations=[],
    )
    return report


def migration_to_dict(result: MigrationResult) -> dict:
    return {
        "db_name": result.db_name,
        "db_path": result.db_path,
        "current_version": int(result.current_version),
        "target_version": int(result.target_version),
        "applied_versions": [int(v) for v in result.applied_versions],
        "applied_names": list(result.applied_names),
        "applied_at": result.applied_at,
    }


def merge_migration_results(report: StartupReport, migrations: list[MigrationResult]) -> StartupReport:
    report.migrations = [migration_to_dict(item) for item in migrations]
    return report


def set_latest_startup_report(report: StartupReport) -> None:
    global _latest_report
    _latest_report = report


def get_latest_startup_report() -> Optional[StartupReport]:
    return _latest_report


def format_startup_errors(report: StartupReport) -> str:
    if not report.errors:
        return "no startup errors"
    lines = []
    for item in report.errors:
        text = f"[{item.code}] {item.message}"
        if item.hint:
            text = f"{text} | 建议: {item.hint}"
        lines.append(text)
    return "\n".join(lines)

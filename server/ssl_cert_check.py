"""SSL 证书/私钥诊断与启动决策。

为什么需要这个模块
------------------
uvicorn 只在 ``Config.load()`` 里才第一次真正读证书文件
（``create_ssl_context`` → ``SSLContext.load_cert_chain``）。失败时 OpenSSL
往往不给细分错误码，CPython 只能抛一句兜底的：

    ssl.SSLError: [SSL] PEM lib (_ssl.c:4158)

既不说哪个文件有问题、也不说怎么修，整个服务端进程就这么被一段 traceback
带走（课堂控制服务随之停摆）。

本模块把同样的失败翻译成「哪个文件 / 什么原因 / 可直接粘贴执行的修复命令」，
并按 ``server.ssl_on_error`` 策略决定：

* ``fallback``（默认）：降级为 HTTP 继续启动 —— 老师的 WebUI、学生端的
  ws 连接都照常工作，不会因为一张过期/写坏的证书导致整堂课停摆。降级是
  **显式的**：ERROR 日志 + 启动横幅 + ``/api/system/ssl/status`` 的
  ``degraded`` 字段都会写明原因，且所有对外宣告连接地址的地方（``/server-info``、
  局域网发现应答）都会如实返回 ``ws`` 而不是 ``wss``。
* ``fail``：打印同样的人话诊断后拒绝启动（适合"宁可停服也不能明文"的场景）。

诊断逻辑与策略互不影响：``diagnose()`` 是纯函数，``resolve_ssl()`` 只做决策，
运行态（是否已降级）单独放在模块级状态里，方便单测。
"""
from __future__ import annotations

import logging
import ssl
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

logger = logging.getLogger(__name__)

# PEM 解析用到的标记。OpenSSL 会跳过文件头部的多余文本，所以这里也只在
# 整个文件里找标记，而不是要求文件第一行就是 -----BEGIN。
_PEM_BEGIN = b"-----BEGIN "
_CERT_BEGIN = b"-----BEGIN CERTIFICATE-----"
_KEY_BEGIN_MARKERS = (
    b"-----BEGIN PRIVATE KEY-----",
    b"-----BEGIN RSA PRIVATE KEY-----",
    b"-----BEGIN EC PRIVATE KEY-----",
    b"-----BEGIN DSA PRIVATE KEY-----",
    b"-----BEGIN ENCRYPTED PRIVATE KEY-----",
)
# 加密私钥的三种可识别特征：PKCS#8 加密块 / 传统 PEM 的 Proc-Type 头 / DEK-Info 头
_ENCRYPTED_MARKERS = (
    b"-----BEGIN ENCRYPTED PRIVATE KEY-----",
    b"Proc-Type: 4,ENCRYPTED",
    b"DEK-Info:",
)

# 策略值里哪些表示"拒绝启动"
_FAIL_POLICIES = frozenset({"fail", "abort", "strict", "exit"})

_NOT_PEM_HINT = (
    "证书/私钥必须是 PEM 文本（以 -----BEGIN CERTIFICATE----- / "
    "-----BEGIN PRIVATE KEY----- 开头）。\n"
    "若手里是 .pfx/.p12 证书包，按下面命令导出：\n"
    "  openssl pkcs12 -in cert.pfx -clcerts -nokeys -out server.crt\n"
    "  openssl pkcs12 -in cert.pfx -nocerts -nodes -out server.key\n"
    "若手里是 DER 格式（.cer/.der），先转 PEM：\n"
    "  openssl x509 -in cert.cer -inform DER -out server.crt\n"
    "自检：openssl x509 -in server.crt -noout -subject -dates"
)


@dataclass(frozen=True)
class CertProblem:
    """一处可读的证书问题：结论 + 修复建议 + 原始错误。"""

    code: str          # 稳定标识，如 ssl.encrypted_key（日志/UI 可据此分支）
    title: str         # 一句话结论（中文）
    hint: str = ""     # 修复建议，可含可直接执行的命令
    detail: str = ""   # 原始异常文本（保留原样，便于和日志对照）

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "title": self.title,
            "hint": self.hint,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class SslDecision:
    """启动时该不该起 HTTPS。"""

    use_ssl: bool
    scheme: str                     # "https" / "http"
    ssl_opts: dict                  # 直接喂给 uvicorn.Config 的参数
    problem: Optional[CertProblem]
    degraded: bool                  # 配置要求 HTTPS 但已降级为 HTTP
    certfile: str
    keyfile: str


# ---------------------------------------------------------------------------
#  诊断
# ---------------------------------------------------------------------------


def _read(path: Path, label: str) -> tuple[Optional[bytes], Optional[CertProblem]]:
    try:
        return path.read_bytes(), None
    except FileNotFoundError:
        return None, CertProblem(
            code=f"ssl.{label}_missing",
            title=f"{label} 文件不存在：{path}",
            hint="检查 server_config.yaml 的 ssl_certfile / ssl_keyfile 路径，"
            "或通过管理界面重新上传证书，或将两项置空以禁用 HTTPS。",
        )
    except OSError as exc:
        return None, CertProblem(
            code=f"ssl.{label}_unreadable",
            title=f"{label} 文件无法读取：{path}",
            hint="确认文件权限对服务端运行用户可读（chmod 600 私钥、chown 给运行用户）。",
            detail=f"{type(exc).__name__}: {exc}",
        )


def _not_pem(label: str, path: Path) -> CertProblem:
    return CertProblem(
        code=f"ssl.{label}_not_pem",
        title=f"{label} 不是 PEM 格式：{path}",
        hint=_NOT_PEM_HINT,
    )


def _from_ssl_error(exc: ssl.SSLError, certfile: str, keyfile: str) -> CertProblem:
    text = str(exc)
    low = text.lower()
    if "key values mismatch" in low:
        return CertProblem(
            code="ssl.mismatch",
            title="证书与私钥不是一对（配对校验失败）",
            hint="证书和私钥必须来自同一次签发。重新上传完整的一对（cert + 对应私钥），"
            "或续签后同时替换两个文件。核对命令：\n"
            f"  openssl x509 -in {certfile} -noout -pubkey | openssl sha256\n"
            f"  openssl pkey -in {keyfile} -pubout | openssl sha256   # 两值必须一致",
            detail=text,
        )
    if "pem lib" in low or "no start line" in low or "bad base64" in low or "asn1" in low:
        return CertProblem(
            code="ssl.load_failed",
            title="证书或私钥无法被 OpenSSL 解析（内容不是合法 PEM）",
            hint=_NOT_PEM_HINT,
            detail=text,
        )
    return CertProblem(
        code="ssl.load_failed",
        title="加载证书/私钥失败",
        hint="先用 openssl 分别验证两个文件，再重新上传：\n"
        f"  openssl x509 -in {certfile} -noout -subject -dates\n"
        f"  openssl pkey -in {keyfile} -noout -check",
        detail=text,
    )


def diagnose(certfile: str, keyfile: str) -> Optional[CertProblem]:
    """检查证书/私钥能否真正用于 TLS。返回 None 表示一切正常。"""
    cert_path = Path(certfile)
    key_path = Path(keyfile)

    if not cert_path.is_file():
        return _read(cert_path, "cert")[1]
    if not key_path.is_file():
        return _read(key_path, "key")[1]

    cert_bytes, problem = _read(cert_path, "cert")
    if problem is not None:
        return problem
    key_bytes, problem = _read(key_path, "key")
    if problem is not None:
        return problem

    assert cert_bytes is not None and key_bytes is not None

    if not cert_bytes.strip():
        return CertProblem(
            code="ssl.cert_empty",
            title=f"证书文件是空的：{certfile}",
            hint="文件写入被中断或上传失败。请重新上传证书。",
        )
    if not key_bytes.strip():
        return CertProblem(
            code="ssl.key_empty",
            title=f"私钥文件是空的：{keyfile}",
            hint="文件写入被中断或上传失败。请重新上传私钥。",
        )

    if _PEM_BEGIN not in cert_bytes:
        return _not_pem("cert", cert_path)
    if _PEM_BEGIN not in key_bytes:
        return _not_pem("key", key_path)

    # 两个文件填反：证书位放的是私钥、私钥位放的是证书
    if _CERT_BEGIN not in cert_bytes and _CERT_BEGIN in key_bytes:
        return CertProblem(
            code="ssl.swapped",
            title="证书与私钥文件填反了（.crt 里是私钥、.key 里是证书）",
            hint="把 server_config.yaml 里的 ssl_certfile / ssl_keyfile 两个路径对调，"
            "或在管理界面按正确顺序重新上传。",
        )

    if _CERT_BEGIN not in cert_bytes:
        return _not_pem("cert", cert_path)
    if not any(marker in key_bytes for marker in _KEY_BEGIN_MARKERS):
        return _not_pem("key", key_path)

    # 加密私钥：uvicorn 没有传 ssl_keyfile_password 的入口，必须先解密。
    # 在交给 OpenSSL 之前拦下来，避免拿不到错误码只能报 "PEM lib"。
    if any(marker in key_bytes for marker in _ENCRYPTED_MARKERS) or any(
        marker in cert_bytes for marker in _ENCRYPTED_MARKERS
    ):
        return CertProblem(
            code="ssl.encrypted_key",
            title="私钥带口令加密，服务端无法在无口令时加载",
            hint="用原口令解密出一份明文私钥并改配置指向它：\n"
            f"  openssl pkey -in {keyfile} -out {keyfile}.nopass   # 提示时输入原口令\n"
            f"  # 然后 server.ssl_keyfile 指向 {keyfile}.nopass（chmod 600）\n"
            "或在管理界面重新上传一份未加密的私钥。",
        )

    # 最后交给 OpenSSL 做真正的解析 + 配对校验（与 uvicorn 启动时同一条路径）
    try:
        probe = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        probe.load_cert_chain(str(cert_path), str(key_path))
    except ssl.SSLError as exc:
        return _from_ssl_error(exc, certfile, keyfile)
    except OSError as exc:
        return CertProblem(
            code="ssl.unreadable",
            title="读取证书/私钥时发生系统错误",
            hint="确认文件存在且权限正确。",
            detail=f"{type(exc).__name__}: {exc}",
        )
    except ValueError as exc:
        return CertProblem(
            code="ssl.load_failed",
            title="加载证书/私钥失败",
            hint="文件内容与扩展名不符，请重新导出 PEM。",
            detail=f"{type(exc).__name__}: {exc}",
        )
    return None


def format_problem(problem: CertProblem, certfile: str, keyfile: str) -> str:
    """把诊断渲染成一段可直接贴进工单/终端的中文说明。"""
    lines = [
        "HTTPS 证书校验未通过：",
        f"  证书: {certfile or '(未配置)'}",
        f"  私钥: {keyfile or '(未配置)'}",
        f"  问题: {problem.title}",
    ]
    if problem.hint:
        hint_lines = problem.hint.strip().splitlines()
        for idx, line in enumerate(hint_lines):
            prefix = "  处理: " if idx == 0 else "        "
            lines.append(f"{prefix}{line}")
    if problem.detail:
        lines.append(f"  原始错误: {problem.detail}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
#  启动决策
# ---------------------------------------------------------------------------


def policy_is_fail(on_error: str) -> bool:
    """``server.ssl_on_error`` 是否表示"证书不可用就拒绝启动"。"""
    return (on_error or "").strip().lower() in _FAIL_POLICIES


def _degraded_or_fail(
    problem: CertProblem, on_error: str, certfile: str, keyfile: str
) -> SslDecision:
    degraded = not policy_is_fail(on_error)
    return SslDecision(
        use_ssl=False,
        scheme="http",
        ssl_opts={},
        problem=problem,
        degraded=degraded,
        certfile=certfile,
        keyfile=keyfile,
    )


def resolve_ssl(certfile: str, keyfile: str, on_error: str = "fallback") -> SslDecision:
    """决定本次启动走 HTTPS 还是 HTTP，以及失败了怎么处理。

    纯函数，不修改运行态；``run_server`` 拿到结果后再调用 ``set_degraded``。
    """
    cert = (certfile or "").strip()
    key = (keyfile or "").strip()

    if not cert and not key:
        return SslDecision(
            use_ssl=False,
            scheme="http",
            ssl_opts={},
            problem=None,
            degraded=False,
            certfile=cert,
            keyfile=key,
        )

    if bool(cert) != bool(key):
        problem = CertProblem(
            code="ssl.incomplete",
            title="SSL 只配置了一半：ssl_certfile 与 ssl_keyfile 必须同时填写",
            hint=f"当前 ssl_certfile={cert or '(空)'} / ssl_keyfile={key or '(空)'}。"
            "补齐另一项，或把两项都置空以显式禁用 HTTPS。",
        )
        return _degraded_or_fail(problem, on_error, cert, key)

    problem = diagnose(cert, key)
    if problem is None:
        return SslDecision(
            use_ssl=True,
            scheme="https",
            ssl_opts={"ssl_certfile": cert, "ssl_keyfile": key},
            problem=None,
            degraded=False,
            certfile=cert,
            keyfile=key,
        )
    return _degraded_or_fail(problem, on_error, cert, key)


# ---------------------------------------------------------------------------
#  运行态：本次进程是否已降级为 HTTP
# ---------------------------------------------------------------------------

_degraded_problem: Optional[CertProblem] = None


def set_degraded(problem: Union[CertProblem, str]) -> None:
    """标记本次进程已降级为 HTTP（进程内全局，单进程部署足够）。"""
    global _degraded_problem
    if isinstance(problem, CertProblem):
        _degraded_problem = problem
        reason = problem.title
    else:
        _degraded_problem = CertProblem(code="ssl.degraded", title=str(problem))
        reason = str(problem)
    logger.error("HTTPS 已降级为 HTTP 继续服务：%s", reason)


def clear_degraded() -> None:
    global _degraded_problem
    _degraded_problem = None


def is_degraded() -> bool:
    return _degraded_problem is not None


def degraded_problem() -> Optional[CertProblem]:
    return _degraded_problem


def degraded_reason() -> str:
    return _degraded_problem.title if _degraded_problem is not None else ""


def tls_effective(certfile: str, keyfile: str) -> bool:
    """本次进程**实际**是否在提供 TLS。

    对外宣告连接地址的地方（``/api/system/server-info``、局域网发现应答）必须
    用它而不是直接看配置，否则降级后还会告诉学生端 ``wss://``，客户端连不上。
    """
    if not ((certfile or "").strip() and (keyfile or "").strip()):
        return False
    return not is_degraded()

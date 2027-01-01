"""CA 证书管理 —— MITM 所需

功能
----
- 首次启动生成 NetGuard 根 CA (RSA 2048 / 10 年)
- 按需动态签发叶证书(对每个被代理的 host)
- Windows: 自动安装 root CA 到 LocalMachine\\Root 信任存储(需 admin)
- Firefox: 写 distribution/policies.json 启用 ImportEnterpriseRoots
- 叶证书缓存, 避免同一 host 反复签发
- 所有对外 API 幂等, 反复调用安全
"""
from __future__ import annotations

import datetime as _dt
import ipaddress
import json
import logging
import os
import ssl
import subprocess
import sys
from collections import OrderedDict
from pathlib import Path
from threading import Lock
from typing import Optional

from cryptography import x509
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID

from ..config import CA_CERT_PATH, CA_KEY_PATH, LEAF_CERT_DIR, ensure_dirs

logger = logging.getLogger("netguard.platform.ca")

_CA_VALID_DAYS = 3650
_LEAF_VALID_DAYS = 397  # 公认的浏览器接受上限
_LEAF_LRU_MAX = 512
_CA_SUBJECT_CN = "NetGuard Classroom CA"


# ---------------------------------------------------------------------------
# 根 CA
# ---------------------------------------------------------------------------
def ensure_root_ca() -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    """确保根 CA 已存在; 没有则生成; 返回 (cert, key)。"""
    ensure_dirs()
    if CA_CERT_PATH.exists() and CA_KEY_PATH.exists():
        try:
            return _load_root_ca()
        except Exception as e:
            logger.error(
                "load existing CA failed, regenerating: cert=%s key=%s err=%r",
                CA_CERT_PATH, CA_KEY_PATH, e, exc_info=True,
            )
    return _generate_root_ca()


def _load_root_ca() -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    cert = x509.load_pem_x509_certificate(CA_CERT_PATH.read_bytes(), backend=default_backend())
    key = serialization.load_pem_private_key(
        CA_KEY_PATH.read_bytes(), password=None, backend=default_backend()
    )
    return cert, key  # type: ignore[return-value]


def _generate_root_ca() -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048, backend=default_backend())
    subject = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, _CA_SUBJECT_CN),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Classroom Control"),
    ])
    now = _dt.datetime.now(_dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _dt.timedelta(days=1))
        .not_valid_after(now + _dt.timedelta(days=_CA_VALID_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True,
                crl_sign=True, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256(), default_backend())
    )
    try:
        CA_CERT_PATH.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        CA_KEY_PATH.write_bytes(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
    except OSError as e:
        logger.error(
            "write root CA to disk failed: cert=%s key=%s err=%r",
            CA_CERT_PATH, CA_KEY_PATH, e, exc_info=True,
        )
        raise
    try:
        os.chmod(CA_KEY_PATH, 0o600)
    except OSError as e:
        logger.warning("chmod 0600 on CA key failed: %s err=%r", CA_KEY_PATH, e)
    thumb = _fingerprint_sha1(cert)
    logger.info("generated new root CA at %s (sha1=%s)", CA_CERT_PATH, thumb)
    return cert, key


def _fingerprint_sha1(cert: x509.Certificate) -> str:
    """返回 SHA1 指纹 (大写, 十六进制, 无分隔符)。用来判等/写日志。"""
    return cert.fingerprint(hashes.SHA1()).hex().upper()


def get_root_ca_thumbprint() -> str:
    """只读: 返回当前根 CA 的 SHA1 指纹; 若 CA 不存在返回空串。"""
    try:
        if not CA_CERT_PATH.exists():
            return ""
        cert = x509.load_pem_x509_certificate(CA_CERT_PATH.read_bytes(), backend=default_backend())
        return _fingerprint_sha1(cert)
    except Exception as e:
        logger.warning("read CA thumbprint failed: %s err=%r", CA_CERT_PATH, e)
        return ""


# ---------------------------------------------------------------------------
# 叶证书
# ---------------------------------------------------------------------------
_leaf_cache: dict[str, tuple[bytes, bytes]] = {}
_leaf_lock = Lock()
_shared_leaf_key: ec.EllipticCurvePrivateKey | None = None
_shared_leaf_key_pem: bytes = b""


def _get_shared_leaf_key() -> tuple[ec.EllipticCurvePrivateKey, bytes]:
    """共享 ECDSA P-256 叶证书私钥:签发速度比每次生成 RSA-2048 快 20 倍以上。"""
    global _shared_leaf_key, _shared_leaf_key_pem
    with _leaf_lock:
        if _shared_leaf_key is None:
            _shared_leaf_key = ec.generate_private_key(ec.SECP256R1(), backend=default_backend())
            _shared_leaf_key_pem = _shared_leaf_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        return _shared_leaf_key, _shared_leaf_key_pem


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def issue_leaf(host: str) -> tuple[bytes, bytes]:
    """为 host 签发一个 leaf 证书, 返回 (cert_pem, key_pem)。有 LRU 缓存。"""
    key = host.lower()
    with _leaf_lock:
        if key in _leaf_cache:
            return _leaf_cache[key]

    ca_cert, ca_key = ensure_root_ca()
    leaf_key, key_pem = _get_shared_leaf_key()
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = _dt.datetime.now(_dt.timezone.utc)

    san_entries: list[x509.GeneralName] = []
    if _is_ip(host):
        san_entries.append(x509.IPAddress(ipaddress.ip_address(host)))
    else:
        san_entries.append(x509.DNSName(host))

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _dt.timedelta(days=1))
        .not_valid_after(now + _dt.timedelta(days=_LEAF_VALID_DAYS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(
            x509.ExtendedKeyUsage([
                x509.oid.ExtendedKeyUsageOID.SERVER_AUTH,
                x509.oid.ExtendedKeyUsageOID.CLIENT_AUTH,
            ]),
            critical=False,
        )
        # SKI + AKI 必加, 否则 OpenSSL 3.x 链校验拒绝(Missing Authority Key Identifier)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_cert.public_key()),
            critical=False,
        )
        # ECDSA 签名证书用 digital_signature=True (不使用 key_encipherment)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=False,
                crl_sign=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256(), default_backend())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    with _leaf_lock:
        if len(_leaf_cache) >= _LEAF_LRU_MAX:
            _leaf_cache.pop(next(iter(_leaf_cache)))
        _leaf_cache[key] = (cert_pem, key_pem)
    return cert_pem, key_pem


def clear_leaf_cache() -> int:
    """清除内存 + 磁盘上的叶证书缓存(根 CA 保留)。返回清理的文件数。
    场景: 升级了签发逻辑后需要让下次 issue_leaf 生成新证书。
    """
    n = 0
    with _leaf_lock:
        _leaf_cache.clear()
    with _ctx_lock:
        _ctx_cache.clear()  # 叶证书逻辑变了,缓存的 SSLContext 也得作废
    try:
        if LEAF_CERT_DIR.exists():
            for f in LEAF_CERT_DIR.iterdir():
                if f.is_file() and f.suffix in (".crt", ".key"):
                    try:
                        f.unlink()
                        n += 1
                    except OSError as e:
                        logger.warning("clear_leaf_cache: remove %s failed: %r", f, e)
    except OSError as e:
        logger.warning("clear_leaf_cache: iterdir failed: %r", e)
    logger.info("leaf cert cache cleared: %d files removed", n)
    return n


# MITM SSLContext 按 host LRU 缓存(对象本身,不只是 PEM)。
_ctx_cache: "OrderedDict[str, ssl.SSLContext]" = OrderedDict()
_ctx_lock = Lock()
_CTX_LRU_MAX = 512


def _make_mitm_ssl_context(host: str) -> ssl.SSLContext:
    """实际构建一个 host 的服务端 SSLContext(签叶证书 → 落盘 → load_cert_chain)。
    每次调用都新建,不查缓存 —— 缓存逻辑在 ``build_mitm_ssl_context``。"""
    cert_pem, key_pem = issue_leaf(host)
    LEAF_CERT_DIR.mkdir(parents=True, exist_ok=True)
    stem = host.replace(":", "_").replace("/", "_")
    cert_file = LEAF_CERT_DIR / f"{stem}.crt"
    key_file = LEAF_CERT_DIR / f"{stem}.key"
    cert_file.write_bytes(cert_pem)
    key_file.write_bytes(key_pem)
    try:
        os.chmod(key_file, 0o600)
    except OSError:
        pass
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
    ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
    # 强制浏览器→代理走 HTTP/1.1：浏览器 ClientHello 通常提 [h2, http/1.1],若不固定 ALPN
    # 则 ServerHello 不带 ALPN 扩展,只能靠浏览器自行回退到 1.1(不可靠)。显式回 http/1.1
    # 杜绝偶然协商出 h2 → 我们只认 HTTP/1.1 文本的解析器会崩 → 页面坏/绕过扫描。
    try:
        ctx.set_alpn_protocols(["http/1.1"])
    except (NotImplementedError, AttributeError):
        pass
    return ctx


def build_mitm_ssl_context(host: str) -> ssl.SSLContext:
    """给一个 host 返回可用于服务端 TLS 的 SSLContext(MITM 用),**按 host LRU 缓存**。

    历史教训(扫描域名变慢的一环):原来**每个 CONNECT** 都重签叶证书 + 写两个文件 +
    从磁盘 ``load_cert_chain`` + 新建 ``SSLContext`` —— 在事件循环上做阻塞磁盘 I/O,且
    每次都是全新 context 故浏览器↔代理无法做 TLS 会话复用,重复访问同一扫描域名要反复全握手。
    现在按 host 缓存 SSLContext 对象:
    - 命中 → 直接复用(零磁盘、零重建);
    - 同一 context 才有共享会话缓存 → 浏览器对同域名的后续 CONNECT 可走简化握手,降延迟。
    ``SSLContext`` 设计上即可被多连接并发共享,无需每连接一个。
    """
    key = (host or "").lower()
    with _ctx_lock:
        ctx = _ctx_cache.get(key)
        if ctx is not None:
            _ctx_cache.move_to_end(key)
            return ctx
    # 构建放在锁外:签证书 + 磁盘 I/O 可能较慢,避免长时间持锁阻塞其它 host 的查询。
    ctx = _make_mitm_ssl_context(host)
    with _ctx_lock:
        existing = _ctx_cache.get(key)
        if existing is not None:
            # 并发期间别处已建好 → 用已有的,丢弃本次(等价,无副作用)
            _ctx_cache.move_to_end(key)
            return existing
        _ctx_cache[key] = ctx
        while len(_ctx_cache) > _CTX_LRU_MAX:
            _ctx_cache.popitem(last=False)
    return ctx


def build_sni_ssl_context(default_host: str = "127.0.0.1") -> ssl.SSLContext:
    """构造支持 SNI 动态签证书的服务端 SSLContext。

    用途:BlockPage HTTPS server 监听 127.0.0.1:443,被拦截域名 DNS 指过来时,
    浏览器 SNI 是该域名(例如 ``www.youtube.com``),需要返回针对该 SNI 签的证书,
    否则浏览器 SAN 不匹配,显示"不是专用连接"。

    实现:SNI 回调里动态调 ``issue_leaf(sni)`` + ``ctx.load_cert_chain``,把
    新签的叶证书加载到一次性 SSLContext 上,然后透传给 OpenSSL。
    """
    # base 用 fresh 版(非缓存):下面要给它挂 sni_callback,若复用了缓存里同 host 的
    # context,这次的回调会污染那个被代理 MITM 共享的 context。每 SNI 的子 context 仍走
    # 缓存版(只是赋给 sock.context,不改动 context 本身,可安全共享)。
    base = _make_mitm_ssl_context(default_host)

    def _sni(sock: ssl.SSLObject, server_name: str | None, _ctx: ssl.SSLContext) -> None:
        if not server_name:
            return  # 没 SNI 用默认证书
        try:
            new_ctx = build_mitm_ssl_context(server_name)
            sock.context = new_ctx
        except Exception as e:
            logger.warning("sni-issue failed host=%r: %r", server_name, e)

    try:
        base.sni_callback = _sni  # type: ignore[attr-defined]  # Python 3.7+
    except AttributeError:
        # 老版本回退:set_servername_callback
        base.set_servername_callback(_sni)  # type: ignore[arg-type]
    return base


# ---------------------------------------------------------------------------
# 安装到 Windows 信任存储
# ---------------------------------------------------------------------------
def _run_certutil(args: list[str]) -> tuple[int, str, str]:
    """跑 certutil, 返回 (code, stdout, stderr)。失败记录详细日志。"""
    try:
        p = subprocess.run(
            ["certutil", *args],
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=30,
        )
        return p.returncode, (p.stdout or ""), (p.stderr or "")
    except FileNotFoundError:
        logger.error("certutil not found on PATH; cannot manage trust store")
        return -1, "", "certutil-not-found"
    except subprocess.TimeoutExpired:
        logger.error("certutil timed out: args=%s", args)
        return -1, "", "timeout"
    except OSError as e:
        logger.error("certutil invocation failed: args=%s err=%r", args, e, exc_info=True)
        return -1, "", repr(e)


def _is_root_ca_in_system_store() -> bool:
    """检查 LocalMachine\\Root 里是否已装过**当前**我们的 CA —— 必须按**指纹**判断。

    ⚠ 历史 bug:这里原来只按 CN("NetGuard Classroom CA")粗筛,只要 store 里有同名证书
    就算"已装"。但 CA 一旦重新生成(CA 文件被删/损坏后 ensure_root_ca 会重建),指纹就变了,
    而旧的同名证书还在 store 里 → 本函数仍返回 True → install_root_to_system 跳过安装新证书 →
    浏览器信任的是**旧 CA**,代理却用**新 CA**签叶证书 → 链校验失败 →
    所有被 MITM 的扫描域名(bing/baidu/msn/新标签页…)全报"你的连接不是专用连接"。
    自检也因为同样的 CN 粗筛而误报"CA 已装入"。改为比对当前文件指纹是否真在 store 里。
    """
    if sys.platform != "win32":
        return False
    thumb = get_root_ca_thumbprint()
    if not thumb:
        return False
    code, out, _ = _run_certutil(["-store", "Root", _CA_SUBJECT_CN])
    if code != 0:
        return False
    # certutil 输出含 "Cert Hash(sha1): xx xx xx ...";去掉所有空白再比对当前指纹(大写无分隔)
    normalized = "".join(out.split()).upper()
    return thumb.upper() in normalized


def install_root_to_system() -> bool:
    """把根 CA 装到 Windows LocalMachine\\Root 信任存储。需要管理员权限。

    - 幂等: 已装过则直接返回 True, 只记录一行 DEBUG。
    - 无权限/certutil 缺失: 记 WARNING, 返回 False, 不抛。
    """
    if sys.platform != "win32":
        return False
    try:
        ensure_root_ca()
    except Exception as e:
        logger.error("install_root_to_system: ensure_root_ca failed: %r", e, exc_info=True)
        return False
    thumb = get_root_ca_thumbprint()
    if _is_root_ca_in_system_store():
        logger.debug("root CA already in system store (sha1=%s)", thumb)
        return True
    # 当前指纹不在 store。若 store 里有**同名但不同指纹**的旧 CA(历次部署/CA 重生成残留),
    # 先清掉再装——否则旧证书占着名字,浏览器可能仍按旧 CA 校验 → 叶证书链不上 → 全站证书错误。
    code0, out0, _ = _run_certutil(["-store", "Root", _CA_SUBJECT_CN])
    if code0 == 0 and _CA_SUBJECT_CN in out0:
        logger.warning(
            "stale '%s' in system store with different thumbprint than current (sha1=%s); "
            "removing before reinstall", _CA_SUBJECT_CN, thumb,
        )
        _run_certutil(["-delstore", "Root", _CA_SUBJECT_CN])
    code, out, err = _run_certutil(["-addstore", "-f", "Root", str(CA_CERT_PATH)])
    if code == 0:
        logger.info("root CA installed to system store (sha1=%s)", thumb)
        return True
    logger.error(
        "install root CA to system store failed: code=%s cert=%s stdout=%s stderr=%s",
        code, CA_CERT_PATH, out.strip()[:500], err.strip()[:500],
    )
    return False


def uninstall_root_from_system() -> bool:
    """从 LocalMachine\\Root 卸载(清理用)。失败详细记日志。"""
    if sys.platform != "win32":
        return False
    code, out, err = _run_certutil(["-delstore", "Root", _CA_SUBJECT_CN])
    if code == 0:
        logger.info("root CA removed from system store")
        return True
    logger.warning(
        "remove root CA from system store failed: code=%s stdout=%s stderr=%s",
        code, out.strip()[:500], err.strip()[:500],
    )
    return False


# ---------------------------------------------------------------------------
# Firefox 信任: 写 distribution/policies.json 启用 ImportEnterpriseRoots
# ---------------------------------------------------------------------------
_FIREFOX_PROGRAM_PATHS = [
    r"C:\Program Files\Mozilla Firefox",
    r"C:\Program Files (x86)\Mozilla Firefox",
]
_FIREFOX_POLICY_FILE = "distribution/policies.json"
_POLICY_MARKER_KEY = "_netguard_classroom"


def _find_firefox_installs() -> list[Path]:
    """扫常见安装位置 + 注册表, 返回 firefox.exe 所在的 Program Files 目录。"""
    found: list[Path] = []
    if sys.platform != "win32":
        return found
    for p in _FIREFOX_PROGRAM_PATHS:
        path = Path(p)
        if (path / "firefox.exe").exists():
            found.append(path)
    # 再从注册表补一下用户自定义安装位置
    try:
        import winreg  # type: ignore[import-not-found]
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for subkey in (
                r"SOFTWARE\Mozilla\Mozilla Firefox",
                r"SOFTWARE\WOW6432Node\Mozilla\Mozilla Firefox",
            ):
                try:
                    with winreg.OpenKey(hive, subkey) as k:
                        ver, _ = winreg.QueryValueEx(k, "CurrentVersion")
                    with winreg.OpenKey(hive, f"{subkey}\\{ver}\\Main") as k:
                        inst, _ = winreg.QueryValueEx(k, "Install Directory")
                    p = Path(inst)
                    if (p / "firefox.exe").exists() and p not in found:
                        found.append(p)
                except OSError:
                    continue
    except ImportError:
        pass
    return found


def _merge_policies(existing: dict, marker: str) -> tuple[dict, bool]:
    """在不破坏用户其他策略的前提下, 保证 Certificates.ImportEnterpriseRoots=true。
    返回 (new_dict, changed)。"""
    changed = False
    policies = existing.get("policies")
    if not isinstance(policies, dict):
        policies = {}
        existing["policies"] = policies
        changed = True
    certs = policies.get("Certificates")
    if not isinstance(certs, dict):
        certs = {}
        policies["Certificates"] = certs
        changed = True
    if certs.get("ImportEnterpriseRoots") is not True:
        certs["ImportEnterpriseRoots"] = True
        changed = True
    doh = policies.get("DNSOverHTTPS")
    want_doh = {"Enabled": False, "Locked": True}
    if doh != want_doh:
        policies["DNSOverHTTPS"] = want_doh
        changed = True
    if existing.get(_POLICY_MARKER_KEY) != marker:
        existing[_POLICY_MARKER_KEY] = marker
        changed = True
    return existing, changed


def install_root_to_firefox() -> dict[str, bool]:
    """为所有检测到的 Firefox 安装写 policies.json 启用 ImportEnterpriseRoots。

    返回 {install_path: success}; 空字典表示没检测到 Firefox(不算失败)。
    """
    results: dict[str, bool] = {}
    if sys.platform != "win32":
        return results
    installs = _find_firefox_installs()
    if not installs:
        logger.debug("no Firefox installation detected; skip policies.json")
        return results

    thumb = get_root_ca_thumbprint() or "unknown"
    marker = f"sha1={thumb}"

    for inst in installs:
        policy_path = inst / _FIREFOX_POLICY_FILE
        key = str(inst)
        try:
            policy_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            logger.error(
                "firefox mkdir failed (likely no admin on Program Files): path=%s err=%r",
                policy_path.parent, e,
            )
            results[key] = False
            continue

        existing: dict = {}
        if policy_path.exists():
            try:
                existing = json.loads(policy_path.read_text(encoding="utf-8"))
                if not isinstance(existing, dict):
                    logger.warning(
                        "firefox policies.json is not an object, overwriting: path=%s",
                        policy_path,
                    )
                    existing = {}
            except (OSError, json.JSONDecodeError) as e:
                logger.warning(
                    "read firefox policies.json failed, will rewrite: path=%s err=%r",
                    policy_path, e,
                )
                existing = {}

        new_policies, changed = _merge_policies(existing, marker)
        if not changed:
            logger.debug("firefox policies.json already up-to-date: path=%s", policy_path)
            results[key] = True
            continue

        try:
            policy_path.write_text(
                json.dumps(new_policies, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            logger.info(
                "firefox policies.json written: install=%s (ImportEnterpriseRoots=true, sha1=%s)",
                inst, thumb,
            )
            results[key] = True
        except OSError as e:
            logger.error(
                "write firefox policies.json failed (no admin on Program Files?): path=%s err=%r",
                policy_path, e, exc_info=True,
            )
            results[key] = False
    return results


def uninstall_root_from_firefox() -> None:
    """清理 Firefox policies.json 里我们加的标记; 其他策略保留。"""
    if sys.platform != "win32":
        return
    for inst in _find_firefox_installs():
        policy_path = inst / _FIREFOX_POLICY_FILE
        if not policy_path.exists():
            continue
        try:
            data = json.loads(policy_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            logger.warning(
                "read firefox policies.json during uninstall failed: path=%s err=%r",
                policy_path, e,
            )
            continue
        if not isinstance(data, dict):
            continue
        if data.get(_POLICY_MARKER_KEY) is None:
            # 非我们写的, 不碰
            continue
        # 只撤我们确认添加的键; 保留用户其他策略
        policies = data.get("policies") or {}
        certs = policies.get("Certificates") or {}
        if isinstance(certs, dict) and certs.get("ImportEnterpriseRoots") is True:
            # 我们没法确定 ImportEnterpriseRoots 是不是原本就有, 保守起见保留它;
            # 只删我们注入的 DNSOverHTTPS 与标记键。
            pass
        if isinstance(policies, dict):
            doh = policies.get("DNSOverHTTPS")
            if isinstance(doh, dict) and doh.get("Enabled") is False and doh.get("Locked") is True:
                policies.pop("DNSOverHTTPS", None)
        data.pop(_POLICY_MARKER_KEY, None)
        try:
            policy_path.write_text(
                json.dumps(data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            logger.info("firefox policies.json marker removed: install=%s", inst)
        except OSError as e:
            logger.warning(
                "uninstall firefox policy marker failed: path=%s err=%r", policy_path, e,
            )


# ---------------------------------------------------------------------------
# 一键装: 系统根 + Firefox 策略, 统一返回信息供 runtime 决定是否继续
# ---------------------------------------------------------------------------
def install_trust_everywhere() -> dict:
    """对外唯一入口: 尝试把 CA 装到所有支持的位置。

    返回形如 {"system": True, "firefox": {"C:/.../Firefox": True}}。
    任一环节失败都只记录, 不抛异常。runtime 可据此决定是否降级。
    """
    result: dict = {"system": False, "firefox": {}}
    if sys.platform != "win32":
        return result
    try:
        ensure_root_ca()
    except Exception as e:
        logger.error("install_trust_everywhere: ensure_root_ca failed: %r", e, exc_info=True)
        return result
    result["system"] = install_root_to_system()
    result["firefox"] = install_root_to_firefox()
    return result

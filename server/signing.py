"""Ed25519 签名模块 —— 更新包签名与验证。

服务器首次启动时自动生成密钥对，私钥存储在数据目录下。
公钥通过配置或 WebSocket 分发给客户端。
"""
from __future__ import annotations

import base64
import logging
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from .config import get_config, get_data_dir

logger = logging.getLogger(__name__)

_PRIVATE_KEY_FILENAME = "update_signing_key.pem"
_cached_private_key: Optional[Ed25519PrivateKey] = None
_cached_public_key: Optional[Ed25519PublicKey] = None


def _key_path() -> Path:
    cfg = get_config()
    custom = cfg.updates.signing_key_path
    if custom:
        return Path(custom)
    return get_data_dir() / _PRIVATE_KEY_FILENAME


def _save_private_key(key: Ed25519PrivateKey, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    path.write_bytes(pem)
    logger.info("Ed25519 private key saved to %s", path)


def _load_private_key(path: Path) -> Ed25519PrivateKey:
    pem = path.read_bytes()
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError(f"Expected Ed25519PrivateKey, got {type(key).__name__}")
    return key


def get_or_create_keypair() -> Tuple[Ed25519PrivateKey, Ed25519PublicKey]:
    """加载或生成 Ed25519 密钥对。结果缓存在进程内存中。"""
    global _cached_private_key, _cached_public_key
    if _cached_private_key is not None and _cached_public_key is not None:
        return _cached_private_key, _cached_public_key

    path = _key_path()
    if path.exists():
        _cached_private_key = _load_private_key(path)
        logger.info("Loaded Ed25519 signing key from %s", path)
    else:
        _cached_private_key = Ed25519PrivateKey.generate()
        _save_private_key(_cached_private_key, path)
        logger.info("Generated new Ed25519 signing key at %s", path)

    _cached_public_key = _cached_private_key.public_key()
    return _cached_private_key, _cached_public_key


def get_public_key_pem() -> str:
    """返回 PEM 编码的公钥字符串（适合写入配置或通过网络传输）。"""
    _, pub = get_or_create_keypair()
    pem_bytes = pub.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return pem_bytes.decode("ascii").strip()


def sign_manifest(manifest_bytes: bytes) -> str:
    """用私钥对 manifest 字节签名，返回 base64 编码的签名。"""
    priv, _ = get_or_create_keypair()
    sig = priv.sign(manifest_bytes)
    return base64.b64encode(sig).decode("ascii")


def verify_signature(manifest_bytes: bytes, signature_b64: str,
                     public_key_pem: str) -> bool:
    """验证签名（服务端自检或测试用）。"""
    try:
        pub = serialization.load_pem_public_key(public_key_pem.encode("ascii"))
        if not isinstance(pub, Ed25519PublicKey):
            return False
        sig = base64.b64decode(signature_b64)
        pub.verify(sig, manifest_bytes)
        return True
    except Exception:
        return False


def rotate_keypair() -> str:
    """轮换密钥对：旧私钥归档，生成新密钥对，返回新公钥 PEM。"""
    global _cached_private_key, _cached_public_key
    path = _key_path()

    # 归档旧密钥
    if path.exists():
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        archive = path.with_suffix(f".pem.{ts}.bak")
        shutil.copy2(path, archive)
        logger.info("Archived old signing key to %s", archive)

    # 生成新密钥
    _cached_private_key = Ed25519PrivateKey.generate()
    _cached_public_key = _cached_private_key.public_key()
    _save_private_key(_cached_private_key, path)
    logger.info("Rotated to new Ed25519 signing key")

    return get_public_key_pem()

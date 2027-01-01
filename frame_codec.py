"""
屏幕广播二进制帧编解码 (服务端 + 客户端共享)
=============================================

为绕过 JSON+base64 的开销, 高频帧走独立二进制协议。
普通命令/同步消息仍走原有 AES-GCM JSON 通道 (community_wire.seal_command)。

两种 wire format
---------------

教师 WebUI → 服务端 admin WS (明文, admin WS 已 JWT 鉴权):
    magic_raw(4) = b"BCFR"
    header_len(4, BE uint32)
    header_json(utf-8 bytes)
    payload(NALU/MJPEG bytes)

服务端 → 学生 device WS (AES-GCM 加密, 复用 Session.session_key):
    magic_enc(4) = b"BCFE"
    nonce(12)
    ciphertext (含 GCM tag)

    解出后 plaintext:
        header_len(4, BE uint32)
        header_json(utf-8 bytes)
        payload bytes

header_json 约定字段
-------------------
    type        "broadcast_frame"
    session_id  str
    codec       "h264" | "vp8" | "mjpeg" | "mjpeg_tiles" (兜底)
    key         bool, 是否为关键帧/IDR
    seq         int, 单调递增帧号
    w / h       int, 编码分辨率
    ts          int, 采集时间戳毫秒
    paused      bool, 教师暂停时为 True (无 payload, 学生端显示占位)
    -- mjpeg_tiles 兜底时额外:
    grid        [gx, gy]
    full        bool
    tiles       [{i: int, len: int}, ...]   payload 是各 tile JPEG 拼接

设计注记
-------
- 不在二进制协议里塞控制消息 (keyframe_request, quality_hint 等),
  这些仍走 JSON, 走原通道。低频, 不值得拆。
- 帧 seq 由服务端注入到 header_json (与原 v1/v2 JSON 帧行为一致)。
- 加密层独立于 community_wire.seal_command (那里 plaintext 强制 JSON, 这里要带 bytes)。
"""
from __future__ import annotations

from collections import OrderedDict
import json
import os
import struct
import threading
from typing import Any, Optional, Tuple

MAGIC_RAW = b"BCFR"
MAGIC_ENC = b"BCFE"

_AESGCM_CLS: Any = None
_CIPHER_CACHE_LOCK = threading.Lock()
_CIPHER_CACHE: "OrderedDict[bytes, Any]" = OrderedDict()
_CIPHER_CACHE_MAX = 64


def _get_aesgcm(session_key: bytes) -> Any:
    """Return a cached AESGCM instance for `session_key` (thread-safe LRU)."""
    global _AESGCM_CLS
    key_bytes = session_key if isinstance(session_key, bytes) else bytes(session_key)
    with _CIPHER_CACHE_LOCK:
        cached = _CIPHER_CACHE.get(key_bytes)
        if cached is not None:
            _CIPHER_CACHE.move_to_end(key_bytes)
            return cached
        if _AESGCM_CLS is None:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            _AESGCM_CLS = AESGCM
        cipher = _AESGCM_CLS(key_bytes)
        _CIPHER_CACHE[key_bytes] = cipher
        if len(_CIPHER_CACHE) > _CIPHER_CACHE_MAX:
            _CIPHER_CACHE.popitem(last=False)
        return cipher


class FrameCodecError(Exception):
    """二进制帧解析失败"""


def is_raw_frame(raw: bytes) -> bool:
    mv = memoryview(raw)
    return len(mv) >= 4 and mv[:4] == MAGIC_RAW


def is_enc_frame(raw: bytes) -> bool:
    mv = memoryview(raw)
    return len(mv) >= 4 and mv[:4] == MAGIC_ENC


def is_broadcast_frame(raw: bytes) -> bool:
    return is_raw_frame(raw) or is_enc_frame(raw)


def pack_raw_frame(header: dict, payload: bytes) -> bytes:
    """构造明文帧 (教师 WebUI → 服务端 admin WS)"""
    header_bytes = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    p_mv = memoryview(payload)
    out = bytearray(8 + len(header_bytes) + len(p_mv))
    out[0:4] = MAGIC_RAW
    struct.pack_into(">I", out, 4, len(header_bytes))
    out[8:8 + len(header_bytes)] = header_bytes
    if p_mv:
        out[8 + len(header_bytes):] = p_mv
    return bytes(out)


def unpack_raw_frame(raw: bytes) -> Tuple[dict, bytes]:
    """解析明文帧。Raises FrameCodecError"""
    mv = memoryview(raw)
    if len(mv) < 4 or mv[:4] != MAGIC_RAW:
        raise FrameCodecError("magic mismatch")
    if len(mv) < 8:
        raise FrameCodecError("frame too short")
    header_len = struct.unpack_from(">I", mv, 4)[0]
    if header_len > 64 * 1024 or 8 + header_len > len(mv):
        raise FrameCodecError(f"invalid header_len {header_len}")
    try:
        header = json.loads(bytes(mv[8:8 + header_len]).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FrameCodecError(f"bad header json: {exc}") from exc
    payload = raw[8 + header_len:] if isinstance(raw, bytes) else bytes(mv[8 + header_len:])
    return header, payload


def seal_enc_frame(session_key: bytes, header: dict, payload: bytes) -> bytes:
    """构造加密帧 (服务端 → 学生 device WS)。
    session_key: community_wire.Session.session_key (32 bytes)
    """
    aesgcm = _get_aesgcm(session_key)
    header_bytes = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    h_len = len(header_bytes)
    p_mv = memoryview(payload)
    pt_buf = bytearray(4 + h_len + len(p_mv))
    struct.pack_into(">I", pt_buf, 0, h_len)
    pt_buf[4:4 + h_len] = header_bytes
    if p_mv:
        pt_buf[4 + h_len:] = p_mv
    nonce = os.urandom(12)
    ciphertext = aesgcm.encrypt(nonce, memoryview(pt_buf), None)
    return MAGIC_ENC + nonce + ciphertext


def open_enc_frame(session_key: bytes, raw: bytes) -> Tuple[dict, bytes]:
    """解析加密帧。Raises FrameCodecError"""
    mv = memoryview(raw)
    if len(mv) < 4 or mv[:4] != MAGIC_ENC:
        raise FrameCodecError("magic mismatch")
    if len(mv) < 4 + 12 + 16:
        raise FrameCodecError("frame too short")
    aesgcm = _get_aesgcm(session_key)
    nonce = mv[4:16]
    ciphertext = mv[16:]
    try:
        plaintext = aesgcm.decrypt(nonce, ciphertext, None)
    except Exception as exc:
        raise FrameCodecError("decrypt failed") from exc
    pt_mv = memoryview(plaintext)
    if len(pt_mv) < 4:
        raise FrameCodecError("plaintext too short")
    header_len = struct.unpack_from(">I", pt_mv, 0)[0]
    if header_len > 64 * 1024 or 4 + header_len > len(pt_mv):
        raise FrameCodecError(f"invalid header_len {header_len}")
    try:
        header = json.loads(bytes(pt_mv[4:4 + header_len]).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FrameCodecError(f"bad header json: {exc}") from exc
    payload = plaintext[4 + header_len:]
    return header, payload

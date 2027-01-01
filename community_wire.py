"""Classroom Control Community Edition — wire authentication and encryption.

Pure-Python implementation compatible with ``native/common/wire_crypto.cpp``
and ``frame_codec.py``. Requires no license file, hardware binding, or
compiled binary extension: server and client only share ``secret_key`` in
their YAML configs and derive a community-scoped wire secret automatically.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import struct
import threading
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

COMMUNITY_WIRE_DOMAIN = "open-classroom-ce-v1:"
COMMUNITY_COMM_PREFIX = "ce:v1:"


class MessageIntegrityError(Exception):
    """Raised when HMAC, AES-GCM tag, or monotonic sequence verification fails."""


def derive_community_comm_secret(secret_key: str) -> str:
    """Derive a deterministic community-edition wire secret from ``secret_key``.

    Bit-identical to ``classroom::derive_community_comm_secret`` in
    ``native/common/wire_crypto.cpp``.
    """
    raw = (COMMUNITY_WIRE_DOMAIN + (secret_key or "")).encode("utf-8")
    return COMMUNITY_COMM_PREFIX + hashlib.sha256(raw).hexdigest()


def generate_challenge() -> str:
    """Generate a 32-byte random hex challenge for WebSocket handshake."""
    return secrets.token_hex(32)


def sign_challenge(challenge: str, comm_secret: str, secret_key: str) -> str:
    """Compute the client challenge response HMAC-SHA256 hex digest."""
    derived = hmac.new(
        (comm_secret or "").encode("utf-8"),
        (secret_key or "").encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return hmac.new(derived, (challenge or "").encode("utf-8"), hashlib.sha256).hexdigest()


def verify_challenge_response(
    challenge: str,
    response: str,
    comm_secret: str,
    secret_key: str,
) -> bool:
    """Constant-time verification of a client's challenge response."""
    if not challenge or not response:
        return False
    expected = sign_challenge(challenge, comm_secret, secret_key)
    return hmac.compare_digest(expected, str(response))


def make_server_proof(
    challenge: str,
    client_nonce: str,
    comm_secret: str,
    secret_key: str,
) -> str:
    """Compute the server's mutual-authentication proof."""
    derived = hmac.new(
        (comm_secret or "").encode("utf-8"),
        (secret_key or "").encode("utf-8"),
        hashlib.sha256,
    ).digest()
    payload = f"server|{challenge}|{client_nonce}".encode("utf-8")
    return hmac.new(derived, payload, hashlib.sha256).hexdigest()


def verify_server_proof(
    proof: str,
    challenge: str,
    client_nonce: str,
    comm_secret: str,
    secret_key: str,
) -> bool:
    if not proof:
        return False
    expected = make_server_proof(challenge, client_nonce, comm_secret, secret_key)
    return hmac.compare_digest(expected, str(proof))


@dataclass
class Session:
    """Thread-safe authenticated/encrypted WebSocket wire session."""

    session_key: bytes

    def __post_init__(self) -> None:
        if len(self.session_key) != 32:
            raise ValueError("session_key must be 32 bytes")
        self._gcm = AESGCM(self.session_key)
        self._send_lock = threading.Lock()
        self._recv_lock = threading.Lock()
        self._send_seq = 0
        self._recv_seq = 0

    def next_send_seq(self) -> int:
        with self._send_lock:
            self._send_seq += 1
            return self._send_seq

    def accept_recv_seq(self, seq: int) -> None:
        if not isinstance(seq, int) or isinstance(seq, bool) or seq <= 0:
            raise MessageIntegrityError("missing or non-positive sequence number")
        with self._recv_lock:
            if seq <= self._recv_seq:
                raise MessageIntegrityError(
                    f"stale sequence number: got {seq}, last {self._recv_seq}"
                )
            self._recv_seq = seq


def create_session(comm_secret: str, challenge: str) -> Session:
    """Derive a 32-byte AES-256-GCM / HMAC-SHA256 session key from handshake."""
    key = hmac.new(
        (comm_secret or "").encode("utf-8"),
        (challenge or "").encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return Session(session_key=key)


def wrap_message(session: Session, payload: str) -> str:
    """Wrap a JSON control string in an HMAC-SHA256 envelope with monotonic seq."""
    seq = session.next_send_seq()
    payload_bytes = payload.encode("utf-8")
    mac_input = payload_bytes + struct.pack(">Q", seq)
    mac = hmac.new(session.session_key, mac_input, hashlib.sha256).hexdigest()
    return json.dumps(
        {"p": payload, "s": seq, "h": mac},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def unwrap_message(session: Session, raw_envelope: str) -> str:
    """Verify HMAC and strictly increasing sequence number, returning payload."""
    try:
        env = json.loads(raw_envelope)
    except Exception as exc:
        raise MessageIntegrityError(f"invalid envelope json: {exc}") from exc
    if not isinstance(env, dict):
        raise MessageIntegrityError("envelope is not an object")
    payload = env.get("p")
    seq = env.get("s")
    mac = env.get("h")
    if not isinstance(payload, str) or not isinstance(seq, int) or isinstance(seq, bool) or not isinstance(mac, str):
        raise MessageIntegrityError("missing or invalid envelope fields")
    if seq <= 0:
        raise MessageIntegrityError("non-positive sequence number")

    mac_input = payload.encode("utf-8") + struct.pack(">Q", seq)
    expected = hmac.new(session.session_key, mac_input, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, mac):
        raise MessageIntegrityError("hmac mismatch")
    session.accept_recv_seq(seq)
    return payload


def seal_command(
    session: Session,
    module: str,
    action: str,
    data: Any,
    msg_type: str = "command",
    request_id: str = "",
) -> bytes:
    """Encrypt a command/sync payload with AES-256-GCM (nonce[12] + ciphertext + tag)."""
    seq = session.next_send_seq()
    obj: dict[str, Any] = {
        "t": str(msg_type or "command"),
        "m": str(module or ""),
        "a": str(action or ""),
        "d": data if data is not None else {},
        "s": seq,
    }
    if request_id:
        obj["r"] = str(request_id)
    pt = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    nonce = os.urandom(12)
    return nonce + session._gcm.encrypt(nonce, pt, None)


def open_command(session: Session, raw: bytes) -> dict[str, Any]:
    """Decrypt and validate a sealed command/sync message."""
    if not isinstance(raw, (bytes, bytearray, memoryview)) or len(raw) < 28:
        raise MessageIntegrityError("ciphertext too short")
    mv = memoryview(raw)
    try:
        pt = session._gcm.decrypt(bytes(mv[:12]), bytes(mv[12:]), None)
    except Exception as exc:
        raise MessageIntegrityError("aes-gcm decrypt failed") from exc
    try:
        obj = json.loads(pt.decode("utf-8"))
    except Exception as exc:
        raise MessageIntegrityError(f"decrypted payload invalid json: {exc}") from exc
    if not isinstance(obj, dict):
        raise MessageIntegrityError("decrypted payload is not an object")
    session.accept_recv_seq(obj.get("s"))
    if "t" in obj:
        return {
            "type": obj.get("t", ""),
            "module": obj.get("m", ""),
            "action": obj.get("a", ""),
            "data": obj.get("d", {}),
            "request_id": obj.get("r", ""),
        }
    return obj


def seal_response(session: Session, response: dict[str, Any]) -> bytes:
    """Encrypt a client response dict with AES-256-GCM."""
    if not isinstance(response, dict):
        raise ValueError("response must be a dict")
    seq = session.next_send_seq()
    payload = dict(response)
    payload["s"] = seq
    pt = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    nonce = os.urandom(12)
    return nonce + session._gcm.encrypt(nonce, pt, None)


def open_response(session: Session, raw: bytes) -> dict[str, Any]:
    """Decrypt and validate a sealed client response."""
    if not isinstance(raw, (bytes, bytearray, memoryview)) or len(raw) < 28:
        raise MessageIntegrityError("ciphertext too short")
    mv = memoryview(raw)
    try:
        pt = session._gcm.decrypt(bytes(mv[:12]), bytes(mv[12:]), None)
    except Exception as exc:
        raise MessageIntegrityError("aes-gcm decrypt failed") from exc
    try:
        obj = json.loads(pt.decode("utf-8"))
    except Exception as exc:
        raise MessageIntegrityError(f"decrypted response invalid json: {exc}") from exc
    if not isinstance(obj, dict):
        raise MessageIntegrityError("decrypted response is not an object")
    session.accept_recv_seq(obj.get("s"))
    obj.pop("s", None)
    return obj

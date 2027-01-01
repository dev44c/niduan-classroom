"""通行密钥 (Passkey / WebAuthn) —— py_webauthn 之上的薄包装。

数据模型：
- ``user_passkeys`` 一条记录 = 一个浏览器/平台认证器上的凭据。一个用户可以
  绑多个（PC + 手机 + 安全钥匙）。
- ``auth_webauthn_challenges`` 短期挑战值：注册/登录时服务端下发 ``challenge``，
  写一行；客户端签名回传后核对挑战值是否在表里、未过期、purpose 对得上。
  消费后立即删除（防重放）。

usernameless 流程（discoverable / resident credential）：
- 登录页不输用户名，直接点 "Passkey 登录" → 服务端给一个不带
  ``allow_credentials`` 的挑战 → 浏览器让用户从已绑定的所有 passkey 里挑 →
  签名回传时 credential.response.userHandle 携带绑定时写入的 user_id。
- 服务端用 credential_id 反查 user_passkeys.user_id，无需用户预先输用户名。

异常处理基线：
- py_webauthn 未安装 → ``passkey_available()`` 返回 False，所有路由返回 503。
- 解析失败 / 验证失败 → 统一返回 ``ValueError``，路由层包成 401。
- 克隆检测：``sign_count`` 不再单调递增视为克隆，吊销该凭据（删行）+ 写
  audit log，等同要求用户重新绑定。
"""
from __future__ import annotations

import base64
import json
import logging
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from .config import get_config
from .db.crud import now_iso
from .db.models import get_db

logger = logging.getLogger(__name__)


try:  # pragma: no cover - 库未装时退化为 503 模式
    import webauthn  # type: ignore
    from webauthn.helpers.structs import (  # type: ignore
        AuthenticatorSelectionCriteria,
        PublicKeyCredentialDescriptor,
        ResidentKeyRequirement,
        UserVerificationRequirement,
        AuthenticatorTransport,
    )
    from webauthn.helpers.cose import COSEAlgorithmIdentifier  # type: ignore
    _WEBAUTHN_OK = True
except ImportError:  # pragma: no cover
    webauthn = None  # type: ignore
    _WEBAUTHN_OK = False


def passkey_available() -> bool:
    return _WEBAUTHN_OK


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(s: str) -> bytes:
    s = s or ""
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode((s + pad).encode("ascii"))


@dataclass
class PasskeyRow:
    id: int
    user_id: int
    credential_id: bytes
    public_key: bytes
    sign_count: int
    transports: str
    aaguid: str
    nickname: str
    created_at: str
    last_used_at: str


def _row_to_passkey(row: sqlite3.Row) -> PasskeyRow:
    return PasskeyRow(
        id=int(row["id"]),
        user_id=int(row["user_id"]),
        credential_id=bytes(row["credential_id"]),
        public_key=bytes(row["public_key"]),
        sign_count=int(row["sign_count"]),
        transports=str(row["transports"] or ""),
        aaguid=str(row["aaguid"] or ""),
        nickname=str(row["nickname"] or ""),
        created_at=str(row["created_at"] or ""),
        last_used_at=str(row["last_used_at"] or ""),
    )


def list_user_passkeys(user_id: int) -> List[PasskeyRow]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM user_passkeys WHERE user_id=? ORDER BY created_at DESC",
            (user_id,),
        ).fetchall()
    return [_row_to_passkey(r) for r in rows]


def delete_passkey(user_id: int, passkey_id: int) -> bool:
    with get_db() as conn:
        cur = conn.execute(
            "DELETE FROM user_passkeys WHERE id=? AND user_id=?",
            (passkey_id, user_id),
        )
        conn.commit()
        return (cur.rowcount or 0) > 0


def rename_passkey(user_id: int, passkey_id: int, nickname: str) -> bool:
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE user_passkeys SET nickname=? WHERE id=? AND user_id=?",
            ((nickname or "")[:64], passkey_id, user_id),
        )
        conn.commit()
        return (cur.rowcount or 0) > 0


def user_has_passkey(user_id: int) -> bool:
    with get_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM user_passkeys WHERE user_id=? LIMIT 1", (user_id,)
        ).fetchone()
        return row is not None


# ---------------------------------------------------------------------------
# Challenge 存储
# ---------------------------------------------------------------------------

def _save_challenge(challenge: bytes, user_id: int, purpose: str) -> None:
    cfg = get_config().auth.webauthn
    ttl = max(60, int(cfg.challenge_ttl_sec))
    expires = (datetime.now() + timedelta(seconds=ttl)).isoformat(timespec="seconds")
    with get_db() as conn:
        # 顺手清理过期挑战
        conn.execute(
            "DELETE FROM auth_webauthn_challenges WHERE expires_at<?",
            (now_iso(),),
        )
        conn.execute(
            "INSERT INTO auth_webauthn_challenges"
            "(challenge, user_id, purpose, created_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (_b64u_encode(challenge), user_id, purpose, now_iso(), expires),
        )
        conn.commit()


def _consume_challenge(challenge_b64: str, purpose: str) -> Optional[int]:
    """返回当时绑定的 user_id；找不到或过期返回 None。"""
    now = now_iso()
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, user_id, expires_at FROM auth_webauthn_challenges "
            "WHERE challenge=? AND purpose=?",
            (challenge_b64, purpose),
        ).fetchone()
        if row is None:
            return None
        if str(row["expires_at"]) < now:
            conn.execute(
                "DELETE FROM auth_webauthn_challenges WHERE id=?", (int(row["id"]),)
            )
            conn.commit()
            return None
        user_id = int(row["user_id"])
        conn.execute("DELETE FROM auth_webauthn_challenges WHERE id=?", (int(row["id"]),))
        conn.commit()
        return user_id


# ---------------------------------------------------------------------------
# 注册
# ---------------------------------------------------------------------------

def begin_registration(user_id: int, username: str) -> Dict[str, Any]:
    """生成注册选项（含挑战值），落地挑战值待 verify。

    返回 dict 形态的 PublicKeyCredentialCreationOptions（base64url 字段）。
    """
    if not _WEBAUTHN_OK:
        raise RuntimeError("py_webauthn 库不可用，无法启用 Passkey")
    cfg = get_config().auth.webauthn

    # 排除已绑定的 credential，避免重复绑定同一个认证器
    existing = list_user_passkeys(user_id)
    exclude = [
        PublicKeyCredentialDescriptor(id=p.credential_id) for p in existing
    ]

    options = webauthn.generate_registration_options(
        rp_id=cfg.rp_id,
        rp_name=cfg.rp_name,
        user_id=str(user_id).encode("utf-8"),
        user_name=username,
        user_display_name=username,
        exclude_credentials=exclude,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=(
                UserVerificationRequirement.REQUIRED
                if cfg.require_user_verification
                else UserVerificationRequirement.PREFERRED
            ),
        ),
        supported_pub_key_algs=[
            COSEAlgorithmIdentifier.ECDSA_SHA_256,
            COSEAlgorithmIdentifier.RSASSA_PKCS1_v1_5_SHA_256,
        ],
    )
    _save_challenge(options.challenge, user_id, "register")
    return json.loads(webauthn.options_to_json(options))


def complete_registration(
    user_id: int, credential: Dict[str, Any], nickname: str = ""
) -> int:
    """核验注册响应并落库，返回 user_passkeys.id。

    失败抛 ValueError；调用方包成 HTTP 400。
    """
    if not _WEBAUTHN_OK:
        raise RuntimeError("py_webauthn 库不可用，无法启用 Passkey")
    cfg = get_config().auth.webauthn

    try:
        client_data_b64 = credential["response"]["clientDataJSON"]
        client_data = json.loads(_b64u_decode(client_data_b64))
        challenge_b64 = client_data.get("challenge") or ""
    except (KeyError, ValueError) as exc:
        raise ValueError(f"凭据格式错误: {exc}")

    bound_user = _consume_challenge(challenge_b64, "register")
    if bound_user is None or bound_user != user_id:
        raise ValueError("挑战值无效或已过期")

    expected_origins = list(cfg.allowed_origins) if cfg.allowed_origins else None
    if not expected_origins:
        raise ValueError("server_config.yaml: auth.webauthn.allowed_origins 未配置")

    verification = webauthn.verify_registration_response(
        credential=credential,
        expected_challenge=_b64u_decode(challenge_b64),
        expected_origin=expected_origins,
        expected_rp_id=cfg.rp_id,
        require_user_verification=cfg.require_user_verification,
    )

    transports_raw: List[str] = []
    try:
        resp_transports = credential["response"].get("transports") or []
        transports_raw = [str(t) for t in resp_transports]
    except Exception:
        pass

    with get_db() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO user_passkeys"
                "(user_id, credential_id, public_key, sign_count, transports, aaguid,"
                " nickname, created_at, last_used_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, '')",
                (
                    user_id,
                    bytes(verification.credential_id),
                    bytes(verification.credential_public_key),
                    int(verification.sign_count or 0),
                    ",".join(transports_raw),
                    getattr(verification, "aaguid", "") or "",
                    (nickname or "").strip()[:64] or "未命名设备",
                    now_iso(),
                ),
            )
            conn.commit()
            return int(cur.lastrowid)
        except sqlite3.IntegrityError:
            raise ValueError("该认证器已绑定到当前账户")


# ---------------------------------------------------------------------------
# 登录
# ---------------------------------------------------------------------------

def begin_authentication(user_id: Optional[int] = None) -> Dict[str, Any]:
    """生成登录挑战。``user_id=None`` 表示 usernameless（浏览器自挑）。"""
    if not _WEBAUTHN_OK:
        raise RuntimeError("py_webauthn 库不可用，无法启用 Passkey")
    cfg = get_config().auth.webauthn

    allow: Optional[List[PublicKeyCredentialDescriptor]] = None
    if user_id is not None:
        rows = list_user_passkeys(user_id)
        if not rows:
            raise ValueError("当前用户未绑定通行密钥")
        allow = [PublicKeyCredentialDescriptor(id=r.credential_id) for r in rows]

    options = webauthn.generate_authentication_options(
        rp_id=cfg.rp_id,
        allow_credentials=allow,
        user_verification=(
            UserVerificationRequirement.REQUIRED
            if cfg.require_user_verification
            else UserVerificationRequirement.PREFERRED
        ),
    )
    _save_challenge(options.challenge, user_id or 0, "login")
    return json.loads(webauthn.options_to_json(options))


@dataclass
class PasskeyLoginResult:
    user_id: int
    passkey_id: int
    new_sign_count: int


def complete_authentication(credential: Dict[str, Any]) -> PasskeyLoginResult:
    """核验登录响应；成功返回 user_id；失败抛 ValueError。

    同时做克隆检测：``new_sign_count <= 旧 sign_count`` 视为认证器被复制，
    立刻删除该凭据（强制用户重新绑定）。
    """
    if not _WEBAUTHN_OK:
        raise RuntimeError("py_webauthn 库不可用，无法启用 Passkey")
    cfg = get_config().auth.webauthn

    try:
        cred_id_b64 = credential.get("id") or credential.get("rawId") or ""
        client_data_b64 = credential["response"]["clientDataJSON"]
        client_data = json.loads(_b64u_decode(client_data_b64))
        challenge_b64 = client_data.get("challenge") or ""
    except (KeyError, ValueError) as exc:
        raise ValueError(f"凭据格式错误: {exc}")

    if not cred_id_b64:
        raise ValueError("凭据缺少 credentialId")

    # 反查 passkey 行
    cred_id_bytes = _b64u_decode(cred_id_b64)
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM user_passkeys WHERE credential_id=?", (cred_id_bytes,)
        ).fetchone()
    if row is None:
        raise ValueError("未识别的凭据")
    pk = _row_to_passkey(row)

    bound_user = _consume_challenge(challenge_b64, "login")
    if bound_user is None:
        raise ValueError("挑战值无效或已过期")
    # bound_user==0 表示 usernameless（注册时未指定具体用户）；否则必须一致
    if bound_user != 0 and bound_user != pk.user_id:
        raise ValueError("挑战值与凭据归属不匹配")

    expected_origins = list(cfg.allowed_origins) if cfg.allowed_origins else None
    if not expected_origins:
        raise ValueError("server_config.yaml: auth.webauthn.allowed_origins 未配置")

    verification = webauthn.verify_authentication_response(
        credential=credential,
        expected_challenge=_b64u_decode(challenge_b64),
        expected_rp_id=cfg.rp_id,
        expected_origin=expected_origins,
        credential_public_key=pk.public_key,
        credential_current_sign_count=pk.sign_count,
        require_user_verification=cfg.require_user_verification,
    )
    new_count = int(verification.new_sign_count or 0)

    # 克隆检测（除非认证器本身就报 0 表示不实现 sign_count）
    if pk.sign_count > 0 and new_count <= pk.sign_count:
        with get_db() as conn:
            conn.execute("DELETE FROM user_passkeys WHERE id=?", (pk.id,))
            conn.commit()
        logger.error(
            "passkey clone detected user_id=%s passkey_id=%s old=%s new=%s",
            pk.user_id, pk.id, pk.sign_count, new_count,
        )
        raise ValueError("检测到认证器异常，凭据已作废，请重新绑定")

    with get_db() as conn:
        conn.execute(
            "UPDATE user_passkeys SET sign_count=?, last_used_at=? WHERE id=?",
            (new_count, now_iso(), pk.id),
        )
        conn.commit()

    return PasskeyLoginResult(
        user_id=pk.user_id, passkey_id=pk.id, new_sign_count=new_count
    )


def cleanup_expired_challenges() -> int:
    """周期清理：删除过期挑战。"""
    threshold = now_iso()
    try:
        with get_db() as conn:
            cur = conn.execute(
                "DELETE FROM auth_webauthn_challenges WHERE expires_at<?",
                (threshold,),
            )
            conn.commit()
            return cur.rowcount or 0
    except sqlite3.Error as exc:
        logger.warning("cleanup_expired_challenges failed: %s", exc)
        return 0

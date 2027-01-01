"""动态口令 (TOTP) + 备份码。

存储模型：
- ``user_totp``：每用户最多一行。``secret_enc`` 用 Fernet 加密
  （密钥由 jwt_secret 派生，常驻进程内存）；``enabled=0`` 表示绑定流程
  进行到了"扫码但还没确认 code"那一步，必须再走 ``confirm_enrollment``
  传入一次正确 code 才会 enabled=1。
- ``user_backup_codes``：明文备份码只在生成时一次性返回给用户；落地是
  pbkdf2 hash。每条码消费后 used_at 落地，再次提交即拒。

防重放：TOTP 是 30 秒滚动窗口；同一窗口里同一 code 被多次提交属于重放。
用 ``last_used_code`` 字段记录上次成功消费的 code，校验时拒绝完全相同
的 code（即使时钟仍在同一个窗口内）。

加密密钥由 jwt_secret 派生而来。后果：jwt_secret 一旦轮换，所有 TOTP
secret 都会无法解密。文档需要明确这一点。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import sqlite3
from dataclasses import dataclass
from typing import List, Optional, Tuple

try:
    import pyotp  # type: ignore
except ImportError:  # pragma: no cover
    pyotp = None  # type: ignore

try:
    from cryptography.fernet import Fernet, InvalidToken  # type: ignore
except ImportError:  # pragma: no cover
    Fernet = None  # type: ignore
    InvalidToken = Exception  # type: ignore

from .config import get_config
from .db.crud import hash_password as _pbkdf2_hash, now_iso
from .db.models import get_db

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Fernet 密钥派生
# ---------------------------------------------------------------------------

_FERNET_SALT = b"classroom-mfa-totp-secret-v1"
_fernet_cache: Optional["Fernet"] = None


def _fernet() -> "Fernet":
    """从 jwt_secret 派生 Fernet 密钥（不同进程同 secret 派生结果一致）。"""
    global _fernet_cache
    if _fernet_cache is not None:
        return _fernet_cache
    if Fernet is None:
        raise RuntimeError("cryptography 库不可用，无法启用 TOTP 加密")
    jwt_secret = get_config().auth.jwt_secret.encode("utf-8")
    raw = hashlib.sha256(_FERNET_SALT + b"::" + jwt_secret).digest()
    _fernet_cache = Fernet(base64.urlsafe_b64encode(raw))
    return _fernet_cache


def _encrypt(secret_b32: str) -> str:
    return _fernet().encrypt(secret_b32.encode("utf-8")).decode("ascii")


def _decrypt(token: str) -> Optional[str]:
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, AttributeError):
        return None


# ---------------------------------------------------------------------------
# 备份码
# ---------------------------------------------------------------------------

_BACKUP_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 去除易混字符 0/O, 1/I/L


def _gen_backup_code() -> str:
    """生成 XXXX-XXXX 格式的 8 位备份码（去除易混字符）。"""
    chars = [secrets.choice(_BACKUP_ALPHABET) for _ in range(8)]
    return f"{''.join(chars[:4])}-{''.join(chars[4:])}"


def _normalize_backup_code(s: str) -> str:
    """统一为大写、剥除所有空白与连字符，便于比对。"""
    return "".join(c for c in (s or "").upper() if c.isalnum())


def _hash_backup_code(code: str) -> str:
    # 用 pbkdf2 hash（已有 helper）。比较时直接走 ==，因为 pbkdf2_hash 是确定性
    # 不带随机 salt 的吗？看了下：crud.hash_password 用了 random salt + "salt$hash"。
    # 我们不能用它直接做"哈希后比对"——必须能反查。这里改成对单一固定 salt 的 pbkdf2，
    # 与 user_backup_codes.code_hash 一一对应。
    raw = hashlib.pbkdf2_hmac(
        "sha256",
        _normalize_backup_code(code).encode("utf-8"),
        b"backup-code-v1",
        50_000,
    )
    return raw.hex()


# ---------------------------------------------------------------------------
# 数据类
# ---------------------------------------------------------------------------

@dataclass
class TotpEnrollment:
    secret_base32: str
    otpauth_uri: str       # 让前端生成二维码
    backup_codes: List[str] = None  # 仅 confirm 时返回


@dataclass
class TotpStatus:
    bound: bool = False           # user_totp 存在
    enabled: bool = False         # 已确认启用
    enrolled_at: str = ""
    last_used_at: str = ""
    backup_codes_remaining: int = 0


# ---------------------------------------------------------------------------
# CRUD-ish 辅助
# ---------------------------------------------------------------------------

def _fetch_totp_row(conn: sqlite3.Connection, user_id: int) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM user_totp WHERE user_id=?", (user_id,)).fetchone()


def get_status(user_id: int) -> TotpStatus:
    with get_db() as conn:
        row = _fetch_totp_row(conn, user_id)
        if row is None:
            return TotpStatus()
        remaining_row = conn.execute(
            "SELECT COUNT(*) AS c FROM user_backup_codes WHERE user_id=? AND used_at=''",
            (user_id,),
        ).fetchone()
        return TotpStatus(
            bound=True,
            enabled=bool(row["enabled"]),
            enrolled_at=str(row["enrolled_at"] or ""),
            last_used_at=str(row["last_used_at"] or ""),
            backup_codes_remaining=int(remaining_row["c"] if remaining_row else 0),
        )


def is_enabled(user_id: int) -> bool:
    """登录流程关键路径。务必快——拒绝接受任何 try/except 兜底成 True/False。"""
    with get_db() as conn:
        row = conn.execute(
            "SELECT enabled FROM user_totp WHERE user_id=?", (user_id,)
        ).fetchone()
        return bool(row and row["enabled"])


# ---------------------------------------------------------------------------
# 绑定流程
# ---------------------------------------------------------------------------

def start_enrollment(user_id: int, username: str) -> TotpEnrollment:
    """生成新的 TOTP secret，写入 user_totp(enabled=0)。

    重复调用会覆盖未确认的旧 secret（用户中途放弃重新绑定的场景）。
    已 enabled=1 的用户必须先 disable 才能重新 enroll，避免误覆盖。
    """
    if pyotp is None:
        raise RuntimeError("pyotp 库不可用，无法启用 TOTP")

    with get_db() as conn:
        row = _fetch_totp_row(conn, user_id)
        if row is not None and int(row["enabled"]) == 1:
            raise ValueError("TOTP 已绑定，请先解绑再重新绑定")

        secret = pyotp.random_base32(length=32)
        secret_enc = _encrypt(secret)
        cfg = get_config().auth.webauthn  # 借用 rp_name 作为 issuer
        issuer = cfg.rp_name or "ClassroomControl"
        otpauth = pyotp.totp.TOTP(secret).provisioning_uri(name=username, issuer_name=issuer)

        if row is None:
            conn.execute(
                "INSERT INTO user_totp(user_id, secret_enc, enabled, enrolled_at) "
                "VALUES (?, ?, 0, ?)",
                (user_id, secret_enc, now_iso()),
            )
        else:
            conn.execute(
                "UPDATE user_totp SET secret_enc=?, enabled=0, enrolled_at=?, "
                "last_used_at='', last_used_code='' WHERE user_id=?",
                (secret_enc, now_iso(), user_id),
            )
        conn.commit()
        return TotpEnrollment(secret_base32=secret, otpauth_uri=otpauth)


def confirm_enrollment(user_id: int, code: str) -> TotpEnrollment:
    """用户用 App 扫码后输入一次 code → 通过 → 启用 + 一次性返回备份码。"""
    if not _verify_code_internal(user_id, code, require_enabled=False):
        raise ValueError("验证码不正确，请重试")

    with get_db() as conn:
        conn.execute(
            "UPDATE user_totp SET enabled=1, last_used_at=?, last_used_code=? "
            "WHERE user_id=?",
            (now_iso(), _normalize_code(code), user_id),
        )
        # 清空旧备份码（以防重复绑定遗留）
        conn.execute("DELETE FROM user_backup_codes WHERE user_id=?", (user_id,))
        conn.commit()

    codes = _generate_and_store_backup_codes(user_id)
    return TotpEnrollment(secret_base32="", otpauth_uri="", backup_codes=codes)


def disable_totp(user_id: int) -> bool:
    """解绑：删除 user_totp 行 + 清空备份码。返回是否真的解绑了一行。"""
    with get_db() as conn:
        cur = conn.execute("DELETE FROM user_totp WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM user_backup_codes WHERE user_id=?", (user_id,))
        conn.commit()
        return (cur.rowcount or 0) > 0


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def _normalize_code(code: str) -> str:
    return "".join(c for c in (code or "") if c.isdigit())[:6]


def _verify_code_internal(user_id: int, code: str, require_enabled: bool) -> bool:
    code_norm = _normalize_code(code)
    if len(code_norm) != 6:
        return False
    if pyotp is None:
        return False

    cfg = get_config().auth.mfa
    with get_db() as conn:
        row = _fetch_totp_row(conn, user_id)
        if row is None:
            return False
        if require_enabled and not int(row["enabled"]):
            return False
        secret = _decrypt(str(row["secret_enc"]))
        if not secret:
            logger.error("totp secret decrypt failed for user_id=%s", user_id)
            return False
        # 防重放：last_used_code 相同直接拒，即使 verify 通过也算重放
        if str(row["last_used_code"] or "") == code_norm:
            return False
        totp = pyotp.TOTP(secret)
        if not totp.verify(code_norm, valid_window=max(0, int(cfg.totp_window))):
            return False
        # 通过：记录 last_used_code，防止 30s 内重放
        conn.execute(
            "UPDATE user_totp SET last_used_at=?, last_used_code=? WHERE user_id=?",
            (now_iso(), code_norm, user_id),
        )
        conn.commit()
        return True


def verify_totp_code(user_id: int, code: str) -> bool:
    """登录第二步：核对 6 位动态口令。"""
    return _verify_code_internal(user_id, code, require_enabled=True)


def verify_backup_code(user_id: int, code: str) -> bool:
    """登录第二步备选：核对一次性备份码（消费后即作废）。"""
    code_hash = _hash_backup_code(code)
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM user_backup_codes WHERE user_id=? AND code_hash=? AND used_at=''",
            (user_id, code_hash),
        ).fetchone()
        if row is None:
            return False
        conn.execute(
            "UPDATE user_backup_codes SET used_at=? WHERE id=?",
            (now_iso(), int(row["id"])),
        )
        conn.commit()
        return True


# ---------------------------------------------------------------------------
# 备份码生成
# ---------------------------------------------------------------------------

def _generate_and_store_backup_codes(user_id: int) -> List[str]:
    cfg = get_config().auth.mfa
    n = max(4, int(cfg.backup_code_count))
    codes_plain = [_gen_backup_code() for _ in range(n)]
    now = now_iso()
    with get_db() as conn:
        for code in codes_plain:
            try:
                conn.execute(
                    "INSERT INTO user_backup_codes(user_id, code_hash, used_at) "
                    "VALUES (?, ?, '')",
                    (user_id, _hash_backup_code(code)),
                )
            except sqlite3.IntegrityError:
                # 极小概率重复，跳过——上层视情况补足
                continue
        conn.commit()
    return codes_plain


def regenerate_backup_codes(user_id: int) -> List[str]:
    """重新生成全部备份码，旧码即刻作废。需要前置鉴权（接口侧）。"""
    with get_db() as conn:
        conn.execute("DELETE FROM user_backup_codes WHERE user_id=?", (user_id,))
        conn.commit()
    return _generate_and_store_backup_codes(user_id)


def admin_reset(user_id: int) -> bool:
    """admin 重置某用户 MFA：等价于 disable。"""
    return disable_totp(user_id)

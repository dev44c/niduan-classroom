"""认证路由（含 MFA / Passkey / 会话 / 可信设备）。

完整登录流程：
1. ``POST /api/auth/login`` —— 验密码。
   - 失败 → 写 ``login_failures``、401。
   - 通过 → 看 trusted_device_token 是否匹配：匹配则跳 MFA，直接发正式 JWT。
   - 未匹配但已绑 TOTP → 返回 ``mfa_required=true`` + 短期 ``mfa_token``。
   - 未匹配也未绑 TOTP，但角色策略要求绑（admin）→ 发正式 JWT + ``must_enroll_mfa=true``。
   - 其余情况 → 发正式 JWT。
2. ``POST /api/auth/mfa/verify`` —— 用 mfa_token + 6 位 code（或备份码）兑换正式 JWT。
3. ``POST /api/auth/webauthn/login/options`` + ``/login/verify`` —— Passkey 直登（usernameless）。

所有失败都会写审计；所有锁定都会返回 ``detail`` 中文文案。
"""

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from ..auth import authenticate_user, create_access_token, get_current_user, require_password_changed
from ..audit import write_audit
from ..config import get_config
from ..db import (
    ensure_admin_user,
    set_user_must_change_password,
    update_user_password,
    get_user_by_username,
    get_user_by_id,
)
from ..license_guard import effective_license_state
from ..ws_tickets import issue_ws_ticket
from .. import mobile_ticket
from .. import mfa_totp
from .. import mfa_token as mfa_token_mod
from .. import mfa_passkey
from .. import auth_lockout
from .. import auth_sessions
from .. import auth_trusted_device

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["认证"])


# ---------------------------------------------------------------------------
#  请求 / 响应模型
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=256)
    trusted_device_token: str = Field(default="", max_length=128)


class LoginResponse(BaseModel):
    ok: bool = True
    token: str = ""
    username: str = ""
    role: str = ""
    must_change_password: bool = False
    password_change_reason: Optional[str] = None
    # MFA 相关
    mfa_required: bool = False
    mfa_token: Optional[str] = None
    mfa_methods: List[str] = []        # ["totp", "backup_code"]
    must_enroll_mfa: bool = False
    trusted_device_token: Optional[str] = None  # 仅在 trust_this_device=true 时


class UserInfo(BaseModel):
    username: str
    role: str
    must_change_password: bool = False
    must_enroll_mfa: bool = False
    mfa_enabled: bool = False
    features: list[str] = []


class WsTicketRequest(BaseModel):
    purpose: str = Field(..., min_length=1, max_length=64)


class WsTicketResponse(BaseModel):
    ok: bool = True
    ticket: str
    expires_in: int = 30


class ChangePasswordRequest(BaseModel):
    old_password: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., min_length=1, max_length=256)
    confirm_password: str = Field(..., min_length=1, max_length=256)


class ChangePasswordResponse(BaseModel):
    ok: bool = True
    message: str


class MfaVerifyRequest(BaseModel):
    mfa_token: str = Field(..., min_length=8, max_length=2048)
    code: str = Field(default="", max_length=32)
    backup_code: str = Field(default="", max_length=32)
    trust_this_device: bool = False


class TotpStatusResponse(BaseModel):
    bound: bool
    enabled: bool
    enrolled_at: str = ""
    last_used_at: str = ""
    backup_codes_remaining: int = 0
    required_by_role: bool = False
    mfa_globally_enabled: bool = True


class TotpEnrollResponse(BaseModel):
    secret_base32: str
    otpauth_uri: str


class TotpConfirmRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=12)


class TotpConfirmResponse(BaseModel):
    ok: bool = True
    backup_codes: List[str] = []


class TotpDisableRequest(BaseModel):
    password: str = Field(..., min_length=1, max_length=256)
    code: str = Field(default="", max_length=32)
    backup_code: str = Field(default="", max_length=32)


class BackupCodesResponse(BaseModel):
    backup_codes: List[str] = []


# ---------------------------------------------------------------------------
#  工具
# ---------------------------------------------------------------------------

def should_force_admin_password_change(username: str, password: str) -> bool:
    cfg = get_config()
    if not getattr(cfg.auth, "force_password_change_on_default", False):
        return False
    return username == cfg.auth.admin_username and password == cfg.auth.admin_password


def _client_ip(request: Request) -> str:
    return auth_lockout.get_client_ip(request)


def _user_agent(request: Request) -> str:
    try:
        return (request.headers.get("user-agent") or "")[:256]
    except Exception:
        return ""


def _is_totp_required_for(user) -> bool:
    cfg = get_config().auth.mfa
    if not cfg.enabled:
        return False
    return str(getattr(user, "role", "")) in (cfg.totp_required_for_role or [])


def _effective_features_for(current_user: dict) -> list[str]:
    role = str(current_user.get("role") or "")
    if role != "admin":
        return []
    state = effective_license_state()
    license_feats = {str(f) for f in (state.get("effective_features") or []) if str(f)}
    return sorted(license_feats)


def _build_login_response(
    user, *, token: str, must_change: bool, reason: Optional[str], trust_token: Optional[str]
) -> LoginResponse:
    return LoginResponse(
        ok=True,
        token=token,
        username=user.username,
        role=user.role,
        must_change_password=must_change,
        password_change_reason=reason,
        mfa_required=False,
        trusted_device_token=trust_token,
    )


# ---------------------------------------------------------------------------
#  登录（第一步）
# ---------------------------------------------------------------------------

@router.post("/login", response_model=LoginResponse)
async def login(req: LoginRequest, request: Request):
    cfg = get_config()
    ensure_admin_user(cfg.auth.admin_username, cfg.auth.admin_password)

    ip = _client_ip(request)
    ua = _user_agent(request)

    # 1) 锁定预检：用户 / IP 维度
    status_ = auth_lockout.check_locked(req.username, ip)
    if status_.locked:
        write_audit(
            action="auth.login",
            result="failed",
            request=request,
            detail=f"locked reason={status_.reason} username={req.username}",
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=status_.detail or "登录过于频繁，请稍后再试",
            headers={"Retry-After": str(status_.retry_after_sec)},
        )

    # 2) 验密码
    user = authenticate_user(req.username, req.password)
    if user is None:
        auth_lockout.record_failure(req.username, ip, reason="bad_password")
        write_audit(
            action="auth.login",
            result="failed",
            request=request,
            detail=f"bad_password username={req.username}",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )

    # 3) must_change_password 标记
    must_change = bool(getattr(user, "must_change_password", 0))
    reason: Optional[str] = None
    if should_force_admin_password_change(req.username, req.password):
        if not set_user_must_change_password(user.username, True):
            logger.error("failed to persist must_change_password flag for user=%s", user.username)
            raise HTTPException(status_code=500, detail="登录状态初始化失败，请稍后重试")
        try:
            setattr(user, "must_change_password", 1)
        except Exception:
            pass
        must_change = True
        reason = "检测到初始管理员密码仍在使用"

    # 4) 可信设备 token 命中 → 跳 MFA
    skip_mfa_by_trust = False
    if req.trusted_device_token:
        skip_mfa_by_trust = auth_trusted_device.is_trusted(int(user.id), req.trusted_device_token)

    totp_enabled = mfa_totp.is_enabled(int(user.id))
    totp_required = _is_totp_required_for(user)

    # 5a) 已绑 TOTP 且未通过可信设备 → 进入 MFA 第二步
    if totp_enabled and not skip_mfa_by_trust:
        mfa_tok, ttl = mfa_token_mod.issue_mfa_token(int(user.id), user.username)
        auth_lockout.record_failure(req.username, ip, reason="mfa_pending") if False else None  # 不计入失败
        write_audit(
            action="auth.login",
            result="mfa_pending",
            request=request,
            current_user={"sub": user.username},
            detail=f"role={user.role};ttl={ttl}",
        )
        return LoginResponse(
            ok=True,
            mfa_required=True,
            mfa_token=mfa_tok,
            mfa_methods=["totp", "backup_code"],
            username=user.username,
            role=user.role,
        )

    # 5b) 未绑 TOTP 但角色要求 → 放行但标记必须尽快绑
    must_enroll_mfa = totp_required and not totp_enabled

    # 6) 正式发 JWT
    auth_lockout.clear_failures_for_user(user.username)
    token, _jti = create_access_token(user, client_ip=ip, user_agent=ua)

    write_audit(
        action="auth.login",
        result="success",
        request=request,
        current_user={"sub": user.username},
        detail=f"role={user.role};must_change={must_change};mfa_skip_by_trust={skip_mfa_by_trust};must_enroll_mfa={must_enroll_mfa}",
    )

    return LoginResponse(
        ok=True,
        token=token,
        username=user.username,
        role=user.role,
        must_change_password=must_change,
        password_change_reason=reason,
        must_enroll_mfa=must_enroll_mfa,
    )


# ---------------------------------------------------------------------------
#  登录（第二步）—— MFA verify
# ---------------------------------------------------------------------------

@router.post("/mfa/verify", response_model=LoginResponse)
async def mfa_verify(req: MfaVerifyRequest, request: Request):
    ip = _client_ip(request)
    ua = _user_agent(request)

    payload = mfa_token_mod.consume_mfa_token(req.mfa_token)
    if payload is None:
        write_audit(
            action="auth.mfa_verify",
            result="failed",
            request=request,
            detail="bad_mfa_token",
        )
        raise HTTPException(status_code=401, detail="登录会话已失效，请重新输入密码")

    user_id = int(payload.get("user_id") or 0)
    username = str(payload.get("sub") or "")
    user = get_user_by_id(user_id) if user_id else None
    if user is None or user.username != username:
        raise HTTPException(status_code=401, detail="账号信息不一致，请重新登录")

    # 锁定检查（MFA 失败也算）
    locked = auth_lockout.check_locked(username, ip)
    if locked.locked:
        raise HTTPException(
            status_code=429,
            detail=locked.detail or "登录过于频繁，请稍后再试",
            headers={"Retry-After": str(locked.retry_after_sec)},
        )

    ok = False
    method = ""
    if req.code:
        ok = mfa_totp.verify_totp_code(user_id, req.code)
        method = "totp"
    if not ok and req.backup_code:
        ok = mfa_totp.verify_backup_code(user_id, req.backup_code)
        method = "backup_code"

    if not ok:
        auth_lockout.record_failure(username, ip, reason="mfa_bad_code")
        write_audit(
            action="auth.mfa_verify",
            result="failed",
            request=request,
            current_user={"sub": username},
            detail=f"method={method or 'none'}",
        )
        raise HTTPException(status_code=401, detail="验证码不正确，请重试")

    auth_lockout.clear_failures_for_user(username)
    token, _jti = create_access_token(user, client_ip=ip, user_agent=ua)

    trust_token: Optional[str] = None
    if req.trust_this_device:
        try:
            trust_token = auth_trusted_device.issue_token(user_id, user_agent=ua, client_ip=ip)
        except Exception as exc:
            logger.warning("issue trusted device token failed: %s", exc)

    write_audit(
        action="auth.mfa_verify",
        result="success",
        request=request,
        current_user={"sub": username},
        detail=f"method={method};trust={bool(trust_token)}",
    )

    must_change = bool(getattr(user, "must_change_password", 0))
    return LoginResponse(
        ok=True,
        token=token,
        username=user.username,
        role=user.role,
        must_change_password=must_change,
        trusted_device_token=trust_token,
    )


# ---------------------------------------------------------------------------
#  /auth/me 用户信息（增加 mfa_enabled / must_enroll_mfa）
# ---------------------------------------------------------------------------

@router.get("/me", response_model=UserInfo)
async def get_me(current_user: dict = Depends(get_current_user)):
    username = str(current_user.get("sub") or "")
    if not username:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录")
    user_id = int(current_user.get("user_id") or 0)
    role = str(current_user.get("role") or "")

    mfa_enabled = mfa_totp.is_enabled(user_id) if user_id else False
    cfg_mfa = get_config().auth.mfa
    required = cfg_mfa.enabled and role in (cfg_mfa.totp_required_for_role or [])

    return UserInfo(
        username=username,
        role=role,
        must_change_password=bool(current_user.get("must_change_password", False)),
        must_enroll_mfa=bool(required and not mfa_enabled),
        mfa_enabled=mfa_enabled,
        features=_effective_features_for(current_user),
    )


@router.post("/ws-ticket", response_model=WsTicketResponse)
async def create_ws_ticket(
    req: WsTicketRequest,
    current_user: dict = Depends(require_password_changed),
):
    allowed = {
        "admin_ws",
        "vnc_ws",
    }
    if req.purpose not in allowed:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid websocket purpose")
    if req.purpose == "vnc_ws":
        from .. import license_guard
        if not license_guard.has_feature("remotedesktop"):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="feature_not_licensed:remotedesktop")
    return WsTicketResponse(ticket=issue_ws_ticket(current_user, req.purpose), expires_in=30)


# ---------------------------------------------------------------------------
#  修改密码（保留旧实现，加吊销所有其它会话）
# ---------------------------------------------------------------------------

@router.post("/change-password", response_model=ChangePasswordResponse)
async def change_password(
    req: ChangePasswordRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    username = current_user.get("sub", "")
    if not username:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录")

    if req.new_password != req.confirm_password:
        raise HTTPException(status_code=400, detail="两次输入的密码不一致")
    if req.old_password == req.new_password:
        raise HTTPException(status_code=400, detail="新密码不能与旧密码相同")
    cfg = get_config()
    min_len = int(getattr(cfg.auth, "min_password_length", 8) or 8)
    if len(req.new_password) < min_len:
        raise HTTPException(status_code=400, detail=f"新密码长度不能少于 {min_len} 位")

    if authenticate_user(username, req.old_password) is None:
        write_audit(
            action="auth.change_password", result="failed",
            request=request, current_user=current_user, detail="bad_old_password",
        )
        raise HTTPException(status_code=400, detail="当前密码错误")

    if not update_user_password(username, req.new_password):
        write_audit(
            action="auth.change_password", result="failed",
            request=request, current_user=current_user, detail="update_0_rows",
        )
        raise HTTPException(status_code=500, detail="密码修改失败，请稍后重试")

    # 改密后吊销除本会话外的所有 session（以及所有可信设备）
    try:
        user_id = int(current_user.get("user_id") or 0)
        if user_id:
            current_jti = str(current_user.get("jti") or "")
            auth_sessions.revoke_all_for_user(user_id, except_jti=current_jti)
            auth_trusted_device.revoke_all_for_user(user_id)
    except Exception as exc:
        logger.warning("revoke after change_password failed: %s", exc)

    write_audit(
        action="auth.change_password", result="success",
        request=request, current_user=current_user,
    )
    return ChangePasswordResponse(message="密码修改成功，其它登录会话与可信设备已注销")


# ---------------------------------------------------------------------------
#  TOTP 绑定 / 解绑 / 备份码
# ---------------------------------------------------------------------------

@router.get("/mfa/totp/status", response_model=TotpStatusResponse)
async def totp_status(current_user: dict = Depends(get_current_user)):
    user_id = int(current_user.get("user_id") or 0)
    if not user_id:
        raise HTTPException(status_code=401, detail="未登录")
    s = mfa_totp.get_status(user_id)
    cfg = get_config().auth.mfa
    role_required = cfg.enabled and str(current_user.get("role") or "") in (cfg.totp_required_for_role or [])
    return TotpStatusResponse(
        bound=s.bound,
        enabled=s.enabled,
        enrolled_at=s.enrolled_at,
        last_used_at=s.last_used_at,
        backup_codes_remaining=s.backup_codes_remaining,
        required_by_role=role_required,
        mfa_globally_enabled=cfg.enabled,
    )


@router.post("/mfa/totp/enroll", response_model=TotpEnrollResponse)
async def totp_enroll(request: Request, current_user: dict = Depends(get_current_user)):
    cfg = get_config().auth.mfa
    if not cfg.enabled or not cfg.totp_enabled:
        raise HTTPException(status_code=403, detail="动态口令功能已被服务端禁用")
    user_id = int(current_user.get("user_id") or 0)
    username = str(current_user.get("sub") or "")
    try:
        en = mfa_totp.start_enrollment(user_id, username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    write_audit(
        action="auth.totp_enroll_start", result="success",
        request=request, current_user=current_user,
    )
    return TotpEnrollResponse(secret_base32=en.secret_base32, otpauth_uri=en.otpauth_uri)


@router.post("/mfa/totp/confirm", response_model=TotpConfirmResponse)
async def totp_confirm(
    req: TotpConfirmRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    user_id = int(current_user.get("user_id") or 0)
    try:
        en = mfa_totp.confirm_enrollment(user_id, req.code)
    except ValueError as exc:
        write_audit(
            action="auth.totp_enroll_confirm", result="failed",
            request=request, current_user=current_user, detail=str(exc),
        )
        raise HTTPException(status_code=400, detail=str(exc))
    write_audit(
        action="auth.totp_enroll_confirm", result="success",
        request=request, current_user=current_user,
    )
    return TotpConfirmResponse(backup_codes=en.backup_codes or [])


@router.post("/mfa/totp/disable", response_model=ChangePasswordResponse)
async def totp_disable(
    req: TotpDisableRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    username = str(current_user.get("sub") or "")
    user_id = int(current_user.get("user_id") or 0)
    # 必须重新密码 + 当前 code（或备份码），防止 token 泄露后被解绑
    if authenticate_user(username, req.password) is None:
        raise HTTPException(status_code=400, detail="当前密码错误")
    ok = False
    if req.code:
        ok = mfa_totp.verify_totp_code(user_id, req.code)
    if not ok and req.backup_code:
        ok = mfa_totp.verify_backup_code(user_id, req.backup_code)
    if not ok:
        raise HTTPException(status_code=400, detail="动态口令或备份码不正确")
    mfa_totp.disable_totp(user_id)
    write_audit(
        action="auth.totp_disable", result="success",
        request=request, current_user=current_user,
    )
    return ChangePasswordResponse(message="动态口令已解绑")


@router.post("/mfa/backup-codes/regenerate", response_model=BackupCodesResponse)
async def regenerate_backup_codes(
    request: Request, current_user: dict = Depends(get_current_user)
):
    user_id = int(current_user.get("user_id") or 0)
    if not mfa_totp.is_enabled(user_id):
        raise HTTPException(status_code=400, detail="尚未启用动态口令")
    codes = mfa_totp.regenerate_backup_codes(user_id)
    write_audit(
        action="auth.backup_codes_regenerate", result="success",
        request=request, current_user=current_user,
    )
    return BackupCodesResponse(backup_codes=codes)


# ---------------------------------------------------------------------------
#  WebAuthn / Passkey
# ---------------------------------------------------------------------------

class PasskeyRegisterOptionsResponse(BaseModel):
    options: Dict[str, Any]


class PasskeyRegisterVerifyRequest(BaseModel):
    credential: Dict[str, Any]
    nickname: str = Field(default="", max_length=64)


class PasskeyRegisterVerifyResponse(BaseModel):
    ok: bool = True
    passkey_id: int


class PasskeyLoginOptionsResponse(BaseModel):
    options: Dict[str, Any]


class PasskeyLoginVerifyRequest(BaseModel):
    credential: Dict[str, Any]
    trust_this_device: bool = False


class PasskeyInfo(BaseModel):
    id: int
    nickname: str
    transports: List[str] = []
    created_at: str
    last_used_at: str = ""
    aaguid: str = ""


class PasskeyListResponse(BaseModel):
    items: List[PasskeyInfo]


class PasskeyRenameRequest(BaseModel):
    nickname: str = Field(..., min_length=1, max_length=64)


def _require_passkey() -> None:
    cfg = get_config().auth.webauthn
    if not cfg.enabled:
        raise HTTPException(status_code=403, detail="通行密钥功能未在服务端启用")
    if not mfa_passkey.passkey_available():
        raise HTTPException(status_code=503, detail="服务端缺少 webauthn 库，请安装后重启")


@router.post("/webauthn/register/options", response_model=PasskeyRegisterOptionsResponse)
async def passkey_register_options(
    request: Request, current_user: dict = Depends(get_current_user)
):
    _require_passkey()
    user_id = int(current_user.get("user_id") or 0)
    username = str(current_user.get("sub") or "")
    options = mfa_passkey.begin_registration(user_id, username)
    return PasskeyRegisterOptionsResponse(options=options)


@router.post("/webauthn/register/verify", response_model=PasskeyRegisterVerifyResponse)
async def passkey_register_verify(
    req: PasskeyRegisterVerifyRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    _require_passkey()
    user_id = int(current_user.get("user_id") or 0)
    try:
        pk_id = mfa_passkey.complete_registration(user_id, req.credential, req.nickname)
    except ValueError as exc:
        write_audit(
            action="auth.passkey_register", result="failed",
            request=request, current_user=current_user, detail=str(exc),
        )
        raise HTTPException(status_code=400, detail=str(exc))
    write_audit(
        action="auth.passkey_register", result="success",
        request=request, current_user=current_user, detail=f"passkey_id={pk_id}",
    )
    return PasskeyRegisterVerifyResponse(passkey_id=pk_id)


@router.post("/webauthn/login/options", response_model=PasskeyLoginOptionsResponse)
async def passkey_login_options(request: Request):
    _require_passkey()
    options = mfa_passkey.begin_authentication(user_id=None)
    return PasskeyLoginOptionsResponse(options=options)


@router.post("/webauthn/login/verify", response_model=LoginResponse)
async def passkey_login_verify(req: PasskeyLoginVerifyRequest, request: Request):
    _require_passkey()
    ip = _client_ip(request)
    ua = _user_agent(request)
    try:
        result = mfa_passkey.complete_authentication(req.credential)
    except ValueError as exc:
        auth_lockout.record_failure("", ip, reason="passkey_bad")
        write_audit(
            action="auth.passkey_login", result="failed",
            request=request, detail=str(exc),
        )
        raise HTTPException(status_code=401, detail=str(exc))

    user = get_user_by_id(result.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="凭据对应的账号不存在")

    auth_lockout.clear_failures_for_user(user.username)
    token, _jti = create_access_token(user, client_ip=ip, user_agent=ua)

    trust_token: Optional[str] = None
    if req.trust_this_device:
        try:
            trust_token = auth_trusted_device.issue_token(result.user_id, user_agent=ua, client_ip=ip)
        except Exception as exc:
            logger.warning("issue trusted device token failed: %s", exc)

    write_audit(
        action="auth.passkey_login", result="success",
        request=request, current_user={"sub": user.username},
        detail=f"passkey_id={result.passkey_id};trust={bool(trust_token)}",
    )
    must_change = bool(getattr(user, "must_change_password", 0))
    return LoginResponse(
        ok=True,
        token=token,
        username=user.username,
        role=user.role,
        must_change_password=must_change,
        trusted_device_token=trust_token,
    )


@router.get("/webauthn/credentials", response_model=PasskeyListResponse)
async def passkey_list(current_user: dict = Depends(get_current_user)):
    user_id = int(current_user.get("user_id") or 0)
    rows = mfa_passkey.list_user_passkeys(user_id)
    items = [
        PasskeyInfo(
            id=r.id,
            nickname=r.nickname or "未命名设备",
            transports=[t for t in (r.transports or "").split(",") if t],
            created_at=r.created_at,
            last_used_at=r.last_used_at,
            aaguid=r.aaguid,
        )
        for r in rows
    ]
    return PasskeyListResponse(items=items)


@router.delete("/webauthn/credentials/{passkey_id}")
async def passkey_delete(
    passkey_id: int, request: Request, current_user: dict = Depends(get_current_user)
):
    user_id = int(current_user.get("user_id") or 0)
    ok = mfa_passkey.delete_passkey(user_id, passkey_id)
    if not ok:
        raise HTTPException(status_code=404, detail="未找到该通行密钥")
    write_audit(
        action="auth.passkey_delete", result="success",
        request=request, current_user=current_user, detail=f"passkey_id={passkey_id}",
    )
    return {"ok": True}


@router.patch("/webauthn/credentials/{passkey_id}")
async def passkey_rename(
    passkey_id: int,
    req: PasskeyRenameRequest,
    current_user: dict = Depends(get_current_user),
):
    user_id = int(current_user.get("user_id") or 0)
    ok = mfa_passkey.rename_passkey(user_id, passkey_id, req.nickname)
    if not ok:
        raise HTTPException(status_code=404, detail="未找到该通行密钥")
    return {"ok": True}


# ---------------------------------------------------------------------------
#  会话管理 / 登出
# ---------------------------------------------------------------------------

class SessionListItem(BaseModel):
    jti: str
    issued_at: str
    expires_at: str
    last_seen: str
    client_ip: str
    user_agent: str
    is_current: bool


class SessionListResponse(BaseModel):
    items: List[SessionListItem]


@router.get("/sessions", response_model=SessionListResponse)
async def list_sessions(current_user: dict = Depends(get_current_user)):
    user_id = int(current_user.get("user_id") or 0)
    current_jti = str(current_user.get("jti") or "")
    rows = auth_sessions.list_sessions(user_id, include_revoked=False)
    return SessionListResponse(
        items=[
            SessionListItem(
                jti=r.jti,
                issued_at=r.issued_at,
                expires_at=r.expires_at,
                last_seen=r.last_seen,
                client_ip=r.client_ip,
                user_agent=r.user_agent,
                is_current=(r.jti == current_jti),
            )
            for r in rows
        ]
    )


@router.post("/sessions/{jti}/revoke")
async def revoke_session(
    jti: str, request: Request, current_user: dict = Depends(get_current_user)
):
    user_id = int(current_user.get("user_id") or 0)
    # 确认目标 session 属于当前用户
    rows = auth_sessions.list_sessions(user_id, include_revoked=False)
    if not any(r.jti == jti for r in rows):
        raise HTTPException(status_code=404, detail="未找到该会话")
    ok = auth_sessions.revoke(jti)
    write_audit(
        action="auth.session_revoke",
        result="success" if ok else "failed",
        request=request, current_user=current_user, detail=f"jti={jti}",
    )
    return {"ok": ok}


@router.post("/logout")
async def logout(request: Request, current_user: dict = Depends(get_current_user)):
    jti = str(current_user.get("jti") or "")
    auth_sessions.revoke(jti)
    write_audit(
        action="auth.logout", result="success",
        request=request, current_user=current_user,
    )
    return {"ok": True}


# ---------------------------------------------------------------------------
#  可信设备
# ---------------------------------------------------------------------------

class TrustedDeviceItem(BaseModel):
    id: int
    user_agent: str
    client_ip: str
    created_at: str
    expires_at: str


class TrustedDeviceListResponse(BaseModel):
    items: List[TrustedDeviceItem]


@router.get("/trusted-devices", response_model=TrustedDeviceListResponse)
async def list_trusted_devices(current_user: dict = Depends(get_current_user)):
    user_id = int(current_user.get("user_id") or 0)
    rows = auth_trusted_device.list_devices(user_id)
    return TrustedDeviceListResponse(
        items=[
            TrustedDeviceItem(
                id=r.id, user_agent=r.user_agent, client_ip=r.client_ip,
                created_at=r.created_at, expires_at=r.expires_at,
            ) for r in rows
        ]
    )


@router.delete("/trusted-devices/{device_id}")
async def revoke_trusted_device(
    device_id: int, request: Request, current_user: dict = Depends(get_current_user)
):
    user_id = int(current_user.get("user_id") or 0)
    ok = auth_trusted_device.revoke(user_id, device_id)
    if not ok:
        raise HTTPException(status_code=404, detail="未找到该可信设备")
    write_audit(
        action="auth.trusted_device_revoke", result="success",
        request=request, current_user=current_user, detail=f"id={device_id}",
    )
    return {"ok": True}


# ---------------------------------------------------------------------------
#  移动端扫码免登录: 一次性 ticket → JWT（沿用既有实现）
# ---------------------------------------------------------------------------

class MobileTicketResponse(BaseModel):
    ticket: str
    expires_in: int


class MobileTicketExchangeRequest(BaseModel):
    ticket: str = Field(..., min_length=8, max_length=256)


@router.post("/mobile-ticket", response_model=MobileTicketResponse)
async def issue_mobile_ticket(
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    username = str(current_user.get("sub") or "")
    if not username:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录")
    ticket, ttl = mobile_ticket.issue_ticket(username)
    write_audit(
        action="auth.mobile_ticket_issued", result="success",
        request=request, current_user=current_user, detail=f"ttl={ttl}s",
    )
    return MobileTicketResponse(ticket=ticket, expires_in=ttl)


@router.post("/mobile-ticket/exchange", response_model=LoginResponse)
async def exchange_mobile_ticket(req: MobileTicketExchangeRequest, request: Request):
    username = mobile_ticket.consume_ticket(req.ticket)
    if username is None:
        write_audit(
            action="auth.mobile_ticket_exchanged", result="failed",
            request=request, detail="invalid_or_expired",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="二维码已过期或已被使用,请在桌面端重新生成",
        )
    user = get_user_by_username(username)
    if user is None:
        write_audit(
            action="auth.mobile_ticket_exchanged", result="failed",
            request=request, detail=f"user_not_found username={username}",
        )
        raise HTTPException(status_code=401, detail="ticket 对应的用户不存在")
    token, _jti = create_access_token(
        user, client_ip=_client_ip(request), user_agent=_user_agent(request)
    )
    must_change = bool(getattr(user, "must_change_password", 0))
    write_audit(
        action="auth.mobile_ticket_exchanged", result="success",
        request=request, current_user={"sub": user.username}, detail=f"role={user.role}",
    )
    return LoginResponse(
        ok=True, token=token, username=user.username, role=user.role,
        must_change_password=must_change,
    )

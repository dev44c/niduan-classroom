import api from './index'

// ---------------------------------------------------------------------------
//  登录 / 用户信息 / 改密
// ---------------------------------------------------------------------------

export interface LoginResponse {
  ok: boolean
  token: string
  username: string
  role: string
  must_change_password?: boolean
  password_change_reason?: string | null
  // MFA
  mfa_required?: boolean
  mfa_token?: string
  mfa_methods?: string[]
  must_enroll_mfa?: boolean
  trusted_device_token?: string | null
}

export async function login(
  username: string,
  password: string,
  trustedDeviceToken: string = ''
): Promise<LoginResponse> {
  return api.post('/auth/login', {
    username,
    password,
    trusted_device_token: trustedDeviceToken
  })
}

export interface UserInfo {
  username: string
  role: string
  must_change_password: boolean
  must_enroll_mfa: boolean
  mfa_enabled: boolean
  features?: string[]
}

export async function me(): Promise<UserInfo> {
  return api.get('/auth/me')
}

export async function createWsTicket(purpose: string): Promise<string> {
  const res = await api.post<{ ok: boolean; ticket: string; expires_in: number }>('/auth/ws-ticket', { purpose })
  return res.ticket
}

export interface ChangePasswordResponse {
  ok: boolean
  message: string
}

export async function changePassword(
  oldPassword: string,
  newPassword: string,
  confirmPassword: string
): Promise<ChangePasswordResponse> {
  return api.post('/auth/change-password', {
    old_password: oldPassword,
    new_password: newPassword,
    confirm_password: confirmPassword
  })
}

export async function logout(): Promise<{ ok: boolean }> {
  return api.post('/auth/logout')
}

// ---------------------------------------------------------------------------
//  MFA (TOTP + Backup Codes)
// ---------------------------------------------------------------------------

export interface MfaVerifyRequest {
  mfa_token: string
  code?: string
  backup_code?: string
  trust_this_device?: boolean
}

export async function mfaVerify(req: MfaVerifyRequest): Promise<LoginResponse> {
  return api.post('/auth/mfa/verify', req)
}

export interface TotpStatus {
  bound: boolean
  enabled: boolean
  enrolled_at: string
  last_used_at: string
  backup_codes_remaining: number
  required_by_role: boolean
  mfa_globally_enabled: boolean
}

export async function totpStatus(): Promise<TotpStatus> {
  return api.get('/auth/mfa/totp/status')
}

export interface TotpEnrollResponse {
  secret_base32: string
  otpauth_uri: string
}

export async function totpEnroll(): Promise<TotpEnrollResponse> {
  return api.post('/auth/mfa/totp/enroll')
}

export interface TotpConfirmResponse {
  ok: boolean
  backup_codes: string[]
}

export async function totpConfirm(code: string): Promise<TotpConfirmResponse> {
  return api.post('/auth/mfa/totp/confirm', { code })
}

export async function totpDisable(password: string, code?: string, backupCode?: string) {
  return api.post('/auth/mfa/totp/disable', {
    password,
    code: code || '',
    backup_code: backupCode || ''
  })
}

export interface BackupCodesResponse {
  backup_codes: string[]
}

export async function regenerateBackupCodes(): Promise<BackupCodesResponse> {
  return api.post('/auth/mfa/backup-codes/regenerate')
}

// ---------------------------------------------------------------------------
//  Passkey (WebAuthn)
// ---------------------------------------------------------------------------

export interface PasskeyInfo {
  id: number
  nickname: string
  transports: string[]
  created_at: string
  last_used_at: string
  aaguid: string
}

export async function passkeyList(): Promise<{ items: PasskeyInfo[] }> {
  return api.get('/auth/webauthn/credentials')
}

export async function passkeyRegisterOptions(): Promise<{ options: any }> {
  return api.post('/auth/webauthn/register/options')
}

export async function passkeyRegisterVerify(
  credential: any,
  nickname: string
): Promise<{ ok: boolean; passkey_id: number }> {
  return api.post('/auth/webauthn/register/verify', { credential, nickname })
}

export async function passkeyLoginOptions(): Promise<{ options: any }> {
  return api.post('/auth/webauthn/login/options')
}

export async function passkeyLoginVerify(
  credential: any,
  trustThisDevice = false
): Promise<LoginResponse> {
  return api.post('/auth/webauthn/login/verify', {
    credential,
    trust_this_device: trustThisDevice
  })
}

export async function passkeyDelete(id: number) {
  return api.delete(`/auth/webauthn/credentials/${id}`)
}

export async function passkeyRename(id: number, nickname: string) {
  return api.patch(`/auth/webauthn/credentials/${id}`, { nickname })
}

// ---------------------------------------------------------------------------
//  Sessions / Trusted Devices
// ---------------------------------------------------------------------------

export interface SessionItem {
  jti: string
  issued_at: string
  expires_at: string
  last_seen: string
  client_ip: string
  user_agent: string
  is_current: boolean
}

export async function listSessions(): Promise<{ items: SessionItem[] }> {
  return api.get('/auth/sessions')
}

export async function revokeSession(jti: string) {
  return api.post(`/auth/sessions/${encodeURIComponent(jti)}/revoke`)
}

export interface TrustedDeviceItem {
  id: number
  user_agent: string
  client_ip: string
  created_at: string
  expires_at: string
}

export async function listTrustedDevices(): Promise<{ items: TrustedDeviceItem[] }> {
  return api.get('/auth/trusted-devices')
}

export async function revokeTrustedDevice(id: number) {
  return api.delete(`/auth/trusted-devices/${id}`)
}

// ---------------------------------------------------------------------------
//  移动端扫码免登录
// ---------------------------------------------------------------------------

export interface MobileTicketResponse {
  ticket: string
  expires_in: number
}

export async function issueMobileTicket(): Promise<MobileTicketResponse> {
  return api.post('/auth/mobile-ticket')
}

export async function exchangeMobileTicket(ticket: string): Promise<LoginResponse> {
  return api.post('/auth/mobile-ticket/exchange', { ticket })
}

import api from './index'

export interface ServerInfoResponse {
  host: string
  port: number
  secret_key_set: boolean
  ws_scheme: 'ws' | 'wss'
  secret_key?: string
}

export async function getServerInfo(): Promise<ServerInfoResponse> {
  return api.get('/system/server-info')
}

export interface StartupIssue {
  code: string
  message: string
  location: string
  hint: string
}

export interface MigrationSummary {
  db_name: string
  db_path: string
  current_version: number
  target_version: number
  applied_versions: number[]
  applied_names: string[]
  applied_at: string
}

export interface StartupCheckResponse {
  ok: boolean
  healthy: boolean
  strict: boolean
  checked_at: string
  errors: StartupIssue[]
  warnings: StartupIssue[]
  migrations: MigrationSummary[]
}

export async function getStartupCheck(): Promise<StartupCheckResponse> {
  return api.get('/system/startup-check')
}

export interface LicenseInfoResponse {
  edition?: string
  licensed: boolean
  license_id?: string
  licensee?: string
  max_clients?: number
  features?: string[]
  all_features?: boolean
  effective_features?: string[]
  is_all_features?: boolean
  expired?: boolean
  maintenance_mode?: boolean
  can_replace_license?: boolean
  license_status?: string
  expires_at?: string | null
}

export async function getLicenseInfo(): Promise<LicenseInfoResponse> {
  return api.get('/system/license')
}

// ---------------------------------------------------------------------------
//  部署模式 / 局域网发现
// ---------------------------------------------------------------------------

export interface DeploymentResponse {
  mode: string
  discovery_port: number
  discovery_active: boolean
  discovery_should_enable: boolean
  local_ips: string[]
  private_ips: string[]
  connection_ip: string | null
}

export async function getDeployment(): Promise<DeploymentResponse> {
  return api.get('/system/deployment')
}

export interface FirewallStatus {
  status: 'configured' | 'missing' | 'permission_required' | 'inactive' | 'unsupported' | 'busy' | 'error'
  backend: string
  message: string
  can_repair: boolean
  tcp_port: number
  udp_ports?: number[]
  udp_port: number
  networks: string[]
}

export async function getFirewallStatus(): Promise<FirewallStatus> {
  return api.get('/system/firewall', { timeout: 45000 })
}

export async function repairFirewall(): Promise<FirewallStatus> {
  return api.post('/system/firewall', undefined, { timeout: 45000 })
}

export async function setDeployment(payload: {
  mode?: string
  discovery_port?: number
}): Promise<{ ok: boolean; mode: string; discovery_port: number; discovery_active: boolean; firewall: FirewallStatus }> {
  return api.post('/system/deployment', payload, { timeout: 45000 })
}

// ---------------------------------------------------------------------------
//  文件传输大小限制（全局默认，字节，0=不限）
// ---------------------------------------------------------------------------

export interface FileTransferSettingsResponse {
  ok: boolean
  max_submission_file_bytes: number
  max_outgoing_file_bytes: number
}

export async function getFileTransferSettings(): Promise<FileTransferSettingsResponse> {
  return api.get('/system/file-transfer')
}

export async function setFileTransferSettings(payload: {
  max_submission_file_bytes?: number
  max_outgoing_file_bytes?: number
}): Promise<FileTransferSettingsResponse> {
  return api.post('/system/file-transfer', payload)
}

// ---------------------------------------------------------------------------
//  设备标签 id 展示策略（全局，WebUI 设备名格式）
// ---------------------------------------------------------------------------

export type DeviceIdMode = 'full' | 'short' | 'hidden'

export interface DeviceDisplayResponse {
  ok: boolean
  id_mode: DeviceIdMode
  id_short_len: number
}

export async function getDeviceDisplay(): Promise<DeviceDisplayResponse> {
  return api.get('/system/device-display')
}

export async function setDeviceDisplay(payload: {
  id_mode?: DeviceIdMode
  id_short_len?: number
}): Promise<DeviceDisplayResponse> {
  return api.post('/system/device-display', payload)
}

// ---------------------------------------------------------------------------
//  P2P 中继分流（屏幕广播/文件分发加速）
// ---------------------------------------------------------------------------
export interface P2pRelayConfig {
  min_targets: number
  relay_count: number
  relay_port: number
  ready_timeout_sec: number
  scope: string
  description: string
}

export interface P2pRelaySettingsResponse {
  ok: boolean
  enabled: boolean
  config: P2pRelayConfig
}

export interface P2pRelaySelftestResponse {
  ok: boolean
  reachable?: boolean
  error?: string
  online_count?: number
  latency_ms?: number
  host?: string
  port?: number
  device_a?: { id: string; name: string; lan_ip: string }
  device_b?: { id: string; name: string; lan_ip: string }
}

export async function getP2pRelaySettings(): Promise<P2pRelaySettingsResponse> {
  return api.get('/system/p2p-relay-settings')
}

export async function setP2pRelaySettings(payload: {
  enabled?: boolean
  config?: Partial<P2pRelayConfig>
}): Promise<P2pRelaySettingsResponse> {
  return api.post('/system/p2p-relay-settings', payload)
}

export async function runP2pRelaySelftest(): Promise<P2pRelaySelftestResponse> {
  return api.post('/system/p2p-relay-selftest', {})
}

// ---------------------------------------------------------------------------
//  移动端扫码 host 解析
// ---------------------------------------------------------------------------

export type QrHostKind = 'connection' | 'lan' | 'fallback'

export interface QrHostResponse {
  host: string
  kind: QrHostKind
  connection_ip: string | null
  candidates: string[]
  private_candidates: string[]
}

export async function getQrHost(): Promise<QrHostResponse> {
  return api.get('/system/qr-host')
}

// ---------------------------------------------------------------------------
//  SSL / HTTPS 证书管理
// ---------------------------------------------------------------------------

export interface SslCertInfo {
  subject_cn: string
  san_dns?: string[]
  issuer_cn: string
  issuer_org: string
  not_before: string
  not_after: string
}

export interface SslStatusResponse {
  enabled: boolean
  certfile: string
  keyfile: string
  /** 证书热重载是否已启用（本次启动开了 HTTPS）；true 时换证书无需重启 */
  hot_reload?: boolean
  cert_info?: SslCertInfo
  cert_parse_error?: string
}

export interface SslUploadResponse {
  ok: boolean
  message: string
  status: SslStatusResponse
}

export async function getSslStatus(): Promise<SslStatusResponse> {
  return api.get('/system/ssl/status')
}

export async function uploadSslCert(certfile: File, keyfile: File): Promise<SslUploadResponse> {
  const fd = new FormData()
  fd.append('certfile', certfile)
  fd.append('keyfile', keyfile)
  return api.post('/system/ssl/upload', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
}

export async function disableSsl(): Promise<{ ok: boolean; message: string }> {
  return api.post('/system/ssl/disable')
}

export async function getSslCertText(): Promise<{ cert_text: string; key_text: string }> {
  return api.get('/system/ssl/cert-text')
}

export async function saveSslText(certText: string, keyText: string): Promise<SslUploadResponse> {
  return api.post('/system/ssl/save-text', { cert_text: certText, key_text: keyText })
}

export async function renewSslCert(opts: { certfile?: File; cert_text?: string }): Promise<SslUploadResponse> {
  if (opts.certfile) {
    const fd = new FormData()
    fd.append('certfile', opts.certfile)
    return api.post('/system/ssl/renew-cert', fd, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
  }
  return api.post('/system/ssl/renew-cert-text', { cert_text: opts.cert_text })
}

// ---------------------------------------------------------------------------
//  重启服务器 (admin-only)
// ---------------------------------------------------------------------------

export interface RestartInfoResponse {
  supervised_by_config: string
  supervised_by_effective: string
  overridden: boolean
  hint: string
  self_restart: boolean
}

export interface RestartResponse {
  ok: boolean
  instance_id: string
  supervisor: string
  self_restart: boolean
  eta_sec: number
  hint: string
}

export interface RestartStatusResponse {
  ok: boolean
  instance_id: string
  started_at: number
  now: number
}

export async function getRestartInfo(): Promise<RestartInfoResponse> {
  return api.get('/system/restart-info')
}

export async function restartServer(): Promise<RestartResponse> {
  return api.post('/system/restart')
}

export async function getRestartStatus(): Promise<RestartStatusResponse> {
  // 重启探活:用更短的超时,且不弹错误 toast(失败被前端当作"还在重启")
  return api.get('/system/restart-status', { skipErrorToast: true, timeout: 2500 })
}

// ---------------------------------------------------------------------------
//  服务端配置编辑器（系统设置 → 服务器信息 →「服务器配置」对话框）
// ---------------------------------------------------------------------------

export interface AnnounceCfgResponse {
  ok: boolean
  title_max_length: number
  message_max_length: number
}

export async function getAnnounceCfg(): Promise<AnnounceCfgResponse> {
  return api.get('/system/announce')
}

export async function setAnnounceCfg(data: Record<string, unknown>): Promise<AnnounceCfgResponse> {
  return api.post('/system/announce', data)
}

export interface ScreenwatchCfgResponse {
  ok: boolean
  default_width: number
  default_height: number
  default_quality: number
  default_fps: number
  max_width: number
  max_height: number
  max_quality: number
  max_fps: number
  highres_max_width: number
  highres_max_height: number
  highres_max_quality: number
  command_timeout_sec: number
  max_image_base64_length: number
  max_cached_devices: number
}

export async function getScreenwatchCfg(): Promise<ScreenwatchCfgResponse> {
  return api.get('/system/screenwatch')
}

export async function setScreenwatchCfg(data: Record<string, unknown>): Promise<ScreenwatchCfgResponse> {
  return api.post('/system/screenwatch', data)
}

export interface IceServerEntry {
  urls: string
  username?: string
  credential?: string
}

export interface RemoteDesktopCfgResponse {
  ok: boolean
  ice_servers: IceServerEntry[]
}

export async function getRemoteDesktopCfg(): Promise<RemoteDesktopCfgResponse> {
  return api.get('/system/remote-desktop')
}

export async function setRemoteDesktopCfg(data: Record<string, unknown>): Promise<RemoteDesktopCfgResponse> {
  return api.post('/system/remote-desktop', data)
}

export interface TurnNativeEnv {
  supported: boolean
  available: boolean
  installed: boolean
  running: boolean
  reason: string
}

export interface TurnDockerEnv {
  installed: boolean
  available: boolean
  via_sudo: boolean
  running: boolean
  container_name: string
  reason: string
}

export interface TurnFirewallEnv {
  backend: string
  active: boolean
  can_configure: boolean
  detail: string
}

export interface TurnEnvInfo {
  platform: string
  distro_id: string
  distro_like: string
  distro_name: string
  pkg_manager: string
  has_systemd: boolean
  is_root: boolean
  has_passwordless_sudo: boolean
  can_auto_setup: boolean
  recommended_mode: 'native' | 'docker' | 'manual'
  recommend_reason: string
  local_ip: string
  suggested_public_host: string
  native: TurnNativeEnv
  docker: TurnDockerEnv
  firewall: TurnFirewallEnv
}

export interface TurnCloudRule {
  direction: string
  protocol: string
  port: string
  source: string
  purpose: string
}

export interface TurnManualGuide {
  reason: string
  native_label: string
  native_commands: string
  docker_commands: string
  firewall_ufw: string
  firewall_firewalld: string
  cloud_firewall_rules: TurnCloudRule[]
  notes: string[]
}

export interface TurnDetectResponse {
  ok: boolean
  env: TurnEnvInfo
  manual_guide: TurnManualGuide
}

export interface TurnSetupPayload {
  mode: 'auto' | 'native' | 'docker'
  public_host: string
  local_ip?: string
  port: number
  min_port: number
  max_port: number
  username: string
  password: string
  realm: string
  configure_firewall: boolean
  apply_to_config: boolean
}

export interface TurnSetupStep {
  name: string
  title: string
  status: 'ok' | 'warn' | 'skipped' | 'error'
  detail: string
}

export interface TurnProtocolProbeResult {
  ok: boolean
  rtt_ms?: number
  relayed_address?: string
  mapped_address?: string
  realm?: string
  warnings?: string[]
  error?: string
  local_ok?: boolean
  local_relayed_address?: string
}

export interface TurnSetupResponse {
  ok: boolean
  status: 'configured' | 'permission_required' | 'unsupported' | 'test_failed' | 'error' | 'busy' | 'invalid_params'
  mode?: 'native' | 'docker' | 'manual'
  message: string
  saved_to_config?: boolean
  apply_to_config?: boolean
  env?: TurnEnvInfo
  steps?: TurnSetupStep[]
  test_result?: {
    local_stun?: TurnProtocolProbeResult
    local_turn?: TurnProtocolProbeResult
    public_turn?: TurnProtocolProbeResult
  }
  ice_servers?: IceServerEntry[]
  generated_ice_servers?: IceServerEntry[]
  manual_guide?: TurnManualGuide
}

export interface TurnTestItem extends TurnProtocolProbeResult {
  urls: string
  kind: 'turn' | 'stun' | 'unknown'
  transport?: string
}

export interface TurnTestResponse {
  ok: boolean
  has_working_turn: boolean
  has_working_stun: boolean
  results: TurnTestItem[]
}

export async function detectRemoteDesktopTurn(): Promise<TurnDetectResponse> {
  return api.get('/system/remote-desktop/turn/detect', { skipErrorToast: true })
}

export async function setupRemoteDesktopTurn(data: TurnSetupPayload): Promise<TurnSetupResponse> {
  return api.post('/system/remote-desktop/turn/setup', data, { timeout: 360000, skipErrorToast: true })
}

export async function testRemoteDesktopTurn(data?: { ice_servers?: IceServerEntry[] }): Promise<TurnTestResponse> {
  return api.post('/system/remote-desktop/turn/test', data ?? {}, { timeout: 30000, skipErrorToast: true })
}

export interface AuthPolicyCfgResponse {
  ok: boolean
  token_expire_hours: number
  min_password_length: number
  force_password_change_on_default: boolean
  mfa: {
    enabled: boolean
    totp_enabled: boolean
    totp_required_for_role: string[]
    backup_code_count: number
    totp_window: number
    mfa_token_ttl_sec: number
  }
  webauthn: {
    enabled: boolean
    rp_id: string
    rp_name: string
    allowed_origins: string[]
    require_user_verification: boolean
    challenge_ttl_sec: number
  }
  lockout: {
    enabled: boolean
    user_max_failures: number
    user_window_minutes: number
    user_lockout_minutes: number
    ip_max_failures: number
    ip_window_minutes: number
    ip_block_minutes: number
    retention_days: number
  }
  session: {
    jti_enabled: boolean
    trusted_device_days: number
    max_sessions_per_user: number
  }
}

export async function getAuthPolicyCfg(): Promise<AuthPolicyCfgResponse> {
  return api.get('/system/auth-policy')
}

export async function setAuthPolicyCfg(data: Record<string, unknown>): Promise<AuthPolicyCfgResponse> {
  return api.post('/system/auth-policy', data)
}

export interface ServerInfraCfgResponse {
  ok: boolean
  host: string
  port: number
  cors_allowed_origins: string[]
  supervised_by: string
  startup: {
    strict: boolean
    check_port_conflict: boolean
    check_data_dir_writable: boolean
  }
  restart_required?: boolean
}

export async function getServerInfraCfg(): Promise<ServerInfraCfgResponse> {
  return api.get('/system/server-infra')
}

export async function setServerInfraCfg(data: Record<string, unknown>): Promise<ServerInfraCfgResponse> {
  return api.post('/system/server-infra', data)
}

export interface SecretsStatusResponse {
  ok: boolean
  jwt_secret_set: boolean
  secret_key_set: boolean
}

export async function getSecretsStatus(): Promise<SecretsStatusResponse> {
  return api.get('/system/secrets-status')
}

export async function rotateJwtSecret(): Promise<{ ok: boolean }> {
  return api.post('/system/rotate-jwt-secret', {})
}

export async function rotateSecretKey(confirm: string): Promise<{ ok: boolean; new_secret_key: string }> {
  return api.post('/system/rotate-secret-key', { confirm })
}

// ---- 使用手册 ----

export interface ManualStatusResponse {
  available: boolean
  compiled?: boolean
  url: string
  title: string
}

export async function getManualStatus(): Promise<ManualStatusResponse> {
  return api.get('/system/manual/status', { skipErrorToast: true })
}

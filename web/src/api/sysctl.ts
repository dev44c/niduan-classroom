import api from './index'

export type SysctlAction = 'shutdown' | 'restart' | 'cancel_shutdown' | 'rename' | 'logout' | 'sleep'

export interface SysctlCommandRequest {
  device_ids: string[]
  action: SysctlAction
  delay?: number
  reason?: string
  new_name?: string
}

export interface SysctlResult {
  ok: boolean
  error?: string
  new_name?: string
  need_restart?: boolean
}

export interface SysctlCommandResponse {
  ok: boolean
  results: Record<string, SysctlResult>
  error?: string
}

export async function sendSysctlCommand(req: SysctlCommandRequest): Promise<SysctlCommandResponse> {
  return api.post('/sysctl/command', req)
}

export async function shutdownDevices(
  deviceIds: string[],
  delay = 0,
  reason?: string,
): Promise<SysctlCommandResponse> {
  return sendSysctlCommand({ device_ids: deviceIds, action: 'shutdown', delay, reason })
}

export async function restartDevices(
  deviceIds: string[],
  delay = 0,
  reason?: string,
): Promise<SysctlCommandResponse> {
  return sendSysctlCommand({ device_ids: deviceIds, action: 'restart', delay, reason })
}

export async function cancelShutdown(deviceIds: string[]): Promise<SysctlCommandResponse> {
  return sendSysctlCommand({ device_ids: deviceIds, action: 'cancel_shutdown' })
}

export async function logoutDevices(deviceIds: string[]): Promise<SysctlCommandResponse> {
  return sendSysctlCommand({ device_ids: deviceIds, action: 'logout' })
}

export async function sleepDevices(deviceIds: string[]): Promise<SysctlCommandResponse> {
  return sendSysctlCommand({ device_ids: deviceIds, action: 'sleep' })
}

export async function renameComputer(deviceId: string, newName: string): Promise<SysctlCommandResponse> {
  return sendSysctlCommand({ device_ids: [deviceId], action: 'rename', new_name: newName })
}

// ===== 开机（网络唤醒 WOL，仅本地局域网部署可用）=====

export interface WolStatus {
  available: boolean
  reason?: string
  devices_with_mac: number
}

export interface WakeResponse {
  ok: boolean
  queued: number
  skipped_online: string[]
  skipped_no_mac: string[]
  est_seconds: number
}

export async function getWolStatus(): Promise<WolStatus> {
  return api.get('/sysctl/wol/status')
}

/** deviceIds 为空 = 当前用户可见的全部（离线）设备 */
export async function wakeDevices(deviceIds: string[], includeBigscreen = false): Promise<WakeResponse> {
  return api.post('/sysctl/wake', { device_ids: deviceIds, include_bigscreen: includeBigscreen })
}

// ===== Volume Control =====

export type VolumeAction = 'set' | 'mute' | 'unmute'

export async function sendVolumeCommand(
  deviceIds: string[],
  action: VolumeAction,
  volume?: number,
): Promise<SysctlCommandResponse> {
  const body: Record<string, unknown> = { device_ids: deviceIds, action }
  if (action === 'set' && volume !== undefined) body.volume = volume
  return api.post('/sysctl/volume', body)
}

// ===== Volume Lock =====

// 单台设备的锁状态：volume (0-100, null 表示未锁) + mute (true/false/null)
export interface VolumeLockState {
  action?: 'lock'
  volume?: number
  mute?: boolean
}

export interface VolumeLockResponse extends SysctlCommandResponse {
  // 每台设备合并后的最新锁状态，{} 表示未锁
  states?: Record<string, VolumeLockState>
}

export async function lockVolume(
  deviceIds: string[],
  volume?: number,
  mute?: boolean,
): Promise<VolumeLockResponse> {
  const body: Record<string, unknown> = { device_ids: deviceIds, action: 'lock' }
  if (volume !== undefined) body.volume = volume
  if (mute !== undefined) body.mute = mute
  return api.post('/sysctl/volume-lock', body)
}

/** 全部解锁（音量 + 静音） */
export async function unlockVolume(deviceIds: string[]): Promise<VolumeLockResponse> {
  return api.post('/sysctl/volume-lock', { device_ids: deviceIds, action: 'unlock' })
}

/** 只解音量约束，保留静音约束（若有） */
export async function unlockVolumeOnly(deviceIds: string[]): Promise<VolumeLockResponse> {
  return api.post('/sysctl/volume-lock', { device_ids: deviceIds, action: 'unlock_volume' })
}

/** 只解静音约束，保留音量约束（若有） */
export async function unlockMuteOnly(deviceIds: string[]): Promise<VolumeLockResponse> {
  return api.post('/sysctl/volume-lock', { device_ids: deviceIds, action: 'unlock_mute' })
}

export async function getVolumeLockStatus(
  deviceIds: string[],
): Promise<{ ok: boolean; states: Record<string, VolumeLockState> }> {
  return api.post('/sysctl/volume-lock/status', { device_ids: deviceIds })
}

// ===== Open URL =====

export type OpenUrlMode = 'normal' | 'kiosk'

/**
 * 打开网页。支持单个或多个网址（多标签批量），以及 normal/kiosk（全屏锁定）模式。
 * 后端保留 url 单字段向后兼容，这里统一走 urls。
 */
export async function openUrlOnDevices(
  deviceIds: string[],
  urls: string | string[],
  mode: OpenUrlMode = 'normal',
): Promise<SysctlCommandResponse> {
  const list = Array.isArray(urls) ? urls : [urls]
  return api.post('/sysctl/open-url', { device_ids: deviceIds, urls: list, mode })
}

/** 收回引导：关闭学生端常见浏览器进程。 */
export async function closeBrowsersOnDevices(
  deviceIds: string[],
): Promise<SysctlCommandResponse> {
  return api.post('/sysctl/close-browsers', { device_ids: deviceIds })
}

// ===== Send Keys（原生输入注入，无 PowerShell 开销）=====

/** 向设备发送按键：combo=组合键名列表（如 ['ctrl','s']、['f5']），或 text=键入文本。 */
export async function sendKeys(
  deviceIds: string[],
  payload: { combo?: string[]; text?: string },
): Promise<SysctlCommandResponse> {
  return api.post('/sysctl/send-keys', {
    device_ids: deviceIds,
    combo: payload.combo,
    text: payload.text,
  })
}

// ===== Device Restrictions =====

export interface RestrictionsMap {
  usb?: boolean
  dvd?: boolean
  printer?: boolean
  taskmgr?: boolean
  ctrl_alt_del?: boolean
}

export async function setRestrictions(
  deviceIds: string[],
  restrictions: RestrictionsMap,
): Promise<SysctlCommandResponse> {
  return api.post('/syspolicy/restrictions', { device_ids: deviceIds, restrictions })
}

export async function getRestrictions(
  deviceIds: string[],
): Promise<{ ok: boolean; results: Record<string, { ok: boolean; restrictions?: RestrictionsMap }> }> {
  return api.post('/syspolicy/restrictions/get', { device_ids: deviceIds })
}

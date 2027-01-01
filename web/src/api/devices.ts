import { ref } from 'vue'
import api from './index'

// ── 设备标签 id 展示策略（全局，管理员在系统设置里配置；启动时由 Sidebar 加载） ──
export type DeviceIdMode = 'full' | 'short' | 'hidden'
const _idMode = ref<DeviceIdMode>('full')
const _idShortLen = ref(8)

/** 应用服务端下发的展示策略（响应式：所有用到设备标签的视图会即时重渲染）。 */
export function setDeviceIdDisplay(mode: DeviceIdMode, shortLen?: number): void {
  _idMode.value = mode === 'short' || mode === 'hidden' ? mode : 'full'
  if (typeof shortLen === 'number' && Number.isFinite(shortLen)) {
    _idShortLen.value = Math.max(1, Math.min(16, Math.floor(shortLen)))
  }
}

/** 当前策略（供系统设置表单回填）。 */
export function getDeviceIdDisplay(): { mode: DeviceIdMode; shortLen: number } {
  return { mode: _idMode.value, shortLen: _idShortLen.value }
}

let _ddLoaded = false
/** 启动时拉取全局展示策略并应用（默认只拉一次；读取失败保持默认 full）。 */
export async function loadDeviceIdDisplay(force = false): Promise<void> {
  if (_ddLoaded && !force) return
  _ddLoaded = true
  try {
    const res: any = await api.get('/system/device-display')
    if (res && res.ok) setDeviceIdDisplay(res.id_mode, res.id_short_len)
  } catch {
    // 读取失败保持默认 full，不影响设备标签展示
  }
}

/** 按策略格式化 id 部分：full→完整；short→前 N 位；hidden→空串(不显示)。 */
function _fmtId(rawId: string): string {
  const s = String(rawId || '').trim()
  if (!s || _idMode.value === 'hidden') return ''
  if (_idMode.value === 'short') return s.slice(0, _idShortLen.value)
  return s
}

export interface Device {
  id: string
  name: string
  ip?: string
  group_id?: number
  group_name?: string
  os_info?: string
  online: boolean
  battery_has?: boolean
  battery_percent?: number
  battery_plugged?: boolean
  last_seen?: string
  last_status_at?: string
  last_status_module?: string
  bound_student_name?: string
  bound_student_id?: string
  lock_screen?: boolean
  input_lock?: boolean
  desktop_lock?: boolean
  hotkey_block?: boolean
  in_exam?: boolean
  headless?: boolean  // 无人登录(登录屏)的 headless 客户端：仅看屏/远程控制可用
  is_bigscreen?: boolean  // 教室大屏
  webview2_available?: boolean | null  // null/undefined=旧版未上报; true=已装; false=缺失已降级
  webview2_version?: string
  ui_mode?: string
  ui_fallback_reason?: string
}

/**
 * 设备标识(不含学生名)：规范化为 `计算机名(设备id)`。
 * 用于已经单独显示了学生姓名的场景(座位格、应答人副行等)，避免重复学生名。
 * id 部分按全局展示策略格式化(完整/前N位/不显示)；计算机名缺失时回退为完整 id。
 */
export function deviceNameWithId(d: { id?: string; name?: string }): string {
  const rawId = String(d.id || '').trim()
  const rawName = String(d.name || '').trim()
  if (!rawName) return rawId // 无主机名：唯一标识就是 id，原样显示
  const idPart = _fmtId(rawId)
  return idPart ? `${rawName}(${idPart})` : rawName
}

/**
 * 规范化设备显示名：
 * - 被签到绑定(bound_student_name 非空) → `学生姓名(计算机名·设备id)`
 * - 否则 → `计算机名(设备id)`
 * id 部分按全局展示策略格式化(完整/前N位/不显示)。
 */
export function deviceDisplayName(
  d: { id?: string; name?: string; bound_student_name?: string },
): string {
  const student = String(d.bound_student_name || '').trim()
  if (!student) return deviceNameWithId(d)
  const rawId = String(d.id || '').trim()
  const rawName = String(d.name || '').trim()
  const name = rawName || rawId
  const idPart = _fmtId(rawId)
  return rawName && idPart
    ? `${student}(${name}·${idPart})`
    : `${student}(${name})`
}

/** 简洁展示名：已签到优先学生姓名，否则计算机名，最后兜底设备 ID */
export function deviceFriendlyName(
  d: { id?: string; name?: string; bound_student_name?: string },
): string {
  const student = String(d.bound_student_name || '').trim()
  if (student) return student
  const name = String(d.name || '').trim()
  if (name) return name
  return String(d.id || '').trim()
}

export interface DevicesResponse {
  ok: boolean
  devices: Device[]
}

export async function getDevices(): Promise<DevicesResponse> {
  return api.get('/devices')
}

export async function getDevice(id: string) {
  return api.get(`/devices/${id}`)
}

export async function deleteDevice(id: string) {
  return api.delete(`/devices/${id}`)
}

export async function getDeviceLogs(id: string, limit = 50) {
  return api.get(`/devices/${id}/logs`, { params: { limit } })
}

export async function getOnlineDevices() {
  return api.get('/devices/online')
}

export interface ScreenWatchPollRequest {
  device_ids?: string[]
  group_ids?: number[]
  max_width?: number
  max_height?: number
  quality?: number
  timeout_sec?: number
}

export interface ScreenWatchThumbnail {
  format: 'jpeg'
  width: number
  height: number
  captured_at: string
  image_data_url: string
}

export interface ScreenWatchResultItem {
  ok: boolean
  error?: string
  thumbnail?: ScreenWatchThumbnail
}

export interface ScreenWatchPollResponse {
  ok: boolean
  results: Record<string, ScreenWatchResultItem>
  target_device_ids: string[]
  options: {
    max_width: number
    max_height: number
    quality: number
    timeout_sec: number
  }
}

export async function pollScreenwatch(req: ScreenWatchPollRequest) {
  return api.post<ScreenWatchPollResponse>('/devices/screenwatch/poll', req, { skipErrorToast: true })
}

// ===== 待下发命令 =====

export interface PendingCommand {
  id: number
  device_id: string
  module: string
  action: string
  status: string
  created_at: string
  expires_at: string
  delivered_at: string
}

export interface PendingCommandsResponse {
  ok: boolean
  commands: PendingCommand[]
}

export async function getDevicePendingCommands(deviceId: string, status?: string): Promise<PendingCommandsResponse> {
  return api.get(`/devices/${deviceId}/pending-commands`, { params: status ? { status } : {} })
}

export async function cancelPendingCommands(deviceId: string, commandIds: number[]) {
  return api.post(`/devices/${deviceId}/pending-commands/cancel`, { command_ids: commandIds })
}

/** 标记/取消教室大屏 */
export function setDeviceBigscreen(id: string, isBigscreen: boolean) {
  return api.post(`/devices/${encodeURIComponent(id)}/bigscreen`, { is_bigscreen: isBigscreen })
}

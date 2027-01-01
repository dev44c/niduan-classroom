import api from './index'

export interface StartBroadcastRequest {
  source_type?: 'teacher' | 'student'
  source_device_id?: string
  source_stream_mode?: 'primary_preferred' | 'compat_only'
  device_ids?: string[]
  quality?: number
  fps?: number
  max_width?: number
  max_height?: number
  /** 学生端初始显示模式（默认全屏） */
  mode?: 'fullscreen' | 'windowed'
  /** 全屏投屏时是否锁定学生端键鼠 + 隐藏指针（默认开） */
  lock_input?: boolean
}

export interface BroadcastStatus {
  ok: boolean
  active: boolean
  session_id?: string
  source_type?: string
  source_device_id?: string
  source_stream_mode?: 'primary_preferred' | 'compat_only'
  target_mode?: 'all' | 'selected'
  target_count?: number
  configured_target_device_ids?: string[]
  effective_target_device_ids?: string[]
  mode?: 'fullscreen' | 'windowed'
  lock_input?: boolean
  quality?: number
  fps?: number
  max_width?: number
  max_height?: number
  started_at?: number
  has_frame?: boolean
  source_stats?: BroadcastSourcePerformance
  ingress_fps?: number
  ingress_fps_1s?: number
  ingress_fps_by_stream?: Record<'primary' | 'compat', number>
  ingress_fps_1s_by_stream?: Record<'primary' | 'compat', number>
  source_telemetry_updated_at?: number | null
  source_telemetry_age_ms?: number | null
  devices?: BroadcastDevicePerformance[]
}

export interface BroadcastSourcePerformance {
  capture_fps?: number | null
  encode_fps?: number | null
  capture_fps_1s?: number | null
  encode_fps_1s?: number | null
  send_fps?: number | null
  static_mode?: boolean
}

export interface BroadcastDevicePerformance {
  id: string
  target_fps: number
  received_fps: number | null
  received_fps_1s: number | null
  displayed_fps: number | null
  displayed_fps_1s: number | null
  telemetry_updated_at?: number | null
  telemetry_age_ms?: number | null
  renderer: string
  route: 'primary' | 'primary_probe' | 'compat' | ''
  queue_depth: number | null
  frame_age_ms: number | null
  static_mode: boolean
  reason: string
  primary_ready: boolean | null
  primary_capable: boolean | null
}

export interface UpdateTargetsResult {
  ok: boolean
  target_mode?: 'all' | 'selected'
  target_count?: number
  added?: number
  removed?: number
  error?: string
}

export function startBroadcast(req: StartBroadcastRequest) {
  return api.post('/screenbroadcast/start', req)
}

export function stopBroadcast() {
  return api.post('/screenbroadcast/stop')
}

export function getBroadcastStatus(): Promise<BroadcastStatus> {
  return api.get('/screenbroadcast/status')
}

export function broadcastControl(action: string, value: any, extra?: Record<string, any>) {
  return api.post('/screenbroadcast/control', { action, value, ...(extra || {}) })
}

export function broadcastSetParams(quality?: number, fps?: number, bitrateKbps?: number) {
  return api.post('/screenbroadcast/control', {
    action: 'set_params', quality, fps, bitrate_kbps: bitrateKbps,
  })
}

export function broadcastPause() {
  return api.post('/screenbroadcast/control', { action: 'pause' })
}

export function broadcastResume() {
  return api.post('/screenbroadcast/control', { action: 'resume' })
}

export interface BroadcastModeResult {
  ok: boolean
  partial?: boolean
  failed_ids?: string[]
  error?: string
}

export function broadcastSetMode(
  value: 'fullscreen' | 'windowed', targetIds?: string[],
): Promise<BroadcastModeResult> {
  return api.post('/screenbroadcast/control', {
    action: 'set_mode',
    value,
    target_ids: targetIds,
  })
}

export function broadcastRequestKeyframe() {
  return api.post('/screenbroadcast/keyframe')
}

/**
 * 上报编码器状态变化(降级到软件 H.264 / 兜底 MJPEG / 恢复硬件)。
 * 纯诊断用途:让服务端日志能看到"教师端何时因硬件编码器被后台回收而降级",
 * 便于事后定位"选 H.264 却全班 MJPEG"。fire-and-forget,失败忽略。
 */
export function reportEncoderEvent(event: string, detail?: Record<string, any>) {
  return api.post('/screenbroadcast/encoder-event', { event, detail: detail || {} })
}

/**
 * 广播进行中实时调整接收设备。
 * deviceIds 为空 = 广播给全部在线设备，且未开机设备开机后自动加入；
 * 非空 = 仅这些设备接收。新增的设备开始投屏，移除的设备停止投屏。
 */
export function broadcastUpdateTargets(deviceIds: string[]): Promise<UpdateTargetsResult> {
  return api.post('/screenbroadcast/update-targets', { device_ids: deviceIds })
}

// ── 学生投屏 (student-present) ──

export interface StudentPresentPayload {
  source_device_id: string
  source_stream_mode?: 'primary_preferred' | 'compat_only'
  target_device_ids?: string[]
  notify_source?: boolean
  fps?: number
  max_width?: number
  max_height?: number
  quality?: number
  bitrate_kbps?: number
  mode?: 'fullscreen' | 'windowed'
  lock_input?: boolean
  source_label?: string
}

export interface StudentPresentResult {
  ok: boolean
  session_id?: string
  source_device_id?: string
  target_count?: number
  error?: string
}

export function startStudentPresent(payload: StudentPresentPayload): Promise<StudentPresentResult> {
  return api.post('/screenbroadcast/webrtc/student-present/start', payload)
}

export function stopStudentPresent(): Promise<{ ok: boolean }> {
  return api.post('/screenbroadcast/webrtc/student-present/stop')
}

export function studentPresentDisplay(mode: 'fullscreen' | 'windowed'): Promise<{ ok: boolean; mode?: string; error?: string }> {
  return api.post('/screenbroadcast/webrtc/student-present/display', { mode })
}

// ── 学生投屏 v3 (二进制管道;老学生端源不支持时回退上面的 WebRTC 版) ──

export interface StudentPresentV3Result extends StudentPresentResult {
  transport?: 'v3'
  all_v3_capable?: boolean
  detail?: string
}

export function startStudentPresentV3(payload: StudentPresentPayload): Promise<StudentPresentV3Result> {
  return api.post('/screenbroadcast/student-present/start', payload)
}

export function stopStudentPresentV3(): Promise<{ ok: boolean }> {
  return api.post('/screenbroadcast/student-present/stop')
}

import api from './index'

// ── 请求类型 ──

export interface StartStreamRequest {
  device_ids?: string[]
  group_ids?: number[]
  fps?: number
  max_width?: number
  max_height?: number
  quality?: number
  monitor_index?: number
}

export interface StopStreamRequest {
  device_ids?: string[]
  group_ids?: number[]
}

export interface HiresRequest {
  device_id: string
  max_width?: number
  max_height?: number
  quality?: number
  monitor_index?: number
}

export interface ListMonitorsRequest {
  device_id: string
}

// ── 响应类型 ──

export interface ScreenWatchThumbnail {
  format: 'jpeg'
  width: number
  height: number
  captured_at: string
  image_data_url: string
  monitor_index?: number
  frame_hash?: string
}

export interface ScreenWatchResultItem {
  ok: boolean
  error?: string
  thumbnail?: ScreenWatchThumbnail
}

export interface StartStreamResponse {
  ok: boolean
  results: Record<string, { ok: boolean; error?: string; message?: string }>
  target_device_ids: string[]
  options: {
    fps: number
    max_width: number
    max_height: number
    quality: number
    monitor_index: number
  }
}

export interface StopStreamResponse {
  ok: boolean
  results: Record<string, { ok: boolean; error?: string }>
  target_device_ids: string[]
}

export interface CachedFramesResponse {
  ok: boolean
  frames: Record<string, ScreenWatchResultItem>
  count: number
}

export interface MonitorInfo {
  index: number
  left: number
  top: number
  width: number
  height: number
  label: string
}

export interface ListMonitorsResponse {
  ok: boolean
  monitors?: MonitorInfo[]
  error?: string
}

// ── API 调用 ──

export function startStream(req: StartStreamRequest): Promise<StartStreamResponse> {
  return api.post('/devices/screenwatch/start', req, { skipErrorToast: true })
}

export function stopStream(req: StopStreamRequest): Promise<StopStreamResponse> {
  return api.post('/devices/screenwatch/stop', req, { skipErrorToast: true })
}

export function getCachedFrames(deviceIds?: string[]): Promise<CachedFramesResponse> {
  const params = deviceIds && deviceIds.length > 0
    ? { device_ids: deviceIds.join(',') }
    : undefined
  return api.get('/devices/screenwatch/cached-frames', { params })
}

export function requestHires(req: HiresRequest): Promise<ScreenWatchResultItem> {
  return api.post('/devices/screenwatch/hires', req, { skipErrorToast: true })
}

export function listMonitors(req: ListMonitorsRequest): Promise<ListMonitorsResponse> {
  return api.post('/devices/screenwatch/list-monitors', req, { skipErrorToast: true })
}

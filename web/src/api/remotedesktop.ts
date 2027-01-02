import api from './index'

export interface SessionInfo {
  session_id: string
  device_id: string
  method: 'webrtc' | 'vnc'
  state: 'pending' | 'active' | 'closed'
  created_at: number
}

export interface CreateSessionResponse {
  ok: boolean
  session_id: string
  method: string
  sdp_offer?: RTCSessionDescriptionInit
  ice_candidates?: RTCIceCandidateInit[]
  gathering_done?: boolean
}

export interface CreateSessionOptions {
  enable_audio?: boolean
  enable_clipboard?: boolean
  control_mode?: ControlMode
  fps?: number
  quality?: number
  max_width?: number
  max_height?: number
  monitor_index?: number
}

export function createSession(
  deviceId: string,
  method: 'webrtc' | 'vnc',
  options: CreateSessionOptions = {},
): Promise<CreateSessionResponse> {
  const body: Record<string, unknown> = {
    device_id: deviceId,
    method,
    enable_audio: !!options.enable_audio,
    enable_clipboard: options.enable_clipboard !== false,
  }
  if (options.control_mode != null) body.control_mode = options.control_mode
  for (const k of ['fps', 'quality', 'max_width', 'max_height', 'monitor_index'] as const) {
    if (options[k] != null) body[k] = options[k]
  }
  return api.post('/remote-desktop/session', body, { skipErrorToast: true } as any)
}

export interface MonitorInfo {
  index: number
  left: number
  top: number
  width: number
  height: number
  label: string
}

export function setSessionParams(
  sessionId: string,
  params: {
    fps?: number
    quality?: number
    max_width?: number
    max_height?: number
    monitor_index?: number
    enable_audio?: boolean
  },
): Promise<{
  ok: boolean
  ignored?: boolean
  monitor_requires_reconnect?: boolean
  audio_enabled?: boolean
  audio_available?: boolean
  audio_reason?: string
}> {
  return api.post(`/remote-desktop/session/${sessionId}/params`, params, { skipErrorToast: true } as any)
}

export function listSessionMonitors(
  sessionId: string,
): Promise<{ ok: boolean; monitors: MonitorInfo[] }> {
  return api.post(`/remote-desktop/session/${sessionId}/list-monitors`, {}, { skipErrorToast: true } as any)
}

export function getIceServers(): Promise<{ ok: boolean; ice_servers: RTCIceServer[] }> {
  return api.get('/remote-desktop/ice-servers', { skipErrorToast: true } as any)
}

export function getRemoteClipboard(sessionId: string): Promise<{ ok: boolean; text?: string }> {
  return api.get(`/remote-desktop/session/${sessionId}/clipboard`, { skipErrorToast: true } as any)
}

export function destroySession(sessionId: string): Promise<{ ok: boolean }> {
  return api.delete(`/remote-desktop/session/${sessionId}`, { skipErrorToast: true } as any)
}

export function sendSignal(
  sessionId: string,
  signal: {
    type: string
    sdp?: string
    candidate?: RTCIceCandidateInit
    candidates?: RTCIceCandidateInit[]
  },
): Promise<{ ok: boolean; ice_candidates?: RTCIceCandidateInit[]; gathering_done?: boolean }> {
  return api.post(`/remote-desktop/session/${sessionId}/signal`, signal, { skipErrorToast: true } as any)
}

export function listSessions(): Promise<{ ok: boolean; sessions: SessionInfo[] }> {
  return api.get('/remote-desktop/sessions')
}

export function sendInputEvents(
  sessionId: string,
  events: Array<Record<string, unknown>>,
): Promise<{ ok: boolean }> {
  return api.post('/remote-desktop/input', { session_id: sessionId, events })
}

export type ControlMode = 'view_only' | 'shared' | 'teacher_only'

export function setControlMode(
  sessionId: string,
  mode: ControlMode,
): Promise<{ ok: boolean; control_mode?: string }> {
  return api.post(
    `/remote-desktop/session/${sessionId}/control-mode`,
    { mode },
    { skipErrorToast: true } as any,
  )
}

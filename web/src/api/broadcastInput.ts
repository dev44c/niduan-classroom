import api from './index'

export interface DeviceStatus {
  ok: boolean
  mode?: 'full' | 'input_only'
  error?: string
}

export interface CreateBroadcastResponse {
  ok: boolean
  session_id: string
  rdp_session_id: string
  sdp_offer?: RTCSessionDescriptionInit
  ice_candidates?: RTCIceCandidateInit[]
  devices: Record<string, DeviceStatus>
  active_count: number
  total_count: number
}

export interface BroadcastSessionStatus {
  ok: boolean
  session_id: string
  state: string
  reference_device_id: string
  devices: Record<string, { online: boolean; active: boolean; mode: string }>
  active_count: number
  total_count: number
}

export function createBroadcastSession(
  deviceIds: string[],
  referenceDeviceId: string,
): Promise<CreateBroadcastResponse> {
  return api.post('/broadcast-input/session', {
    device_ids: deviceIds,
    reference_device_id: referenceDeviceId,
  })
}

export function sendBroadcastSignal(
  sessionId: string,
  signal: { type: string; sdp?: string; candidate?: RTCIceCandidateInit },
): Promise<{ ok: boolean; ice_candidates?: RTCIceCandidateInit[] }> {
  return api.post(`/broadcast-input/session/${sessionId}/signal`, signal)
}

export function sendBroadcastInput(
  sessionId: string,
  events: Array<Record<string, unknown>>,
): Promise<{ ok: boolean }> {
  return api.post('/broadcast-input/send', { session_id: sessionId, events })
}

export function destroyBroadcastSession(sessionId: string): Promise<{ ok: boolean }> {
  return api.delete(`/broadcast-input/session/${sessionId}`)
}

export function getBroadcastStatus(sessionId: string): Promise<BroadcastSessionStatus> {
  return api.get(`/broadcast-input/session/${sessionId}/status`)
}

export function listBroadcastSessions(): Promise<{ ok: boolean; sessions: any[] }> {
  return api.get('/broadcast-input/sessions')
}

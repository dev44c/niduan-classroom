import api from './index'
import type { WhiteboardDocument, Stroke } from '@/components/whiteboard/document'

export type RoomOperation = { op_id: string; kind: 'add' | 'undo' | 'clear'; stroke?: Stroke }
export type RoomDelta = { seq: number } & ({ kind: 'add'; stroke: Stroke } | { kind: 'remove'; stroke_id: string } | { kind: 'clear' })
export type RoomState = { id: string; revision: number; closed: boolean; enabled: boolean; can_write: boolean; actor: string;
  class_session_id?: number | null; class_title?: string; close_reason?: string;
  status: string; expires_at: number; server_time: number; document?: WhiteboardDocument; operations?: RoomDelta[];
  participants?: { id: string; name: string; status: string }[] }
export type RoomSummary = { id: string; owner_name: string; closed: boolean; created_at: number; expires_at: number; class_session_id: number | null; class_title: string; close_reason: string }
export type RoomClassChoice = { id: number; title: string; class_name: string; created_by: string; expires_at: string }
export type RoomTransport = { read: (revision: number, signal: AbortSignal) => Promise<RoomState>; send: (operation: RoomOperation) => Promise<unknown> }
const base = (id: string) => `/whiteboard-rooms/${encodeURIComponent(id)}`
const config = { skipErrorToast: true }
export const roomsApi = {
  list: () => api.get<RoomSummary[]>('/whiteboard-rooms', config),
  classes: () => api.get<RoomClassChoice[]>('/whiteboard-rooms/class-sessions', config),
  create: (id: string, revision: number, classSessionId?: number) => api.post<{ id: string }>(`/whiteboard-rooms?board_id=${encodeURIComponent(id)}&expected_revision=${revision}${classSessionId ? `&class_session_id=${classSessionId}` : ''}`, {}, config),
  manage: (id: string, action: string, participant = '') => api.post<{ token?: string }>(`${base(id)}/manage?action=${encodeURIComponent(action)}&participant_id=${encodeURIComponent(participant)}`, {}, config),
  export: (id: string) => api.post(`${base(id)}/export`, {}, config),
  teacher: (id: string): RoomTransport => ({
    read: (revision, signal) => api.get(`${base(id)}?revision=${revision}`, { ...config, signal }),
    send: operation => api.post(`${base(id)}/operations`, operation, config),
  }),
}

// These requests never use the teacher Axios instance or its login redirects.
async function participantRequest(path: string, token: string, body?: unknown, signal?: AbortSignal, invitation?: string) {
  const controller = new AbortController()
  const abort = () => controller.abort()
  if (signal?.aborted) abort()
  signal?.addEventListener('abort', abort, { once: true })
  const timeout = setTimeout(abort, 8000)
  try {
    const response = await fetch('/api' + path, { method: 'POST', credentials: 'omit', cache: 'no-store', referrerPolicy: 'no-referrer',
      headers: { 'Content-Type': 'application/json', 'X-Whiteboard-Participant': token, ...(invitation ? { 'X-Whiteboard-Invite': invitation } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body), signal: controller.signal })
    if (!response.ok) throw { status: response.status }
    return await response.json()
  } finally { clearTimeout(timeout); signal?.removeEventListener('abort', abort) }
}
export const participantRoomsApi = {
  join: (id: string, invitation: string, token: string, name: string) => participantRequest(`${base(id)}/join`, token, { name }, undefined, invitation),
  transport: (id: string, token: string): RoomTransport => ({
    read: (revision, signal) => participantRequest(`${base(id)}/participant/view?revision=${revision}`, token, undefined, signal),
    send: operation => participantRequest(`${base(id)}/participant/operations`, token, operation),
  }),
}
export function participantToken() {
  const bytes = crypto.getRandomValues(new Uint8Array(32))
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

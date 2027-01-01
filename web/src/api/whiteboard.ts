import api from './index'
import type { WhiteboardDocument } from '@/components/whiteboard/document'

export type BoardSummary = { id: string; title: string; revision: number; created_by: string; created_at: string; updated_at: string }
export type CloudBoard = BoardSummary & { document: WhiteboardDocument }
export type SaveBoard = { request_id: string; expected_revision: number; document: WhiteboardDocument }
export type BoardShare = { id: string; mode: 'snapshot' | 'live'; revision: number; created_at: number; expires_at: number }
export const whiteboardSharesApi = {
  list: (id: string) => api.get<{ items: BoardShare[] }>(`/whiteboards/${encodeURIComponent(id)}/shares`, { skipErrorToast: true }),
  create: (id: string, revision: number, mode: string, duration: number) => api.post<{ item: BoardShare & { token: string } }>(`/whiteboards/${encodeURIComponent(id)}/shares?expected_revision=${revision}&mode=${encodeURIComponent(mode)}&duration=${duration}`, {}, { skipErrorToast: true }),
  revoke: (id: string, shareId: string) => api.delete(`/whiteboards/${encodeURIComponent(id)}/shares/${encodeURIComponent(shareId)}`, { skipErrorToast: true }),
}
export const whiteboardApi = {
  delete: (id: string, revision: number) => api.delete<{ ok: boolean }>(`/whiteboards/${encodeURIComponent(id)}?expected_revision=${revision}`, { skipErrorToast: true }),
  list: (offset = 0) => api.get<{ ok: boolean; items: BoardSummary[]; total: number }>(`/whiteboards?limit=20&offset=${offset}`, { skipErrorToast: true }),
  get: (id: string) => api.get<{ ok: boolean; item: CloudBoard }>(`/whiteboards/${encodeURIComponent(id)}`, { skipErrorToast: true }),
  save: (id: string, payload: SaveBoard) => api.put<{ ok: boolean; item: CloudBoard }>(`/whiteboards/${encodeURIComponent(id)}`, payload, { skipErrorToast: true }),
}

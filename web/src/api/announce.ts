import api from './index'

export type AnnounceLevel = 'info' | 'warning' | 'error' | 'success'
export type AnnounceVisibility = 'visible' | 'hidden' | 'deleted'

export interface CreateAnnounceRequest {
  title?: string
  message: string
  level?: AnnounceLevel
}

export interface AnnounceItem {
  announce_id: string
  title: string
  message: string
  level: AnnounceLevel
  sender: string
  created_at: string
  visibility: AnnounceVisibility
  delivered_count: number
  read_count: number
  total_students: number
}

export interface AnnounceReceiptItem {
  device_id: string
  command_status: string
  command_error: string
  command_updated_at: string
  delivered_at: string
  read_at: string
  receipt_status: string
  receipt_message: string
  student_id: string
  student_name: string
}

export interface AnnounceStudentEntry {
  student_id: string
  student_name: string
  class_name: string
  read_at?: string
}

export interface AnnounceStudentStatus {
  read: AnnounceStudentEntry[]
  unread: AnnounceStudentEntry[]
}

export async function createAnnounce(req: CreateAnnounceRequest): Promise<{ ok: boolean; announce_id?: string; error?: string }> {
  return api.post('/announce', req)
}

export async function updateAnnounce(announceId: string, req: CreateAnnounceRequest): Promise<{ ok: boolean }> {
  return api.put(`/announce/${encodeURIComponent(announceId)}`, req)
}

export async function listAnnouncements(limit = 50, visibility = ''): Promise<{ ok: boolean; items: AnnounceItem[] }> {
  const params = new URLSearchParams({ limit: String(Math.max(1, Math.min(limit, 200))) })
  if (visibility) params.set('visibility', visibility)
  return api.get(`/announce?${params}`)
}

export async function updateAnnounceVisibility(
  announceId: string,
  visibility: AnnounceVisibility,
): Promise<{ ok: boolean }> {
  return api.patch(`/announce/${encodeURIComponent(announceId)}/visibility`, { visibility })
}

export async function deleteAnnounce(announceId: string): Promise<{ ok: boolean }> {
  return api.delete(`/announce/${encodeURIComponent(announceId)}`)
}

export async function getAnnounceReceipts(
  announceId: string,
  limit = 500,
): Promise<{ ok: boolean; receipts: AnnounceReceiptItem[]; student_status?: AnnounceStudentStatus }> {
  const safe = Math.max(1, Math.min(limit, 2000))
  return api.get(`/announce/${encodeURIComponent(announceId)}/receipts?limit=${safe}`)
}

export async function getAnnounceBoardVisibility(): Promise<{ ok: boolean; visible: boolean }> {
  return api.get('/announce/board/visibility')
}

export async function setAnnounceBoardVisibility(visible: boolean): Promise<{ ok: boolean; visible: boolean }> {
  return api.post('/announce/board/visibility', { visible })
}

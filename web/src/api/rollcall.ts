import api from './index'

export type IdentityType = 'student' | 'guest'
export type CheckinType = 'self' | 'teacher_proxy' | string

export interface RollcallSession {
  id: number
  title: string
  class_name_snapshot: string
  status: 'active' | 'closed' | string
  created_by: string
  created_at: string
  started_at: string
  expires_at: string
  closed_at: string
  session_code: string
  mode: string
}

export interface RollcallTargetItem {
  student_id: string
  student_name_snapshot: string
  class_name_snapshot: string
  responded: boolean
  revoked?: boolean
  checkin_type?: CheckinType
  checkin_at?: string
  proxy_reason?: string
  proxy_by?: string
  revoked_at?: string
  revoked_by?: string
  revoke_reason?: string
  risk_level?: string
  risk_reason?: string
}

export interface RollcallAttendanceRow {
  id: number
  session_id: number
  identity_type: IdentityType
  identity_id: string
  display_name_snapshot: string
  checkin_type: CheckinType
  checkin_at: string
  ip: string
  user_agent: string
  revoked_at: string
  revoked_by: string
  revoke_reason: string
  risk_level: string
  risk_reason: string
  extra_json: string
}

export interface RollcallStats {
  target_count: number
  present_count: number
  absent_count: number
  proxy_count: number
  guest_count: number
  revoked_count: number
  risk_count: number
}

export interface RollcallAuditEvent {
  id: number
  session_id: number
  event_type: string
  actor_type: string
  actor_id: string
  target_identity_type: string
  target_identity_id: string
  ip: string
  user_agent: string
  detail_json: string
  created_at: string
}

export interface RollcallStartResponse {
  ok: boolean
  session: RollcallSession
  join_url: string
  notify?: {
    mode: 'all' | 'targets' | 'none' | string
    target_device_ids: string[]
    results: Record<string, { ok: boolean; error?: string }>
    notified_count: number
    failed_count: number
  }
}

export interface RollcallDetailResponse {
  ok: boolean
  session: RollcallSession
  targets: RollcallTargetItem[]
  attendance: RollcallAttendanceRow[]
  stats: RollcallStats
  audit_events: RollcallAuditEvent[]
}

export async function startByodRollcall(req: {
  title: string
  class_name: string
  expires_in_sec: number
  target_student_ids: string[]
  notify_mode?: 'auto' | 'all' | 'targets' | 'none'
  notify_device_ids?: string[]
  notify_group_ids?: number[]
}): Promise<RollcallStartResponse> {
  return api.post('/rollcall/start', {
    title: req.title || '',
    class_name: req.class_name || '',
    expires_in_sec: Math.max(10, req.expires_in_sec || 120),
    target_student_ids: req.target_student_ids || [],
    notify_mode: req.notify_mode,
    notify_device_ids: req.notify_device_ids,
    notify_group_ids: req.notify_group_ids
  })
}

export async function getRollcallDetail(sessionId: number): Promise<RollcallDetailResponse> {
  return api.get(`/rollcall/${Math.max(1, sessionId)}`)
}

export async function proxyCheckin(sessionId: number, studentId: string, reason: string): Promise<any> {
  return api.post(`/rollcall/${Math.max(1, sessionId)}/proxy-checkin`, {
    student_id: studentId,
    reason
  })
}

export async function revokeAttendance(
  sessionId: number,
  identityType: IdentityType,
  identityId: string,
  reason: string
): Promise<any> {
  return api.post(`/rollcall/${Math.max(1, sessionId)}/revoke`, {
    identity_type: identityType,
    identity_id: identityId,
    reason
  })
}

export async function closeRollcall(sessionId: number, reason: string): Promise<any> {
  return api.post(`/rollcall/${Math.max(1, sessionId)}/close`, { reason })
}

export function rollcallExportUrl(sessionId: number): string {
  return `/api/rollcall/${Math.max(1, sessionId)}/export.csv`
}

/**
 * 下载点名 CSV。走 axios（自动带 JWT），避免 window.open 无 Authorization 头被判「未登录」。
 */
export async function downloadRollcallCsv(sessionId: number, filename?: string): Promise<void> {
  const sid = Math.max(1, sessionId)
  const resp = await api.get(`/rollcall/${sid}/export.csv`, { responseType: 'blob' })
  const blob = resp as unknown as Blob
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename || `rollcall_${sid}.csv`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  setTimeout(() => URL.revokeObjectURL(url), 500)
}

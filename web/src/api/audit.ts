import api from './index'

export interface AuditLogItem {
  id: number
  actor: string
  action: string
  result: 'success' | 'failed'
  device_id: string
  client_ip: string
  user_agent: string
  detail: string
  created_at: string
}

export interface AuditLogQuery {
  actor?: string
  action?: string
  result?: '' | 'success' | 'failed'
  device_id?: string
  start_time?: string
  end_time?: string
  limit?: number
}

export interface AuditLogListResponse {
  ok: boolean
  logs: AuditLogItem[]
}

export async function getAuditLogs(params: AuditLogQuery) {
  return api.get<AuditLogListResponse>('/audit/logs', { params })
}


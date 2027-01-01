import api from './index'

// ===== 类型定义 =====

export interface LogFileInfo {
  category: string
  filename: string
  size: number
  modified_at: number
  category_label: string
}

export interface LogDeviceInfo {
  device_id: string
  file_count: number
  total_size: number
}

export interface LogLine {
  no: number
  text: string
}

export interface FetchLogsRequest {
  device_ids: string[]
  categories?: string[]
}

export interface DeleteLogsRequest {
  device_id: string
  filenames: string[]
}

export interface LogContentQuery {
  device_id: string
  category: string
  filename: string
  offset?: number
  limit?: number
  search?: string
}

// ===== 日志类别 =====

export const LOG_CATEGORIES: Record<string, string> = {
  connector: '连接器日志',
  announce: '公告日志',
  watchdog: '看门狗日志',
  startup: '启动日志',
  updater: '更新日志',
}

// ===== API =====

export async function fetchClientLogs(req: FetchLogsRequest) {
  return api.post<{ ok: boolean; task_id: string }>('/client-logs/fetch', req)
}

export async function listLogDevices() {
  return api.get<{ ok: boolean; devices: LogDeviceInfo[] }>('/client-logs/devices')
}

export async function listLogFiles(deviceId: string) {
  return api.get<{ ok: boolean; files: LogFileInfo[] }>('/client-logs/files', {
    params: { device_id: deviceId },
  })
}

export async function readLogContent(query: LogContentQuery) {
  return api.get<{
    ok: boolean
    total_lines: number
    matched_lines: number
    offset: number
    limit: number
    lines: LogLine[]
  }>('/client-logs/content', {
    params: {
      device_id: query.device_id,
      category: query.category,
      filename: query.filename,
      offset: query.offset ?? 0,
      limit: query.limit ?? 2000,
      search: query.search ?? '',
    },
  })
}

export async function deleteLogFiles(req: DeleteLogsRequest) {
  return api.delete<{ ok: boolean; deleted: string[] }>('/client-logs/files', {
    data: req,
  })
}

export interface DeleteDeviceLogsOptions {
  clear_client?: boolean
  keep_recent_hours?: number
}

export async function deleteDeviceLogs(deviceId: string, opts: DeleteDeviceLogsOptions = {}) {
  const params: Record<string, any> = { device_id: deviceId }
  if (opts.clear_client) {
    params.clear_client = true
    params.keep_recent_hours = opts.keep_recent_hours ?? 1
  }
  return api.delete<{ ok: boolean; client_result?: any }>('/client-logs/device', {
    params,
  })
}

// ===== 客户端日志有效期（全局）=====

export async function getRetention() {
  return api.get<{ ok: boolean; retention_days: number }>('/client-logs/retention')
}

export async function setRetention(retentionDays: number) {
  return api.post<{
    ok: boolean
    retention_days: number
    broadcast?: { delivered: number; total_online: number }
  }>('/client-logs/retention', { retention_days: retentionDays })
}

// ===== 实时 tail =====

export interface StartTailRequest {
  device_id: string
  categories?: string[]
  interval?: number
}

export async function startTail(req: StartTailRequest) {
  return api.post<{ ok: boolean; result?: any; error?: string }>('/client-logs/start-tail', req)
}

export async function stopTail(deviceId: string) {
  return api.post<{ ok: boolean }>('/client-logs/stop-tail', null, {
    params: { device_id: deviceId },
  })
}

export interface FetchLogTask {
  status: 'running' | 'completed' | 'failed'
  results: Record<string, { ok: boolean; uploaded?: number; error?: string; errors?: string[] }>
  progress: Record<string, {
    filename: string; file_index: number; file_count: number
    total_bytes: number; received_bytes: number
  }>
}

export function getFetchLogTask(taskId: string) {
  return api.get<FetchLogTask>(`/client-logs/fetch/${encodeURIComponent(taskId)}`)
}

export function exportDeviceLogs(deviceId: string) {
  return api.get<Blob>('/client-logs/export', {
    params: { device_id: deviceId }, responseType: 'blob', timeout: 300000,
  })
}

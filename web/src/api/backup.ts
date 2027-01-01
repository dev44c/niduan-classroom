import api from './index'

export interface BackupDomainInfo {
  name: string
  label: string
  heavy: boolean
  table_count: number
  areas: string[]
  depends_on?: string[]
  description?: string
  category?: 'teaching' | 'control' | 'system' | 'media' | string
}

export interface BackupEstimate {
  rows: number
  files: number
  /** 文件资产字节数(server_config 域为配置文件本体大小) */
  bytes: number
  /** 表数据备份体积外推(抽样平均 NDJSON 行宽 × 行数);老服务端无此字段 */
  db_bytes?: number
  /** true = 预估超时预算,数据只统计到一部分(至少这么多),非精确值 */
  partial?: boolean
}

export interface BackupItem {
  file: string
  bytes: number
  mode: string
  created_at: string
  note: string
  domains: string[]
  readable: boolean
  total_rows?: number
  total_files?: number
  server_version?: string
}

export interface BackupJob {
  running: boolean
  kind: '' | 'backup' | 'restore'
  phase: string
  domains: string[]
  source_file?: string
  safety_file?: string
  current: string
  tables_done?: number
  tables_total?: number
  files_done: number
  files_total?: number
  bytes_done: number
  bytes_total?: number
  progress_pct?: number
  warnings: string[]
  started_at: string
  finished_at: string
  error: string
  result_file: string
  detail: Record<string, any>
}

export interface InspectReport {
  manifest: {
    format_version: number
    created_at: string
    server_version: string
    mode: string
    note: string
    migration_versions: Record<string, number>
    domains: {
      name: string
      label?: string
      heavy?: boolean
      tables: { db: string; table: string; rows: number }[]
      files: { area: string; count: number; bytes: number }[]
    }[]
  }
  compat_errors: string[]
  warnings: string[]
  missing_dependencies?: Record<string, string[]>
  complete_restore?: boolean
  target_counts?: Record<string, { rows: number }>
}

export function getBackupDomains(): Promise<BackupDomainInfo[]> {
  return api.get('/backup/domains')
}

export function estimateBackup(domains: string[]): Promise<Record<string, BackupEstimate>> {
  // 真机全表 COUNT + 文件区扫描可合法超过全局 30s 默认超时,单独放宽
  return api.post('/backup/estimate', { domains }, { timeout: 120000 })
}

export function createBackup(domains: string[], note = ''): Promise<{ ok: boolean }> {
  return api.post('/backup/create', { domains, note })
}

export function listBackups(): Promise<BackupItem[]> {
  return api.get('/backup/list')
}

export function deleteBackup(name: string): Promise<{ ok: boolean }> {
  return api.delete(`/backup/${encodeURIComponent(name)}`)
}

export function uploadBackup(
  file: File,
  onProgress?: (pct: number) => void,
): Promise<{ ok: boolean; file: string; renamed?: boolean }> {
  const fd = new FormData()
  fd.append('file', file)
  return api.post('/backup/upload', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 0,
    onUploadProgress: onProgress
      ? (e: any) => {
          const total = Number(e?.total) || file.size || 0
          if (total > 0) {
            const pct = Math.min(99, Math.round((Number(e?.loaded || 0) / total) * 100))
            onProgress(pct)
          }
        }
      : undefined,
  })
}

export function inspectBackup(file: string): Promise<InspectReport> {
  return api.post('/backup/inspect', { file })
}

export function restoreBackup(body: {
  file: string
  domains: string[]
  confirm: string
  safety_backup: boolean
}): Promise<{ ok: boolean }> {
  return api.post('/backup/restore', body)
}

export function getBackupJob(): Promise<BackupJob> {
  return api.get('/backup/jobs/current')
}

export function cancelBackupJob(): Promise<{ ok: boolean }> {
  return api.post('/backup/jobs/cancel')
}

/** 先签发短时下载令牌再走原生流式下载，避免大体积备份包占满浏览器内存或触发 30s 超时。 */
export async function downloadBackup(name: string): Promise<void> {
  const { token } = await api.post<{ token: string; file: string }>(
    `/backup/download-token/${encodeURIComponent(name)}`,
  )
  const a = document.createElement('a')
  a.href = `/api/backup/download/${encodeURIComponent(name)}?token=${encodeURIComponent(token)}`
  a.download = name
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
}

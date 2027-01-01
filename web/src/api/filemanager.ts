import api from './index'

// ========== 目录浏览 ==========

export interface DirectoryEntry {
  name: string
  path: string
  is_dir: boolean
  size: number
  modified_at: string
  is_locked: boolean
  is_hidden: boolean
  is_readonly: boolean
  usage?: {
    total: number
    used: number
    free: number
  }
}

export interface BrowseDirectoryRequest {
  device_id: string
  path?: string
  page?: number
  page_size?: number
}

export interface BrowseDirectoryResponse {
  ok: boolean
  path: string
  parent: string | null
  user_profile?: string
  portable_path?: string
  entries: DirectoryEntry[]
  total: number
  page: number
  page_size: number
  has_more: boolean
  error?: string
}

export async function browseDirectory(req: BrowseDirectoryRequest): Promise<BrowseDirectoryResponse> {
  return api.post('/files/browse', req, { skipErrorToast: true })
}

// ========== 重命名 ==========

export interface RenameFileRequest {
  device_id: string
  old_path: string
  new_name: string
}

export async function renameFile(req: RenameFileRequest): Promise<{ ok: boolean; old_path?: string; new_path?: string; error?: string }> {
  return api.post('/files/rename', req, { skipErrorToast: true })
}

// ========== 新建文件夹 ==========

export interface MkdirRequest {
  device_id: string
  path: string
  name: string
}

export async function createFolder(req: MkdirRequest): Promise<{ ok: boolean; path?: string; error?: string }> {
  return api.post('/files/mkdir', req, { skipErrorToast: true })
}

// ========== 远程下载 ==========

export interface DownloadRemoteRequest {
  device_id: string
  path: string
}

export interface DownloadRemoteResponse {
  ok: boolean
  path?: string
  filename?: string
  size?: number
  content_base64?: string
  error?: string
}

export async function downloadRemoteFile(req: DownloadRemoteRequest): Promise<DownloadRemoteResponse> {
  return api.post('/files/download-remote', req, { skipErrorToast: true })
}

// ========== 远程大文件拉取（下载，任意大小，学生机 → 服务端暂存 → 浏览器）==========

export interface RemotePullStartResponse {
  ok: boolean
  transfer_id?: string
  queued?: boolean
  detail?: string
}

export async function startRemotePull(req: DownloadRemoteRequest): Promise<RemotePullStartResponse> {
  return api.post('/files/remote-pull/start', req, { skipErrorToast: true })
}

export interface RemotePullStatusResponse {
  ok: boolean
  transfer_id?: string
  status?: string // pending | uploading | ready | error
  progress?: number
  downloaded_bytes?: number
  total_bytes?: number
  filename?: string
  size?: number
  error?: string
  fetch_token?: string
}

export async function getRemotePullStatus(transferId: string): Promise<RemotePullStatusResponse> {
  return api.get('/files/remote-pull/admin-status', { params: { transfer_id: transferId }, skipErrorToast: true })
}

export async function fetchRemotePull(transferId: string, token: string): Promise<Blob> {
  // 使用裸 axios 直接下载（token 在 URL，端点无 JWT 依赖），以正确处理 blob 流
  const axios = (await import('axios')).default
  const response = await axios.get('/api/files/remote-pull/fetch', {
    params: { transfer_id: transferId, token },
    responseType: 'blob',
  })
  if (response.data instanceof Blob && response.data.type.includes('application/json')) {
    const text = await response.data.text()
    const json = JSON.parse(text)
    throw new Error(json.detail || json.error || '下载失败')
  }
  if (response.data instanceof Blob) return response.data
  throw new Error('下载文件为空')
}

// ========== 远程大文件推送（上传，任意大小，浏览器 → 服务端 outgoing → 学生机）==========

export interface RemotePushRequest {
  device_id: string
  file_id: string
  save_dir: string
  filename?: string
  overwrite?: boolean
}

export async function remotePushFile(
  req: RemotePushRequest,
): Promise<{ ok: boolean; file_id?: string; save_as?: string; queued?: boolean; detail?: string }> {
  return api.post('/files/remote-push', req, { skipErrorToast: true })
}

// ========== 远程上传 ==========

export interface UploadRemoteRequest {
  device_id: string
  path: string
  filename: string
  content_base64: string
  overwrite?: boolean
}

export async function uploadRemoteFile(req: UploadRemoteRequest): Promise<{ ok: boolean; path?: string; size?: number; error?: string }> {
  return api.post('/files/upload-remote', req, { skipErrorToast: true })
}

// ========== 远程保存（写回） ==========

export interface SaveRemoteRequest {
  device_id: string
  path: string
  content_base64: string
  expected_modified_at?: string
}

export interface SaveRemoteResponse {
  ok: boolean
  path?: string
  size?: number
  modified_at?: string
  error?: string
}

export async function saveRemoteFile(req: SaveRemoteRequest): Promise<SaveRemoteResponse> {
  return api.post('/files/save-remote', req, { skipErrorToast: true })
}

// ========== 文件删除 ==========

export interface DeleteFilesRequest {
  device_id: string
  paths: string[]
}

export interface DeleteFileResult {
  path: string
  ok: boolean
  error?: string
}

export interface DeleteFilesResponse {
  ok: boolean
  results: DeleteFileResult[]
  success_count: number
  fail_count: number
}

export async function deleteFiles(req: DeleteFilesRequest): Promise<DeleteFilesResponse> {
  return api.post('/files/delete', req, { skipErrorToast: true })
}

// ========== 跨设备直接复制 ==========

export interface DeviceCopySourceItem {
  path: string
  is_dir: boolean
}

export interface DeviceCopyRequest {
  source_device_id: string
  source_paths?: string[]
  source_items?: DeviceCopySourceItem[]
  target_device_ids: string[]
  group_ids?: number[]
  save_dir?: string
  overwrite?: boolean
  save_to_library?: boolean
  prefer_p2p?: boolean
  post_action?: 'none' | 'run' | 'run_admin' | 'open_dir' | 'extract'
  extract_dir?: string
  run_args?: string
}

export interface DeviceCopyTaskItem {
  copy_id: string
  source_path: string
  filename: string
  is_dir?: boolean
  transport?: 'p2p_direct' | 'server_relay'
  stage: 'pulling' | 'dispatching' | 'failed'
  error?: string
  target_device_ids: string[]
}

export interface DeviceCopyResponse {
  ok: boolean
  batch_id: string
  source_device_id: string
  target_device_ids: string[]
  tasks: DeviceCopyTaskItem[]
}

export interface DeviceCopyStatusResponse {
  ok: boolean
  copy_id: string
  batch_id: string
  source_device_id: string
  filename: string
  is_dir?: boolean
  transport?: 'p2p_direct' | 'server_relay'
  stage: 'pulling' | 'dispatching' | 'failed'
  pull_progress: number
  downloaded_bytes: number
  total_bytes: number
  file_id: string
  save_as: string
  size: number
  sha256: string
  target_device_ids: string[]
  results: Record<string, any>
  queued_count: number
  error: string
}

export async function startDeviceCopy(req: DeviceCopyRequest): Promise<DeviceCopyResponse> {
  return api.post('/files/device-copy', req, { skipErrorToast: true })
}

export async function getDeviceCopyStatus(copyId: string): Promise<DeviceCopyStatusResponse> {
  return api.get(`/files/device-copy/${encodeURIComponent(copyId)}`, { skipErrorToast: true })
}

// ========== 多设备批量同步文件操作 ==========

export interface BatchProbeRequest {
  device_ids: string[]
  group_ids?: number[]
  paths: string[]
  check_new_name?: string
}

export interface BatchProbeItem {
  path: string
  resolved_path?: string
  ok: boolean
  code: string
  exists: boolean
  is_dir: boolean
  size: number
  is_locked: boolean
  parent_locked: boolean
  new_name_exists: boolean
  error?: string
}

export interface BatchProbeDevice {
  device_id: string
  online: boolean
  status: 'ready' | 'missing' | 'locked' | 'conflict' | 'offline' | 'unsupported' | 'error'
  items: BatchProbeItem[]
  error?: string
}

export interface BatchProbeSummary {
  total: number
  online: number
  offline: number
  ready: number
  missing: number
  locked: number
  conflict: number
  error: number
}

export interface BatchProbeResponse {
  ok: boolean
  summary: BatchProbeSummary
  devices: BatchProbeDevice[]
}

export async function batchProbePaths(req: BatchProbeRequest): Promise<BatchProbeResponse> {
  return api.post('/files/batch/probe', req, { skipErrorToast: true })
}

export interface BatchOpDeviceResult {
  device_id: string
  online: boolean
  status: 'ok' | 'skipped' | 'failed' | 'offline'
  code: string
  success_count?: number
  skipped_count?: number
  fail_count?: number
  new_path?: string
  path?: string
  items?: any[]
  error?: string
}

export interface BatchOpSummary {
  total: number
  ok: number
  skipped: number
  failed: number
  offline: number
  queued?: number
}

export interface BatchOpResponse {
  ok: boolean
  summary: BatchOpSummary
  results: BatchOpDeviceResult[]
}

export interface BatchDeleteRequest {
  device_ids: string[]
  group_ids?: number[]
  paths: string[]
  skip_missing?: boolean
}

export async function batchDeleteFiles(req: BatchDeleteRequest): Promise<BatchOpResponse> {
  return api.post('/files/batch/delete', req, { skipErrorToast: true })
}

export interface BatchRenameItem {
  old_path: string
  new_name: string
}

export interface BatchRenameRequest {
  device_ids: string[]
  group_ids?: number[]
  old_path?: string
  new_name?: string
  items?: BatchRenameItem[]
  on_conflict?: 'skip' | 'overwrite'
}

export async function batchRenameFiles(req: BatchRenameRequest): Promise<BatchOpResponse> {
  return api.post('/files/batch/rename', req, { skipErrorToast: true })
}

export interface BatchMkdirRequest {
  device_ids: string[]
  group_ids?: number[]
  path: string
  name: string
  exist_ok?: boolean
  queue_offline?: boolean
}

export async function batchMkdirFolders(req: BatchMkdirRequest): Promise<BatchOpResponse> {
  return api.post('/files/batch/mkdir', req, { skipErrorToast: true })
}

export interface BatchPushRequest {
  device_ids: string[]
  group_ids?: number[]
  file_id: string
  save_dir: string
  filename?: string
  overwrite?: boolean
}

export async function batchPushFile(req: BatchPushRequest): Promise<any> {
  return api.post('/files/batch/push', req, { skipErrorToast: true })
}

// ========== 文件锁定 ==========

export interface FileLock {
  id: number
  device_id: string
  path: string
  reason: string
  level: string
  created_by: string
  created_at: string
}

export interface LockFilesRequest {
  device_ids: string[]
  group_ids?: number[]
  paths: string[]
  reason?: string
  level?: 'readonly' | 'deny_all'
}

export interface LockFilesResponse {
  ok: boolean
  created: number
  skipped: number
  sync_results: Array<{ device_id: string; ok: boolean }>
}

export interface UnlockFilesRequest {
  device_ids: string[]
  group_ids?: number[]
  paths: string[]
}

export interface UnlockFilesResponse {
  ok: boolean
  deleted: number
  sync_results: Array<{ device_id: string; ok: boolean }>
}

export interface ListLocksResponse {
  ok: boolean
  locks: FileLock[]
}

export async function lockFiles(req: LockFilesRequest): Promise<LockFilesResponse> {
  return api.post('/files/lock', req, { skipErrorToast: true })
}

export async function unlockFiles(req: UnlockFilesRequest): Promise<UnlockFilesResponse> {
  return api.post('/files/unlock', req, { skipErrorToast: true })
}

export async function listFileLocks(params?: { device_id?: string; limit?: number; offset?: number }): Promise<ListLocksResponse> {
  return api.get('/files/locks', { params, skipErrorToast: true })
}

// ========== 学生提交会话 ==========

export interface SubmissionSession {
  id: number
  session_id: string
  title: string
  allowed_extensions_json: string
  max_files: number
  max_file_bytes?: number
  target_device_ids_json: string
  target_group_ids_json: string
  status: 'active' | 'closed'
  created_by: string
  created_at: string
  expires_at: string
  closed_at: string
}

export interface StartSubmissionSessionRequest {
  title?: string
  allowed_extensions?: string[]
  max_files?: number
  device_ids: string[]
  group_ids?: number[]
  expires_minutes?: number
  /** 单文件上限（字节），0 = 继承全局默认 */
  max_file_bytes?: number
}

export interface StartSubmissionSessionResponse {
  ok: boolean
  session: SubmissionSession
  /** 在线送达设备数 */
  delivered?: number
  /** 离线未送达设备数 */
  failed?: number
}

export interface ListSubmissionSessionsResponse {
  ok: boolean
  sessions: SubmissionSession[]
}

export async function startSubmissionSession(req: StartSubmissionSessionRequest): Promise<StartSubmissionSessionResponse> {
  return api.post('/files/submission/start', req, { skipErrorToast: true })
}

export async function closeSubmissionSession(sessionId: string): Promise<{ ok: boolean }> {
  return api.post('/files/submission/close', null, { params: { session_id: sessionId }, skipErrorToast: true })
}

export async function listSubmissionSessions(params?: { active_only?: boolean; limit?: number; offset?: number }): Promise<ListSubmissionSessionsResponse> {
  return api.get('/files/submission/sessions', { params, skipErrorToast: true })
}

// ========== 提交记录 ==========

export interface FileSubmission {
  id: number
  session_id: string
  device_id: string
  device_name: string
  student_id?: string
  student_name?: string
  files_json: string
  status: 'pending' | 'approved' | 'rejected' | 'uploaded' | 'expired'
  approved_by: string
  approved_at: string
  rejected_reason: string
  upload_token: string
  uploaded_at: string
  server_path: string
  server_paths_json?: string
  deleted_at?: string
  created_at: string
}

export interface ListPendingSubmissionsResponse {
  ok: boolean
  submissions: FileSubmission[]
}

export interface ListSubmissionsBySessionResponse {
  ok: boolean
  submissions: FileSubmission[]
}

export async function listPendingSubmissions(params?: { session_id?: string; limit?: number }): Promise<ListPendingSubmissionsResponse> {
  return api.get('/files/submission/pending', { params, skipErrorToast: true })
}

export async function listAllSubmissions(params?: { status?: string; limit?: number; offset?: number }): Promise<ListPendingSubmissionsResponse> {
  return api.get('/files/submission/all', { params, skipErrorToast: true })
}

export async function listSubmissionsBySession(sessionId: string, limit?: number): Promise<ListSubmissionsBySessionResponse> {
  return api.get('/files/submission/by-session', { params: { session_id: sessionId, limit }, skipErrorToast: true })
}

export async function approveSubmission(submissionId: number): Promise<{ ok: boolean; upload_token?: string }> {
  return api.post('/files/submission/approve', { submission_id: submissionId }, { skipErrorToast: true })
}

export async function rejectSubmission(submissionId: number, reason?: string): Promise<{ ok: boolean }> {
  return api.post('/files/submission/reject', { submission_id: submissionId, reason: reason || '' }, { skipErrorToast: true })
}

export async function deleteSubmissions(submissionIds: number[]): Promise<{ ok: boolean; deleted: number; files_removed: number }> {
  return api.post('/files/submission/delete', { submission_ids: submissionIds }, { skipErrorToast: true })
}

export async function searchSubmissions(params: {
  keyword?: string
  status?: string
  session_id?: string
  limit?: number
  offset?: number
}): Promise<ListPendingSubmissionsResponse> {
  return api.get('/files/submission/search', { params, skipErrorToast: true })
}

// ========== 辅助函数 ==========

export function formatFileSize(bytes: number): string {
  if (bytes === 0) return '-'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let size = bytes
  while (size >= 1024 && i < units.length - 1) {
    size /= 1024
    i++
  }
  return `${size.toFixed(i > 0 ? 1 : 0)} ${units[i]}`
}

export function parseFilesJson(json: string): Array<{ path: string; name: string; size: number }> {
  try {
    return JSON.parse(json || '[]')
  } catch {
    return []
  }
}

export function parseDeviceIdsJson(json: string): string[] {
  try {
    return JSON.parse(json || '[]')
  } catch {
    return []
  }
}

export function parseExtensionsJson(json: string): string[] {
  try {
    return JSON.parse(json || '[]')
  } catch {
    return []
  }
}

// ========== 下载已上传的提交文件 ==========

export async function getSubmissionDownloadToken(submissionId: number): Promise<{ ok: boolean; token?: string }> {
  return api.post(`/files/submission/download-token?submission_id=${submissionId}`, null, { skipErrorToast: true })
}

export async function downloadSubmissionFiles(submissionId: number): Promise<Blob> {
  // 先获取下载 token
  const tokenResp = await getSubmissionDownloadToken(submissionId)
  if (!tokenResp.ok || !tokenResp.token) {
    throw new Error('获取下载凭证失败')
  }
  // 使用 axios 直接下载，绕过 api 拦截器以正确处理 blob
  const axios = (await import('axios')).default
  const response = await axios.get(`/api/files/submission/download-by-token?submission_id=${submissionId}&token=${tokenResp.token}`, {
    responseType: 'blob',
  })
  // 检查响应是否为有效的 blob
  if (response.data instanceof Blob && response.data.size > 0) {
    return response.data
  }
  // 如果返回的是错误 JSON，尝试解析
  if (response.data instanceof Blob && response.data.type.includes('application/json')) {
    const text = await response.data.text()
    const json = JSON.parse(text)
    throw new Error(json.detail || json.error || '下载失败')
  }
  throw new Error('下载文件为空')
}

// ========== 文件拦截规则（文件管控） ==========

export type InterceptLayer = 'global' | 'group' | 'device'

export interface InterceptRule {
  id: number
  rule_type: 'ext' | 'keyword'
  pattern: string
  layer: InterceptLayer
  target_id: string
  enabled: number
  note: string
  created_by: string
  created_at: string
}

export interface InterceptException {
  id: number
  dir_path: string
  layer: InterceptLayer
  target_id: string
  enabled: number
  note: string
  created_by: string
  created_at: string
}

export async function listInterceptRules(params?: { layer?: string; target_id?: string }):
    Promise<{ ok: boolean; rules: InterceptRule[] }> {
  return api.get('/files/intercept/rules', { params, skipErrorToast: true })
}

export async function createInterceptRule(body: {
  rule_type: string; pattern: string; layer: InterceptLayer; target_id?: string; note?: string; force?: boolean
}): Promise<{ ok: boolean; rule?: InterceptRule }> {
  return api.post('/files/intercept/rules', body, { skipErrorToast: true })
}

export async function updateInterceptRule(id: number, body: {
  pattern?: string; enabled?: boolean; note?: string; force?: boolean
}): Promise<{ ok: boolean }> {
  return api.put(`/files/intercept/rules/${id}`, body, { skipErrorToast: true })
}

export async function deleteInterceptRule(id: number): Promise<{ ok: boolean }> {
  return api.delete(`/files/intercept/rules/${id}`, { skipErrorToast: true })
}

export async function listInterceptExceptions(params?: { layer?: string; target_id?: string }):
    Promise<{ ok: boolean; exceptions: InterceptException[] }> {
  return api.get('/files/intercept/exceptions', { params, skipErrorToast: true })
}

export async function createInterceptException(body: {
  dir_path: string; layer: InterceptLayer; target_id?: string; note?: string; force?: boolean
}): Promise<{ ok: boolean; exception?: InterceptException }> {
  return api.post('/files/intercept/exceptions', body, { skipErrorToast: true })
}

export async function updateInterceptException(id: number, body: {
  dir_path?: string; enabled?: boolean; note?: string; force?: boolean
}): Promise<{ ok: boolean }> {
  return api.put(`/files/intercept/exceptions/${id}`, body, { skipErrorToast: true })
}

export async function deleteInterceptException(id: number): Promise<{ ok: boolean }> {
  return api.delete(`/files/intercept/exceptions/${id}`, { skipErrorToast: true })
}

// ========== 文件管控三层开关 / 生效预览 / 通知同步 ==========

export interface FileControlEnableOverrideRow {
  layer: 'group' | 'device'
  target_id: string
  enabled: boolean
  updated_at: string
  updated_by: string
}

export interface FileControlEnableOverridesResponse {
  ok: boolean
  global: boolean
  overrides: FileControlEnableOverrideRow[]
  effective_by_device: Record<string, { enabled: boolean; source: 'global' | 'group' | 'device' }>
}

export interface FileControlEffectivePreview {
  device_id: string
  group_id: number | null
  is_bigscreen: boolean
  enabled: boolean
  enable_source: 'global' | 'group' | 'device' | 'bigscreen'
  version: string
  rules: Array<{ id: number; rule_type: 'ext' | 'keyword'; pattern: string; layer: InterceptLayer; target_id: string; note: string }>
  exceptions: Array<{ id: number; dir_path: string; layer: InterceptLayer; target_id: string; note: string }>
  locks: Array<{ id?: number; device_id?: string; path: string; level?: string; reason?: string; created_at?: string }>
}

export async function getFileControlEnableOverrides(): Promise<FileControlEnableOverridesResponse> {
  return api.get('/files/control/enable-overrides', { skipErrorToast: true })
}

export async function setFileControlEnableOverride(payload: {
  layer: InterceptLayer
  target_id?: string
  enabled: boolean | null
}): Promise<{ ok: boolean; scheduled?: boolean; online_count?: number }> {
  return api.post('/files/control/enable-overrides', payload, { skipErrorToast: true })
}

export async function resetFileControlEnableOverrides(payload: {
  scope?: 'all' | 'groups' | 'devices'
  targets?: Array<{ layer: 'group' | 'device'; target_id: string }>
} = {}): Promise<{ ok: boolean; cleared: number }> {
  return api.post('/files/control/enable-overrides/reset', payload, { skipErrorToast: true })
}

export async function getFileControlEffective(deviceId: string): Promise<{ ok: boolean; config: FileControlEffectivePreview }> {
  return api.get('/files/control/effective', { params: { device_id: deviceId }, skipErrorToast: true })
}

export async function syncFileControlNow(payload: {
  device_ids?: string[]
  group_ids?: number[]
} = {}): Promise<{ ok: boolean; notified: number; online_count: number }> {
  return api.post('/files/control/sync', payload, { skipErrorToast: true })
}

import api from './index'

export interface OutgoingFileMeta {
  file_id: string
  filename: string
  original_filename?: string
  size: number
  sha256: string
  content_type?: string
  uploaded_at?: string
}

export interface UploadOutgoingFileResponse {
  ok: boolean
  file: OutgoingFileMeta
}

export interface FileTransferResultItem {
  ok: boolean
  error?: string
  [k: string]: unknown
}

export type PostDeliveryAction = 'none' | 'run' | 'run_admin' | 'open_dir' | 'extract'

export interface DispatchOutgoingFileRequest {
  device_ids: string[]
  group_ids?: number[]
  file_id: string
  save_as?: string
  save_dir?: string
  overwrite?: boolean
  post_action?: PostDeliveryAction
  extract_dir?: string  // 解压目标目录（仅 post_action=extract 时使用）
  run_args?: string  // 运行参数（仅 post_action=run / run_admin 时使用，批量静默安装）
}

export interface DispatchOutgoingFileResponse {
  ok: boolean
  file: Pick<OutgoingFileMeta, 'file_id' | 'filename' | 'size' | 'sha256'>
  save_as: string
  target_device_ids: string[]
  results: Record<string, FileTransferResultItem>
}

export interface CollectHomeworkRequest {
  device_ids: string[]
  group_ids?: number[]
  collection: string
  scope?: CollectScope
  source_dir?: string        // 回收的源目录（预设标识或绝对路径），留空使用默认 homework_dir
  source_paths?: string[]    // 指定回收的文件/目录路径列表（远程浏览选定），优先于 source_dir+scope
}

export interface CollectHomeworkResponse {
  ok: boolean
  collection: string
  submissions_dir: string
  target_device_ids: string[]
  results: Record<string, FileTransferResultItem>
}

export interface UploadProgressEvent {
  loaded: number
  total: number
}

export async function uploadOutgoingFile(
  file: File,
  onProgress?: (e: UploadProgressEvent) => void,
): Promise<UploadOutgoingFileResponse> {
  const form = new FormData()
  form.append('file', file)
  return api.post('/files/upload', form, {
    skipErrorToast: true,
    headers: { 'Content-Type': 'multipart/form-data' },
    // 大文件上传可能远超默认 30s; 进度由 onUploadProgress 反馈,这里禁用整体超时
    timeout: 0,
    onUploadProgress: onProgress
      ? (e: any) => {
          const total = Number(e.total) || file.size || 0
          const loaded = Number(e.loaded) || 0
          onProgress({ loaded, total })
        }
      : undefined,
  })
}

export async function dispatchOutgoingFile(req: DispatchOutgoingFileRequest): Promise<DispatchOutgoingFileResponse> {
  return api.post('/files/dispatch', req, { skipErrorToast: true })
}

export interface UploadLimitsResponse {
  ok: boolean
  /** 当前请求生效的下发单文件上限（字节），0 = 不限制 */
  outgoing_max_bytes: number
}

/** 生效上限由服务端判定（本机/局域网放开；远程按系统设置 max_outgoing_file_bytes）。 */
export async function getUploadLimits(): Promise<UploadLimitsResponse> {
  return api.get('/files/upload-limits', { skipErrorToast: true })
}

// ===== 上传前去重预检 =====

export interface FilePrecheckResponse {
  ok: boolean
  exists: boolean
  file?: Pick<OutgoingFileMeta, 'file_id' | 'filename' | 'size' | 'sha256'>
}

export async function precheckFile(params: {
  sha256: string
  size?: number
  quick_key?: string
  filename?: string
}): Promise<FilePrecheckResponse> {
  return api.post('/files/precheck', params, { skipErrorToast: true })
}

// ===== 文件库（已上传/登记过的可复用下发文件）=====

export interface LibraryFileItem {
  file_id: string
  filename: string
  size: number
  sha256: string
  is_external: boolean
  use_count: number
  last_used_at: string
  created_at: string
  created_by: string
}

export type LibrarySortBy =
  | 'created_at'
  | 'filename'
  | 'size'
  | 'use_count'
  | 'last_used_at'
  | 'created_by'

export type LibrarySortOrder = 'asc' | 'desc'

export interface LibraryListResponse {
  ok: boolean
  items: LibraryFileItem[]
  total: number
}

export async function listLibrary(params?: {
  query?: string
  limit?: number
  offset?: number
  sort_by?: LibrarySortBy
  sort_order?: LibrarySortOrder
}): Promise<LibraryListResponse> {
  return api.get('/files/library', {
    skipErrorToast: true,
    params: {
      query: params?.query || '',
      limit: params?.limit,
      offset: params?.offset,
      sort_by: params?.sort_by || 'created_at',
      sort_order: params?.sort_order || 'desc',
    },
  })
}

export interface LibraryDeleteResponse {
  ok: boolean
  deleted: string[]
  skipped: { file_id: string; reason: string }[]
}

export async function deleteLibraryFiles(fileIds: string[]): Promise<LibraryDeleteResponse> {
  return api.post('/files/library/delete', { file_ids: fileIds }, { skipErrorToast: true })
}

export interface DirectUrlDispatchRequest {
  device_ids: string[]
  group_ids?: number[]
  url: string
  filename?: string
  save_dir?: string
  overwrite?: boolean
  post_action?: PostDeliveryAction
  extract_dir?: string
  run_args?: string  // 运行参数（仅 post_action=run / run_admin 时使用，批量静默安装）
}

export interface DirectUrlDispatchResponse {
  ok: boolean
  file: { file_id: string; filename: string; size: number; sha256: string; url: string }
  save_as: string
  target_device_ids: string[]
  results: Record<string, FileTransferResultItem>
  queued_count?: number
}

export async function dispatchDirectUrl(req: DirectUrlDispatchRequest): Promise<DirectUrlDispatchResponse> {
  return api.post('/files/dispatch-url', req, { skipErrorToast: true })
}

// ===== 本机文件下发 (仅 localhost 访问时可用) =====

export interface LocalDirEntry {
  name: string
  path: string
  is_dir: boolean
  size: number
  modified_at: string
  usage?: { total: number; used: number; free: number }
}

export interface LocalBrowseResponse {
  ok: boolean
  path: string
  parent: string | null
  entries: LocalDirEntry[]
  total: number
  page: number
  page_size: number
  has_more: boolean
}

export async function localBrowse(path: string): Promise<LocalBrowseResponse> {
  return api.post('/files/local-browse', { path }, { skipErrorToast: true })
}

export async function localRegister(path: string): Promise<UploadOutgoingFileResponse> {
  // 大文件 sha256 计算耗时,放开整体超时(改用接口本身的进度反馈)
  return api.post('/files/local-register', { path }, { skipErrorToast: true, timeout: 0 })
}

export async function collectHomework(req: CollectHomeworkRequest): Promise<CollectHomeworkResponse> {
  return api.post('/files/collect', req, { skipErrorToast: true })
}

export type CollectScopeMode = 'all' | 'single_file' | 'extensions' | 'glob'

export interface CollectScopeBase {
  mode: CollectScopeMode
  max_files?: number
}

export interface CollectScopeAll extends CollectScopeBase {
  mode: 'all'
}

export interface CollectScopeSingleFile extends CollectScopeBase {
  mode: 'single_file'
  path: string
}

export interface CollectScopeExtensions extends CollectScopeBase {
  mode: 'extensions'
  extensions: string[]
}

export interface CollectScopeGlob extends CollectScopeBase {
  mode: 'glob'
  include_globs?: string[]
  exclude_globs?: string[]
}

export type CollectScope = CollectScopeAll | CollectScopeSingleFile | CollectScopeExtensions | CollectScopeGlob

export interface SubmissionCollectionItem {
  name: string
  device_count: number
  file_count: number
  total_bytes: number
  last_uploaded_at: string
}

export interface SubmissionsCollectionsResponse {
  ok: boolean
  collections: SubmissionCollectionItem[]
}

export interface SubmissionItem {
  collection: string
  device_id: string
  filename: string
  size: number
  sha256: string
  uploaded_at: string
  saved_path: string
}

export interface SubmissionsListResponse {
  ok: boolean
  submissions: SubmissionItem[]
}

export async function listSubmissionCollections(params?: { query?: string; limit?: number }): Promise<SubmissionsCollectionsResponse> {
  return api.get('/files/submissions/collections', {
    skipErrorToast: true,
    params: { query: params?.query || '', limit: params?.limit }
  })
}

export async function listSubmissions(params: {
  collection: string
  query?: string
  device_id?: string
  limit?: number
}): Promise<SubmissionsListResponse> {
  return api.get('/files/submissions/list', {
    skipErrorToast: true,
    params: {
      collection: params.collection,
      query: params.query || '',
      device_id: params.device_id || '',
      limit: params.limit
    }
  })
}

export async function downloadSubmission(params: {
  collection: string
  device_id: string
  filename: string
}): Promise<Blob> {
  const resp = await api.get('/files/submissions/download', {
    params,
    responseType: 'blob',
    skipErrorToast: true
  })
  return resp as unknown as Blob
}

export interface BundleSubmissionsItem {
  device_id: string
  filename: string
}

export interface BundleSubmissionsRequest {
  collection: string
  items: BundleSubmissionsItem[]
  bundle_name?: string
}

export async function bundleSubmissions(req: BundleSubmissionsRequest): Promise<Blob> {
  const resp = await api.post('/files/submissions/bundle', req, {
    responseType: 'blob',
    skipErrorToast: true
  })
  return resp as unknown as Blob
}

// ===== 回收记录删除 =====

export interface DeleteSubmissionsRequest {
  collection: string
  items: BundleSubmissionsItem[]
}

export interface DeleteSubmissionsResponse {
  ok: boolean
  deleted: number
  failed: number
}

export async function deleteSubmissions(req: DeleteSubmissionsRequest): Promise<DeleteSubmissionsResponse> {
  return api.post('/files/submissions/delete', req, { skipErrorToast: true })
}

export async function deleteCollection(collection: string): Promise<{ ok: boolean; collection: string }> {
  return api.post('/files/submissions/delete-collection', { collection }, { skipErrorToast: true })
}

// ===== 下发历史记录 =====

export interface DispatchHistoryItem {
  id: number
  file_id: string
  filename: string
  size_bytes: number
  sha256: string
  save_as: string
  target_count: number
  success_count: number
  fail_count: number
  created_by: string
  created_at: string
}

export interface DispatchHistoryResponse {
  ok: boolean
  history: DispatchHistoryItem[]
}

export async function listDispatchHistory(params?: {
  query?: string
  limit?: number
  offset?: number
}): Promise<DispatchHistoryResponse> {
  return api.get('/files/dispatch/history', {
    skipErrorToast: true,
    params: {
      query: params?.query || '',
      limit: params?.limit,
      offset: params?.offset
    }
  })
}

// ===== 下发设备状态查询 =====

export interface DispatchDeviceStatus {
  device_id: string
  status: string        // downloading | paused | completed | failed | queued
  error_message: string
  updated_at: string
}

export interface DispatchDeviceStatusResponse {
  ok: boolean
  file_id: string
  devices: DispatchDeviceStatus[]
}

export async function getDispatchDeviceStatuses(fileId: string): Promise<DispatchDeviceStatusResponse> {
  return api.get(`/files/dispatch/status/${encodeURIComponent(fileId)}`, { skipErrorToast: true })
}

// ===== 进行中的下发任务（用于抽屉刷新后重建任务列表）=====

export interface ActiveDispatchItem {
  dispatch_id: number
  file_id: string
  filename: string
  size_bytes: number
  sha256: string
  save_as: string
  target_count: number
  created_at: string
  created_by: string
  devices: DispatchDeviceStatus[]
}

export interface ActiveDispatchesResponse {
  ok: boolean
  dispatches: ActiveDispatchItem[]
}

export async function listActiveDispatches(): Promise<ActiveDispatchesResponse> {
  return api.get('/files/dispatch/active', { skipErrorToast: true })
}

// ===== 取消下发任务 =====

export interface CancelDispatchResponse {
  ok: boolean
  file_id: string
  cancelled_device_ids: string[]
  sent_count: number
  queue_removed_count: number
  db_updated_count: number
}

export async function cancelDispatch(fileId: string): Promise<CancelDispatchResponse> {
  return api.post(`/files/dispatch/${encodeURIComponent(fileId)}/cancel`, {}, { skipErrorToast: true })
}

export async function cancelDispatchForDevice(fileId: string, deviceId: string): Promise<CancelDispatchResponse> {
  return api.post(
    `/files/dispatch/${encodeURIComponent(fileId)}/cancel/${encodeURIComponent(deviceId)}`,
    {},
    { skipErrorToast: true }
  )
}

// ===== 暂停/恢复下发任务 =====

export interface PauseDispatchResponse {
  ok: boolean
  file_id: string
  paused: boolean
  changed_device_ids: string[]
  queued_device_ids: string[]
  sent_count: number
  db_updated_count: number
}

export async function pauseDispatch(fileId: string): Promise<PauseDispatchResponse> {
  return api.post(`/files/dispatch/${encodeURIComponent(fileId)}/pause`, {}, { skipErrorToast: true })
}

export async function resumeDispatch(fileId: string): Promise<PauseDispatchResponse> {
  return api.post(`/files/dispatch/${encodeURIComponent(fileId)}/resume`, {}, { skipErrorToast: true })
}

export async function pauseDispatchForDevice(fileId: string, deviceId: string): Promise<PauseDispatchResponse> {
  return api.post(
    `/files/dispatch/${encodeURIComponent(fileId)}/pause/${encodeURIComponent(deviceId)}`,
    {},
    { skipErrorToast: true }
  )
}

export async function resumeDispatchForDevice(fileId: string, deviceId: string): Promise<PauseDispatchResponse> {
  return api.post(
    `/files/dispatch/${encodeURIComponent(fileId)}/resume/${encodeURIComponent(deviceId)}`,
    {},
    { skipErrorToast: true }
  )
}

// ===== 从任务列表移除（服务端结算残留的未结算设备行，否则刷新后任务会被 /dispatch/active 重建回来）=====

export interface DismissDispatchResponse {
  ok: boolean
  file_id: string
  stale_device_ids: string[]
  queue_removed_count: number
  db_updated_count: number
}

export async function dismissDispatch(fileId: string): Promise<DismissDispatchResponse> {
  return api.post(`/files/dispatch/${encodeURIComponent(fileId)}/dismiss`, {}, { skipErrorToast: true })
}

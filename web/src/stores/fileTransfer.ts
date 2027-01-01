import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import * as filesApi from '@/api/files'
import { hashFile } from '@/utils/fileHash'
import { createKeyedLatestRequest, createLatestRequest } from '@/utils/latestRequest'
import {
  startRemotePull,
  getRemotePullStatus,
  fetchRemotePull,
  startDeviceCopy,
  getDeviceCopyStatus,
  type DeviceCopyRequest,
  type DeviceCopyResponse,
} from '@/api/filemanager'
import { useAdminWebSocketStore } from './adminWebSocket'
import type {
  CollectScope,
  CollectScopeMode,
  PostDeliveryAction,
  SubmissionCollectionItem,
  SubmissionItem,
  FileTransferResultItem,
  ActiveDispatchItem
} from '@/api/files'

export interface DispatchTask {
  id: string
  file_id: string
  /** 同一次多文件下发共享的批次 ID，供右侧任务进度抽屉聚合分组展示 */
  batch_id?: string
  filename: string
  size: number
  sha256: string
  save_as: string
  target_device_ids: string[]
  results: Record<string, FileTransferResultItem>
  status: 'uploading' | 'dispatching' | 'done' | 'failed'
  error?: string
  created_at: string
}

export interface CollectTask {
  id: string
  collection: string
  scope: CollectScope
  target_device_ids: string[]
  results: Record<string, FileTransferResultItem>
  status: 'collecting' | 'done' | 'failed'
  error?: string
  submissions_dir?: string
  created_at: string
}

// 上传进度类型
export interface UploadProgress {
  device_id: string
  collection: string
  progress: number
  status: 'preparing' | 'uploading' | 'completing' | 'done' | 'failed'
  error?: string
  filename?: string
  uploaded_bytes?: number
  total_bytes?: number
  updated_at: number
}

// 下发后操作执行结果
export interface PostActionResult {
  device_id: string
  file_id: string
  post_action: string
  ok: boolean
  error?: string
  detail?: string
  updated_at: number
}

// 异步下载进度（客户端后台下载过程中上报）
export interface DownloadProgress {
  device_id: string
  file_id: string
  progress: number           // 0-100
  downloaded_bytes: number
  total_bytes: number
  phase: 'downloading' | 'verifying' | 'copying' | 'paused' | 'completed'
  phase_progress: number
  detail: string
  updated_at: number
}

// 异步下载结果（客户端后台下载完成后上报）
export interface DownloadResult {
  device_id: string
  file_id: string
  ok: boolean
  error?: string
  detail?: string
  saved_as?: string
  saved_path?: string
  size?: number
  sha256?: string
  updated_at: number
}

// 远程大文件拉取任务（学生机 → 服务端暂存 → 浏览器下载）
export interface RemotePullTask {
  transfer_id: string
  device_id: string
  filename: string
  status: 'pending' | 'uploading' | 'ready' | 'fetching' | 'done' | 'error'
  progress: number // 0-100
  downloaded_bytes: number
  total_bytes: number
  error: string
  fetched: boolean
  created_at: number
}

// 跨设备直接复制任务（阶段 1：从源机拉取或 P2P 准备；阶段 2 自动转为标准 DispatchTask）
export interface DeviceCopyTask {
  copy_id: string
  batch_id: string
  source_device_id: string
  filename: string
  is_dir?: boolean
  transport?: 'p2p_direct' | 'server_relay'
  target_device_ids: string[]
  stage: 'pulling' | 'failed'
  progress: number
  downloaded_bytes: number
  total_bytes: number
  error: string
  created_at: number
}

const RECENT_COLLECTIONS_KEY = 'file_transfer_recent_collections'
const MAX_RECENT_COLLECTIONS = 10

// 组合键: 同一设备同时收到多个 file_id 的下发时,必须按 (file_id, device_id) 区分进度/结果,
// 否则不同文件的事件会互相覆盖,造成进度条在多个值之间跳变。
function dlKey(fileId: string, deviceId: string): string {
  return `${fileId}::${deviceId}`
}

export const useFileTransferStore = defineStore('fileTransfer', () => {
  const adminWs = useAdminWebSocketStore()
  // 下发状态
  const dispatchLoading = ref(false)
  // upload: 浏览器选文件上传; url: 直链; local: 服务端本机文件 (零拷贝, 仅 localhost 访问可见)
  const dispatchMode = ref<'upload' | 'url' | 'local'>('upload')
  const dispatchFiles = ref<File[]>([])   // 待下发的本地文件（支持多选）
  // local 模式: 教师从服务端本机文件系统挑选的文件 (path 是绝对路径,无 File 对象)
  interface LocalFilePick { name: string; path: string; size: number }
  const dispatchLocalFiles = ref<LocalFilePick[]>([])
  const dispatchDirectUrl = ref('')        // 直链 URL
  const dispatchSaveAs = ref('')
  const dispatchSaveDir = ref('')
  const dispatchCustomSaveDir = ref('')   // 文件管理器选择的自定义保存路径
  const dispatchOverwrite = ref(false)
  const dispatchPostAction = ref<PostDeliveryAction>('none')
  const dispatchExtractDir = ref('')      // 解压目标路径
  const dispatchCustomExtractDir = ref('') // 文件管理器选择的解压路径
  const dispatchRunArgs = ref('')         // 运行参数（run / run_admin，批量静默安装）
  const dispatchProgress = ref(0)
  // 当前正在上传的文件的实时进度 (字节级, 含瞬时速率)。多文件下发时按当前文件刷新, 全部完成后置 null
  interface UploadStats {
    filename: string
    fileIndex: number   // 0-based
    fileTotal: number   // 总文件数
    loaded: number      // 当前文件已上传字节
    total: number       // 当前文件总字节
    speedBps: number    // 平滑后的瞬时速率 (字节/秒)
    phase?: 'hashing' | 'uploading'  // hashing=本地秒检校验中; uploading=上传中(默认)
  }
  const uploadStats = ref<UploadStats | null>(null)
  // 当前"关注中"的下发任务（上一次发起 or 用户在抽屉里选中的一条），供旧代码路径读取
  const currentDispatchTask = ref<DispatchTask | null>(null)
  // 所有进行中 / 刚完成但未被用户关闭的下发任务（按 file_id 索引，支持同时多个任务）
  const dispatchTasks = ref<Map<string, DispatchTask>>(new Map())
  const progressDrawerVisible = ref(false)
  // 防止 hydrate 被并发/重复触发
  let hydratedOnce = false
  const hydrateGuard = createLatestRequest()
  const dispatchStatusGuard = createKeyedLatestRequest<string>()
  const remotePullPollGuard = createKeyedLatestRequest<string>()
  const deviceCopyPollGuard = createKeyedLatestRequest<string>()
  const collectionsGuard = createLatestRequest()
  const submissionsGuard = createLatestRequest()
  const libraryGuard = createLatestRequest()

  // 下发后操作执行结果（按 device_id 索引）
  const postActionResults = ref<Map<string, PostActionResult>>(new Map())

  // 异步下载进度（按 device_id 索引）
  const downloadProgressMap = ref<Map<string, DownloadProgress>>(new Map())

  // 异步下载结果（按 device_id 索引）
  const downloadResults = ref<Map<string, DownloadResult>>(new Map())

  // 远程大文件拉取任务（按 transfer_id 索引）
  const remotePullTasks = ref<Map<string, RemotePullTask>>(new Map())
  let remotePullPollTimer: number | null = null
  const remotePullTaskList = computed<RemotePullTask[]>(() => Array.from(remotePullTasks.value.values()))

  // 跨设备直接复制阶段 1 任务（按 copy_id 索引；进入阶段 2 下发后自动转入 dispatchTasks）
  const deviceCopyTasks = ref<Map<string, DeviceCopyTask>>(new Map())
  let deviceCopyPollTimer: ReturnType<typeof setInterval> | null = null
  const deviceCopyTaskList = computed<DeviceCopyTask[]>(() => Array.from(deviceCopyTasks.value.values()))

  // 回收状态
  const collectLoading = ref(false)
  const collectCollection = ref('')
  const collectSourceDir = ref('')
  const collectSourcePaths = ref<string[]>([])
  const collectScopeMode = ref<CollectScopeMode>('all')
  const collectScopePath = ref('')
  const collectScopeExtensions = ref('')
  const collectScopeIncludeGlobs = ref('')
  const collectScopeExcludeGlobs = ref('')
  const collectScopeMaxFiles = ref<number | null>(null)
  const currentCollectTask = ref<CollectTask | null>(null)

  // 回收记录
  const collections = ref<SubmissionCollectionItem[]>([])
  const collectionsLoading = ref(false)
  const selectedCollection = ref('')
  const submissions = ref<SubmissionItem[]>([])
  const submissionsLoading = ref(false)
  const selectedSubmissions = ref<SubmissionItem[]>([])
  const bundleLoading = ref(false)

  // 批次名历史
  const recentCollectionNames = ref<string[]>([])

  // 上传进度状态（按 device_id 索引）
  const uploadProgressMap = ref<Map<string, UploadProgress>>(new Map())

  // 文件进度事件复用全局 admin WebSocket，避免每个页面重复握手。
  let unsubscribeAdminWs: (() => void) | null = null
  let statusPollTimer: number | null = null
  const wsConnected = computed(() => adminWs.connected)

  // 计算属性 - 单个任务的汇总（按 file_id 索引）
  interface DispatchTaskSummary {
    total: number
    okCount: number
    failCount: number
    downloadingCount: number
    queuedCount: number
    pausedCount: number
    cancelledCount: number
  }
  const emptySummary: DispatchTaskSummary = {
    total: 0, okCount: 0, failCount: 0, downloadingCount: 0, queuedCount: 0, pausedCount: 0, cancelledCount: 0
  }

  function computeDispatchSummary(task: DispatchTask | null): DispatchTaskSummary {
    if (!task) return { ...emptySummary }
    const targets = task.target_device_ids
    const dlMap = downloadResults.value
    let okCount = 0
    let failCount = 0
    let downloadingCount = 0
    let queuedCount = 0
    let pausedCount = 0
    let cancelledCount = 0
    for (const id of targets) {
      const r = task.results[id]
      const dl = dlMap.get(dlKey(task.file_id, id))
      if (r?.status === 'cancelled') {
        cancelledCount++
      } else if (r?.status === 'paused') {
        pausedCount++
      } else if (dl) {
        if (dl.ok) okCount++
        else if (String(dl.error || '').toLowerCase() === 'cancelled') cancelledCount++
        else failCount++
      } else if (r?.ok && r?.status === 'accepted') {
        downloadingCount++
      } else if (r?.queued) {
        queuedCount++
      } else if (r?.ok) {
        okCount++
      } else {
        failCount++
      }
    }
    return { total: targets.length, okCount, failCount, downloadingCount, queuedCount, pausedCount, cancelledCount }
  }

  const dispatchSummary = computed(() => computeDispatchSummary(currentDispatchTask.value))

  const allDispatchSummaries = computed(() => {
    const out: Array<{ file_id: string; filename: string; summary: DispatchTaskSummary }> = []
    for (const task of dispatchTasks.value.values()) {
      out.push({ file_id: task.file_id, filename: task.filename, summary: computeDispatchSummary(task) })
    }
    return out
  })

  // 所有任务的累加进度 - 用于 TabBar 等聚合展示
  const aggregatedDispatchSummary = computed<DispatchTaskSummary>(() => {
    const acc: DispatchTaskSummary = { ...emptySummary }
    for (const task of dispatchTasks.value.values()) {
      const s = computeDispatchSummary(task)
      acc.total += s.total
      acc.okCount += s.okCount
      acc.failCount += s.failCount
      acc.downloadingCount += s.downloadingCount
      acc.queuedCount += s.queuedCount
      acc.pausedCount += s.pausedCount
      acc.cancelledCount += s.cancelledCount
    }
    return acc
  })

  function taskIsActive(task: DispatchTask): boolean {
    const s = computeDispatchSummary(task)
    return s.downloadingCount > 0 || s.queuedCount > 0 || s.pausedCount > 0
  }

  const dispatchTaskList = computed<DispatchTask[]>(() => Array.from(dispatchTasks.value.values()))

  const collectSummary = computed(() => {
    const task = currentCollectTask.value
    if (!task) return { total: 0, okCount: 0, failCount: 0, uploadingCount: 0 }
    const targets = task.target_device_ids
    let okCount = 0
    let failCount = 0
    let uploadingCount = 0
    for (const id of targets) {
      const r = task.results[id]
      if (r?.status === 'completed') {
        okCount++
      } else if (r?.status === 'failed') {
        failCount++
      } else if (r?.ok && r?.status === 'accepted') {
        // 检查实时进度
        const progress = uploadProgressMap.value.get(id)
        if (progress?.status === 'done') okCount++
        else if (progress?.status === 'failed') failCount++
        else uploadingCount++
      } else if (r?.ok) {
        okCount++
      } else if (r) {
        failCount++
      } else {
        failCount++
      }
    }
    return { total: targets.length, okCount, failCount, uploadingCount }
  })

  function computeDispatchResultRows(task: DispatchTask | null) {
    if (!task) return [] as Array<{
      device_id: string; ok: boolean; error: string; status: string; progress: number
      phase: string; phase_progress: number; detail: string
    }>
    const dlMap = downloadResults.value
    const dpMap = downloadProgressMap.value
    return task.target_device_ids.map(id => {
      const r = task.results[id]
      const key = dlKey(task.file_id, id)
      const dl = dlMap.get(key)
      const dp = dpMap.get(key)
      // cancelled 优先级最高 - 避免被随后抵达的 download_result 覆盖显示
      if (r?.status === 'cancelled') {
        return { device_id: id, ok: false, error: String(r?.error || '已取消'), status: 'cancelled' as string, progress: 0, phase: '', phase_progress: 0, detail: '' }
      }
      if (r?.status === 'paused' || dp?.phase === 'paused') {
        return {
          device_id: id, ok: true, error: '', status: 'paused' as string,
          progress: dp?.progress || 0, phase: 'paused',
          phase_progress: dp?.phase_progress || 0, detail: dp?.detail || '下发已暂停',
        }
      }
      // 如果有异步下载结果，以下载结果为准（cancelled 错误也在这里处理一下）
      if (dl) {
        if (!dl.ok && String(dl.error || '').toLowerCase() === 'cancelled') {
          return { device_id: id, ok: false, error: '已取消', status: 'cancelled' as string, progress: 0, phase: '', phase_progress: 0, detail: '' }
        }
        return {
          device_id: id,
          ok: dl.ok,
          error: dl.ok ? '' : (dl.error || '下载失败'),
          status: dl.ok ? 'completed' : 'failed' as string,
          progress: dl.ok ? 100 : 0,
          phase: dl.ok ? 'completed' : '',
          phase_progress: dl.ok ? 100 : 0,
          detail: dl.ok ? '下发完成' : '',
        }
      }
      // 命令已接受但下载未完成
      if (r?.ok && r?.status === 'accepted') {
        const progress = dp ? dp.progress : 0
        return {
          device_id: id, ok: true, error: '', status: 'downloading' as string, progress,
          phase: dp?.phase || 'downloading', phase_progress: dp?.phase_progress || 0,
          detail: dp?.detail || '',
        }
      }
      // 已排队
      if (r?.queued) {
        return { device_id: id, ok: false, error: '', status: 'queued' as string, progress: 0, phase: '', phase_progress: 0, detail: '' }
      }
      // 命令发送失败
      const ok = Boolean(r?.ok)
      const error = ok ? '' : String(r?.error || (r ? '' : '无响应'))
      return { device_id: id, ok, error, status: ok ? 'completed' : 'failed' as string, progress: ok ? 100 : 0, phase: ok ? 'completed' : '', phase_progress: ok ? 100 : 0, detail: '' }
    })
  }

  const dispatchResultRows = computed(() => computeDispatchResultRows(currentDispatchTask.value))

  const collectResultRows = computed(() => {
    const task = currentCollectTask.value
    if (!task) return []
    return task.target_device_ids.map(id => {
      const r = task.results[id]
      // 命令已接受但上传未完成 - 检查实时进度
      if (r?.ok && r?.status === 'accepted') {
        const progress = uploadProgressMap.value.get(id)
        if (progress && progress.status === 'done') {
          return { device_id: id, ok: true, error: '', status: 'completed' as string }
        }
        if (progress && progress.status === 'failed') {
          return { device_id: id, ok: false, error: progress.error || '上传失败', status: 'failed' as string }
        }
        return { device_id: id, ok: true, error: '', status: 'uploading' as string }
      }
      // 已有最终结果（来自 upload_result 事件更新）
      if (r?.status === 'completed') {
        return { device_id: id, ok: true, error: '', status: 'completed' as string }
      }
      if (r?.status === 'failed') {
        return { device_id: id, ok: false, error: r?.error || '上传失败', status: 'failed' as string }
      }
      const ok = Boolean(r?.ok)
      const error = ok ? '' : String(r?.error || (r ? '' : '无响应'))
      return { device_id: id, ok, error, status: ok ? 'completed' : 'failed' as string }
    })
  })

  // 批次名辅助函数
  function generateCollectionName(): string {
    const now = new Date()
    const date = now.toISOString().slice(0, 10)
    const period = now.getHours() < 12 ? '上午' : '下午'
    return `${date}-${period}作业`
  }

  function loadRecentCollections() {
    try {
      const data = localStorage.getItem(RECENT_COLLECTIONS_KEY)
      recentCollectionNames.value = data ? JSON.parse(data) : []
    } catch {
      recentCollectionNames.value = []
    }
  }

  function saveRecentCollection(name: string) {
    const trimmed = name.trim()
    if (!trimmed) return
    const recent = recentCollectionNames.value.filter(n => n !== trimmed)
    recent.unshift(trimmed)
    recentCollectionNames.value = recent.slice(0, MAX_RECENT_COLLECTIONS)
    try {
      localStorage.setItem(RECENT_COLLECTIONS_KEY, JSON.stringify(recentCollectionNames.value))
    } catch { /* ignore */ }
  }

  // 构建回收范围
  function buildCollectScope(): CollectScope {
    const maxFiles = collectScopeMaxFiles.value
    const safeMaxFiles = Number.isFinite(Number(maxFiles)) && Number(maxFiles) > 0 ? Number(maxFiles) : undefined

    if (collectScopeMode.value === 'single_file') {
      return { mode: 'single_file', path: collectScopePath.value.trim(), max_files: safeMaxFiles }
    }
    if (collectScopeMode.value === 'extensions') {
      const exts = parseCommaList(collectScopeExtensions.value).map(s => (s.startsWith('.') ? s : `.${s}`))
      return { mode: 'extensions', extensions: exts, max_files: safeMaxFiles }
    }
    if (collectScopeMode.value === 'glob') {
      return {
        mode: 'glob',
        include_globs: parseLines(collectScopeIncludeGlobs.value),
        exclude_globs: parseLines(collectScopeExcludeGlobs.value),
        max_files: safeMaxFiles
      }
    }
    return { mode: 'all', max_files: safeMaxFiles }
  }

  // WebSocket 连接管理
  function connectWebSocket() {
    if (unsubscribeAdminWs) return
    unsubscribeAdminWs = adminWs.subscribe('*', handleWsMessage)
    if (hasDownloadingDevices()) {
      refreshDispatchStatuses()
    }
  }

  function disconnectWebSocket() {
    stopStatusPolling()
    if (unsubscribeAdminWs) {
      unsubscribeAdminWs()
      unsubscribeAdminWs = null
    }
  }

  function handleWsMessage(msg: any) {
    if (msg.type === 'upload_progress') {
      const progress: UploadProgress = {
        device_id: msg.device_id || '',
        collection: msg.collection || '',
        progress: Number(msg.progress) || 0,
        status: msg.status || 'uploading',
        error: msg.error || '',
        filename: msg.filename || '',
        uploaded_bytes: msg.uploaded_bytes || 0,
        total_bytes: msg.total_bytes || 0,
        updated_at: Date.now(),
      }
      uploadProgressMap.value.set(progress.device_id, progress)
    }

    if (msg.type === 'upload_result') {
      // 异步作业上传完成结果 - 更新回收任务中的设备状态
      const task = currentCollectTask.value
      if (task && msg.collection === task.collection && msg.device_id) {
        task.results[msg.device_id] = {
          ok: Boolean(msg.ok),
          error: msg.error || '',
          status: msg.ok ? 'completed' : 'failed',
        }
      }
    }

    if (msg.type === 'post_action_result') {
      const result: PostActionResult = {
        device_id: msg.device_id || '',
        file_id: msg.file_id || '',
        post_action: msg.post_action || '',
        ok: Boolean(msg.ok),
        error: msg.error || '',
        detail: msg.detail || '',
        updated_at: Date.now(),
      }
      postActionResults.value.set(result.device_id, result)
    }

    if (msg.type === 'download_progress') {
      const progress: DownloadProgress = {
        device_id: msg.device_id || '',
        file_id: msg.file_id || '',
        progress: Number(msg.progress) || 0,
        downloaded_bytes: msg.downloaded_bytes || 0,
        total_bytes: msg.total_bytes || 0,
        phase: msg.phase || 'downloading',
        phase_progress: Number(msg.phase_progress) || 0,
        detail: msg.detail || '',
        updated_at: Date.now(),
      }
      if (progress.file_id && progress.device_id) {
        downloadProgressMap.value.set(dlKey(progress.file_id, progress.device_id), progress)
        const task = dispatchTasks.value.get(progress.file_id)
        const result = task?.results[progress.device_id]
        if (task && result && result.status !== 'cancelled') {
          if (progress.phase === 'paused') {
            task.results[progress.device_id] = { ...result, ok: true, status: 'paused' }
          } else if (result.status === 'paused') {
            task.results[progress.device_id] = { ...result, ok: true, status: 'accepted' }
          }
        }
      }
    }

    if (msg.type === 'download_result') {
      const result: DownloadResult = {
        device_id: msg.device_id || '',
        file_id: msg.file_id || '',
        ok: Boolean(msg.ok),
        error: msg.error || '',
        detail: msg.detail || '',
        saved_as: msg.saved_as || '',
        saved_path: msg.saved_path || '',
        size: msg.size || 0,
        sha256: msg.sha256 || '',
        updated_at: Date.now(),
      }
      if (result.file_id && result.device_id) {
        dispatchStatusGuard.invalidate(result.file_id)
        downloadResults.value.set(dlKey(result.file_id, result.device_id), result)
      }

      // 同步更新对应下发任务（可能不是 currentDispatchTask —— 支持同时多个任务）
      const task = dispatchTasks.value.get(result.file_id)
      if (task && task.results[result.device_id]) {
        // 如果本地已标记为 cancelled，不要被"失败"事件覆盖
        if (task.results[result.device_id].status === 'cancelled') {
          // 保持 cancelled
        } else {
          const isCancelled = !result.ok && String(result.error || '').toLowerCase() === 'cancelled'
          task.results[result.device_id] = {
            ...task.results[result.device_id],
            ok: result.ok,
            error: result.error || '',
            status: isCancelled ? 'cancelled' : (result.ok ? 'completed' : 'failed'),
          }
        }
      }
    }

    if (msg.type === 'remote_pull_progress') {
      const tid = String(msg.transfer_id || '')
      const t = remotePullTasks.value.get(tid)
      if (t && t.status !== 'done' && t.status !== 'error' && t.status !== 'fetching') {
        remotePullPollGuard.invalidate(tid)
        t.status = 'uploading'
        t.progress = Number(msg.progress) || t.progress
        t.downloaded_bytes = Number(msg.downloaded_bytes) || t.downloaded_bytes
        t.total_bytes = Number(msg.total_bytes) || t.total_bytes
      }
      const dc = deviceCopyTasks.value.get(tid)
      if (dc && dc.stage === 'pulling') {
        deviceCopyPollGuard.invalidate(tid)
        dc.progress = Number(msg.progress) || dc.progress
        dc.downloaded_bytes = Number(msg.downloaded_bytes) || dc.downloaded_bytes
        dc.total_bytes = Number(msg.total_bytes) || dc.total_bytes
      }
    }

    if (msg.type === 'device_copy_dispatched') {
      const copyId = String(msg.copy_id || '')
      deviceCopyPollGuard.invalidate(copyId)
      const dc = deviceCopyTasks.value.get(copyId)
      if (dc) {
        deviceCopyTasks.value.delete(copyId)
      }
      const fileId = String(msg.file_id || '')
      const targets = Array.isArray(msg.target_device_ids)
        ? msg.target_device_ids.map((x: unknown) => String(x || '')).filter(Boolean)
        : (dc?.target_device_ids || [])
      if (fileId && targets.length > 0) {
        seedDispatchTask({
          file_id: fileId,
          batch_id: String(msg.batch_id || dc?.batch_id || '') || undefined,
          filename: String(msg.filename || dc?.filename || 'file.bin'),
          save_as: String(msg.save_as || msg.filename || dc?.filename || 'file.bin'),
          size: Number(msg.size || 0),
          sha256: String(msg.sha256 || ''),
          target_device_ids: targets,
          results: (msg.results && typeof msg.results === 'object') ? msg.results : undefined,
        })
      }
    }

    if (msg.type === 'device_copy_failed') {
      const copyId = String(msg.copy_id || '')
      deviceCopyPollGuard.invalidate(copyId)
      const dc = deviceCopyTasks.value.get(copyId)
      if (dc) {
        dc.stage = 'failed'
        dc.error = String(msg.error || '复制失败')
      }
    }

    if (msg.type === 'remote_pull_result') {
      const tid = String(msg.transfer_id || '')
      remotePullPollGuard.invalidate(tid)
      const t = remotePullTasks.value.get(tid)
      if (t) {
        if (msg.ok) {
          if (msg.size != null) t.total_bytes = Number(msg.size) || t.total_bytes
          if (msg.fetch_token) {
            completeRemotePull(tid, String(msg.fetch_token))
          } else {
            t.status = 'ready' // token 未带，靠轮询补取
          }
        } else {
          t.status = 'error'
          t.error = String(msg.error || '拉取失败')
        }
      }
    }

    if (msg.type === 'dispatch_cancelled') {
      const fileId = String(msg.file_id || '')
      if (fileId) dispatchStatusGuard.invalidate(fileId)
      const devIds: string[] = Array.isArray(msg.device_ids) ? msg.device_ids.map((x: unknown) => String(x || '')) : []
      const task = dispatchTasks.value.get(fileId)
      if (task) {
        for (const did of devIds) {
          if (task.results[did]) {
            task.results[did] = {
              ...task.results[did],
              ok: false,
              error: '已取消',
              status: 'cancelled',
            }
          } else {
            task.results[did] = { ok: false, error: '已取消', status: 'cancelled' }
          }
          // 清掉进行中的下载进度数据
          downloadProgressMap.value.delete(dlKey(fileId, did))
        }
      }
    }

    if (msg.type === 'dispatch_pause_changed') {
      const fileId = String(msg.file_id || '')
      if (fileId) dispatchStatusGuard.invalidate(fileId)
      const devIds: string[] = Array.isArray(msg.device_ids) ? msg.device_ids.map((x: unknown) => String(x || '')) : []
      const queued = new Set<string>(
        Array.isArray(msg.queued_device_ids) ? msg.queued_device_ids.map((x: unknown) => String(x || '')) : []
      )
      const task = dispatchTasks.value.get(fileId)
      if (task) {
        for (const did of devIds) {
          const current = task.results[did] || {}
          task.results[did] = msg.paused
            ? { ...current, ok: true, queued: false, status: 'paused', error: '' }
            : (queued.has(did)
              ? { ...current, ok: false, queued: true, status: 'queued', error: '' }
              : { ...current, ok: true, queued: false, status: 'accepted', error: '' })
        }
        if (!msg.paused) startStatusPolling()
      }
    }
  }

  // 获取设备上传进度
  function getDeviceUploadProgress(deviceId: string): UploadProgress | null {
    return uploadProgressMap.value.get(deviceId) || null
  }

  // 清空上传进度（例如新的回收任务开始时）
  function clearUploadProgress() {
    uploadProgressMap.value.clear()
  }

  // 清空下载进度
  function clearDownloadProgress() {
    downloadProgressMap.value.clear()
  }

  // 获取设备下载进度
  function getDeviceDownloadProgress(fileId: string, deviceId: string): DownloadProgress | null {
    return downloadProgressMap.value.get(dlKey(fileId, deviceId)) || null
  }

  // 清空下发后操作结果
  function clearPostActionResults() {
    postActionResults.value.clear()
  }

  // 获取设备下发后操作结果
  function getDevicePostActionResult(deviceId: string): PostActionResult | null {
    return postActionResults.value.get(deviceId) || null
  }

  // 清空下载结果
  function clearDownloadResults() {
    downloadResults.value.clear()
  }

  // 获取设备下载结果
  function getDeviceDownloadResult(fileId: string, deviceId: string): DownloadResult | null {
    return downloadResults.value.get(dlKey(fileId, deviceId)) || null
  }

  // 下载结果汇总
  const downloadResultSummary = computed(() => {
    const map = downloadResults.value
    const total = map.size
    let okCount = 0
    let failCount = 0
    map.forEach((r) => {
      if (r.ok) okCount++
      else failCount++
    })
    return { total, okCount, failCount }
  })

  // 计算下发后操作汇总
  const postActionSummary = computed(() => {
    const map = postActionResults.value
    const total = map.size
    let okCount = 0
    let failCount = 0
    map.forEach((r) => {
      if (r.ok) okCount++
      else failCount++
    })
    return { total, okCount, failCount }
  })

  // 从服务端数据库刷新某一个 file_id 的设备状态
  async function refreshOneDispatchStatus(fileId: string) {
    if (!fileId) return
    if (!dispatchTasks.value.has(fileId)) return
    const token = dispatchStatusGuard.next(fileId)
    try {
      const res = await filesApi.getDispatchDeviceStatuses(fileId)
      if (!dispatchStatusGuard.isCurrent(fileId, token)) return
      const task = dispatchTasks.value.get(fileId)
      if (!task || !res.ok || !res.devices) return
      for (const d of res.devices) {
        if (d.status === 'paused') {
          task.results[d.device_id] = {
            ...(task.results[d.device_id] || {}),
            ok: true,
            queued: false,
            status: 'paused',
            error: '',
          }
          continue
        }
        if (d.status === 'completed' || d.status === 'failed' || d.status === 'cancelled') {
          const key = dlKey(fileId, d.device_id)
          const existing = downloadResults.value.get(key)
          if (!existing) {
            const isOk = d.status === 'completed'
            downloadResults.value.set(key, {
              device_id: d.device_id,
              file_id: fileId,
              ok: isOk,
              error: isOk ? '' : (d.error_message || (d.status === 'cancelled' ? 'cancelled' : '下载失败')),
              updated_at: Date.now(),
            })
          }
          if (task.results[d.device_id]) {
            task.results[d.device_id] = {
              ...task.results[d.device_id],
              ok: d.status === 'completed',
              error: d.status === 'completed' ? '' : (d.error_message || (d.status === 'cancelled' ? 'cancelled' : '')),
              status: d.status,
            }
          }
        }
      }
    } catch {
      // 静默失败
    }
  }

  // 从服务端数据库刷新下发设备状态（WebSocket 断连恢复 / 定时轮询），覆盖所有活跃任务
  async function refreshDispatchStatuses() {
    const fileIds = Array.from(dispatchTasks.value.keys())
    await Promise.all(fileIds.map(fid => refreshOneDispatchStatus(fid)))
  }

  // 判断是否还有任一任务的任一设备在下载中
  function hasDownloadingDevices(): boolean {
    const dlMap = downloadResults.value
    for (const task of dispatchTasks.value.values()) {
      const anyDownloading = task.target_device_ids.some(id => {
        if (dlMap.has(dlKey(task.file_id, id))) return false
        const r = task.results[id]
        return r?.ok && r?.status === 'accepted'
      })
      if (anyDownloading) return true
    }
    return false
  }

  function startStatusPolling() {
    stopStatusPolling()
    statusPollTimer = window.setInterval(async () => {
      if (!hasDownloadingDevices()) {
        stopStatusPolling()
        return
      }
      await refreshDispatchStatuses()
    }, 5000)
  }

  // 把 API 返回的 ActiveDispatchItem 构造成前端的 DispatchTask
  function buildTaskFromActive(item: ActiveDispatchItem): DispatchTask {
    const targets = item.devices.map(d => d.device_id).filter(Boolean)
    const results: Record<string, FileTransferResultItem> = {}
    for (const d of item.devices) {
      const st = d.status || ''
      if (st === 'completed') {
        results[d.device_id] = { ok: true, status: 'completed' }
        downloadResults.value.set(dlKey(item.file_id, d.device_id), {
          device_id: d.device_id,
          file_id: item.file_id,
          ok: true,
          updated_at: Date.now(),
        })
      } else if (st === 'failed') {
        results[d.device_id] = { ok: false, status: 'failed', error: d.error_message || '' }
        downloadResults.value.set(dlKey(item.file_id, d.device_id), {
          device_id: d.device_id,
          file_id: item.file_id,
          ok: false,
          error: d.error_message || '下载失败',
          updated_at: Date.now(),
        })
      } else if (st === 'cancelled') {
        results[d.device_id] = { ok: false, status: 'cancelled', error: d.error_message || '已取消' }
      } else if (st === 'paused') {
        results[d.device_id] = { ok: true, status: 'paused' }
      } else if (st === 'queued') {
        results[d.device_id] = { ok: false, queued: true }
      } else {
        // pending / downloading / unknown - 当作"已接受，正在下载"处理
        results[d.device_id] = { ok: true, status: 'accepted' }
      }
    }
    return {
      id: item.file_id,
      file_id: item.file_id,
      filename: item.filename,
      size: item.size_bytes,
      sha256: item.sha256,
      save_as: item.save_as,
      target_device_ids: targets,
      results,
      status: 'done',
      created_at: item.created_at,
    }
  }

  // 页面启动 / 登录后调用：从服务端拉取所有"尚未结束"的下发任务，重建本地抽屉
  async function hydrateActiveDispatches(force = false) {
    if (hydratedOnce && !force) return
    hydratedOnce = true
    const token = hydrateGuard.next()
    try {
      const res = await filesApi.listActiveDispatches()
      if (!hydrateGuard.isCurrent(token)) return
      if (!res.ok || !Array.isArray(res.dispatches)) return
      for (const item of res.dispatches) {
        if (!item.file_id || dispatchTasks.value.has(item.file_id)) continue
        const task = buildTaskFromActive(item)
        dispatchTasks.value.set(task.file_id, task)
        // 最新的那个作为"当前"，保持旧代码路径工作
        currentDispatchTask.value = task
      }
      // hydrate 完若还存在未完成任务，保持 WebSocket / 轮询活跃
      connectWebSocket()
      if (hasDownloadingDevices()) startStatusPolling()
    } catch {
      // 静默
    }
  }

  async function cancelDispatchTask(fileId: string): Promise<boolean> {
    const fid = (fileId || '').trim()
    if (!fid) return false
    try {
      const res = await filesApi.cancelDispatch(fid)
      if (!res.ok) return false
      dispatchStatusGuard.invalidate(fid)
      const task = dispatchTasks.value.get(fid)
      if (task) {
        for (const did of res.cancelled_device_ids) {
          task.results[did] = {
            ...(task.results[did] || {}),
            ok: false,
            error: '已取消',
            status: 'cancelled',
          }
          downloadProgressMap.value.delete(dlKey(fid, did))
        }
      }
      return true
    } catch {
      return false
    }
  }

  async function cancelDispatchDevice(fileId: string, deviceId: string): Promise<boolean> {
    const fid = (fileId || '').trim()
    const did = (deviceId || '').trim()
    if (!fid || !did) return false
    try {
      const res = await filesApi.cancelDispatchForDevice(fid, did)
      if (!res.ok) return false
      dispatchStatusGuard.invalidate(fid)
      const task = dispatchTasks.value.get(fid)
      if (task && task.results[did]) {
        task.results[did] = {
          ...task.results[did],
          ok: false,
          error: '已取消',
          status: 'cancelled',
        }
        downloadProgressMap.value.delete(dlKey(fid, did))
      }
      return true
    } catch {
      return false
    }
  }

  function applyPauseResponse(res: filesApi.PauseDispatchResponse) {
    if (res.file_id) dispatchStatusGuard.invalidate(res.file_id)
    const task = dispatchTasks.value.get(res.file_id)
    if (!task) return
    const queued = new Set(res.queued_device_ids || [])
    for (const did of res.changed_device_ids || []) {
      const current = task.results[did] || { ok: true }
      task.results[did] = res.paused
        ? { ...current, ok: true, queued: false, status: 'paused', error: '' }
        : (queued.has(did)
          ? { ...current, ok: false, queued: true, status: 'queued', error: '' }
          : { ...current, ok: true, queued: false, status: 'accepted', error: '' })
    }
    if (!res.paused) startStatusPolling()
  }

  async function setDispatchTaskPaused(fileId: string, paused: boolean): Promise<boolean> {
    const fid = (fileId || '').trim()
    if (!fid) return false
    try {
      const res = paused ? await filesApi.pauseDispatch(fid) : await filesApi.resumeDispatch(fid)
      if (!res.ok) return false
      applyPauseResponse(res)
      return true
    } catch {
      return false
    }
  }

  async function setDispatchDevicePaused(fileId: string, deviceId: string, paused: boolean): Promise<boolean> {
    const fid = (fileId || '').trim()
    const did = (deviceId || '').trim()
    if (!fid || !did) return false
    try {
      const res = paused
        ? await filesApi.pauseDispatchForDevice(fid, did)
        : await filesApi.resumeDispatchForDevice(fid, did)
      if (!res.ok) return false
      applyPauseResponse(res)
      return true
    } catch {
      return false
    }
  }

  async function setAllDispatchesPaused(paused: boolean): Promise<boolean> {
    const targets = Array.from(dispatchTasks.value.values()).filter(task => {
      const summary = computeDispatchSummary(task)
      return paused
        ? (summary.downloadingCount > 0 || summary.queuedCount > 0)
        : summary.pausedCount > 0
    })
    if (!targets.length) return true
    const results = await Promise.all(targets.map(task => setDispatchTaskPaused(task.file_id, paused)))
    return results.every(Boolean)
  }

  async function setDispatchTasksPaused(fileIds: string[], paused: boolean): Promise<boolean> {
    const unique = Array.from(new Set(fileIds.filter(Boolean)))
    if (!unique.length) return true
    const results = await Promise.all(unique.map(fid => setDispatchTaskPaused(fid, paused)))
    return results.every(Boolean)
  }

  async function cancelDispatchTasks(fileIds: string[]): Promise<boolean> {
    const unique = Array.from(new Set(fileIds.filter(Boolean)))
    if (!unique.length) return true
    const results = await Promise.all(unique.map(fid => cancelDispatchTask(fid)))
    return results.every(Boolean)
  }

  function dismissDispatchTask(fileId: string) {
    const fid = (fileId || '').trim()
    if (!fid) return
    // 同步告知服务端:结算该文件名下所有批次残留的未结算设备行(重复下发共用
    // file_id 会留下僵尸行),否则刷新后 hydrateActiveDispatches 会从
    // /dispatch/active 把这条任务重建回来。失败静默——本地移除照常生效。
    dispatchStatusGuard.invalidate(fid)
    filesApi.dismissDispatch(fid).catch(() => {})
    dispatchTasks.value.delete(fid)
    if (currentDispatchTask.value?.file_id === fid) {
      const arr = Array.from(dispatchTasks.value.values())
      currentDispatchTask.value = arr.length ? arr[arr.length - 1] : null
    }
  }

  function dismissSettledTasks() {
    for (const task of Array.from(dispatchTasks.value.values())) {
      const s = computeDispatchSummary(task)
      if (s.total > 0 && s.downloadingCount === 0 && s.queuedCount === 0 && s.pausedCount === 0) {
        dismissDispatchTask(task.file_id)
      }
    }
    for (const pt of Array.from(remotePullTasks.value.values())) {
      if (pt.status === 'done' || pt.status === 'error') {
        remotePullPollGuard.invalidate(pt.transfer_id)
        remotePullTasks.value.delete(pt.transfer_id)
      }
    }
    for (const dc of Array.from(deviceCopyTasks.value.values())) {
      if (dc.stage === 'failed') {
        deviceCopyPollGuard.invalidate(dc.copy_id)
        deviceCopyTasks.value.delete(dc.copy_id)
      }
    }
  }

  function stopStatusPolling() {
    if (statusPollTimer) {
      clearInterval(statusPollTimer)
      statusPollTimer = null
    }
  }

  // ===== 远程大文件拉取（下载）=====

  function triggerBrowserSave(blob: Blob, filename: string) {
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename || 'download'
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  // 文件已在服务端暂存就绪 → 流式拉取并触发浏览器另存。幂等（fetched 守卫）。
  async function completeRemotePull(transferId: string, token: string) {
    const t = remotePullTasks.value.get(transferId)
    if (!t || t.fetched) return
    t.fetched = true
    t.status = 'fetching'
    try {
      const blob = await fetchRemotePull(transferId, token)
      triggerBrowserSave(blob, t.filename)
      t.status = 'done'
      t.progress = 100
    } catch (e: any) {
      t.status = 'error'
      t.error = e?.message || '下载失败'
    }
  }

  // 发起一次从学生机拉取文件（任意大小）。返回是否成功发起。
  async function startRemotePullTask(deviceId: string, path: string, displayName?: string): Promise<boolean> {
    const res = await startRemotePull({ device_id: deviceId, path })
    if (!res.ok || !res.transfer_id) {
      throw new Error(res.detail || '发起下载失败')
    }
    const task: RemotePullTask = {
      transfer_id: res.transfer_id,
      device_id: deviceId,
      filename: displayName || path.split(/[\\/]/).pop() || 'download',
      status: 'pending',
      progress: 0,
      downloaded_bytes: 0,
      total_bytes: 0,
      error: '',
      fetched: false,
      created_at: Date.now(),
    }
    remotePullTasks.value.set(task.transfer_id, task)
    progressDrawerVisible.value = true
    connectWebSocket()
    startRemotePullPolling()
    return true
  }

  function startRemotePullPolling() {
    if (remotePullPollTimer) return
    remotePullPollTimer = window.setInterval(async () => {
      const active = Array.from(remotePullTasks.value.values()).filter(
        t => t.status !== 'done' && t.status !== 'error',
      )
      if (active.length === 0) {
        stopRemotePullPolling()
        return
      }
      for (const t of active) {
        if (t.status === 'fetching') continue
        const token = remotePullPollGuard.next(t.transfer_id)
        try {
          const st = await getRemotePullStatus(t.transfer_id)
          if (!remotePullPollGuard.isCurrent(t.transfer_id, token)) continue
          const current = remotePullTasks.value.get(t.transfer_id)
          if (current !== t || current.status === 'done' || current.status === 'error' || current.status === 'fetching') continue
          if (!st.ok) continue
          if (st.status === 'error') {
            t.status = 'error'
            t.error = st.error || '拉取失败'
            continue
          }
          if (typeof st.progress === 'number') t.progress = st.progress
          if (st.downloaded_bytes != null) t.downloaded_bytes = st.downloaded_bytes
          if (st.total_bytes != null) t.total_bytes = st.total_bytes
          if (st.status === 'ready' && !t.fetched && st.fetch_token) {
            completeRemotePull(t.transfer_id, st.fetch_token)
          } else if (st.status === 'uploading' && t.status === 'pending') {
            t.status = 'uploading'
          }
        } catch {
          if (!remotePullPollGuard.isCurrent(t.transfer_id, token)) continue
          // 任务可能已被 fetch 清理（404）→ 若已取过则视为完成
          if (t.fetched) t.status = 'done'
        }
      }
    }, 3000)
  }

  function stopRemotePullPolling() {
    if (remotePullPollTimer) {
      clearInterval(remotePullPollTimer)
      remotePullPollTimer = null
    }
  }

  function dismissRemotePullTask(transferId: string) {
    remotePullPollGuard.invalidate(transferId)
    remotePullTasks.value.delete(transferId)
  }

  // ===== 跨设备直接复制 =====

  async function startDeviceCopyTasks(req: DeviceCopyRequest): Promise<DeviceCopyResponse> {
    const res = await startDeviceCopy(req)
    if (!res.ok) {
      throw new Error('发起跨设备复制失败')
    }
    for (const t of res.tasks || []) {
      const task: DeviceCopyTask = {
        copy_id: t.copy_id,
        batch_id: res.batch_id || '',
        source_device_id: res.source_device_id || req.source_device_id,
        filename: t.filename || 'file.bin',
        is_dir: Boolean(t.is_dir),
        transport: t.transport || 'server_relay',
        target_device_ids: t.target_device_ids || res.target_device_ids || req.target_device_ids,
        stage: t.stage === 'failed' ? 'failed' : 'pulling',
        progress: 0,
        downloaded_bytes: 0,
        total_bytes: 0,
        error: t.error || '',
        created_at: Date.now(),
      }
      deviceCopyTasks.value.set(task.copy_id, task)
    }
    progressDrawerVisible.value = true
    connectWebSocket()
    startDeviceCopyPolling()
    return res
  }

  function startDeviceCopyPolling() {
    if (deviceCopyPollTimer) return
    deviceCopyPollTimer = globalThis.setInterval(async () => {
      const active = Array.from(deviceCopyTasks.value.values()).filter(t => t.stage === 'pulling')
      if (active.length === 0) {
        stopDeviceCopyPolling()
        return
      }
      for (const t of active) {
        const token = deviceCopyPollGuard.next(t.copy_id)
        try {
          const st = await getDeviceCopyStatus(t.copy_id)
          if (!deviceCopyPollGuard.isCurrent(t.copy_id, token)) continue
          if (deviceCopyTasks.value.get(t.copy_id) !== t || t.stage !== 'pulling') continue
          if (!st.ok) continue
          if (st.transport) t.transport = st.transport
          if (typeof st.pull_progress === 'number') t.progress = st.pull_progress
          if (st.downloaded_bytes != null) t.downloaded_bytes = st.downloaded_bytes
          if (st.total_bytes != null) t.total_bytes = st.total_bytes
          if (st.stage === 'failed') {
            t.stage = 'failed'
            t.error = st.error || '复制失败'
          } else if (st.stage === 'dispatching' && st.file_id) {
            deviceCopyTasks.value.delete(t.copy_id)
            seedDispatchTask({
              file_id: st.file_id,
              batch_id: st.batch_id || t.batch_id || undefined,
              filename: st.filename || t.filename,
              save_as: st.save_as || st.filename || t.filename,
              size: st.size || 0,
              sha256: st.sha256 || '',
              target_device_ids: st.target_device_ids || t.target_device_ids,
              results: st.results,
            })
          }
        } catch {
          // 忽略偶发网络抖动，等待下轮或 WS 推送
        }
      }
    }, 2500)
  }

  function stopDeviceCopyPolling() {
    if (deviceCopyPollTimer) {
      clearInterval(deviceCopyPollTimer)
      deviceCopyPollTimer = null
    }
  }

  function dismissDeviceCopyTask(copyId: string) {
    deviceCopyPollGuard.invalidate(copyId)
    deviceCopyTasks.value.delete(copyId)
  }

  // API 调用
  async function uploadAndDispatch(deviceIds: string[]): Promise<boolean> {
    // 待下发清单 = 浏览器新选文件 + 从文件库「填充」进来的历史文件
    type WorkItem =
      | { kind: 'upload'; file: File }
      | { kind: 'library'; pick: filesApi.LibraryFileItem }
    const work: WorkItem[] = [
      ...dispatchFiles.value.map((f): WorkItem => ({ kind: 'upload', file: f })),
      ...dispatchLibraryPicks.value.map((p): WorkItem => ({ kind: 'library', pick: p })),
    ]
    if (work.length === 0 || deviceIds.length === 0) return false

    dispatchLoading.value = true
    dispatchProgress.value = 0
    currentDispatchTask.value = null

    const isMulti = work.length > 1
    const batchId = isMulti ? `batch_${Date.now()}_${Math.random().toString(36).slice(2, 6)}` : undefined

    // 多文件时强制关闭 extract / save_as（UI 也会禁用，这里兜底）
    const saveAs = isMulti ? undefined : (dispatchSaveAs.value.trim() || undefined)
    const saveDir = dispatchCustomSaveDir.value || dispatchSaveDir.value || undefined
    const overwrite = dispatchOverwrite.value || undefined
    const rawPostAction = dispatchPostAction.value || 'none'
    const postAction = (isMulti && rawPostAction === 'extract') ? 'none' : rawPostAction
    const extractDir = postAction === 'extract'
      ? (dispatchCustomExtractDir.value || dispatchExtractDir.value || undefined)
      : undefined
    const runArgs = (postAction === 'run' || postAction === 'run_admin')
      ? (dispatchRunArgs.value.trim() || undefined)
      : undefined

    // 连接 WebSocket 接收异步下载结果/进度和 post_action 执行结果
    clearDownloadResults()
    clearDownloadProgress()
    if (postAction && postAction !== 'none') {
      clearPostActionResults()
    }
    connectWebSocket()

    let lastTask: DispatchTask | null = null
    const errors: string[] = []

    try {
      for (let i = 0; i < work.length; i++) {
        const item = work[i]
        const itemName = item.kind === 'upload' ? item.file.name : item.pick.filename
        const base = Math.floor((i / work.length) * 100)
        const span = Math.floor(100 / work.length)
        try {
          dispatchProgress.value = base

          let uploadRes: filesApi.UploadOutgoingFileResponse | null = null

          if (item.kind === 'library') {
            // 文件库填充项：复用已有 file_id，零上传/零哈希
            uploadRes = {
              ok: true,
              file: {
                file_id: item.pick.file_id,
                filename: item.pick.filename,
                size: item.pick.size,
                sha256: item.pick.sha256,
              } as filesApi.OutgoingFileMeta,
            }
            dispatchProgress.value = base + Math.floor(span / 2)
          } else {
            const file = item.file
            // 1) 本地算 SHA-256 → 预检：命中则跳过上传，直接复用服务器已有文件（秒发）
            try {
              uploadStats.value = {
                filename: file.name, fileIndex: i, fileTotal: work.length,
                loaded: 0, total: file.size || 0, speedBps: 0, phase: 'hashing',
              }
              const sha256 = await hashFile(file, ({ loaded, total }) => {
                uploadStats.value = {
                  filename: file.name, fileIndex: i, fileTotal: work.length,
                  loaded, total: total || file.size || 0, speedBps: 0, phase: 'hashing',
                }
                // 哈希阶段占当前文件预算 (span) 的前 1/4
                const pct = total ? Math.min(1, loaded / total) : 0
                dispatchProgress.value = base + Math.floor(pct * (span / 4))
              })
              if (sha256) {
                const pre = await filesApi.precheckFile({ sha256, size: file.size, filename: file.name })
                if (pre.exists && pre.file) {
                  uploadRes = { ok: true, file: pre.file as filesApi.OutgoingFileMeta }
                  dispatchProgress.value = base + Math.floor(span / 2)
                }
              }
            } catch {
              // 哈希/预检失败 → 照常走完整上传
            }

            // 2) 未命中（或无法预检）→ 正常上传
            if (!uploadRes) {
              // 上传速率平滑: 指数加权 (alpha=0.3, 起步用瞬时值)
              let prevLoaded = 0
              let prevT = performance.now()
              let smoothedBps = 0
              uploadStats.value = {
                filename: file.name, fileIndex: i, fileTotal: work.length,
                loaded: 0, total: file.size || 0, speedBps: 0, phase: 'uploading',
              }
              uploadRes = await filesApi.uploadOutgoingFile(file, ({ loaded, total }) => {
                const now = performance.now()
                const dt = (now - prevT) / 1000
                if (dt >= 0.1) {
                  const inst = Math.max(0, (loaded - prevLoaded) / dt)
                  smoothedBps = smoothedBps === 0 ? inst : smoothedBps * 0.7 + inst * 0.3
                  prevLoaded = loaded
                  prevT = now
                }
                const denom = total || file.size || 1
                uploadStats.value = {
                  filename: file.name, fileIndex: i, fileTotal: work.length,
                  loaded, total: total || file.size || 0, speedBps: smoothedBps, phase: 'uploading',
                }
                // upload 占当前文件预算 (span) 的前一半,平滑递增 dispatchProgress
                const filePct = Math.min(1, loaded / denom)
                dispatchProgress.value = base + Math.floor(filePct * (span / 2))
              })
            }
          }

          dispatchProgress.value = base + Math.floor(span / 2)

          const dispatchRes = await filesApi.dispatchOutgoingFile({
            device_ids: deviceIds,
            file_id: uploadRes.file.file_id,
            save_as: saveAs,
            save_dir: saveDir,
            overwrite,
            post_action: postAction as PostDeliveryAction,
            extract_dir: extractDir,
            run_args: runArgs,
          })

          const newTask: DispatchTask = {
            id: uploadRes.file.file_id,
            file_id: uploadRes.file.file_id,
            batch_id: batchId,
            filename: uploadRes.file.filename,
            size: uploadRes.file.size,
            sha256: uploadRes.file.sha256,
            save_as: dispatchRes.save_as,
            target_device_ids: dispatchRes.target_device_ids,
            results: dispatchRes.results,
            status: 'done',
            created_at: new Date().toISOString()
          }
          dispatchTasks.value.set(newTask.file_id, newTask)
          lastTask = newTask
          currentDispatchTask.value = newTask
          dispatchProgress.value = base + span
        } catch (err: any) {
          errors.push(`${itemName}: ${err?.message || '下发失败'}`)
        }
      }

      if (!lastTask) {
        const msg = errors.length ? errors.join('；') : '下发失败'
        currentDispatchTask.value = {
          id: '',
          file_id: '',
          filename: work.map(w => w.kind === 'upload' ? w.file.name : w.pick.filename).join(', '),
          size: work.reduce((acc, w) => acc + (w.kind === 'upload' ? w.file.size : w.pick.size), 0),
          sha256: '',
          save_as: '',
          target_device_ids: deviceIds,
          results: {},
          status: 'failed',
          error: msg,
          created_at: new Date().toISOString()
        }
        throw new Error(msg)
      }

      dispatchProgress.value = 100
      if (hasDownloadingDevices()) startStatusPolling()
      progressDrawerVisible.value = true
      return true
    } finally {
      uploadStats.value = null
      dispatchLoading.value = false
    }
  }

  async function dispatchByUrl(deviceIds: string[]): Promise<boolean> {
    const url = dispatchDirectUrl.value.trim()
    if (!url || deviceIds.length === 0) return false

    dispatchLoading.value = true
    dispatchProgress.value = 0
    currentDispatchTask.value = null

    try {
      const saveAs = dispatchSaveAs.value.trim() || undefined
      const saveDir = dispatchCustomSaveDir.value || dispatchSaveDir.value || undefined
      const overwrite = dispatchOverwrite.value || undefined
      const postAction = dispatchPostAction.value || undefined
      const extractDir = postAction === 'extract'
        ? (dispatchCustomExtractDir.value || dispatchExtractDir.value || undefined)
        : undefined
      const runArgs = (postAction === 'run' || postAction === 'run_admin')
        ? (dispatchRunArgs.value.trim() || undefined)
        : undefined

      // 连接 WebSocket 接收异步下载结果/进度和 post_action 执行结果
      clearDownloadResults()
      clearDownloadProgress()
      if (postAction && postAction !== 'none') {
        clearPostActionResults()
      }
      connectWebSocket()

      dispatchProgress.value = 30

      const res = await filesApi.dispatchDirectUrl({
        device_ids: deviceIds,
        url,
        filename: saveAs,
        save_dir: saveDir,
        overwrite,
        post_action: postAction,
        extract_dir: extractDir,
        run_args: runArgs,
      })

      const newTask: DispatchTask = {
        id: res.file.file_id,
        file_id: res.file.file_id,
        filename: res.file.filename,
        size: 0,
        sha256: '',
        save_as: res.save_as,
        target_device_ids: res.target_device_ids,
        results: res.results,
        status: 'done',
        created_at: new Date().toISOString()
      }
      currentDispatchTask.value = newTask
      dispatchTasks.value.set(newTask.file_id, newTask)
      dispatchProgress.value = 100
      if (hasDownloadingDevices()) startStatusPolling()
      progressDrawerVisible.value = true
      return true
    } catch (e: any) {
      currentDispatchTask.value = {
        id: '',
        file_id: '',
        filename: url,
        size: 0,
        sha256: '',
        save_as: '',
        target_device_ids: deviceIds,
        results: {},
        status: 'failed',
        error: e?.message || '直链下发失败',
        created_at: new Date().toISOString()
      }
      throw e
    } finally {
      dispatchLoading.value = false
    }
  }

  async function dispatchByLocalPath(deviceIds: string[]): Promise<boolean> {
    const fileList = dispatchLocalFiles.value
    if (fileList.length === 0 || deviceIds.length === 0) return false

    dispatchLoading.value = true
    dispatchProgress.value = 0
    currentDispatchTask.value = null

    const isMulti = fileList.length > 1
    const batchId = isMulti ? `batch_${Date.now()}_${Math.random().toString(36).slice(2, 6)}` : undefined
    const saveAs = isMulti ? undefined : (dispatchSaveAs.value.trim() || undefined)
    const saveDir = dispatchCustomSaveDir.value || dispatchSaveDir.value || undefined
    const overwrite = dispatchOverwrite.value || undefined
    const rawPostAction = dispatchPostAction.value || 'none'
    const postAction = (isMulti && rawPostAction === 'extract') ? 'none' : rawPostAction
    const extractDir = postAction === 'extract'
      ? (dispatchCustomExtractDir.value || dispatchExtractDir.value || undefined)
      : undefined
    const runArgs = (postAction === 'run' || postAction === 'run_admin')
      ? (dispatchRunArgs.value.trim() || undefined)
      : undefined

    clearDownloadResults()
    clearDownloadProgress()
    if (postAction && postAction !== 'none') clearPostActionResults()
    connectWebSocket()

    let lastTask: DispatchTask | null = null
    const errors: string[] = []

    try {
      for (let i = 0; i < fileList.length; i++) {
        const item = fileList[i]
        const base = Math.floor((i / fileList.length) * 100)
        const span = Math.floor(100 / fileList.length)
        try {
          dispatchProgress.value = base
          // 没有真实字节进度可报 (sha256 在服务端算),只展示当前正在处理的文件名
          uploadStats.value = {
            filename: item.name,
            fileIndex: i,
            fileTotal: fileList.length,
            loaded: 0,
            total: item.size || 0,
            speedBps: 0,
          }

          const regRes = await filesApi.localRegister(item.path)
          dispatchProgress.value = base + Math.floor(span / 2)
          uploadStats.value = {
            filename: item.name,
            fileIndex: i,
            fileTotal: fileList.length,
            loaded: item.size || regRes.file.size || 0,
            total: item.size || regRes.file.size || 0,
            speedBps: 0,
          }

          const dispatchRes = await filesApi.dispatchOutgoingFile({
            device_ids: deviceIds,
            file_id: regRes.file.file_id,
            save_as: saveAs,
            save_dir: saveDir,
            overwrite,
            post_action: postAction as PostDeliveryAction,
            extract_dir: extractDir,
            run_args: runArgs,
          })

          const newTask: DispatchTask = {
            id: regRes.file.file_id,
            file_id: regRes.file.file_id,
            batch_id: batchId,
            filename: regRes.file.filename,
            size: regRes.file.size,
            sha256: regRes.file.sha256,
            save_as: dispatchRes.save_as,
            target_device_ids: dispatchRes.target_device_ids,
            results: dispatchRes.results,
            status: 'done',
            created_at: new Date().toISOString()
          }
          dispatchTasks.value.set(newTask.file_id, newTask)
          lastTask = newTask
          currentDispatchTask.value = newTask
          dispatchProgress.value = base + span
        } catch (err: any) {
          errors.push(`${item.name}: ${err?.message || '下发失败'}`)
        }
      }

      if (!lastTask) {
        const msg = errors.length ? errors.join('；') : '下发失败'
        currentDispatchTask.value = {
          id: '', file_id: '',
          filename: fileList.map(f => f.name).join(', '),
          size: fileList.reduce((acc, f) => acc + f.size, 0),
          sha256: '', save_as: '',
          target_device_ids: deviceIds,
          results: {},
          status: 'failed',
          error: msg,
          created_at: new Date().toISOString()
        }
        throw new Error(msg)
      }

      dispatchProgress.value = 100
      if (hasDownloadingDevices()) startStatusPolling()
      progressDrawerVisible.value = true
      return true
    } finally {
      uploadStats.value = null
      dispatchLoading.value = false
    }
  }

  // 「文件管理 → 上传/推送到单台设备」(RemoteBrowse.confirmUpload) 复用了服务端的
  // filetransfer 下载管线（客户端会照常上报 download_progress / download_result），但它没有
  // 走 dispatch 系列动作，因此不会把任务塞进抽屉、也不会打开抽屉——于是「进度见右侧任务面板」
  // 的提示指向一个空面板。这里手动补上这一步：seed 一条单设备下发任务并打开抽屉，
  // 之后 WS 事件会照常更新这条任务的进度/结果。
  function addRemotePushTask(params: {
    file_id: string
    filename: string
    device_id: string
    save_as: string
    size?: number
    sha256?: string
    queued?: boolean
  }): void {
    const { file_id, device_id } = params
    if (!file_id || !device_id) return
    seedDispatchTask({
      file_id,
      filename: params.filename,
      save_as: params.save_as,
      size: params.size,
      sha256: params.sha256,
      target_device_ids: [device_id],
      results: {
        [device_id]: params.queued ? { ok: false, queued: true } : { ok: true, status: 'accepted' },
      },
    })
  }

  // 通用版：把一条「复用 filetransfer 下载管线」的任务塞进抽屉并打开。
  // 供不走 /api/files/dispatch 的入口共用（文件管理单台推送、WinPE 镜像部署等），
  // 之后 WS 的 download_progress / download_result 事件会照常驱动这条任务。
  // 同一 file_id 已有任务时按设备合并：本次目标行重置，其余设备行（如上一批
  // 仍在下载中的）原样保留，不被整任务覆盖掉。
  function seedDispatchTask(params: {
    file_id: string
    batch_id?: string
    filename: string
    save_as: string
    target_device_ids: string[]
    results?: Record<string, FileTransferResultItem>
    size?: number
    sha256?: string
  }): void {
    const { file_id } = params
    const targets = (params.target_device_ids || []).filter(Boolean)
    if (!file_id || !targets.length) return
    const seeded: Record<string, FileTransferResultItem> = {}
    for (const did of targets) {
      // 清掉本 (file_id, device_id) 的历史进度/结果，避免「重复下发同一 file_id（秒传命中）」
      // 时残留的旧 download_result 让新任务一上来就显示为「已完成」。
      const key = dlKey(file_id, did)
      downloadResults.value.delete(key)
      downloadProgressMap.value.delete(key)
      const r = params.results?.[did]
      seeded[did] = r ? { ...r } : { ok: true, status: 'accepted' }
    }
    const existing = dispatchTasks.value.get(file_id)
    let task: DispatchTask
    if (existing) {
      existing.results = { ...existing.results, ...seeded }
      existing.target_device_ids = Array.from(new Set([...existing.target_device_ids, ...targets]))
      existing.filename = params.filename || existing.filename
      existing.save_as = params.save_as || existing.save_as
      if (params.batch_id && !existing.batch_id) existing.batch_id = params.batch_id
      task = existing
    } else {
      const anyQueued = targets.some(did => Boolean(seeded[did]?.queued))
      task = {
        id: file_id,
        file_id,
        batch_id: params.batch_id,
        filename: params.filename,
        size: params.size || 0,
        sha256: params.sha256 || '',
        save_as: params.save_as,
        target_device_ids: targets,
        results: seeded,
        status: anyQueued ? 'dispatching' : 'done',
        created_at: new Date().toISOString(),
      }
      dispatchTasks.value.set(file_id, task)
    }
    currentDispatchTask.value = task
    progressDrawerVisible.value = true
    connectWebSocket()
    if (hasDownloadingDevices()) startStatusPolling()
  }

  async function collectHomework(deviceIds: string[]): Promise<boolean> {
    const collection = collectCollection.value.trim()
    if (!collection || deviceIds.length === 0) return false

    collectLoading.value = true
    currentCollectTask.value = null

    // 清空之前的上传进度，连接 WebSocket 以接收进度
    clearUploadProgress()
    connectWebSocket()

    try {
      const scope = buildCollectScope()
      const sourceDir = collectSourceDir.value || undefined
      const sourcePaths = collectSourcePaths.value.length > 0 ? collectSourcePaths.value : undefined
      const res = await filesApi.collectHomework({
        device_ids: deviceIds,
        collection,
        scope,
        source_dir: sourceDir,
        source_paths: sourcePaths,
      })

      currentCollectTask.value = {
        id: collection,
        collection: res.collection,
        scope,
        target_device_ids: res.target_device_ids,
        results: res.results,
        status: 'done',
        submissions_dir: res.submissions_dir,
        created_at: new Date().toISOString()
      }

      saveRecentCollection(collection)
      return true
    } catch (e: any) {
      currentCollectTask.value = {
        id: collection,
        collection,
        scope: buildCollectScope(),
        target_device_ids: deviceIds,
        results: {},
        status: 'failed',
        error: e?.message || '回收失败',
        created_at: new Date().toISOString()
      }
      throw e
    } finally {
      collectLoading.value = false
    }
  }

  function clearSubmissions() {
    submissionsGuard.invalidate()
    submissions.value = []
    selectedSubmissions.value = []
    submissionsLoading.value = false
  }

  async function loadCollections(query?: string) {
    const token = collectionsGuard.next()
    collectionsLoading.value = true
    try {
      const res = await filesApi.listSubmissionCollections({ query, limit: 200 })
      if (!collectionsGuard.isCurrent(token)) return
      collections.value = res.collections || []
    } catch (err) {
      if (!collectionsGuard.isCurrent(token)) return
      throw err
    } finally {
      if (collectionsGuard.isCurrent(token)) {
        collectionsLoading.value = false
      }
    }
  }

  async function loadSubmissions(collection: string, query?: string, deviceId?: string) {
    if (!collection) {
      clearSubmissions()
      return
    }
    const token = submissionsGuard.next()
    submissionsLoading.value = true
    selectedSubmissions.value = []
    try {
      const res = await filesApi.listSubmissions({
        collection,
        query,
        device_id: deviceId,
        limit: 500
      })
      if (!submissionsGuard.isCurrent(token)) return
      submissions.value = res.submissions || []
    } catch (err) {
      if (!submissionsGuard.isCurrent(token)) return
      throw err
    } finally {
      if (submissionsGuard.isCurrent(token)) {
        submissionsLoading.value = false
      }
    }
  }

  async function downloadSubmission(item: SubmissionItem): Promise<Blob> {
    return filesApi.downloadSubmission({
      collection: item.collection,
      device_id: item.device_id,
      filename: item.filename
    })
  }

  async function bundleDownloadSelected(): Promise<Blob | null> {
    if (selectedSubmissions.value.length === 0 || !selectedCollection.value) return null

    bundleLoading.value = true
    try {
      const now = new Date()
      const ts = now.toISOString().slice(0, 19).replace('T', '_').replace(/:/g, '-')
      const bundleName = `submissions_${selectedCollection.value}_${ts}.zip`

      return await filesApi.bundleSubmissions({
        collection: selectedCollection.value,
        bundle_name: bundleName,
        items: selectedSubmissions.value.map(r => ({
          device_id: r.device_id,
          filename: r.filename
        }))
      })
    } finally {
      bundleLoading.value = false
    }
  }

  const deleteLoading = ref(false)

  async function deleteSelectedSubmissions(): Promise<{ deleted: number; failed: number }> {
    if (selectedSubmissions.value.length === 0 || !selectedCollection.value) {
      return { deleted: 0, failed: 0 }
    }
    deleteLoading.value = true
    try {
      const res = await filesApi.deleteSubmissions({
        collection: selectedCollection.value,
        items: selectedSubmissions.value.map(r => ({
          device_id: r.device_id,
          filename: r.filename,
        })),
      })
      // 刷新列表
      if (res.deleted > 0) {
        await loadSubmissions(selectedCollection.value)
        await loadCollections()
      }
      return { deleted: res.deleted, failed: res.failed }
    } finally {
      deleteLoading.value = false
    }
  }

  async function deleteEntireCollection(collection?: string): Promise<boolean> {
    const col = collection || selectedCollection.value
    if (!col) return false
    deleteLoading.value = true
    try {
      await filesApi.deleteCollection(col)
      // 刷新批次列表，清空当前选择
      if (selectedCollection.value === col) {
        selectedCollection.value = ''
        clearSubmissions()
      }
      await loadCollections()
      return true
    } finally {
      deleteLoading.value = false
    }
  }

  // 重置状态
  function resetDispatch() {
    stopStatusPolling()
    dispatchStatusGuard.invalidateAll()
    dispatchMode.value = 'upload'
    dispatchFiles.value = []
    dispatchLibraryPicks.value = []
    dispatchLocalFiles.value = []
    dispatchDirectUrl.value = ''
    dispatchSaveAs.value = ''
    dispatchSaveDir.value = ''
    dispatchCustomSaveDir.value = ''
    dispatchOverwrite.value = false
    dispatchPostAction.value = 'none'
    dispatchExtractDir.value = ''
    dispatchCustomExtractDir.value = ''
    dispatchRunArgs.value = ''
    dispatchProgress.value = 0
    currentDispatchTask.value = null
    clearPostActionResults()
  }

  function resetCollect() {
    collectCollection.value = ''
    collectSourceDir.value = ''
    collectSourcePaths.value = []
    collectScopeMode.value = 'all'
    collectScopePath.value = ''
    collectScopeExtensions.value = ''
    collectScopeIncludeGlobs.value = ''
    collectScopeExcludeGlobs.value = ''
    collectScopeMaxFiles.value = null
    currentCollectTask.value = null
  }

  // ===== 文件库（可复用下发文件）=====
  const libraryItems = ref<filesApi.LibraryFileItem[]>([])
  const libraryTotal = ref(0)
  const libraryLoading = ref(false)
  const libraryQuery = ref('')
  const libraryPage = ref(1)
  const libraryPageSize = ref(20)
  const librarySortBy = ref<filesApi.LibrarySortBy>('created_at')
  const librarySortOrder = ref<filesApi.LibrarySortOrder>('desc')
  async function loadLibrary() {
    const token = libraryGuard.next()
    libraryLoading.value = true
    try {
      const offset = (libraryPage.value - 1) * libraryPageSize.value
      const res = await filesApi.listLibrary({
        query: libraryQuery.value.trim(),
        limit: libraryPageSize.value,
        offset,
        sort_by: librarySortBy.value,
        sort_order: librarySortOrder.value,
      })
      if (!libraryGuard.isCurrent(token)) return
      const items = res.items || []
      const total = res.total || 0
      if (items.length === 0 && total > 0 && libraryPage.value > 1) {
        libraryPage.value = Math.max(1, Math.ceil(total / libraryPageSize.value))
        const clampedOffset = (libraryPage.value - 1) * libraryPageSize.value
        const retryRes = await filesApi.listLibrary({
          query: libraryQuery.value.trim(),
          limit: libraryPageSize.value,
          offset: clampedOffset,
          sort_by: librarySortBy.value,
          sort_order: librarySortOrder.value,
        })
        if (!libraryGuard.isCurrent(token)) return
        libraryItems.value = retryRes.items || []
        libraryTotal.value = retryRes.total || 0
        return
      }
      libraryItems.value = items
      libraryTotal.value = total
    } catch (err) {
      if (!libraryGuard.isCurrent(token)) return
      throw err
    } finally {
      if (libraryGuard.isCurrent(token)) {
        libraryLoading.value = false
      }
    }
  }

  async function deleteLibraryFiles(fileIds: string[]): Promise<filesApi.LibraryDeleteResponse> {
    const res = await filesApi.deleteLibraryFiles(fileIds)
    await loadLibrary()
    return res
  }

  // 从文件库「填充」到待下发清单（与浏览器新选文件共存，发到哪/发完干什么仍由教师在主流程决定）
  const dispatchLibraryPicks = ref<filesApi.LibraryFileItem[]>([])

  function addLibraryPick(item: filesApi.LibraryFileItem): boolean {
    if (!item?.file_id) return false
    if (dispatchLibraryPicks.value.some(p => p.file_id === item.file_id)) return false
    dispatchLibraryPicks.value = [...dispatchLibraryPicks.value, item]
    return true
  }

  function removeLibraryPick(fileId: string) {
    dispatchLibraryPicks.value = dispatchLibraryPicks.value.filter(p => p.file_id !== fileId)
  }

  function clearLibraryPicks() {
    dispatchLibraryPicks.value = []
  }

  // 初始化
  loadRecentCollections()

  return {
    // 文件库
    libraryItems,
    libraryTotal,
    libraryLoading,
    libraryQuery,
    libraryPage,
    libraryPageSize,
    librarySortBy,
    librarySortOrder,
    loadLibrary,
    deleteLibraryFiles,
    dispatchLibraryPicks,
    addLibraryPick,
    removeLibraryPick,
    clearLibraryPicks,
    // 下发
    dispatchLoading,
    dispatchMode,
    dispatchFiles,
    dispatchLocalFiles,
    dispatchDirectUrl,
    dispatchSaveAs,
    dispatchSaveDir,
    dispatchCustomSaveDir,
    dispatchOverwrite,
    dispatchPostAction,
    dispatchExtractDir,
    dispatchCustomExtractDir,
    dispatchRunArgs,
    dispatchProgress,
    uploadStats,
    currentDispatchTask,
    dispatchTasks,
    dispatchTaskList,
    progressDrawerVisible,
    dispatchSummary,
    aggregatedDispatchSummary,
    allDispatchSummaries,
    dispatchResultRows,
    computeDispatchResultRows,
    computeDispatchSummary,
    taskIsActive,
    uploadAndDispatch,
    dispatchByUrl,
    dispatchByLocalPath,
    addRemotePushTask,
    seedDispatchTask,
    resetDispatch,
    // 多任务抽屉操作
    hydrateActiveDispatches,
    cancelDispatchTask,
    cancelDispatchTasks,
    cancelDispatchDevice,
    setDispatchTaskPaused,
    setDispatchTasksPaused,
    setDispatchDevicePaused,
    setAllDispatchesPaused,
    dismissDispatchTask,
    dismissSettledTasks,
    refreshDispatchStatuses,

    // 异步下载进度
    downloadProgressMap,
    clearDownloadProgress,
    getDeviceDownloadProgress,

    // 异步下载结果
    downloadResults,
    downloadResultSummary,
    clearDownloadResults,
    getDeviceDownloadResult,

    // 远程大文件拉取（下载）
    remotePullTasks,
    remotePullTaskList,
    startRemotePullTask,
    dismissRemotePullTask,

    // 跨设备直接复制
    deviceCopyTasks,
    deviceCopyTaskList,
    startDeviceCopyTasks,
    dismissDeviceCopyTask,

    // 下发后操作
    postActionResults,
    postActionSummary,
    clearPostActionResults,
    getDevicePostActionResult,

    // 回收
    collectLoading,
    collectCollection,
    collectSourceDir,
    collectSourcePaths,
    collectScopeMode,
    collectScopePath,
    collectScopeExtensions,
    collectScopeIncludeGlobs,
    collectScopeExcludeGlobs,
    collectScopeMaxFiles,
    currentCollectTask,
    collectSummary,
    collectResultRows,
    collectHomework,
    resetCollect,
    buildCollectScope,

    // 回收记录
    collections,
    collectionsLoading,
    selectedCollection,
    submissions,
    submissionsLoading,
    selectedSubmissions,
    bundleLoading,
    deleteLoading,
    loadCollections,
    loadSubmissions,
    clearSubmissions,
    downloadSubmission,
    bundleDownloadSelected,
    deleteSelectedSubmissions,
    deleteEntireCollection,

    // 批次名
    recentCollectionNames,
    generateCollectionName,
    saveRecentCollection,
    loadRecentCollections,

    // 上传进度（WebSocket）
    uploadProgressMap,
    wsConnected,
    connectWebSocket,
    disconnectWebSocket,
    getDeviceUploadProgress,
    clearUploadProgress,
  }
})

// 工具函数
function parseCommaList(text: string): string[] {
  return String(text || '')
    .split(/[,;\s]+/g)
    .map(s => s.trim())
    .filter(Boolean)
}

function parseLines(text: string): string[] {
  return String(text || '')
    .split(/\r?\n/g)
    .map(s => s.trim())
    .filter(Boolean)
}

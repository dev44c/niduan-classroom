<template>
  <div class="client-logs-page">
    <!-- 顶部操作栏 -->
    <UiCard class="action-bar">
      <!-- 上传统计概览 -->
      <div v-if="logDevices.length > 0" class="stats-row">
        <el-tag type="info" size="small" effect="plain">
          {{ logDevices.length }} 台设备已上传日志
        </el-tag>
        <el-tag type="info" size="small" effect="plain">
          共 {{ totalFileCount }} 个文件
        </el-tag>
        <el-tag type="info" size="small" effect="plain">
          总计 {{ formatSize(totalLogSize) }}
        </el-tag>
        <template v-if="selectedDeviceId && selectedDeviceStats">
          <el-divider direction="vertical" />
          <el-tag type="primary" size="small" effect="plain">
            当前设备: {{ selectedDeviceStats.file_count }} 个文件 / {{ formatSize(selectedDeviceStats.total_size) }}
          </el-tag>
        </template>
      </div>

      <div class="action-row">
        <div class="action-left">
          <el-select
            v-model="selectedDeviceId"
            :disabled="fetching"
            placeholder="选择设备"
            filterable
            clearable
            :style="{ width: isMobile ? '100%' : '220px' }"
            @change="onDeviceChange"
          >
            <DeviceOptions :devices="allDevices">
              <template #default="{ device }">
                <el-option
                  :label="deviceDisplayName(device)"
                  :value="device.id"
                >
                  <span>{{ deviceDisplayName(device) }}</span>
                  <el-tag
                    :type="device.online ? 'success' : 'info'"
                    size="small"
                    style="margin-left: 8px"
                  >{{ device.online ? '在线' : '离线' }}</el-tag>
                </el-option>
              </template>
            </DeviceOptions>
          </el-select>

          <el-select
            v-if="!isMobile || mobileFiltersOpen"
            v-model="fetchCategories"
            placeholder="日志类别（全部）"
            multiple
            collapse-tags
            clearable
            :style="{ width: isMobile ? '100%' : '260px' }"
          >
            <el-option
              v-for="(label, key) in LOG_CATEGORIES"
              :key="key"
              :label="label"
              :value="key"
            />
          </el-select>

          <UiButton
            variant="primary"
            :loading="fetching"
            :disabled="!selectedDeviceId"
            @click="doFetchLogs"
          >
            <template #icon><el-icon><Upload /></el-icon></template>
            拉取日志
          </UiButton>

          <!-- 实时日志按钮 -->
          <el-button
            :type="tailing ? 'danger' : 'success'"
            :icon="tailing ? VideoPause : VideoPlay"
            :loading="tailStarting"
            :disabled="!selectedDeviceId"
            @click="toggleTail"
          >
            {{ tailing ? '停止实时' : '实时日志' }}
          </el-button>
          <el-tag v-if="tailing" type="success" effect="dark" size="small" class="tail-badge">
            <el-icon class="is-loading"><Loading /></el-icon>
            LIVE · {{ tailLineCount }} 行
          </el-tag>

          <UiButton v-if="isMobile" size="sm" @click="mobileFiltersOpen = !mobileFiltersOpen">
            {{ mobileFiltersOpen ? '收起筛选 ▲' : '筛选与更多 ▼' }}
          </UiButton>

          <template v-if="!isMobile || mobileFiltersOpen">
            <UiButton :loading="exporting" :disabled="!selectedDeviceId || !files.length" @click="doExportLogs">
              导出日志 ZIP
            </UiButton>

            <UiButton :loading="loadingFiles" @click="refreshFileList">
              <template #icon><el-icon><Refresh /></el-icon></template>
              刷新列表
            </UiButton>

            <el-divider v-if="!isMobile" direction="vertical" />
          </template>
        </div>

        <div v-if="!isMobile || mobileFiltersOpen" class="action-right">
          <UiButton @click="openRetentionDialog">
            <template #icon><el-icon><Timer /></el-icon></template>
            日志有效期
          </UiButton>

          <UiButton
            variant="danger"
            :disabled="!selectedDeviceId || (files.length === 0 && !selectedDeviceStats)"
            @click="openClearDialog"
          >
            <template #icon><el-icon><Delete /></el-icon></template>
            清空日志
          </UiButton>
        </div>
      </div>
    </UiCard>

    <UiCard v-if="fetching || fetchMessage" class="fetch-progress">
      <div>{{ fetchMessage || '正在等待客户端收集日志…' }}</div>
      <UiProgressBar v-if="fetching" :value="fetchPercent" :indeterminate="!fetchTotal" :stroke-width="8" show-text />
      <div v-if="fetchTotal">{{ formatSize(fetchReceived) }} / {{ formatSize(fetchTotal) }} · {{ formatSize(fetchSpeed) }}/s</div>
    </UiCard>

    <!-- 清空日志对话框 -->
    <el-dialog
      v-model="clearDialogVisible"
      title="清空日志"
      :width="isMobile ? '94%' : '460px'"
      align-center
    >
      <div style="display: flex; flex-direction: column; gap: 12px;">
        <div>将删除设备 <b>{{ selectedDeviceId }}</b> 上传到服务器的全部日志副本。</div>
        <el-checkbox v-model="clearOpts.clearClient">
          同时清空客户端本地日志
        </el-checkbox>
        <div v-if="clearOpts.clearClient" style="padding-left: 24px;">
          <div style="margin-bottom: 6px; color: var(--ink-400); font-size: 13px;">
            保留最近
            <el-input-number
              v-model="clearOpts.keepHours"
              :min="0"
              :max="168"
              :step="1"
              size="small"
              style="width: 110px; margin: 0 6px;"
            />
            小时的日志(便于排查当前问题;填 0 则全部清空)
          </div>
        </div>
        <el-alert
          v-if="clearOpts.clearClient"
          type="warning"
          :closable="false"
          title="若客户端当前离线,清空指令将无法送达,仅会清空服务端副本。"
        />
      </div>
      <template #footer>
        <el-button @click="clearDialogVisible = false">取消</el-button>
        <el-button type="danger" :loading="clearSubmitting" @click="confirmClear">
          确认清空
        </el-button>
      </template>
    </el-dialog>

    <!-- 客户端日志有效期对话框 -->
    <el-dialog
      v-model="retentionDialogVisible"
      title="客户端日志有效期"
      width="460px"
      align-center
      @open="onRetentionDialogOpen"
    >
      <div style="display: flex; flex-direction: column; gap: 12px;">
        <div style="color: var(--ink-400); font-size: 13px;">
          设置客户端本地日志保留天数,超过该天数的历史日志由客户端后台自动清理。
          判定依据为日志内容中的时间戳,而非文件修改时间。
        </div>
        <div style="display: flex; align-items: center; gap: 8px;">
          <span>保留</span>
          <el-input-number
            v-model="retentionDays"
            :min="1"
            :max="365"
            :step="1"
            style="width: 140px;"
          />
          <span>天(默认 30 天)</span>
        </div>
        <el-alert
          type="info"
          :closable="false"
          title="保存后会立即向所有在线设备下发新值;离线设备将在下次连接时同步。"
        />
      </div>
      <template #footer>
        <el-button @click="retentionDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="retentionSaving" @click="confirmRetention">
          保存
        </el-button>
      </template>
    </el-dialog>

    <div class="main-content">
      <!-- 左侧文件列表 -->
      <UiCard class="file-panel">
        <template #header>
          <div class="panel-header">
            <span>日志文件</span>
            <el-tag size="small" type="info">{{ files.length }}</el-tag>
          </div>
        </template>

        <el-input v-model="filenameSearch" placeholder="搜索日志文件名" clearable :prefix-icon="Search" />
        <div v-if="filenameSearch && !filteredFiles.length && !loadingFiles" class="empty-placeholder">
          <el-empty description="没有匹配的日志文件" :image-size="60" />
        </div>
        <div v-if="loadingFiles" class="loading-placeholder">
          <el-icon class="is-loading"><Loading /></el-icon>
          加载中...
        </div>

        <div v-else-if="files.length === 0 && !tailing" class="empty-placeholder">
          <el-empty description="暂无日志文件" :image-size="60" />
        </div>

        <div v-else class="file-list">
          <!-- 实时日志入口 -->
          <div v-if="tailing" class="file-group">
            <div class="file-group-title">实时日志</div>
            <div
              class="file-item"
              :class="{ active: viewMode === 'tail' }"
              @click="switchToTailView"
            >
              <div class="file-name">
                <el-icon class="is-loading" :size="12" style="margin-right: 4px"><Loading /></el-icon>
                LIVE Stream
              </div>
              <div class="file-meta">
                <span>{{ tailLineCount }} 行</span>
              </div>
            </div>
          </div>

          <div
            v-for="(group, cat) in groupedFiles"
            :key="cat"
            class="file-group"
          >
            <div class="file-group-title">{{ group.label }}</div>
            <div
              v-for="f in group.files"
              :key="`${f.category}/${f.filename}`"
              class="file-item"
              :class="{ active: viewMode === 'file' && isActiveFile(f) }"
              @click="openFile(f)"
            >
              <div class="file-name" :title="f.filename">{{ f.filename }}</div>
              <div class="file-meta">
                <span>{{ formatSize(f.size) }}</span>
                <span>{{ formatTime(f.modified_at) }}</span>
              </div>
              <el-icon class="file-delete" @click.stop="doDeleteFile(f)"><Close /></el-icon>
            </div>
          </div>
        </div>
      </UiCard>

      <!-- 右侧日志查看器 -->
      <UiCard class="viewer-panel">
        <template #header>
          <div class="panel-header">
            <div class="viewer-title-row">
              <div class="viewer-title">
                <template v-if="viewMode === 'tail'">
                  <el-icon class="is-loading" style="margin-right: 4px"><Loading /></el-icon>
                  实时日志 · {{ selectedDeviceId }}
                </template>
                <template v-else-if="activeFile">
                  {{ activeFile.category_label }} / {{ activeFile.filename }}
                </template>
                <span v-else class="text-muted">选择日志文件查看</span>
              </div>
              <UiButton
                v-if="isMobile && ((viewMode === 'file' && activeFile) || viewMode === 'tail')"
                size="sm"
                @click="mobileViewerControlsOpen = !mobileViewerControlsOpen"
              >
                {{ mobileViewerControlsOpen ? '收起筛选 ▲' : '搜索 / 筛选 ▼' }}
              </UiButton>
            </div>
            <div v-if="viewMode === 'file' && activeFile && (!isMobile || mobileViewerControlsOpen)" class="viewer-actions">
              <el-input
                v-model="searchText"
                placeholder="搜索关键词..."
                clearable
                size="small"
                :style="{ width: isMobile ? '100%' : '220px' }"
                @keyup.enter="doSearch"
                @clear="doSearch"
              >
                <template #prefix>
                  <el-icon><Search /></el-icon>
                </template>
              </el-input>
              <el-button size="small" @click="doSearch" :loading="loadingContent">搜索</el-button>
              <el-divider v-if="!isMobile" direction="vertical" />
              <el-button-group size="small" class="viewer-pager-group">
                <el-button :disabled="contentOffset === 0" @click="goFirstPage">
                  <el-icon><DArrowLeft /></el-icon>
                </el-button>
                <el-button :disabled="contentOffset === 0" @click="goPrevPage">上页</el-button>
                <el-button :disabled="!hasNextPage" @click="goNextPage">下页</el-button>
                <el-button @click="goLastPage">
                  <el-icon><DArrowRight /></el-icon>
                </el-button>
              </el-button-group>
              <el-select v-model="pageSize" size="small" :style="{ width: isMobile ? '100%' : '100px' }" @change="doLoadContent">
                <el-option :value="500" label="500 行" />
                <el-option :value="1000" label="1000 行" />
                <el-option :value="2000" label="2000 行" />
                <el-option :value="5000" label="5000 行" />
              </el-select>
              <el-tag size="small" type="info">
                {{ contentOffset + 1 }}–{{ contentOffset + lines.length }} / {{ matchedLines }}
              </el-tag>
              <el-checkbox v-model="wordWrap" size="small">自动换行</el-checkbox>
            </div>
            <div v-if="viewMode === 'tail' && (!isMobile || mobileViewerControlsOpen)" class="viewer-actions">
              <el-input
                v-model="tailFilter"
                placeholder="过滤关键词..."
                clearable
                size="small"
                :style="{ width: isMobile ? '100%' : '200px' }"
              >
                <template #prefix>
                  <el-icon><Search /></el-icon>
                </template>
              </el-input>
              <el-select v-model="tailLevelFilter" size="small" :style="{ width: isMobile ? '100%' : '110px' }" clearable placeholder="级别过滤">
                <el-option label="全部" value="" />
                <el-option label="ERROR" value="error" />
                <el-option label="WARNING" value="warning" />
                <el-option label="INFO" value="info" />
                <el-option label="DEBUG" value="debug" />
              </el-select>
              <el-checkbox v-model="wordWrap" size="small">自动换行</el-checkbox>
              <el-button size="small" @click="clearTailLines">清屏</el-button>
              <el-tag size="small" type="info">{{ filteredTailLines.length }} 行</el-tag>
            </div>
          </div>
        </template>

        <!-- 空状态 -->
        <div v-if="viewMode === 'none'" class="empty-viewer">
          <el-empty description="请选择左侧日志文件查看内容" :image-size="80" />
        </div>

        <!-- 文件内容加载中 -->
        <div v-else-if="viewMode === 'file' && loadingContent" class="loading-placeholder">
          <el-icon class="is-loading" :size="24"><Loading /></el-icon>
          加载中...
        </div>

        <!-- 文件内容查看器 -->
        <div
          v-else-if="viewMode === 'file'"
          ref="logContainerRef"
          class="log-container"
          :class="{ 'word-wrap': wordWrap }"
          @copy="onLogCopy"
        >
          <table class="log-table">
            <tbody>
              <tr
                v-for="line in lines"
                :key="line.no"
                class="log-line"
                :class="getLineClass(line.text)"
              >
                <td class="line-no" :data-line="line.no" @click="copyLine(line)"></td>
                <td class="line-text" v-html="highlightLine(line.text, searchText)"></td>
              </tr>
            </tbody>
          </table>
          <div v-if="lines.length === 0" class="no-match">
            无匹配内容
          </div>
        </div>

        <!-- 实时日志查看器 -->
        <div
          v-else-if="viewMode === 'tail'"
          ref="tailContainerRef"
          class="log-container"
          :class="{ 'word-wrap': wordWrap }"
          @copy="onLogCopy"
        >
          <table class="log-table">
            <tbody>
              <tr
                v-for="(line, idx) in filteredTailLines"
                :key="idx"
                class="log-line"
                :class="getLineClass(line.text)"
              >
                <td class="line-no line-no-tail">
                  <span class="tail-cat">{{ line.cat }}</span>
                </td>
                <td class="line-text" v-html="highlightLine(line.text, tailFilter)"></td>
              </tr>
            </tbody>
          </table>
          <div v-if="filteredTailLines.length === 0" class="no-match">
            等待日志数据...
          </div>
        </div>
      </UiCard>
    </div>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'ClientLogs' })
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Upload, Refresh, Delete, Close, Search, Loading,
  DArrowLeft, DArrowRight, VideoPlay, VideoPause, Timer,
} from '@element-plus/icons-vue'
import UiCard from '@/components/ui/UiCard.vue'
import UiButton from '@/components/ui/UiButton.vue'
import { UiProgressBar } from '@/components/ui'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import { createWsTicket } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'
import { useDevicesStore } from '@/stores/devices'
import { createLatestRequest } from '@/utils/latestRequest'
import { useIsMobile } from '@/utils/responsive'
import { deviceDisplayName } from '@/api/devices'
import {
  fetchClientLogs,
  getFetchLogTask,
  exportDeviceLogs,
  listLogDevices,
  listLogFiles,
  readLogContent,
  deleteLogFiles,
  deleteDeviceLogs,
  getRetention,
  setRetention,
  startTail,
  stopTail,
  LOG_CATEGORIES,
  type LogDeviceInfo,
  type LogFileInfo,
  type LogLine,
} from '@/api/clientlogs'

const authStore = useAuthStore()
const devicesStore = useDevicesStore()
const isMobile = useIsMobile(900)
const mobileFiltersOpen = ref(false)
const mobileViewerControlsOpen = ref(false)
const allDevices = computed(() => devicesStore.devices)

// === 上传统计 ===
const logDevices = ref<LogDeviceInfo[]>([])

const totalFileCount = computed(() => logDevices.value.reduce((s, d) => s + d.file_count, 0))
const totalLogSize = computed(() => logDevices.value.reduce((s, d) => s + d.total_size, 0))
const selectedDeviceStats = computed(() =>
  logDevices.value.find(d => d.device_id === selectedDeviceId.value) || null
)

const statsGuard = createLatestRequest()
const filesGuard = createLatestRequest()
const contentGuard = createLatestRequest()

async function refreshLogDeviceStats() {
  const token = statsGuard.next()
  try {
    const res = await listLogDevices()
    if (!statsGuard.isCurrent(token)) return
    logDevices.value = res.ok ? (res.devices || []) : []
  } catch {
    if (!statsGuard.isCurrent(token)) return
    logDevices.value = []
  }
}

// === 视图模式 ===
type ViewMode = 'none' | 'file' | 'tail'
const viewMode = ref<ViewMode>('none')

// === 状态 ===
const selectedDeviceId = ref('')
const fetchCategories = ref<string[]>([])
const fetching = ref(false)
const exporting = ref(false)
const filenameSearch = ref('')
const fetchMessage = ref('')
const fetchReceived = ref(0)
const fetchTotal = ref(0)
const fetchSpeed = ref(0)
const fetchPercent = computed(() => fetchTotal.value ? Math.min(99, Math.round(fetchReceived.value / fetchTotal.value * 100)) : 0)
let disposed = false
const filteredFiles = computed(() => files.value.filter(f => f.filename.toLowerCase().includes(filenameSearch.value.trim().toLowerCase())))
const loadingFiles = ref(false)
const loadingContent = ref(false)
const files = ref<LogFileInfo[]>([])
const activeFile = ref<LogFileInfo | null>(null)
const lines = ref<LogLine[]>([])
const searchText = ref('')
const contentOffset = ref(0)
const pageSize = ref(2000)
const totalLines = ref(0)
const matchedLines = ref(0)
const wordWrap = ref(false)
const logContainerRef = ref<HTMLElement | null>(null)

// === 实时 tail 状态 ===
const tailing = ref(false)
const tailStarting = ref(false)
const tailFilter = ref('')
const tailLevelFilter = ref('')
const tailContainerRef = ref<HTMLElement | null>(null)

interface TailLine {
  cat: string
  text: string
}
const tailLines = ref<TailLine[]>([])
const tailLineCount = ref(0)
const _TAIL_MAX_LINES = 5000
let tailWs: WebSocket | null = null

// === 文件分组 ===
const groupedFiles = computed(() => {
  const groups: Record<string, { label: string; files: LogFileInfo[] }> = {}
  for (const f of filteredFiles.value) {
    if (!groups[f.category]) {
      groups[f.category] = {
        label: f.category_label || f.category,
        files: [],
      }
    }
    groups[f.category].files.push(f)
  }
  return groups
})

const hasNextPage = computed(() => {
  return contentOffset.value + lines.value.length < matchedLines.value
})

const filteredTailLines = computed(() => {
  let result = tailLines.value
  if (tailLevelFilter.value) {
    const level = tailLevelFilter.value.toUpperCase()
    result = result.filter(l => {
      const upper = l.text.toUpperCase()
      if (level === 'ERROR') return upper.includes(' ERROR ') || upper.includes('[ERROR]') || upper.startsWith('ERROR ')
      if (level === 'WARNING') return upper.includes(' WARNING ') || upper.includes('[WARNING]') || upper.includes(' WARN ') || upper.includes('[WARN]')
      if (level === 'INFO') return upper.includes(' INFO ') || upper.includes('[INFO]')
      if (level === 'DEBUG') return upper.includes(' DEBUG ') || upper.includes('[DEBUG]')
      return true
    })
  }
  if (tailFilter.value) {
    const kw = tailFilter.value.toLowerCase()
    result = result.filter(l => l.text.toLowerCase().includes(kw))
  }
  return result
})

// === 方法 ===

function isActiveFile(f: LogFileInfo) {
  return activeFile.value?.category === f.category && activeFile.value?.filename === f.filename
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function formatTime(ts: number): string {
  if (!ts) return ''
  const d = new Date(ts * 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function onDeviceChange() {
  filesGuard.invalidate()
  contentGuard.invalidate()
  loadingFiles.value = false
  loadingContent.value = false
  filenameSearch.value = ''
  fetchMessage.value = ''
  // 停止正在进行的 tail
  if (tailing.value) {
    doStopTail()
  }
  activeFile.value = null
  lines.value = []
  files.value = []
  viewMode.value = 'none'
  if (selectedDeviceId.value) {
    refreshFileList()
  }
}

async function doExportLogs() {
  const deviceId = selectedDeviceId.value
  if (!deviceId) return
  exporting.value = true
  try {
    const blob = await exportDeviceLogs(deviceId)
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `logs-${deviceId}.zip`
    a.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (e: any) {
    ElMessage.error(e.message || '日志导出失败')
  } finally {
    exporting.value = false
  }
}

async function doFetchLogs() {
  if (!selectedDeviceId.value || fetching.value) return
  const deviceId = selectedDeviceId.value
  fetching.value = true
  fetchMessage.value = '正在等待客户端收集日志…'
  fetchReceived.value = fetchTotal.value = fetchSpeed.value = 0
  let previousBytes = 0
  let previousTime = performance.now()
  try {
    const res = await fetchClientLogs({
      device_ids: [deviceId],
      categories: fetchCategories.value.length > 0 ? fetchCategories.value : undefined,
    })
    while (!disposed) {
      const task = await getFetchLogTask(res.task_id)
      if (disposed) return
      const progress = task.progress[deviceId]
      if (progress) {
        const now = performance.now()
        fetchReceived.value = progress.received_bytes
        fetchTotal.value = progress.total_bytes
        fetchSpeed.value = Math.max(0, progress.received_bytes - previousBytes) * 1000 / Math.max(1, now - previousTime)
        previousBytes = progress.received_bytes
        previousTime = now
        fetchMessage.value = `正在获取 ${progress.file_index}/${progress.file_count}：${progress.filename}`
      }
      if (task.status !== 'running') {
        const result = task.results[deviceId]
        fetchMessage.value = task.status === 'completed'
          ? `日志获取完成，共 ${result?.uploaded ?? 0} 个文件`
          : `日志获取未完成：${result?.error || result?.errors?.join('；') || '设备离线或传输超时'}`
        if (task.status === 'completed') ElMessage.success(fetchMessage.value)
        else ElMessage.warning(fetchMessage.value)
        await Promise.all([refreshFileList(), refreshLogDeviceStats()])
        break
      }
      await new Promise(resolve => window.setTimeout(resolve, 1000))
    }
  } catch (e: any) {
    fetchMessage.value = e.message || '获取进度失败，请刷新列表检查已获取的日志'
    if (!disposed) ElMessage.error(fetchMessage.value)
  } finally {
    fetching.value = false
  }
}

async function refreshFileList() {
  const deviceId = selectedDeviceId.value
  if (!deviceId) {
    filesGuard.invalidate()
    loadingFiles.value = false
    files.value = []
    return
  }
  const token = filesGuard.next()
  loadingFiles.value = true
  try {
    const res = await listLogFiles(deviceId)
    if (!filesGuard.isCurrent(token)) return
    files.value = res.ok ? (res.files || []) : []
  } catch {
    if (!filesGuard.isCurrent(token)) return
    files.value = []
  } finally {
    if (filesGuard.isCurrent(token)) loadingFiles.value = false
  }
}

async function openFile(f: LogFileInfo) {
  activeFile.value = f
  viewMode.value = 'file'
  searchText.value = ''
  // 首次打开：先获取总行数，然后跳到最后一页
  await doLoadContentLastPage()
}

async function doLoadContentLastPage() {
  if (!activeFile.value || !selectedDeviceId.value) {
    contentGuard.invalidate()
    loadingContent.value = false
    return
  }
  const token = contentGuard.next()
  const deviceId = selectedDeviceId.value
  const category = activeFile.value.category
  const filename = activeFile.value.filename
  loadingContent.value = true
  try {
    // 先请求 offset=0, limit=1 获取总行数
    const meta = await readLogContent({
      device_id: deviceId,
      category,
      filename,
      offset: 0,
      limit: 1,
      search: '',
    })
    if (!contentGuard.isCurrent(token)) return
    totalLines.value = meta.total_lines || 0
    matchedLines.value = meta.matched_lines || 0

    // 跳到最后一页
    const lastOffset = Math.max(0, matchedLines.value - pageSize.value)
    contentOffset.value = lastOffset

    // 加载最后一页内容
    const res = await readLogContent({
      device_id: deviceId,
      category,
      filename,
      offset: lastOffset,
      limit: pageSize.value,
      search: '',
    })
    if (!contentGuard.isCurrent(token)) return
    lines.value = res.lines || []
    totalLines.value = res.total_lines || 0
    matchedLines.value = res.matched_lines || 0

    // 先关闭 loading，让 log-container 进入 DOM
    loadingContent.value = false
    await nextTick()
    await nextTick()
    if (!contentGuard.isCurrent(token)) return
    scrollToBottom(logContainerRef.value)
  } catch (e: any) {
    if (!contentGuard.isCurrent(token)) return
    ElMessage.error(e.message || '读取失败')
    lines.value = []
    loadingContent.value = false
  }
}

async function doSearch() {
  contentOffset.value = 0
  await doLoadContent()
}

async function doLoadContent() {
  if (!activeFile.value || !selectedDeviceId.value) {
    contentGuard.invalidate()
    loadingContent.value = false
    return
  }
  const token = contentGuard.next()
  const deviceId = selectedDeviceId.value
  const category = activeFile.value.category
  const filename = activeFile.value.filename
  loadingContent.value = true
  try {
    const res = await readLogContent({
      device_id: deviceId,
      category,
      filename,
      offset: contentOffset.value,
      limit: pageSize.value,
      search: searchText.value,
    })
    if (!contentGuard.isCurrent(token)) return
    lines.value = res.lines || []
    totalLines.value = res.total_lines || 0
    matchedLines.value = res.matched_lines || 0

    await nextTick()
    if (!contentGuard.isCurrent(token)) return
    if (logContainerRef.value) {
      logContainerRef.value.scrollTop = 0
    }
  } catch (e: any) {
    if (!contentGuard.isCurrent(token)) return
    ElMessage.error(e.message || '读取失败')
    lines.value = []
  } finally {
    if (contentGuard.isCurrent(token)) loadingContent.value = false
  }
}

function goFirstPage() {
  contentOffset.value = 0
  doLoadContent()
}

function goPrevPage() {
  contentOffset.value = Math.max(0, contentOffset.value - pageSize.value)
  doLoadContent()
}

function goNextPage() {
  contentOffset.value = contentOffset.value + pageSize.value
  doLoadContent()
}

function goLastPage() {
  const last = Math.max(0, matchedLines.value - pageSize.value)
  contentOffset.value = last
  doLoadContent()
}

async function doDeleteFile(f: LogFileInfo) {
  try {
    await ElMessageBox.confirm(`确认删除 ${f.filename}？`, '删除日志', { type: 'warning' })
  } catch {
    return
  }
  try {
    await deleteLogFiles({
      device_id: selectedDeviceId.value,
      filenames: [`${f.category}/${f.filename}`],
    })
    ElMessage.success('已删除')
    if (isActiveFile(f)) {
      activeFile.value = null
      lines.value = []
      viewMode.value = tailing.value ? 'tail' : 'none'
    }
    refreshFileList()
    refreshLogDeviceStats()
  } catch (e: any) {
    ElMessage.error(e.message || '删除失败')
  }
}

// === 清空日志对话框 ===
const clearDialogVisible = ref(false)
const clearSubmitting = ref(false)
const clearOpts = ref({
  clearClient: false,
  keepHours: 1,
})

function openClearDialog() {
  if (!selectedDeviceId.value) return
  clearOpts.value = { clearClient: false, keepHours: 1 }
  clearDialogVisible.value = true
}

async function confirmClear() {
  if (!selectedDeviceId.value) return
  clearSubmitting.value = true
  try {
    const res = await deleteDeviceLogs(selectedDeviceId.value, {
      clear_client: clearOpts.value.clearClient,
      keep_recent_hours: clearOpts.value.keepHours,
    })
    if (clearOpts.value.clearClient) {
      const cr = res.client_result
      if (cr?.ok) {
        const deleted = cr.deleted?.length ?? 0
        const rewritten = cr.rewritten?.length ?? 0
        ElMessage.success(`已清空:服务端副本 + 客户端 ${deleted + rewritten} 个日志文件`)
      } else if (cr) {
        ElMessage.warning(`服务端已清空;客户端未响应:${cr.error || '设备可能离线'}`)
      } else {
        ElMessage.success('服务端已清空(客户端清空指令未执行)')
      }
    } else {
      ElMessage.success('已清空该设备的服务端日志')
    }
    files.value = []
    activeFile.value = null
    lines.value = []
    viewMode.value = tailing.value ? 'tail' : 'none'
    clearDialogVisible.value = false
    refreshLogDeviceStats()
  } catch (e: any) {
    ElMessage.error(e.message || '删除失败')
  } finally {
    clearSubmitting.value = false
  }
}

// === 有效期对话框 ===
const retentionDialogVisible = ref(false)
const retentionSaving = ref(false)
const retentionDays = ref(30)

async function openRetentionDialog() {
  retentionDialogVisible.value = true
}

async function onRetentionDialogOpen() {
  try {
    const res = await getRetention()
    if (res.ok) {
      retentionDays.value = res.retention_days || 30
    }
  } catch {
    // 失败时保留当前显示值
  }
}

async function confirmRetention() {
  retentionSaving.value = true
  try {
    const res = await setRetention(retentionDays.value)
    if (res.ok) {
      const bc = res.broadcast
      if (bc && bc.total_online > 0) {
        ElMessage.success(`已保存;向 ${bc.delivered}/${bc.total_online} 台在线设备下发`)
      } else {
        ElMessage.success('已保存;下次设备连接时生效')
      }
      retentionDialogVisible.value = false
    } else {
      ElMessage.error('保存失败')
    }
  } catch (e: any) {
    ElMessage.error(e.message || '保存失败')
  } finally {
    retentionSaving.value = false
  }
}

function copyLine(line: LogLine) {
  navigator.clipboard?.writeText(line.text).then(() => {
    ElMessage({ message: `已复制第 ${line.no} 行`, type: 'success', duration: 1200 })
  })
}

function scrollToBottom(el: HTMLElement | null) {
  if (el) {
    el.scrollTop = el.scrollHeight
  }
}

function onLogCopy(e: ClipboardEvent) {
  // 从选区中提取纯文本内容，排除行号列
  const sel = window.getSelection()
  if (!sel || sel.rangeCount === 0) return

  const container = e.currentTarget as HTMLElement
  if (!container) return

  // 遍历选区内所有 .line-text 单元格，拼接纯文本
  const rows = container.querySelectorAll('tr.log-line')
  const textParts: string[] = []
  for (const row of rows) {
    if (!sel.containsNode(row, true)) continue
    const textCell = row.querySelector('.line-text')
    if (textCell) {
      textParts.push(textCell.textContent || '')
    }
  }
  if (textParts.length > 0) {
    e.preventDefault()
    e.clipboardData?.setData('text/plain', textParts.join('\n'))
  }
}

// === 实时 tail ===

async function toggleTail() {
  if (tailing.value) {
    await doStopTail()
  } else {
    await doStartTail()
  }
}

async function doStartTail() {
  if (!selectedDeviceId.value) return
  tailStarting.value = true
  try {
    const res = await startTail({
      device_id: selectedDeviceId.value,
      categories: fetchCategories.value.length > 0 ? fetchCategories.value : undefined,
      interval: 2.0,
    })
    if (res.ok) {
      tailing.value = true
      tailLines.value = []
      tailLineCount.value = 0
      viewMode.value = 'tail'
      connectTailWebSocket()
      ElMessage.success('实时日志已开启')
    } else {
      ElMessage.warning(res.error || '启动失败')
    }
  } catch (e: any) {
    ElMessage.error(e.message || '启动失败')
  } finally {
    tailStarting.value = false
  }
}

async function doStopTail() {
  if (!selectedDeviceId.value) return
  try {
    await stopTail(selectedDeviceId.value)
  } catch {
    // ignore
  }
  tailing.value = false
  disconnectTailWebSocket()
  if (viewMode.value === 'tail') {
    viewMode.value = activeFile.value ? 'file' : 'none'
  }
  ElMessage.info('实时日志已停止')
}

function switchToTailView() {
  viewMode.value = 'tail'
  nextTick(() => scrollToBottom(tailContainerRef.value))
}

function clearTailLines() {
  tailLines.value = []
}

async function connectTailWebSocket() {
  if (tailWs) {
    disconnectTailWebSocket()
  }
  if (!authStore.token) return

  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  let ticket = ''
  try {
    ticket = await createWsTicket('admin_ws')
  } catch {
    if (tailing.value) {
      setTimeout(() => {
        if (tailing.value) connectTailWebSocket()
      }, 3000)
    }
    return
  }
  const wsUrl = `${protocol}//${window.location.host}/ws/admin?ticket=${encodeURIComponent(ticket)}`

  tailWs = new WebSocket(wsUrl)

  tailWs.onmessage = (event) => {
    try {
      const msg = JSON.parse(event.data)
      if (msg.type === 'clientlogs_tail' && msg.device_id === selectedDeviceId.value) {
        const category = msg.category || ''
        const newLines: string[] = msg.lines || []
        const catLabel = LOG_CATEGORIES[category] || category
        const shortCat = catLabel.replace(/日志$/, '')

        for (const text of newLines) {
          tailLines.value.push({ cat: shortCat, text })
          tailLineCount.value++
        }

        // 限制缓冲区大小
        if (tailLines.value.length > _TAIL_MAX_LINES) {
          tailLines.value = tailLines.value.slice(-_TAIL_MAX_LINES)
        }

        // 自动滚底
        if (viewMode.value === 'tail') {
          nextTick(() => scrollToBottom(tailContainerRef.value))
        }
      }
    } catch {
      // ignore parse errors
    }
  }

  tailWs.onclose = () => {
    // 如果还在 tailing 状态，尝试重连
    if (tailing.value) {
      setTimeout(() => {
        if (tailing.value) connectTailWebSocket()
      }, 3000)
    }
  }

  tailWs.onerror = () => {
    // onclose will handle reconnection
  }
}

function disconnectTailWebSocket() {
  if (tailWs) {
    try { tailWs.close() } catch { /* ignore */ }
    tailWs = null
  }
}

// === 日志高亮 ===

function getLineClass(text: string): string {
  const upper = text.toUpperCase()
  if (upper.includes(' ERROR ') || upper.includes('[ERROR]') || upper.startsWith('ERROR '))
    return 'log-error'
  if (upper.includes(' WARNING ') || upper.includes('[WARNING]') || upper.includes(' WARN ') || upper.includes('[WARN]'))
    return 'log-warning'
  if (upper.includes(' DEBUG ') || upper.includes('[DEBUG]'))
    return 'log-debug'
  if (upper.includes(' CRITICAL ') || upper.includes('[CRITICAL]') || upper.includes('FATAL'))
    return 'log-critical'
  return ''
}

function escapeHtml(str: string): string {
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function highlightLine(text: string, keyword: string): string {
  let html = escapeHtml(text)
  if (keyword) {
    const escaped = keyword.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    const re = new RegExp(`(${escaped})`, 'gi')
    html = html.replace(re, '<mark class="search-hit">$1</mark>')
  }
  return html
}

// === 生命周期 ===

onMounted(() => {
  devicesStore.fetchDevices()
  refreshLogDeviceStats()
})

onBeforeUnmount(() => {
  disposed = true
  // 页面离开时停止 tail
  if (tailing.value && selectedDeviceId.value) {
    stopTail(selectedDeviceId.value).catch(() => {})
  }
  disconnectTailWebSocket()
})
</script>

<style scoped lang="scss">
.client-logs-page {
  display: flex;
  flex-direction: column;
  height: 100%;
  gap: 12px;
  padding: 0;
}

.action-bar {
  flex-shrink: 0;

  :deep(.ui-card__bd) {
    padding: 12px 16px;
  }
}

.stats-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}

.action-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.action-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.action-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.tail-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.main-content {
  flex: 1;
  display: flex;
  gap: 12px;
  min-height: 0;
}

.file-panel {
  width: 280px;
  min-width: 240px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;

  :deep(.ui-card__bd) {
    flex: 1;
    overflow-y: auto;
    padding: 0;
  }
}

.viewer-panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;

  :deep(.ui-card__hd) {
    padding: 8px 16px;
  }

  :deep(.ui-card__bd) {
    flex: 1;
    padding: 0;
    overflow: hidden;
    display: flex;
    flex-direction: column;
  }
}

.panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  flex-wrap: wrap;
}

.viewer-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
  flex: 1;
}

.viewer-title {
  font-weight: 500;
  font-size: 14px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
  display: flex;
  align-items: center;
}

.viewer-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  max-width: 100%;
  min-width: 0;
}

.viewer-pager-group {
  display: inline-flex;
  flex-wrap: wrap;
}

.text-muted {
  color: var(--text-muted, #999);
}

// === 文件列表 ===

.file-list {
  padding: 4px 0;
}

.file-group-title {
  padding: 8px 14px 4px;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-muted, #999);
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.file-item {
  padding: 8px 14px;
  cursor: pointer;
  position: relative;
  transition: background 0.15s;

  &:hover {
    background: var(--el-fill-color-light, #f5f7fa);
  }

  &.active {
    background: var(--el-color-primary-light-9, #ecf5ff);
    border-left: 3px solid var(--el-color-primary, #409eff);
    padding-left: 11px;
  }
}

.file-name {
  font-size: 13px;
  font-family: 'Cascadia Code', 'Fira Code', 'Consolas', monospace;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding-right: 20px;
  display: flex;
  align-items: center;
}

.file-meta {
  font-size: 11px;
  color: var(--text-muted, #999);
  margin-top: 2px;
  display: flex;
  gap: 12px;
}

.file-delete {
  position: absolute;
  right: 10px;
  top: 50%;
  transform: translateY(-50%);
  color: var(--el-color-danger, #f56c6c);
  font-size: 14px;
  opacity: 0;
  cursor: pointer;
  transition: opacity 0.15s;

  .file-item:hover & {
    opacity: 0.7;
  }

  &:hover {
    opacity: 1 !important;
  }
}

@media (hover: none), (max-width: 900px) {
  .file-delete {
    opacity: 0.8;
  }

  .file-name {
    padding-right: 26px;
  }
}

// === 日志查看器 ===

.empty-viewer, .loading-placeholder, .empty-placeholder {
  display: flex;
  align-items: center;
  justify-content: center;
  flex: 1;
  color: var(--text-muted, #999);
  gap: 8px;
  padding: 40px;
}

.log-container {
  flex: 1;
  overflow: auto;
  font-family: 'Cascadia Code', 'Fira Code', 'Consolas', 'Monaco', monospace;
  font-size: 12.5px;
  line-height: 1.55;
  background: var(--bg-code, #1e1e1e);
  color: var(--text-code, #d4d4d4);
}

.log-table {
  width: 100%;
  border-collapse: collapse;
  table-layout: fixed;
}

.log-line {
  &:hover {
    background: rgba(255, 255, 255, 0.04);
  }
}

.line-no {
  width: 60px;
  min-width: 60px;
  padding: 0 10px 0 12px;
  text-align: right;
  color: #6a737d;
  user-select: none;
  -webkit-user-select: none;
  cursor: pointer;
  vertical-align: top;
  white-space: nowrap;
  border-right: 1px solid rgba(255, 255, 255, 0.06);

  &::before {
    content: attr(data-line);
  }

  &:hover {
    color: #c9d1d9;
  }
}

.line-no-tail {
  width: 72px;
  min-width: 72px;
  text-align: center;
  cursor: default;
}

.tail-cat {
  font-size: 10px;
  opacity: 0.7;
  letter-spacing: 0.3px;
}

.line-text {
  padding: 0 16px 0 12px;
  white-space: pre;

  .word-wrap & {
    white-space: pre-wrap;
    word-break: break-all;
  }
}

// 日志级别着色
.log-error {
  background: rgba(248, 81, 73, 0.08);
  .line-text { color: #f85149; }
}

.log-warning {
  background: rgba(227, 179, 65, 0.06);
  .line-text { color: #e3b341; }
}

.log-debug {
  .line-text { color: #8b949e; }
}

.log-critical {
  background: rgba(248, 81, 73, 0.15);
  .line-text { color: #ff7b72; font-weight: 600; }
}

// 搜索高亮
:deep(.search-hit) {
  background: #e2c08d;
  color: #1e1e1e;
  padding: 1px 2px;
  border-radius: 2px;
}

.no-match {
  padding: 40px;
  text-align: center;
  color: #6a737d;
}

// === 亮色主题适配 ===
:root {
  --bg-code: #1e1e1e;
  --text-code: #d4d4d4;
}

[data-theme='light'] {
  .log-container {
    background: #fafbfc;
    color: #24292e;
  }

  .line-no {
    color: #959da5;
    border-right-color: #e1e4e8;

    &:hover { color: #24292e; }
  }

  .log-line:hover {
    background: rgba(0, 0, 0, 0.03);
  }

  .log-error {
    background: rgba(215, 58, 73, 0.06);
    .line-text { color: #cb2431; }
  }

  .log-warning {
    background: rgba(227, 179, 65, 0.06);
    .line-text { color: #b08800; }
  }

  .log-debug {
    .line-text { color: #6a737d; }
  }

  .log-critical {
    background: rgba(215, 58, 73, 0.12);
    .line-text { color: #cb2431; font-weight: 600; }
  }

  :deep(.search-hit) {
    background: #fff8c5;
    color: #24292e;
  }
}

@media (max-width: 900px) {
  .main-content {
    flex-direction: column;
  }

  .file-panel {
    width: 100%;
    min-width: 0;
    max-height: 220px;
  }

  .action-left {
    width: 100%;

    .el-select {
      flex: 1 1 100%;
      min-width: 0;
    }
  }

  .viewer-title-row {
    width: 100%;
    flex: 1 1 100%;
  }

  .viewer-actions {
    width: 100%;
  }
}
</style>

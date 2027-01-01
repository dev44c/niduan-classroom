<template>
  <div class="collect-page">
    <el-row :gutter="20">
      <el-col :xs="24" :lg="10">
        <UiCard class="collect-card">
          <template #header>
            <span>作业回收</span>
          </template>

          <div class="collect-form">
            <div class="form-section">
              <div class="section-title">1. 回收批次名</div>
              <CollectionNameInput
                v-model="store.collectCollection"
                :disabled="store.collectLoading"
              />
            </div>

            <div class="form-section">
              <div class="section-title">2. 选择目标设备</div>
              <DeviceSelector compact />
              <div v-if="selectedCount > 0" class="selected-hint">
                已选 {{ selectedCount }} 台设备
              </div>
              <div v-else class="selected-hint warning">
                请在上方选择设备
              </div>
            </div>

            <div class="form-section">
              <div class="section-title">3. 回收路径</div>
              <div class="source-dir-row">
                <el-select
                  v-model="store.collectSourceDir"
                  placeholder="默认（桌面）"
                  :disabled="store.collectLoading || hasSourcePaths"
                  clearable
                  style="flex: 1"
                >
                  <el-option
                    v-for="item in sourceDirOptions"
                    :key="item.value"
                    :label="item.label"
                    :value="item.value"
                  />
                </el-select>
                <UiButton
                  :disabled="store.collectLoading"
                  @click="showBrowseDialog = true"
                >
                  <template #icon><el-icon><FolderOpened /></el-icon></template>
                  远程浏览
                </UiButton>
              </div>
              <div v-if="hasSourcePaths" class="source-paths-info">
                <div class="source-paths-header">
                  <span>已通过远程浏览选定 {{ store.collectSourcePaths.length }} 个路径</span>
                  <el-button text type="danger" size="small" @click="clearSourcePaths">清除</el-button>
                </div>
                <div class="source-paths-list">
                  <el-tag
                    v-for="(p, idx) in store.collectSourcePaths.slice(0, 10)"
                    :key="idx"
                    size="small"
                    closable
                    @close="removeSourcePath(idx)"
                  >
                    {{ shortenPath(p) }}
                  </el-tag>
                  <el-tag v-if="store.collectSourcePaths.length > 10" size="small" type="info">
                    +{{ store.collectSourcePaths.length - 10 }} 更多
                  </el-tag>
                </div>
              </div>
              <div class="source-dir-hint">
                选择学生端的回收来源路径，或通过远程浏览直接选择文件/目录
              </div>
            </div>

            <div class="form-section">
              <div class="section-title">4. 回收范围</div>
              <ScopeSelector
                v-model:mode="store.collectScopeMode"
                v-model:single-path="store.collectScopePath"
                v-model:extensions="store.collectScopeExtensions"
                v-model:include-globs="store.collectScopeIncludeGlobs"
                v-model:exclude-globs="store.collectScopeExcludeGlobs"
                v-model:max-files="store.collectScopeMaxFiles"
                :disabled="store.collectLoading"
              />
            </div>

            <div class="form-actions">
              <UiButton
                variant="primary"
                :loading="store.collectLoading"
                :disabled="!canCollect"
                @click="handleCollect"
              >
                <template #icon><UiIcon name="download" /></template>
                开始回收
              </UiButton>
              <UiButton
                v-if="store.currentCollectTask"
                @click="store.resetCollect()"
              >
                重新设置
              </UiButton>
            </div>
          </div>
        </UiCard>
      </el-col>

      <el-col :xs="24" :lg="14">
        <!-- 上传进度实时显示 -->
        <UiCard v-if="store.collectLoading && hasUploadProgress" class="progress-card">
          <template #header>
            <div class="card-hd">
              <span>上传进度</span>
              <el-tag type="info" size="small">实时更新</el-tag>
            </div>
          </template>

          <div class="progress-list">
            <div
              v-for="deviceId in devicesStore.selectedIds"
              :key="deviceId"
              class="progress-item"
            >
              <div class="progress-header">
                <span class="device-name">{{ getDeviceName(deviceId) }}</span>
                <span class="progress-status" :class="getProgressStatusClass(deviceId)">
                  {{ getProgressStatusText(deviceId) }}
                </span>
              </div>
              <UiProgressBar
                :value="getProgressPercentage(deviceId)"
                :tone="getProgressTone(deviceId)"
                :stroke-width="8"
                show-text
              />
              <div v-if="getProgressError(deviceId)" class="progress-error">
                {{ getProgressError(deviceId) }}
              </div>
            </div>
          </div>
        </UiCard>

        <UiCard v-if="store.currentCollectTask" class="result-card">
          <template #header>
            <div class="card-hd">
              <span>回收结果</span>
              <UiButton
                v-if="store.currentCollectTask.status === 'done'"
                variant="primary"
                size="sm"
                @click="goToSubmissions"
              >
                查看回收记录
              </UiButton>
            </div>
          </template>

          <TransferResultCard
            :title="collectCardTitle"
            :subtitle="`批次：${store.currentCollectTask.collection}`"
            :status="collectCardStatus"
            :total="store.collectSummary.total"
            :ok-count="store.collectSummary.okCount"
            :fail-count="store.collectSummary.failCount"
            :result-rows="store.collectResultRows"
          />

          <div v-if="store.currentCollectTask.submissions_dir" class="submissions-dir">
            <el-icon><Folder /></el-icon>
            <span>服务端目录：{{ store.currentCollectTask.submissions_dir }}</span>
          </div>
        </UiCard>

        <UiCard v-else-if="!store.collectLoading" class="tips-card">
          <template #header>
            <span>使用说明</span>
          </template>

          <div class="tips-content">
            <div class="tip-item">
              <el-icon><Edit /></el-icon>
              <span>输入批次名（如 2026-03-25-作业1），或点击按钮自动生成</span>
            </div>
            <div class="tip-item">
              <el-icon><Monitor /></el-icon>
              <span>勾选要回收作业的设备</span>
            </div>
            <div class="tip-item">
              <el-icon><Setting /></el-icon>
              <span>可指定回收路径（桌面、文档等）或通过远程浏览选择具体文件</span>
            </div>
            <div class="tip-item">
              <el-icon><Download /></el-icon>
              <span>点击"开始回收"，系统将自动打包并上传学生作业</span>
            </div>
            <div class="tip-item">
              <el-icon><FolderOpened /></el-icon>
              <span>回收完成后，可在"回收记录"中查看和下载</span>
            </div>
          </div>
        </UiCard>
      </el-col>
    </el-row>

    <!-- 远程浏览对话框 -->
    <RemoteBrowseDialog
      v-model="showBrowseDialog"
      @confirm="handleBrowseConfirm"
    />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Download, Edit, Monitor, Setting, FolderOpened, Folder } from '@element-plus/icons-vue'
import { useFileTransferStore, type UploadProgress } from '@/stores/fileTransfer'
import { useDevicesStore } from '@/stores/devices'
import { extractApiErrorMessage } from '@/api/error'
import CollectionNameInput from '@/components/files/CollectionNameInput.vue'
import ScopeSelector from '@/components/files/ScopeSelector.vue'
import TransferResultCard from '@/components/files/TransferResultCard.vue'
import DeviceSelector from '@/components/common/DeviceSelector.vue'
import RemoteBrowseDialog from '@/components/files/RemoteBrowseDialog.vue'
import type { BrowseSelection } from '@/components/files/RemoteBrowseDialog.vue'
import UiCard from '@/components/ui/UiCard.vue'
import UiButton from '@/components/ui/UiButton.vue'
import UiIcon from '@/components/ui/UiIcon.vue'
import { UiProgressBar } from '@/components/ui'

const router = useRouter()
const store = useFileTransferStore()
const devicesStore = useDevicesStore()

const showBrowseDialog = ref(false)

const sourceDirOptions = [
  { label: '桌面', value: 'desktop' },
  { label: '文档', value: 'documents' },
  { label: '下载', value: 'downloads_system' },
  { label: 'D盘根目录', value: 'D:\\' },
]

const selectedCount = computed(() => devicesStore.selectedIds.length)
const hasSourcePaths = computed(() => store.collectSourcePaths.length > 0)

const collectCardTitle = computed(() => {
  if (store.currentCollectTask?.status === 'failed') return '回收失败'
  const s = store.collectSummary
  if (s.uploadingCount > 0) return '回收中'
  if (s.failCount > 0 && s.okCount > 0) return '部分回收成功'
  if (s.failCount > 0 && s.okCount === 0) return '回收失败'
  return '回收完成'
})

const collectCardStatus = computed<'loading' | 'done' | 'failed'>(() => {
  if (store.currentCollectTask?.status === 'failed') return 'failed'
  const s = store.collectSummary
  if (s.uploadingCount > 0) return 'loading'
  if (s.failCount > 0 && s.okCount === 0) return 'failed'
  return 'done'
})

function handleBrowseConfirm(selection: BrowseSelection) {
  if (selection.paths.length > 0) {
    // 选了具体文件/目录
    store.collectSourcePaths = selection.paths
    store.collectSourceDir = ''
  } else if (selection.currentDir) {
    // 选了当前目录作为回收源
    store.collectSourceDir = selection.currentDir
    store.collectSourcePaths = []
  }
}

function clearSourcePaths() {
  store.collectSourcePaths = []
}

function removeSourcePath(idx: number) {
  store.collectSourcePaths = store.collectSourcePaths.filter((_, i) => i !== idx)
}

function shortenPath(p: string): string {
  const normalized = p.replace(/\\/g, '/')
  if (normalized.length <= 40) return normalized
  const parts = normalized.split('/')
  if (parts.length <= 3) return normalized
  return parts[0] + '/.../' + parts.slice(-2).join('/')
}

const canCollect = computed(() => {
  const collection = store.collectCollection.trim()
  const scope = store.buildCollectScope()

  if (!collection || selectedCount.value === 0 || store.collectLoading) {
    return false
  }

  // 验证 scope
  if (scope.mode === 'single_file' && !scope.path?.trim()) {
    return false
  }
  if (scope.mode === 'extensions' && (!scope.extensions || scope.extensions.length === 0)) {
    return false
  }

  return true
})

// 上传进度相关
const hasUploadProgress = computed(() => store.uploadProgressMap.size > 0)

function getDeviceName(deviceId: string): string {
  const device = devicesStore.devices.find(d => d.id === deviceId)
  return device?.name || deviceId
}

function getProgress(deviceId: string): UploadProgress | null {
  return store.getDeviceUploadProgress(deviceId)
}

function getProgressPercentage(deviceId: string): number {
  const p = getProgress(deviceId)
  return p ? Math.min(100, Math.max(0, p.progress)) : 0
}

function getProgressTone(deviceId: string): 'brand' | 'good' | 'bad' {
  const p = getProgress(deviceId)
  if (!p) return 'brand'
  if (p.status === 'done') return 'good'
  if (p.status === 'failed') return 'bad'
  return 'brand'
}

function getProgressStatusClass(deviceId: string): string {
  const p = getProgress(deviceId)
  if (!p) return 'waiting'
  return p.status
}

function getProgressStatusText(deviceId: string): string {
  const p = getProgress(deviceId)
  if (!p) return '等待中...'
  switch (p.status) {
    case 'preparing': return '准备中...'
    case 'uploading': return `上传中 ${p.progress.toFixed(0)}%`
    case 'completing': return '完成中...'
    case 'done': return '已完成'
    case 'failed': return '上传失败'
    default: return p.status
  }
}

function getProgressError(deviceId: string): string {
  const p = getProgress(deviceId)
  return p?.error || ''
}

async function handleCollect() {
  if (!canCollect.value) return

  try {
    await store.collectHomework(devicesStore.selectedIds)
    const { okCount, failCount } = store.collectSummary
    if (failCount === 0) {
      ElMessage.success(`回收完成：成功 ${okCount} 台`)
    } else {
      ElMessage.warning(`回收完成：成功 ${okCount}，失败 ${failCount}`)
    }
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '回收失败'))
  }
}

function goToSubmissions() {
  const collection = store.currentCollectTask?.collection
  if (collection) {
    store.selectedCollection = collection
  }
  router.push('/files/submissions')
}

// 组件挂载时连接 WebSocket
onMounted(() => {
  store.connectWebSocket()
})

// 组件卸载时断开连接
onUnmounted(() => {
  store.disconnectWebSocket()
})
</script>

<style scoped lang="scss">
.collect-page {
  min-height: 400px;
}

.card-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
}

.collect-card,
.result-card,
.tips-card,
.progress-card {
  margin-bottom: 20px;
}

.collect-form {
  display: flex;
  flex-direction: column;
  gap: 24px;
}

.form-section {
  .section-title {
    font-size: 14px;
    font-weight: 500;
    color: var(--text-primary);
    margin-bottom: 12px;
  }
}

.source-dir-row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.source-dir-hint {
  margin-top: 6px;
  font-size: 12px;
  color: var(--text-secondary);
}

.source-paths-info {
  margin-top: 10px;
  padding: 10px 12px;
  background: var(--bg-muted);
  border-radius: 8px;

  .source-paths-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 8px;
    font-size: 13px;
    color: var(--text-primary);
    font-weight: 500;
  }

  .source-paths-list {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
}

.selected-hint {
  margin-top: 8px;
  font-size: 13px;
  color: var(--success);

  &.warning {
    color: var(--warning);
  }
}

.form-actions {
  display: flex;
  gap: 12px;
  padding-top: 8px;
}

.submissions-dir {
  margin-top: 16px;
  padding: 12px;
  background: var(--bg-muted);
  border-radius: 8px;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--text-muted);

  .el-icon {
    color: var(--accent);
  }
}

.tips-content {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.tip-item {
  display: flex;
  align-items: center;
  gap: 12px;
  color: var(--text-secondary);

  .el-icon {
    color: var(--accent);
    font-size: 18px;
  }
}

// 上传进度样式
.progress-card {
  border-color: var(--accent);
}

.progress-list {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-height: 400px;
  overflow-y: auto;
}

.progress-item {
  padding: 12px;
  background: var(--bg-muted);
  border-radius: 8px;
}

.progress-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}

.device-name {
  font-size: 14px;
  font-weight: 500;
  color: var(--text-primary);
}

.progress-status {
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 4px;

  &.waiting {
    background: var(--bg-dark);
    color: var(--text-muted);
  }

  &.preparing {
    background: rgba(var(--accent-rgb, 59, 130, 246), 0.12);
    color: var(--accent);
  }

  &.uploading {
    background: rgba(var(--accent-rgb, 59, 130, 246), 0.12);
    color: var(--accent);
  }

  &.completing {
    background: rgba(var(--success-rgb, 22, 163, 74), 0.12);
    color: var(--success);
  }

  &.done {
    background: rgba(var(--success-rgb, 22, 163, 74), 0.12);
    color: var(--success);
  }

  &.failed {
    background: rgba(var(--danger-rgb, 220, 38, 38), 0.12);
    color: var(--danger);
  }
}

.progress-error {
  margin-top: 8px;
  font-size: 12px;
  color: var(--danger);
}

@media (max-width: 900px) {
  .source-dir-row {
    flex-wrap: wrap;

    .el-select,
    .el-input {
      width: 100% !important;
      flex: 1 1 100% !important;
    }
  }

  .card-hd {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>

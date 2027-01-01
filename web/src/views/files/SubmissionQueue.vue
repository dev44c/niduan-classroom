<template>
  <div class="submission-queue-page">
    <UiCard>
      <template #header>
        <span class="card-hd-title">提交审批队列</span>
        <UiPill v-if="wsConnected" tone="good">
          <el-icon><Connection /></el-icon>
          实时
        </UiPill>
        <UiPill v-else tone="muted">
          <el-icon><Warning /></el-icon>
          离线
        </UiPill>
      </template>

      <!-- 工具栏 -->
      <UiToolbar>
        <template #search>
          <UiSearchInput v-model="keyword" placeholder="搜索设备/学生/文件名" />
        </template>
        <template #right>
          <UiButton @click="loadAll" :loading="loading">
            <template #icon><UiIcon name="refresh" /></template>
            刷新
          </UiButton>
          <UiButton variant="primary" @click="showStartSessionDialog">
            <template #icon><UiIcon name="plus" /></template>
            发起提交
          </UiButton>
        </template>
      </UiToolbar>

      <!-- 活跃会话 -->
      <div class="section" v-if="activeSessions.length > 0">
        <h4 class="section-title">进行中的会话 ({{ activeSessions.length }})</h4>
        <div v-if="isMobile" class="mobile-card-list">
          <MobileListCard
            v-for="row in activeSessions"
            :key="row.session_id"
            class="stack-actions-card"
          >
            <template #title>{{ row.title || '未命名' }}</template>
            <template #status>
              <el-tag size="small" type="success">进行中</el-tag>
            </template>
            <template #meta>
              <span>类型: {{ parseExtensions(row.allowed_extensions_json).join(', ') || '全部' }}</span>
              <span>上限: {{ formatLimit(row.max_file_bytes) }}</span>
              <span>设备: {{ parseDeviceIds(row.target_device_ids_json).length }} 个</span>
              <span>截止: {{ formatTime(row.expires_at) }}</span>
            </template>
            <template #actions>
              <el-popconfirm title="确定关闭此会话？学生端弹窗会自动关闭" @confirm="handleCloseSession(row.session_id)">
                <template #reference>
                  <el-button type="danger" plain size="small">关闭会话</el-button>
                </template>
              </el-popconfirm>
            </template>
          </MobileListCard>
        </div>
        <el-table v-else :data="activeSessions" stripe size="small">
          <el-table-column prop="title" label="标题" min-width="150">
            <template #default="{ row }">{{ row.title || '未命名' }}</template>
          </el-table-column>
          <el-table-column label="允许类型" width="160">
            <template #default="{ row }">
              {{ parseExtensions(row.allowed_extensions_json).join(', ') || '全部' }}
            </template>
          </el-table-column>
          <el-table-column label="单文件上限" width="110">
            <template #default="{ row }">{{ formatLimit(row.max_file_bytes) }}</template>
          </el-table-column>
          <el-table-column label="目标设备" width="100">
            <template #default="{ row }">
              {{ parseDeviceIds(row.target_device_ids_json).length }} 个
            </template>
          </el-table-column>
          <el-table-column prop="expires_at" label="截止时间" width="180">
            <template #default="{ row }">{{ formatTime(row.expires_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="100">
            <template #default="{ row }">
              <el-popconfirm title="确定关闭此会话？学生端弹窗会自动关闭" @confirm="handleCloseSession(row.session_id)">
                <template #reference>
                  <el-button text type="danger" size="small">关闭</el-button>
                </template>
              </el-popconfirm>
            </template>
          </el-table-column>
        </el-table>
      </div>

      <!-- 待审批列表 -->
      <div class="section">
        <div class="section-header">
          <h4 class="section-title">待审批提交 ({{ filteredPending.length }}/{{ pendingSubmissions.length }})</h4>
          <div v-if="selectedPendingIds.length > 0" class="batch-actions">
            已选 {{ selectedPendingIds.length }} 项
            <el-popconfirm
              :title="`删除 ${selectedPendingIds.length} 条提交？磁盘上的文件也会一并删除`"
              @confirm="handleBatchDelete(selectedPendingIds)"
            >
              <template #reference>
                <el-button size="small" type="danger" :icon="Delete">批量删除</el-button>
              </template>
            </el-popconfirm>
          </div>
        </div>
        <el-empty v-if="filteredPending.length === 0" description="暂无待审批的提交" />
        <div v-else-if="isMobile" v-loading="loading" class="mobile-card-list">
          <div class="mobile-select-bar">
            <el-checkbox
              :model-value="allPendingSelected"
              :indeterminate="selectedPendingRows.length > 0 && !allPendingSelected"
              @change="toggleAllPendingSelection"
            >
              全选待审批 ({{ filteredPending.length }})
            </el-checkbox>
          </div>
          <MobileListCard
            v-for="row in filteredPending"
            :key="row.id"
            class="stack-actions-card"
            :selectable="true"
            :selected="isPendingSelected(row)"
            @update:selected="(val: boolean) => togglePendingRow(row, val)"
          >
            <template #title>
              {{ row.student_name || row.device_name || row.device_id }}
            </template>
            <template #meta>
              <span v-if="row.student_name">{{ row.device_name || row.device_id }}</span>
              <span>{{ formatTime(row.created_at) }}</span>
            </template>
            <template #extra>
              <div class="files-preview">
                <span v-for="(file, idx) in parseFiles(row.files_json).slice(0, 3)" :key="idx" class="file-item">
                  {{ file.name }} <span class="muted">({{ formatSize(file.size) }})</span>
                </span>
                <span v-if="parseFiles(row.files_json).length > 3" class="more">
                  +{{ parseFiles(row.files_json).length - 3 }} 更多
                </span>
              </div>
            </template>
            <template #actions>
              <el-button type="success" size="small" @click="handleApprove(row.id)">批准</el-button>
              <el-button type="danger" size="small" @click="showRejectDialog(row)">拒绝</el-button>
              <el-popconfirm title="删除这条提交？" @confirm="handleBatchDelete([row.id])">
                <template #reference>
                  <el-button size="small" :icon="Delete" plain>删除</el-button>
                </template>
              </el-popconfirm>
            </template>
          </MobileListCard>
        </div>
        <el-table
          v-else
          :data="filteredPending"
          v-loading="loading"
          stripe
          @selection-change="(rows: FileSubmission[]) => selectedPendingRows = rows as FileSubmission[]"
        >
          <el-table-column type="selection" width="42" />
          <el-table-column label="学生 / 设备" min-width="160">
            <template #default="{ row }">
              <div class="student-cell">
                <span v-if="row.student_name" class="student-name">{{ row.student_name }}</span>
                <span class="device-name" :class="{ muted: !!row.student_name }">
                  {{ row.device_name || row.device_id }}
                </span>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="文件" min-width="220">
            <template #default="{ row }">
              <div class="files-preview">
                <span v-for="(file, idx) in parseFiles(row.files_json).slice(0, 3)" :key="idx" class="file-item">
                  {{ file.name }} <span class="muted">({{ formatSize(file.size) }})</span>
                </span>
                <span v-if="parseFiles(row.files_json).length > 3" class="more">
                  +{{ parseFiles(row.files_json).length - 3 }} 更多
                </span>
              </div>
            </template>
          </el-table-column>
          <el-table-column prop="created_at" label="提交时间" width="160">
            <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="210" fixed="right">
            <template #default="{ row }">
              <el-button type="success" size="small" @click="handleApprove(row.id)">批准</el-button>
              <el-button type="danger" size="small" @click="showRejectDialog(row)">拒绝</el-button>
              <el-popconfirm title="删除这条提交？" @confirm="handleBatchDelete([row.id])">
                <template #reference>
                  <el-button size="small" :icon="Delete" plain />
                </template>
              </el-popconfirm>
            </template>
          </el-table-column>
        </el-table>
      </div>

      <!-- 已上传 / 已批准的提交（按会话以文件夹形式分组） -->
      <div class="section">
        <div class="section-header">
          <h4 class="section-title">已上传的提交 ({{ filteredUploaded.length }}/{{ uploadedSubmissions.length }})</h4>
          <div v-if="selectedUploadedIds.length > 0" class="batch-actions">
            已选 {{ selectedUploadedIds.length }} 项
            <el-popconfirm
              :title="`删除 ${selectedUploadedIds.length} 条提交？磁盘上的文件也会一并删除`"
              @confirm="handleBatchDelete(selectedUploadedIds)"
            >
              <template #reference>
                <el-button size="small" type="danger" :icon="Delete">批量删除</el-button>
              </template>
            </el-popconfirm>
          </div>
        </div>
        <el-empty v-if="uploadedGroups.length === 0" description="暂无已上传的文件" />
        <el-collapse v-else v-model="expandedGroups">
          <el-collapse-item
            v-for="grp in uploadedGroups"
            :key="grp.session_id"
            :name="grp.session_id"
          >
            <template #title>
              <el-icon class="folder-icon"><Folder /></el-icon>
              <span class="folder-title">{{ grp.title || '未命名会话' }}</span>
              <el-tag size="small" type="info" effect="plain" style="margin-left: 8px">{{ grp.items.length }} 份</el-tag>
            </template>
            <div v-if="isMobile" class="mobile-card-list">
              <div class="mobile-select-bar">
                <el-checkbox
                  :model-value="isUploadedGroupAllSelected(grp)"
                  :indeterminate="isUploadedGroupIndeterminate(grp)"
                  @change="(val: unknown) => toggleUploadedGroupAll(grp, Boolean(val))"
                >
                  全选本组 ({{ grp.items.length }})
                </el-checkbox>
              </div>
              <MobileListCard
                v-for="row in grp.items"
                :key="row.id"
                class="stack-actions-card"
                :selectable="true"
                :selected="isUploadedSelected(grp.session_id, row)"
                @update:selected="(val: boolean) => toggleUploadedRow(grp.session_id, row, val)"
              >
                <template #title>
                  {{ row.student_name || row.device_name || row.device_id }}
                </template>
                <template #status>
                  <el-tag :type="getStatusType(row.status)" size="small">{{ getStatusText(row.status) }}</el-tag>
                </template>
                <template #meta>
                  <span v-if="row.student_name">{{ row.device_name || row.device_id }}</span>
                  <span>{{ formatTime(row.uploaded_at || row.approved_at) }}</span>
                </template>
                <template #extra>
                  <div class="files-preview">
                    <span v-for="(file, idx) in parseFiles(row.files_json)" :key="idx" class="file-item">
                      {{ file.name }} <span class="muted">({{ formatSize(file.size) }})</span>
                    </span>
                  </div>
                </template>
                <template #actions>
                  <el-button
                    v-if="row.status === 'uploaded'"
                    type="primary"
                    size="small"
                    :loading="downloadingIds.has(row.id)"
                    @click="handleDownload(row.id, row)"
                  >
                    {{ downloadingIds.has(row.id) ? '下载中' : '下载' }}
                  </el-button>
                  <span v-else-if="row.status === 'approved'" class="status-hint">等待上传...</span>
                  <el-popconfirm title="删除这条提交？" @confirm="handleBatchDelete([row.id])">
                    <template #reference>
                      <el-button size="small" :icon="Delete" plain>删除</el-button>
                    </template>
                  </el-popconfirm>
                </template>
              </MobileListCard>
            </div>
            <el-table
              v-else
              :data="grp.items"
              stripe
              size="small"
              @selection-change="(rows: FileSubmission[]) => onUploadedSelection(grp.session_id, rows as FileSubmission[])"
            >
              <el-table-column type="selection" width="42" />
              <el-table-column label="学生 / 设备" min-width="160">
                <template #default="{ row }">
                  <div class="student-cell">
                    <span v-if="row.student_name" class="student-name">{{ row.student_name }}</span>
                    <span class="device-name" :class="{ muted: !!row.student_name }">
                      {{ row.device_name || row.device_id }}
                    </span>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="文件" min-width="220">
                <template #default="{ row }">
                  <div class="files-preview">
                    <span v-for="(file, idx) in parseFiles(row.files_json)" :key="idx" class="file-item">
                      {{ file.name }} <span class="muted">({{ formatSize(file.size) }})</span>
                    </span>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="状态" width="100">
                <template #default="{ row }">
                  <el-tag :type="getStatusType(row.status)" size="small">{{ getStatusText(row.status) }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="uploaded_at" label="上传时间" width="160">
                <template #default="{ row }">{{ formatTime(row.uploaded_at || row.approved_at) }}</template>
              </el-table-column>
              <el-table-column label="操作" width="160" fixed="right">
                <template #default="{ row }">
                  <el-button
                    v-if="row.status === 'uploaded'"
                    type="primary"
                    size="small"
                    :loading="downloadingIds.has(row.id)"
                    @click="handleDownload(row.id, row)"
                  >
                    {{ downloadingIds.has(row.id) ? '下载中' : '下载' }}
                  </el-button>
                  <span v-else-if="row.status === 'approved'" class="status-hint">等待上传...</span>
                  <el-popconfirm title="删除这条提交？" @confirm="handleBatchDelete([row.id])">
                    <template #reference>
                      <el-button size="small" :icon="Delete" plain />
                    </template>
                  </el-popconfirm>
                </template>
              </el-table-column>
            </el-table>
          </el-collapse-item>
        </el-collapse>
      </div>
    </UiCard>

    <!-- 发起提交对话框 -->
    <el-dialog v-model="startSessionVisible" title="发起文件提交" width="min(500px, 94vw)">
      <el-form :model="sessionForm" :label-width="isMobile ? undefined : '100px'" :label-position="isMobile ? 'top' : 'right'">
        <el-form-item label="标题">
          <el-input v-model="sessionForm.title" placeholder="如：作业提交" />
        </el-form-item>
        <el-form-item label="允许扩展名">
          <el-select
            v-model="sessionForm.allowed_extensions"
            multiple
            filterable
            allow-create
            placeholder="留空表示允许全部"
            style="width: 100%"
          >
            <el-option label=".docx" value=".docx" />
            <el-option label=".pdf" value=".pdf" />
            <el-option label=".zip" value=".zip" />
            <el-option label=".rar" value=".rar" />
            <el-option label=".pptx" value=".pptx" />
            <el-option label=".xlsx" value=".xlsx" />
            <el-option label=".jpg" value=".jpg" />
            <el-option label=".png" value=".png" />
          </el-select>
        </el-form-item>
        <el-form-item label="最大文件数">
          <el-input-number v-model="sessionForm.max_files" :min="1" :max="100" />
        </el-form-item>
        <el-form-item label="单文件上限">
          <el-input-number v-model="sessionForm.max_file_mb" :min="0" :max="102400" :step="10" />
          <span style="margin-left: 8px; color: var(--ink-400)">MB（0 = 不限/用全局默认）</span>
        </el-form-item>
        <el-form-item label="目标设备">
          <el-select
            v-model="sessionForm.device_ids"
            multiple
            filterable
            placeholder="选择设备"
            style="width: 100%"
          >
            <DeviceOptions :devices="onlineDevices">
              <template #default="{ device }">
                <el-option
                  :label="deviceDisplayName(device)"
                  :value="device.id"
                />
              </template>
            </DeviceOptions>
          </el-select>
        </el-form-item>
        <el-form-item label="截止时间">
          <el-input-number v-model="sessionForm.expires_minutes" :min="5" :max="480" />
          <span style="margin-left: 8px">分钟后</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="startSessionVisible = false">取消</el-button>
        <el-button type="primary" @click="handleStartSession" :loading="loading">发起</el-button>
      </template>
    </el-dialog>

    <!-- 拒绝理由对话框 -->
    <el-dialog v-model="rejectVisible" title="拒绝提交" width="min(400px, 94vw)">
      <el-form :label-position="isMobile ? 'top' : 'right'">
        <el-form-item label="拒绝理由">
          <el-input v-model="rejectReason" type="textarea" :rows="3" placeholder="可选，填写拒绝原因" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="rejectVisible = false">取消</el-button>
        <el-button type="danger" @click="confirmReject" :loading="loading">确认拒绝</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted, onUnmounted } from 'vue'
import { ElMessage } from 'element-plus'
import { Delete, Connection, Warning, Folder } from '@element-plus/icons-vue'
import {
  listSubmissionSessions,
  listPendingSubmissions,
  listAllSubmissions,
  startSubmissionSession,
  closeSubmissionSession,
  approveSubmission,
  rejectSubmission,
  deleteSubmissions,
  downloadSubmissionFiles,
  formatFileSize,
  parseFilesJson,
  parseDeviceIdsJson,
  parseExtensionsJson,
  type SubmissionSession,
  type FileSubmission,
} from '@/api/filemanager'
import { getDevices, deviceDisplayName, type Device } from '@/api/devices'
import { useAdminWebSocketStore } from '@/stores/adminWebSocket'
import { createLatestRequest } from '@/utils/latestRequest'
import UiCard from '@/components/ui/UiCard.vue'
import UiToolbar from '@/components/ui/UiToolbar.vue'
import UiSearchInput from '@/components/ui/UiSearchInput.vue'
import UiButton from '@/components/ui/UiButton.vue'
import UiIcon from '@/components/ui/UiIcon.vue'
import UiPill from '@/components/ui/UiPill.vue'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import MobileListCard from '@/components/common/MobileListCard.vue'
import { useIsMobile } from '@/utils/responsive'

const isMobile = useIsMobile(900)
const listLoading = ref(false)
const actionLoadingCount = ref(0)
const loading = computed(() => listLoading.value || actionLoadingCount.value > 0)
const devicesGuard = createLatestRequest()
const sessionsGuard = createLatestRequest()
const pendingGuard = createLatestRequest()
const uploadedGuard = createLatestRequest()
const loadAllGuard = createLatestRequest()
const allSessions = ref<SubmissionSession[]>([])
const activeSessions = computed(() => allSessions.value.filter(s => s.status === 'active'))
const sessionTitleMap = computed(() => {
  const m = new Map<string, string>()
  for (const s of allSessions.value) m.set(s.session_id, s.title)
  return m
})
const pendingSubmissions = ref<FileSubmission[]>([])
const uploadedSubmissions = ref<FileSubmission[]>([])
const devices = ref<Device[]>([])
const keyword = ref('')

const selectedPendingRows = ref<FileSubmission[]>([])
const selectedPendingIds = computed(() => selectedPendingRows.value.map(r => r.id))

// 已上传区按会话分组（文件夹）；选择状态按 session_id 分桶后聚合，以支持跨文件夹批量删除
const expandedGroups = ref<string[]>([])
const selectedUploadedBySession = reactive<Record<string, FileSubmission[]>>({})
const selectedUploadedRows = computed<FileSubmission[]>(() =>
  Object.values(selectedUploadedBySession).flat()
)
const selectedUploadedIds = computed(() => selectedUploadedRows.value.map(r => r.id))

interface UploadedGroup {
  session_id: string
  title: string
  items: FileSubmission[]
}
const uploadedGroups = computed<UploadedGroup[]>(() => {
  const groups = new Map<string, FileSubmission[]>()
  for (const row of filteredUploaded.value) {
    const sid = row.session_id || '(无会话)'
    if (!groups.has(sid)) groups.set(sid, [])
    groups.get(sid)!.push(row)
  }
  return Array.from(groups.entries()).map(([session_id, items]) => ({
    session_id,
    title: sessionTitleMap.value.get(session_id) || items[0]?.session_id || '未命名会话',
    items,
  }))
})

function onUploadedSelection(sessionId: string, rows: FileSubmission[]) {
  selectedUploadedBySession[sessionId] = rows
}

function isPendingSelected(row: FileSubmission): boolean {
  return selectedPendingRows.value.some(r => r.id === row.id)
}
function togglePendingRow(row: FileSubmission, checked: boolean) {
  if (checked) {
    if (!isPendingSelected(row)) selectedPendingRows.value = [...selectedPendingRows.value, row]
  } else {
    selectedPendingRows.value = selectedPendingRows.value.filter(r => r.id !== row.id)
  }
}
const allPendingSelected = computed(() =>
  filteredPending.value.length > 0 && filteredPending.value.every(r => isPendingSelected(r))
)
function toggleAllPendingSelection(val: unknown) {
  selectedPendingRows.value = Boolean(val) ? [...filteredPending.value] : []
}

function isUploadedSelected(sessionId: string, row: FileSubmission): boolean {
  return (selectedUploadedBySession[sessionId] || []).some(r => r.id === row.id)
}
function toggleUploadedRow(sessionId: string, row: FileSubmission, checked: boolean) {
  const cur = selectedUploadedBySession[sessionId] || []
  if (checked) {
    if (!cur.some(r => r.id === row.id)) selectedUploadedBySession[sessionId] = [...cur, row]
  } else {
    selectedUploadedBySession[sessionId] = cur.filter(r => r.id !== row.id)
  }
}
function isUploadedGroupAllSelected(grp: UploadedGroup): boolean {
  return grp.items.length > 0 && grp.items.every(r => isUploadedSelected(grp.session_id, r))
}
function isUploadedGroupIndeterminate(grp: UploadedGroup): boolean {
  const n = (selectedUploadedBySession[grp.session_id] || []).length
  return n > 0 && n < grp.items.length
}
function toggleUploadedGroupAll(grp: UploadedGroup, checked: boolean) {
  selectedUploadedBySession[grp.session_id] = checked ? [...grp.items] : []
}

// 下载中状态：避免用户误以为没反应而重复点击
const downloadingIds = ref<Set<number>>(new Set())

const startSessionVisible = ref(false)
const sessionForm = ref({
  title: '',
  allowed_extensions: [] as string[],
  max_files: 10,
  max_file_mb: 0,
  device_ids: [] as string[],
  expires_minutes: 30,
})

const rejectVisible = ref(false)
const rejectReason = ref('')
const rejectingSubmissionId = ref<number | null>(null)

const onlineDevices = computed(() => devices.value.filter(d => d.online))

const adminWs = useAdminWebSocketStore()
const wsConnected = computed(() => adminWs.connected)
let wsUnsubscribers: Array<() => void> = []
let reloadDebounceTimer: number | null = null

function formatSize(bytes: number): string {
  return formatFileSize(bytes)
}

function formatLimit(bytes?: number): string {
  const n = Number(bytes || 0)
  if (n <= 0) return '不限'
  return formatFileSize(n)
}

function formatTime(iso: string): string {
  if (!iso) return '-'
  const d = new Date(iso)
  return d.toLocaleString('zh-CN', { hour12: false })
}

function parseFiles(json: string) { return parseFilesJson(json) }
function parseDeviceIds(json: string) { return parseDeviceIdsJson(json) }
function parseExtensions(json: string) { return parseExtensionsJson(json) }

function getStatusType(status: string): string {
  switch (status) {
    case 'uploaded': return 'success'
    case 'approved': return 'warning'
    case 'pending': return 'info'
    case 'rejected': return 'danger'
    default: return 'info'
  }
}

function getStatusText(status: string): string {
  switch (status) {
    case 'uploaded': return '已上传'
    case 'approved': return '已批准'
    case 'pending': return '待审批'
    case 'rejected': return '已拒绝'
    case 'expired': return '已过期'
    default: return status
  }
}

// 关键词客户端过滤
function matchKeyword(row: FileSubmission, kw: string): boolean {
  if (!kw) return true
  const hay = (
    (row.device_name || '') + ' ' +
    (row.device_id || '') + ' ' +
    (row.student_name || '') + ' ' +
    (row.student_id || '') + ' ' +
    (row.files_json || '')
  ).toLowerCase()
  return hay.includes(kw.toLowerCase())
}

const filteredPending = computed(() =>
  pendingSubmissions.value.filter(r => matchKeyword(r, keyword.value))
)
const filteredUploaded = computed(() =>
  uploadedSubmissions.value.filter(r => matchKeyword(r, keyword.value))
)

async function loadDevices() {
  const token = devicesGuard.next()
  try {
    const resp = await getDevices()
    if (!devicesGuard.isCurrent(token)) return
    if (resp.ok && resp.devices) devices.value = resp.devices
  } catch (e) {
    if (!devicesGuard.isCurrent(token)) return
    console.error('Failed to load devices:', e)
  }
}

async function loadSessions() {
  const token = sessionsGuard.next()
  try {
    // 加载全部会话（含已关闭）：activeSessions 由 status 过滤得出，标题用于已上传文件夹分组
    const resp = await listSubmissionSessions({ active_only: false, limit: 500 })
    if (!sessionsGuard.isCurrent(token)) return
    if (resp.ok) allSessions.value = resp.sessions
  } catch (e) {
    if (!sessionsGuard.isCurrent(token)) return
    console.error('Failed to load sessions:', e)
  }
}

async function loadPendingList() {
  const token = pendingGuard.next()
  try {
    const resp = await listPendingSubmissions()
    if (!pendingGuard.isCurrent(token)) return
    if (resp.ok) pendingSubmissions.value = resp.submissions
  } catch (e) {
    if (!pendingGuard.isCurrent(token)) return
    console.error('Failed to load pending submissions:', e)
  }
}

async function loadUploadedList() {
  const token = uploadedGuard.next()
  try {
    const resp = await listAllSubmissions({ status: 'approved,uploaded', limit: 200 })
    if (!uploadedGuard.isCurrent(token)) return
    if (resp.ok) uploadedSubmissions.value = resp.submissions
  } catch (e) {
    if (!uploadedGuard.isCurrent(token)) return
    console.error('Failed to load uploaded submissions:', e)
  }
}

async function loadAll() {
  const token = loadAllGuard.next()
  listLoading.value = true
  try {
    await Promise.all([loadSessions(), loadPendingList(), loadUploadedList()])
  } finally {
    if (loadAllGuard.isCurrent(token)) {
      listLoading.value = false
    }
  }
}

// 被 WS 事件触发的"要刷新"信号做个防抖，避免洪泛
function debouncedReload() {
  if (reloadDebounceTimer) window.clearTimeout(reloadDebounceTimer)
  reloadDebounceTimer = window.setTimeout(() => {
    reloadDebounceTimer = null
    loadAll()
  }, 250)
}

function connectWebSocket() {
  if (wsUnsubscribers.length) return
  const relevant = [
    'submission_created',
    'submission_uploaded',
    'submission_session_closed',
    'submissions_deleted',
  ]
  wsUnsubscribers = relevant.map(type => adminWs.subscribe(type, debouncedReload))
  if (adminWs.connected) debouncedReload()
}

function disconnectWebSocket() {
  if (reloadDebounceTimer) { window.clearTimeout(reloadDebounceTimer); reloadDebounceTimer = null }
  wsUnsubscribers.forEach(unsubscribe => unsubscribe())
  wsUnsubscribers = []
}

async function handleDownload(submissionId: number, submission: FileSubmission) {
  if (downloadingIds.value.has(submissionId)) return  // 防重复点击
  downloadingIds.value = new Set(downloadingIds.value).add(submissionId)
  try {
    const blob = await downloadSubmissionFiles(submissionId)
    const files = parseFilesJson(submission.files_json)
    const prefix = submission.student_name || submission.device_name || submission.device_id
    const filename = files.length === 1
      ? `${prefix}_${files[0].name}`
      : `${prefix}_提交文件.zip`
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
    ElMessage.success('下载已开始')
  } catch (e: any) {
    ElMessage.error(e.message || '下载失败')
  } finally {
    const next = new Set(downloadingIds.value)
    next.delete(submissionId)
    downloadingIds.value = next
  }
}

function showStartSessionDialog() {
  sessionForm.value = {
    title: '',
    allowed_extensions: [],
    max_files: 10,
    max_file_mb: 0,
    device_ids: [],
    expires_minutes: 30,
  }
  startSessionVisible.value = true
}

async function handleStartSession() {
  if (sessionForm.value.device_ids.length === 0) {
    ElMessage.warning('请选择目标设备')
    return
  }
  actionLoadingCount.value += 1
  try {
    const maxFileBytes = Math.max(0, Math.round((sessionForm.value.max_file_mb || 0) * 1024 * 1024))
    const resp = await startSubmissionSession({
      title: sessionForm.value.title,
      allowed_extensions: sessionForm.value.allowed_extensions,
      max_files: sessionForm.value.max_files,
      device_ids: sessionForm.value.device_ids,
      expires_minutes: sessionForm.value.expires_minutes,
      max_file_bytes: maxFileBytes,
    })
    if (resp.ok) {
      const failed = resp.failed || 0
      if (failed > 0) {
        ElMessage.warning(`已发起：${resp.delivered || 0} 台已送达，${failed} 台离线未送达`)
      } else {
        ElMessage.success(`已发起提交会话（${resp.delivered || 0} 台已送达）`)
      }
      startSessionVisible.value = false
      loadSessions()
    } else {
      ElMessage.error('发起失败')
    }
  } catch (e: any) {
    ElMessage.error(e.message || '发起失败')
  } finally {
    actionLoadingCount.value = Math.max(0, actionLoadingCount.value - 1)
  }
}

async function handleCloseSession(sessionId: string) {
  actionLoadingCount.value += 1
  try {
    const resp = await closeSubmissionSession(sessionId)
    if (resp.ok) {
      ElMessage.success('已关闭会话，学生端弹窗已通知关闭')
      loadSessions()
      loadPendingList()
    } else {
      ElMessage.error('关闭失败')
    }
  } catch (e: any) {
    ElMessage.error(e.message || '关闭失败')
  } finally {
    actionLoadingCount.value = Math.max(0, actionLoadingCount.value - 1)
  }
}

async function handleApprove(submissionId: number) {
  actionLoadingCount.value += 1
  try {
    const resp = await approveSubmission(submissionId)
    if (resp.ok) {
      ElMessage.success('已批准，等待设备上传')
      loadPendingList()
      loadUploadedList()
    } else {
      ElMessage.error('批准失败')
    }
  } catch (e: any) {
    ElMessage.error(e.message || '批准失败')
  } finally {
    actionLoadingCount.value = Math.max(0, actionLoadingCount.value - 1)
  }
}

function showRejectDialog(submission: FileSubmission) {
  rejectingSubmissionId.value = submission.id
  rejectReason.value = ''
  rejectVisible.value = true
}

async function confirmReject() {
  if (rejectingSubmissionId.value === null) return
  actionLoadingCount.value += 1
  try {
    const resp = await rejectSubmission(rejectingSubmissionId.value, rejectReason.value)
    if (resp.ok) {
      ElMessage.success('已拒绝')
      rejectVisible.value = false
      loadPendingList()
    } else {
      ElMessage.error('拒绝失败')
    }
  } catch (e: any) {
    ElMessage.error(e.message || '拒绝失败')
  } finally {
    actionLoadingCount.value = Math.max(0, actionLoadingCount.value - 1)
  }
}

async function handleBatchDelete(ids: number[]) {
  if (!ids.length) return
  actionLoadingCount.value += 1
  try {
    const resp = await deleteSubmissions(ids)
    if (resp.ok) {
      ElMessage.success(`已删除 ${resp.deleted} 条，清理文件 ${resp.files_removed} 个`)
      selectedPendingRows.value = []
      for (const k of Object.keys(selectedUploadedBySession)) delete selectedUploadedBySession[k]
      loadAll()
    } else {
      ElMessage.error('删除失败')
    }
  } catch (e: any) {
    ElMessage.error(e.message || '删除失败')
  } finally {
    actionLoadingCount.value = Math.max(0, actionLoadingCount.value - 1)
  }
}

onMounted(() => {
  loadDevices()
  loadAll()
  connectWebSocket()
})

onUnmounted(() => {
  disconnectWebSocket()
})
</script>

<style scoped lang="scss">
.submission-queue-page {
  .card-hd-title {
    font-weight: 700;
    font-size: 15px;
    color: var(--ink-900);
  }

  .section {
    margin-bottom: 24px;

    &:last-child { margin-bottom: 0; }
  }

  .section-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 12px;
  }

  .section-title {
    margin: 0;
    font-size: 14px;
    font-weight: 500;
    color: var(--ink-400);
  }

  .batch-actions {
    display: flex;
    gap: 8px;
    align-items: center;
    font-size: 12px;
    color: var(--ink-400);
  }

  .student-cell {
    display: flex;
    flex-direction: column;
    gap: 2px;

    .student-name {
      font-weight: 500;
      color: var(--ink-900);
    }

    .device-name {
      font-size: 12px;
      color: var(--ink-900);

      &.muted {
        color: var(--ink-400);
      }
    }
  }

  .files-preview {
    display: flex;
    flex-direction: column;
    gap: 2px;

    .file-item {
      font-size: 13px;
      color: var(--ink-900);
    }

    .muted {
      color: var(--ink-400);
      font-size: 12px;
    }

    .more {
      font-size: 12px;
      color: var(--ink-400);
    }
  }

  .status-hint {
    font-size: 12px;
    color: var(--ink-400);
    margin-right: 8px;
  }

  .folder-icon {
    margin-right: 6px;
    color: var(--brand);
  }

  .folder-title {
    font-weight: 500;
    color: var(--ink-900);
  }

  .mobile-card-list {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }

  .mobile-select-bar {
    display: flex;
    align-items: center;
    padding: 4px 10px;
    border-radius: 8px;
    background: var(--surface-2);
    border: 1px solid var(--line);
  }

  .stack-actions-card {
    flex-wrap: wrap;

    :deep(.mobile-card-actions) {
      width: 100%;
      padding-top: 8px;
      margin-top: 4px;
      border-top: 1px solid var(--line-soft);
      justify-content: flex-end;
      flex-wrap: wrap;
      gap: 8px;
    }
  }
}

@media (max-width: 900px) {
  .submission-queue-page {
    .section-header {
      flex-direction: column;
      align-items: flex-start;
      gap: 8px;
    }
  }
}
</style>

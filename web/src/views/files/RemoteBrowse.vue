<template>
  <div class="file-manager" @click="closeContextMenu">
    <UiCard>
      <template #header>
        <div class="card-hd">
          <span class="fm-title">文件浏览</span>
          <div class="fm-header-actions">
            <el-select
              v-model="selectedDeviceId"
              placeholder="选择设备"
              filterable
              style="width: 220px"
              @change="handleDeviceChange"
            >
              <DeviceOptions :devices="onlineDevices">
                <template #default="{ device }">
                  <el-option
                    :label="`${deviceDisplayName(device)} (${device.ip || device.id})`"
                    :value="device.id"
                  />
                </template>
              </DeviceOptions>
            </el-select>
            <UiSearchInput v-model="searchText" class="fm-search-input" placeholder="筛选文件名…" :disabled="!selectedDeviceId" style="width:200px" />
            <el-button
              :type="syncModeEnabled ? 'warning' : 'default'"
              :plain="!syncModeEnabled"
              :disabled="!selectedDeviceId || devices.length <= 1"
              @click="toggleSyncMode"
            >
              <el-icon style="margin-right: 4px"><Connection /></el-icon>
              {{ syncModeEnabled ? `多机同步中 (${syncTargetIds.length}台)` : '多机同步' }}
            </el-button>
            <UiButton :loading="loading" :disabled="!selectedDeviceId" @click="refresh">
              <template #icon><UiIcon name="refresh" /></template>
              刷新
            </UiButton>
          </div>
        </div>
      </template>

      <div v-if="!selectedDeviceId" class="empty-state">
        <el-empty description="请选择一个在线设备" />
      </div>

      <template v-else>
        <!-- 多机同步模式状态提示条 -->
        <div v-if="syncModeEnabled" class="sync-mode-banner">
          <div class="sync-banner-left">
            <el-tag type="warning" effect="dark" size="small">多机同步模式</el-tag>
            <span>
              以 <strong>{{ currentDevice ? deviceDisplayName(currentDevice) : selectedDeviceId }}</strong>
              为参考视图，删除 / 重命名 / 新建文件夹 / 上传 / 锁定解锁将同步应用到
              <strong>{{ syncTargetIds.length }}</strong> 台设备
            </span>
          </div>
          <div class="sync-banner-actions">
            <el-button size="small" @click="openSyncScopeDialog">调整目标</el-button>
            <el-button size="small" type="warning" plain @click="exitSyncMode">退出同步</el-button>
          </div>
        </div>

        <!-- 工具栏 -->
        <UiToolbar>
          <template #filters>
            <UiButton size="sm" :disabled="!currentPath || loading" @click="openUploadDialog">
              <template #icon><UiIcon name="upload" /></template>
              {{ syncModeEnabled ? `同步上传 (${syncTargetIds.length}台)` : '上传' }}
            </UiButton>
            <UiButton size="sm" :disabled="!currentPath || loading" @click="openMkdirAction">
              <template #icon><el-icon><FolderAdd /></el-icon></template>
              {{ syncModeEnabled ? '同步新建文件夹' : '新建文件夹' }}
            </UiButton>
            <el-divider direction="vertical" />
            <UiButton size="sm" :disabled="!currentPath" @click="dispatchToHere">下发到此目录</UiButton>
            <UiButton size="sm" :disabled="!currentPath" @click="collectFromHere">从此目录回收</UiButton>
            <el-divider direction="vertical" />
            <UiButton size="sm" @click="router.push('/file-control')">
              <template #icon><el-icon><Lock /></el-icon></template>
              锁定管理
            </UiButton>
          </template>
        </UiToolbar>

        <!-- 快捷方式 -->
        <div class="fm-shortcuts">
          <UiButton
            v-for="sc in shortcuts" :key="sc.path"
            size="sm" variant="text"
            :disabled="loading"
            @click="browsePath(sc.path)"
          >
            <template #icon><el-icon><FolderOpened /></el-icon></template>
            {{ sc.label }}
          </UiButton>
        </div>

        <!-- 路径导航 -->
        <div class="fm-path-nav">
          <el-breadcrumb separator="/">
            <el-breadcrumb-item>
              <el-button text type="primary" size="small" @click="browsePath('')">
                <el-icon><HomeFilled /></el-icon>
                我的电脑
              </el-button>
            </el-breadcrumb-item>
            <el-breadcrumb-item v-for="(part, idx) in pathParts" :key="idx">
              <el-button text type="primary" size="small" @click="browsePath(part.path)">
                {{ part.name }}
              </el-button>
            </el-breadcrumb-item>
          </el-breadcrumb>
          <el-button
            v-if="currentPath"
            text type="primary" size="small"
            @click="goUp" :disabled="loading"
          >
            <el-icon><Back /></el-icon>
            返回上级
          </el-button>
        </div>

        <!-- 文件列表：移动端卡片视图 -->
        <div v-if="isMobile" v-loading="loading" class="fm-mobile-list">
          <div v-if="filteredEntries.length > 0" class="fm-mobile-select-bar">
            <el-checkbox
              :model-value="allMobileSelected"
              :indeterminate="selectedRows.length > 0 && !allMobileSelected"
              @change="toggleAllMobileSelection"
            >
              全选当前页 ({{ filteredEntries.length }})
            </el-checkbox>
          </div>
          <MobileListCard
            v-for="row in filteredEntries"
            :key="row.path"
            :selectable="true"
            :selected="isRowSelected(row)"
            :clickable="renamingPath !== row.path"
            :class="{ 'is-locked-card': row.is_locked }"
            @update:selected="(val: boolean) => toggleRowSelection(row, val)"
            @click="handleEntryActivate(row)"
          >
            <template #title>
              <div class="file-name file-name--mobile" :class="{ 'is-hidden': row.is_hidden }">
                <el-icon v-if="row.is_dir" class="icon-folder"><Folder /></el-icon>
                <el-icon v-else class="icon-file"><Document /></el-icon>
                <el-input
                  v-if="renamingPath === row.path"
                  ref="renameInputRef"
                  v-model="renameValue"
                  size="small"
                  class="rename-inline-input"
                  @click.stop
                  @keyup.enter="confirmRename(row)"
                  @keyup.escape="cancelRename"
                  @blur="confirmRename(row)"
                />
                <span v-else class="file-name-text">{{ row.name }}</span>
                <el-icon v-if="row.is_locked" class="icon-lock"><Lock /></el-icon>
              </div>
            </template>
            <template #status>
              <el-tag v-if="row.is_locked" type="warning" size="small">锁定</el-tag>
              <el-tag v-else-if="row.is_readonly" type="info" size="small">只读</el-tag>
            </template>
            <template #meta>
              <span v-if="row.is_dir && row.usage">{{ formatSize(row.usage.free) }} 可用</span>
              <span v-else-if="!row.is_dir">{{ formatSize(row.size) }}</span>
              <span v-else>文件夹</span>
              <span v-if="row.modified_at">{{ formatTime(row.modified_at) }}</span>
            </template>
            <template #actions>
              <button
                type="button"
                class="fm-more-btn"
                aria-label="更多操作"
                title="更多操作"
                @click.stop="openRowMenu(row, $event)"
              >
                <el-icon><MoreFilled /></el-icon>
              </button>
            </template>
          </MobileListCard>
          <el-empty v-if="!loading && filteredEntries.length === 0" description="暂无文件" :image-size="64" />
        </div>

        <!-- 文件列表：桌面端表格 -->
        <el-table
          v-else
          ref="tableRef"
          :data="filteredEntries"
          v-loading="loading"
          stripe
          style="width: 100%"
          @selection-change="handleSelectionChange"
          @row-dblclick="handleRowDblClick"
          @row-contextmenu="handleRowContextMenu"
          :row-class-name="rowClassName"
        >
          <el-table-column type="selection" width="45" />

          <el-table-column label="名称" min-width="250" sortable :sort-method="sortByName">
            <template #default="{ row }">
              <div class="file-name" :class="{ 'is-hidden': row.is_hidden }">
                <el-icon v-if="row.is_dir" class="icon-folder"><Folder /></el-icon>
                <el-icon v-else class="icon-file"><Document /></el-icon>
                <!-- 内联重命名 -->
                <el-input
                  v-if="renamingPath === row.path"
                  ref="renameInputRef"
                  v-model="renameValue"
                  size="small"
                  style="width: 200px"
                  @click.stop
                  @keyup.enter="confirmRename(row)"
                  @keyup.escape="cancelRename"
                  @blur="confirmRename(row)"
                />
                <button
                  v-else
                  type="button"
                  class="file-name-link"
                  @click.stop="handleEntryActivate(row)"
                >
                  {{ row.name }}
                </button>
                <el-icon v-if="row.is_locked" class="icon-lock"><Lock /></el-icon>
              </div>
            </template>
          </el-table-column>

          <el-table-column label="大小" width="120" sortable :sort-method="sortBySize">
            <template #default="{ row }">
              <span v-if="row.is_dir && row.usage">{{ formatSize(row.usage.free) }} 可用</span>
              <span v-else-if="!row.is_dir">{{ formatSize(row.size) }}</span>
              <span v-else class="muted">-</span>
            </template>
          </el-table-column>

          <el-table-column label="修改时间" width="180" sortable :sort-method="sortByTime">
            <template #default="{ row }">
              <span v-if="row.modified_at">{{ formatTime(row.modified_at) }}</span>
              <span v-else class="muted">-</span>
            </template>
          </el-table-column>

          <el-table-column label="状态" width="90">
            <template #default="{ row }">
              <el-tag v-if="row.is_locked" type="warning" size="small">锁定</el-tag>
              <el-tag v-else-if="row.is_readonly" type="info" size="small">只读</el-tag>
            </template>
          </el-table-column>

          <el-table-column label="操作" width="60" align="center">
            <template #default="{ row }">
              <button
                type="button"
                class="fm-more-btn fm-more-btn--table"
                aria-label="更多操作"
                title="更多操作"
                @click.stop="openRowMenu(row, $event)"
              >
                <el-icon><MoreFilled /></el-icon>
              </button>
            </template>
          </el-table-column>
        </el-table>

        <!-- 分页 -->
        <div class="fm-pagination" v-if="total > pageSize">
          <el-pagination
            v-model:current-page="currentPage"
            :page-size="pageSize"
            :total="total"
            layout="prev, pager, next"
            @current-change="handlePageChange"
          />
        </div>

        <!-- 底部批量操作栏 -->
        <div class="fm-batch-bar" v-if="selectedRows.length > 0">
          <span class="batch-info">已选 {{ selectedRows.length }} 项</span>
          <el-button size="small" type="primary" :icon="Download" @click="downloadSelected" :loading="downloadLoading"
                     :disabled="selectedRows.some(r => r.is_dir)">
            下载
          </el-button>
          <el-button
            size="small"
            type="primary"
            plain
            :icon="CopyDocument"
            :disabled="devices.length <= 1"
            @click="openDeviceCopy(selectedRows)"
          >
            复制到其他设备
          </el-button>
          <el-button
            v-if="selectedRows.length > 1"
            size="small"
            :icon="EditPen"
            @click="openMultiRename(selectedRows)"
          >
            {{ syncModeEnabled ? `同步批量改名 (${syncTargetIds.length}台)` : '批量改名' }}
          </el-button>
          <el-button size="small" type="warning" @click="lockSelected">
            <el-icon><Lock /></el-icon> {{ syncModeEnabled ? '同步锁定' : '锁定' }}
          </el-button>
          <el-button size="small" type="success" @click="unlockSelected">
            <el-icon><Unlock /></el-icon> {{ syncModeEnabled ? '同步解锁' : '解锁' }}
          </el-button>
          <template v-if="syncModeEnabled">
            <el-button size="small" type="danger" @click="openBatchOp('delete', selectedRows, syncTargetIds)">
              <el-icon><Delete /></el-icon> 同步删除 ({{ syncTargetIds.length }}台)
            </el-button>
          </template>
          <template v-else>
            <el-popconfirm title="确定删除所选文件？" @confirm="deleteSelected">
              <template #reference>
                <el-button size="small" type="danger">
                  <el-icon><Delete /></el-icon> 删除
                </el-button>
              </template>
            </el-popconfirm>
            <el-button
              v-if="devices.length > 1"
              size="small"
              type="danger"
              plain
              @click="openBatchOp('delete', selectedRows)"
            >
              批量同步删除…
            </el-button>
          </template>
        </div>
      </template>
    </UiCard>

    <!-- 右键菜单 -->
    <ContextMenu
      v-model="contextMenu.visible"
      :x="contextMenu.x"
      :y="contextMenu.y"
      :items="fileMenuItems"
    />

    <!-- 新建文件夹对话框 -->
    <el-dialog v-model="showMkdirDialog" title="新建文件夹" width="min(420px, 94vw)" :close-on-click-modal="false" destroy-on-close>
      <el-input v-model="mkdirName" placeholder="文件夹名称" @keyup.enter="confirmMkdir" />
      <template #footer>
        <el-button @click="showMkdirDialog = false">取消</el-button>
        <el-button type="primary" :disabled="!mkdirName.trim()" :loading="mkdirLoading" @click="confirmMkdir">创建</el-button>
      </template>
    </el-dialog>

    <!-- 上传文件对话框 -->
    <el-dialog
      v-model="showUploadDialog"
      :title="syncModeEnabled ? `同步上传到 ${syncTargetIds.length} 台设备` : '上传文件到当前目录'"
      width="min(480px, 94vw)"
      :close-on-click-modal="false"
      destroy-on-close
    >
      <div class="upload-info">
        <div>目标路径：{{ syncModeEnabled && uploadUsePortable && currentPortablePath ? currentPortablePath : currentPath }}</div>
        <el-checkbox
          v-if="syncModeEnabled && currentPortablePath"
          v-model="uploadUsePortable"
          size="small"
          style="margin-top: 6px"
        >
          按各设备当前用户目录自动映射
        </el-checkbox>
      </div>
      <el-upload
        ref="uploadRef"
        :auto-upload="false"
        :limit="1"
        :on-change="handleUploadFileChange"
        drag
      >
        <el-icon class="el-icon--upload"><Upload /></el-icon>
        <div class="el-upload__text">拖拽文件到此处，或<em>点击选择</em></div>
        <template #tip>
          <div class="el-upload__tip">支持任意大小文件（分块传输，进度见右侧任务面板）</div>
        </template>
      </el-upload>
      <UiProgressBar
        v-if="uploadLoading"
        :value="uploadProgress"
        :indeterminate="uploadProgress <= 0"
        :stroke-width="8"
        show-text
        style="margin-top: 12px"
      />
      <el-checkbox v-model="uploadOverwrite" style="margin-top: 12px">如果文件已存在则覆盖</el-checkbox>
      <template #footer>
        <el-button @click="showUploadDialog = false">取消</el-button>
        <el-button type="primary" :disabled="!uploadFile" :loading="uploadLoading" @click="confirmUpload">
          {{ syncModeEnabled ? `上传并推送到 ${syncTargetIds.length} 台设备` : '上传' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 文件预览对话框 -->
    <FilePreviewDialog
      v-model="showPreviewDialog"
      :device-id="selectedDeviceId"
      :file="previewFile"
      @saved="refresh"
      @deleted="refresh"
    />

    <!-- 锁定文件对话框（强度 + 范围） -->
    <el-dialog v-model="lockDialog.visible" title="锁定文件" width="min(460px, 94vw)">
      <p class="lock-dialog-hint">将锁定 {{ lockDialog.paths.length }} 个文件/文件夹</p>
      <el-form :label-width="isMobile ? undefined : '90px'" :label-position="isMobile ? 'top' : 'right'">
        <el-form-item label="锁定强度">
          <el-radio-group v-model="lockDialog.level">
            <el-radio value="readonly">只读保护（可打开，不可修改/删除）</el-radio>
            <el-radio value="deny_all">完全禁止（无法打开/修改/删除）</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="锁定范围">
          <el-radio-group v-model="lockDialog.scope">
            <el-radio value="current">仅当前设备</el-radio>
            <el-radio value="online" :disabled="onlineDevices.length <= 1">所有在线设备（{{ onlineDevices.length }} 台）</el-radio>
          </el-radio-group>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="lockDialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="lockDialog.saving" @click="confirmLock">锁定</el-button>
      </template>
    </el-dialog>

    <!-- 跨设备直接复制对话框 -->
    <DeviceCopyDialog
      v-model="deviceCopyDialog.visible"
      :source-device="currentDevice"
      :files="deviceCopyDialog.files"
      :current-path="currentPath"
      :portable-dir="currentPortablePath"
      :devices="devices"
    />

    <!-- 多设备批量同步操作对话框（删除 / 重命名 / 新建文件夹 / 锁定解锁） -->
    <BatchFileOpDialog
      v-model="batchOpDialog.visible"
      :mode="batchOpDialog.mode"
      :devices="devices"
      :initial-target-ids="batchOpDialog.targetIds"
      :source-entries="batchOpDialog.entries"
      :current-path="currentPath"
      :portable-dir="currentPortablePath"
      :user-profile="currentUserProfile"
      @completed="refresh"
    />

    <!-- 选择多机同步目标设备对话框 -->
    <el-dialog
      v-model="syncScopeDialogVisible"
      title="设置多机同步目标设备"
      width="min(620px, 94vw)"
      append-to-body
      :close-on-click-modal="false"
    >
      <p class="lock-dialog-hint">
        开启后，当前浏览的「{{ currentDevice ? deviceDisplayName(currentDevice) : selectedDeviceId }}」将作为参考视图，
        删除、重命名、新建文件夹、上传与锁定操作都会弹出确认并同步执行到以下设备。
      </p>
      <TargetDevicesPicker
        v-model="syncTargetDraft"
        :devices="devices"
        max-height="260px"
      />
      <template #footer>
        <el-button @click="syncScopeDialogVisible = false">取消</el-button>
        <el-button
          type="warning"
          :disabled="syncTargetDraft.length === 0"
          @click="confirmSyncScope"
        >
          启用多机同步 ({{ syncTargetDraft.length }} 台)
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted, onUnmounted, nextTick, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import ContextMenu, { type ContextMenuItem } from '@/components/common/ContextMenu.vue'
import MobileListCard from '@/components/common/MobileListCard.vue'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import {
  HomeFilled, Back, Folder, FolderOpened, Document,
  Lock, Unlock, Delete, Download, Upload, EditPen, FolderAdd, View,
  CopyDocument, Connection, MoreFilled,
} from '@element-plus/icons-vue'
import { useIsMobile } from '@/utils/responsive'
import {
  browseDirectory,
  deleteFiles,
  lockFiles,
  unlockFiles,
  renameFile,
  createFolder,
  remotePushFile,
  batchPushFile,
  formatFileSize,
  type DirectoryEntry,
} from '@/api/filemanager'
import { uploadOutgoingFile } from '@/api/files'
import { getDevices, deviceDisplayName, type Device } from '@/api/devices'
import { useFileTransferStore } from '@/stores/fileTransfer'
import { getFileCategory } from '@/utils/fileTypes'
import { preloadMonaco } from '@/utils/monacoLoader'
import { createLatestRequest } from '@/utils/latestRequest'
import FilePreviewDialog from './FilePreviewDialog.vue'
import DeviceCopyDialog from '@/components/files/DeviceCopyDialog.vue'
import BatchFileOpDialog, { type BatchFileOpMode } from '@/components/files/BatchFileOpDialog.vue'
import TargetDevicesPicker from '@/components/files/TargetDevicesPicker.vue'
import UiCard from '@/components/ui/UiCard.vue'
import UiToolbar from '@/components/ui/UiToolbar.vue'
import UiButton from '@/components/ui/UiButton.vue'
import UiIcon from '@/components/ui/UiIcon.vue'
import UiSearchInput from '@/components/ui/UiSearchInput.vue'
import { UiProgressBar } from '@/components/ui'

const router = useRouter()
const route = useRoute()
const fileTransferStore = useFileTransferStore()
const isMobile = useIsMobile(900)

// ===== 设备 & 浏览状态 =====
const browseLoading = ref(false)
const deleteLoading = ref(false)
const loading = computed(() => browseLoading.value || deleteLoading.value)
const devicesGuard = createLatestRequest()
const browseGuard = createLatestRequest()
let uploadRefreshTimer: ReturnType<typeof setTimeout> | null = null
const devices = ref<Device[]>([])
const selectedDeviceId = ref('')
const currentPath = ref('')
const parentPath = ref<string | null>(null)
const currentUserProfile = ref('')
const currentPortablePath = ref('')
const entries = ref<DirectoryEntry[]>([])
const total = ref(0)
const currentPage = ref(1)
const pageSize = ref(100)
const selectedRows = ref<DirectoryEntry[]>([])
const tableRef = ref()
const searchText = ref('')
const showPreviewDialog = ref(false)
const previewFile = ref<DirectoryEntry | null>(null)

// ===== 多机同步模式 & 跨设备复制 =====
const syncModeEnabled = ref(false)
const syncTargetIds = ref<string[]>([])
const syncScopeDialogVisible = ref(false)
const syncTargetDraft = ref<string[]>([])
const uploadUsePortable = ref(true)

const deviceCopyDialog = reactive({
  visible: false,
  files: [] as DirectoryEntry[],
})

const batchOpDialog = reactive({
  visible: false,
  mode: 'delete' as BatchFileOpMode,
  entries: [] as DirectoryEntry[],
  targetIds: [] as string[],
})

const shortcuts = [
  { label: '桌面', path: '~desktop' },
  { label: '文档', path: '~documents' },
  { label: '下载', path: '~downloads' },
  { label: '图片', path: '~pictures' },
  { label: '音乐', path: '~music' },
  { label: '视频', path: '~videos' },
]

const currentDevice = computed(() => devices.value.find(d => d.id === selectedDeviceId.value) || null)
const onlineDevices = computed(() => devices.value.filter(d => d.online))
const selectedPaths = computed(() => selectedRows.value.map(r => r.path))

const filteredEntries = computed(() => {
  if (!searchText.value.trim()) return entries.value
  const q = searchText.value.trim().toLowerCase()
  return entries.value.filter(e => e.name.toLowerCase().includes(q))
})

const pathParts = computed(() => {
  if (!currentPath.value) return []
  const parts: Array<{ name: string; path: string }> = []
  const segments = currentPath.value.replace(/\\/g, '/').split('/').filter(Boolean)
  let accumulated = ''
  for (const seg of segments) {
    accumulated += seg + '/'
    parts.push({ name: seg, path: accumulated.replace(/\/$/, '') })
  }
  return parts
})

function formatSize(bytes: number) { return formatFileSize(bytes) }
function formatTime(iso: string) {
  if (!iso) return '-'
  return new Date(iso).toLocaleString('zh-CN', { hour12: false })
}

// ===== 排序 =====
function sortByName(a: DirectoryEntry, b: DirectoryEntry) {
  if (a.is_dir !== b.is_dir) return a.is_dir ? -1 : 1
  return a.name.localeCompare(b.name)
}
function sortBySize(a: DirectoryEntry, b: DirectoryEntry) { return a.size - b.size }
function sortByTime(a: DirectoryEntry, b: DirectoryEntry) {
  return (a.modified_at || '').localeCompare(b.modified_at || '')
}
function rowClassName({ row }: { row: DirectoryEntry }) {
  return row.is_locked ? 'row-locked' : ''
}

// ===== 浏览 =====
async function loadDevices() {
  const token = devicesGuard.next()
  try {
    const resp = await getDevices()
    if (!devicesGuard.isCurrent(token)) return
    if (resp.ok && resp.devices) devices.value = resp.devices
  } catch { /* */ }
}

async function browsePath(path: string) {
  if (!selectedDeviceId.value) {
    browseGuard.invalidate()
    browseLoading.value = false
    return
  }
  const token = browseGuard.next()
  browseLoading.value = true
  try {
    const resp = await browseDirectory({
      device_id: selectedDeviceId.value,
      path,
      page: currentPage.value,
      page_size: pageSize.value,
    })
    if (!browseGuard.isCurrent(token)) return
    if (resp.ok) {
      currentPath.value = resp.path
      parentPath.value = resp.parent
      currentUserProfile.value = resp.user_profile || ''
      currentPortablePath.value = resp.portable_path || ''
      entries.value = resp.entries
      total.value = resp.total
      selectedRows.value = []
    } else {
      ElMessage.error(resp.error || '无法浏览目录')
    }
  } catch (e: any) {
    if (!browseGuard.isCurrent(token)) return
    ElMessage.error(e.message || '浏览失败')
  } finally {
    if (browseGuard.isCurrent(token)) {
      browseLoading.value = false
    }
  }
}

function handleDeviceChange() {
  currentPath.value = ''
  parentPath.value = null
  currentUserProfile.value = ''
  currentPortablePath.value = ''
  entries.value = []
  total.value = 0
  selectedRows.value = []
  currentPage.value = 1
  searchText.value = ''
  if (!selectedDeviceId.value) {
    browseGuard.invalidate()
    browseLoading.value = false
    return
  }
  browsePath('')
}
function refresh() { browsePath(currentPath.value) }
function goUp() {
  if (parentPath.value !== null) {
    browsePath(parentPath.value)
  } else if (currentPath.value) {
    // 在驱动器根目录时，返回到"我的电脑"（驱动器列表）
    browsePath('')
  }
}
function handlePageChange(page: number) { currentPage.value = page; browsePath(currentPath.value) }
function handleSelectionChange(rows: DirectoryEntry[]) { selectedRows.value = rows }
function isRowSelected(row: DirectoryEntry): boolean {
  return selectedRows.value.some(r => r.path === row.path)
}
function toggleRowSelection(row: DirectoryEntry, checked: boolean) {
  if (checked) {
    if (!isRowSelected(row)) selectedRows.value = [...selectedRows.value, row]
  } else {
    selectedRows.value = selectedRows.value.filter(r => r.path !== row.path)
  }
}
const allMobileSelected = computed(() =>
  filteredEntries.value.length > 0 && filteredEntries.value.every(r => isRowSelected(r))
)
function toggleAllMobileSelection(val: unknown) {
  const checked = Boolean(val)
  selectedRows.value = checked ? [...filteredEntries.value] : []
}
function handleEntryActivate(row: DirectoryEntry) {
  if (renamingPath.value === row.path) return
  if (row.is_dir) {
    browsePath(row.path)
  } else {
    openPreview(row)
  }
}
function handleRowDblClick(row: DirectoryEntry) {
  window.getSelection()?.removeAllRanges()
  handleEntryActivate(row)
}

function openPreview(row: DirectoryEntry) {
  if (row.is_dir) return
  previewFile.value = row
  showPreviewDialog.value = true
}

// ===== 多机同步模式 & 跨设备复制交互 =====
function openSyncScopeDialog() {
  syncTargetDraft.value = syncTargetIds.value.length > 0
    ? [...syncTargetIds.value]
    : onlineDevices.value.map(d => d.id)
  syncScopeDialogVisible.value = true
}

function toggleSyncMode() {
  if (syncModeEnabled.value) {
    openSyncScopeDialog()
  } else {
    openSyncScopeDialog()
  }
}

function confirmSyncScope() {
  if (syncTargetDraft.value.length === 0) return
  syncTargetIds.value = [...syncTargetDraft.value]
  syncModeEnabled.value = true
  syncScopeDialogVisible.value = false
  ElMessage.success(`已开启多机同步模式（目标 ${syncTargetIds.value.length} 台设备）`)
}

function exitSyncMode() {
  syncModeEnabled.value = false
  ElMessage.info('已退出多机同步模式，恢复单机浏览')
}

function openDeviceCopy(rows: DirectoryEntry[]) {
  if (!rows || rows.length === 0) {
    ElMessage.warning('请选择至少一个文件或文件夹')
    return
  }
  deviceCopyDialog.files = rows
  deviceCopyDialog.visible = true
}

function openMultiRename(rows: DirectoryEntry[]) {
  if (!rows || rows.length === 0) return
  const targets = syncModeEnabled.value && syncTargetIds.value.length > 0
    ? syncTargetIds.value
    : [selectedDeviceId.value]
  openBatchOp('rename', rows, targets)
}

function openBatchOp(mode: BatchFileOpMode, targetEntries: DirectoryEntry[], explicitTargets?: string[]) {
  batchOpDialog.mode = mode
  batchOpDialog.entries = targetEntries
  batchOpDialog.targetIds = explicitTargets
    ? [...explicitTargets]
    : (syncModeEnabled.value && syncTargetIds.value.length > 0 ? [...syncTargetIds.value] : [])
  batchOpDialog.visible = true
}

function openMkdirAction() {
  if (syncModeEnabled.value) {
    openBatchOp('mkdir', [], syncTargetIds.value)
  } else {
    showMkdirDialog.value = true
  }
}

function openUploadDialog() {
  uploadUsePortable.value = Boolean(currentPortablePath.value)
  showUploadDialog.value = true
}

// ===== 右键菜单 =====
const contextMenu = ref<{ visible: boolean; x: number; y: number; row: DirectoryEntry | null }>({
  visible: false, x: 0, y: 0, row: null,
})

const fileMenuItems = computed<ContextMenuItem[]>(() => {
  const row = contextMenu.value.row
  if (!row) return []
  const items: ContextMenuItem[] = []
  if (row.is_dir) {
    items.push({ label: '打开', icon: FolderOpened, action: cmOpen })
    if (devices.value.length > 1) {
      items.push({
        label: '复制文件夹到其他设备…',
        icon: CopyDocument,
        action: () => { closeContextMenu(); openDeviceCopy([row]) },
      })
    }
  } else {
    if (isPreviewable(row)) {
      items.push({ label: '预览', icon: View, action: cmPreview })
    }
    items.push({ label: '下载', icon: Download, action: cmDownload })
    if (devices.value.length > 1) {
      items.push({
        label: '复制到其他设备…',
        icon: CopyDocument,
        action: () => { closeContextMenu(); openDeviceCopy([row]) },
      })
    }
  }
  items.push({ separator: true })
  items.push({
    label: syncModeEnabled.value ? `同步重命名 (${syncTargetIds.value.length}台)…` : '重命名',
    icon: EditPen,
    action: cmRename,
  })
  if (selectedRows.value.length > 1 && selectedRows.value.some(r => r.path === row.path)) {
    items.push({
      label: `批量改名 (已选 ${selectedRows.value.length} 项)…`,
      icon: EditPen,
      action: () => { closeContextMenu(); openMultiRename(selectedRows.value) },
    })
  }
  if (row.is_locked) {
    items.push({
      label: syncModeEnabled.value ? `同步解锁 (${syncTargetIds.value.length}台)…` : '解锁',
      icon: Unlock,
      action: cmUnlock,
    })
  } else {
    items.push({
      label: syncModeEnabled.value ? `同步锁定 (${syncTargetIds.value.length}台)…` : '锁定',
      icon: Lock,
      action: cmLock,
    })
  }
  if (!syncModeEnabled.value && devices.value.length > 1) {
    items.push({
      label: '批量同步到其他设备',
      icon: Connection,
      children: [
        { label: '同步重命名…', icon: EditPen, action: () => openBatchOp('rename', [row]) },
        { label: '同步删除…', icon: Delete, action: () => openBatchOp('delete', [row]), danger: true },
        { separator: true },
        { label: '同步锁定…', icon: Lock, action: () => openBatchOp('lock', [row]) },
        { label: '同步解锁…', icon: Unlock, action: () => openBatchOp('unlock', [row]) },
      ],
    })
  }
  items.push({ separator: true })
  items.push({
    label: syncModeEnabled.value ? `同步删除 (${syncTargetIds.value.length}台)…` : '删除',
    icon: Delete,
    action: cmDelete,
    danger: true,
  })
  return items
})

function handleRowContextMenu(row: DirectoryEntry, _col: any, event: MouseEvent) {
  event.preventDefault()
  contextMenu.value = { visible: true, x: event.clientX, y: event.clientY, row }
}
function openRowMenu(row: DirectoryEntry, event: MouseEvent) {
  event.stopPropagation()
  const rect = (event.currentTarget as HTMLElement | null)?.getBoundingClientRect()
  const x = rect ? rect.left : event.clientX
  const y = rect ? rect.bottom + 4 : event.clientY
  contextMenu.value = { visible: true, x, y, row }
}
function closeContextMenu() { contextMenu.value.visible = false }

function cmOpen() {
  if (contextMenu.value.row?.is_dir) browsePath(contextMenu.value.row.path)
  closeContextMenu()
}
function isPreviewable(row: DirectoryEntry | null): boolean {
  if (!row) return false
  return getFileCategory(row.name) !== 'unknown'
}
function cmPreview() {
  if (contextMenu.value.row && !contextMenu.value.row.is_dir) openPreview(contextMenu.value.row)
  closeContextMenu()
}
async function cmDownload() {
  if (contextMenu.value.row && !contextMenu.value.row.is_dir) await doDownload(contextMenu.value.row)
  closeContextMenu()
}
function cmRename() {
  const row = contextMenu.value.row
  closeContextMenu()
  if (!row) return
  if (syncModeEnabled.value) {
    openBatchOp('rename', [row], syncTargetIds.value)
  } else {
    startRename(row)
  }
}
async function cmLock() {
  const row = contextMenu.value.row
  closeContextMenu()
  if (!row) return
  if (syncModeEnabled.value) {
    openBatchOp('lock', [row], syncTargetIds.value)
  } else {
    await promptLock([row.path])
  }
}
async function cmUnlock() {
  const row = contextMenu.value.row
  closeContextMenu()
  if (!row) return
  if (syncModeEnabled.value) {
    openBatchOp('unlock', [row], syncTargetIds.value)
  } else {
    await doUnlock([row.path])
  }
}
async function cmDelete() {
  const row = contextMenu.value.row
  if (!row) return
  closeContextMenu()
  if (syncModeEnabled.value) {
    openBatchOp('delete', [row], syncTargetIds.value)
    return
  }
  try {
    await ElMessageBox.confirm(`确定删除 "${row.name}"？`, '删除确认', { type: 'warning' })
    await doDelete([row.path])
  } catch { /* cancelled */ }
}

// ===== 重命名 =====
const renamingPath = ref('')
const renameValue = ref('')
const renameInputRef = ref()

function startRename(row: DirectoryEntry) {
  renamingPath.value = row.path
  renameValue.value = row.name
  nextTick(() => {
    const target = Array.isArray(renameInputRef.value) ? renameInputRef.value[0] : renameInputRef.value
    target?.focus?.()
  })
}
function cancelRename() { renamingPath.value = '' }
async function confirmRename(row: DirectoryEntry) {
  const newName = renameValue.value.trim()
  if (!newName || newName === row.name) { cancelRename(); return }
  try {
    const res = await renameFile({ device_id: selectedDeviceId.value, old_path: row.path, new_name: newName })
    if (res.ok) { ElMessage.success('重命名成功'); refresh() }
    else ElMessage.error(res.error || '重命名失败')
  } catch (e: any) { ElMessage.error(e.message || '重命名失败') }
  cancelRename()
}

// ===== 新建文件夹 =====
const showMkdirDialog = ref(false)
const mkdirName = ref('')
const mkdirLoading = ref(false)

async function confirmMkdir() {
  if (!mkdirName.value.trim()) return
  mkdirLoading.value = true
  try {
    const res = await createFolder({ device_id: selectedDeviceId.value, path: currentPath.value, name: mkdirName.value.trim() })
    if (res.ok) { ElMessage.success('文件夹已创建'); showMkdirDialog.value = false; mkdirName.value = ''; refresh() }
    else ElMessage.error(res.error || '创建失败')
  } catch (e: any) { ElMessage.error(e.message || '创建失败') }
  finally { mkdirLoading.value = false }
}

// ===== 下载 =====
const downloadLoading = ref(false)

async function doDownload(row: DirectoryEntry) {
  if (row.is_dir) return
  // 任意大小：发起远程拉取（学生机分块上传到服务端 → 浏览器流式下载），进度见任务面板
  downloadLoading.value = true
  try {
    await fileTransferStore.startRemotePullTask(selectedDeviceId.value, row.path, row.name)
    ElMessage.success('已开始下载，进度见右侧任务面板')
  } catch (e: any) {
    ElMessage.error(e?.message || '下载失败')
  } finally {
    downloadLoading.value = false
  }
}

async function downloadSelected() {
  const files = selectedRows.value.filter(r => !r.is_dir)
  if (files.length === 0) return
  if (files.length === 1) { await doDownload(files[0]); return }
  downloadLoading.value = true
  let started = 0
  try {
    for (const f of files) {
      try {
        await fileTransferStore.startRemotePullTask(selectedDeviceId.value, f.path, f.name)
        started++
      } catch (e: any) {
        ElMessage.error(`${f.name}: ${e?.message || '下载失败'}`)
      }
    }
    if (started > 0) ElMessage.success(`已开始下载 ${started} 个文件，进度见右侧任务面板`)
  } finally {
    downloadLoading.value = false
  }
}

// ===== 上传 =====
const showUploadDialog = ref(false)
const uploadFile = ref<File | null>(null)
const uploadOverwrite = ref(false)
const uploadLoading = ref(false)
const uploadRef = ref()

function handleUploadFileChange(file: any) {
  uploadFile.value = file.raw || file
}

const uploadProgress = ref(0)

function scheduleUploadRefresh(targetDeviceId: string, targetPath: string) {
  if (uploadRefreshTimer) clearTimeout(uploadRefreshTimer)
  uploadRefreshTimer = setTimeout(() => {
    uploadRefreshTimer = null
    if (selectedDeviceId.value === targetDeviceId && currentPath.value === targetPath) {
      refresh()
    }
  }, 1500)
}

async function confirmUpload() {
  if (!uploadFile.value) return
  if (!currentPath.value) { ElMessage.warning('请先进入目标目录'); return }
  const file = uploadFile.value
  const uploadDeviceId = selectedDeviceId.value
  const uploadTargetPath = currentPath.value
  uploadLoading.value = true
  uploadProgress.value = 0
  try {
    // 1) 任意大小：multipart 流式上传到服务端 outgoing（本地无限 / 远程默认 1GB）
    const uploadRes = await uploadOutgoingFile(file, ({ loaded, total }) => {
      const denom = total || file.size || 1
      uploadProgress.value = Math.min(99, Math.floor((loaded / denom) * 100))
    })
    // 2) 复用文件下发管线投递到单台或多台设备（进度见任务面板）
    if (syncModeEnabled.value && syncTargetIds.value.length > 0) {
      const targetSaveDir =
        uploadUsePortable.value && currentPortablePath.value
          ? currentPortablePath.value
          : uploadTargetPath
      const pushRes = await batchPushFile({
        device_ids: syncTargetIds.value,
        file_id: uploadRes.file.file_id,
        save_dir: targetSaveDir,
        filename: file.name,
        overwrite: uploadOverwrite.value,
      })
      if (pushRes?.ok) {
        uploadProgress.value = 100
        fileTransferStore.seedDispatchTask({
          file_id: pushRes.file?.file_id || uploadRes.file.file_id,
          filename: uploadRes.file.filename || file.name,
          save_as: pushRes.save_as || file.name,
          size: uploadRes.file.size,
          sha256: uploadRes.file.sha256,
          target_device_ids: pushRes.target_device_ids || syncTargetIds.value,
          results: pushRes.results,
        })
        ElMessage.success(`已向 ${syncTargetIds.value.length} 台设备发起同步上传，进度见右侧任务面板`)
        showUploadDialog.value = false
        uploadFile.value = null
        uploadOverwrite.value = false
        scheduleUploadRefresh(uploadDeviceId, uploadTargetPath)
      } else {
        ElMessage.error(pushRes?.detail || '同步上传失败')
      }
      return
    }

    const pushRes = await remotePushFile({
      device_id: uploadDeviceId,
      file_id: uploadRes.file.file_id,
      save_dir: uploadTargetPath,
      filename: file.name,
      overwrite: uploadOverwrite.value,
    })
    if (pushRes.ok) {
      uploadProgress.value = 100
      // 把这次推送塞进右侧任务面板并打开抽屉，否则「进度见右侧任务面板」会指向一个空面板。
      fileTransferStore.addRemotePushTask({
        file_id: pushRes.file_id || uploadRes.file.file_id,
        filename: uploadRes.file.filename || file.name,
        device_id: uploadDeviceId,
        save_as: pushRes.save_as || file.name,
        size: uploadRes.file.size,
        sha256: uploadRes.file.sha256,
        queued: pushRes.queued,
      })
      ElMessage.success(pushRes.queued ? '设备离线，已排队，上线后自动投递' : '已开始上传，进度见右侧任务面板')
      showUploadDialog.value = false
      uploadFile.value = null
      uploadOverwrite.value = false
      // 投递为客户端后台下载，稍后刷新可见新文件
      scheduleUploadRefresh(uploadDeviceId, uploadTargetPath)
    } else {
      ElMessage.error(pushRes.detail || '上传失败')
    }
  } catch (e: any) {
    ElMessage.error(e?.message || '上传失败')
  } finally {
    uploadLoading.value = false
  }
}

// ===== 锁定/解锁 =====
async function doLock(paths: string[], deviceIds: string[], level: 'readonly' | 'deny_all') {
  try {
    const res = await lockFiles({ device_ids: deviceIds, paths, level })
    if (res.ok) {
      const deviceCount = deviceIds.length
      ElMessage.success(`已锁定 ${res.created} 个文件${deviceCount > 1 ? `（${deviceCount} 台设备）` : ''}`)
      refresh()
    } else ElMessage.error('锁定失败')
  } catch (e: any) { ElMessage.error(e.message || '锁定失败') }
}
async function doUnlock(paths: string[], deviceIds?: string[]) {
  try {
    const ids = deviceIds || [selectedDeviceId.value]
    const res = await unlockFiles({ device_ids: ids, paths })
    if (res.ok) { ElMessage.success(`已解锁 ${res.deleted} 个文件`); refresh() }
    else ElMessage.error('解锁失败')
  } catch (e: any) { ElMessage.error(e.message || '解锁失败') }
}

const lockDialog = reactive({
  visible: false, saving: false, paths: [] as string[],
  level: 'readonly' as 'readonly' | 'deny_all', scope: 'current' as 'current' | 'online',
})
function promptLock(paths: string[]) {
  if (!paths.length) return
  lockDialog.paths = paths
  lockDialog.level = 'readonly'
  lockDialog.scope = 'current'
  lockDialog.visible = true
}
async function confirmLock() {
  if (lockDialog.saving) return
  const deviceIds = lockDialog.scope === 'online'
    ? onlineDevices.value.map(d => d.id)
    : [selectedDeviceId.value]
  lockDialog.saving = true
  try {
    await doLock(lockDialog.paths, deviceIds, lockDialog.level)
    lockDialog.visible = false
  } finally { lockDialog.saving = false }
}
function lockSelected() {
  if (!selectedRows.value.length) return
  if (syncModeEnabled.value) openBatchOp('lock', selectedRows.value, syncTargetIds.value)
  else promptLock(selectedPaths.value)
}
function unlockSelected() {
  if (!selectedRows.value.length) return
  if (syncModeEnabled.value) openBatchOp('unlock', selectedRows.value, syncTargetIds.value)
  else doUnlock(selectedPaths.value)
}

// ===== 删除 =====
async function doDelete(paths: string[]) {
  const targetDeviceId = selectedDeviceId.value
  deleteLoading.value = true
  try {
    const res = await deleteFiles({ device_id: targetDeviceId, paths })
    if (res.ok) {
      ElMessage.success(`删除 ${res.success_count} 个，失败 ${res.fail_count} 个`)
      if (selectedDeviceId.value === targetDeviceId) refresh()
    } else ElMessage.error('删除失败')
  } catch (e: any) { ElMessage.error(e.message || '删除失败') }
  finally { deleteLoading.value = false }
}
async function deleteSelected() {
  const nonLocked = selectedRows.value.filter(r => !r.is_locked).map(r => r.path)
  if (!nonLocked.length) { ElMessage.warning('所选文件均已锁定'); return }
  await doDelete(nonLocked)
}

// ===== 下发/回收快捷 =====
function dispatchToHere() {
  if (!currentPath.value) return
  fileTransferStore.dispatchSaveDir = currentPortablePath.value || currentPath.value
  router.push('/files/dispatch')
  ElMessage.success('已设置下发保存位置')
}
function collectFromHere() {
  if (!currentPath.value) return
  fileTransferStore.collectSourceDir = currentPortablePath.value || currentPath.value
  fileTransferStore.collectSourcePaths = []
  router.push('/files/collect')
  ElMessage.success('已设置回收源路径')
}

// ===== 键盘快捷键 =====
function handleKeydown(e: KeyboardEvent) {
  if (!selectedDeviceId.value) return
  if (deviceCopyDialog.visible || batchOpDialog.visible || syncScopeDialogVisible.value || showMkdirDialog.value || showUploadDialog.value) {
    return
  }
  if (e.key === 'F2' && selectedRows.value.length === 1) {
    e.preventDefault()
    if (syncModeEnabled.value) openBatchOp('rename', [selectedRows.value[0]], syncTargetIds.value)
    else startRename(selectedRows.value[0])
  }
  if (e.key === 'Delete' && selectedRows.value.length > 0) {
    e.preventDefault()
    if (syncModeEnabled.value) {
      openBatchOp('delete', selectedRows.value, syncTargetIds.value)
      return
    }
    const nonLocked = selectedRows.value.filter(r => !r.is_locked).map(r => r.path)
    if (nonLocked.length) {
      ElMessageBox.confirm(`确定删除 ${nonLocked.length} 个文件？`, '删除确认', { type: 'warning' })
        .then(() => doDelete(nonLocked)).catch(() => {})
    }
  }
  if (e.key === 'F5') { e.preventDefault(); refresh() }
}

function applyDeviceQuery() {
  const deviceId = route.query.device as string
  if (deviceId && deviceId !== selectedDeviceId.value) {
    selectedDeviceId.value = deviceId
    handleDeviceChange()
  }
}

onMounted(() => {
  loadDevices().then(() => applyDeviceQuery())
  document.addEventListener('keydown', handleKeydown)
  // 空闲时预取 Monaco（文本查看器）chunk，使首次「查看文本文件」无需现场等待下载。
  const idle = (window as any).requestIdleCallback as
    | ((cb: () => void, opts?: { timeout?: number }) => number)
    | undefined
  if (idle) idle(() => preloadMonaco(), { timeout: 3000 })
  else setTimeout(() => preloadMonaco(), 1500)
})

// 从仪表盘右键跳转时，query 变化自动选中设备并刷新
watch(() => route.query.device, () => applyDeviceQuery())
onUnmounted(() => {
  if (uploadRefreshTimer) {
    clearTimeout(uploadRefreshTimer)
    uploadRefreshTimer = null
  }
  document.removeEventListener('keydown', handleKeydown)
})
</script>

<style scoped lang="scss">
.file-manager {
  min-height: 400px;
}

/* card header: title + actions side by side */
.card-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
}

.fm-title { font-weight: 600; font-size: 16px; }
.fm-header-actions {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}

.empty-state { padding: 60px 0; }

.sync-mode-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  margin-bottom: 10px;
  border-radius: 8px;
  border: 1px solid rgba(230, 162, 60, 0.45);
  background: rgba(230, 162, 60, 0.1);
  font-size: 13px;
  color: var(--text-primary);
}

.sync-banner-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.sync-banner-actions {
  display: flex;
  gap: 6px;
}

.fm-shortcuts {
  display: flex;
  gap: 4px;
  padding: 4px 0;
  flex-wrap: wrap;
  border-bottom: 1px solid var(--line);
  margin-bottom: 8px;
}

.fm-path-nav {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 8px 0;
  margin-bottom: 4px;
}

.file-name {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;

  &.is-hidden { opacity: 0.6; }
  .icon-folder { color: var(--warning); font-size: 18px; flex-shrink: 0; }
  .icon-file { color: var(--ink-400); font-size: 18px; flex-shrink: 0; }
  .icon-lock { color: var(--warning); font-size: 14px; margin-left: 4px; flex-shrink: 0; }
}

.file-name-link {
  padding: 0;
  border: none;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;

  &:hover {
    color: var(--brand);
    text-decoration: underline;
  }
}

.file-name--mobile {
  .file-name-text {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .rename-inline-input {
    width: 100%;
    max-width: 220px;
  }
}

.fm-more-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 36px;
  min-height: 36px;
  padding: 0;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-500);
  cursor: pointer;
  transition: background 0.15s, color 0.15s, border-color 0.15s;

  &:hover,
  &:active {
    background: var(--surface-2);
    border-color: var(--line);
    color: var(--ink-900);
  }
}

.fm-mobile-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-height: 80px;
}

.fm-mobile-select-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 8px;
  border-radius: 8px;
  background: var(--surface-2);
  border: 1px solid var(--line);
}

.is-locked-card {
  border-color: color-mix(in srgb, var(--warn) 45%, var(--line));
  background: color-mix(in srgb, var(--warn) 6%, var(--surface));
}

.muted { color: var(--text-muted); }

.fm-pagination {
  display: flex;
  justify-content: center;
  padding: 12px 0;
}

.fm-batch-bar {
  position: sticky;
  bottom: 0;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 10px 16px;
  background: var(--bg-panel);
  border-top: 1px solid var(--border-color);
  border-radius: 0 0 4px 4px;

  .batch-info { font-weight: 500; margin-right: 8px; font-size: 13px; }
}

// 右键菜单样式已迁移到 ContextMenu.vue + styles/index.scss (全局)

// 锁定行高亮
:deep(.row-locked) {
  background-color: rgba(230, 162, 60, 0.06) !important;
}

// 上传对话框
.upload-info {
  margin-bottom: 12px;
  padding: 8px 12px;
  background: var(--surface-2);
  border-radius: 6px;
  font-size: 13px;
  color: var(--ink-500);
}

// 锁定对话框
.lock-dialog-hint {
  margin: 0 0 12px;
  font-size: 13px;
  color: var(--ink-500);
}

@media (hover: none), (pointer: coarse) {
  .fm-more-btn--table {
    opacity: 1;
    color: var(--ink-700);
  }
}

@media (max-width: 900px) {
  .fm-header-actions {
    width: 100%;

    .el-select {
      width: 100% !important;
      flex: 1 1 100%;
      min-width: 0;
    }

    .fm-search-input {
      width: 100% !important;
      flex: 1 1 100%;
      min-width: 0;
    }
  }

  .fm-batch-bar {
    padding: 10px 12px;
  }
}
</style>

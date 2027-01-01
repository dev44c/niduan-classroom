<template>
  <el-dialog
    v-model="visible"
    :title="props.dialogTitle || '远程浏览 - 选择回收路径'"
    width="720px"
    :close-on-click-modal="false"
    destroy-on-close
    @closed="handleClosed"
  >
    <div class="browse-dialog">
      <!-- 设备选择 -->
      <div class="browse-toolbar">
        <el-select
          v-model="deviceId"
          placeholder="选择设备"
          filterable
          style="width: 220px"
          @change="handleDeviceChange"
        >
          <DeviceOptions :devices="onlineDevices">
            <template #default="{ device }">
              <el-option
                :label="`${device.name} (${device.ip || device.id})`"
                :value="device.id"
              />
            </template>
          </DeviceOptions>
        </el-select>
        <el-button :icon="Refresh" @click="refresh" :loading="loading" :disabled="!deviceId" size="small">
          刷新
        </el-button>
      </div>

      <div v-if="!deviceId" class="empty-state">
        <el-empty description="请选择一个在线设备" :image-size="80" />
      </div>

      <template v-else>
        <!-- 快捷方式 -->
        <div class="browse-shortcuts">
          <el-button
            v-for="sc in shortcuts" :key="sc.path"
            size="small" text
            @click="browsePath(sc.path)"
            :disabled="loading"
          >
            <el-icon><FolderOpened /></el-icon>
            {{ sc.label }}
          </el-button>
        </div>

        <!-- 路径导航 -->
        <div class="path-nav">
          <el-breadcrumb separator="/">
            <el-breadcrumb-item>
              <el-button text type="primary" size="small" @click="browsePath('')">
                <el-icon><HomeFilled /></el-icon>
                根目录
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

        <!-- 当前目录选择按钮 -->
        <div v-if="currentPath" class="current-dir-action">
          <el-tag type="info" size="small">{{ currentPath }}</el-tag>
          <el-button type="primary" size="small" plain @click="selectCurrentDir">
            选择当前目录
          </el-button>
        </div>

        <!-- 文件列表 -->
        <el-table
          ref="tableRef"
          :data="displayEntries"
          v-loading="loading"
          stripe
          max-height="360"
          style="width: 100%"
          @selection-change="handleSelectionChange"
          @row-dblclick="handleRowDblClick"
        >
          <el-table-column v-if="!props.dirOnly" type="selection" width="45" />
          <el-table-column label="名称" min-width="220">
            <template #default="{ row }">
              <div class="file-name">
                <el-icon v-if="row.is_dir" class="folder-icon"><Folder /></el-icon>
                <el-icon v-else class="file-icon"><Document /></el-icon>
                <span>{{ row.name }}</span>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="大小" width="110">
            <template #default="{ row }">
              <span v-if="row.is_dir && row.usage">{{ formatSize(row.usage.free) }} 可用</span>
              <span v-else-if="!row.is_dir">{{ formatSize(row.size) }}</span>
              <span v-else class="muted">-</span>
            </template>
          </el-table-column>
          <el-table-column label="修改时间" width="160">
            <template #default="{ row }">
              <span v-if="row.modified_at">{{ formatTime(row.modified_at) }}</span>
              <span v-else class="muted">-</span>
            </template>
          </el-table-column>
        </el-table>
      </template>
    </div>

    <template #footer>
      <div class="dialog-footer">
        <div class="selection-info" v-if="!props.dirOnly && selectedRows.length > 0">
          已选 {{ selectedRows.length }} 项
        </div>
        <el-button @click="visible = false">取消</el-button>
        <el-button
          v-if="!props.dirOnly"
          type="primary"
          :disabled="selectedRows.length === 0 && !currentPath"
          @click="confirmSelection"
        >
          确认选择
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script lang="ts">
export interface BrowseSelection {
  deviceId: string
  /** 如果用户选了具体文件/目录，这里是路径列表；否则为空表示选的是当前目录 */
  paths: string[]
  /** 当前浏览目录路径（当 paths 为空时作为 source_dir） */
  currentDir: string
}
</script>

<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { Refresh, HomeFilled, Back, Folder, FolderOpened, Document } from '@element-plus/icons-vue'
import {
  browseDirectory,
  formatFileSize,
  type DirectoryEntry,
} from '@/api/filemanager'
import { getDevices, type Device } from '@/api/devices'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import { createLatestRequest } from '@/utils/latestRequest'

const props = defineProps<{
  modelValue: boolean
  /** 预选设备 ID（可选） */
  defaultDeviceId?: string
  /** 对话框标题（可选） */
  dialogTitle?: string
  /** 仅选择目录模式：隐藏文件多选，只允许选择当前目录或双击进入子目录（可选） */
  dirOnly?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'confirm', selection: BrowseSelection): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (val) => emit('update:modelValue', val),
})

const loading = ref(false)
const devices = ref<Device[]>([])
const deviceId = ref('')
const currentPath = ref('')
const parentPath = ref<string | null>(null)
const entries = ref<DirectoryEntry[]>([])
const selectedRows = ref<DirectoryEntry[]>([])
const tableRef = ref()

const shortcuts = [
  { label: '桌面', path: '~desktop' },
  { label: '文档', path: '~documents' },
  { label: '下载', path: '~downloads' },
  { label: '图片', path: '~pictures' },
]

const onlineDevices = computed(() => devices.value.filter(d => d.online))

const displayEntries = computed(() => {
  if (props.dirOnly) {
    return entries.value.filter(e => e.is_dir)
  }
  return entries.value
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

function formatSize(bytes: number): string {
  return formatFileSize(bytes)
}

function formatTime(iso: string): string {
  if (!iso) return '-'
  return new Date(iso).toLocaleString('zh-CN', { hour12: false })
}

const devicesGuard = createLatestRequest()
const browseGuard = createLatestRequest()

async function loadDevices() {
  const token = devicesGuard.next()
  try {
    const resp = await getDevices()
    if (!devicesGuard.isCurrent(token)) return
    if (resp.ok && resp.devices) {
      devices.value = resp.devices
    }
  } catch { /* ignore */ }
}

async function browsePath(path: string) {
  if (!deviceId.value) {
    browseGuard.invalidate()
    loading.value = false
    return
  }
  const token = browseGuard.next()
  loading.value = true
  try {
    const resp = await browseDirectory({
      device_id: deviceId.value,
      path,
      page: 1,
      page_size: 200,
    })
    if (!browseGuard.isCurrent(token)) return
    if (resp.ok) {
      currentPath.value = resp.path
      parentPath.value = resp.parent
      entries.value = resp.entries
      selectedRows.value = []
    }
  } catch { /* ignore */ }
  finally {
    if (browseGuard.isCurrent(token)) {
      loading.value = false
    }
  }
}

function handleDeviceChange() {
  currentPath.value = ''
  parentPath.value = null
  entries.value = []
  selectedRows.value = []
  if (!deviceId.value) {
    browseGuard.invalidate()
    loading.value = false
    return
  }
  browsePath('')
}

function refresh() { browsePath(currentPath.value) }

function goUp() {
  if (parentPath.value !== null) {
    browsePath(parentPath.value)
  } else if (currentPath.value) {
    browsePath('')
  }
}

function handleSelectionChange(rows: DirectoryEntry[]) {
  selectedRows.value = rows
}

function handleRowDblClick(row: DirectoryEntry) {
  if (row.is_dir) browsePath(row.path)
}

function selectCurrentDir() {
  if (!currentPath.value || !deviceId.value) return
  emit('confirm', {
    deviceId: deviceId.value,
    paths: [],
    currentDir: currentPath.value,
  })
  visible.value = false
}

function confirmSelection() {
  if (!deviceId.value) return
  if (selectedRows.value.length > 0) {
    emit('confirm', {
      deviceId: deviceId.value,
      paths: selectedRows.value.map(r => r.path),
      currentDir: currentPath.value,
    })
  } else if (currentPath.value) {
    // 没有选具体项，选择当前目录
    emit('confirm', {
      deviceId: deviceId.value,
      paths: [],
      currentDir: currentPath.value,
    })
  }
  visible.value = false
}

function handleClosed() {
  devicesGuard.invalidate()
  browseGuard.invalidate()
  loading.value = false
  selectedRows.value = []
}

// 打开时加载设备
watch(visible, (val) => {
  if (val) {
    loadDevices()
    if (props.defaultDeviceId) {
      deviceId.value = props.defaultDeviceId
      browsePath('')
    }
  } else {
    devicesGuard.invalidate()
    browseGuard.invalidate()
    loading.value = false
  }
})
</script>

<style scoped lang="scss">
.browse-dialog {
  min-height: 300px;
}

.browse-toolbar {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 12px;
}

.empty-state {
  padding: 40px 0;
}

.browse-shortcuts {
  display: flex;
  gap: 4px;
  padding: 4px 0;
  flex-wrap: wrap;
  border-bottom: 1px solid var(--border-color);
}

.path-nav {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 8px 0;
  margin-bottom: 8px;
  border-bottom: 1px solid var(--border-color);
}

.current-dir-action {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 8px 12px;
  margin-bottom: 8px;
  background: var(--bg-muted);
  border-radius: 6px;
}

.file-name {
  display: flex;
  align-items: center;
  gap: 6px;

  .folder-icon {
    color: #f5a623;
    font-size: 16px;
  }

  .file-icon {
    color: #909399;
    font-size: 16px;
  }
}

.muted {
  color: var(--text-muted);
}

.dialog-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;

  .selection-info {
    margin-right: auto;
    font-size: 13px;
    color: var(--text-secondary);
    font-weight: 500;
  }
}
</style>

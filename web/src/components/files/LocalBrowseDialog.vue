<template>
  <el-dialog
    v-model="visible"
    title="选择本机文件"
    width="720px"
    :close-on-click-modal="false"
    destroy-on-close
    @closed="handleClosed"
  >
    <div class="browse-dialog">
      <!-- 快捷方式 -->
      <div class="browse-shortcuts">
        <el-button size="small" text @click="browsePath('')" :disabled="loading">
          <el-icon><HomeFilled /></el-icon>
          根目录
        </el-button>
        <el-button
          v-for="sc in shortcuts" :key="sc.path"
          size="small" text
          @click="browsePath(sc.path)"
          :disabled="loading"
        >
          <el-icon><FolderOpened /></el-icon>
          {{ sc.label }}
        </el-button>
        <el-button :icon="Refresh" @click="refresh" :loading="loading" size="small" style="margin-left: auto">
          刷新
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
          <el-breadcrumb-item>
            <span class="muted">{{ currentPath || '(驱动器列表)' }}</span>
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

      <!-- 文件列表 -->
      <el-table
        :data="entries"
        v-loading="loading"
        stripe
        max-height="380"
        style="width: 100%"
        @selection-change="handleSelectionChange"
        @row-dblclick="handleRowDblClick"
      >
        <el-table-column type="selection" width="45" :selectable="(r: LocalDirEntry) => !r.is_dir" />
        <el-table-column label="名称" min-width="240">
          <template #default="{ row }">
            <div class="file-name">
              <el-icon v-if="row.is_dir" class="folder-icon"><Folder /></el-icon>
              <el-icon v-else class="file-icon"><Document /></el-icon>
              <span>{{ row.name }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="大小" width="120">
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
    </div>

    <template #footer>
      <div class="dialog-footer">
        <div class="selection-info" v-if="selectedRows.length > 0">
          已选 {{ selectedRows.length }} 个文件 · {{ formatSize(totalSelectedSize) }}
        </div>
        <el-button @click="visible = false">取消</el-button>
        <el-button
          type="primary"
          :disabled="selectedRows.length === 0"
          @click="confirmSelection"
        >
          确认选择
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script lang="ts">
export interface LocalBrowseSelection {
  paths: string[]
  files: Array<{ name: string; path: string; size: number }>
}
</script>

<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Refresh, HomeFilled, Back, Folder, FolderOpened, Document } from '@element-plus/icons-vue'
import { localBrowse, type LocalDirEntry } from '@/api/files'
import { extractApiErrorMessage } from '@/api/error'
import { createLatestRequest } from '@/utils/latestRequest'

const props = defineProps<{
  modelValue: boolean
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'confirm', selection: LocalBrowseSelection): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (val) => emit('update:modelValue', val),
})

const loading = ref(false)
const currentPath = ref('')
const parentPath = ref<string | null>(null)
const entries = ref<LocalDirEntry[]>([])
const selectedRows = ref<LocalDirEntry[]>([])

const shortcuts = [
  { label: '桌面', path: '~desktop' },
  { label: '文档', path: '~documents' },
  { label: '下载', path: '~downloads' },
  { label: '图片', path: '~pictures' },
]

const totalSelectedSize = computed(() =>
  selectedRows.value.reduce((acc, f) => acc + (Number(f.size) || 0), 0)
)

function formatSize(bytes: number): string {
  const n = Number(bytes) || 0
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`
}

function formatTime(iso: string): string {
  if (!iso) return '-'
  return new Date(iso).toLocaleString('zh-CN', { hour12: false })
}

const browseGuard = createLatestRequest()

async function browsePath(path: string) {
  const token = browseGuard.next()
  loading.value = true
  try {
    const resp = await localBrowse(path)
    if (!browseGuard.isCurrent(token)) return
    if (resp.ok) {
      currentPath.value = resp.path
      parentPath.value = resp.parent
      entries.value = resp.entries
      selectedRows.value = []
    }
  } catch (err) {
    if (!browseGuard.isCurrent(token)) return
    ElMessage.error(extractApiErrorMessage(err) || '读取目录失败')
  } finally {
    if (browseGuard.isCurrent(token)) {
      loading.value = false
    }
  }
}

function refresh() { browsePath(currentPath.value) }

function goUp() {
  if (parentPath.value !== null) {
    browsePath(parentPath.value)
  } else if (currentPath.value) {
    browsePath('')
  }
}

function handleSelectionChange(rows: LocalDirEntry[]) {
  selectedRows.value = rows.filter(r => !r.is_dir)
}

function handleRowDblClick(row: LocalDirEntry) {
  if (row.is_dir) browsePath(row.path)
}

function confirmSelection() {
  if (selectedRows.value.length === 0) return
  emit('confirm', {
    paths: selectedRows.value.map(r => r.path),
    files: selectedRows.value.map(r => ({ name: r.name, path: r.path, size: r.size })),
  })
  visible.value = false
}

function handleClosed() {
  browseGuard.invalidate()
  loading.value = false
  selectedRows.value = []
}

watch(visible, (val) => {
  if (val) {
    browsePath('')
  } else {
    browseGuard.invalidate()
    loading.value = false
  }
})
</script>

<style scoped lang="scss">
.browse-dialog {
  min-height: 320px;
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

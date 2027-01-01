<template>
  <div class="submissions-page">
    <UiCard>
      <template #header>
        <div class="card-hd">
          <span>回收记录</span>
          <div class="card-hd-actions">
            <el-popconfirm
              v-if="store.selectedCollection"
              title="确定删除该批次的所有回收记录？此操作不可恢复！"
              confirm-button-text="确认删除"
              confirm-button-type="danger"
              @confirm="handleDeleteCollection"
            >
              <template #reference>
                <UiButton variant="danger" :loading="store.deleteLoading" :disabled="!store.selectedCollection">
                  <template #icon><UiIcon name="trash" :size="14" /></template>
                  清空当前批次
                </UiButton>
              </template>
            </el-popconfirm>
            <UiButton :loading="store.collectionsLoading" @click="refreshCollections">
              <template #icon><UiIcon name="refresh" /></template>
              刷新
            </UiButton>
          </div>
        </div>
      </template>

      <UiToolbar>
        <template #filters>
          <el-select
            v-model="store.selectedCollection"
            class="collection-select"
            filterable
            clearable
            placeholder="选择回收批次"
            style="width: 280px"
            @change="handleCollectionChange"
          >
            <el-option
              v-for="c in store.collections"
              :key="c.name"
              :value="c.name"
            >
              <div class="collection-option">
                <span class="name">{{ c.name }}</span>
                <span class="stats">{{ c.device_count }} 台 / {{ c.file_count }} 份</span>
              </div>
            </el-option>
          </el-select>

          <UiSearchInput
            v-model="searchQuery"
            placeholder="搜索设备/文件名"
            @update:model-value="handleSearch"
          />

          <UiSearchInput
            v-model="deviceIdFilter"
            placeholder="按设备ID筛选"
            @update:model-value="handleSearch"
          />
        </template>
        <template #right>
          <UiButton
            :disabled="!store.selectedCollection"
            :loading="store.submissionsLoading"
            @click="refreshSubmissions"
          >
            <template #icon><UiIcon name="refresh" /></template>
            刷新列表
          </UiButton>
          <UiButton
            variant="primary"
            :disabled="!store.selectedCollection || store.submissions.length === 0"
            :loading="bundleAllLoading"
            @click="bundleDownloadAll"
          >
            <template #icon><UiIcon name="download" /></template>
            打包下载全部
          </UiButton>
        </template>
      </UiToolbar>

      <div v-if="!store.selectedCollection" class="empty-hint">
        请先选择回收批次
      </div>

      <template v-else>
        <div v-if="isMobile" v-loading="store.submissionsLoading" class="mobile-card-list">
          <div v-if="paginatedSubmissions.length > 0" class="mobile-select-bar">
            <el-checkbox
              :model-value="allPageSelected"
              :indeterminate="pageSelectedCount > 0 && !allPageSelected"
              @change="toggleAllPageSelected"
            >
              全选本页 ({{ paginatedSubmissions.length }})
            </el-checkbox>
          </div>
          <MobileListCard
            v-for="row in paginatedSubmissions"
            :key="submissionKey(row)"
            class="stack-actions-card"
            :selectable="true"
            :selected="isSubmissionSelected(row)"
            @update:selected="(val: boolean) => toggleSubmissionSelected(row, val)"
          >
            <template #title>{{ row.filename }}</template>
            <template #meta>
              <span class="device-cell">
                <el-icon><Monitor /></el-icon>
                <span>{{ deviceNameMap[row.device_id] || row.device_id }}</span>
              </span>
              <span>{{ prettyBytes(row.size) }}</span>
              <span>{{ row.uploaded_at }}</span>
            </template>
            <template #actions>
              <el-button type="primary" plain size="small" @click="downloadOne(row)">
                下载
              </el-button>
              <el-popconfirm
                title="确定删除此回收文件？"
                confirm-button-text="删除"
                confirm-button-type="danger"
                @confirm="deleteOne(row)"
              >
                <template #reference>
                  <el-button type="danger" plain size="small">
                    删除
                  </el-button>
                </template>
              </el-popconfirm>
            </template>
          </MobileListCard>
          <el-empty v-if="!store.submissionsLoading && paginatedSubmissions.length === 0" description="暂无回收文件" :image-size="64" />
        </div>
        <el-table
          v-else
          v-loading="store.submissionsLoading"
          :data="paginatedSubmissions"
          stripe
          style="width: 100%"
          @selection-change="handleSelectionChange"
        >
          <el-table-column type="selection" width="50" />
          <el-table-column prop="device_id" label="设备" min-width="160">
            <template #default="{ row }">
              <div class="device-cell">
                <el-icon><Monitor /></el-icon>
                <span>{{ deviceNameMap[row.device_id] || row.device_id }}</span>
              </div>
            </template>
          </el-table-column>
          <el-table-column prop="filename" label="文件名" min-width="220" show-overflow-tooltip />
          <el-table-column prop="size" label="大小" width="100">
            <template #default="{ row }">
              {{ prettyBytes(row.size) }}
            </template>
          </el-table-column>
          <el-table-column prop="uploaded_at" label="上传时间" width="180" />
          <el-table-column label="操作" width="140" fixed="right">
            <template #default="{ row }">
              <el-button text type="primary" size="small" @click="downloadOne(row)">
                下载
              </el-button>
              <el-popconfirm
                title="确定删除此回收文件？"
                confirm-button-text="删除"
                confirm-button-type="danger"
                @confirm="deleteOne(row)"
              >
                <template #reference>
                  <el-button text type="danger" size="small">
                    删除
                  </el-button>
                </template>
              </el-popconfirm>
            </template>
          </el-table-column>
        </el-table>
        <el-pagination
          style="margin-top: 16px"
          :current-page="submissionsPage"
          :page-size="submissionsPageSize"
          :total="submissionsTotal"
          :page-sizes="[20, 50, 100]"
          :layout="isMobile ? 'total, prev, pager, next' : 'total, sizes, prev, pager, next'"
          @current-change="handleSubmissionsPageChange"
          @size-change="handleSubmissionsSizeChange"
        />

        <div class="browser-footer">
          <div class="selected-info">
            已选 {{ store.selectedSubmissions.length }} 项
            <span v-if="store.selectedSubmissions.length > 0">
              （共 {{ selectedTotalSize }}）
            </span>
          </div>
          <div class="footer-actions">
            <el-popconfirm
              v-if="store.selectedSubmissions.length > 0"
              :title="`确定删除所选的 ${store.selectedSubmissions.length} 个回收文件？`"
              confirm-button-text="确认删除"
              confirm-button-type="danger"
              @confirm="deleteSelected"
            >
              <template #reference>
                <UiButton
                  variant="danger"
                  :disabled="store.selectedSubmissions.length === 0"
                  :loading="store.deleteLoading"
                >
                  <template #icon><UiIcon name="trash" :size="14" /></template>
                  删除所选
                </UiButton>
              </template>
            </el-popconfirm>
            <UiButton
              variant="primary"
              :disabled="store.selectedSubmissions.length === 0"
              :loading="store.bundleLoading"
              @click="bundleDownload"
            >
              <template #icon><UiIcon name="download" /></template>
              打包下载所选
            </UiButton>
          </div>
        </div>
      </template>
    </UiCard>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { usePagination } from '@/composables/usePagination'
import { ElMessage } from 'element-plus'
import { Monitor } from '@element-plus/icons-vue'
import { useFileTransferStore } from '@/stores/fileTransfer'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'
import { extractApiErrorMessage } from '@/api/error'
import * as filesApi from '@/api/files'
import type { SubmissionItem } from '@/api/files'
import UiCard from '@/components/ui/UiCard.vue'
import UiToolbar from '@/components/ui/UiToolbar.vue'
import UiButton from '@/components/ui/UiButton.vue'
import UiIcon from '@/components/ui/UiIcon.vue'
import UiSearchInput from '@/components/ui/UiSearchInput.vue'
import MobileListCard from '@/components/common/MobileListCard.vue'
import { useIsMobile } from '@/utils/responsive'

const isMobile = useIsMobile(900)
const store = useFileTransferStore()
const devicesStore = useDevicesStore()

const submissionsData = computed(() => store.submissions)
const {
  currentPage: submissionsPage,
  pageSize: submissionsPageSize,
  total: submissionsTotal,
  paginatedData: paginatedSubmissions,
  handlePageChange: handleSubmissionsPageChange,
  handleSizeChange: handleSubmissionsSizeChange,
} = usePagination(submissionsData, 20)

const searchQuery = ref('')
const deviceIdFilter = ref('')
const bundleAllLoading = ref(false)
let searchTimer: number | null = null

const deviceNameMap = computed(() => {
  const map: Record<string, string> = {}
  for (const d of devicesStore.devices) {
    map[d.id] = deviceDisplayName(d)
  }
  return map
})

const selectedTotalSize = computed(() => {
  const total = store.selectedSubmissions.reduce((sum, item) => sum + item.size, 0)
  return prettyBytes(total)
})

function prettyBytes(n: number): string {
  if (!Number.isFinite(n) || n < 0) return '-'
  const units = ['B', 'KB', 'MB', 'GB']
  let v = n
  let u = 0
  while (v >= 1024 && u < units.length - 1) {
    v = v / 1024
    u += 1
  }
  const digits = u === 0 ? 0 : 1
  return `${v.toFixed(digits)} ${units[u]}`
}

async function refreshCollections() {
  try {
    await store.loadCollections()
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '加载批次列表失败'))
  }
}

async function refreshSubmissions() {
  if (!store.selectedCollection) {
    store.clearSubmissions()
    return
  }
  try {
    await store.loadSubmissions(
      store.selectedCollection,
      searchQuery.value.trim() || undefined,
      deviceIdFilter.value.trim() || undefined
    )
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '加载回收记录失败'))
  }
}

function handleCollectionChange() {
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
  searchQuery.value = ''
  deviceIdFilter.value = ''
  if (store.selectedCollection) {
    refreshSubmissions()
  } else {
    store.clearSubmissions()
  }
}

function handleSearch() {
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
  searchTimer = window.setTimeout(() => {
    searchTimer = null
    refreshSubmissions()
  }, 300)
}

function handleSelectionChange(selection: SubmissionItem[]) {
  store.selectedSubmissions = selection
}

function submissionKey(item: SubmissionItem): string {
  return `${item.device_id}::${item.filename}`
}

function isSubmissionSelected(item: SubmissionItem): boolean {
  const key = submissionKey(item)
  return store.selectedSubmissions.some(s => submissionKey(s) === key)
}

function toggleSubmissionSelected(item: SubmissionItem, checked: boolean) {
  const key = submissionKey(item)
  if (checked) {
    if (!isSubmissionSelected(item)) {
      store.selectedSubmissions = [...store.selectedSubmissions, item]
    }
  } else {
    store.selectedSubmissions = store.selectedSubmissions.filter(s => submissionKey(s) !== key)
  }
}

const pageSelectedCount = computed(() =>
  paginatedSubmissions.value.filter(item => isSubmissionSelected(item)).length
)

const allPageSelected = computed(() =>
  paginatedSubmissions.value.length > 0 && pageSelectedCount.value === paginatedSubmissions.value.length
)

function toggleAllPageSelected(val: unknown) {
  const checked = Boolean(val)
  const pageKeys = new Set(paginatedSubmissions.value.map(submissionKey))
  const others = store.selectedSubmissions.filter(s => !pageKeys.has(submissionKey(s)))
  store.selectedSubmissions = checked ? [...others, ...paginatedSubmissions.value] : others
}

async function downloadOne(item: SubmissionItem) {
  try {
    const blob = await store.downloadSubmission(item)
    saveBlobAs(blob, item.filename)
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '下载失败'))
  }
}

async function bundleDownload() {
  if (store.selectedSubmissions.length === 0) return

  if (store.selectedSubmissions.length > 200) {
    ElMessage.warning('打包下载最多支持 200 个文件')
    return
  }

  try {
    const blob = await store.bundleDownloadSelected()
    if (blob) {
      const now = new Date()
      const ts = now.toISOString().slice(0, 19).replace('T', '_').replace(/:/g, '-')
      const filename = `submissions_${store.selectedCollection}_${ts}.zip`
      saveBlobAs(blob, filename)
      ElMessage.success('打包完成')
    }
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '打包下载失败'))
  }
}

async function bundleDownloadAll() {
  if (!store.selectedCollection || store.submissions.length === 0) return

  if (store.submissions.length > 500) {
    ElMessage.warning('当前批次文件过多（超过 500），请筛选后分批下载')
    return
  }

  bundleAllLoading.value = true
  try {
    const now = new Date()
    const ts = now.toISOString().slice(0, 19).replace('T', '_').replace(/:/g, '-')
    const bundleName = `submissions_${store.selectedCollection}_all_${ts}.zip`

    const blob = await filesApi.bundleSubmissions({
      collection: store.selectedCollection,
      bundle_name: bundleName,
      items: store.submissions.map(r => ({
        device_id: r.device_id,
        filename: r.filename,
      })),
    })
    if (blob) {
      saveBlobAs(blob as unknown as Blob, bundleName)
      ElMessage.success('打包完成')
    }
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '打包下载失败'))
  } finally {
    bundleAllLoading.value = false
  }
}

async function deleteOne(item: SubmissionItem) {
  try {
    const res = await filesApi.deleteSubmissions({
      collection: store.selectedCollection,
      items: [{ device_id: item.device_id, filename: item.filename }],
    })
    if (res.deleted > 0) {
      ElMessage.success('删除成功')
      await refreshSubmissions()
      await refreshCollections()
    } else {
      ElMessage.error('删除失败')
    }
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '删除失败'))
  }
}

async function deleteSelected() {
  if (store.selectedSubmissions.length === 0) return
  try {
    const { deleted, failed } = await store.deleteSelectedSubmissions()
    if (deleted > 0 && failed === 0) {
      ElMessage.success(`已删除 ${deleted} 个文件`)
    } else if (deleted > 0) {
      ElMessage.warning(`已删除 ${deleted} 个，失败 ${failed} 个`)
    } else {
      ElMessage.error('删除失败')
    }
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '删除失败'))
  }
}

async function handleDeleteCollection() {
  try {
    const ok = await store.deleteEntireCollection()
    if (ok) {
      ElMessage.success('批次已清空')
    } else {
      ElMessage.error('清空失败')
    }
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '清空失败'))
  }
}

function saveBlobAs(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = safeFilename(filename)
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function safeFilename(name: string): string {
  return String(name || 'download.bin')
    .replace(/[<>:"/\\|?*]/g, '_')
    .replace(/\s+/g, ' ')
    .trim()
}

onMounted(async () => {
  await refreshCollections()
  // 如果已有选中的批次，加载其文件列表
  if (store.selectedCollection) {
    await refreshSubmissions()
  }
})

onBeforeUnmount(() => {
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
})
</script>

<style scoped lang="scss">
.submissions-page {
  min-height: 400px;
}

.card-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  font-weight: 600;
  width: 100%;

  .card-hd-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }
}

.collection-option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;

  .name {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .stats {
    flex-shrink: 0;
    font-size: 12px;
    color: var(--text-muted);
    margin-left: 12px;
  }
}

.empty-hint {
  padding: 40px;
  text-align: center;
  color: var(--text-muted);
}

.device-cell {
  display: flex;
  align-items: center;
  gap: 6px;

  .el-icon {
    color: var(--accent);
  }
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

.browser-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid var(--border-color);

  .footer-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
}

.selected-info {
  font-size: 14px;
  color: var(--ink-500);
}

@media (max-width: 900px) {
  .collection-select {
    width: 100% !important;
  }

  .browser-footer {
    flex-direction: column;
    gap: 8px;
    align-items: flex-start;

    .footer-actions {
      width: 100%;
    }
  }
}
</style>

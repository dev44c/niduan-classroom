<template>
  <div class="audit-page">
    <UiPageHeader title="操作审计">
      <template #actions>
        <UiButton :loading="loading" @click="fetchLogs">
          <template #icon><UiIcon name="refresh" :size="14" /></template>
          刷新
        </UiButton>
      </template>
    </UiPageHeader>

    <UiToolbar v-if="!isMobile">
      <template #search>
        <UiSearchInput v-model.trim="filters.actor" placeholder="操作者" />
      </template>
      <template #filters>
        <el-input
          v-model.trim="filters.action"
          placeholder="动作 (netguard.sync…)"
          clearable
          style="width: 180px"
        />
        <el-input
          v-model.trim="filters.device_id"
          placeholder="设备ID"
          clearable
          style="width: 160px"
        />
        <el-select
          v-model="filters.result"
          clearable
          style="width: 120px"
          placeholder="结果"
        >
          <el-option label="全部" value="" />
          <el-option label="成功" value="success" />
          <el-option label="失败" value="failed" />
        </el-select>
        <el-input
          v-model.trim="filters.start_time"
          placeholder="开始时间"
          clearable
          style="width: 200px"
        />
        <el-input
          v-model.trim="filters.end_time"
          placeholder="结束时间"
          clearable
          style="width: 200px"
        />
        <el-input-number
          v-model="filters.limit"
          :min="1"
          :max="500"
          :step="50"
          style="width: 130px"
        />
        <UiButton variant="primary" :loading="loading" @click="fetchLogs">查询</UiButton>
        <UiButton @click="resetFilters">重置</UiButton>
      </template>
    </UiToolbar>

    <div v-else class="mobile-filter-box">
      <div class="mobile-filter-bar">
        <UiButton size="sm" @click="mobileFiltersOpen = !mobileFiltersOpen">
          筛选条件{{ activeFilterCount > 0 ? ` (${activeFilterCount})` : '' }}
          {{ mobileFiltersOpen ? '▲' : '▼' }}
        </UiButton>
        <div class="mobile-filter-bar-right">
          <UiButton variant="primary" size="sm" :loading="loading" @click="fetchLogs">查询</UiButton>
          <UiButton size="sm" @click="resetFilters">重置</UiButton>
        </div>
      </div>
      <div v-if="mobileFiltersOpen" class="mobile-filter-panel">
        <el-input v-model.trim="filters.actor" placeholder="操作者" clearable />
        <el-input v-model.trim="filters.action" placeholder="动作 (netguard.sync…)" clearable />
        <el-input v-model.trim="filters.device_id" placeholder="设备ID" clearable />
        <el-select v-model="filters.result" clearable style="width: 100%" placeholder="结果">
          <el-option label="全部" value="" />
          <el-option label="成功" value="success" />
          <el-option label="失败" value="failed" />
        </el-select>
        <el-input v-model.trim="filters.start_time" placeholder="开始时间" clearable />
        <el-input v-model.trim="filters.end_time" placeholder="结束时间" clearable />
        <div class="mobile-limit-row">
          <span class="mobile-limit-label">查询条数</span>
          <el-input-number v-model="filters.limit" :min="1" :max="500" :step="50" style="width: 100%" />
        </div>
      </div>
    </div>

    <el-table v-if="!isMobile" :data="paginatedLogs" v-loading="loading" stripe>
      <el-table-column prop="created_at" label="时间" width="180" />
      <el-table-column prop="actor" label="操作者" width="120" />
      <el-table-column prop="client_ip" label="IP" width="140" />
      <el-table-column label="设备" min-width="170" show-overflow-tooltip>
        <template #default="{ row }">
          <span v-if="row.device_id">{{ nameWithIdFor(row.device_id) }}</span>
          <span v-else>—</span>
        </template>
      </el-table-column>
      <el-table-column prop="action" label="动作" min-width="170" />
      <el-table-column prop="result" label="结果" width="90">
        <template #default="{ row }">
          <el-tag :type="row.result === 'success' ? 'success' : 'danger'" size="small">
            {{ row.result }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="detail" label="说明" min-width="220" />
      <el-table-column prop="user_agent" label="客户端信息" min-width="260" show-overflow-tooltip />
    </el-table>

    <div v-else v-loading="loading" class="mobile-audit-list">
      <MobileListCard
        v-for="(row, idx) in paginatedLogs"
        :key="row.id ?? `${row.created_at}-${idx}`"
      >
        <template #title>{{ row.action }}</template>
        <template #status>
          <el-tag :type="row.result === 'success' ? 'success' : 'danger'" size="small">
            {{ row.result }}
          </el-tag>
        </template>
        <template #meta>
          <span>{{ row.created_at }}</span>
          <span>操作者：{{ row.actor }}</span>
          <span v-if="row.client_ip">IP：{{ row.client_ip }}</span>
          <span v-if="row.device_id">设备：{{ nameWithIdFor(row.device_id) }}</span>
        </template>
        <template v-if="row.detail || row.user_agent" #extra>
          <div v-if="row.detail" class="audit-detail">{{ row.detail }}</div>
          <div v-if="row.user_agent" class="audit-ua">{{ row.user_agent }}</div>
        </template>
      </MobileListCard>
    </div>

    <el-pagination
      style="margin-top: 16px"
      :current-page="currentPage"
      :page-size="pageSize"
      :total="total"
      :page-sizes="[20, 50, 100]"
      :small="isMobile"
      :layout="isMobile ? 'prev, pager, next' : 'total, sizes, prev, pager, next'"
      @current-change="handlePageChange"
      @size-change="handleSizeChange"
    />

    <el-empty v-if="logs.length === 0 && !loading" description="暂无审计记录" />
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'AuditLogs' })
import { computed, onMounted, reactive, ref } from 'vue'
import { usePagination } from '@/composables/usePagination'
import { ElMessage } from 'element-plus'
import { getAuditLogs, type AuditLogItem, type AuditLogQuery } from '@/api/audit'
import { useDevicesStore } from '@/stores/devices'
import { useDeviceLabel } from '@/composables/useDeviceLabel'
import { useIsMobile } from '@/utils/responsive'
import { createLatestRequest } from '@/utils/latestRequest'
import MobileListCard from '@/components/common/MobileListCard.vue'
import { UiPageHeader, UiToolbar, UiSearchInput, UiButton, UiIcon } from '@/components/ui'

const logs = ref<AuditLogItem[]>([])
const loading = ref(false)

const devicesStore = useDevicesStore()
// 审计日志只取设备身份(计算机名(设备id))，不混入设备"当前"签到学生，避免给历史记录张冠李戴
const { nameWithIdFor } = useDeviceLabel()

const {
  currentPage,
  pageSize,
  total,
  paginatedData: paginatedLogs,
  handlePageChange,
  handleSizeChange,
} = usePagination(logs, 20)
const isMobile = useIsMobile(900)
const mobileFiltersOpen = ref(false)

const filters = reactive<Required<AuditLogQuery>>({
  actor: '',
  action: '',
  result: '',
  device_id: '',
  start_time: '',
  end_time: '',
  limit: 100
})

const activeFilterCount = computed(() => {
  let n = 0
  if (filters.actor) n++
  if (filters.action) n++
  if (filters.result) n++
  if (filters.device_id) n++
  if (filters.start_time) n++
  if (filters.end_time) n++
  if (filters.limit !== 100) n++
  return n
})

onMounted(() => {
  fetchLogs()
  if (!devicesStore.devices.length) devicesStore.fetchDevices()
})

function resetFilters() {
  filters.actor = ''
  filters.action = ''
  filters.result = ''
  filters.device_id = ''
  filters.start_time = ''
  filters.end_time = ''
  filters.limit = 100
  fetchLogs()
}

const logsGuard = createLatestRequest()

async function fetchLogs() {
  const token = logsGuard.next()
  loading.value = true
  try {
    const params: AuditLogQuery = {
      actor: filters.actor || undefined,
      action: filters.action || undefined,
      result: filters.result || undefined,
      device_id: filters.device_id || undefined,
      start_time: filters.start_time || undefined,
      end_time: filters.end_time || undefined,
      limit: filters.limit
    }
    const res = await getAuditLogs(params)
    if (!logsGuard.isCurrent(token)) return
    logs.value = res.ok ? (res.logs || []) : []
  } catch (e: unknown) {
    if (!logsGuard.isCurrent(token)) return
    const msg = e instanceof Error ? e.message : '查询失败'
    ElMessage.error(msg)
  } finally {
    if (logsGuard.isCurrent(token)) loading.value = false
  }
}
</script>

<style scoped lang="scss">
.mobile-filter-box {
  margin-bottom: 12px;
  padding: 10px 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.mobile-filter-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.mobile-filter-bar-right {
  display: flex;
  align-items: center;
  gap: 6px;
}

.mobile-filter-panel {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--line-soft);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.mobile-limit-row {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.mobile-limit-label {
  font-size: 12px;
  color: var(--ink-500);
}

.mobile-audit-list {
  min-height: 80px;
}

.audit-detail {
  font-size: 12.5px;
  color: var(--ink-700);
  word-break: break-word;
  line-height: 1.5;
}

.audit-ua {
  margin-top: 4px;
  font-size: 11px;
  color: var(--ink-400);
  word-break: break-all;
}
</style>

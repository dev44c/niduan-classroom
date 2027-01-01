<template>
  <div class="logs-page">
    <UiCard>
      <template #header>
        <div class="card-hd">
          <div class="card-hd-title">
            <h2>拦截日志</h2>
            <span class="sub">记录学生端应用拦截、进程终止与白名单自启动执行审计</span>
          </div>
          <UiButton variant="default" size="sm" :loading="loading" @click="fetchLogs">刷新</UiButton>
        </div>
      </template>

      <UiToolbar>
        <template #filters>
          <el-input
            v-model="filters.device_id"
            placeholder="设备 ID"
            clearable
            size="small"
            :style="{ width: isMobile ? '100%' : '170px' }"
            @keyup.enter="fetchLogs"
          />
          <el-input
            v-model="filters.process_name"
            placeholder="进程名"
            clearable
            size="small"
            :style="{ width: isMobile ? '100%' : '160px' }"
            @keyup.enter="fetchLogs"
          />
          <el-select
            v-model="filters.action"
            placeholder="全部动作"
            clearable
            size="small"
            :style="{ width: isMobile ? '100%' : '132px' }"
          >
            <el-option label="已终止" value="killed" />
            <el-option label="已拦截" value="blocked" />
            <el-option label="已关闭窗口" value="closed" />
            <el-option label="已启动" value="started" />
          </el-select>
          <el-date-picker
            v-if="!isMobile"
            v-model="dateRange"
            type="datetimerange"
            range-separator="~"
            start-placeholder="开始时间"
            end-placeholder="结束时间"
            value-format="YYYY-MM-DDTHH:mm:ss"
            size="small"
            style="width: 340px"
          />
          <div v-else class="mobile-date-range">
            <el-date-picker
              v-model="mobileStartDate"
              type="date"
              placeholder="开始日期"
              value-format="YYYY-MM-DD"
              size="small"
              clearable
              style="width: 100%"
            />
            <el-date-picker
              v-model="mobileEndDate"
              type="date"
              placeholder="结束日期"
              value-format="YYYY-MM-DD"
              size="small"
              clearable
              style="width: 100%"
            />
          </div>
        </template>
        <template #right>
          <UiButton variant="primary" size="sm" :loading="loading" @click="fetchLogs">查询</UiButton>
        </template>
      </UiToolbar>

      <el-table v-if="!isMobile" :data="paginatedLogs" stripe v-loading="loading">
        <el-table-column prop="received_at" label="时间" width="176" />
        <el-table-column label="设备" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="device-name">{{ deviceLabel(row.device_id) }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="process_name" label="进程名" min-width="140" show-overflow-tooltip>
          <template #default="{ row }">
            <code class="mono-val">{{ row.process_name }}</code>
          </template>
        </el-table-column>
        <el-table-column prop="action" label="执行动作" width="110">
          <template #default="{ row }">
            <UiBadge :tone="actionMeta(row.action).tone">{{ actionMeta(row.action).label }}</UiBadge>
          </template>
        </el-table-column>
        <el-table-column prop="policy_type" label="触发规则" width="160" show-overflow-tooltip>
          <template #default="{ row }">
            <UiBadge :tone="policyBadgeTone(row.policy_type)">
              {{ policyLabel(row.policy_type) }}
            </UiBadge>
          </template>
        </el-table-column>
        <el-table-column label="结果" width="84" align="center">
          <template #default="{ row }">
            <UiBadge :tone="row.success ? 'ok' : 'bad'">
              {{ row.success ? '成功' : '失败' }}
            </UiBadge>
          </template>
        </el-table-column>
        <el-table-column prop="message" label="详情" min-width="240" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.message">{{ row.message }}</span>
            <span v-else class="muted-cell">—</span>
          </template>
        </el-table-column>
        <template #empty>
          <UiEmpty description="暂无拦截日志" />
        </template>
      </el-table>

      <div v-else v-loading="loading" class="mobile-log-list">
        <MobileListCard
          v-for="(row, idx) in paginatedLogs"
          :key="row.id ?? `${row.received_at}-${row.device_id}-${idx}`"
        >
          <template #title>
            <code class="mono-val">{{ row.process_name }}</code>
          </template>
          <template #status>
            <UiBadge :tone="row.success ? 'ok' : 'bad'">
              {{ row.success ? '成功' : '失败' }}
            </UiBadge>
          </template>
          <template #meta>
            <span class="device-name">{{ deviceLabel(row.device_id) }}</span>
            <span>{{ row.received_at }}</span>
            <UiBadge :tone="actionMeta(row.action).tone">{{ actionMeta(row.action).label }}</UiBadge>
            <UiBadge :tone="policyBadgeTone(row.policy_type)">{{ policyLabel(row.policy_type) }}</UiBadge>
          </template>
          <template v-if="row.message" #extra>
            <div class="mobile-log-detail">{{ row.message }}</div>
          </template>
        </MobileListCard>
        <UiEmpty v-if="paginatedLogs.length === 0 && !loading" description="暂无拦截日志" />
      </div>

      <div v-if="logs.length > 0" class="pager-wrap">
        <el-pagination
          :current-page="currentPage"
          :page-size="pageSize"
          :total="logs.length"
          :page-sizes="[20, 50, 100, 200]"
          :small="isMobile"
          :layout="isMobile ? 'prev, pager, next' : 'total, sizes, prev, pager, next'"
          @current-change="currentPage = $event"
          @size-change="(v: number) => { pageSize = v; currentPage = 1 }"
        />
      </div>
    </UiCard>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onActivated } from 'vue'
import { ElMessage } from 'element-plus'
import { queryEnforcementLogs, type EnforcementLog } from '@/api/classroom'
import { deviceDisplayName } from '@/api/devices'
import { useDevicesStore } from '@/stores/devices'
import { createLatestRequest } from '@/utils/latestRequest'
import { useIsMobile } from '@/utils/responsive'
import MobileListCard from '@/components/common/MobileListCard.vue'
import { UiBadge, UiButton, UiCard, UiEmpty, UiToolbar } from '@/components/ui'

const devicesStore = useDevicesStore()
const isMobile = useIsMobile(900)
const loading = ref(false)
const logs = ref<EnforcementLog[]>([])
const currentPage = ref(1)
const pageSize = ref(50)
const dateRange = ref<[string, string] | null>(null)
const mobileStartDate = ref('')
const mobileEndDate = ref('')

const filters = ref({
  device_id: '',
  process_name: '',
  action: '',
})

const deviceMap = computed(() => {
  const m = new Map<string, string>()
  for (const d of devicesStore.devices) m.set(d.id, deviceDisplayName(d))
  return m
})

function deviceLabel(deviceId: string): string {
  return deviceMap.value.get(deviceId) || deviceId
}

function actionMeta(action: string): { label: string; tone: 'bad' | 'warn' | 'ok' | 'muted' } {
  const a = (action || '').toLowerCase()
  if (a === 'killed') return { label: '已终止', tone: 'bad' }
  if (a === 'blocked') return { label: '已拦截', tone: 'bad' }
  if (a === 'closed') return { label: '已关闭窗口', tone: 'warn' }
  if (a === 'started') return { label: '已启动', tone: 'ok' }
  return { label: action || '未知', tone: 'muted' }
}

function policyLabel(pt: string): string {
  if (!pt) return '—'
  if (pt === 'blacklist') return '黑名单'
  if (pt === 'whitelist:not_allowed' || pt === 'whitelist') return '白名单严格拦截'
  if (pt.startsWith('keyword:')) return `关键词：${pt.slice(8)}`
  return pt
}

function policyBadgeTone(pt: string): 'bad' | 'warn' | 'brand' | 'muted' {
  if (pt === 'blacklist') return 'bad'
  if (pt.startsWith('keyword:')) return 'warn'
  if (pt.startsWith('whitelist')) return 'brand'
  return 'muted'
}

const paginatedLogs = computed(() => {
  const start = (currentPage.value - 1) * pageSize.value
  return logs.value.slice(start, start + pageSize.value)
})

const logsGuard = createLatestRequest()

async function fetchLogs() {
  const token = logsGuard.next()
  loading.value = true
  try {
    const params: Record<string, string | number> = { limit: 1000 }
    if (filters.value.device_id.trim()) params.device_id = filters.value.device_id.trim()
    if (filters.value.process_name.trim()) params.process_name = filters.value.process_name.trim()
    if (filters.value.action) params.action = filters.value.action
    if (isMobile.value) {
      if (mobileStartDate.value) params.start_time = `${mobileStartDate.value}T00:00:00`
      if (mobileEndDate.value) params.end_time = `${mobileEndDate.value}T23:59:59`
    } else if (dateRange.value) {
      params.start_time = dateRange.value[0]
      params.end_time = dateRange.value[1]
    }
    const res = await queryEnforcementLogs(params)
    if (!logsGuard.isCurrent(token)) return
    logs.value = res.logs || []
    currentPage.value = 1
  } catch {
    if (!logsGuard.isCurrent(token)) return
    ElMessage.error('加载拦截日志失败')
  } finally {
    if (logsGuard.isCurrent(token)) loading.value = false
  }
}

let skipFirstActivate = true

onMounted(() => {
  devicesStore.refreshDevices()
  fetchLogs()
})

onActivated(() => {
  if (skipFirstActivate) {
    skipFirstActivate = false
    return
  }
  fetchLogs()
})
</script>

<style scoped lang="scss">
.card-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
}

.card-hd-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;

  h2 {
    margin: 0;
    font-size: 15px;
    font-weight: 700;
    color: var(--ink-900);
  }

  .sub {
    font-size: 12px;
    color: var(--ink-400);
  }
}

.device-name {
  font-weight: 500;
  color: var(--ink-900);
}

.mono-val {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
  color: var(--ink-900);
}

.muted-cell {
  color: var(--ink-400);
}

.pager-wrap {
  margin-top: 16px;
  display: flex;
  justify-content: flex-end;
}

.mobile-date-range {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  width: 100%;
}

.mobile-log-list {
  min-height: 80px;
}

.mobile-log-detail {
  font-size: 12px;
  color: var(--ink-600);
  word-break: break-word;
  line-height: 1.5;
}
</style>

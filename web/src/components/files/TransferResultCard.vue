<template>
  <div class="transfer-result-card" :class="statusClass">
    <div class="result-header">
      <div class="result-icon">
        <el-icon v-if="status === 'done'" :size="24"><CircleCheck /></el-icon>
        <el-icon v-else-if="status === 'failed'" :size="24"><CircleClose /></el-icon>
        <el-icon v-else :size="24" class="is-loading"><Loading /></el-icon>
      </div>
      <div class="result-title">
        <div class="title-text">{{ title }}</div>
        <div class="title-sub">{{ subtitle }}</div>
      </div>
    </div>

    <div class="result-stats">
      <div class="stat-item">
        <div class="stat-value">{{ total }}</div>
        <div class="stat-label">目标设备</div>
      </div>
      <div class="stat-item success">
        <div class="stat-value">{{ okCount }}</div>
        <div class="stat-label">成功</div>
      </div>
      <div class="stat-item danger" v-if="failCount > 0">
        <div class="stat-value">{{ failCount }}</div>
        <div class="stat-label">失败</div>
      </div>
    </div>

    <div v-if="showDetails && resultRows.length > 0" class="result-details">
      <el-table :data="resultRows" size="small" stripe max-height="240">
        <el-table-column prop="device_id" label="设备" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">
            <span>{{ deviceNameMap[row.device_id] || row.device_id }}</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="180">
          <template #default="{ row }">
            <div v-if="row.status === 'downloading'" class="download-progress-cell">
              <span v-if="phaseText(row)" class="phase-text">{{ phaseText(row) }}</span>
              <UiProgressBar
                :value="rowPercentage(row)"
                :indeterminate="rowPercentage(row) <= 0"
                :stroke-width="16"
                text-inside
              />
            </div>
            <el-tag v-else-if="row.status === 'paused'" type="warning" size="small">已暂停</el-tag>
            <el-tag v-else-if="row.status === 'queued'" type="info" size="small">已排队</el-tag>
            <el-tag v-else-if="row.ok" type="success" size="small">成功</el-tag>
            <el-tag v-else type="danger" size="small">失败</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="error" label="错误信息" min-width="200" show-overflow-tooltip />
      </el-table>
    </div>

    <div v-if="!showDetails && resultRows.length > 0" class="show-details-btn">
      <el-button text type="primary" @click="showDetails = true">
        查看详情
        <el-icon><ArrowDown /></el-icon>
      </el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import { CircleCheck, CircleClose, Loading, ArrowDown } from '@element-plus/icons-vue'
import { UiProgressBar } from '@/components/ui'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'

interface ResultRow {
  device_id: string
  ok: boolean
  error?: string
  status?: string  // 'completed' | 'failed' | 'downloading' | 'paused' | 'queued'
  progress?: number // 0-100
  phase?: string
  phase_progress?: number
  detail?: string
}

interface Props {
  title: string
  subtitle?: string
  status: 'loading' | 'done' | 'failed'
  total: number
  okCount: number
  failCount: number
  resultRows: ResultRow[]
}

const props = withDefaults(defineProps<Props>(), {
  subtitle: ''
})

const devicesStore = useDevicesStore()
const showDetails = ref(false)

const statusClass = computed(() => ({
  'is-loading': props.status === 'loading',
  'is-done': props.status === 'done',
  'is-failed': props.status === 'failed'
}))

const deviceNameMap = computed(() => {
  const map: Record<string, string> = {}
  for (const d of devicesStore.devices) {
    map[d.id] = deviceDisplayName(d)
  }
  return map
})

function rowPercentage(row: ResultRow): number {
  if (row.phase === 'copying' || row.phase === 'verifying') {
    return Math.round(row.phase_progress || 0)
  }
  return Math.round(row.progress || 0)
}

function phaseText(row: ResultRow): string {
  if (row.phase === 'copying') return '正在复制到目标目录'
  if (row.phase === 'verifying') return '正在校验文件'
  return ''
}
</script>

<style scoped lang="scss">
.transfer-result-card {
  background: var(--bg-panel);
  border: 1px solid var(--border-color);
  border-radius: 12px;
  padding: 20px;

  &.is-done {
    border-color: var(--success);
    background: rgba(var(--success-rgb, 22, 163, 74), 0.04);
  }

  &.is-failed {
    border-color: var(--danger);
    background: rgba(var(--danger-rgb, 220, 38, 38), 0.04);
  }
}

.result-header {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 16px;
}

.result-icon {
  width: 40px;
  height: 40px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--bg-muted);

  .is-done & {
    background: rgba(var(--success-rgb, 22, 163, 74), 0.12);
    color: var(--success);
  }

  .is-failed & {
    background: rgba(var(--danger-rgb, 220, 38, 38), 0.12);
    color: var(--danger);
  }
}

.result-title {
  flex: 1;
}

.title-text {
  font-size: 16px;
  font-weight: 600;
  color: var(--text-primary);
}

.title-sub {
  font-size: 13px;
  color: var(--text-muted);
  margin-top: 2px;
}

.result-stats {
  display: flex;
  gap: 24px;
  padding: 16px 0;
  border-top: 1px solid var(--border-color);
  border-bottom: 1px solid var(--border-color);
}

.stat-item {
  text-align: center;

  .stat-value {
    font-size: 24px;
    font-weight: 600;
    color: var(--text-primary);
  }

  .stat-label {
    font-size: 13px;
    color: var(--text-muted);
    margin-top: 4px;
  }

  &.success .stat-value {
    color: var(--success);
  }

  &.danger .stat-value {
    color: var(--danger);
  }
}

.result-details {
  margin-top: 16px;
}

.download-progress-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
}

.phase-text {
  width: 100%;
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.show-details-btn {
  margin-top: 12px;
  text-align: center;
}
</style>

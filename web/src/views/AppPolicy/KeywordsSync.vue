<template>
  <div class="sync-page">
    <!-- 规则与关键词统一入口提示 -->
    <div class="flat-banner">
      <div class="flat-banner-text">
        <strong>应用规则与窗口关键词已整合至「管控规则」</strong>
        <span>可按全部设备、分组或单台设备分别配置黑白名单、关键词及独立启停开关，保存后均自动通知在线设备同步。</span>
      </div>
      <div class="flat-banner-actions">
        <UiButton size="sm" @click="goKeywords">管理关键词规则</UiButton>
      </div>
    </div>

    <!-- Card 1: 进程守护轮询设置 -->
    <UiCard title="进程守护轮询设置" sub="客户端本地常驻进程守护的巡检周期">
      <div class="setting-row">
        <div class="setting-label-group">
          <span class="setting-label">守护检测间隔</span>
          <span class="setting-hint">数值越小拦截响应越快，建议保持 3～10 秒以平衡响应速度与客户端资源占用</span>
        </div>
        <div class="setting-control">
          <el-input-number
            v-model="guardianInterval"
            :min="1"
            :max="60"
            size="small"
            style="width: 130px"
            :disabled="intervalSaving"
            @change="onGuardianIntervalChange"
          />
          <span class="unit-text">秒 / 次</span>
        </div>
      </div>

      <div class="auto-sync-note">
        <UiBadge tone="ok">自动同步已启用</UiBadge>
        <span>
          每次编辑规则、关键词、开关或调整守护间隔时，服务端会立即以非阻塞方式通知在线设备同步；离线设备将在重新上线后自动拉取最新策略。
        </span>
      </div>
    </UiCard>

    <!-- Card 2: 手动通知同步 -->
    <UiCard title="手动通知同步" sub="日常修改会自动同步；仅在需要立即触发指定设备重新拉取时使用">
      <div class="manual-sync-row">
        <DeviceSelector />
        <UiButton
          variant="primary"
          :loading="pushingSelected"
          :disabled="pushingAll"
          @click="pushSelected"
        >
          通知已选设备同步
        </UiButton>
        <UiButton
          variant="default"
          :loading="pushingAll"
          :disabled="pushingSelected || onlineDeviceIds.length === 0"
          @click="pushAllOnline"
        >
          通知全部在线设备 ({{ onlineDeviceIds.length }})
        </UiButton>
      </div>
    </UiCard>

    <!-- Card 3: 近期同步记录 -->
    <UiCard>
      <template #header>
        <div class="card-hd">
          <div class="card-hd-title">
            <h2>近期同步记录</h2>
            <span class="sub">最近 100 条下发与同步回执</span>
          </div>
          <UiButton size="sm" :loading="loadingReceipts" @click="fetchReceipts">刷新</UiButton>
        </div>
      </template>

      <div v-if="isMobile" class="receipt-card-list">
        <MobileListCard v-for="(r, idx) in receipts" :key="r.id || idx">
          <template #title>{{ deviceLabel(r.device_id) }}</template>
          <template #status>
            <UiBadge :tone="statusMeta(r.status).tone">{{ statusMeta(r.status).label }}</UiBadge>
          </template>
          <template #meta>
            <span>{{ actionLabel(r.action) }}</span>
            <span>{{ r.created_at }}</span>
          </template>
          <template #extra v-if="r.message">
            <span class="muted-msg">{{ r.message }}</span>
          </template>
        </MobileListCard>
        <UiEmpty v-if="!receipts.length && !loadingReceipts" description="暂无同步记录" />
      </div>

      <el-table v-else :data="receipts" v-loading="loadingReceipts" stripe max-height="420">
        <el-table-column label="设备" min-width="180" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="device-name">{{ deviceLabel(row.device_id) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="同步类型" width="150">
          <template #default="{ row }">
            <UiBadge tone="brand">{{ actionLabel(row.action) }}</UiBadge>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <UiBadge :tone="statusMeta(row.status).tone">{{ statusMeta(row.status).label }}</UiBadge>
          </template>
        </el-table-column>
        <el-table-column prop="message" label="详情" min-width="220" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.message">{{ row.message }}</span>
            <span v-else class="muted-msg">—</span>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="时间" width="175" />
        <template #empty>
          <UiEmpty description="暂无同步记录" />
        </template>
      </el-table>
    </UiCard>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'AppPolicyRules' })
import { ref, computed, onMounted, onActivated } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useIsMobile } from '@/utils/responsive'
import { createLatestRequest } from '@/utils/latestRequest'
import MobileListCard from '@/components/common/MobileListCard.vue'
import DeviceSelector from '@/components/common/DeviceSelector.vue'
import { UiBadge, UiButton, UiCard, UiEmpty } from '@/components/ui'
import {
  pushClassroomAppPolicy,
  getClassroomAppPolicyReceipts,
  getAutoSync,
  setAutoSync,
  type ClassroomReceipt,
} from '@/api/classroom'
import { deviceDisplayName } from '@/api/devices'
import { useDevicesStore } from '@/stores/devices'

const router = useRouter()
const devicesStore = useDevicesStore()
const isMobile = useIsMobile(900)

const receipts = ref<ClassroomReceipt[]>([])
const loadingReceipts = ref(false)
const pushingSelected = ref(false)
const pushingAll = ref(false)
const guardianInterval = ref(5)
const intervalSaving = ref(false)

const receiptsGuard = createLatestRequest()

const onlineDeviceIds = computed(() =>
  devicesStore.devices.filter((d) => d.online && !d.is_bigscreen).map((d) => d.id),
)

const deviceMap = computed(() => {
  const m = new Map<string, string>()
  for (const d of devicesStore.devices) {
    m.set(d.id, deviceDisplayName(d))
  }
  return m
})

function deviceLabel(deviceId: string): string {
  return deviceMap.value.get(deviceId) || deviceId
}

function actionLabel(action: string): string {
  const map: Record<string, string> = {
    apply_app_policy: '应用管控规则',
    sync_push: '配置同步',
    apply_template: '应用策略模板',
    schedule_activate: '定时计划生效',
    schedule_deactivate: '定时计划恢复',
  }
  return map[action] || action || '规则同步'
}

function statusMeta(status: string): { label: string; tone: 'ok' | 'warn' | 'bad' | 'muted' } {
  const s = (status || '').toLowerCase()
  if (s === 'success' || s === 'ok') return { label: '成功', tone: 'ok' }
  if (s === 'pending' || s === 'queued' || s === 'enqueued') return { label: '待上线拉取', tone: 'warn' }
  if (s === 'failed' || s === 'error' || s === 'timeout') return { label: '失败', tone: 'bad' }
  return { label: status || '未知', tone: 'muted' }
}

function goKeywords() {
  router.push({ name: 'AppPolicyScope', query: { tab: 'keywords' } })
}

async function fetchAutoSync() {
  try {
    const res = await getAutoSync()
    guardianInterval.value = res.guardian_interval_sec
  } catch {
    // ignore transient error
  }
}

async function onGuardianIntervalChange(val: number | undefined) {
  if (!val || intervalSaving.value) return
  intervalSaving.value = true
  try {
    await setAutoSync({ guardian_interval_sec: val })
    ElMessage.success('守护检测间隔已保存，已通知在线设备自动同步')
  } catch {
    ElMessage.error('保存守护检测间隔失败')
    fetchAutoSync()
  } finally {
    intervalSaving.value = false
  }
}

async function pushSelected() {
  const ids = devicesStore.selectedIds
  if (!ids.length) {
    ElMessage.warning('请先选择要同步的设备')
    return
  }
  pushingSelected.value = true
  try {
    await pushClassroomAppPolicy(ids, true, guardianInterval.value)
    ElMessage.success('已通知在线设备同步（离线设备上线后自动拉取）')
    fetchReceipts()
  } catch {
    ElMessage.error('通知同步失败')
  } finally {
    pushingSelected.value = false
  }
}

async function pushAllOnline() {
  const ids = onlineDeviceIds.value
  if (!ids.length) {
    ElMessage.warning('当前没有在线的学生设备')
    return
  }
  pushingAll.value = true
  try {
    await pushClassroomAppPolicy(ids, true, guardianInterval.value)
    ElMessage.success('已通知在线设备同步（离线设备上线后自动拉取）')
    fetchReceipts()
  } catch {
    ElMessage.error('通知同步失败')
  } finally {
    pushingAll.value = false
  }
}

async function fetchReceipts() {
  const token = receiptsGuard.next()
  loadingReceipts.value = true
  try {
    const res = await getClassroomAppPolicyReceipts(100)
    if (!receiptsGuard.isCurrent(token)) return
    receipts.value = res.receipts || []
  } catch {
    // ignore transient error
  } finally {
    if (receiptsGuard.isCurrent(token)) loadingReceipts.value = false
  }
}

let skipFirstActivate = true

onMounted(() => {
  devicesStore.refreshDevices()
  fetchAutoSync()
  fetchReceipts()
})

onActivated(() => {
  if (skipFirstActivate) {
    skipFirstActivate = false
    return
  }
  devicesStore.refreshDevices()
  fetchAutoSync()
  fetchReceipts()
})
</script>

<style scoped lang="scss">
.sync-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.flat-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 16px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 12px;
}

.flat-banner-text {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 13px;

  strong {
    color: var(--ink-900);
    font-weight: 600;
  }

  span {
    font-size: 12.5px;
    color: var(--ink-500);
  }
}

.flat-banner-actions {
  flex-shrink: 0;
}

.setting-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  padding: 12px 14px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
}

.setting-label-group {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.setting-label {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink-900);
}

.setting-hint {
  font-size: 12px;
  color: var(--ink-400);
}

.setting-control {
  display: flex;
  align-items: center;
  gap: 8px;
}

.unit-text {
  font-size: 12.5px;
  color: var(--ink-500);
}

.auto-sync-note {
  margin-top: 12px;
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 12.5px;
  color: var(--ink-500);
  line-height: 1.5;
}

.manual-sync-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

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

.muted-msg {
  font-size: 12px;
  color: var(--ink-400);
}

.receipt-card-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
</style>

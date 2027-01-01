<template>
  <div v-if="visible" class="checkin-banner">
    <div class="cb-left">
      <span class="cb-live-badge">
        <span class="cb-live-dot" />
        上课中
      </span>
      <span class="cb-title">{{ sessionTitle || '课堂签到' }}</span>
      <span v-if="className" class="cb-class">· {{ className }}</span>
    </div>

    <div class="cb-stats">
      <span class="cb-stat-item">
        已签到 <strong class="cb-num is-good">{{ checkedInCount }}</strong> / {{ rosterTotal || targetCount || '-' }}
      </span>
      <span v-if="absentCount > 0" class="cb-stat-item is-absent">
        未签到 <strong class="cb-num">{{ absentCount }}</strong>
      </span>
    </div>

    <div class="cb-actions">
      <el-button size="small" text :icon="Refresh" :loading="loading" @click="refresh">刷新</el-button>
      <el-button size="small" text type="primary" :icon="ArrowRight" @click="goSession">查看课堂</el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ArrowRight, Refresh } from '@element-plus/icons-vue'
import { useDevicesStore } from '@/stores/devices'
import { getActiveSession } from '@/api/classSession'
import type { SessionStats } from '@/api/classSession'
import { createLatestRequest } from '@/utils/latestRequest'

const devicesStore = useDevicesStore()
const router = useRouter()

const sessionTitle = ref('')
const className = ref('')
const targetCount = ref(0)
const stats = ref<SessionStats | null>(null)
const loading = ref(false)

const checkedInCount = computed(() => devicesStore.checkedInDeviceIdSet.size)
const rosterTotal = computed(() => stats.value?.roster_total || 0)

const absentCount = computed(() => {
  const total = rosterTotal.value || targetCount.value
  if (!total) return 0
  return Math.max(0, total - checkedInCount.value)
})

const visible = computed(() => devicesStore.checkinSessionActive)

const refreshGuard = createLatestRequest()

async function refresh() {
  const token = refreshGuard.next()
  loading.value = true
  try {
    const res: any = await getActiveSession()
    if (!refreshGuard.isCurrent(token)) return
    if (res && res.ok && res.active) {
      sessionTitle.value = res.session?.title || ''
      className.value = res.session?.class_name || ''
      targetCount.value = res.stats?.target_count || 0
      stats.value = res.stats || null
    } else {
      sessionTitle.value = ''
      className.value = ''
      targetCount.value = 0
      stats.value = null
    }
  } catch {
    /* ignore */
  } finally {
    if (refreshGuard.isCurrent(token)) loading.value = false
  }
}

function goSession() {
  router.push('/class-session')
}

let timer: number | undefined
onMounted(() => {
  refresh()
  timer = window.setInterval(refresh, 30000)
})
onBeforeUnmount(() => {
  if (timer) window.clearInterval(timer)
})
</script>

<style scoped>
.checkin-banner {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 8px 14px;
  margin-bottom: 10px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  flex-wrap: wrap;
}

.cb-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.cb-live-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 9px;
  border-radius: 6px;
  background: var(--good-soft);
  color: var(--good);
  font-size: 12px;
  font-weight: 600;
  flex-shrink: 0;
}

.cb-live-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--good);
}

.cb-title {
  font-weight: 600;
  font-size: 13px;
  color: var(--ink-900);
}

.cb-class {
  color: var(--ink-500);
  font-size: 13px;
}

.cb-stats {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-left: auto;
  font-size: 13px;
  color: var(--ink-500);
}

.cb-stat-item {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
  font-variant-numeric: tabular-nums;
}

.cb-num {
  font-size: 14px;
  font-weight: 700;
  color: var(--ink-900);
}

.cb-num.is-good {
  color: var(--good);
}

.cb-stat-item.is-absent,
.cb-stat-item.is-absent .cb-num {
  color: var(--bad);
}

.cb-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}

@media (max-width: 768px) {
  .checkin-banner {
    gap: 8px;
    padding: 8px 12px;
  }
  .cb-stats {
    margin-left: 0;
  }
  .cb-actions {
    margin-left: auto;
  }
}
</style>

<template>
  <div class="ip-strip">
    <div class="ip-left">
      <div class="ip-stat-main">
        <span class="ip-label">{{ responseLabel }}</span>
        <span class="ip-num">{{ responseCount }}</span>
        <span class="ip-den">/ {{ targetCount }}</span>
        <span class="ip-perc">({{ percent }}%)</span>
      </div>
      <span v-if="absentCount > 0" class="ip-absent">未响应 {{ absentCount }}</span>
    </div>

    <div class="ip-bar-col">
      <UiProgressBar :value="isActive ? elapsedPercent : percent" :tone="barTone" size="sm" />
      <div class="ip-times">
        <span v-if="startedAt">开始 {{ shortTime(startedAt) }}</span>
        <span v-if="expiresAt">· 截止 {{ shortTime(expiresAt) }}</span>
        <span v-if="closedAt">· 关闭 {{ shortTime(closedAt) }}</span>
      </div>
    </div>

    <div class="ip-right">
      <div v-if="isActive" class="ip-cd" :class="{ 'is-warn': remainingSec <= warnThreshold }">
        <el-icon :size="15"><Timer /></el-icon>
        <span class="ip-cd-num">{{ formatTime(remainingSec) }}</span>
        <span class="ip-cd-lab">剩余</span>
      </div>
      <div v-else class="ip-cd is-closed">
        <span class="ip-cd-lab">{{ closedLabel }}</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Timer } from '@element-plus/icons-vue'
import { UiProgressBar } from '@/components/ui'
import type { InteractionDetailResponse } from '@/api/classroom'

const props = withDefaults(defineProps<{
  detail: InteractionDetailResponse
  responseLabel?: string
}>(), {
  responseLabel: '已响应',
})

const now = ref(Date.now())
let tickTimer: number | undefined

const skewMs = ref(0)
watch(
  () => props.detail,
  (d) => {
    const sn = Date.parse(d?.server_now || '')
    if (!Number.isNaN(sn)) skewMs.value = sn - Date.now()
  },
  { immediate: true },
)
const serverNowMs = computed(() => now.value + skewMs.value)

onMounted(() => {
  tickTimer = window.setInterval(() => {
    now.value = Date.now()
  }, 1000)
})
onBeforeUnmount(() => {
  if (tickTimer) window.clearInterval(tickTimer)
})

const session = computed(() => props.detail.session)
const stats = computed(() => props.detail.stats)

const isActive = computed(() => session.value.status === 'active')
const responseCount = computed(() => stats.value.response_count || 0)
const targetCount = computed(() => stats.value.target_count || 0)
const absentCount = computed(() => Math.max(0, targetCount.value - responseCount.value))

const percent = computed(() => {
  if (!targetCount.value) return 0
  return Math.min(100, Math.round((responseCount.value / targetCount.value) * 100))
})

const startedAt = computed(() => session.value.started_at || session.value.created_at)
const expiresAt = computed(() => session.value.expires_at || '')
const closedAt = computed(() => session.value.closed_at || '')

const totalDurationMs = computed(() => {
  const s = Date.parse(startedAt.value || '')
  const e = Date.parse(expiresAt.value || '')
  if (Number.isNaN(s) || Number.isNaN(e) || e <= s) return 0
  return e - s
})

const remainingSec = computed(() => {
  if (!isActive.value) return 0
  const e = Date.parse(expiresAt.value || '')
  if (Number.isNaN(e)) return 0
  return Math.max(0, Math.round((e - serverNowMs.value) / 1000))
})

const elapsedPercent = computed(() => {
  if (!totalDurationMs.value) return isActive.value ? 0 : 100
  if (!isActive.value) return 100
  const s = Date.parse(startedAt.value || '')
  const elapsed = serverNowMs.value - s
  return Math.min(100, Math.max(0, Math.round((elapsed / totalDurationMs.value) * 100)))
})

const warnThreshold = computed(() => {
  const total = Math.round(totalDurationMs.value / 1000)
  return Math.max(5, Math.round(total * 0.3))
})

const barTone = computed<'brand' | 'good' | 'warn' | 'muted'>(() => {
  if (!isActive.value) return 'brand'
  if (remainingSec.value <= warnThreshold.value) return 'warn'
  return 'good'
})

const closedLabel = computed(() => {
  if (closedAt.value) return '已关闭'
  if (expiresAt.value && Date.parse(expiresAt.value) < serverNowMs.value) return '已截止'
  return '已结束'
})

function formatTime(sec: number): string {
  if (sec <= 0) return '00:00'
  const m = Math.floor(sec / 60)
  const s = sec % 60
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
}

function shortTime(s: string): string {
  if (!s) return '-'
  const idx = s.indexOf(' ')
  return idx > 0 ? s.slice(idx + 1, idx + 6) : s
}
</script>

<style scoped>
.ip-strip {
  display: flex;
  align-items: center;
  gap: 18px;
  padding: 12px 16px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: var(--radius-md);
  flex-wrap: wrap;
}

.ip-left {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-shrink: 0;
}

.ip-stat-main {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
  font-variant-numeric: tabular-nums;
}

.ip-label {
  font-size: 13px;
  color: var(--ink-500);
  margin-right: 2px;
}

.ip-num {
  font-size: 20px;
  font-weight: 700;
  color: var(--ink-900);
  line-height: 1;
}

.ip-den {
  font-size: 13px;
  color: var(--ink-400);
}

.ip-perc {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-600);
}

.ip-absent {
  font-size: 12px;
  color: var(--ink-500);
}

.ip-bar-col {
  flex: 1;
  min-width: 160px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.ip-times {
  font-size: 11px;
  color: var(--ink-400);
  display: flex;
  gap: 5px;
  flex-wrap: wrap;
  font-variant-numeric: tabular-nums;
}

.ip-right {
  flex-shrink: 0;
}

.ip-cd {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  border-radius: 6px;
  background: var(--good-soft);
  color: var(--good);
  font-variant-numeric: tabular-nums;
}

.ip-cd.is-warn {
  background: var(--warn-soft);
  color: var(--warn);
}

.ip-cd.is-closed {
  background: var(--surface);
  border: 1px solid var(--line);
  color: var(--ink-500);
}

.ip-cd-num {
  font-size: 16px;
  font-weight: 700;
  line-height: 1;
}

.ip-cd-lab {
  font-size: 12px;
  font-weight: 500;
}

@media (max-width: 768px) {
  .ip-strip {
    gap: 10px;
    padding: 10px 12px;
  }
  .ip-bar-col {
    flex: 1 1 100%;
    order: 3;
  }
  .ip-right {
    margin-left: auto;
  }
}
</style>

<template>
  <div class="poll-result">
    <InteractionProgressHeader :detail="detail" response-label="已投票" />

    <!-- 图表主卡 -->
    <div class="poll-panel">
      <div class="poll-panel-head">
        <div class="poll-panel-title-wrap">
          <span class="poll-panel-title">票数分布</span>
          <span class="muted">{{ totalVotes }} 票 · {{ optionsForChart.length }} 个选项</span>
          <span v-if="canAward" class="poll-chart-tip muted">点击柱条可直接给选此项的同学加分</span>
        </div>
        <div class="poll-panel-actions">
          <el-button
            v-if="canReplay"
            size="small"
            :type="playing ? 'primary' : 'default'"
            :icon="playing ? VideoPause : VideoPlay"
            @click="toggleReplay"
          >{{ playing ? '暂停回放' : '过程回放' }}</el-button>
          <el-button size="small" :icon="Download" @click="exportCSV">导出 CSV</el-button>
        </div>
      </div>

      <div class="poll-chart-wrap" :style="{ height: chartHeight + 'px' }">
        <VChart :option="chartOption" autoresize @click="onBarClick" />
      </div>
    </div>

    <!-- 多维投票明细（直接平铺切换，减少折叠点击） -->
    <div class="poll-panel">
      <div class="poll-panel-head">
        <span class="poll-panel-title">投票明细</span>
        <el-segmented
          v-model="viewMode"
          :options="viewModeOptions"
          size="default"
        />
      </div>

      <!-- 按选项分组 -->
      <div v-if="viewMode === 'by_option'" class="by-option">
        <div
          v-for="(grp, idx) in groupedByOption"
          :key="`grp-${idx}`"
          class="opt-group"
        >
          <div class="opt-group-head">
            <span class="opt-letter" :style="{ background: colorOf(idx) }">{{ letterOf(idx) }}</span>
            <span class="opt-text">{{ grp.text }}</span>
            <span class="opt-count">{{ grp.voters.length }} 票 · {{ percentOf(grp.voters.length) }}%</span>
            <el-button
              v-if="canAward"
              class="opt-award-btn"
              size="small"
              :icon="Star"
              :disabled="!grp.voters.length"
              @click="awardOption(idx)"
            >给此项加分</el-button>
          </div>
          <div v-if="grp.voters.length" class="opt-voters">
            <div
              v-for="r in grp.voters"
              :key="`v-${idx}-${r.device_id}`"
              class="voter-chip"
              :class="{ 'is-unchecked': !respCheckedIn(r) }"
            >
              <RespondentName
                :name="respStudentName(r)"
                :device-name="r.device_name"
                :device-id="r.device_id"
                :checked-in="respCheckedIn(r)"
              />
            </div>
          </div>
          <div v-else class="opt-empty muted">暂无人选择</div>
        </div>

        <!-- 未投票 -->
        <div v-if="nonVoters.length" class="opt-group opt-group-absent">
          <div class="opt-group-head">
            <span class="opt-letter opt-letter-absent">—</span>
            <span class="opt-text">未投票</span>
            <span class="opt-count">{{ nonVoters.length }} 人</span>
          </div>
          <div class="opt-voters">
            <div
              v-for="t in nonVoters"
              :key="`nv-${t.id}`"
              class="voter-chip is-unchecked"
            >
              <RespondentName
                :name="t.bound_student_name"
                :device-name="t.name"
                :device-id="t.id"
                :checked-in="!!t.bound_student_name"
              />
            </div>
          </div>
        </div>
      </div>

      <!-- 按学生 -->
      <el-table
        v-else-if="viewMode === 'by_student'"
        :data="byStudentRows"
        size="small"
        max-height="380"
        style="width: 100%"
      >
        <el-table-column label="学生 / 设备" min-width="200">
          <template #default="{ row }">
            <RespondentName
              :name="row.student_name"
              :device-name="row.device_name"
              :device-id="row.device_id"
              :checked-in="row.checked_in"
            />
          </template>
        </el-table-column>
        <el-table-column prop="group_name" label="班级" width="140" />
        <el-table-column label="选择" width="200">
          <template #default="{ row }">
            <span v-if="row.option_index >= 0" class="opt-pick">
              <span class="opt-letter-sm" :style="{ background: colorOf(row.option_index) }">{{ letterOf(row.option_index) }}</span>
              {{ optionTextOf(row.option_index) }}
            </span>
            <span v-else class="muted">未投票</span>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="时间" width="170" />
      </el-table>

      <!-- 按班级 -->
      <el-table
        v-else-if="viewMode === 'by_class'"
        :data="byClassRows"
        size="small"
        max-height="380"
        style="width: 100%"
      >
        <el-table-column prop="group_name" label="班级" width="160" />
        <el-table-column label="参与">
          <template #default="{ row }">
            {{ row.responded }} / {{ row.total }}
          </template>
        </el-table-column>
        <el-table-column
          v-for="(_opt, idx) in detail.session.options"
          :key="`gcol-${idx}`"
          :label="letterOf(idx)"
          width="80"
          align="center"
        >
          <template #default="{ row }">
            <span :style="{ color: row.counts[idx] ? colorOf(idx) : 'var(--el-text-color-disabled)', fontWeight: row.counts[idx] ? 600 : 400 }">
              {{ row.counts[idx] || 0 }}
            </span>
          </template>
        </el-table-column>
      </el-table>

      <!-- 时间线 -->
      <div v-else-if="viewMode === 'timeline'" class="timeline-view">
        <div
          v-for="r in timelineRows"
          :key="`tl-${r.device_id}-${r.created_at}`"
          class="tl-row"
        >
          <span class="tl-time">{{ shortTime(r.created_at) }}</span>
          <span class="tl-delta muted">+{{ r.delta_sec.toFixed(1) }}s</span>
          <span class="opt-letter-sm" :style="{ background: colorOf(r.option_index) }">{{ letterOf(r.option_index) }}</span>
          <RespondentName
            :name="r.student_name"
            :device-name="r.device_name"
            :device-id="r.device_id"
            :checked-in="r.checked_in"
          />
        </div>
        <div v-if="!timelineRows.length" class="opt-empty muted">暂无投票记录</div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Download, VideoPause, VideoPlay, Star } from '@element-plus/icons-vue'
import type { InteractionDetailResponse, InteractionResponseItem } from '@/api/classroom'
import { VChart } from '@/utils/echarts'
import { useThemeStore } from '@/stores/theme'
import InteractionProgressHeader from './InteractionProgressHeader.vue'
import RespondentName from './RespondentName.vue'

const props = defineProps<{
  detail: InteractionDetailResponse
  showingResults?: boolean
  canAward?: boolean
}>()

const emit = defineEmits<{
  (e: 'showResults'): void
  (e: 'relaunch'): void
  (e: 'award', deviceIds: string[]): void
}>()

const themeStore = useThemeStore()

const PALETTE = [
  '#2E6BE6', '#18A957', '#E08A2B', '#6B7280', '#0EA5E9',
  '#8B5CF6', '#EC4899', '#14B8A6', '#F97316', '#6366F1',
]

const viewMode = ref<'by_option' | 'by_student' | 'by_class' | 'timeline'>('by_option')
const viewModeOptions = [
  { label: '按选项', value: 'by_option' },
  { label: '按学生', value: 'by_student' },
  { label: '按班级', value: 'by_class' },
  { label: '时间线', value: 'timeline' },
]

const playing = ref(false)
const replayIndex = ref<number | null>(null)
let replayTimer: number | undefined

const canReplay = computed(
  () => props.detail.session.status !== 'active' && (props.detail.responses?.length || 0) > 0,
)

function colorOf(idx: number): string {
  return PALETTE[idx % PALETTE.length]
}

function letterOf(idx: number): string {
  if (idx < 0) return '-'
  return String.fromCharCode(65 + idx)
}

function optionTextOf(idx: number): string {
  return (props.detail.session.options || [])[idx] || `选项 ${letterOf(idx)}`
}

const optionsForChart = computed(() => props.detail.session.options || [])

const sortedResponses = computed(() => {
  return [...(props.detail.responses || [])].sort((a, b) => {
    return (a.created_at || '').localeCompare(b.created_at || '')
  })
})

const effectiveResponses = computed<InteractionResponseItem[]>(() => {
  if (replayIndex.value === null) return props.detail.responses || []
  return sortedResponses.value.slice(0, replayIndex.value)
})

const computedCounts = computed<number[]>(() => {
  const opts = optionsForChart.value
  const arr = new Array(opts.length).fill(0)
  for (const r of effectiveResponses.value) {
    const i = r.option_index
    if (i >= 0 && i < arr.length) arr[i] += 1
  }
  return arr
})

const totalVotes = computed(() => computedCounts.value.reduce((a, b) => a + b, 0))

const chartHeight = computed(() => Math.max(180, optionsForChart.value.length * 44 + 40))

function percentOf(n: number): number {
  const t = totalVotes.value
  if (!t) return 0
  return Math.round((n / t) * 100)
}

const chartOption = computed(() => {
  const opts = optionsForChart.value
  const counts = computedCounts.value
  const total = Math.max(1, totalVotes.value)
  const isDark = themeStore.theme === 'dark'
  const secColor = isDark ? '#9AA6B6' : '#5C6878'
  return {
    grid: { left: 80, right: 80, top: 16, bottom: 16, containLabel: true },
    tooltip: {
      trigger: 'item',
      backgroundColor: isDark ? '#1E242F' : '#FFFFFF',
      borderColor: isDark ? '#2A3140' : '#E7EAEF',
      textStyle: { color: isDark ? '#EEF2F8' : '#19212E', fontSize: 12 },
      extraCssText: 'max-width:320px;white-space:normal;',
      formatter: (p: any) => {
        const c = Number(p.value) || 0
        const head = `${letterOf(p.dataIndex)}. ${escapeHtml(opts[p.dataIndex])}<br/>${c} 票 · ${Math.round((c / total) * 100)}%`
        const voters = votersLabel(p.dataIndex)
        return voters
          ? `${head}<div style="margin-top:4px;font-size:12px;line-height:1.5;color:${secColor}">${voters}</div>`
          : head
      },
    },
    xAxis: {
      type: 'value',
      minInterval: 1,
      splitLine: { lineStyle: { type: 'dashed', opacity: 0.4 } },
    },
    yAxis: {
      type: 'category',
      inverse: true,
      data: opts.map((opt, i) => `${letterOf(i)}. ${opt}`),
      axisLabel: { fontSize: 13, formatter: (v: string) => (v.length > 30 ? v.slice(0, 28) + '…' : v) },
    },
    series: [
      {
        type: 'bar',
        data: counts.map((c, i) => ({ value: c, itemStyle: { color: colorOf(i), borderRadius: [0, 4, 4, 0] } })),
        barMaxWidth: 26,
        label: {
          show: true,
          position: 'right',
          formatter: (p: any) => {
            const c = p.data?.value ?? 0
            return `${c}（${Math.round((c / total) * 100)}%）`
          },
          fontSize: 12,
          color: 'inherit',
        },
        animationDuration: 360,
      },
    ],
  }
})

function respCheckedIn(r: InteractionResponseItem): boolean {
  const t = (props.detail.targets || []).find(x => x.id === r.device_id)
  return !!(t && t.bound_student_name)
}
function respStudentName(r: InteractionResponseItem): string {
  const t = (props.detail.targets || []).find(x => x.id === r.device_id)
  return (t && t.bound_student_name) || r.student_name || ''
}

const nonVoters = computed(() => {
  const voted = new Set(effectiveResponses.value.map(r => r.device_id))
  return (props.detail.targets || []).filter(t => !voted.has(t.id))
})

const groupedByOption = computed(() => {
  const opts = optionsForChart.value
  const groups = opts.map(o => ({ text: o, voters: [] as InteractionResponseItem[] }))
  for (const r of effectiveResponses.value) {
    const i = r.option_index
    if (i >= 0 && i < groups.length) groups[i].voters.push(r)
  }
  return groups
})

function escapeHtml(s: string): string {
  return String(s ?? '').replace(/[&<>"]/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c] as string),
  )
}
function optionVoterNames(idx: number): string[] {
  const grp = groupedByOption.value[idx]
  if (!grp) return []
  return grp.voters.map(r => respStudentName(r) || r.device_name || r.device_id)
}
function optionVoterDeviceIds(idx: number): string[] {
  const grp = groupedByOption.value[idx]
  if (!grp) return []
  return grp.voters.map(r => r.device_id)
}
function votersLabel(idx: number): string {
  const names = optionVoterNames(idx)
  if (!names.length) return ''
  const CAP = 12
  const shown = names.slice(0, CAP).map(escapeHtml).join('、')
  return names.length <= CAP ? shown : `${shown}…等 ${names.length} 人`
}
function awardOption(idx: number) {
  if (!props.canAward) return
  const ids = optionVoterDeviceIds(idx)
  if (!ids.length) return
  emit('award', ids)
}
function onBarClick(p: any) {
  if (p && typeof p.dataIndex === 'number') awardOption(p.dataIndex)
}

const byStudentRows = computed(() => {
  const respByDev: Record<string, InteractionResponseItem> = {}
  for (const r of effectiveResponses.value) respByDev[r.device_id] = r
  return (props.detail.targets || []).map(t => {
    const r = respByDev[t.id]
    return {
      device_id: t.id,
      device_name: t.name,
      student_name: t.bound_student_name || '',
      checked_in: !!t.bound_student_name,
      group_name: t.group_name || '',
      option_index: r ? r.option_index : -1,
      created_at: r ? r.created_at : '',
    }
  })
})

const byClassRows = computed(() => {
  const opts = optionsForChart.value
  const grpMap: Record<string, { group_name: string; total: number; responded: number; counts: number[] }> = {}
  for (const t of props.detail.targets || []) {
    const k = t.group_name || '(未分组)'
    if (!grpMap[k]) grpMap[k] = { group_name: k, total: 0, responded: 0, counts: new Array(opts.length).fill(0) }
    grpMap[k].total += 1
  }
  for (const r of effectiveResponses.value) {
    const t = (props.detail.targets || []).find(x => x.id === r.device_id)
    const k = (t && t.group_name) || '(未分组)'
    if (grpMap[k]) {
      grpMap[k].responded += 1
      const i = r.option_index
      if (i >= 0 && i < opts.length) grpMap[k].counts[i] += 1
    }
  }
  return Object.values(grpMap)
})

const timelineRows = computed(() => {
  const startedMs = Date.parse(props.detail.session.started_at || props.detail.session.created_at || '')
  return sortedResponses.value.map(r => {
    const ms = Date.parse(r.created_at)
    const delta = Number.isNaN(ms) || Number.isNaN(startedMs) ? 0 : (ms - startedMs) / 1000
    const t = (props.detail.targets || []).find(x => x.id === r.device_id)
    return {
      device_id: r.device_id,
      device_name: r.device_name,
      student_name: (t && t.bound_student_name) || '',
      checked_in: !!(t && t.bound_student_name),
      option_index: r.option_index,
      created_at: r.created_at,
      delta_sec: Math.max(0, delta),
    }
  })
})

function shortTime(s: string): string {
  if (!s) return '-'
  const idx = s.indexOf(' ')
  return idx > 0 ? s.slice(idx + 1) : s
}

function toggleReplay() {
  if (playing.value) stopReplay()
  else startReplay()
}
function startReplay() {
  const all = sortedResponses.value
  if (!all.length) return
  playing.value = true
  replayIndex.value = 0
  replayTimer = window.setInterval(() => {
    if (replayIndex.value === null) return
    if (replayIndex.value >= all.length) {
      stopReplay()
      replayIndex.value = null
    } else {
      replayIndex.value += 1
    }
  }, 350)
}
function stopReplay() {
  playing.value = false
  if (replayTimer) {
    window.clearInterval(replayTimer)
    replayTimer = undefined
  }
}
watch(
  () => [props.detail.session.id, props.detail.session.status],
  () => {
    stopReplay()
    replayIndex.value = null
  },
)
onBeforeUnmount(stopReplay)

function exportCSV() {
  const opts = optionsForChart.value
  const header = ['学生', '设备名', '设备ID', '班级', '签到', '选项', '选项内容', '时间']
  const rows = byStudentRows.value.map(r => [
    r.student_name || '',
    r.device_name || '',
    r.device_id || '',
    r.group_name || '',
    r.checked_in ? '已签到' : '未签到',
    r.option_index >= 0 ? letterOf(r.option_index) : '',
    r.option_index >= 0 ? (opts[r.option_index] || '') : '',
    r.created_at || '',
  ])
  const all = [header, ...rows]
  const csv = all.map(row => row.map(cell => {
    const s = String(cell ?? '')
    if (s.includes(',') || s.includes('"') || s.includes('\n') || s.includes('\r')) {
      return '"' + s.replace(/"/g, '""') + '"'
    }
    return s
  }).join(',')).join('\r\n')
  const blob = new Blob(['\uFEFF' + csv], { type: 'text/csv;charset=utf-8;' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `poll_${props.detail.session.id}_${Date.now()}.csv`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
</script>

<style scoped>
.poll-result {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.poll-panel {
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: var(--radius-md);
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.poll-panel-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.poll-panel-title-wrap {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}

.poll-panel-title {
  font-size: 14px;
  font-weight: 700;
  color: var(--ink-900);
}

.poll-chart-tip {
  font-size: 12px;
}

.poll-panel-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.poll-chart-wrap {
  width: 100%;
  background: var(--surface);
  border: 1px solid var(--line-soft);
  border-radius: 8px;
  padding: 8px 4px;
}

.poll-chart-wrap :deep(.echarts) {
  width: 100% !important;
  height: 100% !important;
}

.by-option {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.opt-group {
  background: var(--surface);
  border: 1px solid var(--line-soft);
  border-radius: 8px;
  padding: 12px 14px;
}

.opt-group-absent {
  border-style: dashed;
}

.opt-group-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}

.opt-letter {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  border-radius: 6px;
  color: #fff;
  font-weight: 700;
  font-size: 12px;
  flex-shrink: 0;
}

.opt-letter-absent {
  background: var(--ink-300) !important;
}

.opt-letter-sm {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border-radius: 5px;
  color: #fff;
  font-weight: 700;
  font-size: 11px;
  margin-right: 6px;
}

.opt-text {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink-900);
  flex: 1;
}

.opt-count {
  font-size: 13px;
  color: var(--ink-500);
  font-variant-numeric: tabular-nums;
}

.opt-award-btn {
  flex-shrink: 0;
}

.opt-voters {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.voter-chip {
  padding: 4px 10px;
  background: var(--surface-2);
  border-radius: 8px;
  border: 1px solid var(--line);
  display: inline-flex;
  align-items: center;
}

.voter-chip.is-unchecked {
  border-style: dashed;
}

.opt-empty {
  padding: 6px 0;
  font-size: 12px;
}

.opt-pick {
  display: inline-flex;
  align-items: center;
}

.timeline-view {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 380px;
  overflow-y: auto;
}

.tl-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  background: var(--surface);
  border: 1px solid var(--line-soft);
  border-radius: 8px;
}

.tl-time {
  font-variant-numeric: tabular-nums;
  font-size: 12px;
  width: 74px;
  color: var(--ink-700);
}

.tl-delta {
  font-variant-numeric: tabular-nums;
  font-size: 11px;
  width: 54px;
}

.muted {
  color: var(--ink-400);
}

@media (max-width: 768px) {
  .poll-panel {
    padding: 12px;
  }
  .opt-group {
    padding: 10px;
  }
  .tl-time {
    width: 64px;
  }
  .tl-delta {
    width: 46px;
  }
}
</style>

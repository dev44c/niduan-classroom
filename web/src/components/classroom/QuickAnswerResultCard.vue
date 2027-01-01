<template>
  <div class="qa-result">
    <InteractionProgressHeader :detail="detail" response-label="已抢答" />

    <div class="qa-layout">
      <!-- 左栏：冠军领奖台 + 亚季军速览 + 反应时间轴 -->
      <div class="qa-main">
        <div class="qa-hero" :class="{ 'has-winner': !!winner }">
          <template v-if="winner">
            <div class="qa-hero-top">
              <div class="qa-hero-icon">
                <el-icon :size="28"><Trophy /></el-icon>
              </div>
              <div class="qa-hero-meta">
                <div class="qa-hero-label">本轮抢答胜者 · 第 1 名</div>
                <div class="qa-hero-name">{{ winnerStudentName || winnerDeviceName }}</div>
                <div class="qa-hero-sub">
                  <el-tag v-if="winnerGroupName" type="info" size="small" effect="plain">{{ winnerGroupName }}</el-tag>
                  <span v-if="winnerDeviceName" class="muted">{{ winnerDeviceName }}</span>
                  <el-tag
                    :type="winnerCheckedIn ? 'success' : 'info'"
                    size="small"
                    effect="plain"
                  >
                    {{ winnerCheckedIn ? '已签到' : '未签到' }}
                  </el-tag>
                </div>
              </div>
              <div class="qa-hero-time">
                <div class="qa-rt-num">{{ winnerReactionSec.toFixed(2) }}<span class="qa-rt-unit">s</span></div>
                <div class="qa-rt-lab">反应时间</div>
              </div>
            </div>

            <!-- 亚军 / 季军速览 -->
            <div v-if="runnersUp.length" class="qa-runners">
              <div
                v-for="r in runnersUp"
                :key="`ru-${r.device_id}`"
                class="qa-runner"
              >
                <span class="qa-runner-rank">{{ r.rank }}</span>
                <div class="qa-runner-info">
                  <div class="qa-runner-name">{{ r.student_name || r.device_name }}</div>
                  <div class="qa-runner-sub muted">
                    {{ r.device_name }} · +{{ Math.max(0, r.delta_sec - winnerReactionSec).toFixed(2) }}s
                  </div>
                </div>
                <el-button
                  v-if="canAward"
                  size="small"
                  :icon="Star"
                  @click="$emit('award', [r.device_id])"
                >加分</el-button>
              </div>
            </div>

            <!-- 胜者快捷加分条 -->
            <div v-if="canAward" class="qa-hero-foot">
              <el-button
                size="default"
                :icon="Star"
                @click="$emit('award', [winner.device_id])"
              >
                给胜者加分
              </el-button>
              <el-button
                v-if="topThreeIds.length > 1"
                size="default"
                :icon="User"
                @click="$emit('award', topThreeIds)"
              >
                给前 {{ topThreeIds.length }} 名加分
              </el-button>
            </div>
          </template>

          <template v-else>
            <div class="qa-hero-empty">
              <div class="qa-hero-icon is-idle">
                <el-icon :size="26"><AlarmClock /></el-icon>
              </div>
              <div>
                <div class="qa-hero-name is-empty">{{ isActive ? '等待学生抢答…' : '暂无人抢答' }}</div>
                <div class="qa-hero-sub muted">{{ isActive ? '提交后第一名将立即高亮展示在此' : '本次抢答未产生胜者' }}</div>
              </div>
            </div>
          </template>
        </div>

        <!-- 反应时间轴 -->
        <div v-if="timelineRows.length" class="qa-timeline-card">
          <div class="qa-card-head">
            <span class="qa-card-title">反应时间轴</span>
            <span class="muted">悬停圆点查看与胜者的反应时间差</span>
          </div>
          <div class="qa-tl-track">
            <div class="qa-tl-axis" />
            <div
              v-for="(p, i) in timelineRows"
              :key="`tl-${p.device_id}-${i}`"
              class="qa-tl-point"
              :class="{ 'is-winner': p.is_winner, 'is-unchecked': !p.checked_in }"
              :style="{ left: p.left_pct + '%' }"
              :title="`${p.student_name || p.device_name} · ${p.delta_sec.toFixed(2)}s`"
              @click="canAward && $emit('award', [p.device_id])"
            >
              <div class="qa-tl-dot" />
              <div class="qa-tl-tip">
                <div class="qa-tl-tip-name">{{ p.student_name || p.device_name }}</div>
                <div class="qa-tl-tip-time">
                  {{ p.is_winner ? p.delta_sec.toFixed(2) + 's' : '+' + Math.max(0, p.delta_sec - winnerReactionSec).toFixed(2) + 's' }}
                </div>
              </div>
            </div>
            <div class="qa-tl-axis-label qa-tl-axis-left">0s</div>
            <div class="qa-tl-axis-label qa-tl-axis-right">{{ axisMaxSec.toFixed(1) }}s</div>
          </div>
        </div>
      </div>

      <!-- 右栏：抢答排行 / 未参与 即时切换面板 -->
      <div class="qa-side">
        <div class="qa-side-head">
          <el-segmented v-model="sideTab" :options="sideTabOptions" size="default" />
          <el-button size="small" :icon="Download" @click="exportCSV">导出</el-button>
        </div>

        <div v-if="sideTab === 'rank'" class="qa-list">
          <div v-if="!tableRows.length" class="qa-empty muted">暂无抢答记录</div>
          <div
            v-for="row in tableRows"
            :key="`r-${row.device_id}-${row.rank}`"
            class="qa-row"
            :class="{ 'is-first': row.rank === 1 }"
          >
            <span class="qa-rank-badge" :class="{ 'is-top': row.rank === 1 }">{{ row.rank }}</span>
            <div class="qa-row-who">
              <RespondentName
                :name="row.student_name"
                :device-name="row.device_name"
                :device-id="row.device_id"
                :checked-in="row.checked_in"
              />
              <div class="qa-row-sub muted">
                <span v-if="row.group_name">{{ row.group_name }} · </span>
                <span>{{ shortTime(row.created_at) }}</span>
              </div>
            </div>
            <div class="qa-row-right">
              <div class="qa-row-rt">
                <span class="qa-rt-val" :class="{ 'is-first': row.rank === 1 }">{{ row.delta_sec.toFixed(2) }}s</span>
                <span class="qa-rt-delta muted">
                  {{ row.rank === 1 ? '最快' : '+' + Math.max(0, row.delta_sec - winnerReactionSec).toFixed(2) + 's' }}
                </span>
              </div>
              <el-button
                v-if="canAward"
                size="small"
                text
                :icon="Star"
                title="给该学生加分"
                @click="$emit('award', [row.device_id])"
              />
            </div>
          </div>
        </div>

        <div v-else class="qa-absent-wrap">
          <div v-if="!nonResponders.length" class="qa-empty muted">全部目标均已参与抢答</div>
          <div v-else class="qa-absent-list">
            <div
              v-for="t in nonResponders"
              :key="`abs-${t.id}`"
              class="qa-absent-chip"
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
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { Download, Trophy, AlarmClock, Star, User } from '@element-plus/icons-vue'
import type { InteractionDetailResponse, InteractionResponseItem } from '@/api/classroom'
import InteractionProgressHeader from './InteractionProgressHeader.vue'
import RespondentName from './RespondentName.vue'

const props = defineProps<{
  detail: InteractionDetailResponse
  canAward?: boolean
}>()

defineEmits<{
  (e: 'relaunch'): void
  (e: 'award', deviceIds: string[]): void
}>()

const sideTab = ref<'rank' | 'absent'>('rank')

const session = computed(() => props.detail.session)
const responses = computed(() => props.detail.responses || [])
const isActive = computed(() => session.value.status === 'active')

const startedMs = computed(() => Date.parse(session.value.started_at || session.value.created_at || ''))

const winner = computed<InteractionResponseItem | null>(() => {
  const did = session.value.winner_device_id
  if (!did) return null
  return responses.value.find(r => r.device_id === did) || null
})

function targetFor(deviceId: string) {
  return (props.detail.targets || []).find(t => t.id === deviceId)
}

const winnerStudentName = computed(() => {
  if (!winner.value) return ''
  return targetFor(winner.value.device_id)?.bound_student_name || ''
})
const winnerDeviceName = computed(() => winner.value?.device_name || '')
const winnerGroupName = computed(() => winner.value?.group_name || '')
const winnerCheckedIn = computed(() => !!winnerStudentName.value)

const winnerReactionSec = computed(() => {
  const wAt = Date.parse(session.value.winner_at || winner.value?.created_at || '')
  if (Number.isNaN(wAt) || Number.isNaN(startedMs.value)) return 0
  return Math.max(0, (wAt - startedMs.value) / 1000)
})

interface Row {
  device_id: string
  device_name: string
  student_name: string
  checked_in: boolean
  group_name: string
  created_at: string
  delta_sec: number
  rank: number
  is_winner: boolean
}

const sortedRows = computed<Row[]>(() => {
  const sorted = [...responses.value].sort((a, b) => {
    return (a.created_at || '').localeCompare(b.created_at || '')
  })
  return sorted.map((r, idx) => {
    const t = targetFor(r.device_id)
    const ms = Date.parse(r.created_at)
    const delta = Number.isNaN(ms) || Number.isNaN(startedMs.value) ? 0 : (ms - startedMs.value) / 1000
    return {
      device_id: r.device_id,
      device_name: r.device_name,
      student_name: (t && t.bound_student_name) || '',
      checked_in: !!(t && t.bound_student_name),
      group_name: r.group_name || '',
      created_at: r.created_at,
      delta_sec: Math.max(0, delta),
      rank: idx + 1,
      is_winner: r.device_id === session.value.winner_device_id,
    }
  })
})

const tableRows = computed(() => sortedRows.value)
const runnersUp = computed(() => sortedRows.value.slice(1, 3))
const topThreeIds = computed(() => sortedRows.value.slice(0, 3).map(r => r.device_id))

const nonResponders = computed(() => {
  const acted = new Set(responses.value.map(r => r.device_id))
  return (props.detail.targets || []).filter(t => !acted.has(t.id))
})

const sideTabOptions = computed(() => [
  { label: `抢答排行 (${tableRows.value.length})`, value: 'rank' },
  { label: `未参与 (${nonResponders.value.length})`, value: 'absent' },
])

const axisMaxSec = computed(() => {
  const maxDelta = sortedRows.value.reduce((m, r) => Math.max(m, r.delta_sec), 0)
  return Math.max(1, maxDelta * 1.1)
})

const timelineRows = computed(() => {
  const max = axisMaxSec.value
  return sortedRows.value.map(r => ({
    ...r,
    left_pct: Math.max(0, Math.min(100, (r.delta_sec / max) * 100)),
  }))
})

function shortTime(s: string): string {
  if (!s) return '-'
  const idx = s.indexOf(' ')
  return idx > 0 ? s.slice(idx + 1) : s
}

function exportCSV() {
  const header = ['名次', '学生', '设备名', '设备ID', '班级', '签到', '反应时间(s)', '时间']
  const rows = sortedRows.value.map(r => [
    String(r.rank),
    r.student_name || '',
    r.device_name || '',
    r.device_id || '',
    r.group_name || '',
    r.checked_in ? '已签到' : '未签到',
    r.delta_sec.toFixed(3),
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
  a.download = `quick_answer_${session.value.id}_${Date.now()}.csv`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
</script>

<style scoped>
.qa-result {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.qa-layout {
  display: grid;
  grid-template-columns: minmax(0, 1.3fr) minmax(300px, 1fr);
  gap: 16px;
  align-items: start;
}

.qa-main {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

/* 冠军扁平卡片 */
.qa-hero {
  background: var(--surface-2);
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.qa-hero.has-winner {
  border-color: color-mix(in srgb, var(--brand) 35%, var(--line));
}

.qa-hero:not(.has-winner) {
  border-style: dashed;
}

.qa-hero-top {
  display: flex;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
}

.qa-hero-icon {
  flex-shrink: 0;
  width: 56px;
  height: 56px;
  border-radius: 12px;
  background: var(--warn-soft);
  color: var(--warn);
  display: flex;
  align-items: center;
  justify-content: center;
}

.qa-hero-icon.is-idle {
  background: var(--surface);
  border: 1px solid var(--line);
  color: var(--ink-400);
}

.qa-hero-meta {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.qa-hero-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-500);
}

.qa-hero-name {
  font-size: 28px;
  font-weight: 700;
  color: var(--ink-900);
  line-height: 1.15;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.qa-hero-name.is-empty {
  font-size: 18px;
  font-weight: 600;
  color: var(--ink-500);
}

.qa-hero-sub {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
}

.qa-hero-time {
  flex-shrink: 0;
  text-align: right;
  padding: 8px 14px;
  background: var(--surface);
  border: 1px solid var(--line-soft);
  border-radius: 8px;
}

.qa-rt-num {
  font-size: 28px;
  font-weight: 700;
  color: var(--brand);
  font-variant-numeric: tabular-nums;
  line-height: 1;
}

.qa-rt-unit {
  font-size: 14px;
  font-weight: 500;
  margin-left: 2px;
}

.qa-rt-lab {
  font-size: 11px;
  color: var(--ink-400);
  margin-top: 4px;
}

.qa-hero-empty {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 10px 0;
}

.qa-runners {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.qa-runner {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  background: var(--surface);
  border: 1px solid var(--line-soft);
  border-radius: 8px;
}

.qa-runner-rank {
  width: 24px;
  height: 24px;
  border-radius: 6px;
  background: var(--surface-2);
  border: 1px solid var(--line);
  color: var(--ink-600);
  font-size: 12px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.qa-runner-info {
  flex: 1;
  min-width: 0;
}

.qa-runner-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-900);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.qa-runner-sub {
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.qa-hero-foot {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding-top: 12px;
  border-top: 1px solid var(--line-soft);
}

/* 反应时间轴 */
.qa-timeline-card {
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: var(--radius-md);
  padding: 14px 16px;
}

.qa-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 18px;
  font-size: 12px;
}

.qa-card-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-900);
}

.qa-tl-track {
  position: relative;
  height: 52px;
  margin: 0 24px;
}

.qa-tl-axis {
  position: absolute;
  top: 50%;
  left: 0;
  right: 0;
  height: 2px;
  background: var(--line);
}

.qa-tl-axis-label {
  position: absolute;
  top: calc(50% + 10px);
  font-size: 11px;
  color: var(--ink-400);
  font-variant-numeric: tabular-nums;
}

.qa-tl-axis-left { left: -12px; }
.qa-tl-axis-right { right: -16px; }

.qa-tl-point {
  position: absolute;
  top: 50%;
  transform: translate(-50%, -50%);
  display: flex;
  flex-direction: column;
  align-items: center;
  cursor: pointer;
}

.qa-tl-dot {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: var(--brand);
  border: 2px solid var(--surface);
}

.qa-tl-point.is-winner .qa-tl-dot {
  width: 16px;
  height: 16px;
  background: var(--warn);
}

.qa-tl-point.is-unchecked .qa-tl-dot {
  background: var(--ink-300);
}

.qa-tl-tip {
  position: absolute;
  bottom: 100%;
  margin-bottom: 6px;
  font-size: 11px;
  white-space: nowrap;
  text-align: center;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 2px 7px;
  pointer-events: none;
  opacity: 0;
  transition: opacity 0.15s;
}

.qa-tl-point:hover .qa-tl-tip,
.qa-tl-point.is-winner .qa-tl-tip {
  opacity: 1;
}

.qa-tl-tip-name {
  font-weight: 600;
  color: var(--ink-900);
}

.qa-tl-tip-time {
  font-variant-numeric: tabular-nums;
  color: var(--ink-500);
}

/* 右侧排行/未参与面板 */
.qa-side {
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: var(--radius-md);
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.qa-side-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.qa-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 400px;
  overflow-y: auto;
}

.qa-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  background: var(--surface);
  border: 1px solid var(--line-soft);
  border-radius: 8px;
}

.qa-row.is-first {
  border-color: color-mix(in srgb, var(--brand) 30%, var(--line));
}

.qa-rank-badge {
  width: 24px;
  height: 24px;
  border-radius: 6px;
  background: var(--surface-2);
  color: var(--ink-500);
  font-size: 12px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  font-variant-numeric: tabular-nums;
}

.qa-rank-badge.is-top {
  background: var(--warn-soft);
  color: var(--warn);
}

.qa-row-who {
  flex: 1;
  min-width: 0;
}

.qa-row-sub {
  font-size: 11px;
  margin-top: 2px;
}

.qa-row-right {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}

.qa-row-rt {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  font-variant-numeric: tabular-nums;
}

.qa-rt-val {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-900);
}

.qa-rt-val.is-first {
  color: var(--brand);
}

.qa-rt-delta {
  font-size: 11px;
}

.qa-absent-wrap {
  max-height: 400px;
  overflow-y: auto;
}

.qa-absent-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.qa-absent-chip {
  padding: 5px 10px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
  display: inline-flex;
  align-items: center;
}

.qa-empty {
  text-align: center;
  padding: 28px 0;
  font-size: 13px;
}

.muted {
  color: var(--ink-400);
}

@media (max-width: 960px) {
  .qa-layout {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 640px) {
  .qa-runners {
    grid-template-columns: 1fr;
  }
  .qa-hero {
    padding: 14px;
  }
  .qa-hero-name {
    font-size: 22px;
    white-space: normal;
  }
  .qa-rt-num {
    font-size: 22px;
  }
}
</style>

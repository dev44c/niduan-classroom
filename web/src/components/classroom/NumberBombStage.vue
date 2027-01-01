<template>
  <div class="nb-admin-stage" :class="[`danger-${dangerLevel}`, { 'is-exploded': exploded }]">
    <!-- 顶部态势条 -->
    <div class="nb-status-bar">
      <div class="nb-status-left">
        <span class="nb-pill-round">第 {{ roundNo }} 轮 · 第 {{ turnNo }} 步</span>
        <span class="nb-pill-meta">初始区间 {{ minVal }} ~ {{ maxVal }} · 每次 {{ choicesCount }} 选 1</span>
      </div>

      <div class="nb-status-right">
        <!-- 防投屏剧透炸弹胶囊 -->
        <div class="nb-bomb-capsule" :class="{ revealed: isEnded || peekedBomb !== null }">
          <template v-if="isEnded">
            <span class="nb-bomb-icon">💣</span>
            <span>炸弹数字：<strong>{{ finalBombDisplay }}</strong></span>
          </template>
          <template v-else-if="peekedBomb !== null">
            <span class="nb-bomb-icon">💣</span>
            <span>炸弹：<strong>{{ peekedBomb }}</strong>（{{ peekLeftSec }}s）</span>
            <el-button size="small" link type="primary" @click="hidePeekedBomb">隐藏</el-button>
          </template>
          <template v-else>
            <span>🔒 炸弹已隐藏</span>
            <el-button
              size="small"
              plain
              :loading="peeking"
              @click="doPeekBomb"
            >偷看 5 秒</el-button>
          </template>
        </div>

        <el-button
          size="small"
          plain
          @click="muted = !muted"
        >{{ muted ? '🔇 已静音' : '🔊 音效开' }}</el-button>
      </div>
    </div>

    <!-- 动态收缩危险数轴 -->
    <div class="nb-axis-card">
      <div class="nb-axis-top">
        <span class="nb-axis-caption">当前安全区间</span>
        <span class="nb-danger-pill" :class="`pill-${dangerLevel}`">{{ dangerLabel }}</span>
      </div>

      <div class="nb-axis-big">
        <template v-if="exploded">
          <span class="nb-big-boom">💥 {{ finalBombDisplay }}</span>
        </template>
        <template v-else>
          <span>{{ currentLow }}</span>
          <span class="nb-big-sep">~</span>
          <span>{{ currentHigh }}</span>
        </template>
      </div>

      <div class="nb-track">
        <div class="nb-track-safe" :style="{ left: `${safeLeftPct}%`, width: `${safeWidthPct}%` }" />
      </div>

      <div class="nb-track-scale">
        <span>{{ minVal }}</span>
        <span>剩余 {{ remainingCount }} 个数字（{{ Math.round((remainingCount / Math.max(1, maxVal - minVal + 1)) * 100) }}%）</span>
        <span>{{ maxVal }}</span>
      </div>

      <div v-if="isFinalTrap && !isEnded" class="nb-trap-banner">
        ⚠ 绝杀收口：区间仅剩最后 1 个数字，下一位点击必爆！
      </div>
    </div>

    <!-- 焦点操控 / 引爆结算区 -->
    <div v-if="exploded" class="nb-boom-spotlight">
      <div class="nb-boom-badge">💥 炸弹引爆</div>
      <div class="nb-boom-headline">
        <strong>{{ extras?.exploded_name || extras?.exploded_device_id || '未知学生' }}</strong>
        踩中了炸弹 <strong>{{ finalBombDisplay }}</strong>！
      </div>
      <div v-if="detail.session.title" class="nb-boom-mission">
        互动任务：{{ detail.session.title }}
      </div>
      <div class="nb-boom-actions">
        <el-button
          v-if="canAward && extras?.exploded_device_id"
          type="warning"
          :icon="Star"
          @click="$emit('award', [extras.exploded_device_id])"
        >给中雷者加分</el-button>
        <el-button
          v-if="canAward && survivorIds.length"
          type="success"
          plain
          :icon="Star"
          @click="$emit('award', survivorIds)"
        >给幸存者加分（{{ survivorIds.length }}）</el-button>
        <el-button
          type="primary"
          :icon="RefreshRight"
          @click="$emit('relaunch')"
        >再来一局</el-button>
      </div>
    </div>

    <div v-else-if="isEnded" class="nb-closed-banner">
      <div>本局已手动结束，隐藏炸弹为 <strong>{{ finalBombDisplay }}</strong></div>
      <el-button type="primary" size="small" :icon="RefreshRight" @click="$emit('relaunch')">再来一局</el-button>
    </div>

    <div v-else class="nb-turn-panel">
      <div class="nb-turn-head">
        <div class="nb-turn-actor">
          <div class="nb-avatar" :style="avatarStyle(currentPlayerMeta)">
            <span v-if="!currentPlayerMeta.avatar_file_id">{{ initialChar(currentPlayerMeta.name) }}</span>
          </div>
          <div class="nb-actor-info">
            <div class="nb-actor-row">
              <span class="nb-actor-tag">当前拆弹人</span>
              <strong class="nb-actor-name">{{ currentPlayerMeta.name }}</strong>
              <el-tag v-if="extras?.current_player_offline" type="warning" size="small" effect="light">已离线 · 即将代选</el-tag>
            </div>
            <div class="nb-actor-sub">全班屏幕已同步候选数字卡片，等待其点击…</div>
          </div>
        </div>

        <div class="nb-turn-controls">
          <div class="nb-turn-countdown" :class="{ urgent: countdownSec !== null && countdownSec <= 3 }">
            {{ countdownSec !== null ? `${countdownSec}s` : '--' }}
          </div>
          <el-button
            size="default"
            type="warning"
            plain
            :loading="forcingPick"
            @click="doForcePick"
          >立即替选</el-button>
        </div>
      </div>

      <div class="nb-timer-track">
        <div
          class="nb-timer-fill"
          :class="{ urgent: countdownSec !== null && countdownSec <= 3 }"
          :style="{ width: `${countdownPct}%` }"
        />
      </div>

      <div class="nb-choices-preview">
        <div
          v-for="num in extras?.current_choices || []"
          :key="`adm-c-${turnNo}-${num}`"
          class="nb-choice-chip"
          :class="{ trapped: isFinalTrap }"
        >{{ num }}</div>
      </div>
    </div>

    <!-- 双栏：玩家队列 & 出牌战报 -->
    <div class="nb-bottom-grid">
      <div class="nb-panel">
        <div class="nb-panel-head">
          <span class="nb-panel-title">本轮队列与玩家状态</span>
          <span class="muted">共 {{ orderedPlayers.length }} 人</span>
        </div>
        <div class="nb-players-list">
          <div
            v-for="(p, idx) in orderedPlayers"
            :key="p.id"
            class="nb-player-item"
            :class="{
              'is-current': !isEnded && p.id === extras?.current_device_id,
              'is-boom': exploded && p.id === extras?.exploded_device_id,
            }"
          >
            <span class="nb-order-idx">{{ idx + 1 }}</span>
            <div class="nb-avatar-sm" :style="avatarStyle(p)">
              <span v-if="!p.avatar_file_id">{{ initialChar(p.name) }}</span>
            </div>
            <span
              class="nb-p-name"
              :class="{ clickable: canAward }"
              :title="canAward ? '点击快捷加分' : ''"
              @click="canAward && $emit('award', [p.id])"
            >{{ p.name }}</span>
            <span v-if="!p.online && !isEnded" class="nb-p-offline">离线</span>
            <el-tag v-if="exploded && p.id === extras?.exploded_device_id" type="danger" size="small" effect="dark">中雷</el-tag>
            <el-tag v-else-if="!isEnded && p.id === extras?.current_device_id" type="primary" size="small" effect="light">拆弹中</el-tag>
            <el-tag v-else-if="p.picked_in_round" type="success" size="small" effect="light">已安全</el-tag>
            <el-tag v-else type="info" size="small" effect="plain">排队中</el-tag>
          </div>
        </div>
      </div>

      <div class="nb-panel">
        <div class="nb-panel-head">
          <span class="nb-panel-title">出牌战报时间轴</span>
          <span class="muted">{{ movesReversed.length }} 条记录</span>
        </div>
        <div v-if="!movesReversed.length" class="nb-empty-moves muted">尚无人出牌，等待第一位同学操作…</div>
        <div v-else class="nb-moves-list">
          <div
            v-for="mv in movesReversed"
            :key="`mv-${mv.turn_no}`"
            class="nb-move-row"
            :class="{ 'is-boom': mv.result === 'boom' }"
          >
            <span class="nb-mv-step">#{{ mv.turn_no }}</span>
            <span class="nb-mv-round">R{{ mv.round_no }}</span>
            <strong class="nb-mv-name">{{ mv.name }}</strong>
            <span class="nb-mv-num">{{ mv.number }}</span>
            <el-tag v-if="mv.auto" size="small" type="warning" effect="plain">{{ autoReasonLabel(mv.auto_reason) }}</el-tag>
            <span class="nb-mv-res">
              {{ mv.result === 'boom' ? '💥 引爆炸弹！' : `安全 → ${mv.low_after}~${mv.high_after}` }}
            </span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RefreshRight, Star } from '@element-plus/icons-vue'
import {
  forcePickNumberBomb,
  peekNumberBomb,
  type InteractionDetailResponse,
  type NumberBombExtras,
} from '@/api/classroom'
import { playBombSound } from '@/student/interaction/bombAudio'

const props = defineProps<{
  detail: InteractionDetailResponse
  canAward?: boolean
}>()

const emit = defineEmits<{
  (e: 'relaunch'): void
  (e: 'award', deviceIds?: string[]): void
  (e: 'updated', detail: InteractionDetailResponse): void
}>()

const AVATAR_PALETTE = [
  '#f43f5e', '#8b5cf6', '#0ea5e9', '#10b981',
  '#f59e0b', '#ec4899', '#6366f1', '#14b8a6',
]

const muted = ref(false)
const peeking = ref(false)
const forcingPick = ref(false)
const peekedBomb = ref<number | null>(null)
const peekLeftSec = ref(0)
let peekTimeoutId: number | undefined
let peekTickId: number | undefined

const localRemainingMs = ref<number | null>(null)
let deadlinePerfMs: number | null = null
let turnTimerId: number | undefined

const extras = computed<NumberBombExtras | null>(() => {
  const ex = props.detail?.session?.extras
  return ex && typeof ex === 'object' ? (ex as NumberBombExtras) : null
})

const isEnded = computed(() =>
  Boolean(props.detail?.session?.status !== 'active' || extras.value?.exploded),
)
const exploded = computed(() => Boolean(extras.value?.exploded))
const minVal = computed(() => Number(extras.value?.min_val ?? 1))
const maxVal = computed(() => Number(extras.value?.max_val ?? 100))
const currentLow = computed(() => Number(extras.value?.current_low ?? minVal.value))
const currentHigh = computed(() => Number(extras.value?.current_high ?? maxVal.value))
const choicesCount = computed(() => Number(extras.value?.choices_count ?? 6))
const roundNo = computed(() => Number(extras.value?.round_no ?? 1))
const turnNo = computed(() => Number(extras.value?.turn_no ?? 1))
const dangerLevel = computed(() => extras.value?.danger_level || 'normal')
const isFinalTrap = computed(() => Boolean(extras.value?.is_final_trap || currentLow.value === currentHigh.value))
const remainingCount = computed(() => Math.max(1, currentHigh.value - currentLow.value + 1))

const finalBombDisplay = computed(() => {
  const b = extras.value?.exploded_number ?? extras.value?.bomb
  return b !== null && b !== undefined ? String(b) : '?'
})

const safeLeftPct = computed(() => {
  const span = Math.max(1, maxVal.value - minVal.value)
  return Math.max(0, Math.min(96, ((currentLow.value - minVal.value) / span) * 100))
})

const safeWidthPct = computed(() => {
  const span = Math.max(1, maxVal.value - minVal.value)
  const raw = ((currentHigh.value - currentLow.value) / span) * 100
  return Math.max(3, Math.min(100 - safeLeftPct.value, raw))
})

const dangerLabel = computed(() => {
  if (exploded.value) return '已引爆'
  if (dangerLevel.value === 'final') return '终极绝杀'
  if (dangerLevel.value === 'critical') return '高危区间'
  if (dangerLevel.value === 'warning') return '警戒收紧'
  return '安全探索'
})

const targetMap = computed(() => {
  const map: Record<string, (typeof props.detail.targets)[number]> = {}
  for (const t of props.detail?.targets || []) {
    map[t.id] = t
  }
  return map
})

const orderedPlayers = computed(() => {
  const ex = extras.value
  const pMap = ex?.players || {}
  const order = ex?.turn_order?.length ? ex.turn_order : (props.detail?.targets || []).map(t => t.id)
  return order.map(id => {
    const p = pMap[id]
    const t = targetMap.value[id]
    return {
      id,
      name: p?.name || t?.bound_student_name || t?.name || id,
      avatar_file_id: p?.avatar_file_id || t?.avatar_file_id || '',
      picked_in_round: Boolean(p?.picked_in_round),
      online: t ? t.status === 'online' : true,
    }
  })
})

const currentPlayerMeta = computed(() => {
  const curId = extras.value?.current_device_id || ''
  return orderedPlayers.value.find(p => p.id === curId) || {
    id: curId,
    name: curId || '--',
    avatar_file_id: '',
    picked_in_round: false,
    online: true,
  }
})

const survivorIds = computed(() => {
  const expId = extras.value?.exploded_device_id || ''
  return orderedPlayers.value.map(p => p.id).filter(id => id && id !== expId)
})

const movesReversed = computed(() => [...(extras.value?.moves || [])].reverse())

const turnTimeoutMs = computed(() => Math.max(1000, Number(extras.value?.turn_timeout_sec ?? 12) * 1000))
const countdownSec = computed<number | null>(() => {
  if (localRemainingMs.value === null) return null
  return Math.max(0, Math.ceil(localRemainingMs.value / 1000))
})
const countdownPct = computed(() => {
  if (localRemainingMs.value === null) return 100
  return Math.max(0, Math.min(100, (localRemainingMs.value / turnTimeoutMs.value) * 100))
})

function initialChar(name: string): string {
  const s = (name || '').trim()
  return s ? s.slice(0, 1).toUpperCase() : '?'
}

function avatarStyle(p: { name: string; avatar_file_id?: string }): Record<string, string> {
  let h = 0
  for (let i = 0; i < (p.name || '').length; i++) {
    h = (h * 31 + p.name.charCodeAt(i)) | 0
  }
  return { background: AVATAR_PALETTE[Math.abs(h) % AVATAR_PALETTE.length] }
}

function autoReasonLabel(reason?: string): string {
  if (reason === 'offline') return '离线替选'
  if (reason === 'teacher') return '老师替选'
  return '超时替选'
}

function hidePeekedBomb() {
  peekedBomb.value = null
  peekLeftSec.value = 0
  if (peekTimeoutId !== undefined) {
    window.clearTimeout(peekTimeoutId)
    peekTimeoutId = undefined
  }
  if (peekTickId !== undefined) {
    window.clearInterval(peekTickId)
    peekTickId = undefined
  }
}

async function doPeekBomb() {
  if (!props.detail?.session?.id) return
  peeking.value = true
  try {
    const res = await peekNumberBomb(props.detail.session.id)
    if (res.ok && res.bomb !== null && res.bomb !== undefined) {
      hidePeekedBomb()
      peekedBomb.value = res.bomb
      peekLeftSec.value = 5
      peekTickId = window.setInterval(() => {
        if (peekLeftSec.value > 1) peekLeftSec.value -= 1
      }, 1000)
      peekTimeoutId = window.setTimeout(() => {
        hidePeekedBomb()
      }, 5000)
    }
  } catch {
    // 全局拦截器提示
  } finally {
    peeking.value = false
  }
}

async function doForcePick() {
  if (!props.detail?.session?.id || isEnded.value) return
  forcingPick.value = true
  try {
    const res = await forcePickNumberBomb(props.detail.session.id)
    if (res.ok) {
      emit('updated', res)
    }
  } catch {
    // 全局拦截器提示
  } finally {
    forcingPick.value = false
  }
}

function clearTurnTimer() {
  if (turnTimerId !== undefined) {
    window.clearInterval(turnTimerId)
    turnTimerId = undefined
  }
}

function syncTurnTimer() {
  clearTurnTimer()
  if (isEnded.value || !extras.value?.turn_expires_at) {
    localRemainingMs.value = isEnded.value ? 0 : null
    deadlinePerfMs = null
    return
  }
  const expMs = Date.parse(extras.value.turn_expires_at)
  if (!Number.isFinite(expMs)) {
    localRemainingMs.value = null
    deadlinePerfMs = null
    return
  }
  const srvNow = props.detail.server_now ? Date.parse(props.detail.server_now) : NaN
  const anchorNow = Number.isFinite(srvNow) ? srvNow : Date.now()
  const rem = Math.max(0, expMs - anchorNow)
  deadlinePerfMs = performance.now() + rem
  localRemainingMs.value = rem

  turnTimerId = window.setInterval(() => {
    if (deadlinePerfMs === null || isEnded.value) {
      clearTurnTimer()
      return
    }
    localRemainingMs.value = Math.max(0, deadlinePerfMs - performance.now())
    if (localRemainingMs.value <= 0) clearTurnTimer()
  }, 150)
}

watch(
  () => props.detail?.session?.id,
  () => {
    hidePeekedBomb()
  },
)

watch(
  () => [props.detail?.session?.id, extras.value?.turn_no, extras.value?.turn_expires_at, isEnded.value],
  () => {
    syncTurnTimer()
  },
  { immediate: true },
)

watch(
  () => [turnNo.value, exploded.value] as const,
  ([newTurn, newExp], oldVal) => {
    if (muted.value || extras.value?.enable_effects === false) return
    const prevTurn = oldVal?.[0]
    const prevExp = oldVal?.[1]
    if (newExp && !prevExp) {
      playBombSound('boom')
    } else if (!newExp && prevTurn !== undefined && newTurn !== prevTurn && extras.value?.last_move?.result === 'safe') {
      playBombSound(dangerLevel.value === 'critical' || dangerLevel.value === 'final' ? 'danger' : 'safe')
    }
  },
)

onBeforeUnmount(() => {
  hidePeekedBomb()
  clearTurnTimer()
})
</script>

<style scoped lang="scss">
.nb-admin-stage {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.nb-admin-stage.is-exploded {
  animation: admin-bomb-shake 0.5s ease-in-out;
}

@keyframes admin-bomb-shake {
  0%, 100% { transform: translate(0, 0); }
  20% { transform: translate(-6px, -2px); }
  40% { transform: translate(6px, 2px); }
  60% { transform: translate(-4px, 1px); }
  80% { transform: translate(4px, -1px); }
}

.nb-status-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.nb-status-left,
.nb-status-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.nb-pill-round {
  padding: 4px 12px;
  border-radius: 999px;
  background: var(--brand-soft);
  color: var(--brand);
  font-size: 13px;
  font-weight: 700;
}

.nb-pill-meta {
  font-size: 13px;
  color: var(--ink-500);
}

.nb-bomb-capsule {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 4px 12px;
  border-radius: 999px;
  background: var(--surface-2);
  border: 1px solid var(--line);
  font-size: 13px;
  color: var(--ink-700);
}

.nb-bomb-capsule.revealed {
  border-color: color-mix(in srgb, var(--bad) 45%, var(--line));
  background: var(--bad-soft);
  color: var(--bad);
}

.nb-axis-card {
  padding: 20px 24px;
  border-radius: var(--radius-md);
  background: var(--surface-2);
  border: 1px solid var(--line);
  transition: border-color 0.25s ease;
}

.danger-warning .nb-axis-card {
  border-color: color-mix(in srgb, var(--warn) 60%, var(--line));
}

.danger-critical .nb-axis-card,
.danger-final .nb-axis-card {
  border-color: color-mix(in srgb, var(--bad) 65%, var(--line));
}

.nb-axis-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.nb-axis-caption {
  font-size: 13px;
  color: var(--ink-500);
}

.nb-danger-pill {
  padding: 2px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 700;
}

.pill-normal {
  background: var(--brand-soft);
  color: var(--brand);
}

.pill-warning {
  background: var(--warn-soft);
  color: var(--warn);
}

.pill-critical,
.pill-final {
  background: var(--bad-soft);
  color: var(--bad);
}

.nb-axis-big {
  margin: 10px 0 14px;
  text-align: center;
  font-size: 44px;
  font-weight: 800;
  color: var(--ink-900);
  font-variant-numeric: tabular-nums;
  line-height: 1.1;
}

.nb-big-sep {
  margin: 0 16px;
  color: var(--ink-400);
  font-weight: 600;
}

.nb-big-boom {
  color: var(--bad);
}

.nb-track {
  position: relative;
  height: 14px;
  border-radius: 999px;
  background: var(--line);
  overflow: hidden;
}

.nb-track-safe {
  position: absolute;
  top: 0;
  bottom: 0;
  border-radius: 999px;
  background: var(--brand);
  transition: left 0.35s ease, width 0.35s ease;
}

.danger-warning .nb-track-safe {
  background: var(--warn);
}

.danger-critical .nb-track-safe,
.danger-final .nb-track-safe {
  background: var(--bad);
}

.nb-track-scale {
  display: flex;
  justify-content: space-between;
  margin-top: 8px;
  font-size: 12px;
  color: var(--ink-500);
}

.nb-trap-banner {
  margin-top: 12px;
  padding: 8px 14px;
  border-radius: 8px;
  text-align: center;
  font-size: 13px;
  font-weight: 700;
  background: var(--bad-soft);
  color: var(--bad);
}

.nb-boom-spotlight {
  padding: 24px;
  border-radius: var(--radius-md);
  background: var(--bad-soft);
  border: 1px solid color-mix(in srgb, var(--bad) 50%, var(--line));
  text-align: center;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}

.nb-boom-badge {
  padding: 3px 12px;
  border-radius: 999px;
  background: var(--bad);
  color: #fff;
  font-size: 12px;
  font-weight: 700;
}

.nb-boom-headline {
  font-size: 22px;
  color: var(--ink-900);
}

.nb-boom-mission {
  font-size: 14px;
  color: var(--ink-600);
}

.nb-boom-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 10px;
  margin-top: 6px;
}

.nb-closed-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 20px;
  border-radius: var(--radius-md);
  background: var(--surface-2);
  border: 1px solid var(--line);
  color: var(--ink-700);
}

.nb-turn-panel {
  padding: 18px 20px;
  border-radius: var(--radius-md);
  background: var(--surface);
  border: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.nb-turn-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
}

.nb-turn-actor {
  display: flex;
  align-items: center;
  gap: 12px;
}

.nb-avatar {
  width: 46px;
  height: 46px;
  border-radius: 50%;
  color: #fff;
  font-size: 18px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.nb-actor-info {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.nb-actor-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.nb-actor-tag {
  padding: 2px 8px;
  border-radius: 6px;
  background: var(--brand-soft);
  color: var(--brand);
  font-size: 12px;
  font-weight: 700;
}

.nb-actor-name {
  font-size: 18px;
  color: var(--ink-900);
}

.nb-actor-sub {
  font-size: 12px;
  color: var(--ink-500);
}

.nb-turn-controls {
  display: flex;
  align-items: center;
  gap: 12px;
}

.nb-turn-countdown {
  font-size: 26px;
  font-weight: 800;
  color: var(--ink-900);
  font-variant-numeric: tabular-nums;
  min-width: 48px;
  text-align: right;
}

.nb-turn-countdown.urgent {
  color: var(--bad);
}

.nb-timer-track {
  height: 5px;
  border-radius: 999px;
  background: var(--line-soft);
  overflow: hidden;
}

.nb-timer-fill {
  height: 100%;
  background: var(--brand);
  transition: width 0.15s linear;
}

.nb-timer-fill.urgent {
  background: var(--bad);
}

.nb-choices-preview {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

.nb-choice-chip {
  min-width: 72px;
  padding: 10px 16px;
  border-radius: 10px;
  background: var(--surface-2);
  border: 1px solid color-mix(in srgb, var(--brand) 38%, var(--line));
  color: var(--ink-900);
  font-size: 20px;
  font-weight: 800;
  text-align: center;
  font-variant-numeric: tabular-nums;
}

.nb-choice-chip.trapped {
  background: var(--bad-soft);
  border-color: var(--bad);
  color: var(--bad);
}

.nb-bottom-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}

@media (max-width: 860px) {
  .nb-bottom-grid {
    grid-template-columns: 1fr;
  }
}

.nb-panel {
  padding: 16px;
  border-radius: var(--radius-md);
  background: var(--surface);
  border: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.nb-panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
}

.nb-panel-title {
  font-size: 14px;
  font-weight: 700;
  color: var(--ink-900);
}

.nb-players-list,
.nb-moves-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 280px;
  overflow-y: auto;
}

.nb-player-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
}

.nb-player-item.is-current {
  border-color: var(--brand);
  background: var(--brand-soft);
}

.nb-player-item.is-boom {
  border-color: var(--bad);
  background: var(--bad-soft);
}

.nb-order-idx {
  width: 18px;
  font-size: 12px;
  font-weight: 700;
  color: var(--ink-400);
  text-align: center;
}

.nb-avatar-sm {
  width: 28px;
  height: 28px;
  border-radius: 50%;
  color: #fff;
  font-size: 12px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.nb-p-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-900);
}

.nb-p-name.clickable {
  cursor: pointer;
}

.nb-p-name.clickable:hover {
  color: var(--brand);
}

.nb-p-offline {
  font-size: 11px;
  color: var(--warn);
}

.nb-empty-moves {
  padding: 24px 0;
  text-align: center;
  font-size: 13px;
}

.nb-move-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  font-size: 13px;
}

.nb-move-row.is-boom {
  background: var(--bad-soft);
  border-color: color-mix(in srgb, var(--bad) 50%, var(--line));
}

.nb-mv-step {
  font-size: 12px;
  color: var(--ink-400);
}

.nb-mv-round {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--surface);
  border: 1px solid var(--line);
  font-size: 11px;
  color: var(--ink-500);
}

.nb-mv-name {
  color: var(--ink-900);
}

.nb-mv-num {
  padding: 1px 8px;
  border-radius: 6px;
  background: var(--brand-soft);
  color: var(--brand);
  font-weight: 800;
  font-variant-numeric: tabular-nums;
}

.nb-move-row.is-boom .nb-mv-num {
  background: var(--bad);
  color: #fff;
}

.nb-mv-res {
  margin-left: auto;
  font-size: 12px;
  color: var(--ink-500);
}

.nb-move-row.is-boom .nb-mv-res {
  color: var(--bad);
  font-weight: 700;
}

.muted {
  color: var(--ink-400);
}
</style>

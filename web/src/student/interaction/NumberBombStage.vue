<template>
  <section
    class="nb-stage"
    :class="[
      `danger-${dangerLevel}`,
      { 'is-exploded': Boolean(session.exploded), 'is-my-turn': Boolean(session.is_my_turn && !isEnded) },
    ]"
    data-testid="number-bomb-stage"
  >
    <!-- 顶部轮次与音效控制 -->
    <div class="nb-topbar">
      <div class="nb-round-chips">
        <span class="nb-round-chip" data-testid="nb-round-badge">第 {{ session.round_no || 1 }} 轮</span>
        <span class="nb-step-chip">第 {{ session.turn_no || 1 }} 步</span>
        <span v-if="session.title" class="nb-mission" :title="session.title">{{ session.title }}</span>
      </div>
      <button
        type="button"
        class="nb-mute-btn"
        data-testid="nb-mute-btn"
        :title="muted ? '开启音效' : '静音'"
        @click="muted = !muted"
      >
        {{ muted ? '🔇 静音' : '🔊 音效' }}
      </button>
    </div>

    <!-- 动态收缩危险数轴 -->
    <div class="nb-range-card" data-testid="nb-range-card">
      <div class="nb-range-head">
        <span class="nb-range-label">当前安全区间</span>
        <span class="nb-danger-tag" :class="`tag-${dangerLevel}`">
          {{ dangerLabel }}
        </span>
      </div>

      <div class="nb-range-numbers" data-testid="nb-range-text">
        <template v-if="session.exploded">
          <span class="nb-boom-num">💥 {{ session.exploded_number ?? session.bomb ?? '?' }}</span>
        </template>
        <template v-else>
          <span>{{ lowVal }}</span>
          <span class="nb-range-tilde">~</span>
          <span>{{ highVal }}</span>
        </template>
      </div>

      <div class="nb-axis-wrap" aria-hidden="true">
        <div class="nb-axis-track">
          <div
            class="nb-axis-safe"
            :style="{ left: `${safeLeftPct}%`, width: `${safeWidthPct}%` }"
          />
        </div>
        <div class="nb-axis-scale">
          <span>{{ minVal }}</span>
          <span>剩余 {{ remainingCount }} 个数字</span>
          <span>{{ maxVal }}</span>
        </div>
      </div>

      <div v-if="session.is_final_trap && !isEnded" class="nb-final-trap" data-testid="nb-final-trap">
        ⚠ 绝杀收口！区间仅剩最后 1 个数字，点击必爆！
      </div>
    </div>

    <!-- 引爆结算卡 -->
    <div v-if="session.exploded" class="nb-boom-card" data-testid="nb-boom-card">
      <div class="nb-boom-ring" aria-hidden="true" />
      <div class="nb-boom-emoji" aria-hidden="true">💥</div>
      <div class="nb-boom-title">
        {{ iExploded ? '糟糕，你踩中了数字炸弹！' : `${session.exploded_name || '同学'} 踩中了炸弹！` }}
      </div>
      <div class="nb-boom-sub">
        炸弹数字为 <strong>{{ session.exploded_number ?? session.bomb }}</strong>
        <template v-if="session.title"> · 任务：{{ session.title }}</template>
      </div>
    </div>

    <!-- 教师提前结束 -->
    <div v-else-if="isEnded" class="nb-closed-card" data-testid="nb-closed-card">
      <div class="nb-closed-title">活动已结束</div>
      <div v-if="session.bomb != null" class="nb-closed-sub">本局炸弹数字是 <strong>{{ session.bomb }}</strong></div>
    </div>

    <!-- 进行中：当前拆弹人 + 候选数字卡片 -->
    <template v-else>
      <div class="nb-turn-card" :class="{ mine: session.is_my_turn }" data-testid="nb-turn-card">
        <div class="nb-turn-user">
          <img
            v-if="currentAvatarUrl && !brokenAvatars.has(currentAvatarUrl)"
            :src="currentAvatarUrl"
            :alt="session.current_name || ''"
            class="nb-avatar"
            @error="markBroken(currentAvatarUrl)"
          />
          <span
            v-else
            class="nb-avatar-fallback"
            :style="{ background: fallbackColor(session.current_name || '') }"
          >
            {{ initialChar(session.current_name || '') }}
          </span>
          <div class="nb-turn-meta">
            <div class="nb-turn-who">
              <span v-if="session.is_my_turn" class="nb-my-badge" data-testid="nb-my-turn-badge">轮到你拆弹</span>
              <span v-else class="nb-watch-badge" data-testid="nb-watch-badge">观战同步</span>
              <strong class="nb-player-name">{{ session.current_name || session.current_device_id }}</strong>
              <span v-if="session.current_player_offline" class="nb-offline-tag">已离线 · 即将代选</span>
            </div>
            <div class="nb-turn-hint">
              {{ session.is_my_turn ? '请从下方选出 1 个安全数字（超时自动随机替选）' : `正在等待 ${session.current_name || '当前同学'} 选数` }}
            </div>
          </div>
          <div
            v-if="countdownSec !== null"
            class="nb-timer-num"
            :class="{ urgent: countdownSec <= 3 }"
            data-testid="nb-turn-timer"
          >
            {{ countdownSec }}s
          </div>
        </div>
        <div class="nb-timer-bar-track">
          <div
            class="nb-timer-bar-fill"
            :class="{ urgent: countdownSec !== null && countdownSec <= 3 }"
            :style="{ width: `${countdownPct}%` }"
          />
        </div>
      </div>

      <!-- 最新战报提示 -->
      <div v-if="session.last_move" class="nb-last-move" data-testid="nb-last-move">
        <span class="nb-last-tag">上一步</span>
        <span class="nb-last-text">
          <strong>{{ session.last_move.name }}</strong> 选择了
          <strong class="nb-last-num">{{ session.last_move.number }}</strong>
          <template v-if="session.last_move.auto">
            （{{ autoReasonText(session.last_move.auto_reason) }}）
          </template>
          → 安全通过，范围缩至 {{ session.last_move.low_after }} ~ {{ session.last_move.high_after }}
        </span>
      </div>

      <!-- 候选数字网格 -->
      <div class="nb-choices-grid" data-testid="nb-choices-grid">
        <button
          v-for="num in session.current_choices ?? []"
          :key="`${session.turn_no}-${num}`"
          type="button"
          class="nb-choice-btn"
          :class="{
            clickable: session.is_my_turn && !submitting,
            watching: !session.is_my_turn,
            trapped: session.is_final_trap,
          }"
          :data-testid="`nb-choice-${num}`"
          :disabled="!session.is_my_turn || submitting || isEnded"
          @click="onPick(num)"
        >
          <span class="nb-choice-val">{{ num }}</span>
          <span v-if="session.is_my_turn" class="nb-choice-sub">
            {{ session.is_final_trap ? '引爆' : '选择' }}
          </span>
        </button>
      </div>
    </template>

    <!-- 底部最近出牌流水 -->
    <div v-if="recentMoves.length > 0" class="nb-moves-strip" data-testid="nb-moves-strip">
      <div v-for="mv in recentMoves" :key="`mv-${mv.turn_no}`" class="nb-move-pill" :class="{ boom: mv.result === 'boom' }">
        <span>#{{ mv.turn_no }} {{ mv.name }}: <b>{{ mv.number }}</b></span>
        <span v-if="mv.auto" class="nb-auto-mini">代选</span>
        <span>{{ mv.result === 'boom' ? '💥' : '✓' }}</span>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { hostBridge } from '../bridge'
import { playBombSound } from './bombAudio'
import type { InteractionSessionPayload } from './types'

const props = defineProps<{
  session: InteractionSessionPayload
  submitting?: boolean
}>()

const emit = defineEmits<{
  (e: 'pick', num: number, turnNo: number): void
}>()

const AVATAR_PALETTE = [
  '#f43f5e', '#8b5cf6', '#0ea5e9', '#10b981',
  '#f59e0b', '#ec4899', '#6366f1', '#14b8a6',
]

const muted = ref(false)
const brokenAvatars = reactive(new Set<string>())
const localRemainingMs = ref<number | null>(null)
let deadlinePerfMs: number | null = null
let timerId: number | null = null
let lastTickSec: number | null = null
let turnSoundTimer: number | null = null

const isEnded = computed(() =>
  Boolean(props.session.ended || props.session.exploded || props.session.status === 'closed'),
)
const minVal = computed(() => Number(props.session.min_val ?? 1))
const maxVal = computed(() => Number(props.session.max_val ?? 100))
const lowVal = computed(() => Number(props.session.current_low ?? minVal.value))
const highVal = computed(() => Number(props.session.current_high ?? maxVal.value))
const remainingCount = computed(() => Math.max(1, highVal.value - lowVal.value + 1))

const safeLeftPct = computed(() => {
  const span = Math.max(1, maxVal.value - minVal.value)
  const raw = ((lowVal.value - minVal.value) / span) * 100
  return Math.max(0, Math.min(96, raw))
})

const safeWidthPct = computed(() => {
  const span = Math.max(1, maxVal.value - minVal.value)
  const raw = ((highVal.value - lowVal.value) / span) * 100
  return Math.max(4, Math.min(100 - safeLeftPct.value, raw))
})

const dangerLevel = computed(() => props.session.danger_level || 'normal')

const dangerLabel = computed(() => {
  if (props.session.exploded) return '已引爆'
  if (dangerLevel.value === 'final') return '终极绝杀'
  if (dangerLevel.value === 'critical') return '高危区间'
  if (dangerLevel.value === 'warning') return '警戒收紧'
  return '安全探索'
})

const iExploded = computed(() =>
  Boolean(
    props.session.exploded
    && props.session.my_device_id
    && props.session.exploded_device_id === props.session.my_device_id,
  ),
)

const currentAvatarUrl = computed(() => {
  const rid = props.session.current_avatar_resource_id || ''
  return rid ? hostBridge.resourceUrl(rid) : ''
})

const turnTimeoutMs = computed(() => Math.max(1000, Number(props.session.turn_timeout_sec ?? 12) * 1000))
const countdownSec = computed<number | null>(() => {
  if (localRemainingMs.value === null) return null
  return Math.max(0, Math.ceil(localRemainingMs.value / 1000))
})
const countdownPct = computed(() => {
  if (localRemainingMs.value === null) return 100
  return Math.max(0, Math.min(100, (localRemainingMs.value / turnTimeoutMs.value) * 100))
})

const recentMoves = computed(() => [...(props.session.moves ?? [])].slice(-4).reverse())

function effectsAllowed(): boolean {
  return !muted.value && props.session.enable_effects !== false
}

function markBroken(url: string) {
  if (url) brokenAvatars.add(url)
}

function initialChar(name: string): string {
  const s = (name || '').trim()
  return s ? s.slice(0, 1).toUpperCase() : '?'
}

function fallbackColor(name: string): string {
  let h = 0
  for (let i = 0; i < name.length; i++) {
    h = (h * 31 + name.charCodeAt(i)) | 0
  }
  return AVATAR_PALETTE[Math.abs(h) % AVATAR_PALETTE.length]
}

function autoReasonText(reason?: string): string {
  if (reason === 'offline') return '离线替选'
  if (reason === 'teacher') return '老师替选'
  return '超时替选'
}

function clearTimer() {
  if (timerId !== null) {
    window.clearInterval(timerId)
    timerId = null
  }
}

function syncTurnTimer() {
  clearTimer()
  lastTickSec = null
  if (isEnded.value) {
    localRemainingMs.value = 0
    deadlinePerfMs = null
    return
  }
  let ms: number | null = null
  if (typeof props.session.turn_remaining_ms === 'number' && Number.isFinite(props.session.turn_remaining_ms)) {
    ms = Math.max(0, props.session.turn_remaining_ms)
  } else if (props.session.turn_expires_at) {
    const parsed = Date.parse(props.session.turn_expires_at)
    if (Number.isFinite(parsed)) ms = Math.max(0, parsed - Date.now())
  }
  if (ms === null) {
    localRemainingMs.value = null
    deadlinePerfMs = null
    return
  }
  deadlinePerfMs = performance.now() + ms
  localRemainingMs.value = ms

  const tick = () => {
    if (deadlinePerfMs === null || isEnded.value) {
      clearTimer()
      return
    }
    const left = Math.max(0, deadlinePerfMs - performance.now())
    localRemainingMs.value = left
    const sec = Math.ceil(left / 1000)
    if (sec >= 1 && sec <= 3 && sec !== lastTickSec) {
      lastTickSec = sec
      if (effectsAllowed() && props.session.is_my_turn) {
        playBombSound('tick')
      }
    }
    if (left <= 0) {
      clearTimer()
    }
  }
  timerId = window.setInterval(tick, 120)
}

function onPick(num: number) {
  if (!props.session.is_my_turn || props.submitting || isEnded.value) return
  emit('pick', num, Number(props.session.turn_no ?? 1))
}

watch(
  () => [props.session.session_id, props.session.turn_no, props.session.turn_expires_at, props.session.turn_remaining_ms, isEnded.value],
  () => {
    syncTurnTimer()
  },
  { immediate: true },
)

watch(
  () => [props.session.turn_no, props.session.exploded] as const,
  ([newTurn, newExp], oldVal) => {
    if (!effectsAllowed()) return
    const prevTurn = oldVal?.[0]
    const prevExp = oldVal?.[1]
    if (newExp && !prevExp) {
      playBombSound('boom')
      return
    }
    if (!newExp && prevTurn !== undefined && newTurn !== prevTurn) {
      if (props.session.last_move?.result === 'safe') {
        playBombSound(dangerLevel.value === 'critical' || dangerLevel.value === 'final' ? 'danger' : 'safe')
      }
      if (props.session.is_my_turn) {
        if (turnSoundTimer !== null) window.clearTimeout(turnSoundTimer)
        turnSoundTimer = window.setTimeout(() => {
          if (effectsAllowed() && props.session.is_my_turn && !isEnded.value) {
            playBombSound('turn')
          }
        }, 160)
      }
    } else if (prevTurn === undefined && !newExp && props.session.is_my_turn) {
      playBombSound('turn')
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  clearTimer()
  if (turnSoundTimer !== null) window.clearTimeout(turnSoundTimer)
})
</script>

<style scoped>
.nb-stage {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.nb-stage.is-exploded {
  animation: bomb-shake 0.52s cubic-bezier(0.36, 0.07, 0.19, 0.97) both;
}

@keyframes bomb-shake {
  0%, 100% { transform: translate(0, 0); }
  15% { transform: translate(-8px, -3px) rotate(-0.8deg); }
  30% { transform: translate(8px, 3px) rotate(0.8deg); }
  45% { transform: translate(-6px, 2px) rotate(-0.5deg); }
  60% { transform: translate(6px, -2px) rotate(0.5deg); }
  75% { transform: translate(-3px, 1px); }
}

.nb-topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.nb-round-chips {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex: 1;
}

.nb-round-chip {
  padding: 3px 9px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  color: var(--accent-soft, #93c5fd);
  background: rgba(59, 130, 246, 0.16);
  border: 1px solid rgba(59, 130, 246, 0.35);
  flex-shrink: 0;
}

.nb-step-chip {
  font-size: 11px;
  color: var(--fg-muted, #94a3b8);
  flex-shrink: 0;
}

.nb-mission {
  font-size: 12px;
  color: var(--fg, #f1f5f9);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nb-mute-btn {
  padding: 4px 10px;
  border-radius: 8px;
  border: 1px solid var(--border, rgba(148, 163, 184, 0.22));
  background: var(--card-bg, rgba(30, 41, 59, 0.72));
  color: var(--fg-muted, #94a3b8);
  font-size: 11px;
  cursor: pointer;
  flex-shrink: 0;
}

.nb-mute-btn:hover {
  color: var(--fg, #f8fafc);
}

.nb-range-card {
  padding: 12px 14px;
  border-radius: 12px;
  background: var(--card-bg, rgba(15, 23, 42, 0.65));
  border: 1px solid var(--border, rgba(148, 163, 184, 0.22));
  transition: border-color 0.25s ease, box-shadow 0.25s ease;
}

.danger-warning .nb-range-card {
  border-color: rgba(245, 158, 11, 0.45);
}

.danger-critical .nb-range-card,
.danger-final .nb-range-card {
  border-color: rgba(239, 68, 68, 0.65);
  box-shadow: 0 0 18px rgba(239, 68, 68, 0.18);
}

.nb-range-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11px;
}

.nb-range-label {
  color: var(--fg-muted, #94a3b8);
}

.nb-danger-tag {
  padding: 2px 8px;
  border-radius: 999px;
  font-weight: 700;
}

.tag-normal {
  color: #38bdf8;
  background: rgba(56, 189, 248, 0.14);
}

.tag-warning {
  color: #fbbf24;
  background: rgba(245, 158, 11, 0.16);
}

.tag-critical,
.tag-final {
  color: #f87171;
  background: rgba(239, 68, 68, 0.2);
}

.nb-range-numbers {
  margin: 6px 0 8px;
  text-align: center;
  font-size: 28px;
  font-weight: 800;
  letter-spacing: 1px;
  color: var(--fg, #f8fafc);
  font-variant-numeric: tabular-nums;
}

.nb-range-tilde {
  margin: 0 10px;
  color: var(--fg-muted, #64748b);
  font-weight: 600;
}

.nb-boom-num {
  color: #f87171;
}

.nb-axis-wrap {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.nb-axis-track {
  position: relative;
  height: 10px;
  border-radius: 999px;
  background: rgba(100, 116, 139, 0.22);
  overflow: hidden;
}

.nb-axis-safe {
  position: absolute;
  top: 0;
  bottom: 0;
  border-radius: 999px;
  background: linear-gradient(90deg, #38bdf8, #3b82f6);
  transition: left 0.35s ease, width 0.35s ease;
}

.danger-warning .nb-axis-safe {
  background: linear-gradient(90deg, #f59e0b, #fbbf24);
}

.danger-critical .nb-axis-safe,
.danger-final .nb-axis-safe {
  background: linear-gradient(90deg, #ef4444, #f97316);
  animation: pulse-bar 1.1s ease-in-out infinite;
}

@keyframes pulse-bar {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.65; }
}

.nb-axis-scale {
  display: flex;
  justify-content: space-between;
  font-size: 11px;
  color: var(--fg-muted, #94a3b8);
}

.nb-final-trap {
  margin-top: 8px;
  padding: 6px 10px;
  border-radius: 8px;
  text-align: center;
  font-size: 12px;
  font-weight: 700;
  color: #fecaca;
  background: rgba(220, 38, 38, 0.24);
  border: 1px solid rgba(248, 113, 113, 0.5);
}

.nb-boom-card {
  position: relative;
  overflow: hidden;
  padding: 20px 14px;
  border-radius: 14px;
  text-align: center;
  background: radial-gradient(circle at center, rgba(239, 68, 68, 0.26), rgba(30, 41, 59, 0.85));
  border: 1px solid rgba(248, 113, 113, 0.6);
}

.nb-boom-ring {
  position: absolute;
  left: 50%;
  top: 50%;
  width: 90px;
  height: 90px;
  margin-left: -45px;
  margin-top: -45px;
  border-radius: 50%;
  border: 3px solid rgba(248, 113, 113, 0.7);
  animation: boom-ring 1s ease-out forwards;
  pointer-events: none;
}

@keyframes boom-ring {
  0% { transform: scale(0.3); opacity: 1; }
  100% { transform: scale(3.2); opacity: 0; }
}

.nb-boom-emoji {
  font-size: 40px;
  line-height: 1.1;
}

.nb-boom-title {
  margin-top: 8px;
  font-size: 18px;
  font-weight: 800;
  color: #fecaca;
}

.nb-boom-sub {
  margin-top: 6px;
  font-size: 13px;
  color: var(--fg, #e2e8f0);
}

.nb-closed-card {
  padding: 20px 14px;
  border-radius: 12px;
  text-align: center;
  background: var(--card-bg, rgba(30, 41, 59, 0.72));
  border: 1px solid var(--border, rgba(148, 163, 184, 0.22));
}

.nb-closed-title {
  font-size: 16px;
  font-weight: 700;
  color: var(--fg, #f8fafc);
}

.nb-closed-sub {
  margin-top: 6px;
  font-size: 13px;
  color: var(--fg-muted, #94a3b8);
}

.nb-turn-card {
  padding: 10px 12px;
  border-radius: 12px;
  background: var(--card-bg, rgba(30, 41, 59, 0.72));
  border: 1px solid var(--border, rgba(148, 163, 184, 0.22));
}

.nb-turn-card.mine {
  border-color: rgba(52, 211, 153, 0.65);
  background: rgba(16, 185, 129, 0.12);
  box-shadow: 0 0 16px rgba(16, 185, 129, 0.15);
}

.nb-turn-user {
  display: flex;
  align-items: center;
  gap: 10px;
}

.nb-avatar,
.nb-avatar-fallback {
  width: 38px;
  height: 38px;
  border-radius: 50%;
  flex-shrink: 0;
  object-fit: cover;
}

.nb-avatar-fallback {
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  font-weight: 700;
  font-size: 15px;
}

.nb-turn-meta {
  flex: 1;
  min-width: 0;
}

.nb-turn-who {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.nb-my-badge {
  padding: 2px 7px;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 700;
  color: #064e3b;
  background: #34d399;
}

.nb-watch-badge {
  padding: 2px 7px;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 600;
  color: var(--fg-muted, #cbd5e1);
  background: rgba(148, 163, 184, 0.18);
}

.nb-player-name {
  font-size: 14px;
  color: var(--fg, #f8fafc);
}

.nb-offline-tag {
  font-size: 11px;
  color: #fbbf24;
}

.nb-turn-hint {
  margin-top: 2px;
  font-size: 11px;
  color: var(--fg-muted, #94a3b8);
}

.nb-timer-num {
  font-size: 18px;
  font-weight: 800;
  color: var(--fg, #e2e8f0);
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}

.nb-timer-num.urgent {
  color: #f87171;
}

.nb-timer-bar-track {
  margin-top: 8px;
  height: 4px;
  border-radius: 999px;
  background: rgba(148, 163, 184, 0.2);
  overflow: hidden;
}

.nb-timer-bar-fill {
  height: 100%;
  background: #38bdf8;
  transition: width 0.12s linear;
}

.nb-turn-card.mine .nb-timer-bar-fill {
  background: #34d399;
}

.nb-timer-bar-fill.urgent {
  background: #ef4444 !important;
}

.nb-last-move {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  border-radius: 8px;
  background: rgba(15, 23, 42, 0.45);
  border: 1px solid rgba(148, 163, 184, 0.16);
  font-size: 12px;
  color: var(--fg-muted, #cbd5e1);
}

.nb-last-tag {
  padding: 1px 6px;
  border-radius: 4px;
  background: rgba(56, 189, 248, 0.14);
  color: #38bdf8;
  font-size: 11px;
  flex-shrink: 0;
}

.nb-last-num {
  color: var(--fg, #f8fafc);
}

.nb-choices-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}

.nb-choice-btn {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 58px;
  padding: 8px 6px;
  border-radius: 12px;
  border: 1px solid rgba(148, 163, 184, 0.22);
  background: rgba(30, 41, 59, 0.72);
  color: var(--fg, #f8fafc);
  cursor: pointer;
  transition: transform 0.12s ease, border-color 0.15s ease, background-color 0.15s ease;
}

.nb-choice-btn.clickable {
  border-color: rgba(59, 130, 246, 0.55);
  background: rgba(37, 99, 235, 0.22);
}

.nb-choice-btn.clickable:hover:not(:disabled) {
  transform: translateY(-2px);
  border-color: #60a5fa;
  background: rgba(37, 99, 235, 0.36);
}

.nb-choice-btn.clickable.trapped {
  border-color: rgba(239, 68, 68, 0.7);
  background: rgba(220, 38, 38, 0.26);
}

.nb-choice-btn.watching,
.nb-choice-btn:disabled {
  opacity: 0.65;
  cursor: default;
}

.nb-choice-val {
  font-size: 22px;
  font-weight: 800;
  font-variant-numeric: tabular-nums;
  line-height: 1.1;
}

.nb-choice-sub {
  margin-top: 2px;
  font-size: 10px;
  color: #93c5fd;
}

.nb-choice-btn.trapped .nb-choice-sub {
  color: #fecaca;
}

.nb-moves-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.nb-move-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border-radius: 999px;
  font-size: 11px;
  background: rgba(15, 23, 42, 0.5);
  border: 1px solid rgba(148, 163, 184, 0.18);
  color: var(--fg-muted, #94a3b8);
}

.nb-move-pill.boom {
  border-color: rgba(239, 68, 68, 0.55);
  color: #fecaca;
}

.nb-auto-mini {
  padding: 0 4px;
  border-radius: 3px;
  background: rgba(245, 158, 11, 0.18);
  color: #fbbf24;
  font-size: 10px;
}
</style>

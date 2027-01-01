<template>
  <section class="pick-stage" data-testid="random-pick-stage">
    <p v-if="session.title" class="pick-subtitle" data-testid="pick-title">{{ session.title }}</p>

    <div class="wheel-shell" :class="{ spinning: !finished, revealed: finished, celebratory: finished && session.i_am_picked }">
      <div class="wheel-glow" aria-hidden="true" />
      <div class="avatar-ring" :class="{ pulse: !finished, gold: finished && session.i_am_picked }">
        <img
          v-if="activeAvatarUrl && !brokenAvatars.has(activeAvatarUrl)"
          :src="activeAvatarUrl"
          :alt="displayedPerson.name"
          class="avatar-img"
          data-testid="pick-avatar-img"
          @error="markBroken(activeAvatarUrl)"
        />
        <div
          v-else
          class="avatar-fallback"
          :style="{ background: fallbackColor(displayedPerson.name) }"
          data-testid="pick-avatar-fallback"
        >
          {{ initialChar(displayedPerson.name) }}
        </div>
      </div>

      <div class="slot-viewport">
        <div class="slot-name" :class="{ spinning: !finished, winner: finished }" data-testid="pick-display-name">
          {{ finished ? pickedNamesText : displayedPerson.name }}
        </div>
      </div>

      <div v-if="pickedList.length > 1 && revealedList.length > 0 && !finished" class="partial-picked" data-testid="pick-partial-list">
        <span v-for="(p, idx) in revealedList" :key="`${p.id}-${idx}`" class="picked-chip">
          <img
            v-if="avatarUrl(p) && !brokenAvatars.has(avatarUrl(p))"
            :src="avatarUrl(p)"
            :alt="p.name"
            class="chip-avatar"
            @error="markBroken(avatarUrl(p))"
          />
          <span v-else class="chip-avatar-dot" :style="{ background: fallbackColor(p.name) }">
            {{ initialChar(p.name) }}
          </span>
          {{ p.name }}
        </span>
      </div>

      <div v-if="finished && pickedList.length > 1" class="winner-grid" data-testid="pick-winner-grid">
        <div v-for="(p, idx) in pickedList" :key="`${p.id}-${idx}`" class="winner-card">
          <img
            v-if="avatarUrl(p) && !brokenAvatars.has(avatarUrl(p))"
            :src="avatarUrl(p)"
            :alt="p.name"
            class="winner-avatar"
            @error="markBroken(avatarUrl(p))"
          />
          <span v-else class="winner-avatar-fallback" :style="{ background: fallbackColor(p.name) }">
            {{ initialChar(p.name) }}
          </span>
          <span class="winner-card-name">{{ p.name }}</span>
        </div>
      </div>
    </div>

    <div v-if="finished && session.i_am_picked" class="celebrate-banner" data-testid="pick-i-am-picked">
      <span class="celebrate-star" aria-hidden="true">★</span>
      <span>恭喜！你被选中了！</span>
      <span class="celebrate-star" aria-hidden="true">★</span>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { hostBridge } from '../bridge'
import type { InteractionSessionPayload, PickPerson, PopupRevealPickEvent } from './types'

const props = defineProps<{
  session: InteractionSessionPayload
}>()

const emit = defineEmits<{
  (e: 'status', text: string, tone: 'info' | 'ok' | 'warn'): void
  (e: 'finished', timedOut: boolean): void
  (e: 'auto-close'): void
}>()

const DURATIONS = [4200, 2600, 2200, 2000, 2000]
const INTER_PICK_DELAY_MS = 1250
const AUTO_CLOSE_AFTER_FINISH_MS = 10000
const AVATAR_PALETTE = [
  '#f43f5e', '#8b5cf6', '#0ea5e9', '#10b981',
  '#f59e0b', '#ec4899', '#6366f1', '#14b8a6',
]

const brokenAvatars = reactive(new Set<string>())
const displayedPerson = ref<PickPerson>({ id: '', name: '--', avatar_resource_id: '' })
const revealedCount = ref(0)
const finished = ref(false)

let rafId = 0
let timers: number[] = []
let phase = 0
let runToken = 0

const candidates = computed<PickPerson[]>(() => {
  const list = props.session.candidates
  return list && list.length > 0 ? list : [{ id: '', name: '--', avatar_resource_id: '' }]
})

const pickedList = computed<PickPerson[]>(() => {
  const list = props.session.picked
  return list && list.length > 0 ? list : [candidates.value[0]]
})

const revealedList = computed(() => pickedList.value.slice(0, revealedCount.value))
const pickedNamesText = computed(() => pickedList.value.map((p) => p.name).join('、'))

function avatarUrl(person: PickPerson): string {
  const rid = person.avatar_resource_id || ''
  return rid ? hostBridge.resourceUrl(rid) : ''
}

const activeAvatarUrl = computed(() => avatarUrl(displayedPerson.value))

function markBroken(url: string) {
  if (url) brokenAvatars.add(url)
}

function initialChar(name: string): string {
  const trimmed = (name || '?').trim()
  return trimmed ? trimmed.slice(0, 1) : '?'
}

function fallbackColor(name: string): string {
  let h = 0
  for (let i = 0; i < (name || '').length; i += 1) {
    h = (Math.imul(h, 31) + name.charCodeAt(i)) >>> 0
  }
  return AVATAR_PALETTE[h % AVATAR_PALETTE.length]
}

function clearTimers() {
  if (rafId) {
    window.cancelAnimationFrame(rafId)
    rafId = 0
  }
  for (const id of timers) {
    window.clearTimeout(id)
  }
  timers = []
}

function scheduleTimeout(delayMs: number, fn: () => void) {
  const token = runToken
  const id = window.setTimeout(() => {
    if (token === runToken) fn()
  }, Math.max(0, Math.round(delayMs)))
  timers.push(id)
}

function finishPick(timedOut = false) {
  if (finished.value) return
  clearTimers()
  finished.value = true
  displayedPerson.value = pickedList.value[0] ?? candidates.value[0]
  emit('status', '选人完成（可关闭）', 'ok')
  emit('finished', timedOut)
  scheduleTimeout(AUTO_CLOSE_AFTER_FINISH_MS, () => {
    emit('auto-close')
  })
}

function revealNow(rawCount = 0) {
  const total = pickedList.value.length
  const target = Math.min(total, Math.max(0, rawCount > 0 ? rawCount : total))
  if (finished.value || target <= revealedCount.value) return
  phase += 1
  if (rafId) {
    window.cancelAnimationFrame(rafId)
    rafId = 0
  }
  revealedCount.value = target
  displayedPerson.value = pickedList.value[target - 1] ?? pickedList.value[0]
  if (target >= total) {
    finishPick(false)
  } else {
    const token = phase
    scheduleTimeout(INTER_PICK_DELAY_MS, () => {
      if (phase === token && !finished.value) {
        startRoll(target)
      }
    })
  }
}

function startRoll(index: number) {
  phase += 1
  const myPhase = phase
  const myRun = runToken
  const list = candidates.value
  const duration = DURATIONS[Math.min(index, DURATIONS.length - 1)]
  const synced = Boolean(props.session.sync_reveal)
  const startedAt = performance.now()
  let lastSwapAt = 0
  let cursor = 0

  displayedPerson.value = list[0]

  const frame = (now: number) => {
    if (myRun !== runToken || myPhase !== phase || finished.value) return
    const elapsed = now - startedAt
    if (!synced && elapsed >= duration) {
      revealNow(index + 1)
      return
    }
    const stepMs = Math.min(160, 48 + elapsed / 40)
    if (now - lastSwapAt >= stepMs) {
      displayedPerson.value = list[cursor % list.length]
      cursor += 1
      lastSwapAt = now
    }
    rafId = window.requestAnimationFrame(frame)
  }
  rafId = window.requestAnimationFrame(frame)
}

function startSession() {
  clearTimers()
  runToken += 1
  phase += 1
  brokenAvatars.clear()
  finished.value = false
  revealedCount.value = 0
  displayedPerson.value = candidates.value[0]
  emit('status', '正在抽选...', 'warn')

  if (props.session.skip_animation) {
    revealNow(pickedList.value.length)
    return
  }

  const initialReveal = Number(props.session.initial_revealed_count || 0)
  if (initialReveal > 0) {
    revealNow(initialReveal)
    if (finished.value) return
  } else {
    startRoll(0)
  }

  if (props.session.sync_reveal) {
    const pickLen = pickedList.value.length
    const totalMs =
      DURATIONS.slice(0, pickLen).reduce((a, b) => a + b, 0) +
      INTER_PICK_DELAY_MS * Math.max(0, pickLen - 1)
    scheduleTimeout(totalMs + 10000, () => {
      if (!finished.value) {
        emit('finished', true)
        emit('auto-close')
      }
    })
  }
}

function applyRevealEvent(ev: PopupRevealPickEvent) {
  if (ev.session_id && ev.session_id !== props.session.session_id) return
  if (ev.draw_no && props.session.draw_no && ev.draw_no !== props.session.draw_no) return
  if (props.session.draw_id && ev.draw_id !== props.session.draw_id) return
  revealNow(Number(ev.revealed_count || 0))
}

defineExpose({ applyRevealEvent, revealNow })

watch(
  () => `${props.session.generation}:${props.session.session_id}:${props.session.draw_no ?? 0}:${props.session.draw_id ?? ''}`,
  () => startSession(),
  { immediate: true }
)

onBeforeUnmount(() => {
  clearTimers()
})
</script>

<style scoped>
.pick-stage {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 14px;
  padding: 6px 4px 10px;
}

.pick-subtitle {
  margin: 0;
  font-size: 13px;
  color: var(--fg-dim);
  text-align: center;
}

.wheel-shell {
  position: relative;
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 14px;
  padding: 24px 18px 20px;
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  border: 1px solid var(--border);
  overflow: hidden;
  transition: border-color 0.2s var(--ease-out), background-color 0.2s var(--ease-out);
}

.wheel-shell.celebratory {
  border-color: var(--gold);
  background: var(--gold-soft);
}

.wheel-glow {
  display: none;
}

.avatar-ring {
  position: relative;
  z-index: 1;
  width: 104px;
  height: 104px;
  padding: 3px;
  border-radius: 50%;
  background: var(--accent);
  will-change: transform;
}

.avatar-ring.pulse {
  animation: ring-pulse 0.65s ease-in-out infinite alternate;
}

.avatar-ring.gold {
  background: var(--gold);
  animation: winner-pop 0.4s var(--ease-out);
}

@keyframes ring-pulse {
  from {
    transform: scale(0.97);
  }
  to {
    transform: scale(1.03);
  }
}

@keyframes winner-pop {
  0% {
    transform: scale(0.9);
  }
  65% {
    transform: scale(1.05);
  }
  100% {
    transform: scale(1);
  }
}

.avatar-img,
.avatar-fallback {
  width: 100%;
  height: 100%;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  object-fit: cover;
  font-size: 38px;
  font-weight: 700;
  color: var(--on-accent);
  background: var(--bg-elevated);
}

.slot-viewport {
  position: relative;
  z-index: 1;
  min-height: 54px;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
}

.slot-name {
  font-size: 32px;
  font-weight: 800;
  letter-spacing: 0.02em;
  text-align: center;
  color: var(--accent-ink);
  word-break: break-word;
  transition: transform 0.2s var(--ease-out), color 0.2s ease;
}

.slot-name.winner {
  color: var(--fg);
  animation: winner-pop 0.35s var(--ease-out);
}

.partial-picked,
.winner-grid {
  position: relative;
  z-index: 1;
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  max-width: 100%;
}

.picked-chip,
.winner-card {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 11px 5px 6px;
  border-radius: 999px;
  background: var(--bg-surface);
  border: 1px solid var(--border);
  font-size: 13px;
  font-weight: 600;
  color: var(--fg);
}

.chip-avatar,
.chip-avatar-dot,
.winner-avatar,
.winner-avatar-fallback {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  object-fit: cover;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 12px;
  font-weight: 700;
  color: var(--on-accent);
}

.celebrate-banner {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 10px 14px;
  border-radius: var(--radius-md);
  background: var(--gold-soft);
  border: 1px solid var(--gold-border);
  color: var(--gold-ink);
  font-size: 16px;
  font-weight: 700;
}

.celebrate-star {
  font-size: 16px;
}
</style>

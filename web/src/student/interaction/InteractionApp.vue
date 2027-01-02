<template>
  <div
    class="interaction-app"
    :class="{ shaking: closeShake, 'force-fullscreen': forceFullscreen }"
    data-testid="interaction-app"
  >
    <div v-if="session" class="interaction-shell">
      <!-- Header -->
      <header class="popup-header">
        <div class="header-left">
          <span class="header-badge" :class="badgeTone" data-testid="header-badge">{{ headerTitle }}</span>
          <span
            v-if="(session.session_type === 'checkin' || session.session_type === 'checkout') && session.class_name"
            class="class-pill"
            data-testid="checkin-class-name"
          >
            {{ session.class_name }}
          </span>
          <span v-if="forceFullscreen" class="force-pill" data-testid="force-badge">强制模式</span>
        </div>

        <div
          v-if="showCountdown && countdownText"
          class="countdown-pill"
          :class="{ urgent: remainingSec !== null && remainingSec <= 10 && !isEnded }"
          data-testid="countdown-pill"
        >
          <span class="countdown-dot" />
          <span>{{ countdownText }}</span>
        </div>
      </header>

      <!-- Scrollable Body -->
      <main class="popup-body" :class="{ 'is-number-bomb': session.session_type === 'number_bomb' }">
        <!-- 1. Rollcall -->
        <section v-if="session.session_type === 'rollcall'" class="center-card" data-testid="rollcall-view">
          <div class="hero-icon rollcall-icon" aria-hidden="true">✋</div>
          <h2 class="prompt-title" data-testid="rollcall-title">
            {{ session.title || '老师正在点名，请点击下方按钮签到' }}
          </h2>
          <button
            type="button"
            class="action-btn btn-ok"
            data-testid="rollcall-submit-btn"
            :disabled="controlsDisabled"
            @click="submitSimple('rollcall_checkin', -1)"
          >
            {{ submitting ? '签到中…' : responded ? '已完成签到' : '我到了 / 签到' }}
          </button>
        </section>

        <!-- 2. Quick Answer -->
        <section v-else-if="session.session_type === 'quick_answer'" class="center-card" data-testid="quick-answer-view">
          <h2 class="prompt-title" data-testid="quick-answer-question">
            {{ session.question || '准备好了吗？点击下方按钮抢答' }}
          </h2>
          <button
            type="button"
            class="action-btn btn-buzz"
            :class="{
              'is-winner': responded && buzzWinner,
              'is-done': responded && !buzzWinner,
            }"
            data-testid="quick-answer-btn"
            :disabled="controlsDisabled"
            @click="submitSimple('quick_answer_buzz', -1)"
          >
            {{ quickAnswerBtnLabel }}
          </button>
        </section>

        <!-- 3. Poll -->
        <section v-else-if="session.session_type === 'poll'" class="stack-view" data-testid="poll-view">
          <h2 class="question-heading" data-testid="poll-question">
            {{ session.question || '请选择一个选项完成投票' }}
          </h2>
          <div v-if="(session.options ?? []).length === 0" class="empty-tip">投票选项为空</div>
          <div v-else class="poll-options">
            <button
              v-for="(opt, idx) in session.options"
              :key="idx"
              type="button"
              class="poll-opt-btn"
              :class="{ chosen: votedIndex === idx }"
              :data-testid="`poll-option-${idx}`"
              :disabled="controlsDisabled"
              @click="submitPoll(idx)"
            >
              <span class="opt-index">{{ idx + 1 }}</span>
              <span class="opt-label">{{ opt || `选项 ${idx + 1}` }}</span>
              <span v-if="votedIndex === idx" class="chosen-mark">✓</span>
            </button>
          </div>
        </section>

        <!-- 4. Poll Results -->
        <section v-else-if="session.session_type === 'poll_results'" class="stack-view" data-testid="poll-results-view">
          <h2 class="question-heading" data-testid="poll-results-question">
            {{ session.question || '投票结果' }}
          </h2>
          <div class="meta-strip" data-testid="poll-results-meta">
            <span>已投票 {{ session.response_count ?? 0 }} / {{ session.target_count || '-' }}</span>
            <span v-if="session.status" class="status-chip">{{ session.status === 'closed' ? '已结束' : session.status }}</span>
          </div>
          <div class="result-bars">
            <div
              v-for="(row, idx) in pollResultRows"
              :key="idx"
              class="result-bar-card"
              :data-testid="`poll-result-row-${idx}`"
            >
              <div class="result-bar-top">
                <span class="result-opt-text">{{ row.label }}</span>
                <span class="result-opt-stat">{{ row.count }} 票 · {{ row.percent }}%</span>
              </div>
              <div class="bar-track">
                <div class="bar-fill" :style="{ width: `${row.percent}%` }" />
              </div>
            </div>
          </div>
        </section>

        <!-- 5. Random Pick -->
        <RandomPickStage
          v-else-if="session.session_type === 'random_pick'"
          ref="randomPickRef"
          :session="session"
          @status="setStatus"
          @finished="onPickFinished"
          @auto-close="onDismiss"
        />

        <!-- 6 & 7. Quick Quiz / Quick Quiz Results -->
        <QuizStage
          v-else-if="session.session_type === 'quick_quiz' || session.session_type === 'quick_quiz_results'"
          :session="session"
          :disabled="controlsDisabled"
          :submitting="submitting"
          @submit="submitQuiz"
        />

        <!-- 7.5 Number Bomb -->
        <NumberBombStage
          v-else-if="session.session_type === 'number_bomb'"
          :session="session"
          :submitting="submitting"
          @pick="submitNumberBomb"
        />

        <!-- 8. Check-in -->
        <section v-else-if="session.session_type === 'checkin'" class="checkin-view" data-testid="checkin-view">
          <h2 class="question-heading" data-testid="checkin-title">
            {{ session.title || checkinDefaultPrompt }}
          </h2>
          <div v-if="lateWarningText" class="late-banner" data-testid="checkin-late-banner">
            {{ lateWarningText }}
          </div>
          <form class="checkin-form" @submit.prevent="submitCheckin">
            <label class="field-row">
              <span class="field-label">学号</span>
              <input
                ref="studentIdInputRef"
                v-model="checkinStudentId"
                type="text"
                class="field-input"
                data-testid="checkin-student-id"
                placeholder="请输入学号"
                autocomplete="username"
                :disabled="controlsDisabled"
                @keydown.enter="onCheckinEnter"
              />
            </label>

            <label v-if="effectiveCheckinMode === 'password'" class="field-row">
              <span class="field-label">密码</span>
              <input
                v-model="checkinPassword"
                type="password"
                class="field-input"
                data-testid="checkin-password"
                placeholder="请输入密码"
                autocomplete="current-password"
                :disabled="controlsDisabled"
                @keydown.enter="onCheckinEnter"
              />
            </label>

            <label v-else-if="effectiveCheckinMode === 'passcode'" class="field-row">
              <span class="field-label">签到口令 / 暗号</span>
              <input
                v-model="checkinPasscode"
                type="text"
                class="field-input"
                data-testid="checkin-passcode"
                placeholder="请输入老师公布的签到口令"
                autocomplete="off"
                :disabled="controlsDisabled"
                @keydown.enter="onCheckinEnter"
              />
            </label>

            <div v-else-if="effectiveCheckinMode === 'gesture'" class="field-row gesture-field">
              <span class="field-label">绘制九宫格签到图案</span>
              <GesturePatternPad
                v-model="checkinGesture"
                :disabled="controlsDisabled"
                :size="208"
              />
            </div>

            <button
              type="button"
              class="action-btn btn-ok"
              data-testid="checkin-submit-btn"
              :disabled="controlsDisabled"
              @click="submitCheckin"
            >
              {{ submitting ? '签到中…' : responded ? '已完成签到' : '签到' }}
            </button>
          </form>
        </section>

        <!-- 9. Check-out -->
        <section v-else-if="session.session_type === 'checkout'" class="checkin-view" data-testid="checkout-view">
          <div v-if="session.student_name || session.student_id" class="student-identity-chip" data-testid="checkout-student-chip">
            当前学生：<strong>{{ session.student_name || session.student_id }}</strong>
            <span v-if="session.student_name && session.student_id" class="muted-id">({{ session.student_id }})</span>
          </div>
          <h2 class="question-heading" data-testid="checkout-title">
            {{ session.title ? `${session.title} · 课堂签退` : checkoutDefaultPrompt }}
          </h2>
          <form class="checkin-form" @submit.prevent="submitCheckout">
            <label v-if="effectiveCheckoutMode === 'password'" class="field-row">
              <span class="field-label">个人密码</span>
              <input
                ref="checkoutInputRef"
                v-model="checkoutCredential"
                type="password"
                class="field-input"
                data-testid="checkout-password"
                placeholder="请输入密码完成签退"
                autocomplete="current-password"
                :disabled="controlsDisabled"
                @keydown.enter="onCheckoutEnter"
              />
            </label>

            <label v-else-if="effectiveCheckoutMode === 'passcode'" class="field-row">
              <span class="field-label">签退口令 / 暗号</span>
              <input
                ref="checkoutInputRef"
                v-model="checkoutCredential"
                type="text"
                class="field-input"
                data-testid="checkout-passcode"
                placeholder="请输入老师公布的签退口令"
                autocomplete="off"
                :disabled="controlsDisabled"
                @keydown.enter="onCheckoutEnter"
              />
            </label>

            <div v-else-if="effectiveCheckoutMode === 'gesture'" class="field-row gesture-field">
              <span class="field-label">绘制九宫格签退图案</span>
              <GesturePatternPad
                v-model="checkoutGesture"
                :disabled="controlsDisabled"
                :size="208"
              />
            </div>

            <button
              type="button"
              class="action-btn btn-buzz"
              data-testid="checkout-submit-btn"
              :disabled="controlsDisabled"
              @click="submitCheckout"
            >
              {{ submitting ? '签退中…' : responded ? '已完成签退' : '确认签退' }}
            </button>
          </form>
        </section>
      </main>

      <!-- Footer -->
      <footer class="popup-footer">
        <div class="status-area">
          <span class="status-text" :class="`tone-${statusTone}`" data-testid="status-text">{{ statusText }}</span>
          <span v-if="autoCloseLeftSec > 0" class="auto-close-chip" data-testid="auto-close-chip">
            {{ autoCloseLeftSec }}s 后关闭
          </span>
        </div>

        <button
          type="button"
          class="close-btn"
          data-testid="close-btn"
          :disabled="!allowClose"
          @click="onDismiss"
        >
          关闭
        </button>
      </footer>
    </div>

    <!-- 本地应急解除弹窗（隐藏快捷键 Ctrl+Shift+Alt+U 触发） -->
    <div v-if="emergencyDialogVisible" class="emergency-overlay" data-testid="emergency-unlock-overlay">
      <div class="emergency-card">
        <h3 class="emergency-title">应急解除强制模式</h3>
        <p class="emergency-desc">请输入本地解锁口令以退出全屏并允许关闭窗口。</p>
        <input
          ref="emergencyInputRef"
          v-model="emergencyCode"
          type="password"
          class="field-input"
          data-testid="emergency-code-input"
          placeholder="请输入应急解锁口令"
          @keydown.enter.prevent="submitEmergencyUnlock"
        />
        <p v-if="emergencyError" class="emergency-error">{{ emergencyError }}</p>
        <div class="emergency-actions">
          <button type="button" class="close-btn" @click="closeEmergencyDialog">取消</button>
          <button
            type="button"
            class="action-btn btn-buzz emergency-confirm-btn"
            :disabled="emergencySubmitting"
            @click="submitEmergencyUnlock"
          >
            {{ emergencySubmitting ? '校验中…' : '确认解除' }}
          </button>
        </div>
      </div>
    </div>

    <LoadingState
      v-if="!session"
      message="正在加载课堂互动…"
      subtext="请稍候，正在同步当前课堂活动"
      test-id="interaction-standby"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { hostBridge } from '../bridge'
import GesturePatternPad from '../components/GesturePatternPad.vue'
import LoadingState from '../components/LoadingState.vue'
import QuizStage from './QuizStage.vue'
import RandomPickStage from './RandomPickStage.vue'
import NumberBombStage from './NumberBombStage.vue'
import type {
  CheckinMode,
  CheckoutMode,
  InteractionSessionPayload,
  PopupCloseEvent,
  PopupForceCancelEvent,
  PopupNumberBombUpdateEvent,
  PopupRevealPickEvent,
  PopupUpdateMetaEvent,
  SubmitReply,
} from './types'

const session = ref<InteractionSessionPayload | null>(null)
const submitting = ref(false)
const responded = ref(false)
const isEnded = ref(false)
const allowClose = ref(false)
const statusText = ref('')
const statusTone = ref<'info' | 'ok' | 'warn' | 'err'>('info')
const closeShake = ref(false)

// Subtype-specific interactive state
const votedIndex = ref(-1)
const buzzWinner = ref(false)
const buzzRank = ref<number | null>(null)
const checkinStudentId = ref('')
const checkinPassword = ref('')
const checkinPasscode = ref('')
const checkinGesture = ref('')
const checkoutCredential = ref('')
const checkoutGesture = ref('')
const forceFullscreen = ref(false)
const emergencyDialogVisible = ref(false)
const emergencyCode = ref('')
const emergencyError = ref('')
const emergencySubmitting = ref(false)

// Refs
const randomPickRef = ref<InstanceType<typeof RandomPickStage> | null>(null)
const studentIdInputRef = ref<HTMLInputElement | null>(null)
const checkoutInputRef = ref<HTMLInputElement | null>(null)
const emergencyInputRef = ref<HTMLInputElement | null>(null)

// Timers
const remainingMs = ref<number | null>(null)
const autoCloseLeftSec = ref(0)
let deadlinePerfMs: number | null = null
let countdownTimer: number | null = null
let autoCloseTimer: number | null = null
let shakeTimer: number | null = null
let unsubscribeHost: (() => void) | null = null

const HEADER_TITLES: Record<string, string> = {
  rollcall: '课堂点名',
  quick_answer: '课堂抢答',
  poll: '课堂投票',
  poll_results: '投票结果',
  random_pick: '随机选人',
  quick_quiz: '随堂小测',
  quick_quiz_results: '小测解析',
  number_bomb: '数字炸弹',
  checkin: '课堂签到',
  checkout: '课堂签退',
}

const headerTitle = computed(() => (session.value ? HEADER_TITLES[session.value.session_type] ?? '课堂互动' : '课堂互动'))

const effectiveCheckinMode = computed<CheckinMode>(() => {
  const s = session.value
  if (!s) return 'password'
  if (s.checkin_mode && ['none', 'password', 'passcode', 'gesture'].includes(s.checkin_mode)) {
    return s.checkin_mode
  }
  return s.require_password !== false ? 'password' : 'none'
})

const effectiveCheckoutMode = computed<CheckoutMode>(() => {
  const s = session.value
  if (!s) return 'button'
  if (s.checkout_mode && ['button', 'password', 'passcode', 'gesture'].includes(s.checkout_mode)) {
    return s.checkout_mode
  }
  return 'button'
})

const checkinDefaultPrompt = computed(() => {
  switch (effectiveCheckinMode.value) {
    case 'none': return '请输入学号完成签到'
    case 'passcode': return '请输入学号和教师口令完成签到'
    case 'gesture': return '请输入学号并绘制九宫格图案完成签到'
    default: return '请输入学号和密码完成签到'
  }
})

const checkoutDefaultPrompt = computed(() => {
  switch (effectiveCheckoutMode.value) {
    case 'password': return '请输入密码完成本节课签退'
    case 'passcode': return '请输入签退口令完成签退'
    case 'gesture': return '请绘制九宫格图案完成签退'
    default: return '请点击下方按钮完成本节课签退'
  }
})

const lateWarningText = computed(() => {
  const s = session.value
  if (!s || s.session_type !== 'checkin' || !s.late_after_min || s.late_after_min <= 0) return ''
  if (s.started_at) {
    const startMs = Date.parse(s.started_at)
    if (Number.isFinite(startMs) && Date.now() > startMs + s.late_after_min * 60_000) {
      return `已超过开课 ${s.late_after_min} 分钟，本次签到将标记为迟到`
    }
  }
  return `开课后 ${s.late_after_min} 分钟后签到将自动记为迟到`
})

const badgeTone = computed(() => {
  const t = session.value?.session_type
  if (t === 'rollcall' || t === 'checkin') return 'tone-ok'
  if (t === 'quick_answer' || t === 'random_pick') return 'tone-gold'
  if (t === 'number_bomb') return 'tone-danger'
  return 'tone-accent'
})

const controlsDisabled = computed(() => submitting.value || responded.value || isEnded.value)

const quickAnswerBtnLabel = computed(() => {
  if (submitting.value) return '抢答中…'
  if (responded.value) {
    if (buzzWinner.value) {
      return buzzRank.value ? `抢答成功 · 第 ${buzzRank.value} 名` : '抢答成功'
    }
    return buzzRank.value ? `已参与抢答（第 ${buzzRank.value} 位）` : '已参与抢答'
  }
  if (isEnded.value) return '抢答已结束'
  return '抢答'
})

const showCountdown = computed(() => {
  const t = session.value?.session_type
  return t === 'rollcall' || t === 'quick_answer' || t === 'poll' || t === 'quick_quiz' || t === 'checkin' || t === 'checkout'
})

const remainingSec = computed<number | null>(() => {
  if (remainingMs.value === null) return null
  return Math.max(0, Math.ceil(remainingMs.value / 1000))
})

const countdownText = computed(() => {
  if (remainingSec.value === null) return ''
  if (remainingSec.value <= 0) return '已截止'
  const total = remainingSec.value
  const mins = Math.floor(total / 60)
  const secs = total % 60
  return mins > 0 ? `剩余 ${mins}:${String(secs).padStart(2, '0')}` : `剩余 ${secs}s`
})

const pollResultRows = computed(() => {
  const s = session.value
  if (!s || s.session_type !== 'poll_results') return []
  const opts = s.options ?? []
  const counts = s.poll_counts ?? []
  const sumCounts = counts.reduce((acc, v) => acc + Math.max(0, Number(v || 0)), 0)
  const total = Math.max(1, Number(s.response_count || 0) || sumCounts)
  return opts.map((opt, idx) => {
    const count = Math.max(0, Number(counts[idx] || 0))
    const percent = Math.round((count / total) * 100)
    return { label: opt || `选项 ${idx + 1}`, count, percent }
  })
})

function setStatus(text: string, tone: 'info' | 'ok' | 'warn' | 'err' = 'info') {
  statusText.value = text
  statusTone.value = tone
}

function clearCountdownTimer() {
  if (countdownTimer !== null) {
    window.clearInterval(countdownTimer)
    countdownTimer = null
  }
}

function clearAutoCloseTimer() {
  if (autoCloseTimer !== null) {
    window.clearInterval(autoCloseTimer)
    autoCloseTimer = null
  }
  autoCloseLeftSec.value = 0
}

function scheduleAutoClose(seconds: number) {
  clearAutoCloseTimer()
  if (!seconds || seconds <= 0) return
  const endAt = performance.now() + seconds * 1000
  autoCloseLeftSec.value = Math.max(1, Math.ceil(seconds))
  autoCloseTimer = window.setInterval(() => {
    const left = Math.ceil((endAt - performance.now()) / 1000)
    if (left <= 0) {
      clearAutoCloseTimer()
      void onDismiss()
    } else {
      autoCloseLeftSec.value = left
    }
  }, 250)
}

function syncCountdownFrom(expiresAt?: string, remMs?: number | null) {
  clearCountdownTimer()
  let initialMs: number | null = null
  if (typeof remMs === 'number' && Number.isFinite(remMs)) {
    initialMs = remMs
  } else if (expiresAt) {
    const parsed = Date.parse(expiresAt)
    if (Number.isFinite(parsed)) {
      initialMs = parsed - Date.now()
    }
  }
  if (initialMs === null) {
    deadlinePerfMs = null
    remainingMs.value = null
    return
  }
  deadlinePerfMs = performance.now() + initialMs
  remainingMs.value = Math.max(0, initialMs)

  const tick = () => {
    if (deadlinePerfMs === null) return
    const left = deadlinePerfMs - performance.now()
    remainingMs.value = Math.max(0, left)
    if (left <= 0) {
      clearCountdownTimer()
      if (!submitting.value && !responded.value && !isEnded.value) {
        markExpired()
      }
    }
  }
  if (initialMs <= 0) {
    tick()
    return
  }
  countdownTimer = window.setInterval(tick, 250)
}

function markExpired() {
  isEnded.value = true
  allowClose.value = true
  setStatus('活动已结束，可关闭', 'warn')
  void hostBridge.setBlockClose(false)
}

function boundsForSession(s: InteractionSessionPayload): [number, number] {
  switch (s.session_type) {
    case 'rollcall':
      return [440, 340]
    case 'quick_answer':
      return [480, 380]
    case 'poll':
      return [520, Math.max(360, Math.min(640, 300 + (s.options?.length ?? 0) * 56))]
    case 'poll_results':
      return [560, Math.max(380, Math.min(680, 320 + (s.options?.length ?? 0) * 68))]
    case 'random_pick':
      return [580, 520]
    case 'quick_quiz':
      return [660, 620]
    case 'quick_quiz_results':
      return [660, 660]
    case 'number_bomb': {
      const cnt = Number(s.choices_count ?? s.current_choices?.length ?? 6)
      return [640, cnt > 8 ? 670 : 620]
    }
    case 'checkin': {
      const m = s.checkin_mode || (s.require_password !== false ? 'password' : 'none')
      if (m === 'gesture') return [460, 580]
      if (m === 'passcode') return [440, 440]
      return [440, m === 'none' ? 360 : 430]
    }
    case 'checkout': {
      const m = s.checkout_mode || 'button'
      if (m === 'gesture') return [460, 560]
      if (m === 'password' || m === 'passcode') return [440, 420]
      return [440, 340]
    }
    default:
      return [500, 420]
  }
}

function applyPopupShow(payload: InteractionSessionPayload) {
  clearAutoCloseTimer()
  clearCountdownTimer()

  session.value = { ...payload }
  submitting.value = false
  responded.value = Boolean(payload.responded)
  isEnded.value = Boolean(payload.ended)
  allowClose.value = Boolean(payload.allow_close || payload.ended || payload.responded)
  forceFullscreen.value = Boolean(payload.force_fullscreen) && !payload.ended && !payload.responded
  emergencyDialogVisible.value = false
  emergencyCode.value = ''
  emergencyError.value = ''
  votedIndex.value = -1
  buzzWinner.value = false
  buzzRank.value = null
  checkinStudentId.value = ''
  checkinPassword.value = ''
  checkinPasscode.value = ''
  checkinGesture.value = ''
  checkoutCredential.value = ''
  checkoutGesture.value = ''

  if (forceFullscreen.value) {
    void hostBridge.setTopmost(true)
    void hostBridge.setFullscreen(true)
  } else {
    const [w, h] = boundsForSession(payload)
    void hostBridge.setFullscreen(false)
    void hostBridge.setBounds(w, h, true)
  }
  void hostBridge.setBlockClose(!allowClose.value)

  if (payload.session_type === 'poll_results') {
    setStatus(
      `结果已公布：${payload.response_count ?? 0}/${payload.target_count || '-'} 已投票（可关闭）`,
      'ok'
    )
  } else if (payload.session_type === 'quick_quiz_results') {
    const ok = Boolean(payload.my_correct)
    setStatus(ok ? '恭喜答对！（可关闭）' : '本题解析已公布（可关闭）', ok ? 'ok' : 'warn')
  } else if (payload.session_type === 'random_pick') {
    setStatus('正在抽选...', 'warn')
  } else if (payload.session_type === 'number_bomb') {
    if (payload.ended || payload.exploded) {
      setStatus(
        payload.exploded
          ? `炸弹引爆 · 数字 ${payload.exploded_number ?? payload.bomb} · 中雷者：${payload.exploded_name || ''}`
          : '游戏已结束，可关闭',
        'warn',
      )
    } else if (payload.is_my_turn) {
      setStatus('轮到你拆弹！请点击安全数字', 'ok')
    } else {
      setStatus(`观战中：等待 ${payload.current_name || '同学'} 选数…`, 'info')
    }
  } else if (payload.ended) {
    setStatus('活动已结束，可关闭', 'warn')
  } else if (payload.session_type === 'quick_quiz') {
    const tip = payload.question_type === 'multiple' ? '请选择答案并点击“提交答案”（可多选）' : '请选择答案并点击“提交答案”'
    setStatus(tip, 'info')
  } else if (payload.session_type === 'checkout') {
    setStatus('请完成签退，否则下课后将标记早退', 'info')
  } else {
    setStatus(forceFullscreen.value ? '强制签到已开启，请先完成签到' : '请尽快完成响应（完成后可关闭）', 'info')
  }

  if (showCountdown.value) {
    syncCountdownFrom(payload.expires_at, payload.remaining_ms)
  }

  if (payload.session_type === 'checkin') {
    void nextTick(() => {
      studentIdInputRef.value?.focus()
    })
  } else if (payload.session_type === 'checkout') {
    void nextTick(() => {
      checkoutInputRef.value?.focus()
    })
  }
}

function applyForceCancel(ev: PopupForceCancelEvent) {
  const cur = session.value
  if (!cur) return
  if (ev.session_id && ev.session_id !== cur.session_id) return
  forceFullscreen.value = false
  emergencyDialogVisible.value = false
  if (ev.allow_close) {
    allowClose.value = true
    void hostBridge.setBlockClose(false)
  }
  const [w, h] = boundsForSession(cur)
  void hostBridge.setFullscreen(false)
  void hostBridge.setTopmost(false)
  void hostBridge.setBounds(w, h, true)
  if (ev.reason) {
    setStatus(ev.reason, 'warn')
  }
}

function applyPopupClose(ev: PopupCloseEvent) {
  const cur = session.value
  if (!cur) return
  if (ev.session_id && ev.session_id !== cur.session_id) return
  if (ev.session_type && ev.session_type !== cur.session_type) return
  clearCountdownTimer()
  clearAutoCloseTimer()
  isEnded.value = true
  submitting.value = false
  allowClose.value = true
  forceFullscreen.value = false
  emergencyDialogVisible.value = false
  setStatus(ev.reason || '老师已结束本次活动，可关闭', 'warn')
  void hostBridge.setFullscreen(false)
  void hostBridge.setBlockClose(false)
}

function applyMetaUpdate(ev: PopupUpdateMetaEvent) {
  const cur = session.value
  if (!cur) return
  if (ev.session_id && ev.session_id !== cur.session_id) return
  // Update header, class_name, mode, and countdown WITHOUT clearing student ID!
  session.value = {
    ...cur,
    title: ev.title ? ev.title : cur.title,
    class_name: ev.class_name ? ev.class_name : cur.class_name,
    expires_at: ev.expires_at !== undefined ? ev.expires_at : cur.expires_at,
    remaining_ms: ev.remaining_ms !== undefined ? ev.remaining_ms : cur.remaining_ms,
    checkin_mode: ev.checkin_mode !== undefined ? ev.checkin_mode : cur.checkin_mode,
    require_password: ev.require_password !== undefined ? ev.require_password : cur.require_password,
  }
  if (showCountdown.value) {
    syncCountdownFrom(ev.expires_at, ev.remaining_ms)
  }
}

function applyNumberBombUpdate(ev: PopupNumberBombUpdateEvent) {
  const cur = session.value
  if (!cur || cur.session_type !== 'number_bomb') return
  if (ev.session_id && ev.session_id !== cur.session_id) return
  session.value = { ...cur, ...ev }
  submitting.value = false

  const ended = Boolean(ev.exploded || ev.ended || ev.status === 'closed')
  if (ended) {
    isEnded.value = true
    allowClose.value = true
    void hostBridge.setBlockClose(false)
    setStatus(
      ev.exploded
        ? `炸弹引爆 · 数字 ${ev.exploded_number ?? ev.bomb} · 中雷者：${ev.exploded_name || ''}`
        : '游戏已结束，可关闭',
      'warn',
    )
  } else {
    isEnded.value = false
    allowClose.value = false
    if (ev.is_my_turn) {
      setStatus('轮到你拆弹！请点击安全数字', 'ok')
    } else {
      setStatus(`观战中：等待 ${ev.current_name || '同学'} 选数…`, 'info')
    }
  }
}

async function handleSubmitReply(stype: string, res: SubmitReply, optionIndex = -1) {
  submitting.value = false
  if (!res || !res.ok) {
    setStatus(res?.error || '提交失败', 'err')
    if (res?.allow_close) {
      allowClose.value = true
      void hostBridge.setBlockClose(false)
    }
    return
  }

  responded.value = true
  allowClose.value = true
  forceFullscreen.value = false
  emergencyDialogVisible.value = false
  void hostBridge.setFullscreen(false)
  void hostBridge.setBlockClose(false)

  if (stype === 'rollcall') {
    setStatus(res.message || '签到成功，可关闭', 'ok')
  } else if (stype === 'quick_answer') {
    buzzWinner.value = Boolean(res.is_winner)
    const parsedRank = Number(res.rank || 0)
    buzzRank.value = Number.isFinite(parsedRank) && parsedRank > 0 ? parsedRank : null
    if (res.is_winner) {
      setStatus('你是胜者，可关闭', 'ok')
    } else {
      setStatus('可关闭', 'info')
    }
  } else if (stype === 'poll') {
    const opts = session.value?.options ?? []
    const label = optionIndex >= 0 && optionIndex < opts.length ? opts[optionIndex] : `选项 ${optionIndex + 1}`
    setStatus(`已投票：${label}（可关闭）`, 'ok')
  } else if (stype === 'checkin') {
    const lateSuffix = res.is_late ? '（已迟到）' : ''
    const who = res.student_name
      ? `签到成功：${res.student_name}${lateSuffix}（可关闭）`
      : `${res.message || '签到成功'}（可关闭）`
    setStatus(who, res.is_late ? 'warn' : 'ok')
  } else if (stype === 'checkout') {
    setStatus(`${res.message || '签退成功'}（可关闭）`, 'ok')
  } else {
    setStatus(res.message || '已提交（可关闭）', 'ok')
  }

  const autoSec = Number(res.auto_close_sec ?? session.value?.auto_close_sec ?? 0)
  if (autoSec > 0) {
    scheduleAutoClose(autoSec)
  }
}

async function submitSimple(action: string, optionIndex: number) {
  const cur = session.value
  if (!cur || controlsDisabled.value) return
  submitting.value = true
  setStatus('提交中…', 'info')
  try {
    const res = await hostBridge.invoke<SubmitReply>('submit', {
      session_id: cur.session_id,
      session_type: cur.session_type,
      action,
      option_index: optionIndex,
    })
    await handleSubmitReply(cur.session_type, res, optionIndex)
  } catch {
    submitting.value = false
    setStatus('提交超时，请重试', 'err')
  }
}

async function submitPoll(idx: number) {
  if (controlsDisabled.value) return
  votedIndex.value = idx
  await submitSimple('poll_vote', idx)
  if (!responded.value) {
    votedIndex.value = -1
  }
}

async function submitQuiz(selected: number[]) {
  const cur = session.value
  if (!cur || controlsDisabled.value) return
  submitting.value = true
  setStatus('提交中…', 'info')
  try {
    const res = await hostBridge.invoke<SubmitReply>('submit', {
      session_id: cur.session_id,
      session_type: 'quick_quiz',
      action: 'quiz_submit',
      selected,
    })
    await handleSubmitReply('quick_quiz', res)
  } catch {
    submitting.value = false
    setStatus('提交超时，请重试', 'err')
  }
}

async function submitNumberBomb(num: number, turnNo: number) {
  const cur = session.value
  if (!cur || cur.session_type !== 'number_bomb' || submitting.value || isEnded.value || !cur.is_my_turn) return
  submitting.value = true
  setStatus(`已选 ${num}，提交中…`, 'info')
  try {
    const res = await hostBridge.invoke<SubmitReply>('submit', {
      session_id: cur.session_id,
      session_type: 'number_bomb',
      action: 'number_bomb_pick',
      number: num,
      turn_no: turnNo,
    })
    submitting.value = false
    if (!res || !res.ok) {
      setStatus(res?.error || '提交失败', 'err')
      return
    }
    setStatus('已出牌，等待结果揭晓…', 'info')
  } catch (err) {
    submitting.value = false
    setStatus(err instanceof Error ? err.message : '提交失败', 'err')
  }
}

function onCheckinEnter(e: KeyboardEvent) {
  // Respect Windows Chinese IME composition Enter
  if (e.isComposing || e.keyCode === 229) return
  e.preventDefault()
  void submitCheckin()
}

async function submitCheckin() {
  const cur = session.value
  if (!cur || controlsDisabled.value) return
  const sidText = checkinStudentId.value.trim()
  const mode = effectiveCheckinMode.value
  if (!sidText) {
    setStatus('请输入学号', 'warn')
    return
  }
  let cred = ''
  if (mode === 'password') {
    cred = checkinPassword.value.trim()
    if (!cred) {
      setStatus('请输入密码', 'warn')
      return
    }
  } else if (mode === 'passcode') {
    cred = checkinPasscode.value.trim()
    if (!cred) {
      setStatus('请输入签到口令', 'warn')
      return
    }
  } else if (mode === 'gesture') {
    cred = checkinGesture.value.trim()
    const count = cred ? cred.split('-').filter(Boolean).length : 0
    if (count < 4) {
      setStatus('请至少连接 4 个点完成九宫格手势', 'warn')
      return
    }
  }
  submitting.value = true
  setStatus('签到中…', 'info')
  try {
    const res = await hostBridge.invoke<SubmitReply>('submit', {
      session_id: cur.session_id,
      session_type: 'checkin',
      student_id: sidText,
      password: cred,
      credential: cred,
    })
    await handleSubmitReply('checkin', res)
  } catch {
    submitting.value = false
    setStatus('签到确认超时，请检查网络后重试', 'err')
  }
}

function onCheckoutEnter(e: KeyboardEvent) {
  if (e.isComposing || e.keyCode === 229) return
  e.preventDefault()
  void submitCheckout()
}

async function submitCheckout() {
  const cur = session.value
  if (!cur || controlsDisabled.value) return
  const mode = effectiveCheckoutMode.value
  let cred = ''
  if (mode === 'password') {
    cred = checkoutCredential.value.trim()
    if (!cred) {
      setStatus('请输入密码', 'warn')
      return
    }
  } else if (mode === 'passcode') {
    cred = checkoutCredential.value.trim()
    if (!cred) {
      setStatus('请输入签退口令', 'warn')
      return
    }
  } else if (mode === 'gesture') {
    cred = checkoutGesture.value.trim()
    const count = cred ? cred.split('-').filter(Boolean).length : 0
    if (count < 4) {
      setStatus('请至少连接 4 个点完成九宫格手势', 'warn')
      return
    }
  }
  submitting.value = true
  setStatus('签退中…', 'info')
  try {
    const res = await hostBridge.invoke<SubmitReply>('submit', {
      session_id: cur.session_id,
      session_type: 'checkout',
      credential: cred,
    })
    await handleSubmitReply('checkout', res)
  } catch {
    submitting.value = false
    setStatus('签退确认超时，请检查网络后重试', 'err')
  }
}

function closeEmergencyDialog() {
  emergencyDialogVisible.value = false
  emergencyCode.value = ''
  emergencyError.value = ''
}

async function submitEmergencyUnlock() {
  const cur = session.value
  if (!cur || emergencySubmitting.value) return
  const code = emergencyCode.value.trim()
  if (!code) {
    emergencyError.value = '请输入应急解锁口令'
    return
  }
  emergencySubmitting.value = true
  emergencyError.value = ''
  try {
    const res = await hostBridge.invoke<{ ok: boolean; error?: string }>('emergency_unlock', {
      session_id: cur.session_id,
      code,
    })
    if (res && res.ok) {
      closeEmergencyDialog()
    } else {
      emergencyError.value = res?.error || '应急解锁口令错误'
    }
  } catch {
    emergencyError.value = '解锁请求失败'
  } finally {
    emergencySubmitting.value = false
  }
}

function onGlobalKeydown(e: KeyboardEvent) {
  if (forceFullscreen.value && e.ctrlKey && e.altKey && e.shiftKey && (e.key === 'U' || e.key === 'u')) {
    e.preventDefault()
    emergencyDialogVisible.value = true
    emergencyError.value = ''
    void nextTick(() => emergencyInputRef.value?.focus())
  }
}

async function onPickFinished(timedOut: boolean) {
  const cur = session.value
  if (!cur || cur.session_type !== 'random_pick') return
  isEnded.value = true
  allowClose.value = true
  void hostBridge.setBlockClose(false)
  try {
    await hostBridge.invoke('pick_animation_done', {
      session_id: cur.session_id,
      timed_out: timedOut,
    })
  } catch {
    // Ignore transport failure
  }
}

function triggerCloseGuardFeedback() {
  setStatus('请先完成响应（或等待活动结束）', 'warn')
  closeShake.value = false
  void nextTick(() => {
    closeShake.value = true
    if (shakeTimer !== null) window.clearTimeout(shakeTimer)
    shakeTimer = window.setTimeout(() => {
      closeShake.value = false
    }, 380)
  })
}

async function onDismiss() {
  if (!allowClose.value) {
    triggerCloseGuardFeedback()
    return
  }
  clearAutoCloseTimer()
  clearCountdownTimer()
  const curSid = session.value?.session_id ?? 0
  try {
    const res = await hostBridge.invoke<{ ok: boolean; dismissed?: boolean; error?: string }>('dismiss', {
      session_id: curSid,
    })
    if (res && !res.ok) {
      if (res.error === 'host_unavailable') {
        await hostBridge.hideWindow()
      } else {
        setStatus(res.error || '请先完成响应（或等待活动结束）', 'warn')
      }
    }
  } catch {
    await hostBridge.hideWindow()
  }
}

onMounted(() => {
  unsubscribeHost = hostBridge.onEvent((op, payload) => {
    if (op === 'popup_show') {
      applyPopupShow(payload as unknown as InteractionSessionPayload)
    } else if (op === 'popup_close') {
      applyPopupClose(payload as unknown as PopupCloseEvent)
    } else if (op === 'popup_reveal_pick') {
      randomPickRef.value?.applyRevealEvent(payload as unknown as PopupRevealPickEvent)
    } else if (op === 'popup_number_bomb_update') {
      applyNumberBombUpdate(payload as unknown as PopupNumberBombUpdateEvent)
    } else if (op === 'popup_update_meta') {
      applyMetaUpdate(payload as unknown as PopupUpdateMetaEvent)
    } else if (op === 'popup_force_cancel') {
      applyForceCancel(payload as unknown as PopupForceCancelEvent)
    } else if (op === 'popup_expired') {
      if (!session.value || !payload.session_id || payload.session_id === session.value.session_id) {
        markExpired()
      }
    } else if (op === 'close_requested') {
      if (allowClose.value) {
        void onDismiss()
      } else {
        triggerCloseGuardFeedback()
      }
    }
  })

  window.addEventListener('keydown', onGlobalKeydown)

  // MUST signalReady AFTER subscribing to hostBridge.onEvent
  hostBridge.signalReady('interaction')
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onGlobalKeydown)
  unsubscribeHost?.()
  clearCountdownTimer()
  clearAutoCloseTimer()
  if (shakeTimer !== null) window.clearTimeout(shakeTimer)
})
</script>

<style scoped>
.interaction-app {
  width: 100%;
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--bg);
  color: var(--fg);
  overflow: hidden;
  position: relative;
}

.interaction-shell {
  width: 100%;
  height: 100%;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.interaction-app.force-fullscreen {
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: radial-gradient(circle at top, var(--bg-header), var(--bg) 68%);
}

.interaction-app.force-fullscreen .interaction-shell {
  width: min(460px, 100%);
  height: auto;
  max-height: min(680px, 92vh);
  border-radius: 16px;
  border: 1px solid var(--border-strong);
  background: var(--bg);
  box-shadow: 0 24px 64px rgba(0, 0, 0, 0.45);
  overflow: hidden;
}

.force-pill {
  padding: 3px 9px;
  border-radius: 999px;
  background: var(--danger-soft);
  border: 1px solid var(--danger-border);
  color: var(--danger-ink);
  font-size: 11px;
  font-weight: 700;
}

.interaction-app.shaking {
  animation: guard-shake 0.36s ease-in-out;
}

@keyframes guard-shake {
  0%, 100% { transform: translateX(0); }
  20%, 60% { transform: translateX(-5px); }
  40%, 80% { transform: translateX(5px); }
}

.popup-header {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 20px;
  background: var(--bg-header);
  border-bottom: 1px solid var(--border);
}

.header-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.header-badge {
  display: inline-flex;
  align-items: center;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 700;
}

.header-badge.tone-accent {
  background: var(--accent-soft);
  color: var(--accent-ink);
}

.header-badge.tone-ok {
  background: var(--ok-soft);
  color: var(--ok-ink);
}

.header-badge.tone-gold {
  background: var(--gold-soft);
  color: var(--gold-ink);
}

.header-badge.tone-danger {
  background: var(--danger-soft);
  color: var(--danger-ink);
}

.class-pill {
  padding: 3px 10px;
  border-radius: 999px;
  background: var(--bg-subtle);
  color: var(--fg-dim);
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.countdown-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  background: var(--bg-surface);
  border: 1px solid var(--border);
  font-size: 12px;
  font-weight: 700;
  color: var(--fg);
  font-variant-numeric: tabular-nums;
}

.countdown-pill.urgent {
  background: var(--danger-soft);
  border-color: var(--danger-border);
  color: var(--danger-ink);
}

.countdown-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: currentColor;
}

.popup-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 18px 20px;
}

.popup-body.is-number-bomb {
  padding: 14px 18px;
}

.center-card {
  min-height: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 16px;
  text-align: center;
}

.hero-icon {
  width: 52px;
  height: 52px;
  border-radius: var(--radius-md);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 26px;
}

.rollcall-icon {
  background: var(--ok-soft);
  border: 1px solid var(--ok-border);
}

.prompt-title {
  margin: 0;
  font-size: 17px;
  font-weight: 700;
  line-height: 1.5;
  color: var(--fg);
  word-break: break-word;
}

.question-heading {
  margin: 0 0 12px;
  font-size: 16px;
  font-weight: 700;
  line-height: 1.5;
  color: var(--fg);
  word-break: break-word;
}

.action-btn {
  width: 100%;
  max-width: 340px;
  height: 46px;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  font-size: 15px;
  font-weight: 700;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease, opacity 0.14s ease;
}

.action-btn:disabled {
  opacity: 0.56;
  cursor: not-allowed;
}

.btn-ok {
  background: var(--ok);
  color: var(--on-accent);
}

.btn-ok:hover:not(:disabled) {
  filter: brightness(0.94);
}

.btn-buzz {
  background: var(--accent);
  color: var(--on-accent);
}

.btn-buzz:hover:not(:disabled) {
  background: var(--accent-hover);
}

.btn-buzz.is-winner,
.btn-buzz.is-winner:disabled {
  opacity: 1;
  background: var(--ok-soft);
  border-color: var(--ok-border);
  color: var(--ok-ink);
  cursor: default;
}

.btn-buzz.is-done,
.btn-buzz.is-done:disabled {
  opacity: 1;
  background: var(--bg-card);
  border-color: var(--border-strong);
  color: var(--fg-dim);
  cursor: default;
}

.stack-view {
  display: flex;
  flex-direction: column;
}

.poll-options {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.poll-opt-btn {
  width: 100%;
  min-height: 46px;
  padding: 10px 14px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--bg-card);
  color: var(--fg);
  font-size: 14px;
  text-align: left;
  display: flex;
  align-items: center;
  gap: 10px;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}

.poll-opt-btn:hover:not(:disabled) {
  background: var(--bg-card-hover);
  border-color: var(--accent);
}

.poll-opt-btn.chosen {
  background: var(--accent-soft);
  border-color: var(--accent);
}

.poll-opt-btn:disabled {
  opacity: 0.72;
  cursor: default;
}

.opt-index {
  flex: none;
  width: 24px;
  height: 24px;
  border-radius: var(--radius-xs);
  background: var(--bg-subtle-hover);
  color: var(--fg-secondary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 12px;
  font-weight: 700;
}

.opt-label {
  flex: 1;
  word-break: break-word;
}

.chosen-mark {
  color: var(--ok-ink);
  font-weight: 800;
}

.meta-strip {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  color: var(--fg-dim);
  margin-bottom: 12px;
}

.status-chip {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--bg-subtle);
  color: var(--fg-dim);
}

.result-bars {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.result-bar-card {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 11px 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.result-bar-top {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 12px;
}

.result-opt-text {
  font-size: 14px;
  font-weight: 600;
  color: var(--fg);
  word-break: break-word;
}

.result-opt-stat {
  flex: none;
  font-size: 12px;
  font-weight: 700;
  color: var(--fg-dim);
  font-variant-numeric: tabular-nums;
}

.bar-track {
  width: 100%;
  height: 8px;
  border-radius: 999px;
  background: var(--bg-subtle-hover);
  overflow: hidden;
}

.bar-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--accent);
  transition: width 0.45s var(--ease-out);
}

.checkin-view {
  display: flex;
  flex-direction: column;
}

.checkin-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.checkin-form .action-btn {
  max-width: none;
  margin-top: 4px;
}

.field-row {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.field-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--fg-dim);
}

.field-input {
  width: 100%;
  height: 40px;
  padding: 0 12px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-strong);
  background: var(--bg-input);
  color: var(--fg);
  font-size: 15px;
  outline: none;
  transition: border-color 0.14s ease, box-shadow 0.14s ease;
}

.field-input:focus {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px var(--accent-soft);
}

.field-input:disabled {
  opacity: 0.6;
}

.empty-tip {
  color: var(--danger-ink);
  font-size: 13px;
}

.popup-footer {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 20px;
  background: var(--bg-header);
  border-top: 1px solid var(--border);
}

.status-area {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
}

.status-text {
  font-size: 12px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.status-text.tone-info { color: var(--fg-dim); }
.status-text.tone-ok { color: var(--ok-ink); }
.status-text.tone-warn { color: var(--warn-ink); }
.status-text.tone-err { color: var(--danger-ink); }

.auto-close-chip {
  flex: none;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--bg-subtle);
  color: var(--fg-dim);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.close-btn {
  flex: none;
  min-width: 82px;
  height: 34px;
  padding: 0 16px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-card);
  color: var(--fg);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, opacity 0.14s ease;
}

.close-btn:hover:not(:disabled) {
  background: var(--bg-subtle-hover);
  border-color: var(--border-strong);
}

.close-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.standby {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  color: var(--fg-dim);
  font-size: 14px;
}

.standby-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--accent);
}

.late-banner {
  margin-bottom: 10px;
  padding: 8px 12px;
  border-radius: var(--radius-sm);
  background: var(--warn-soft, var(--gold-soft));
  border: 1px solid var(--warn-border, var(--border));
  color: var(--warn-ink, var(--gold-ink));
  font-size: 12px;
  font-weight: 600;
}

.student-identity-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  align-self: flex-start;
  margin-bottom: 8px;
  padding: 4px 10px;
  border-radius: 999px;
  background: var(--bg-subtle);
  color: var(--fg);
  font-size: 12px;
}

.muted-id {
  color: var(--fg-dim);
  font-variant-numeric: tabular-nums;
}

.gesture-field {
  align-items: center;
}

.gesture-field .field-label {
  align-self: flex-start;
}

.emergency-overlay {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background: rgba(0, 0, 0, 0.6);
  backdrop-filter: blur(4px);
}

.emergency-card {
  width: min(360px, 100%);
  padding: 20px;
  border-radius: 14px;
  border: 1px solid var(--border-strong);
  background: var(--bg-card);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.emergency-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: var(--fg);
}

.emergency-desc {
  margin: 0;
  font-size: 12px;
  color: var(--fg-dim);
}

.emergency-error {
  margin: 0;
  font-size: 12px;
  color: var(--danger-ink);
}

.emergency-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 4px;
}

.emergency-confirm-btn {
  width: auto;
  min-width: 96px;
  height: 34px;
  padding: 0 16px;
  font-size: 13px;
}
</style>

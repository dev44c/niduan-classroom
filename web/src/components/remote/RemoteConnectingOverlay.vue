<template>
  <div class="rc-overlay" :class="rootClass" :style="{ '--rc-accent': accentColor }">
    <div class="rc-glow"></div>
    <div v-if="state !== 'idle'" class="rc-top-bar"></div>

    <!-- 静止态：未连接 -->
    <div v-if="state === 'idle'" class="rc-idle">
      <div class="rc-idle-icon">
        <svg viewBox="0 0 64 48">
          <rect x="3" y="3" width="58" height="38" rx="4" />
          <line x1="22" y1="46" x2="42" y2="46" />
          <line x1="32" y1="41" x2="32" y2="46" />
        </svg>
      </div>
      <p>{{ idleText }}</p>
    </div>

    <!-- 连接中 / 重连 / 失败 -->
    <div v-else class="rc-body">
      <div class="rc-emblem">
        <span class="rc-ring"></span><span class="rc-ring"></span><span class="rc-ring"></span>
        <div class="rc-monitor">
          <div class="rc-screen">
            <div v-if="state === 'failed'" class="rc-xmark">!</div>
          </div>
          <div class="rc-neck"></div>
          <div class="rc-stand"></div>
        </div>
      </div>

      <div class="rc-title">
        <span>{{ title }}</span>
        <span v-if="isActive" class="rc-dots"><i></i><i></i><i></i></span>
      </div>
      <div class="rc-caption">{{ caption }}</div>

      <div v-if="isActive" class="rc-stepper">
        <template v-for="(s, i) in STEPS" :key="s">
          <div class="rc-step" :class="{ done: i < stepIndex, current: i === stepIndex }">
            <span class="rc-bead">{{ i < stepIndex ? '✓' : i + 1 }}</span>
            <span class="rc-label">{{ s }}</span>
          </div>
          <div v-if="i < STEPS.length - 1" class="rc-seg" :class="{ filled: i < stepIndex }"></div>
        </template>
      </div>

      <div v-if="state === 'reconnecting'" class="rc-badge recon">
        <span class="rc-pip"></span>重连中…（{{ attempt }}/{{ maxAttempts }}）
      </div>
      <div v-if="state === 'failed'" class="rc-badge fail">
        <span class="rc-pip"></span>连接未能建立
      </div>
      <button v-if="state === 'failed'" class="rc-retry" @click="$emit('retry')">重新连接</button>

      <div class="rc-meta">
        <span class="rc-name">{{ deviceName || '未知设备' }}</span>
        <template v-if="state !== 'failed'">
          <span class="rc-sep"></span>
          <span class="rc-timer">{{ elapsed }}</span>
        </template>
      </div>

      <div v-if="isActive" class="rc-hint" :class="{ show: hintShown }">
        网络较慢时建立连接可能需要十几秒，请稍候…
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, onBeforeUnmount } from 'vue'

type OverlayState = 'idle' | 'creating' | 'negotiating' | 'waiting' | 'reconnecting' | 'failed'

const props = withDefaults(defineProps<{
  state: OverlayState
  mode?: 'webrtc' | 'vnc'
  deviceName?: string
  attempt?: number
  maxAttempts?: number
}>(), {
  mode: 'webrtc',
  deviceName: '',
  attempt: 0,
  maxAttempts: 3,
})

defineEmits<{ (e: 'retry'): void }>()

const STEPS = ['创建会话', '协商连接', '等待画面']

const isActive = computed(() =>
  props.state === 'creating' || props.state === 'negotiating' || props.state === 'waiting',
)

const stepIndex = computed(() => {
  switch (props.state) {
    case 'creating': return 0
    case 'negotiating': return 1
    case 'waiting': return 2
    default: return -1
  }
})

const idleText = computed(() =>
  props.mode === 'vnc'
    ? '选择设备并点击“连接”开始 VNC 远程控制'
    : '选择设备并点击“连接”开始远程控制',
)

const title = computed(() => {
  switch (props.state) {
    case 'creating': return '创建会话'
    case 'negotiating': return '协商连接'
    case 'waiting': return '等待画面'
    case 'reconnecting': return '网络波动'
    case 'failed': return '连接失败'
    default: return ''
  }
})

const caption = computed(() => {
  switch (props.state) {
    case 'creating': return '正在请求学生机开启屏幕共享…'
    case 'negotiating':
      return props.mode === 'vnc'
        ? '正在建立兼容模式连接通道…'
        : '正在与学生机建立安全的点对点通道…'
    case 'waiting': return '通道已建立，正在等待第一帧画面…'
    case 'reconnecting': return '连接中断，正在自动恢复…'
    case 'failed': return '未能建立连接，可能被网络或防火墙阻断。'
    default: return ''
  }
})

const accentColor = computed(() => {
  if (props.state === 'reconnecting') return 'var(--warn)'
  if (props.state === 'failed') return 'var(--bad)'
  return 'var(--brand)'
})

const rootClass = computed(() => ({
  'rc-active': isActive.value,
  'rc-waiting': props.state === 'waiting',
  'rc-recon': props.state === 'reconnecting',
  'rc-fail': props.state === 'failed',
}))

// ── 计时器 + 慢网提示 ──
const elapsed = ref('0.0s')
const hintShown = ref(false)
let timerId: number | null = null
let hintId: number | null = null
let t0 = 0

function startTimer() {
  if (timerId) return
  t0 = performance.now()
  elapsed.value = '0.0s'
  timerId = window.setInterval(() => {
    elapsed.value = ((performance.now() - t0) / 1000).toFixed(1) + 's'
  }, 100)
}
function stopTimer() {
  if (timerId) { clearInterval(timerId); timerId = null }
}
function clearHint() {
  if (hintId) { clearTimeout(hintId); hintId = null }
  hintShown.value = false
}

watch(() => props.state, (s) => {
  const running = s === 'creating' || s === 'negotiating' || s === 'waiting' || s === 'reconnecting'
  if (running) {
    // 同一次连接全程只跑一个计时器，阶段切换不重置
    if (!timerId) {
      startTimer()
      clearHint()
      hintId = window.setTimeout(() => { hintShown.value = true }, 5000)
    }
  } else {
    stopTimer()
    clearHint()
    if (s === 'idle') elapsed.value = '0.0s'   // failed 时冻结用时，idle 时归零
  }
}, { immediate: true })

onBeforeUnmount(() => { stopTimer(); clearHint() })
</script>

<style scoped lang="scss">
/* 跟随项目浅色/暗色主题令牌自动切换 */
.rc-overlay {
  --rc-fg: var(--ink-900);
  --rc-fg-2: var(--ink-600);
  --rc-fg-3: var(--ink-500);
  --rc-fg-4: var(--ink-400);
  --rc-line: var(--line);
  --rc-surface: var(--surface);

  position: absolute;
  inset: 0;
  z-index: 5;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  user-select: none;
  background: var(--surface-2);
}

/* 顶部不确定进度发丝 */
.rc-top-bar {
  position: absolute;
  top: 0; left: 0; right: 0;
  height: 2px;
  overflow: hidden;
  z-index: 6;
}
.rc-top-bar::before {
  content: "";
  position: absolute;
  top: 0; left: -40%;
  height: 100%;
  width: 38%;
  background: linear-gradient(90deg, transparent, var(--rc-accent), transparent);
  animation: rc-topsweep 1.5s cubic-bezier(0.2, 0.7, 0.2, 1) infinite;
}
@keyframes rc-topsweep { to { left: 110%; } }

/* 中心氛围光晕 */
.rc-glow {
  position: absolute;
  width: 540px; height: 540px;
  max-width: 90%;
  border-radius: 50%;
  background: radial-gradient(circle, color-mix(in srgb, var(--rc-accent) 15%, transparent) 0%, transparent 62%);
  filter: blur(8px);
  opacity: 0;
  transition: opacity .6s cubic-bezier(0.2, 0.7, 0.2, 1);
  pointer-events: none;
}
.rc-active .rc-glow, .rc-recon .rc-glow, .rc-fail .rc-glow { opacity: 1; }

/* 静止态 */
.rc-idle {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 16px;
}
.rc-idle-icon { width: 64px; height: 64px; opacity: .24; }
.rc-idle-icon svg { width: 100%; height: 100%; stroke: var(--rc-fg-4); fill: none; stroke-width: 1.4; }
.rc-idle p { font-size: 14px; color: var(--rc-fg-3); }

/* 连接主体 */
.rc-body {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 24px;
  text-align: center;
  padding: 16px;
}

/* 徽标：显示器 + 波纹 */
.rc-emblem { position: relative; width: 148px; height: 148px; display: grid; place-items: center; }

.rc-ring {
  position: absolute;
  inset: 0; margin: auto;
  width: 60px; height: 60px;
  border-radius: 50%;
  border: 1.5px solid var(--rc-accent);
  opacity: 0;
}
.rc-active .rc-ring, .rc-recon .rc-ring { animation: rc-sonar 2.6s cubic-bezier(0.2, 0.7, 0.2, 1) infinite; }
.rc-ring:nth-child(2) { animation-delay: .65s; }
.rc-ring:nth-child(3) { animation-delay: 1.3s; }
.rc-recon .rc-ring { animation-duration: 1.5s; }
.rc-recon .rc-ring:nth-child(2) { animation-delay: .4s; }
.rc-recon .rc-ring:nth-child(3) { animation-delay: .8s; }
@keyframes rc-sonar {
  0% { width: 60px; height: 60px; opacity: .55; }
  70% { opacity: .12; }
  100% { width: 148px; height: 148px; opacity: 0; }
}

.rc-monitor { position: relative; width: 72px; z-index: 2; }
.rc-screen {
  position: relative;
  width: 72px; height: 46px;
  border-radius: 8px;
  background: linear-gradient(160deg, var(--surface), var(--surface-2));
  border: 1.5px solid color-mix(in srgb, var(--rc-accent) 55%, var(--line));
  box-shadow: var(--e1), 0 8px 24px -8px color-mix(in srgb, var(--rc-accent) 40%, transparent);
  overflow: hidden;
  transition: border-color .5s cubic-bezier(0.2, 0.7, 0.2, 1);
}
.rc-screen::after {
  content: "";
  position: absolute;
  left: -40%; top: 0;
  width: 36%; height: 100%;
  background: linear-gradient(90deg, transparent, color-mix(in srgb, var(--rc-accent) 32%, transparent), transparent);
  opacity: 0;
}
.rc-active .rc-screen::after { opacity: 1; animation: rc-scan 2.2s cubic-bezier(0.2, 0.7, 0.2, 1) infinite; }
.rc-waiting .rc-screen { border-color: color-mix(in srgb, var(--rc-accent) 85%, var(--line)); }
.rc-waiting .rc-screen::after { animation-duration: 1.3s; }
@keyframes rc-scan { 0% { left: -40%; } 100% { left: 120%; } }

.rc-neck { width: 8px; height: 6px; margin: 0 auto; background: color-mix(in srgb, var(--rc-accent) 40%, var(--line)); }
.rc-stand { width: 26px; height: 7px; margin: 5px auto 0; border-radius: 0 0 4px 4px; background: color-mix(in srgb, var(--rc-accent) 40%, var(--line)); }

.rc-xmark {
  position: absolute; inset: 0;
  display: grid; place-items: center;
  font-size: 22px; font-weight: 700;
  color: var(--rc-accent);
}

/* 文案 */
.rc-title {
  font-size: 20px; font-weight: 600; letter-spacing: .02em;
  color: var(--rc-fg);
  display: flex; align-items: center; gap: 10px;
}
.rc-dots { display: inline-flex; gap: 4px; }
.rc-dots i {
  width: 5px; height: 5px; border-radius: 50%;
  background: var(--rc-accent); opacity: .4;
  animation: rc-blink 1.2s cubic-bezier(0.2, 0.7, 0.2, 1) infinite;
}
.rc-dots i:nth-child(2) { animation-delay: .2s; }
.rc-dots i:nth-child(3) { animation-delay: .4s; }
@keyframes rc-blink {
  0%, 100% { opacity: .25; transform: translateY(0); }
  50% { opacity: 1; transform: translateY(-2px); }
}

.rc-caption { font-size: 13px; color: var(--rc-fg-2); max-width: 340px; line-height: 1.6; min-height: 21px; }

/* 步骤指示器 */
.rc-stepper { display: flex; align-items: center; }
.rc-step {
  display: flex; flex-direction: column; align-items: center; gap: 8px;
  width: 92px;
}
.rc-bead {
  width: 26px; height: 26px; border-radius: 50%;
  display: grid; place-items: center;
  background: var(--rc-surface); border: 1.5px solid var(--rc-line);
  color: var(--rc-fg-3); font-size: 12px; font-weight: 600;
  transition: all .4s cubic-bezier(0.2, 0.7, 0.2, 1);
}
.rc-label { font-size: 12px; color: var(--rc-fg-3); white-space: nowrap; transition: color .4s cubic-bezier(0.2, 0.7, 0.2, 1); }
.rc-seg {
  width: 36px; height: 2px; border-radius: 2px;
  background: var(--rc-line);
  position: relative; top: -22px;
  overflow: hidden;
}
.rc-seg::after { content: ""; position: absolute; inset: 0; width: 0; background: var(--brand); transition: width .5s cubic-bezier(0.2, 0.7, 0.2, 1); }
.rc-seg.filled::after { width: 100%; }

.rc-step.done .rc-bead { background: var(--brand); border-color: var(--brand); color: #fff; }
.rc-step.done .rc-label { color: var(--rc-fg-2); }
.rc-step.current .rc-bead {
  border-color: var(--rc-accent); color: var(--rc-accent);
  box-shadow: 0 0 0 4px color-mix(in srgb, var(--rc-accent) 18%, transparent);
  animation: rc-beadpulse 1.6s cubic-bezier(0.2, 0.7, 0.2, 1) infinite;
}
.rc-step.current .rc-label { color: var(--rc-fg); font-weight: 600; }
@keyframes rc-beadpulse { 50% { box-shadow: 0 0 0 7px color-mix(in srgb, var(--rc-accent) 6%, transparent); } }

/* 角标 / 重试 */
.rc-badge {
  display: inline-flex; align-items: center; gap: 7px;
  padding: 5px 12px; border-radius: 999px;
  font-size: 12px; font-weight: 600;
}
.rc-badge.recon { background: var(--warn-soft); color: var(--warn); }
.rc-badge.fail { background: var(--bad-soft); color: var(--bad); }
.rc-pip { width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
.rc-badge.recon .rc-pip { animation: rc-blink 1s infinite; }

.rc-retry {
  padding: 8px 18px; border-radius: 8px;
  border: 1px solid var(--rc-line); background: var(--rc-surface);
  color: var(--rc-fg); font-size: 13px; font-family: inherit; cursor: pointer;
  transition: all .2s cubic-bezier(0.2, 0.7, 0.2, 1);
}
.rc-retry:hover { border-color: var(--brand); color: var(--brand-ink); }

/* 设备信息 */
.rc-meta { display: flex; align-items: center; gap: 10px; font-size: 12px; color: var(--rc-fg-3); }
.rc-name { color: var(--rc-fg-2); font-weight: 600; }
.rc-sep { width: 3px; height: 3px; border-radius: 50%; background: var(--rc-fg-4); }
.rc-timer { font-variant-numeric: tabular-nums; }

/* 慢网提示 */
.rc-hint { font-size: 12px; color: var(--rc-fg-3); max-width: 340px; opacity: 0; transition: opacity .5s; }
.rc-hint.show { opacity: 1; }

/* 紧凑：小窗 / 移动端 */
@media (max-width: 768px) {
  .rc-body { gap: 16px; }
  .rc-emblem { width: 116px; height: 116px; transform: scale(.9); }
  .rc-title { font-size: 17px; }
  .rc-step { width: 76px; }
  .rc-hint { display: none; }
}

@media (prefers-reduced-motion: reduce) {
  .rc-ring, .rc-top-bar::before, .rc-screen::after, .rc-dots i, .rc-step.current .rc-bead, .rc-badge .rc-pip {
    animation: none !important;
  }
  .rc-ring { opacity: .22; }
}
</style>

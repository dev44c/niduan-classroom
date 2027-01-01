<template>
  <Transition name="back-to-top-fade">
    <button
      v-if="visible"
      class="back-to-top"
      title="返回顶部（右键 / 长按可隐藏）"
      aria-label="返回顶部"
      @click="onClick"
      @contextmenu="onContextMenu"
      @touchstart.passive="onTouchStart"
      @touchend="onTouchEnd"
      @touchmove.passive="onTouchEnd"
      @touchcancel="onTouchEnd"
    >
      <el-icon :size="18"><CaretTop /></el-icon>
    </button>
  </Transition>
</template>

<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount } from 'vue'
import { CaretTop } from '@element-plus/icons-vue'

const THRESHOLD = 300 // px scrolled before button appears
const LONG_PRESS_MS = 500 // touch long-press duration to dismiss

const visible = ref(false)
// When the user right-clicks (desktop) or long-presses (mobile), we hide the button
// until the *next* scroll re-arms it. `dismissed` tracks that temporary state.
const dismissed = ref(false)

// The scroll container is .page-content in MainLayout — overflow:auto div that wraps
// all route views. We look it up by class name; fall back to window if not found.
let container: HTMLElement | Window | null = null
let rafId: number | null = null

// Long-press bookkeeping
let pressTimer: number | null = null
let longPressed = false

function getContainer(): HTMLElement | Window {
  const el = document.querySelector<HTMLElement>('.page-content')
  return el ?? window
}

function getScrollTop(): number {
  if (!container) return 0
  if (container instanceof Window) return container.scrollY
  return (container as HTMLElement).scrollTop
}

function onScroll() {
  if (rafId !== null) return
  rafId = requestAnimationFrame(() => {
    rafId = null
    // Any scroll re-arms a previously dismissed button — "再次滚动时可再出现".
    dismissed.value = false
    visible.value = getScrollTop() > THRESHOLD
  })
}

function scrollToTop() {
  if (!container) return
  if (container instanceof Window) {
    window.scrollTo({ top: 0, behavior: 'smooth' })
  } else {
    ;(container as HTMLElement).scrollTo({ top: 0, behavior: 'smooth' })
  }
}

// Temporarily hide the button (re-shown on the next scroll).
function dismiss() {
  dismissed.value = true
  visible.value = false
}

function onClick() {
  // A long-press already handled this interaction — don't also scroll to top.
  if (longPressed) {
    longPressed = false
    return
  }
  scrollToTop()
}

// Desktop: right-click hides the button (suppress the native context menu).
function onContextMenu(e: MouseEvent) {
  e.preventDefault()
  dismiss()
}

// Mobile: long-press hides the button.
function clearPressTimer() {
  if (pressTimer !== null) {
    clearTimeout(pressTimer)
    pressTimer = null
  }
}

function onTouchStart() {
  longPressed = false
  clearPressTimer()
  pressTimer = window.setTimeout(() => {
    longPressed = true
    dismiss()
  }, LONG_PRESS_MS)
}

function onTouchEnd() {
  clearPressTimer()
}

onMounted(() => {
  container = getContainer()
  container.addEventListener('scroll', onScroll, { passive: true })
})

onBeforeUnmount(() => {
  if (container) {
    container.removeEventListener('scroll', onScroll)
  }
  if (rafId !== null) {
    cancelAnimationFrame(rafId)
    rafId = null
  }
  clearPressTimer()
})
</script>

<style scoped lang="scss">
.back-to-top {
  position: fixed;
  bottom: 32px;
  right: 28px;
  z-index: 2000;

  display: flex;
  align-items: center;
  justify-content: center;

  width: 38px;
  height: 38px;
  border-radius: 50%;
  border: 1px solid var(--border-color, rgba(255, 255, 255, 0.12));

  background: var(--bg-card, #1a2234);
  color: var(--text-secondary, #9aa6be);

  cursor: pointer;
  transition:
    background 0.2s,
    color 0.2s,
    border-color 0.2s,
    box-shadow 0.2s,
    transform 0.15s;

  // No browser default button styling
  padding: 0;
  outline: none;
  appearance: none;
  -webkit-appearance: none;

  // Long-press should not pop the iOS selection/callout menu
  user-select: none;
  -webkit-user-select: none;
  -webkit-touch-callout: none;
  touch-action: manipulation;

  box-shadow:
    0 2px 8px rgba(0, 0, 0, 0.35),
    0 1px 2px rgba(0, 0, 0, 0.2);

  &:hover {
    background: var(--color-primary, #5865f2);
    color: #fff;
    border-color: var(--color-primary, #5865f2);
    box-shadow:
      0 4px 14px rgba(88, 101, 242, 0.45),
      0 2px 4px rgba(0, 0, 0, 0.25);
    transform: translateY(-2px);
  }

  &:active {
    transform: translateY(0);
    box-shadow:
      0 2px 6px rgba(0, 0, 0, 0.35);
  }
}

// Fade + slight upward slide
.back-to-top-fade-enter-active,
.back-to-top-fade-leave-active {
  transition:
    opacity 0.22s ease,
    transform 0.22s ease;
}

.back-to-top-fade-enter-from,
.back-to-top-fade-leave-to {
  opacity: 0;
  transform: translateY(8px);
}
</style>

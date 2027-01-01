<template>
  <Teleport to="body">
    <Transition name="stack-fade">
      <div
        v-if="items.length"
        ref="stackRef"
        class="notif-stack"
        :class="{ expanded, collapsed: !expanded }"
        role="region"
        aria-label="全局通知"
      >
        <!-- 展开态：iOS 独立毛玻璃卡片流 + 轻盈悬浮操作条 -->
        <div v-if="expanded" class="notif-stream-wrap">
          <div class="notif-stream-bar">
            <div class="stream-bar-left">
              <span class="stream-bar-title">通知中心</span>
              <span class="stream-bar-count">{{ items.length }}</span>
            </div>
            <div class="stream-bar-actions">
              <button
                type="button"
                class="ios-pill-btn"
                @click.stop="collapse"
                title="收起为堆叠"
              >
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
                  <polyline points="18 15 12 9 6 15" />
                </svg>
                <span>收起</span>
              </button>
              <button
                type="button"
                class="ios-pill-btn is-clear"
                @click.stop="clearAll"
                title="清除浮窗（保留近 7 天历史）"
              >
                <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round">
                  <line x1="18" y1="6" x2="6" y2="18" />
                  <line x1="6" y1="6" x2="18" y2="18" />
                </svg>
                <span>清除</span>
              </button>
            </div>
          </div>

          <div
            ref="listRef"
            class="notif-list"
            @wheel="onListWheel"
          >
            <TransitionGroup name="list-item" tag="div" class="notif-list-inner">
              <article
                v-for="item in items"
                :key="item.id"
                class="notif-card"
                @click="openItem(item)"
              >
                <NotificationIcon
                  :kind="item.kind"
                  :severity="item.severity"
                  size="lg"
                  :pulse="!item.read"
                />
                <div class="notif-body">
                  <div class="notif-row">
                    <span class="notif-title">{{ titleOf(item) }}</span>
                    <span class="notif-time">{{ formatTime(item.createdAt) }}</span>
                  </div>
                  <div class="notif-msg clamp-3">{{ previewOf(item) }}</div>
                  <div v-if="ctaOf(item)" class="notif-foot">
                    <span class="notif-kind-tag">{{ kindLabel(item) }}</span>
                    <span class="notif-cta">
                      <span>{{ ctaOf(item) }}</span>
                      <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">
                        <polyline points="9 6 15 12 9 18" />
                      </svg>
                    </span>
                  </div>
                </div>
                <button
                  type="button"
                  class="notif-close"
                  @click.stop="dismiss(item)"
                  title="关闭"
                  aria-label="关闭通知"
                >
                  <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round">
                    <line x1="18" y1="6" x2="6" y2="18" />
                    <line x1="6" y1="6" x2="18" y2="18" />
                  </svg>
                </button>
              </article>
            </TransitionGroup>
          </div>
        </div>

        <!-- 折叠态：iOS 立体毛玻璃叠卡（支持鼠标滚轮直接展开 / 点击展开） -->
        <div
          v-else
          class="notif-deck"
          :class="{ 'is-multi': items.length > 1, 'is-hovered': deckHovered }"
          @mouseenter="deckHovered = true"
          @mouseleave="deckHovered = false"
          @wheel="onDeckWheel"
          @click="onDeckClick"
        >
          <div class="notif-deck-inner" :style="deckInnerStyle">
            <div
              v-for="(item, idx) in deckItems"
              :key="item.id"
              class="notif-deck-card"
              :class="[idx === 0 ? 'is-top' : 'is-peek']"
              :style="deckStyle(idx)"
            >
              <article class="notif-card" :class="{ 'is-rear': idx > 0 }">
                <NotificationIcon
                  :kind="item.kind"
                  :severity="item.severity"
                  size="lg"
                  :pulse="idx === 0 && !item.read"
                />
                <div class="notif-body">
                  <div class="notif-row">
                    <span class="notif-title">{{ titleOf(item) }}</span>
                    <span class="notif-time">{{ formatTime(item.createdAt) }}</span>
                  </div>
                  <div class="notif-msg clamp-2">{{ previewOf(item) }}</div>
                  <div v-if="idx === 0 && ctaOf(item)" class="notif-foot">
                    <span class="notif-kind-tag">{{ kindLabel(item) }}</span>
                    <span class="notif-cta">
                      <span>{{ items.length > 1 ? '展开查看全部' : ctaOf(item) }}</span>
                      <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">
                        <polyline points="9 6 15 12 9 18" />
                      </svg>
                    </span>
                  </div>
                </div>
                <button
                  v-if="idx === 0"
                  type="button"
                  class="notif-close"
                  @click.stop="dismiss(item)"
                  title="关闭"
                  aria-label="关闭通知"
                >
                  <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round">
                    <line x1="18" y1="6" x2="6" y2="18" />
                    <line x1="6" y1="6" x2="18" y2="18" />
                  </svg>
                </button>
              </article>
            </div>
          </div>

          <!-- 叠卡底部悬浮控制胶囊：精确位于预留间距之下，永不与后排卡重叠 -->
          <div v-if="items.length > 1" class="notif-deck-bar" @click.stop>
            <button type="button" class="deck-pill-expand" @click="expand">
              <span class="deck-pill-badge">{{ items.length }}</span>
              <span>条通知 · 滚轮或点击展开</span>
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round">
                <polyline points="6 9 12 15 18 9" />
              </svg>
            </button>
            <button
              type="button"
              class="deck-pill-clear"
              @click="clearAll"
              title="清除全部浮窗（保留历史）"
              aria-label="清除全部浮窗"
            >
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round">
                <line x1="18" y1="6" x2="6" y2="18" />
                <line x1="6" y1="6" x2="18" y2="18" />
              </svg>
            </button>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import { useNotificationsStore, type NotifyItem } from '@/stores/notifications'
import NotificationIcon from './NotificationIcon.vue'
import {
  titleOf,
  previewOf,
  ctaOf,
  kindLabel,
  formatNotifTime,
} from '@/utils/notificationMeta'

const router = useRouter()
const notify = useNotificationsStore()

const stackRef = ref<HTMLElement | null>(null)
const listRef = ref<HTMLElement | null>(null)
const items = ref<NotifyItem[]>([])
const expanded = ref(false)
const deckHovered = ref(false)

const MAX_DECK_VISIBLE = 3
const deckItems = computed(() => items.value.slice(0, MAX_DECK_VISIBLE))

// 定时刷新相对时间文案（刚刚 -> 1 分钟前）
const nowTick = ref(Date.now())
let tickTimer: ReturnType<typeof setInterval> | null = null

function formatTime(ts: number): string {
  return formatNotifTime(ts, nowTick.value)
}

// 用 marginBottom 为后排裸露卡片预留底部空间，保持 .notif-deck-inner 高度严格等于顶卡高度，
// 避免 .is-peek(height: 100%) 随 padding 拉长而与底部胶囊重叠
const deckInnerStyle = computed(() => {
  const peekCount = Math.max(0, deckItems.value.length - 1)
  if (peekCount === 0) return { marginBottom: '0px' }
  const margin = peekCount === 1 ? 16 : 30
  return { marginBottom: `${margin}px` }
})

function deckStyle(idx: number): Record<string, string | number> {
  if (idx === 0) {
    return {
      transform: 'translate3d(0, 0, 0) scale(1)',
      opacity: 1,
      zIndex: 30,
    }
  }
  const fanExtra = deckHovered.value ? (idx === 1 ? 4 : 7) : 0
  const translateY = (idx === 1 ? 11 : 21) + fanExtra
  const scale = idx === 1 ? (deckHovered.value ? 0.962 : 0.955) : (deckHovered.value ? 0.922 : 0.91)
  const opacity = idx === 1 ? (deckHovered.value ? 0.94 : 0.86) : (deckHovered.value ? 0.76 : 0.64)
  return {
    transform: `translate3d(0, ${translateY}px, 0) scale(${scale})`,
    opacity,
    zIndex: 30 - idx * 10,
  }
}

// ── 滚轮直接展开 / 顶回折叠 ──
let deckWheelAccum = 0
let listCollapseAccum = 0
let wheelResetTimer: ReturnType<typeof setTimeout> | null = null
let lastExpandedAt = 0

function _resetWheelAccumLater() {
  if (wheelResetTimer) clearTimeout(wheelResetTimer)
  wheelResetTimer = setTimeout(() => {
    deckWheelAccum = 0
    listCollapseAccum = 0
  }, 240)
}

function onDeckWheel(e: WheelEvent) {
  if (items.value.length <= 1 || expanded.value) return
  if (e.deltaY === 0) return
  e.preventDefault()
  e.stopPropagation()
  deckWheelAccum += Math.abs(e.deltaY)
  _resetWheelAccumLater()
  if (deckWheelAccum >= 12) {
    deckWheelAccum = 0
    expand()
  }
}

function onListWheel(e: WheelEvent) {
  if (!expanded.value || items.value.length <= 1) return
  // 刚通过滚轮展开的 360ms 内吸收惯性滚动，防止误滚或立刻收起
  if (Date.now() - lastExpandedAt < 360) {
    e.preventDefault()
    return
  }
  const el = listRef.value
  if (!el) return
  // 列表滚动到最顶部继续向上滚动时，顺手折回叠卡
  if (el.scrollTop <= 0 && e.deltaY < 0) {
    e.preventDefault()
    listCollapseAccum += Math.abs(e.deltaY)
    _resetWheelAccumLater()
    if (listCollapseAccum >= 64) {
      listCollapseAccum = 0
      collapse()
    }
  } else {
    listCollapseAccum = 0
  }
}

function expand() {
  if (items.value.length <= 1) return
  expanded.value = true
  deckHovered.value = false
  lastExpandedAt = Date.now()
  listCollapseAccum = 0
}

function collapse() {
  expanded.value = false
  deckWheelAccum = 0
  listCollapseAccum = 0
}

function onDeckClick() {
  if (items.value.length === 1) {
    openItem(items.value[0])
    return
  }
  expand()
}

function dismiss(item: NotifyItem) {
  const idx = items.value.findIndex(i => i.id === item.id)
  if (idx >= 0) {
    items.value.splice(idx, 1)
    notify.markNotifyRead(item.id)
    notify.notifyToastDismissed(item.id)
  }
  if (items.value.length <= 1) {
    expanded.value = false
  }
}

function clearAll() {
  const snapshot = [...items.value]
  items.value = []
  expanded.value = false
  deckHovered.value = false
  notify.markNotifiesRead(snapshot.map(it => it.id))
  for (const it of snapshot) {
    notify.notifyToastDismissed(it.id)
  }
}

function openItem(item: NotifyItem) {
  notify.markNotifyRead(item.id)
  const handledAction = notify.invokeAction(item.id)
  if (!handledAction && item.route) {
    router.push({ path: item.route.path, query: item.route.query })
  }
  const idx = items.value.findIndex(i => i.id === item.id)
  if (idx >= 0) items.value.splice(idx, 1)
  if (items.value.length <= 1) expanded.value = false
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && expanded.value) {
    collapse()
  }
}

// ── 订阅全局通知推送 ──
const THROTTLE_MS = 1800
const lastShownAt = new Map<string, number>()

const unsub = notify.onToast((item: NotifyItem) => {
  const dedupeIdentity = item.dedupeKey
    ? `key:${item.dedupeKey}`
    : `${item.kind}:${item.deviceId}`
  const now = Date.now()
  if (item.kind !== 'system') {
    const prev = lastShownAt.get(dedupeIdentity) || 0
    if (now - prev < THROTTLE_MS) return
  }
  lastShownAt.set(dedupeIdentity, now)

  const dupIdx = items.value.findIndex(i =>
    item.dedupeKey
      ? i.dedupeKey === item.dedupeKey
      : i.id === item.id || (item.kind !== 'system' && i.kind === item.kind && i.deviceId === item.deviceId),
  )
  if (dupIdx >= 0) {
    items.value.splice(dupIdx, 1)
  }
  items.value.unshift(item)
  if (items.value.length > 25) items.value.length = 25
  nowTick.value = now
  // 保持用户的展开状态，不因新通知到达而强行合上打断操作
})

const unsubReset = notify.onSessionReset?.(() => {
  items.value = []
  expanded.value = false
  deckHovered.value = false
  lastShownAt.clear()
})

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  tickTimer = setInterval(() => {
    if (items.value.length > 0) nowTick.value = Date.now()
  }, 30_000)
})

onBeforeUnmount(() => {
  unsub()
  unsubReset?.()
  window.removeEventListener('keydown', onKeydown)
  if (tickTimer) clearInterval(tickTimer)
  if (wheelResetTimer) clearTimeout(wheelResetTimer)
})
</script>

<style scoped lang="scss">
.notif-stack {
  position: fixed;
  top: 68px;
  right: 20px;
  z-index: 3000;
  width: 382px;
  max-width: calc(100vw - 24px);
  pointer-events: auto;
}

@media (max-width: 640px) {
  .notif-stack {
    top: 60px;
    right: 12px;
    left: 12px;
    width: auto;
    max-width: none;
  }
}

/* ─── iOS 液态毛玻璃卡片（无任何左侧彩色竖条） ─── */
.notif-card {
  position: relative;
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 13px 14px;
  background: color-mix(in srgb, var(--surface) 84%, transparent);
  border: 1px solid color-mix(in srgb, var(--ink-900) 9%, transparent);
  border-radius: 18px;
  box-shadow:
    0 14px 34px -10px rgba(0, 0, 0, 0.22),
    0 4px 12px -2px rgba(0, 0, 0, 0.08),
    inset 0 1px 0 rgba(255, 255, 255, 0.14);
  backdrop-filter: blur(24px) saturate(180%);
  -webkit-backdrop-filter: blur(24px) saturate(180%);
  cursor: pointer;
  transition:
    transform 0.22s cubic-bezier(0.22, 1, 0.36, 1),
    box-shadow 0.22s ease,
    background-color 0.18s ease,
    border-color 0.18s ease;

  &:hover {
    background: color-mix(in srgb, var(--surface) 92%, transparent);
    border-color: color-mix(in srgb, var(--ink-900) 14%, transparent);
    box-shadow:
      0 18px 40px -10px rgba(0, 0, 0, 0.28),
      0 6px 14px -3px rgba(0, 0, 0, 0.10),
      inset 0 1px 0 rgba(255, 255, 255, 0.18);

    .notif-close {
      opacity: 0.85;
      transform: scale(1);
    }
  }

  &.is-rear {
    box-shadow:
      0 10px 24px -8px rgba(0, 0, 0, 0.18),
      0 2px 6px rgba(0, 0, 0, 0.06);

    .notif-body,
    :deep(.notif-glyph) {
      opacity: 0.55;
      filter: blur(0.4px);
    }
  }
}

.notif-body {
  flex: 1;
  min-width: 0;
  padding-right: 22px;
}

.notif-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.notif-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink-900);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  line-height: 1.35;
  letter-spacing: -0.01em;
}

.notif-time {
  font-size: 11px;
  color: var(--ink-400);
  flex-shrink: 0;
  font-variant-numeric: tabular-nums;
}

.notif-msg {
  margin-top: 3px;
  font-size: 12.5px;
  color: var(--ink-600);
  line-height: 1.48;
  white-space: pre-wrap;
  word-break: break-word;
}

.clamp-2 {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.clamp-3 {
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.notif-foot {
  margin-top: 7px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.notif-kind-tag {
  font-size: 11px;
  color: var(--ink-400);
  line-height: 1;
}

.notif-cta {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  font-size: 11.5px;
  font-weight: 500;
  color: var(--brand);
  transition: gap 0.18s ease, opacity 0.18s ease;
}

.notif-card:hover .notif-cta {
  gap: 4px;
}

.notif-close {
  position: absolute;
  top: 10px;
  right: 10px;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  border: none;
  background: color-mix(in srgb, var(--ink-900) 7%, transparent);
  color: var(--ink-500);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  opacity: 0.45;
  transform: scale(0.94);
  transition: background-color 0.16s ease, color 0.16s ease, opacity 0.16s ease, transform 0.16s ease;

  &:hover {
    background: color-mix(in srgb, var(--bad) 14%, transparent);
    color: var(--bad);
    opacity: 1 !important;
    transform: scale(1.06) !important;
  }
}

@media (hover: none) {
  .notif-close {
    opacity: 0.85;
    transform: scale(1);
  }
}

/* ─── 折叠态：iOS 立体叠卡 ─── */
.notif-deck {
  position: relative;
  cursor: pointer;
}

.notif-deck-inner {
  position: relative;
  transition: margin-bottom 0.28s cubic-bezier(0.22, 1, 0.36, 1);
}

.notif-deck-card {
  transform-origin: top center;
  transition:
    transform 0.38s cubic-bezier(0.22, 1.15, 0.36, 1),
    opacity 0.28s ease;
  will-change: transform, opacity;
}

.notif-deck-card.is-top {
  position: relative;
}

.notif-deck-card.is-peek {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  height: 100%;
  pointer-events: none;

  .notif-card {
    height: 100%;
    overflow: hidden;
  }
}

.notif-deck-bar {
  margin-top: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
}

.deck-pill-expand,
.deck-pill-clear {
  border: 1px solid color-mix(in srgb, var(--ink-900) 10%, transparent);
  background: color-mix(in srgb, var(--surface) 84%, transparent);
  color: var(--ink-600);
  backdrop-filter: blur(20px) saturate(180%);
  -webkit-backdrop-filter: blur(20px) saturate(180%);
  box-shadow:
    0 6px 18px -4px rgba(0, 0, 0, 0.16),
    inset 0 1px 0 rgba(255, 255, 255, 0.14);
  cursor: pointer;
  transition: background-color 0.16s ease, color 0.16s ease, transform 0.16s ease, border-color 0.16s ease;

  &:hover {
    background: color-mix(in srgb, var(--surface) 95%, transparent);
    color: var(--ink-900);
    border-color: color-mix(in srgb, var(--ink-900) 16%, transparent);
    transform: translateY(-1px);
  }
}

.deck-pill-expand {
  height: 28px;
  padding: 0 11px 0 7px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  font-weight: 500;

  svg {
    opacity: 0.75;
    transition: transform 0.18s ease;
  }

  &:hover svg {
    transform: translateY(1.5px);
    opacity: 1;
  }
}

.deck-pill-badge {
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--brand);
  color: #fff;
  font-size: 10.5px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-variant-numeric: tabular-nums;
}

.deck-pill-clear {
  width: 28px;
  height: 28px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--ink-500);

  &:hover {
    color: var(--bad);
  }
}

/* ─── 展开态：iOS 独立卡片流 ─── */
.notif-stream-wrap {
  display: flex;
  flex-direction: column;
  max-height: calc(100vh - 96px);
  max-height: calc(100dvh - 96px);
}

.notif-stream-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 10px;
  padding: 7px 8px 7px 14px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--surface) 84%, transparent);
  border: 1px solid color-mix(in srgb, var(--ink-900) 10%, transparent);
  backdrop-filter: blur(22px) saturate(180%);
  -webkit-backdrop-filter: blur(22px) saturate(180%);
  box-shadow:
    0 10px 26px -8px rgba(0, 0, 0, 0.2),
    inset 0 1px 0 rgba(255, 255, 255, 0.14);
}

.stream-bar-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.stream-bar-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink-900);
  letter-spacing: -0.01em;
}

.stream-bar-count {
  min-width: 19px;
  height: 19px;
  padding: 0 6px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--brand) 16%, transparent);
  color: var(--brand);
  font-size: 11px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-variant-numeric: tabular-nums;
}

.stream-bar-actions {
  display: flex;
  align-items: center;
  gap: 5px;
}

.ios-pill-btn {
  height: 26px;
  padding: 0 10px;
  border-radius: 999px;
  border: none;
  background: color-mix(in srgb, var(--ink-900) 6%, transparent);
  color: var(--ink-700);
  font-size: 11.5px;
  font-weight: 500;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  transition: background-color 0.16s ease, color 0.16s ease, transform 0.14s ease;

  &:hover {
    background: color-mix(in srgb, var(--ink-900) 11%, transparent);
    color: var(--ink-900);
  }

  &.is-clear:hover {
    background: color-mix(in srgb, var(--bad) 14%, transparent);
    color: var(--bad);
  }
}

.notif-list {
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 2px 2px 12px;
  margin: 0 -2px;
  scrollbar-width: thin;
  scrollbar-color: color-mix(in srgb, var(--ink-400) 35%, transparent) transparent;

  &::-webkit-scrollbar {
    width: 4px;
  }
  &::-webkit-scrollbar-thumb {
    border-radius: 999px;
    background: color-mix(in srgb, var(--ink-400) 35%, transparent);
  }
}

.notif-list-inner {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.notif-list .notif-card:hover {
  transform: translateY(-1px);
}

/* ─── 动效：整栈淡入与列表弹簧过渡 ─── */
.stack-fade-enter-active,
.stack-fade-leave-active {
  transition:
    opacity 0.24s ease,
    transform 0.34s cubic-bezier(0.22, 1.18, 0.36, 1);
}
.stack-fade-enter-from {
  opacity: 0;
  transform: translate3d(0, -18px, 0) scale(0.97);
}
.stack-fade-leave-to {
  opacity: 0;
  transform: translate3d(0, -10px, 0) scale(0.98);
}

.list-item-enter-active {
  transition: all 0.34s cubic-bezier(0.22, 1.2, 0.36, 1);
}
.list-item-leave-active {
  transition: all 0.2s ease;
  position: absolute;
  width: 100%;
}
.list-item-enter-from {
  opacity: 0;
  transform: translate3d(0, -12px, 0) scale(0.96);
}
.list-item-leave-to {
  opacity: 0;
  transform: translate3d(28px, 0, 0) scale(0.96);
}
.list-item-move {
  transition: transform 0.3s cubic-bezier(0.22, 1.15, 0.36, 1);
}

@media (prefers-reduced-motion: reduce) {
  .notif-card,
  .notif-deck-card,
  .stack-fade-enter-active,
  .stack-fade-leave-active,
  .list-item-enter-active,
  .list-item-leave-active,
  .list-item-move {
    transition-duration: 0.01ms !important;
  }
}
</style>

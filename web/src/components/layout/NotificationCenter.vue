<template>
  <el-popover
    v-model:visible="visible"
    placement="bottom-end"
    :width="popoverWidth"
    trigger="click"
    popper-class="notify-popover ios-notify-popover"
    :show-arrow="false"
    :offset="10"
  >
    <template #reference>
      <button
        type="button"
        class="notify-bell"
        :class="{ 'has-unread': hasUnread, 'is-dnd': notify.doNotDisturb }"
        :title="bellTitle"
        :aria-label="bellTitle"
      >
        <el-badge
          :value="badgeValue"
          :max="99"
          :hidden="badgeValue === 0"
          :type="badgeType"
        >
          <span class="bell-svg-wrap">
            <!-- 极简铃铛 / 免打扰铃铛自绘 SVG -->
            <svg v-if="notify.doNotDisturb" width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">
              <path d="M8.7 4.7A6 6 0 0 1 18 9.8c0 3.05.92 4.72 1.68 5.65" />
              <path d="M6.25 8.2C6.08 8.72 6 9.25 6 9.8c0 3.7-1.45 5.4-2.2 6.2h12.6" />
              <path d="M10.1 19.2a2.1 2.1 0 0 0 3.8 0" />
              <line x1="3.6" y1="3.6" x2="20.4" y2="20.4" />
            </svg>
            <svg v-else width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">
              <path
                d="M18 9.8a6 6 0 1 0-12 0c0 3.7-1.45 5.4-2.2 6.2h16.4c-.75-.8-2.2-2.5-2.2-6.2z"
                :fill="hasUnread ? 'currentColor' : 'none'"
                fill-opacity="0.14"
              />
              <path d="M10.1 19.2a2.1 2.1 0 0 0 3.8 0" />
            </svg>
            <span v-if="notify.doNotDisturb" class="dnd-mini-dot" />
          </span>
        </el-badge>
      </button>
    </template>

    <div class="ios-nc-panel">
      <!-- 顶栏：标题 + 免打扰 / 全部已读 / 清空历史 -->
      <div class="ios-nc-header">
        <div class="ios-nc-title-row">
          <span class="ios-nc-title">通知中心</span>
          <span v-if="notify.unreadNotifyCount > 0" class="ios-nc-unread-pill">
            {{ notify.unreadNotifyCount }} 未读
          </span>
        </div>

        <div class="ios-nc-tools">
          <button
            type="button"
            class="nc-tool-btn"
            :class="{ 'is-active': notify.doNotDisturb }"
            :title="notify.doNotDisturb ? '免打扰已开启（点击关闭）' : '开启免打扰（暂停右上角浮窗，仍保留历史）'"
            @click="notify.setDoNotDisturb(!notify.doNotDisturb)"
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
              <path d="M20.2 14.8A8.4 8.4 0 0 1 9.2 3.8a8.5 8.5 0 1 0 11 11z" />
            </svg>
          </button>

          <button
            type="button"
            class="nc-tool-btn"
            :disabled="!notify.unreadNotifyCount"
            title="全部标为已读"
            @click="notify.markAllNotifyRead()"
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <polyline points="3.5 12.8 8.2 17.5 18.2 7.5" />
              <polyline points="10.2 17.5 13 17.5 21 9.5" />
            </svg>
          </button>

          <button
            type="button"
            class="nc-clear-btn"
            :class="{ 'is-confirm': confirmClear }"
            :disabled="!notify.notifications.length || clearing"
            :title="confirmClear ? '再次点击确认清空近 7 天历史' : '清空历史通知'"
            @click="onClearClick"
          >
            <template v-if="confirmClear">
              <span>确认清空</span>
            </template>
            <template v-else>
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                <polyline points="3.5 6 5.5 6 20.5 6" />
                <path d="M18.5 6l-1.1 13.2a2 2 0 0 1-2 1.8H8.6a2 2 0 0 1-2-1.8L5.5 6" />
                <path d="M9.5 6V4.2a1.2 1.2 0 0 1 1.2-1.2h2.6a1.2 1.2 0 0 1 1.2 1.2V6" />
              </svg>
            </template>
          </button>
        </div>
      </div>

      <!-- iOS 分段控制器：全部 / 未读 / 告警 / 互动 -->
      <div class="ios-nc-segmented" role="tablist" aria-label="筛选历史通知">
        <button
          v-for="tab in filterTabs"
          :key="tab.key"
          type="button"
          role="tab"
          class="seg-btn"
          :class="{ 'is-active': activeFilter === tab.key }"
          :aria-selected="activeFilter === tab.key"
          @click="activeFilter = tab.key"
        >
          <span>{{ tab.label }}</span>
          <span v-if="tab.count > 0" class="seg-count">{{ tab.count }}</span>
        </button>
      </div>

      <!-- 近 7 天按日分组历史列表 -->
      <div class="ios-nc-list">
        <div v-if="notify.historyLoading && !notify.notifications.length" class="nc-empty">
          <span class="nc-spinner" />
          <div class="nc-empty-title">正在同步近 7 天通知…</div>
        </div>

        <div v-else-if="!groupedSections.length" class="nc-empty">
          <div class="nc-empty-icon">
            <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">
              <path d="M18 9.8a6 6 0 1 0-12 0c0 3.7-1.45 5.4-2.2 6.2h16.4c-.75-.8-2.2-2.5-2.2-6.2z" />
              <path d="M10.1 19.2a2.1 2.1 0 0 0 3.8 0" />
            </svg>
          </div>
          <div class="nc-empty-title">
            {{ activeFilter === 'all' ? '近 7 天暂无通知' : '当前分类暂无通知' }}
          </div>
          <div class="nc-empty-sub">
            {{ notify.doNotDisturb ? '免打扰开启中，新通知仍会记录在此' : '举手、求助、资源与系统提醒都会汇集于此' }}
          </div>
        </div>

        <template v-else>
          <section
            v-for="section in groupedSections"
            :key="section.key"
            class="nc-day-section"
          >
            <div class="nc-day-header">
              <span class="nc-day-label">{{ section.label }}</span>
              <span class="nc-day-count">{{ section.items.length }}</span>
            </div>

            <div class="nc-day-cards">
              <article
                v-for="item in section.items"
                :key="item.id"
                class="nc-card"
                :class="{ 'is-unread': !item.read }"
                @click="openItem(item)"
              >
                <NotificationIcon
                  :kind="item.kind"
                  :severity="item.severity"
                  size="md"
                />
                <div class="nc-card-body">
                  <div class="nc-card-head">
                    <span class="nc-card-title">{{ titleOf(item) }}</span>
                    <span class="nc-card-meta">
                      <span v-if="!item.read" class="nc-unread-dot" />
                      <span class="nc-card-time">{{ formatTime(item.createdAt) }}</span>
                    </span>
                  </div>
                  <div class="nc-card-text">{{ previewOf(item) }}</div>
                </div>
              </article>
            </div>
          </section>
        </template>
      </div>

      <!-- 底部保留说明 + 手动刷新 -->
      <div class="ios-nc-footer">
        <span class="nc-footer-hint">自动保留最近 7 天通知 · 清空仅影响当前账号</span>
        <button
          type="button"
          class="nc-refresh-btn"
          :class="{ 'is-spinning': notify.historyLoading }"
          title="刷新历史通知"
          @click="notify.hydrateHistory(true)"
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="23 4 23 10 17 10" />
            <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10" />
          </svg>
        </button>
      </div>
    </div>
  </el-popover>
</template>

<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import { useNotificationsStore, type NotifyItem } from '@/stores/notifications'
import { useIsMobile } from '@/utils/responsive'
import NotificationIcon from './NotificationIcon.vue'
import {
  categoryOf,
  dayGroupOf,
  formatNotifTime,
  previewOf,
  titleOf,
  type NotifyFilterTab,
} from '@/utils/notificationMeta'

const router = useRouter()
const notify = useNotificationsStore()
const isMobile = useIsMobile(900)
const popoverWidth = computed(() => (isMobile.value ? 344 : 408))

const visible = ref(false)
const activeFilter = ref<NotifyFilterTab>('all')
const confirmClear = ref(false)
const clearing = ref(false)
let confirmClearTimer: ReturnType<typeof setTimeout> | null = null

const totalUnread = computed(() => notify.totalUnread)
const hasUnread = computed(() => totalUnread.value > 0)
const badgeValue = computed(() => totalUnread.value)
const badgeType = computed<'danger' | 'warning' | 'primary'>(() => {
  if (notify.hasCriticalUnread) return 'danger'
  if (notify.hasWarningUnread) return 'warning'
  return 'primary'
})

const bellTitle = computed(() => {
  const base = hasUnread.value ? `通知中心 · ${totalUnread.value} 条未处理` : '通知中心'
  return notify.doNotDisturb ? `${base}（免打扰）` : base
})

const filterTabs = computed(() => {
  const list = notify.notifications
  const unreadCnt = list.filter(n => !n.read).length
  const alertCnt = list.filter(n => !n.read && categoryOf(n) === 'alert').length
  const interactCnt = list.filter(n => !n.read && categoryOf(n) === 'interaction').length
  return [
    { key: 'all' as const, label: '全部', count: 0 },
    { key: 'unread' as const, label: '未读', count: unreadCnt },
    { key: 'alert' as const, label: '告警', count: alertCnt },
    { key: 'interaction' as const, label: '互动', count: interactCnt },
  ]
})

const filteredItems = computed<NotifyItem[]>(() => {
  const list = notify.notifications
  if (activeFilter.value === 'unread') return list.filter(n => !n.read)
  if (activeFilter.value === 'alert') return list.filter(n => categoryOf(n) === 'alert')
  if (activeFilter.value === 'interaction') return list.filter(n => categoryOf(n) === 'interaction')
  return list
})

interface DaySection {
  key: string
  label: string
  items: NotifyItem[]
}

const groupedSections = computed<DaySection[]>(() => {
  const now = new Date()
  const groups = new Map<string, DaySection>()
  for (const item of filteredItems.value) {
    const g = dayGroupOf(item.createdAt, now)
    let sec = groups.get(g.key)
    if (!sec) {
      sec = { key: g.key, label: g.label, items: [] }
      groups.set(g.key, sec)
    }
    sec.items.push(item)
  }
  return Array.from(groups.values())
})

function formatTime(ts: number): string {
  return formatNotifTime(ts)
}

function resetClearConfirm() {
  confirmClear.value = false
  if (confirmClearTimer) {
    clearTimeout(confirmClearTimer)
    confirmClearTimer = null
  }
}

async function onClearClick() {
  if (!notify.notifications.length || clearing.value) return
  if (!confirmClear.value) {
    confirmClear.value = true
    if (confirmClearTimer) clearTimeout(confirmClearTimer)
    confirmClearTimer = setTimeout(() => {
      confirmClear.value = false
      confirmClearTimer = null
    }, 3500)
    return
  }
  resetClearConfirm()
  clearing.value = true
  try {
    await notify.clearNotifyLog()
  } finally {
    clearing.value = false
  }
}

function openItem(item: NotifyItem) {
  notify.markNotifyRead(item.id)
  const handledAction = notify.invokeAction(item.id)
  if (!handledAction && item.route) {
    router.push({ path: item.route.path, query: item.route.query })
  }
  visible.value = false
}

watch(visible, open => {
  if (open) {
    resetClearConfirm()
    void notify.hydrateHistory()
  } else {
    resetClearConfirm()
  }
})

onBeforeUnmount(() => {
  resetClearConfirm()
})
</script>

<style scoped lang="scss">
.notify-bell {
  position: relative;
  width: 36px;
  height: 36px;
  border: none;
  background: transparent;
  border-radius: 10px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--ink-500);
  transition: background-color 0.18s ease, color 0.18s ease, transform 0.16s ease;

  &:hover {
    background: var(--bg-hover);
    color: var(--ink-900);
  }

  &.has-unread {
    color: var(--brand);
  }

  &.is-dnd {
    color: var(--ink-400);
  }
}

.bell-svg-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.dnd-mini-dot {
  position: absolute;
  right: -2px;
  bottom: -1px;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--warn);
  box-shadow: 0 0 0 1.5px var(--surface);
}
</style>

<style lang="scss">
/* 非 scoped：全部嵌套在 .notify-popover.ios-notify-popover 下，避免污染全局类名 */
.notify-popover.ios-notify-popover {
  padding: 0 !important;
  border-radius: 22px !important;
  background: color-mix(in srgb, var(--surface) 90%, transparent) !important;
  border: 1px solid color-mix(in srgb, var(--ink-900) 10%, transparent) !important;
  box-shadow:
    0 24px 56px -12px rgba(0, 0, 0, 0.28),
    0 6px 18px -4px rgba(0, 0, 0, 0.10),
    inset 0 1px 0 rgba(255, 255, 255, 0.14) !important;
  backdrop-filter: blur(26px) saturate(185%);
  -webkit-backdrop-filter: blur(26px) saturate(185%);
  overflow: hidden;

  .ios-nc-panel {
    display: flex;
    flex-direction: column;
    max-height: min(640px, 80dvh);
  }

  .ios-nc-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 15px 15px 10px;
  }

  .ios-nc-title-row {
    display: flex;
    align-items: center;
    gap: 8px;
  }

  .ios-nc-title {
    font-size: 15px;
    font-weight: 650;
    color: var(--ink-900);
    letter-spacing: -0.015em;
  }

  .ios-nc-unread-pill {
    font-size: 11px;
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 999px;
    background: color-mix(in srgb, var(--brand) 14%, transparent);
    color: var(--brand);
    font-variant-numeric: tabular-nums;
  }

  .ios-nc-tools {
    display: flex;
    align-items: center;
    gap: 5px;
  }

  .nc-tool-btn,
  .nc-clear-btn {
    height: 28px;
    border: none;
    border-radius: 999px;
    background: color-mix(in srgb, var(--ink-900) 5.5%, transparent);
    color: var(--ink-600);
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    transition: background-color 0.16s ease, color 0.16s ease, padding 0.18s ease, opacity 0.16s ease;

    &:disabled {
      opacity: 0.36;
      cursor: not-allowed;
    }

    &:not(:disabled):hover {
      background: color-mix(in srgb, var(--ink-900) 10%, transparent);
      color: var(--ink-900);
    }
  }

  .nc-tool-btn {
    width: 28px;

    &.is-active {
      background: color-mix(in srgb, var(--warn) 18%, transparent);
      color: var(--warn);
    }
  }

  .nc-clear-btn {
    min-width: 28px;
    padding: 0 7px;
    font-size: 11.5px;
    font-weight: 600;

    &:not(:disabled):hover {
      background: color-mix(in srgb, var(--bad) 13%, transparent);
      color: var(--bad);
    }

    &.is-confirm {
      padding: 0 11px;
      background: var(--bad);
      color: #fff;

      &:hover {
        background: color-mix(in srgb, var(--bad) 88%, #000);
        color: #fff;
      }
    }
  }

  .ios-nc-summary {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 7px;
    padding: 0 14px 10px;
  }

  .nc-stat-chip {
    height: 36px;
    padding: 0 10px;
    border-radius: 12px;
    border: 1px solid color-mix(in srgb, var(--ink-900) 7%, transparent);
    background: color-mix(in srgb, var(--ink-900) 3.5%, transparent);
    cursor: pointer;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    transition: background-color 0.16s ease, border-color 0.16s ease, transform 0.16s ease;

    &:hover {
      background: color-mix(in srgb, var(--ink-900) 6.5%, transparent);
      transform: translateY(-1px);
    }

    .stat-label {
      font-size: 12px;
      color: var(--ink-500);
    }

    .stat-val {
      font-size: 13px;
      font-weight: 700;
      color: var(--ink-400);
      font-variant-numeric: tabular-nums;
    }

    &.is-warn {
      background: color-mix(in srgb, var(--warn) 11%, transparent);
      border-color: color-mix(in srgb, var(--warn) 24%, transparent);
      .stat-val { color: var(--warn); }
    }

    &.is-crit {
      background: color-mix(in srgb, var(--bad) 11%, transparent);
      border-color: color-mix(in srgb, var(--bad) 24%, transparent);
      .stat-val { color: var(--bad); }
    }

    &.is-info {
      background: color-mix(in srgb, var(--brand) 11%, transparent);
      border-color: color-mix(in srgb, var(--brand) 24%, transparent);
      .stat-val { color: var(--brand); }
    }
  }

  .ios-nc-segmented {
    margin: 0 14px 10px;
    padding: 3px;
    border-radius: 11px;
    background: color-mix(in srgb, var(--ink-900) 5.5%, transparent);
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 2px;
  }

  .seg-btn {
    height: 28px;
    border: none;
    border-radius: 8.5px;
    background: transparent;
    color: var(--ink-500);
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 4px;
    transition: background-color 0.18s ease, color 0.18s ease, box-shadow 0.18s ease;

    &:hover {
      color: var(--ink-900);
    }

    &.is-active {
      background: var(--surface);
      color: var(--ink-900);
      font-weight: 600;
      box-shadow:
        0 1px 3px rgba(0, 0, 0, 0.12),
        0 0 0 0.5px color-mix(in srgb, var(--ink-900) 6%, transparent);
    }
  }

  .seg-count {
    min-width: 15px;
    height: 15px;
    padding: 0 4px;
    border-radius: 999px;
    background: color-mix(in srgb, var(--brand) 16%, transparent);
    color: var(--brand);
    font-size: 10px;
    font-weight: 700;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-variant-numeric: tabular-nums;
  }

  .ios-nc-list {
    flex: 1;
    overflow-y: auto;
    overscroll-behavior: contain;
    padding: 2px 12px 12px;
    max-height: min(430px, 52dvh);
    scrollbar-width: thin;
    scrollbar-color: color-mix(in srgb, var(--ink-400) 32%, transparent) transparent;

    &::-webkit-scrollbar {
      width: 4px;
    }
    &::-webkit-scrollbar-thumb {
      border-radius: 999px;
      background: color-mix(in srgb, var(--ink-400) 32%, transparent);
    }
  }

  .nc-empty {
    padding: 36px 16px 40px;
    display: flex;
    flex-direction: column;
    align-items: center;
    text-align: center;
    gap: 8px;
  }

  .nc-empty-icon {
    width: 50px;
    height: 50px;
    border-radius: 16px;
    background: color-mix(in srgb, var(--ink-900) 5%, transparent);
    color: var(--ink-400);
    display: flex;
    align-items: center;
    justify-content: center;
    margin-bottom: 4px;
  }

  .nc-empty-title {
    font-size: 13.5px;
    font-weight: 600;
    color: var(--ink-700);
  }

  .nc-empty-sub {
    font-size: 12px;
    color: var(--ink-400);
    line-height: 1.5;
  }

  .nc-spinner {
    width: 22px;
    height: 22px;
    border-radius: 50%;
    border: 2px solid color-mix(in srgb, var(--brand) 24%, transparent);
    border-top-color: var(--brand);
    animation: nc-spin 0.8s linear infinite;
  }

  .nc-day-section {
    & + .nc-day-section {
      margin-top: 12px;
    }
  }

  .nc-day-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 4px 6px 6px;
  }

  .nc-day-label {
    font-size: 11.5px;
    font-weight: 650;
    color: var(--ink-500);
    letter-spacing: 0.01em;
  }

  .nc-day-count {
    font-size: 11px;
    color: var(--ink-400);
    font-variant-numeric: tabular-nums;
  }

  .nc-day-cards {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }

  .nc-card {
    display: flex;
    align-items: flex-start;
    gap: 11px;
    padding: 10px 11px;
    border-radius: 14px;
    background: color-mix(in srgb, var(--ink-900) 2.5%, transparent);
    border: 1px solid transparent;
    cursor: pointer;
    transition: background-color 0.16s ease, border-color 0.16s ease, transform 0.16s ease;

    &:hover {
      background: color-mix(in srgb, var(--ink-900) 5.5%, transparent);
      border-color: color-mix(in srgb, var(--ink-900) 8%, transparent);
    }

    &.is-unread {
      background: color-mix(in srgb, var(--brand) 6.5%, var(--surface));
      border-color: color-mix(in srgb, var(--brand) 14%, transparent);

      &:hover {
        background: color-mix(in srgb, var(--brand) 10%, var(--surface));
      }

      .nc-card-title {
        font-weight: 650;
        color: var(--ink-900);
      }
    }
  }

  .nc-card-body {
    flex: 1;
    min-width: 0;
  }

  .nc-card-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }

  .nc-card-title {
    font-size: 13px;
    font-weight: 550;
    color: var(--ink-700);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    line-height: 1.35;
  }

  .nc-card-meta {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    flex-shrink: 0;
  }

  .nc-unread-dot {
    width: 6.5px;
    height: 6.5px;
    border-radius: 50%;
    background: var(--brand);
  }

  .nc-card-time {
    font-size: 11px;
    color: var(--ink-400);
    font-variant-numeric: tabular-nums;
  }

  .nc-card-text {
    margin-top: 3px;
    font-size: 12px;
    color: var(--ink-500);
    line-height: 1.46;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
    word-break: break-word;
  }

  .ios-nc-footer {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 9px 14px;
    border-top: 1px solid color-mix(in srgb, var(--ink-900) 7%, transparent);
    background: color-mix(in srgb, var(--ink-900) 2%, transparent);
  }

  .nc-footer-hint {
    font-size: 11px;
    color: var(--ink-400);
  }

  .nc-refresh-btn {
    width: 24px;
    height: 24px;
    border-radius: 50%;
    border: none;
    background: transparent;
    color: var(--ink-500);
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    transition: background-color 0.15s ease, color 0.15s ease;

    &:hover {
      background: color-mix(in srgb, var(--ink-900) 7%, transparent);
      color: var(--ink-900);
    }

    &.is-spinning svg {
      animation: nc-spin 0.8s linear infinite;
    }
  }
}

@keyframes nc-spin {
  to { transform: rotate(360deg); }
}
</style>

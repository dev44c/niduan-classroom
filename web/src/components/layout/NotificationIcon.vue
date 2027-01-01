<template>
  <span
    class="notif-glyph"
    :class="[
      `sev-${resolvedSeverity}`,
      `size-${size}`,
      { 'is-bare': bare, 'has-pulse': pulse && resolvedSeverity === 'critical' },
    ]"
    aria-hidden="true"
  >
    <!-- 防篡改安全告警：极简警戒盾牌 -->
    <svg v-if="kind === 'tamper_event'" class="notif-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">
      <path d="M12 3.6l7 2.8v5.1c0 4.55-2.95 7.95-7 9.1-4.05-1.15-7-4.55-7-9.1V6.4l7-2.8z" fill="currentColor" fill-opacity="0.12" />
      <line x1="12" y1="8.7" x2="12" y2="12.7" />
      <circle cx="12" cy="15.4" r="0.85" fill="currentColor" stroke="none" />
    </svg>

    <!-- 系统通知：按严重程度切换极简几何图标 -->
    <svg v-else-if="resolvedSeverity === 'warning'" class="notif-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">
      <path d="M10.45 4.85L3.6 17.1a1.75 1.75 0 0 0 1.53 2.6h13.74a1.75 1.75 0 0 0 1.53-2.6L13.55 4.85a1.78 1.78 0 0 0-3.1 0z" fill="currentColor" fill-opacity="0.12" />
      <line x1="12" y1="9.6" x2="12" y2="13.4" />
      <circle cx="12" cy="16.2" r="0.85" fill="currentColor" stroke="none" />
    </svg>
    <svg v-else-if="resolvedSeverity === 'success'" class="notif-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
      <circle cx="12" cy="12" r="8.75" fill="currentColor" fill-opacity="0.12" />
      <polyline points="8.6 12.3 10.9 14.6 15.6 9.8" />
    </svg>
    <svg v-else-if="resolvedSeverity === 'critical'" class="notif-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
      <circle cx="12" cy="12" r="8.75" fill="currentColor" fill-opacity="0.12" />
      <line x1="12" y1="8.3" x2="12" y2="12.8" />
      <circle cx="12" cy="15.8" r="0.85" fill="currentColor" stroke="none" />
    </svg>
    <svg v-else class="notif-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">
      <circle cx="12" cy="12" r="8.75" fill="currentColor" fill-opacity="0.12" />
      <line x1="12" y1="11.2" x2="12" y2="15.8" />
      <circle cx="12" cy="8.3" r="0.9" fill="currentColor" stroke="none" />
    </svg>

    <span v-if="pulse && resolvedSeverity === 'critical' && !bare" class="sev-pulse-dot" />
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { NotifyKind, NotifySeverity } from '@/stores/notifications'
import { severityOf } from '@/utils/notificationMeta'

const props = withDefaults(
  defineProps<{
    kind: NotifyKind
    severity?: NotifySeverity
    size?: 'sm' | 'md' | 'lg'
    bare?: boolean
    pulse?: boolean
  }>(),
  {
    size: 'md',
    bare: false,
    pulse: false,
  },
)

const resolvedSeverity = computed<NotifySeverity>(() =>
  severityOf({ kind: props.kind, severity: props.severity }),
)
</script>

<style scoped lang="scss">
.notif-glyph {
  position: relative;
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  user-select: none;

  &.size-sm {
    width: 26px;
    height: 26px;
    border-radius: 8px;
    .notif-svg { width: 15px; height: 15px; }
  }

  &.size-md {
    width: 34px;
    height: 34px;
    border-radius: 10px;
    .notif-svg { width: 18px; height: 18px; }
  }

  &.size-lg {
    width: 38px;
    height: 38px;
    border-radius: 11px;
    .notif-svg { width: 20px; height: 20px; }
  }

  /* 严重程度仅由图标及其圆角徽章色彩表达，清晰克制且兼容深浅色 */
  &.sev-critical {
    color: var(--bad);
    background: color-mix(in srgb, var(--bad) 15%, var(--surface));
    box-shadow:
      inset 0 0 0 1px color-mix(in srgb, var(--bad) 24%, transparent),
      0 2px 8px -2px color-mix(in srgb, var(--bad) 22%, transparent);
  }

  &.sev-warning {
    color: var(--warn);
    background: color-mix(in srgb, var(--warn) 15%, var(--surface));
    box-shadow:
      inset 0 0 0 1px color-mix(in srgb, var(--warn) 24%, transparent),
      0 2px 8px -2px color-mix(in srgb, var(--warn) 18%, transparent);
  }

  &.sev-info {
    color: var(--brand);
    background: color-mix(in srgb, var(--brand) 14%, var(--surface));
    box-shadow:
      inset 0 0 0 1px color-mix(in srgb, var(--brand) 22%, transparent),
      0 2px 8px -2px color-mix(in srgb, var(--brand) 16%, transparent);
  }

  &.sev-success {
    color: var(--good);
    background: color-mix(in srgb, var(--good) 14%, var(--surface));
    box-shadow:
      inset 0 0 0 1px color-mix(in srgb, var(--good) 22%, transparent),
      0 2px 8px -2px color-mix(in srgb, var(--good) 16%, transparent);
  }

  &.is-bare {
    width: auto;
    height: auto;
    background: transparent;
    box-shadow: none;
    border-radius: 0;
  }
}

.sev-pulse-dot {
  position: absolute;
  top: -2px;
  right: -2px;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--bad);
  box-shadow: 0 0 0 2px var(--surface);
  animation: sev-pulse 2s ease-out infinite;
}

@keyframes sev-pulse {
  0% { box-shadow: 0 0 0 2px var(--surface), 0 0 0 2px color-mix(in srgb, var(--bad) 55%, transparent); }
  70% { box-shadow: 0 0 0 2px var(--surface), 0 0 0 7px transparent; }
  100% { box-shadow: 0 0 0 2px var(--surface), 0 0 0 2px transparent; }
}

@media (prefers-reduced-motion: reduce) {
  .sev-pulse-dot { animation: none; }
}
</style>

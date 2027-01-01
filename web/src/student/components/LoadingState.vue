<template>
  <div
    class="student-loader"
    :class="{ compact, inline }"
    role="status"
    aria-live="polite"
    :data-testid="testId || 'loading-state'"
  >
    <div class="loader-ring" aria-hidden="true">
      <span class="loader-ring-inner" />
    </div>
    <p class="loader-title">{{ message }}</p>
    <p v-if="subtext" class="loader-sub">{{ subtext }}</p>
  </div>
</template>

<script setup lang="ts">
withDefaults(
  defineProps<{
    message?: string
    subtext?: string
    compact?: boolean
    inline?: boolean
    testId?: string
  }>(),
  {
    message: '正在加载…',
    subtext: '',
    compact: false,
    inline: false,
    testId: 'loading-state',
  }
)
</script>

<style scoped>
.student-loader {
  flex: 1;
  min-height: 220px;
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 28px 20px;
  text-align: center;
  color: var(--fg-dim, #9aa6be);
}

.student-loader.compact {
  min-height: 120px;
  padding: 18px 16px;
  gap: 8px;
}

.student-loader.inline {
  min-height: 64px;
  padding: 12px 10px;
  flex-direction: row;
  gap: 10px;
}

.loader-ring {
  position: relative;
  width: 32px;
  height: 32px;
  border-radius: 50%;
  border: 3px solid var(--border);
  border-top-color: var(--accent);
  animation: student-loader-spin 0.8s cubic-bezier(0.55, 0.25, 0.45, 0.75) infinite;
  flex-shrink: 0;
}

.student-loader.compact .loader-ring {
  width: 24px;
  height: 24px;
  border-width: 2.5px;
}

.student-loader.inline .loader-ring {
  width: 18px;
  height: 18px;
  border-width: 2px;
}

.loader-ring-inner {
  position: absolute;
  inset: 4px;
  border-radius: 50%;
  border: 2px solid transparent;
  border-bottom-color: var(--accent-ink);
  animation: student-loader-spin 1.3s linear infinite reverse;
}

.student-loader.inline .loader-ring-inner {
  display: none;
}

.loader-title {
  margin: 0;
  font-size: 14px;
  font-weight: 500;
  color: var(--fg);
}

.student-loader.compact .loader-title,
.student-loader.inline .loader-title {
  font-size: 13px;
  color: var(--fg-dim);
}

.loader-sub {
  margin: 0;
  max-width: 340px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--fg-muted);
}

@keyframes student-loader-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>

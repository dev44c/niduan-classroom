<template>
  <section class="checkin-gate" :data-testid="testId">
    <div class="checkin-gate-card">
      <div class="checkin-gate-icon" aria-hidden="true">{{ icon }}</div>
      <h2 class="checkin-gate-title">{{ CHECKIN_GATE_TITLE }}</h2>
      <p class="checkin-gate-desc">{{ description }}</p>
      <p v-if="actionableDetail" class="checkin-gate-detail" data-testid="checkin-gate-detail">
        {{ actionableDetail }}
      </p>
      <button
        type="button"
        class="checkin-gate-btn"
        :data-testid="buttonTestId"
        :disabled="checking"
        @click="$emit('refresh')"
      >
        <span v-if="checking" class="btn-spinner" aria-hidden="true" />
        <span>{{ checking ? CHECKIN_BTN_BUSY : CHECKIN_BTN_IDLE }}</span>
      </button>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import {
  CHECKIN_BTN_BUSY,
  CHECKIN_BTN_IDLE,
  CHECKIN_GATE_TITLE,
  checkinGateDescription,
  filterActionableIdentityError,
} from '../checkinCopy'

const props = withDefaults(
  defineProps<{
    featureName: string
    icon?: string
    checking?: boolean
    detail?: string
    testId?: string
    buttonTestId?: string
  }>(),
  {
    icon: '🎓',
    checking: false,
    detail: '',
    testId: 'not-checked-in',
    buttonTestId: 'checkin-refresh-btn',
  }
)

defineEmits<{
  (e: 'refresh'): void
}>()

const description = computed(() => checkinGateDescription(props.featureName))
const actionableDetail = computed(() => filterActionableIdentityError(props.detail))
</script>

<style scoped>
.checkin-gate {
  flex: 1;
  width: 100%;
  min-height: 280px;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 28px 20px;
}

.checkin-gate-card {
  width: min(440px, 100%);
  padding: 32px 28px;
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  border: 1px solid var(--border);
  box-shadow: var(--shadow-card);
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 12px;
}

.checkin-gate-icon {
  width: 52px;
  height: 52px;
  border-radius: var(--radius-md);
  background: var(--accent-soft);
  border: 1px solid var(--accent-border);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 26px;
  margin-bottom: 4px;
}

.checkin-gate-title {
  margin: 0;
  font-size: 18px;
  font-weight: 700;
  color: var(--fg);
}

.checkin-gate-desc {
  margin: 0;
  font-size: 13.5px;
  line-height: 1.65;
  color: var(--fg-dim);
}

.checkin-gate-detail {
  margin: 2px 0 0;
  padding: 8px 12px;
  border-radius: var(--radius-sm);
  background: var(--warn-soft);
  border: 1px solid var(--warn-border);
  color: var(--warn-ink);
  font-size: 12px;
  line-height: 1.5;
  width: 100%;
}

.checkin-gate-btn {
  margin-top: 8px;
  min-width: 172px;
  height: 38px;
  padding: 0 20px;
  border: none;
  border-radius: var(--radius-sm);
  background: var(--accent);
  color: var(--on-accent);
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  transition: background-color 0.14s ease, opacity 0.14s ease;
}

.checkin-gate-btn:hover:not(:disabled) {
  background: var(--accent-hover);
}

.checkin-gate-btn:disabled {
  opacity: 0.65;
  cursor: not-allowed;
}

.btn-spinner {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  border: 2px solid rgba(255, 255, 255, 0.35);
  border-top-color: #ffffff;
  animation: checkin-btn-spin 0.75s linear infinite;
}

@keyframes checkin-btn-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>

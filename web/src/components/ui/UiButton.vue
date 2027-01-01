<template>
  <button
    class="ui-btn"
    :class="[`ui-btn--${variant}`, size === 'sm' && 'ui-btn--sm', loading && 'is-loading']"
    :disabled="disabled || loading"
  >
    <UiSpinner v-if="loading" class="ui-btn__spin" :size="size === 'sm' ? 12 : 14" />
    <slot v-else name="icon" />
    <slot />
  </button>
</template>
<script setup lang="ts">
import UiSpinner from './UiSpinner.vue'

withDefaults(defineProps<{
  variant?: 'default'|'primary'|'text'|'danger'; size?: 'sm'|'md'; loading?: boolean; disabled?: boolean
}>(), { variant: 'default', size: 'md' })
</script>
<style scoped>
.ui-btn{border:1px solid var(--line);background:var(--surface);cursor:pointer;font:inherit;font-size:13px;font-weight:600;color:var(--ink-600);height:34px;padding:0 13px;border-radius:8px;transition:all .16s var(--ease);display:inline-flex;align-items:center;justify-content:center;gap:6px}
.ui-btn:hover:not(:disabled){border-color:var(--ink-300);color:var(--ink-900);transform:translateY(-1px)}
.ui-btn:disabled{opacity:.5;cursor:default;transform:none}
.ui-btn--primary{background:var(--brand);border-color:var(--brand);color:#fff}
.ui-btn--primary:hover:not(:disabled){background:var(--brand-hover);border-color:var(--brand-hover);color:#fff}
.ui-btn--text{background:transparent;border-color:transparent;color:var(--ink-500)}
.ui-btn--text:hover:not(:disabled){background:var(--surface-2);color:var(--ink-900);transform:none}
.ui-btn--danger{background:var(--bad);border-color:var(--bad);color:#fff}
.ui-btn--danger:hover:not(:disabled){background:var(--bad);border-color:var(--bad);color:#fff;filter:brightness(.93)}
.ui-btn--sm{height:28px;padding:0 10px;font-size:12px}
@media (max-width: 900px) { .ui-btn { min-height: 36px; } }
</style>

<template>
  <div class="ui-card">
    <div v-if="$slots.header || title" class="ui-card__hd">
      <slot name="header"><h2>{{ title }}</h2><span v-if="sub" class="sub">{{ sub }}</span></slot>
    </div>
    <div class="ui-card__bd"><slot /></div>
  </div>
</template>
<script setup lang="ts">
defineProps<{ title?: string; sub?: string }>()
</script>
<style scoped>
.ui-card{background:var(--surface);border:1px solid var(--line);border-radius:14px;box-shadow:var(--e1)}
.ui-card__hd{display:flex;align-items:center;gap:10px;padding:16px 20px 0;flex-wrap:wrap}
.ui-card__hd h2{font-size:15px;font-weight:700;color:var(--ink-900)}
.ui-card__hd .sub{font-size:12px;color:var(--ink-400)}
.ui-card__bd{padding:16px 20px 20px}
</style>

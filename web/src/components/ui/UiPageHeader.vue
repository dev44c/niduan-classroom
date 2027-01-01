<template>
  <div class="ui-ph">
    <div class="ui-ph__title"><span class="t">{{ title }}</span><span v-if="summary" class="s">{{ summary }}</span></div>
    <div class="ui-ph__actions"><slot name="actions" /></div>
  </div>
</template>
<script setup lang="ts">
defineProps<{ title: string; summary?: string }>()
</script>
<style scoped>
.ui-ph{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:14px}
.ui-ph__title{display:flex;align-items:baseline;gap:12px;min-width:0}
.ui-ph__title .t{font-weight:700;font-size:16px;color:var(--ink-900)}
.ui-ph__title .s{font-size:13px;color:var(--ink-400)}
.ui-ph__actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
@media(max-width:900px){.ui-ph__actions{width:100%}}
</style>

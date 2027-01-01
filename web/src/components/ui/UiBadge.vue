<template><span class="ui-badge" :class="`t-${tone}`"><slot /></span></template>
<script setup lang="ts">
withDefaults(defineProps<{ tone?: 'ok'|'warn'|'bad'|'muted'|'brand' }>(), { tone: 'muted' })
</script>
<style scoped>
.ui-badge{display:inline-flex;align-items:center;font-size:12px;font-weight:600;padding:2px 10px;border-radius:999px;line-height:1.6}
.t-ok{color:var(--good);background:var(--good-soft)}
.t-warn{color:var(--warn);background:var(--warn-soft)}
.t-bad{color:var(--bad);background:var(--bad-soft)}
.t-brand{color:var(--brand-ink);background:var(--brand-soft)}
.t-muted{color:var(--ink-500);background:var(--surface-2)}
</style>

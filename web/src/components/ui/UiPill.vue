<template><span class="ui-pill" :class="`t-${tone}`"><slot /></span></template>
<script setup lang="ts">
withDefaults(defineProps<{ tone?: 'good'|'warn'|'bad'|'muted'|'brand' }>(), { tone: 'muted' })
</script>
<style scoped>
.ui-pill{display:inline-flex;align-items:center;gap:6px;height:28px;padding:0 12px;border-radius:999px;font-size:13px;font-weight:700}
.t-good{background:var(--good-soft);color:var(--good)}
.t-warn{background:var(--warn-soft);color:var(--warn)}
.t-bad{background:var(--bad-soft);color:var(--bad)}
.t-brand{background:var(--brand-soft);color:var(--brand-ink)}
.t-muted{background:var(--surface-2);color:var(--ink-500);border:1px solid var(--line)}
</style>

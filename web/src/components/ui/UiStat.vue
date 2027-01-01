<template>
  <div class="ui-stat" :class="tone !== 'default' && `tone-${tone}`">
    <div class="top"><span class="v">{{ value }}</span><span v-if="unit" class="u">{{ unit }}</span></div>
    <div class="l">{{ label }}</div>
  </div>
</template>
<script setup lang="ts">
withDefaults(defineProps<{ value: string|number; unit?: string; label: string; tone?: 'default'|'good'|'bad' }>(), { tone: 'default' })
</script>
<style scoped>
.ui-stat{background:var(--surface);padding:15px 14px}
.ui-stat .top{display:flex;align-items:baseline;gap:5px}
.ui-stat .v{font-size:clamp(24px,2.6vw,32px);font-weight:800;color:var(--ink-900);letter-spacing:-.02em;line-height:1;font-variant-numeric:tabular-nums;font-family:var(--font-num)}
.ui-stat .u{font-size:12px;font-weight:600;color:var(--ink-400)}
.ui-stat .l{font-size:12px;color:var(--ink-400);margin-top:6px}
.ui-stat.tone-good .v{color:var(--good)} .ui-stat.tone-bad .v{color:var(--bad)}
</style>

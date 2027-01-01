<template>
  <div class="ui-av" :style="{ width: size+'px', height: size+'px', background: bg }">{{ initial }}</div>
</template>
<script setup lang="ts">
import { computed } from 'vue'
const props = withDefaults(defineProps<{ name: string; size?: number }>(), { size: 28 })
const AV = ['#2E6BE6','#0E9F6E','#E08A2B','#7C5CFC','#E5484D','#0EA5C4','#D9488B','#6366F1']
const initial = computed(() => { const n = props.name || '?'; return n.slice(-2, -1) || n[0] || '?' })
const bg = computed(() => { let h = 0; for (const c of (props.name || '?')) h += c.charCodeAt(0); return AV[h % AV.length] })
</script>
<style scoped>
.ui-av{border-radius:8px;display:grid;place-items:center;font-weight:700;font-size:12px;color:#fff;flex:none}
</style>

<template><div class="ui-stat-grid" :style="{ '--cols': cols }"><slot /></div></template>
<script setup lang="ts">
withDefaults(defineProps<{ cols?: number }>(), { cols: 3 })
</script>
<style scoped>
.ui-stat-grid{display:grid;grid-template-columns:repeat(var(--cols),1fr);gap:1px;background:var(--line-soft);border-radius:10px;overflow:hidden}
@media(max-width:760px){.ui-stat-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>

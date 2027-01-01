<template>
  <div class="ui-card-grid" :style="{ '--min': min + 'px' }"><slot /></div>
</template>
<script setup lang="ts">
withDefaults(defineProps<{ min?: number }>(), { min: 260 })
</script>
<style scoped>
.ui-card-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(var(--min),1fr));gap:14px}
@media(max-width:900px){.ui-card-grid{grid-template-columns:1fr;gap:10px}}
</style>

<template>
  <svg class="ui-icon" :width="size" :height="size" viewBox="0 0 24 24"
       fill="none" stroke="currentColor" stroke-width="1.8"
       stroke-linecap="round" stroke-linejoin="round">
    <path v-for="(d, i) in paths" :key="i" :d="d" />
  </svg>
</template>
<script setup lang="ts">
import { computed } from 'vue'
import { ICONS } from './icons'
const props = withDefaults(defineProps<{ name: string; size?: number }>(), { size: 15 })
const paths = computed(() => (ICONS[props.name] || '').split(' M').map((s, i) => i ? 'M' + s : s))
</script>
<style scoped>
.ui-icon { flex: none; display: inline-block; vertical-align: middle; }
</style>

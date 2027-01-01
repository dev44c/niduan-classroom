<template>
  <span class="sidebar-brand-title" :title="title">{{ formatSidebarTitle(title) }}</span>
</template>

<script setup lang="ts">
import { formatSidebarTitle } from '@/utils/sidebarTitle'
defineProps<{ title: string }>()
</script>

<style scoped>
.sidebar-brand-title {
  flex: 1;
  min-width: 0;
  white-space: break-spaces;
  overflow-wrap: anywhere;
  text-wrap: balance;
  line-height: 1.35;
}
</style>

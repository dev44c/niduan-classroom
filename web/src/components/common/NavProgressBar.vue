<template>
  <div class="nav-progress-bar" :class="{ 'is-visible': nav.visible }" aria-hidden="true">
    <div class="nav-progress-bar__fill" :style="{ width: nav.percent + '%' }" />
  </div>
</template>

<script setup lang="ts">
import { useNavProgressStore } from '@/stores/navProgress'
const nav = useNavProgressStore()
</script>

<style scoped lang="scss">
.nav-progress-bar {
  position: fixed;
  top: 0;
  left: 0;
  width: 100%;
  height: 3px;
  z-index: 3000;          // 高于侧栏/Header;pointer-events:none 不挡交互
  pointer-events: none;
  opacity: 0;
  transition: opacity 0.3s ease;

  &.is-visible {
    opacity: 1;
  }
}

.nav-progress-bar__fill {
  height: 100%;
  background: var(--accent);
  box-shadow: 0 0 8px var(--accent), 0 0 4px var(--accent);
  transition: width 0.2s ease;
  border-radius: 0 2px 2px 0;
}
</style>

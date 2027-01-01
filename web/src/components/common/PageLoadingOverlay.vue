<template>
  <Transition name="page-loading-fade">
    <div v-if="nav.overlayVisible" class="page-loading-overlay">
      <UiSpinner class="page-loading-overlay__spinner" :size="34" />
      <span class="page-loading-overlay__text">加载中…</span>
    </div>
  </Transition>
</template>

<script setup lang="ts">
import { UiSpinner } from '@/components/ui'
import { useNavProgressStore } from '@/stores/navProgress'
const nav = useNavProgressStore()
</script>

<style scoped lang="scss">
.page-loading-overlay {
  position: absolute;
  inset: 0;
  z-index: 100;                 // 盖住"冻住"的旧页面,低于全局弹窗
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  background: var(--bg-dark);   // 不透明,干净遮住旧内容
}

.page-loading-overlay__spinner {
  color: var(--accent);
}

.page-loading-overlay__text {
  font-size: 14px;
  color: var(--text-muted);
}

.page-loading-fade-enter-active,
.page-loading-fade-leave-active {
  transition: opacity 0.2s ease;
}
.page-loading-fade-enter-from,
.page-loading-fade-leave-to {
  opacity: 0;
}
</style>

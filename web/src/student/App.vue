<template>
  <main class="student-shell" :data-surface="surface">
    <component :is="activeComponent" v-if="activeComponent" />
    <LoadingState
      v-else
      :message="`正在加载${surfaceLabel}…`"
      subtext="请稍候，正在初始化界面"
      test-id="surface-loading"
    />
  </main>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, h, onMounted, ref } from 'vue'
import { hostBridge } from './bridge'
import LoadingState from './components/LoadingState.vue'

const surface = ref(hostBridge.getSurface())

const SURFACE_LABELS: Record<string, string> = {
  interaction: '课堂互动',
}

const surfaceLabel = computed(() => SURFACE_LABELS[surface.value] || surface.value || '页面')

function asyncSurface(loader: () => Promise<any>, label: string) {
  return defineAsyncComponent({
    loader,
    delay: 0,
    loadingComponent: {
      render() {
        return h(LoadingState, {
          message: `正在加载${label}…`,
          subtext: '请稍候，正在初始化界面',
          testId: 'surface-loading',
        })
      },
    },
  })
}

const surfaceComponents: Record<string, ReturnType<typeof defineAsyncComponent>> = {
  interaction: asyncSurface(() => import('./interaction/InteractionApp.vue'), '课堂互动'),
}

const activeComponent = computed(() => surfaceComponents[surface.value] ?? null)

onMounted(() => {
  if (!activeComponent.value) {
    hostBridge.signalReady(surface.value)
  }
})
</script>

<style scoped>
.student-shell {
  width: 100%;
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--bg);
  color: var(--fg);
}

.placeholder {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: var(--fg-dim);
}

.spinner {
  width: 28px;
  height: 28px;
  border-radius: 50%;
  border: 3px solid var(--border-strong);
  border-top-color: var(--accent);
  animation: spin 0.8s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
</style>

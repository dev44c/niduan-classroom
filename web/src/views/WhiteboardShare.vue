<script setup lang="ts">
import { onBeforeUnmount, onMounted } from 'vue'
import WhiteboardEditor from '@/components/whiteboard/WhiteboardEditor.vue'
import { useSharedWhiteboard } from '@/composables/useSharedWhiteboard'
const viewer = useSharedWhiteboard()
const { document, status } = viewer
function resume() {
  if (window.document.hidden) { viewer.stop(); return }
  viewer.start(window.location.hash.slice(1))
}
function offline() { viewer.stop(); status.value = '网络已断开，请连接网络后重试。' }
onMounted(() => {
  resume()
  window.addEventListener('hashchange', resume)
  window.addEventListener('online', resume)
  window.addEventListener('offline', offline)
  window.document.addEventListener('visibilitychange', resume)
})
onBeforeUnmount(() => {
  viewer.stop()
  window.removeEventListener('hashchange', resume)
  window.removeEventListener('online', resume)
  window.removeEventListener('offline', offline)
  window.document.removeEventListener('visibilitychange', resume)
})
</script>
<template>
  <main class="shared-whiteboard">
    <WhiteboardEditor v-if="document" :model-value="document" readonly :allow-files="false" :notice="status">
      <template #top-left>
        <div class="share-head">
          <strong>{{ document.title || '教学白板' }}</strong>
          <span role="status">{{ status }}</span>
        </div>
      </template>
    </WhiteboardEditor>
    <div v-else class="empty" role="status">{{ status }}</div>
  </main>
</template>
<style scoped>
.shared-whiteboard {
  background: #1a3a2e;
  color: #f1f5f2;
  width: 100vw;
  height: 100dvh;
  margin: 0;
  padding: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}
.share-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 0 6px;
}
.share-head strong { font-size: 13.5px; }
.share-head span { color: #9fb0a8; font-size: 12px; }
.empty { margin: auto; text-align: center; padding: 24px; font-size: 15px; }
</style>

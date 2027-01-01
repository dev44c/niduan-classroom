<template>
  <nav class="bottom-nav">
    <router-link
      v-for="item in tabs"
      :key="item.path"
      :to="item.path"
      class="bottom-nav-item"
      :class="{ active: isActive(item) }"
    >
      <el-icon :size="22"><component :is="item.icon" /></el-icon>
      <span class="bottom-nav-label">{{ item.label }}</span>
    </router-link>

    <div class="bottom-nav-item" @click="$emit('open-menu')">
      <el-icon :size="22"><Menu /></el-icon>
      <span class="bottom-nav-label">更多</span>
    </div>
  </nav>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { DataAnalysis, Monitor, FolderOpened, Menu } from '@element-plus/icons-vue'
import { useNav } from '@/composables/useNav'

defineEmits<{ (e: 'open-menu'): void }>()

const route = useRoute()
const { flatItems } = useNav()

const ALL_TABS = [
  { path: '/dashboard', label: '仪表盘', icon: DataAnalysis, match: ['/dashboard'] },
  { path: '/screen-watch', label: '监看', icon: Monitor, match: ['/screen-watch', '/remote-desktop'] },
  { path: '/files/dispatch', label: '文件', icon: FolderOpened, match: ['/files'] },
]

const tabs = computed(() => {
  const allowed = new Set(flatItems.value.map((i) => i.path))
  return ALL_TABS.filter(
    (t) => t.path === '/dashboard' || allowed.has(t.path) || t.match.some((m) => allowed.has(m)),
  )
})

function isActive(item: typeof ALL_TABS[number]) {
  return item.match.some(m => route.path.startsWith(m))
}
</script>

<style scoped lang="scss">
.bottom-nav {
  display: flex;
  align-items: stretch;
  justify-content: space-around;
  min-height: 56px;
  height: calc(56px + env(safe-area-inset-bottom, 0px));
  padding-bottom: env(safe-area-inset-bottom, 0px);
  box-sizing: border-box;
  background: var(--bg-panel);
  border-top: 1px solid var(--border-color);
  flex-shrink: 0;
  z-index: 100;
}

.bottom-nav-item {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  flex: 1;
  gap: 2px;
  text-decoration: none;
  color: var(--text-muted);
  font-size: 11px;
  cursor: pointer;
  transition: color 0.2s;
  -webkit-tap-highlight-color: transparent;
  user-select: none;

  &.active,
  &:active {
    color: var(--accent);
  }
}

.bottom-nav-label {
  line-height: 1;
}
</style>

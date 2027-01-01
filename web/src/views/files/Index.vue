<template>
  <div class="files-page">
    <el-tabs v-model="activeTab" @tab-change="handleTabChange">
      <el-tab-pane label="文件下发" name="dispatch">
        <CachedRouterView v-if="activeTab ==='dispatch'" />
      </el-tab-pane>
      <el-tab-pane label="作业回收" name="collect">
        <CachedRouterView v-if="activeTab ==='collect'" />
      </el-tab-pane>
      <el-tab-pane label="回收记录" name="submissions">
        <CachedRouterView v-if="activeTab ==='submissions'" />
      </el-tab-pane>
      <el-tab-pane label="文件浏览" name="browse">
        <CachedRouterView v-if="activeTab ==='browse'" />
      </el-tab-pane>
      <el-tab-pane label="提交审批" name="pending">
        <CachedRouterView v-if="activeTab ==='pending'" />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'FileTransfer' })
import { ref, watch, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import CachedRouterView from '@/components/layout/CachedRouterView.vue'

const route = useRoute()
const router = useRouter()

const activeTab = ref('dispatch')

function getTabFromRoute(): string {
  const path = route.path
  if (path.includes('/collect')) return 'collect'
  if (path.includes('/submissions')) return 'submissions'
  if (path.includes('/browse')) return 'browse'
  if (path.includes('/pending')) return 'pending'
  return 'dispatch'
}

function handleTabChange(tab: string) {
  if (tab === 'dispatch') {
    router.push('/files/dispatch')
  } else if (tab === 'collect') {
    router.push('/files/collect')
  } else if (tab === 'submissions') {
    router.push('/files/submissions')
  } else if (tab === 'browse') {
    router.push('/files/browse')
  } else if (tab === 'pending') {
    router.push('/files/pending')
  }
}

watch(() => route.path, () => {
  activeTab.value = getTabFromRoute()
}, { immediate: true })

onMounted(() => {
  activeTab.value = getTabFromRoute()
})
</script>

<style scoped lang="scss">
.files-page {
  padding: 0;

  :deep(.el-tabs__header) {
    margin-bottom: 20px;
    padding: 0 20px;
    background: var(--bg-panel);
    border-bottom: 1px solid var(--border-color);
  }

  :deep(.el-tabs__content) {
    padding: 0 20px 20px;
  }

  :deep(.el-tab-pane) {
    min-height: calc(100vh - 180px);
  }

  @media (max-width: 900px) {
    :deep(.el-tabs__header) {
      margin-bottom: 12px;
      padding: 0 8px;
    }

    :deep(.el-tabs__content) {
      padding: 0 4px 12px;
    }

    :deep(.el-tabs__nav-scroll) {
      overflow-x: auto;
      -webkit-overflow-scrolling: touch;
    }

    :deep(.el-tabs__nav-wrap::after) {
      display: none;
    }
  }
}
</style>

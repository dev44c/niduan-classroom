<template>
  <div class="students-page">
    <div class="students-shell-head">
      <div class="students-shell-title">
        <h1>学生管理</h1>
        <span class="students-shell-sub">统一管理学生花名册、班级归属与批量导入导出</span>
      </div>
      <el-tabs v-model="activeTab" class="students-tabs" @tab-change="handleTabChange">
        <el-tab-pane label="学生名单" name="list" />
      </el-tabs>
    </div>

    <div class="students-shell-body">
      <CachedRouterView />
    </div>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'Students' })
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import CachedRouterView from '@/components/layout/CachedRouterView.vue'

const router = useRouter()
const activeTab = ref('list')

function handleTabChange() {
  router.push('/students/list')
}
</script>

<style scoped lang="scss">
.students-page {
  min-height: 100%;
  background: var(--canvas);
}

.students-shell-head {
  background: var(--surface);
  border-bottom: 1px solid var(--line);
  padding: 16px 24px 0;
}

.students-shell-title {
  display: flex;
  align-items: baseline;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 10px;

  h1 {
    margin: 0;
    font-size: 18px;
    font-weight: 700;
    color: var(--ink-900);
    letter-spacing: -0.01em;
  }
}

.students-shell-sub {
  font-size: 13px;
  color: var(--ink-400);
}

.students-tabs {
  :deep(.el-tabs__header) {
    margin: 0;
  }

  :deep(.el-tabs__nav-wrap::after) {
    display: none;
  }

  :deep(.el-tabs__item) {
    height: 40px;
    font-size: 14px;
    font-weight: 500;
  }
}

.students-shell-body {
  padding: 18px 24px 28px;
}

@media (max-width: 900px) {
  .students-shell-head {
    padding: 12px 12px 0;
  }

  .students-shell-sub {
    display: none;
  }

  .students-tabs :deep(.el-tabs__nav-scroll) {
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
  }

  .students-shell-body {
    padding: 12px 12px 20px;
  }
}
</style>

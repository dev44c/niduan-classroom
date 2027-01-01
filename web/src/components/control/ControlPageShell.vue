<template>
  <div class="control-shell">
    <div v-if="!hideHead" class="control-shell-head" :class="{ 'has-tabs': tabs && tabs.length > 0 }">
      <div class="control-shell-top">
        <div class="control-shell-title">
          <h1>{{ title }}</h1>
          <span v-if="subtitle" class="control-shell-sub">{{ subtitle }}</span>
        </div>
        <div v-if="$slots.actions" class="control-shell-actions">
          <slot name="actions" />
        </div>
      </div>

      <el-tabs
        v-if="tabs && tabs.length > 0"
        :model-value="activeTab"
        class="control-shell-tabs"
        @tab-change="(name: string | number) => emit('tab-change', String(name))"
      >
        <el-tab-pane
          v-for="tab in tabs"
          :key="tab.name"
          :label="tab.label"
          :name="tab.name"
        />
      </el-tabs>
    </div>

    <div class="control-shell-body" :class="{ 'is-flush': flush }">
      <slot />
    </div>
  </div>
</template>

<script setup lang="ts">
export interface ControlShellTab {
  name: string
  label: string
}

defineProps<{
  title: string
  subtitle?: string
  tabs?: ControlShellTab[]
  activeTab?: string
  flush?: boolean
  hideHead?: boolean
}>()

const emit = defineEmits<{
  (e: 'tab-change', tab: string): void
}>()
</script>

<style scoped lang="scss">
.control-shell {
  min-height: 100%;
  background: var(--canvas);
  display: flex;
  flex-direction: column;
}

.control-shell-head {
  background: var(--surface);
  border-bottom: 1px solid var(--line);
  padding: 16px 24px 14px;

  &.has-tabs {
    padding-bottom: 0;
  }
}

.control-shell-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
}

.control-shell-head.has-tabs .control-shell-top {
  margin-bottom: 8px;
}

.control-shell-title {
  display: flex;
  align-items: baseline;
  gap: 12px;
  flex-wrap: wrap;
  min-width: 0;

  h1 {
    margin: 0;
    font-size: 18px;
    font-weight: 700;
    color: var(--ink-900);
    letter-spacing: -0.01em;
    line-height: 1.3;
  }
}

.control-shell-sub {
  font-size: 13px;
  color: var(--ink-400);
  line-height: 1.4;
}

.control-shell-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  flex-shrink: 0;
}

.control-shell-tabs {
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

.control-shell-body {
  flex: 1;
  min-height: 0;
  padding: 18px 24px 28px;

  &.is-flush {
    padding: 16px 24px 24px;
  }
}

@media (max-width: 900px) {
  .control-shell-head {
    padding: 12px 12px 10px;

    &.has-tabs {
      padding-bottom: 0;
    }
  }

  .control-shell-sub {
    display: none;
  }

  .control-shell-tabs :deep(.el-tabs__nav-scroll) {
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
  }

  .control-shell-body,
  .control-shell-body.is-flush {
    padding: 12px 12px 20px;
  }
}
</style>

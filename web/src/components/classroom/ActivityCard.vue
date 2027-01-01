<template>
  <div
    class="act-card"
    :class="{ 'is-active': active }"
    @click="$emit('click')"
  >
    <div class="act-card-head">
      <div class="act-card-icon">
        <el-icon :size="22"><component :is="iconComponent" /></el-icon>
      </div>
      <div class="act-card-title-area">
        <div class="act-card-name">{{ name }}</div>
        <div class="act-card-desc">{{ description }}</div>
      </div>
    </div>

    <div v-if="lastSummary" class="act-card-last">
      <span class="last-label">上次</span>
      <span class="last-text" :title="lastSummary">{{ lastSummary }}</span>
    </div>
    <div v-else class="act-card-last is-empty">
      <span class="muted">尚无历史记录</span>
    </div>

    <div class="act-card-actions">
      <el-button
        type="primary"
        size="default"
        :icon="Plus"
        class="act-btn-main"
        @click.stop="$emit('click')"
      >
        {{ active ? '查看进行中' : `发起${name}` }}
      </el-button>
      <el-button
        v-if="quickActionLabel"
        size="default"
        :icon="RefreshRight"
        @click.stop="$emit('quickLaunch')"
      >
        {{ quickActionLabel }}
      </el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { Component } from 'vue'
import {
  Avatar, Lightning, DataAnalysis, Aim, EditPen, Plus, RefreshRight, Timer,
} from '@element-plus/icons-vue'

const props = defineProps<{
  type: 'rollcall' | 'quick_answer' | 'poll' | 'random_pick' | 'quick_quiz' | 'number_bomb'
  name: string
  description: string
  lastSummary?: string
  quickActionLabel?: string
  active?: boolean
}>()

defineEmits<{
  (e: 'click'): void
  (e: 'quickLaunch'): void
}>()

const iconMap: Record<string, Component> = {
  rollcall: Avatar,
  quick_answer: Lightning,
  poll: DataAnalysis,
  random_pick: Aim,
  quick_quiz: EditPen,
  number_bomb: Timer,
}

const iconComponent = computed(() => iconMap[props.type] || Avatar)
</script>

<style scoped>
.act-card {
  display: flex;
  flex-direction: column;
  gap: 14px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  padding: 18px;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease;
}

.act-card:hover {
  border-color: var(--brand);
}

.act-card.is-active {
  border-color: var(--good);
}

.act-card-head {
  display: flex;
  gap: 12px;
  align-items: flex-start;
}

.act-card-icon {
  flex-shrink: 0;
  width: 44px;
  height: 44px;
  border-radius: 10px;
  background: var(--brand-soft);
  color: var(--brand);
  display: flex;
  align-items: center;
  justify-content: center;
}

.act-card-title-area {
  flex: 1;
  min-width: 0;
}

.act-card-name {
  font-size: 16px;
  font-weight: 700;
  color: var(--ink-900);
  line-height: 1.3;
}

.act-card-desc {
  font-size: 12px;
  color: var(--ink-500);
  margin-top: 4px;
  line-height: 1.4;
}

.act-card-last {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  padding: 7px 10px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 8px;
  min-height: 34px;
}

.act-card-last.is-empty {
  color: var(--ink-400);
}

.last-label {
  flex-shrink: 0;
  color: var(--ink-500);
  padding: 1px 6px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 4px;
  font-size: 11px;
}

.last-text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  color: var(--ink-700);
}

.act-card-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: auto;
}

.act-btn-main {
  flex: 1;
}

.muted {
  color: var(--ink-400);
}
</style>

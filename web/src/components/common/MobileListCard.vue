<template>
  <div class="mobile-card" :class="{ selected, clickable }" @click="$emit('click', $event)">
    <div v-if="$slots.checkbox || selectable" class="mobile-card-check" @click.stop>
      <el-checkbox
        v-if="selectable"
        :model-value="selected"
        @change="(val: boolean) => $emit('update:selected', val)"
      />
      <slot v-else name="checkbox" />
    </div>

    <div class="mobile-card-body">
      <div class="mobile-card-header">
        <div class="mobile-card-title">
          <slot name="title" />
        </div>
        <div v-if="$slots.status" class="mobile-card-status">
          <slot name="status" />
        </div>
      </div>

      <div v-if="$slots.meta" class="mobile-card-meta">
        <slot name="meta" />
      </div>

      <div v-if="$slots.extra" class="mobile-card-extra">
        <slot name="extra" />
      </div>
    </div>

    <div v-if="$slots.actions" class="mobile-card-actions" @click.stop>
      <slot name="actions" />
    </div>
  </div>
</template>

<script setup lang="ts">
defineProps<{
  selected?: boolean
  selectable?: boolean
  clickable?: boolean
}>()

defineEmits<{
  (e: 'click', event: MouseEvent): void
  (e: 'update:selected', val: boolean): void
}>()
</script>

<style scoped lang="scss">
.mobile-card {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px;
  background: var(--bg-panel);
  border: 1px solid var(--border-color);
  border-radius: 10px;
  transition: background 0.2s, border-color 0.2s;

  &.clickable {
    cursor: pointer;

    &:active {
      background: var(--bg-hover);
    }
  }

  &.selected {
    border-color: var(--accent);
    background: rgba(76, 201, 240, 0.04);
  }

  & + & {
    margin-top: 8px;
  }
}

.mobile-card-check {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  padding-top: 2px;
}

.mobile-card-body {
  flex: 1;
  min-width: 0;
}

.mobile-card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.mobile-card-title {
  font-size: 14px;
  font-weight: 500;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mobile-card-status {
  flex-shrink: 0;
}

.mobile-card-meta {
  margin-top: 4px;
  font-size: 12px;
  color: var(--text-muted);
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
}

.mobile-card-extra {
  margin-top: 8px;
}

.mobile-card-actions {
  flex-shrink: 0;
  display: flex;
  align-items: center;
}
</style>

<template>
  <div class="ui-seg" :class="{ 'ui-seg--sm': size === 'sm' }">
    <button v-for="o in options" :key="o.value"
            :data-tab="o.value"
            :class="{ active: o.value === modelValue }"
            @click="emit('update:modelValue', o.value)">
      <UiIcon v-if="o.icon" :name="o.icon" :size="14" />{{ o.label }}
    </button>
  </div>
</template>
<script setup lang="ts">
import UiIcon from './UiIcon.vue'
defineProps<{ modelValue: string; options: { label: string; value: string; icon?: string }[]; size?: 'md'|'sm' }>()
const emit = defineEmits<{ (e: 'update:modelValue', v: string): void }>()
</script>
<style scoped>
.ui-seg{display:inline-flex;max-width:100%;overflow-x:auto;-webkit-overflow-scrolling:touch;background:var(--surface-2);border:1px solid var(--line);border-radius:10px;padding:3px;gap:2px}
.ui-seg button{border:0;background:transparent;cursor:pointer;font:inherit;font-size:13px;font-weight:600;color:var(--ink-500);padding:7px 15px;border-radius:7px;transition:all .18s var(--ease);display:inline-flex;align-items:center;gap:6px;white-space:nowrap;flex-shrink:0}
.ui-seg button.active{background:var(--surface);color:var(--brand);box-shadow:var(--e1)}
.ui-seg button:not(.active):hover{color:var(--ink-700)}
.ui-seg--sm{border-radius:8px;padding:2px}
.ui-seg--sm button{font-size:12px;padding:5px 11px;border-radius:6px}
</style>

<template>
  <div class="ui-vt">
    <button :class="{ active: modelValue === 'grid' }" @click="emit('update:modelValue','grid')" title="网格"><UiIcon name="grid" :size="15" /></button>
    <button :class="{ active: modelValue === 'list' }" @click="emit('update:modelValue','list')" title="列表"><UiIcon name="list" :size="15" /></button>
  </div>
</template>
<script setup lang="ts">
import UiIcon from './UiIcon.vue'
defineProps<{ modelValue: 'grid'|'list' }>()
const emit = defineEmits<{ (e: 'update:modelValue', v: 'grid'|'list'): void }>()
</script>
<style scoped>
.ui-vt{display:inline-flex;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.ui-vt button{border:0;background:var(--surface);color:var(--ink-500);padding:7px 11px;cursor:pointer;display:grid;place-items:center}
.ui-vt button.active{background:var(--brand-soft);color:var(--brand-ink)}
.ui-vt button:first-child{border-right:1px solid var(--line)}
</style>

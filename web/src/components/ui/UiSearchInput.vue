<template>
  <div class="ui-search" :class="{ 'is-disabled': disabled }">
    <UiIcon name="search" :size="15" />
    <input :value="modelValue" :placeholder="placeholder || '搜索'" :disabled="disabled"
           @input="onInput" @keyup.enter="emit('enter')" />
  </div>
</template>
<script setup lang="ts">
import UiIcon from './UiIcon.vue'
const props = defineProps<{ modelValue: string; placeholder?: string; disabled?: boolean; modelModifiers?: { trim?: boolean } }>()
const emit = defineEmits<{ (e: 'update:modelValue', v: string): void; (e: 'enter'): void }>()
function onInput(e: Event) {
  const val = (e.target as HTMLInputElement).value
  emit('update:modelValue', props.modelModifiers?.trim ? val.trim() : val)
}
</script>
<style scoped>
.ui-search{display:inline-flex;align-items:center;gap:6px;height:34px;padding:0 12px;background:var(--surface-2);border:1px solid var(--line);border-radius:8px;color:var(--ink-400)}
.ui-search input{border:0;background:transparent;outline:none;font:inherit;font-size:13px;color:var(--ink-900);width:200px}
.ui-search input::placeholder{color:var(--ink-400)}
.ui-search.is-disabled{opacity:.55;cursor:not-allowed}
.ui-search.is-disabled input{cursor:not-allowed}
</style>

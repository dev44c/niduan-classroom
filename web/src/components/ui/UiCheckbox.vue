<template>
  <label class="ui-chk">
    <input type="checkbox" :checked="modelValue" @change="emit('update:modelValue', ($event.target as HTMLInputElement).checked)" />
    <span class="box"><UiIcon v-if="modelValue" name="check" :size="11" /></span>
    <slot />
  </label>
</template>
<script setup lang="ts">
import UiIcon from './UiIcon.vue'
defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{ (e: 'update:modelValue', v: boolean): void }>()
</script>
<style scoped>
.ui-chk{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;color:var(--ink-500);cursor:pointer;user-select:none}
.ui-chk input{display:none}
.ui-chk .box{width:16px;height:16px;border:1.5px solid var(--ink-300);border-radius:5px;display:grid;place-items:center;color:#fff;transition:all .15s}
.ui-chk input:checked+.box{background:var(--brand);border-color:var(--brand)}
</style>

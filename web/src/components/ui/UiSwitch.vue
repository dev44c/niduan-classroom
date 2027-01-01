<template>
  <div class="ui-sw" :class="[{ on: modelValue }, tone === 'brand' && 'tone-brand']"
       role="switch" :aria-checked="modelValue" @click="emit('update:modelValue', !modelValue)" />
</template>
<script setup lang="ts">
withDefaults(defineProps<{ modelValue: boolean; tone?: 'brand'|'good' }>(), { tone: 'good' })
const emit = defineEmits<{ (e: 'update:modelValue', v: boolean): void }>()
</script>
<style scoped>
.ui-sw{width:38px;height:21px;border-radius:999px;background:var(--ink-300);position:relative;cursor:pointer;transition:background .18s;flex:none}
.ui-sw::after{content:"";position:absolute;top:2px;left:2px;width:17px;height:17px;border-radius:50%;background:#fff;box-shadow:0 1px 2px rgba(0,0,0,.2);transition:transform .18s var(--ease)}
.ui-sw.on{background:var(--good)}
.ui-sw.on.tone-brand{background:var(--brand)}
.ui-sw.on::after{transform:translateX(17px)}
</style>

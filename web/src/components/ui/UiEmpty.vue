<template>
  <div class="ui-empty">
    <el-empty :description="description"><slot /></el-empty>
  </div>
</template>
<script setup lang="ts">
defineProps<{ description?: string }>()
</script>
<style scoped>
.ui-empty{padding:24px 0 40px}
</style>

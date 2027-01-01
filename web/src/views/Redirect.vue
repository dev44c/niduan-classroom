<template>
  <!-- 中转空白页：用于「刷新标签页」时跳到这里再 replace 回原路由，强制目标组件重新挂载 -->
  <div class="redirect-blank" />
</template>

<script setup lang="ts">
import { useRoute, useRouter } from 'vue-router'

const route = useRoute()
const router = useRouter()

// 进入 /redirect/<原 fullPath> → 去掉前缀后立刻 replace 回去
const target = route.fullPath.replace(/^\/redirect/, '') || '/dashboard'
router.replace(target)
</script>

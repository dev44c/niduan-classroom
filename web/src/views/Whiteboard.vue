<script setup lang="ts">
import { computed } from 'vue'
import { useAuthStore } from '@/stores/auth'
import { useLicenseStore } from '@/stores/license'
import CloudWhiteboard from '@/components/whiteboard/CloudWhiteboard.vue'

const auth = useAuthStore()
const license = useLicenseStore()
const allowed = computed(() => auth.isLoggedIn && license.hasFeature('whiteboard') && auth.hasFeature('whiteboard'))
</script>

<template>
  <div class="whiteboard-page">
    <CloudWhiteboard v-if="allowed" :key="auth.username" />
    <el-empty v-else description="当前账号无白板使用权限" />
  </div>
</template>

<style scoped>
.whiteboard-page {
  width: 100%;
  height: 100%;
  min-height: 440px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}
</style>

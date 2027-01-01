<template>
  <el-config-provider :locale="zhCn">
    <NavProgressBar />
    <router-view />
  </el-config-provider>
</template>

<script setup lang="ts">
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import NavProgressBar from '@/components/common/NavProgressBar.vue'
</script>

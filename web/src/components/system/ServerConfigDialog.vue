<template>
  <el-dialog v-model="innerVisible" title="服务器配置" width="920px" top="6vh"
             :close-on-click-modal="false" append-to-body>
    <el-tabs v-model="activeTab">
      <el-tab-pane label="常规" name="general">
        <GeneralSection v-if="activeTab === 'general'" />
      </el-tab-pane>
      <el-tab-pane label="认证策略" name="auth">
        <AuthPolicySection v-if="activeTab === 'auth'" />
      </el-tab-pane>
      <el-tab-pane label="基础设施" name="infra">
        <InfraSection v-if="activeTab === 'infra'" />
      </el-tab-pane>
      <el-tab-pane label="危险操作" name="secrets">
        <SecretsSection v-if="activeTab === 'secrets'" />
      </el-tab-pane>
    </el-tabs>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import GeneralSection from './config-sections/GeneralSection.vue'
import AuthPolicySection from './config-sections/AuthPolicySection.vue'
import InfraSection from './config-sections/InfraSection.vue'
import SecretsSection from './config-sections/SecretsSection.vue'

const props = defineProps<{ visible: boolean }>()
const emit = defineEmits<{ (e: 'update:visible', v: boolean): void }>()
const innerVisible = computed({
  get: () => props.visible,
  set: (v) => emit('update:visible', v),
})
const activeTab = ref('general')
</script>

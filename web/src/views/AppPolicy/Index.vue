<template>
  <div class="app-policy-shell">
    <ControlPageShell
      title="应用管控"
      subtitle="按全部设备、分组或单台设备管理软件黑白名单、窗口关键词与进程守护，修改后自动通知客户端同步"
      :tabs="tabs"
      :active-tab="activeTab"
      @tab-change="handleTabChange"
    >
      <CachedRouterView />
    </ControlPageShell>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'AppPolicy' })
import { ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import ControlPageShell, { type ControlShellTab } from '@/components/control/ControlPageShell.vue'
import CachedRouterView from '@/components/layout/CachedRouterView.vue'

const route = useRoute()
const router = useRouter()

const tabs: ControlShellTab[] = [
  { name: 'scope', label: '管控规则' },
  { name: 'rules', label: '守护与同步' },
  { name: 'templates', label: '策略模板' },
  { name: 'schedules', label: '定时计划' },
  { name: 'logs', label: '拦截日志' },
  { name: 'processes', label: '实时进程' },
]

const tabMap: Record<string, string> = {
  AppPolicyScope: 'scope',
  AppPolicyRules: 'rules',
  AppPolicyTemplates: 'templates',
  AppPolicySchedules: 'schedules',
  AppPolicyLogs: 'logs',
  AppPolicyProcesses: 'processes',
}

const routeMap: Record<string, string> = {
  scope: 'AppPolicyScope',
  rules: 'AppPolicyRules',
  templates: 'AppPolicyTemplates',
  schedules: 'AppPolicySchedules',
  logs: 'AppPolicyLogs',
  processes: 'AppPolicyProcesses',
}

const activeTab = ref(tabMap[route.name as string] || 'scope')

watch(
  () => route.name,
  (name) => {
    activeTab.value = tabMap[name as string] || 'scope'
  },
)

function handleTabChange(tab: string) {
  const name = routeMap[tab]
  if (name && name !== route.name) {
    router.push({ name })
  }
}
</script>

<style scoped lang="scss">
.app-policy-shell {
  margin: -20px;
  min-height: calc(100% + 40px);
}

@media (max-width: 900px) {
  .app-policy-shell {
    margin: -10px -8px;
    min-height: calc(100% + 20px);
  }
}
</style>

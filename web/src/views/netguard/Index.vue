<template>
  <div class="netguard-shell">
    <ControlPageShell
      title="网络管控"
      subtitle="按全部设备、分组或单台设备配置上网拦截、放行白名单与内容扫描，修改后自动通知客户端同步"
      :tabs="tabs"
      :active-tab="activeTab"
      @tab-change="handleTabChange"
    >
      <CachedRouterView />
    </ControlPageShell>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'NetGuard' })
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import CachedRouterView from '@/components/layout/CachedRouterView.vue'
import ControlPageShell, { type ControlShellTab } from '@/components/control/ControlPageShell.vue'
import { useLicenseStore } from '@/stores/license'

const route = useRoute()
const router = useRouter()
const lic = useLicenseStore()

const tabMap: Record<string, string> = {
  NgScope: 'scope',
  NgControl: 'control',
  NgStats: 'stats',
  NgDiagnostics: 'diagnostics',
}
const routeMap: Record<string, string> = {
  scope: 'NgScope',
  control: 'NgControl',
  stats: 'NgStats',
  diagnostics: 'NgDiagnostics',
}

const tabs = computed<ControlShellTab[]>(() => {
  const list: ControlShellTab[] = [
    { name: 'scope', label: '管控规则' },
    { name: 'control', label: '全局设置与场景' },
  ]
  if (lic.hasFeature('netguard')) {
    list.push({ name: 'stats', label: '数据统计' })
  }
  list.push({ name: 'diagnostics', label: '客户端诊断' })
  return list
})

const activeTab = ref(tabMap[route.name as string] || 'scope')

watch(() => route.name, (name) => {
  activeTab.value = tabMap[name as string] || 'scope'
})

function handleTabChange(tab: string) {
  const name = routeMap[tab]
  if (name && name !== route.name) {
    router.push({ name })
  }
}
</script>

<style scoped lang="scss">
.netguard-shell {
  margin: -20px;
  min-height: calc(100% + 40px);
}

@media (max-width: 900px) {
  .netguard-shell {
    margin: -10px -8px;
    min-height: calc(100% + 20px);
  }
}
</style>

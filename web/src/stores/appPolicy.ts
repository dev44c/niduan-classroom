// 应用管控三层规则状态（v68）。承载当前选中作用域、该作用域规则列表、有效规则预演。
import { defineStore } from 'pinia'
import { ref } from 'vue'
import { createLatestRequest } from '@/utils/latestRequest'
import {
  listAppPolicies,
  createAppPolicy,
  updateAppPolicy,
  deleteAppPolicy,
  setAppPolicyEnable,
  getAppPolicyEnableOverrides,
  resetAppPolicyEnableOverrides,
  getEffectiveAppPolicy,
  type AppPolicyRule,
  type AppPolicyLayer,
  type EffectiveAppPolicyConfig,
  type AppPolicyEnableOverridesResponse,
} from '@/api/classroom'

export interface AppPolicyScope {
  layer: AppPolicyLayer
  targetId: string
  label: string
}

export const useAppPolicyStore = defineStore('appPolicy', () => {
  const scope = ref<AppPolicyScope>({ layer: 'global', targetId: '', label: '全部设备（默认）' })
  const rules = ref<AppPolicyRule[]>([])
  const loading = ref(false)
  const effective = ref<EffectiveAppPolicyConfig | null>(null)
  const effectiveLoading = ref(false)
  const enableInfo = ref<AppPolicyEnableOverridesResponse>({
    ok: true,
    global: { blacklist_enabled: true, whitelist_enabled: false },
    overrides: [],
    effective_by_device: {},
  })

  const rulesGuard = createLatestRequest()
  const effectiveGuard = createLatestRequest()

  function setScope(s: AppPolicyScope) {
    scope.value = s
  }

  async function loadEnableOverrides() {
    try {
      enableInfo.value = await getAppPolicyEnableOverrides()
    } catch {
      // ignore transient errors
    }
  }

  async function loadRules() {
    const token = rulesGuard.next()
    loading.value = true
    try {
      const res = await listAppPolicies(scope.value.layer, scope.value.targetId)
      if (!rulesGuard.isCurrent(token)) return
      rules.value = res.rules || []
    } finally {
      if (rulesGuard.isCurrent(token)) loading.value = false
    }
  }

  async function addRule(data: Parameters<typeof createAppPolicy>[0]) {
    await createAppPolicy(data)
    await loadRules()
  }

  async function editRule(ruleId: number, data: Parameters<typeof updateAppPolicy>[1]) {
    await updateAppPolicy(ruleId, data)
    await loadRules()
  }

  async function removeRule(ruleId: number) {
    await deleteAppPolicy(ruleId)
    await loadRules()
  }

  async function setEnable(patch: {
    layer?: AppPolicyLayer
    target_id?: string
    blacklist_enabled?: boolean | null
    whitelist_enabled?: boolean | null
  }) {
    await setAppPolicyEnable({
      layer: patch.layer ?? scope.value.layer,
      target_id: patch.target_id ?? scope.value.targetId,
      ...('blacklist_enabled' in patch ? { blacklist_enabled: patch.blacklist_enabled } : {}),
      ...('whitelist_enabled' in patch ? { whitelist_enabled: patch.whitelist_enabled } : {}),
    })
    await loadEnableOverrides()
  }

  async function resetOverrides(payload: Parameters<typeof resetAppPolicyEnableOverrides>[0] = {}) {
    const res = await resetAppPolicyEnableOverrides(payload)
    await loadEnableOverrides()
    return res
  }

  async function loadEffective(deviceId: string) {
    const token = effectiveGuard.next()
    effectiveLoading.value = true
    try {
      const res = await getEffectiveAppPolicy(deviceId)
      if (!effectiveGuard.isCurrent(token)) return
      effective.value = res.config
    } finally {
      if (effectiveGuard.isCurrent(token)) effectiveLoading.value = false
    }
  }

  return {
    scope, rules, loading, effective, effectiveLoading, enableInfo,
    setScope, loadEnableOverrides, loadRules, addRule, editRule, removeRule, setEnable, resetOverrides, loadEffective,
  }
})

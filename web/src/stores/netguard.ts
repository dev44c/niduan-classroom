/**
 * NetGuard v2 状态 store(Pinia)
 */
import { defineStore } from 'pinia'
import { ref } from 'vue'
import { createLatestRequest } from '@/utils/latestRequest'
import {
  listBlockRules, listAllowRules, listScanRules, listKeywords, getSettings,
  type RuleRow, type KeywordRow, type SettingsData,
} from '@/api/netguard'

export const useNetGuardStore = defineStore('netguard', () => {
  const blockRules = ref<RuleRow[]>([])
  const allowRules = ref<RuleRow[]>([])
  const scanRules = ref<RuleRow[]>([])
  const keywords = ref<KeywordRow[]>([])
  const settings = ref<SettingsData>({
    block_action: 'show_page',
    block_redirect_url: '',
    block_custom_html: '',
    wfp_enabled: true,
    scan_all: false,
    rules_version: '0',
  })
  const loading = ref(false)

  // 兼容 Dashboard.vue 旧代码的字段名
  const rules = blockRules
  const whitelist = allowRules
  const strategyGroups = ref<unknown[]>([])
  const schedules = ref<unknown[]>([])
  const blockAction = ref({ action: 'show_page', redirect_url: '' })

  const blockRulesGuard = createLatestRequest()
  const allowRulesGuard = createLatestRequest()
  const scanRulesGuard = createLatestRequest()
  const keywordsGuard = createLatestRequest()
  const settingsGuard = createLatestRequest()
  const allGuard = createLatestRequest()

  async function fetchBlockRules(layer?: string, target_id?: string) {
    const token = blockRulesGuard.next()
    const res: any = await listBlockRules({ layer: layer as any, target_id })
    if (!blockRulesGuard.isCurrent(token)) return
    if (res.ok) blockRules.value = res.rules
  }
  async function fetchAllowRules(layer?: string, target_id?: string) {
    const token = allowRulesGuard.next()
    const res: any = await listAllowRules({ layer: layer as any, target_id })
    if (!allowRulesGuard.isCurrent(token)) return
    if (res.ok) allowRules.value = res.rules
  }
  async function fetchScanRules(layer?: string, target_id?: string) {
    const token = scanRulesGuard.next()
    const res: any = await listScanRules({ layer: layer as any, target_id })
    if (!scanRulesGuard.isCurrent(token)) return
    if (res.ok) scanRules.value = res.rules
  }
  async function fetchKeywords(layer?: string, target_id?: string) {
    const token = keywordsGuard.next()
    const res: any = await listKeywords({ layer: layer as any, target_id })
    if (!keywordsGuard.isCurrent(token)) return
    if (res.ok) keywords.value = res.rules
  }
  async function fetchSettings() {
    const token = settingsGuard.next()
    const res: any = await getSettings()
    if (!settingsGuard.isCurrent(token)) return
    if (res.ok) {
      settings.value = {
        block_action: res.block_action,
        block_redirect_url: res.block_redirect_url,
        block_custom_html: res.block_custom_html ?? '',
        wfp_enabled: res.wfp_enabled,
        scan_all: res.scan_all ?? false,
        rules_version: res.rules_version,
      }
      blockAction.value = { action: res.block_action, redirect_url: res.block_redirect_url }
    }
  }

  async function fetchAll() {
    const token = allGuard.next()
    loading.value = true
    try {
      await Promise.all([
        fetchBlockRules(), fetchAllowRules(), fetchScanRules(), fetchKeywords(), fetchSettings(),
      ])
    } finally {
      if (allGuard.isCurrent(token)) loading.value = false
    }
  }

  return {
    blockRules, allowRules, scanRules, keywords, settings, loading,
    rules, whitelist, strategyGroups, schedules, blockAction,
    fetchBlockRules, fetchAllowRules, fetchScanRules, fetchKeywords, fetchSettings, fetchAll,
  }
})

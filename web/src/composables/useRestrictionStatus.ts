import { computed, ref, type Ref } from 'vue'
import { getRestrictions, type RestrictionsMap } from '@/api/sysctl'

export const restrictionItems: { key: keyof RestrictionsMap; label: string }[] = [
  { key: 'usb', label: 'USB 存储设备' },
  { key: 'dvd', label: 'DVD/光驱' },
  { key: 'printer', label: '打印机' },
  { key: 'taskmgr', label: '任务管理器' },
  { key: 'ctrl_alt_del', label: 'Ctrl+Alt+Del' },
]

export function useRestrictionStatus(targetIds: Ref<string[]>) {
  const states = ref<Record<string, RestrictionsMap>>({})
  const loading = ref(false)
  let generation = 0

  const items = computed(() => restrictionItems.map(item => {
    const ids = targetIds.value
    const enabled = ids.filter(id => states.value[id]?.[item.key] === true).length
    const known = ids.filter(id => typeof states.value[id]?.[item.key] === 'boolean').length
    return {
      ...item,
      text: known === 0 ? '—' : enabled === 0 ? '未锁'
        : enabled === known ? `${enabled} 台已启用` : `${enabled}/${known} 台已启用`,
      tagType: enabled === 0 ? 'info' as const : enabled === known ? 'success' as const : 'warning' as const,
    }
  }))

  function invalidate() {
    generation++
    states.value = {}
    loading.value = false
  }

  async function refresh() {
    const current = ++generation
    const ids = [...targetIds.value]
    states.value = {}
    if (!ids.length) { loading.value = false; return }
    loading.value = true
    try {
      const res = await getRestrictions(ids)
      if (current !== generation || ids.join('\0') !== targetIds.value.join('\0')) return
      if (res.ok) {
        const next: Record<string, RestrictionsMap> = {}
        for (const id of ids) {
          const result = res.results?.[id]
          if (result?.ok && result.restrictions) next[id] = result.restrictions
        }
        states.value = next
      }
    } catch { /* Unreachable devices remain unknown. */ }
    finally { if (current === generation) loading.value = false }
  }

  return { items, loading, refresh, invalidate }
}

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import * as api from '@/api/groups'
import type { GroupItem } from '@/api/groups'
import { createOnDemandRefresh } from '@/utils/onDemandRefresh'
import { createLatestRequest } from '@/utils/latestRequest'

export const useGroupsStore = defineStore('groups', () => {
  const groups = ref<GroupItem[]>([])
  const loading = ref(false)
  const groupsGuard = createLatestRequest()

  const groupOptions = computed(() => groups.value.map(g => ({ label: g.name, value: g.id })))

  async function fetchGroups() {
    const token = groupsGuard.next()
    loading.value = true
    try {
      const res = await api.getGroups()
      if (!groupsGuard.isCurrent(token)) return
      if (res.ok) {
        groups.value = res.groups
      }
    } finally {
      if (groupsGuard.isCurrent(token)) {
        loading.value = false
      }
    }
  }

  const refreshGroups = createOnDemandRefresh(() => fetchGroups(), { freshMs: 2500 })

  return {
    groups,
    loading,
    groupOptions,
    fetchGroups,
    refreshGroups
  }
})

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

/**
 * Community Edition feature store.
 * All included Community Edition capabilities are enabled without a license file.
 */
export const COMMUNITY_FEATURES = [
  'netguard',
  'classroom.lock',
  'classroom.process',
  'classroom.checkin',
  'screenbroadcast',
  'screenwatch',
  'remotedesktop',
  'filemanager',
  'filetransfer',
  'announce',
  'message',
  'rollcall',
  'sysctl',
  'whiteboard',
] as const

export const useLicenseStore = defineStore('license', () => {
  const features = ref<Set<string>>(new Set(COMMUNITY_FEATURES))
  const loaded = ref(true)
  const maintenanceMode = ref(false)
  const canReplaceLicense = ref(false)
  const licenseStatus = ref('community')

  const pendingHasPending = ref(false)
  const pendingRevision = ref(0)
  const localRevision = ref(0)
  const pendingStagedAt = ref<number | null>(null)
  const pendingLicenseInfo = ref<null>(null)
  const pendingLastPullError = ref<string | null>(null)
  const pendingLoaded = ref(true)
  const pendingNoticeDismissed = ref(false)
  const licensePendingActive = computed(() => false)

  async function load(): Promise<void> {
    loaded.value = true
  }

  function ensureFresh(_maxAgeMs = 60_000): Promise<void> {
    return Promise.resolve()
  }

  function hasFeature(key?: string | null): boolean {
    if (!key) return true
    return features.value.has(key)
  }

  function hasAnyFeature(...keys: string[]): boolean {
    return keys.some((k) => hasFeature(k))
  }

  async function refreshPendingState(): Promise<void> {
    pendingLoaded.value = true
  }

  function markNoticeDismissed() {
    pendingNoticeDismissed.value = true
  }

  function startPendingPolling() {}
  function stopPendingPolling() {}

  function reset() {
    features.value = new Set(COMMUNITY_FEATURES)
    loaded.value = true
  }

  return {
    features,
    loaded,
    maintenanceMode,
    canReplaceLicense,
    licenseStatus,
    load,
    ensureFresh,
    hasFeature,
    hasAnyFeature,
    reset,
    pendingHasPending,
    pendingRevision,
    localRevision,
    pendingStagedAt,
    pendingLicenseInfo,
    pendingLastPullError,
    pendingLoaded,
    pendingNoticeDismissed,
    licensePendingActive,
    refreshPendingState,
    markNoticeDismissed,
    startPendingPolling,
    stopPendingPolling,
  }
})

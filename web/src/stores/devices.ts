import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import * as api from '@/api/devices'
import { getActiveSession } from '@/api/classSession'
import { createOnDemandRefresh } from '@/utils/onDemandRefresh'
import { createLatestRequest } from '@/utils/latestRequest'

export interface Device {
  id: string
  name: string
  ip: string
  status: string
  last_seen: string | null
  created_at: string
  group_id: number | null
  group_name: string
  os_info: string
  online: boolean
  battery_has?: boolean
  battery_percent?: number
  battery_plugged?: boolean
  last_status?: Record<string, unknown> | null
  last_status_module?: string
  last_status_at?: string | null
  bound_student_name?: string
  bound_student_id?: string
  lock_screen?: boolean
  input_lock?: boolean
  desktop_lock?: boolean
  hotkey_block?: boolean
  in_exam?: boolean
  foreground_app?: string
  foreground_title?: string
  foreground_at?: string | null
  headless?: boolean  // 无人登录(登录屏)的 headless 客户端：仅看屏/远程控制可用
  message_open_windows?: number  // 学生端仍打开的教师消息窗口数（>0 时右键可远程关闭）
  is_bigscreen?: boolean  // 教室大屏：全选默认排除(偏好可改)，单击显式选择恒可用
  webview2_available?: boolean | null
  webview2_version?: string
  ui_mode?: string
  ui_fallback_reason?: string
}

export const useDevicesStore = defineStore('devices', () => {
  const devices = ref<Device[]>([])
  const loading = ref(false)
  const selectedIds = ref<string[]>([])

  // 教师偏好：批量选择(全选/选在线/选已签到)是否包含大屏。服务端持久化。
  const bigscreenDefaultInclude = ref(false)

  const checkinSessionActive = ref(false)
  const checkinSessionId = ref<number | null>(null)
  const checkinForceActive = ref(false)
  const checkinForceExemptIds = ref<string[]>([])
  const checkedInDeviceIds = ref<string[]>([])
  // device_id → 签到时间(ISO 字符串, 来自 session_bindings.bound_at)，用于「签到时间」排序
  const checkedInBoundAt = ref<Record<string, string>>({})

  const onlineCount = computed(() => devices.value.filter(d => d.online).length)
  const totalCount = computed(() => devices.value.length)
  const onlineDevices = computed(() => devices.value.filter(d => d.online))

  // 用于列表/网格展示：在线优先，其次按名称
  // 服务端 ORDER BY d.status 来自 DB 的持久列，与 WS hub 维护的"实时在线"会偏离；
  // 前端按 device.online（实时值）兜底排序，避免连接抖动后顺序错乱。
  const sortedDevices = computed(() =>
    devices.value.slice().sort((a, b) => {
      if (a.online !== b.online) return a.online ? -1 : 1
      // 数字感知的自然排序：A1 < A2 < … < A9 < A10（而非字符串序 A1,A10,A2）
      return (a.name || a.id).localeCompare(b.name || b.id, undefined, { numeric: true, sensitivity: 'base' })
    })
  )

  const selectedDevices = computed(() =>
    devices.value.filter(d => selectedIds.value.includes(d.id))
  )

  const checkedInDeviceIdSet = computed(() => new Set(checkedInDeviceIds.value))

  const bigscreenDevices = computed(() => devices.value.filter(d => d.is_bigscreen))
  // Set 身份按成员 memoize:Sidebar 每 10s 整体替换 devices,若每轮都返回新 Set,
  // 所有依赖本集合的下游 computed(如 SystemRestore 表格排序)会随轮询空转重渲染。
  let _bigscreenKey: string | null = null
  let _bigscreenSet = new Set<string>()
  const bigscreenIdSet = computed(() => {
    const ids = bigscreenDevices.value.map(d => d.id).sort()
    const key = ids.join('\0')
    if (key !== _bigscreenKey) {
      _bigscreenKey = key
      _bigscreenSet = new Set(ids)
    }
    return _bigscreenSet
  })

  function _bulkSelectable(d: Device): boolean {
    return bigscreenDefaultInclude.value || !d.is_bigscreen
  }

  const devicesGuard = createLatestRequest()
  const checkinGuard = createLatestRequest()

  async function fetchDevices() {
    const token = devicesGuard.next()
    loading.value = true
    try {
      const res = await api.getDevices()
      if (!devicesGuard.isCurrent(token)) return
      if (res.ok) {
        devices.value = res.devices as unknown as Device[]
      }
    } finally {
      if (devicesGuard.isCurrent(token)) {
        loading.value = false
      }
    }
  }

  const refreshDevices = createOnDemandRefresh(() => fetchDevices(), { freshMs: 2500 })

  async function refreshCheckinSession() {
    const token = checkinGuard.next()
    try {
      const res: any = await getActiveSession()
      if (!checkinGuard.isCurrent(token)) return
      if (res && res.ok && res.active) {
        checkinSessionActive.value = true
        checkinSessionId.value = Number(res.session?.id || 0) || null
        checkinForceActive.value = Boolean(Number(res.session?.force_checkin || 0) || Number(res.session?.checkout_force || 0))
        try {
          const parsedExempt = JSON.parse(res.session?.force_exempt_device_ids_json || '[]')
          checkinForceExemptIds.value = Array.isArray(parsedExempt) ? parsedExempt.map(String) : []
        } catch {
          checkinForceExemptIds.value = []
        }
        const bindings = (res.active_bindings || res.bindings || []) as Array<{ device_id?: string; unbound_at?: string; bound_at?: string }>
        const ids: string[] = []
        const boundAt: Record<string, string> = {}
        for (const b of bindings) {
          if (b && b.device_id && !b.unbound_at) {
            const did = String(b.device_id)
            ids.push(did)
            boundAt[did] = String(b.bound_at || '')
          }
        }
        checkedInDeviceIds.value = ids
        checkedInBoundAt.value = boundAt
      } else {
        checkinSessionActive.value = false
        checkinSessionId.value = null
        checkinForceActive.value = false
        checkinForceExemptIds.value = []
        checkedInDeviceIds.value = []
        checkedInBoundAt.value = {}
      }
    } catch {
      if (!checkinGuard.isCurrent(token)) return
      checkinSessionActive.value = false
      checkinSessionId.value = null
      checkinForceActive.value = false
      checkinForceExemptIds.value = []
      checkedInDeviceIds.value = []
      checkedInBoundAt.value = {}
    }
  }

  async function loadBigscreenPref() {
    bigscreenDefaultInclude.value = false
  }

  async function setBigscreenDefaultInclude(v: boolean) {
    bigscreenDefaultInclude.value = Boolean(v)
  }

  function selectAll() {
    selectedIds.value = devices.value.filter(_bulkSelectable).map(d => d.id)
  }

  function selectNone() {
    selectedIds.value = []
  }

  function selectOnline() {
    selectedIds.value = devices.value.filter(d => d.online && _bulkSelectable(d)).map(d => d.id)
  }

  function selectCheckedIn() {
    const idSet = checkedInDeviceIdSet.value
    selectedIds.value = devices.value
      .filter(d => idSet.has(d.id) && _bulkSelectable(d))
      .map(d => d.id)
  }

  function toggleSelect(id: string) {
    const idx = selectedIds.value.indexOf(id)
    if (idx >= 0) {
      selectedIds.value.splice(idx, 1)
    } else {
      selectedIds.value.push(id)
    }
  }

  /** 范围/兜底类目标展开用:偏好=排除(默认)时剔除大屏;显式单选不走这里 */
  function commandTargetIds(list: Device[]): string[] {
    return list.filter(_bulkSelectable).map(d => d.id)
  }

  return {
    devices,
    loading,
    selectedIds,
    checkinSessionActive,
    checkinSessionId,
    checkinForceActive,
    checkinForceExemptIds,
    checkedInDeviceIds,
    checkedInBoundAt,
    checkedInDeviceIdSet,
    onlineCount,
    totalCount,
    onlineDevices,
    sortedDevices,
    selectedDevices,
    bigscreenDefaultInclude,
    bigscreenDevices,
    bigscreenIdSet,
    fetchDevices,
    refreshDevices,
    refreshCheckinSession,
    loadBigscreenPref,
    setBigscreenDefaultInclude,
    selectAll,
    selectNone,
    selectOnline,
    selectCheckedIn,
    toggleSelect,
    commandTargetIds
  }
})

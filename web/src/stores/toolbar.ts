import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { useRouter } from 'vue-router'
import { useDevicesStore } from './devices'
import { lockScreens, unlockScreens } from '@/api/classroom'
import { ElMessage } from 'element-plus'

export interface ToolbarAction {
  id: string
  label: string
  icon: string
  type: 'primary' | 'success' | 'warning' | 'danger' | 'info' | 'default'
  category: 'control' | 'navigate' | 'network'
}

// All available quick actions
export const ACTION_REGISTRY: ToolbarAction[] = [
  // --- 教学控制 (常用) ---
  { id: 'lock-all', label: '全部锁屏', icon: 'Lock', type: 'warning', category: 'control' },
  { id: 'unlock-all', label: '全部解锁', icon: 'Unlock', type: 'success', category: 'control' },
  { id: 'lock-selected', label: '锁屏已选', icon: 'Lock', type: 'warning', category: 'control' },
  { id: 'unlock-selected', label: '解锁已选', icon: 'Unlock', type: 'success', category: 'control' },
  { id: 'classroom-control', label: '课堂控制', icon: 'Operation', type: 'default', category: 'navigate' },
  { id: 'screen-broadcast', label: '屏幕广播', icon: 'Monitor', type: 'primary', category: 'navigate' },
  { id: 'broadcast-input', label: '广播键鼠', icon: 'Promotion', type: 'default', category: 'navigate' },
  { id: 'screen-watch', label: '屏幕监看', icon: 'View', type: 'default', category: 'navigate' },
  { id: 'remote-desktop', label: '远程桌面', icon: 'FullScreen', type: 'default', category: 'navigate' },
  { id: 'app-policy', label: '应用管控', icon: 'Files', type: 'default', category: 'navigate' },
  { id: 'announce', label: '公告管理', icon: 'ChatLineSquare', type: 'default', category: 'navigate' },
  // --- 课堂互动 ---
  { id: 'interactions', label: '课堂互动', icon: 'ChatDotRound', type: 'default', category: 'navigate' },
  { id: 'interaction-rollcall', label: '点名', icon: 'UserFilled', type: 'default', category: 'navigate' },
  { id: 'interaction-quick-answer', label: '抢答', icon: 'Bell', type: 'default', category: 'navigate' },
  { id: 'interaction-poll', label: '投票', icon: 'DataAnalysis', type: 'default', category: 'navigate' },
  { id: 'interaction-random-pick', label: '随机选人', icon: 'MagicStick', type: 'default', category: 'navigate' },
  { id: 'interaction-quick-quiz', label: '随堂小测', icon: 'EditPen', type: 'default', category: 'navigate' },
  { id: 'class-session', label: '课堂考勤', icon: 'Checked', type: 'default', category: 'navigate' },
  { id: 'rollcall', label: 'BYOD点名', icon: 'User', type: 'default', category: 'navigate' },
  // --- 文件管理 ---
  { id: 'file-dispatch', label: '文件下发', icon: 'Upload', type: 'default', category: 'navigate' },
  { id: 'file-collect', label: '作业回收', icon: 'Download', type: 'default', category: 'navigate' },
  { id: 'file-browse', label: '文件管理', icon: 'Folder', type: 'default', category: 'navigate' },
  // --- 网络 / 系统 ---
  { id: 'netguard-dashboard', label: '网络管控', icon: 'Connection', type: 'default', category: 'network' },
  { id: 'devices', label: '设备管理', icon: 'Cpu', type: 'default', category: 'navigate' },
]

const DEFAULT_PINNED = [
  'lock-all', 'unlock-all',
  'screen-broadcast', 'screen-watch',
  'interactions', 'class-session', 'file-dispatch'
]

const STORAGE_KEY = 'toolbar-pinned-actions'

export const useToolbarStore = defineStore('toolbar', () => {
  const pinnedIds = ref<string[]>(loadPinned())

  function loadPinned(): string[] {
    try {
      const saved = localStorage.getItem(STORAGE_KEY)
      if (saved) {
        const parsed = JSON.parse(saved)
        if (Array.isArray(parsed) && parsed.length > 0) return parsed
      }
    } catch { /* ignore */ }
    return [...DEFAULT_PINNED]
  }

  function savePinned() {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(pinnedIds.value))
  }

  const pinnedActions = computed(() =>
    pinnedIds.value
      .map(id => ACTION_REGISTRY.find(a => a.id === id))
      .filter(Boolean) as ToolbarAction[]
  )

  function setPinned(ids: string[]) {
    pinnedIds.value = ids
    savePinned()
  }

  function resetToDefault() {
    pinnedIds.value = [...DEFAULT_PINNED]
    savePinned()
  }

  return { pinnedIds, pinnedActions, setPinned, resetToDefault }
})

// Execute a toolbar action - called from the toolbar component
export async function executeAction(actionId: string, router: ReturnType<typeof useRouter>) {
  const devicesStore = useDevicesStore()
  const onlineIds = devicesStore.devices.filter(d => d.online).map(d => d.id)
  const selectedOnlineIds = devicesStore.selectedDevices.filter(d => d.online).map(d => d.id)

  switch (actionId) {
    case 'lock-all': {
      // 全部操作不受选择和在线状态影响；大屏遵循默认参与控制的偏好。
      const targets = devicesStore.commandTargetIds(devicesStore.devices)
      if (targets.length === 0) { ElMessage.warning('没有可控制的设备'); return }
      try {
        const res = await lockScreens(targets)
        if (!res.ok) { ElMessage.error(res.error || '锁屏失败'); return }
        ElMessage.success('锁屏命令已下发')
      } catch { ElMessage.error('锁屏命令发送失败') }
      break
    }
    case 'unlock-all': {
      const targets = devicesStore.commandTargetIds(devicesStore.devices)
      if (targets.length === 0) { ElMessage.warning('没有可控制的设备'); return }
      try {
        const res = await unlockScreens(targets)
        if (!res.ok) { ElMessage.error(res.error || '解锁失败'); return }
        ElMessage.success('解锁命令已下发')
      } catch { ElMessage.error('解锁命令发送失败') }
      break
    }
    case 'lock-selected': {
      // 未选任何设备时 fallback 到全部在线（与仪表盘快捷操作语义一致）
      const targets = selectedOnlineIds.length > 0 ? selectedOnlineIds : onlineIds
      if (targets.length === 0) { ElMessage.warning('没有在线设备'); return }
      try {
        const res = await lockScreens(targets)
        if (!res.ok) { ElMessage.error(res.error || '锁屏失败'); return }
        ElMessage.success(selectedOnlineIds.length > 0 ? '锁屏命令已下发' : `未选择 → 已对全部 ${targets.length} 台在线设备下发锁屏`)
      } catch { ElMessage.error('锁屏命令发送失败') }
      break
    }
    case 'unlock-selected': {
      const targets = selectedOnlineIds.length > 0 ? selectedOnlineIds : onlineIds
      if (targets.length === 0) { ElMessage.warning('没有在线设备'); return }
      try {
        const res = await unlockScreens(targets)
        if (!res.ok) { ElMessage.error(res.error || '解锁失败'); return }
        ElMessage.success(selectedOnlineIds.length > 0 ? '解锁命令已下发' : `未选择 → 已对全部 ${targets.length} 台在线设备下发解锁`)
      } catch { ElMessage.error('解锁命令发送失败') }
      break
    }
    case 'screen-broadcast':
      // 带 autostart 进入：页面挂载后自动触发「开始广播」，立即弹出屏幕选择器，
      // 省去用户再点一次。依赖本次按钮点击的瞬时激活(transient activation)。
      router.push({ path: '/screen-broadcast', query: { autostart: '1' } })
      break
    case 'screen-watch':
      router.push('/screen-watch')
      break
    case 'interactions':
      router.push('/interactions')
      break
    case 'interaction-rollcall':
      router.push({ path: '/interactions', query: { tab: 'rollcall' } })
      break
    case 'interaction-quick-answer':
      router.push({ path: '/interactions', query: { tab: 'quick_answer' } })
      break
    case 'interaction-poll':
      router.push({ path: '/interactions', query: { tab: 'poll' } })
      break
    case 'interaction-random-pick':
      router.push({ path: '/interactions', query: { tab: 'random_pick' } })
      break
    case 'interaction-quick-quiz':
      router.push({ path: '/interactions', query: { tab: 'quick_quiz' } })
      break
    case 'class-session':
      router.push('/class-session')
      break
    case 'file-dispatch':
      router.push('/files/dispatch')
      break
    case 'remote-desktop':
      router.push('/remote-desktop')
      break
    case 'app-policy':
      router.push('/app-policy')
      break
    case 'rollcall':
      router.push('/rollcall-byod')
      break
    case 'classroom-control':
      router.push('/classroom-control')
      break
    case 'broadcast-input':
      router.push('/broadcast-input')
      break
    case 'announce':
      router.push('/announce')
      break
    case 'file-collect':
      router.push('/files/collect')
      break
    case 'file-browse':
      router.push('/files/browse')
      break
    case 'netguard-dashboard':
      router.push('/netguard/control')
      break
    case 'devices':
      router.push('/dashboard')
      break
  }
}

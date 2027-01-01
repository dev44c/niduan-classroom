import { defineStore, getActivePinia } from 'pinia'
import { ref, computed } from 'vue'
import { useAdminWebSocketStore } from './adminWebSocket'
import type { ServerNotificationItem } from '@/api/notifications'
import { isKindKnown, severityOf } from '@/utils/notificationMeta'

export type NotifyKind = 'tamper_event' | 'system'

export type NotifySeverity = 'info' | 'warning' | 'critical' | 'success'

export interface NotifyItem {
  id: string                  // 本地唯一 id（服务端落库项为 `srv-${serverId}`）
  serverId?: number           // 服务端 admin_notifications.id
  source?: 'server' | 'local'
  kind: NotifyKind
  eventId?: number
  deviceId: string
  deviceName: string
  title?: string
  text: string
  cta?: string
  createdAt: number
  read: boolean
  route?: { path: string; query?: Record<string, string> }
  severity?: NotifySeverity
  dedupeKey?: string          // 浮窗/去重键（例如 chunk 加载失败）
  hasAction?: boolean         // 是否绑定内存回调（如路由失败重试）
}

export interface PushNoticeOptions {
  id?: string
  kind?: NotifyKind
  severity?: NotifySeverity
  title: string
  text: string
  cta?: string
  deviceId?: string
  deviceName?: string
  route?: { path: string; query?: Record<string, string> }
  dedupeKey?: string
  forceToast?: boolean
  persistLocal?: boolean
  onAction?: () => void
  onDismiss?: () => void
}

type ToastListener = (item: NotifyItem) => void

export const RETENTION_DAYS = 7
const RETENTION_MS = RETENTION_DAYS * 24 * 60 * 60 * 1000
const MAX_HISTORY_ITEMS = 300
const MAX_LOCAL_ITEMS = 120
const LOCAL_HISTORY_PREFIX = 'notify.localHistory.v1:'

/**
 * 全局通知中心 —— 订阅 adminWebSocket 的系统告警 + 服务端 7 天历史 + 客户端全局提醒
 */
export const useNotificationsStore = defineStore('notifications', () => {
  const notifications = ref<NotifyItem[]>([])

  const historyLoading = ref(false)
  const historyHydrated = ref(false)
  const lastHydratedAt = ref(0)

  const DND_KEY = 'notify.doNotDisturb'
  const doNotDisturb = ref<boolean>(localStorage.getItem(DND_KEY) === '1')
  function setDoNotDisturb(v: boolean) {
    doNotDisturb.value = v
    localStorage.setItem(DND_KEY, v ? '1' : '0')
  }

  const toastListeners = new Set<ToastListener>()
  const sessionResetListeners = new Set<() => void>()
  const actionCallbacks = new Map<string, () => void>()
  const dismissCallbacks = new Map<string, () => void>()

  let initialized = false
  let hydrateGeneration = 0
  let hydratePromise: Promise<void> | null = null
  let unsubs: Array<() => void> = []

  function _getAuthStore(): any {
    try {
      return (getActivePinia() as any)?._s?.get('auth') || null
    } catch {
      return null
    }
  }

  function _currentUsername(): string {
    const auth = _getAuthStore()
    if (auth?.username !== undefined) return String(auth.username || '').trim()
    try {
      return String(localStorage.getItem('username') || '').trim()
    } catch {
      return ''
    }
  }

  function _isLoggedIn(): boolean {
    const auth = _getAuthStore()
    if (auth) return Boolean(auth.isLoggedIn)
    return false
  }

  function _isAdminUser(): boolean {
    const auth = _getAuthStore()
    return Boolean(auth?.isAdmin)
  }

  async function _loadNotificationsApi() {
    return import('@/api/notifications')
  }

  function _localStorageKey(): string {
    const u = _currentUsername() || '_anon'
    return `${LOCAL_HISTORY_PREFIX}${u}`
  }

  function _loadLocalNotices(): NotifyItem[] {
    try {
      const raw = localStorage.getItem(_localStorageKey())
      if (!raw) return []
      const parsed = JSON.parse(raw)
      if (!Array.isArray(parsed)) return []
      const cutoff = Date.now() - RETENTION_MS
      return parsed
        .filter((x: any) => x && typeof x.id === 'string' && Number(x.createdAt || 0) >= cutoff)
        .map((x: any) => ({
          id: String(x.id),
          source: 'local' as const,
          kind: isKindKnown(String(x.kind)) ? (x.kind as NotifyKind) : 'system',
          deviceId: String(x.deviceId || 'system:local'),
          deviceName: String(x.deviceName || '系统'),
          title: typeof x.title === 'string' ? x.title : undefined,
          text: String(x.text || ''),
          cta: typeof x.cta === 'string' ? x.cta : undefined,
          createdAt: Number(x.createdAt || Date.now()),
          read: Boolean(x.read),
          route: x.route && typeof x.route.path === 'string' ? x.route : undefined,
          severity: x.severity,
          dedupeKey: typeof x.dedupeKey === 'string' ? x.dedupeKey : undefined,
        }))
    } catch {
      return []
    }
  }

  function _saveLocalNotices() {
    try {
      const cutoff = Date.now() - RETENTION_MS
      const localItems = notifications.value
        .filter(n => n.source === 'local' && n.createdAt >= cutoff)
        .slice(0, MAX_LOCAL_ITEMS)
        .map(n => ({
          id: n.id,
          source: 'local',
          kind: n.kind,
          deviceId: n.deviceId,
          deviceName: n.deviceName,
          title: n.title,
          text: n.text,
          cta: n.cta,
          createdAt: n.createdAt,
          read: n.read,
          route: n.route,
          severity: n.severity,
          dedupeKey: n.dedupeKey,
        }))
      localStorage.setItem(_localStorageKey(), JSON.stringify(localItems))
    } catch {
      // storage quota / private mode
    }
  }

  function _pruneRetention() {
    const cutoff = Date.now() - RETENTION_MS
    if (notifications.value.some(n => n.createdAt < cutoff)) {
      notifications.value = notifications.value.filter(n => n.createdAt >= cutoff)
    }
    if (notifications.value.length > MAX_HISTORY_ITEMS) {
      notifications.value.length = MAX_HISTORY_ITEMS
    }
  }

  const unreadNotifyCount = computed(() => notifications.value.filter(n => !n.read).length)
  const totalUnread = computed(() => unreadNotifyCount.value)
  const hasCriticalUnread = computed(
    () => notifications.value.some(n => !n.read && severityOf(n) === 'critical'),
  )
  const hasWarningUnread = computed(
    () => notifications.value.some(n => !n.read && severityOf(n) === 'warning'),
  )

  function init() {
    if (initialized) return
    initialized = true
    const ws = useAdminWebSocketStore()
    unsubs = [
      ws.subscribe('tamper_event', _onTamperEvent),
    ]
  }

  function teardown() {
    for (const u of unsubs) {
      try { u() } catch { /* ignore */ }
    }
    unsubs = []
    initialized = false
  }

  function resetSessionState() {
    hydrateGeneration++
    hydratePromise = null
    notifications.value = []
    historyHydrated.value = false
    historyLoading.value = false
    lastHydratedAt.value = 0
    actionCallbacks.clear()
    dismissCallbacks.clear()
    sessionResetListeners.forEach(fn => {
      try { fn() } catch { /* ignore */ }
    })
  }

  function onSessionReset(listener: () => void): () => void {
    sessionResetListeners.add(listener)
    return () => sessionResetListeners.delete(listener)
  }

  function onToast(listener: ToastListener): () => void {
    toastListeners.add(listener)
    return () => toastListeners.delete(listener)
  }

  function markNotifyRead(id: string) {
    const n = notifications.value.find(x => x.id === id)
    if (!n) return
    const wasUnread = !n.read
    n.read = true
    if (n.source === 'local') {
      _saveLocalNotices()
    } else if (wasUnread && n.serverId && _isLoggedIn()) {
      void _loadNotificationsApi()
        .then(m => m.markNotificationReadApi(n.serverId!))
        .catch(() => { /* silent */ })
    }
  }

  function markNotifiesRead(ids: string[]) {
    if (!ids.length) return
    const idSet = new Set(ids)
    let changedLocal = false
    const serverIds: number[] = []
    for (const n of notifications.value) {
      if (!idSet.has(n.id)) continue
      const wasUnread = !n.read
      n.read = true
      if (n.source === 'local') {
        changedLocal = true
      } else if (wasUnread && n.serverId) {
        serverIds.push(n.serverId)
      }
    }
    if (changedLocal) _saveLocalNotices()
    if (serverIds.length && _isLoggedIn()) {
      void _loadNotificationsApi()
        .then(m => m.markNotificationsReadBatchApi(serverIds))
        .catch(() => { /* silent */ })
    }
  }

  function markAllNotifyRead() {
    let changedLocal = false
    notifications.value.forEach(n => {
      if (!n.read) {
        n.read = true
        if (n.source === 'local') changedLocal = true
      }
    })
    if (changedLocal) _saveLocalNotices()
    if (_isLoggedIn()) {
      void _loadNotificationsApi()
        .then(m => m.markAllNotificationsReadApi())
        .catch(() => { /* silent */ })
    }
  }

  async function clearNotifyLog(): Promise<void> {
    hydrateGeneration++
    hydratePromise = null
    notifications.value = []
    actionCallbacks.clear()
    dismissCallbacks.clear()
    try {
      localStorage.removeItem(_localStorageKey())
    } catch { /* ignore */ }
    if (_isLoggedIn()) {
      try {
        const apiMod = await _loadNotificationsApi()
        await apiMod.clearNotificationsApi()
      } catch {
        // ignore
      }
    }
  }

  function invokeAction(id: string): boolean {
    const fn = actionCallbacks.get(id)
    if (!fn) return false
    actionCallbacks.delete(id)
    dismissCallbacks.delete(id)
    try {
      fn()
    } catch (e) {
      console.warn('[notify] action callback error', e)
    }
    return true
  }

  function notifyToastDismissed(id: string) {
    const fn = dismissCallbacks.get(id)
    if (fn) {
      dismissCallbacks.delete(id)
      actionCallbacks.delete(id)
      try {
        fn()
      } catch (e) {
        console.warn('[notify] dismiss callback error', e)
      }
    }
  }

  function pushNotice(opts: PushNoticeOptions): NotifyItem {
    const now = Date.now()
    const kind: NotifyKind = opts.kind || 'system'
    const severity: NotifySeverity = opts.severity || 'info'
    const dedupeKey = opts.dedupeKey ? String(opts.dedupeKey) : undefined
    const id = opts.id || (dedupeKey ? `local-${dedupeKey}-${now}` : `local-${kind}-${now}-${Math.random().toString(36).slice(2, 7)}`)

    if (dedupeKey) {
      const oldIdx = notifications.value.findIndex(n => n.dedupeKey === dedupeKey && !n.read)
      if (oldIdx >= 0) {
        const old = notifications.value[oldIdx]
        actionCallbacks.delete(old.id)
        dismissCallbacks.delete(old.id)
        notifications.value.splice(oldIdx, 1)
      }
    }

    const item: NotifyItem = {
      id,
      source: 'local',
      kind,
      severity,
      deviceId: opts.deviceId || `system:${dedupeKey || kind}`,
      deviceName: opts.deviceName || opts.title || '系统通知',
      title: opts.title,
      text: opts.text,
      cta: opts.cta,
      createdAt: now,
      read: false,
      route: opts.route,
      dedupeKey,
      hasAction: Boolean(opts.onAction),
    }

    if (opts.onAction) actionCallbacks.set(id, opts.onAction)
    if (opts.onDismiss) dismissCallbacks.set(id, opts.onDismiss)

    _pushNotify(item)
    if (opts.persistLocal !== false) {
      _saveLocalNotices()
    }
    _fireToast(item, Boolean(opts.forceToast))
    return item
  }

  function _fromServerItem(row: ServerNotificationItem): NotifyItem {
    const kind: NotifyKind = isKindKnown(row.kind) ? row.kind : 'system'
    return {
      id: `srv-${row.id}`,
      serverId: row.id,
      source: 'server',
      kind,
      eventId: row.event_id || undefined,
      deviceId: row.device_id || '',
      deviceName: row.device_name || '',
      title: row.title || undefined,
      text: row.body || '',
      createdAt: Number(row.created_at_ms || Date.now()),
      read: Boolean(row.read),
      route: row.route && row.route.path ? { path: row.route.path, query: row.route.query } : undefined,
      severity: row.severity,
    }
  }

  async function hydrateHistory(force = false): Promise<void> {
    if (!_isLoggedIn()) return
    const now = Date.now()
    if (!force && historyHydrated.value && now - lastHydratedAt.value < 15_000) return
    if (hydratePromise) return hydratePromise

    const gen = hydrateGeneration
    historyLoading.value = true
    const run = (async () => {
      try {
        const localSaved = _loadLocalNotices()
        let serverItems: NotifyItem[] = []
        let serverOk = false
        try {
          const apiMod = await _loadNotificationsApi()
          const res = await apiMod.listNotifications({ days: RETENTION_DAYS, limit: 200 })
          if (res?.ok && Array.isArray(res.items)) {
            serverItems = res.items.map(_fromServerItem)
            serverOk = true
          }
        } catch {
          // ignore
        }

        if (gen !== hydrateGeneration) return

        const mergedById = new Map<string, NotifyItem>()
        for (const s of serverItems) {
          mergedById.set(s.id, s)
        }
        for (const l of localSaved) {
          if (!mergedById.has(l.id)) mergedById.set(l.id, l)
        }
        const cutoff = Date.now() - RETENTION_MS
        for (const cur of notifications.value) {
          if (cur.createdAt < cutoff) continue
          if (mergedById.has(cur.id)) {
            const existing = mergedById.get(cur.id)!
            if (cur.read) existing.read = true
            continue
          }
          if (cur.source === 'local' || !serverOk) {
            mergedById.set(cur.id, cur)
          }
        }

        const list = Array.from(mergedById.values())
          .filter(n => n.createdAt >= cutoff)
          .sort((a, b) => b.createdAt - a.createdAt)
          .slice(0, MAX_HISTORY_ITEMS)

        notifications.value = list
        historyHydrated.value = true
        lastHydratedAt.value = Date.now()
      } finally {
        if (gen === hydrateGeneration) {
          historyLoading.value = false
          hydratePromise = null
        }
      }
    })()
    hydratePromise = run
    return run
  }

  function _serverNotificationId(msg: any): number | undefined {
    const nid = Number(msg?.notification_id || 0)
    return nid > 0 ? nid : undefined
  }

  function _onTamperEvent(msg: any) {
    if (!_isAdminUser()) return
    const record = msg?.data && typeof msg.data === 'object' ? msg.data : msg || {}
    const devId = String(record.device_id || '').trim()
    const host = String(record.hostname || '').trim()
    const ip = String(record.client_ip || '').trim()
    const who = host || devId || ip || '未知设备'
    const tamper = record.tamper && typeof record.tamper === 'object' ? record.tamper : {}
    const reason = String(tamper.reason || '检测到客户端完整性异常').trim()
    const file = String(tamper.details?.file || '').trim()
    const serverId = _serverNotificationId(msg)
    const now = Date.now()
    const item: NotifyItem = {
      id: serverId ? `srv-${serverId}` : `tamper-${devId || who}-${now}`,
      serverId,
      source: 'server',
      kind: 'tamper_event',
      severity: 'critical',
      deviceId: devId || `tamper:${who}`,
      deviceName: who,
      title: `${who} 防篡改告警`,
      text: file ? `${reason}（${file}）` : reason,
      createdAt: now,
      read: false,
      route: devId ? { path: '/dashboard', query: { select: devId } } : { path: '/audit' },
    }
    _pushNotify(item)
    _fireToast(item)
  }

  function _pushNotify(item: NotifyItem) {
    const idx = notifications.value.findIndex(x => x.id === item.id)
    if (idx >= 0) {
      notifications.value.splice(idx, 1)
    }
    notifications.value.unshift(item)
    _pruneRetention()
  }

  function _fireToast(item: NotifyItem, force = false) {
    if (doNotDisturb.value && !force) return
    toastListeners.forEach(l => {
      try {
        l(item)
      } catch (e) {
        console.warn('[notify] toast listener error', e)
      }
    })
  }

  return {
    notifications,
    doNotDisturb,
    setDoNotDisturb,
    historyLoading,
    historyHydrated,
    lastHydratedAt,
    totalUnread,
    unreadNotifyCount,
    hasCriticalUnread,
    hasWarningUnread,
    init,
    teardown,
    resetSessionState,
    onSessionReset,
    hydrateHistory,
    pushNotice,
    invokeAction,
    notifyToastDismissed,
    onToast,
    markNotifyRead,
    markNotifiesRead,
    markAllNotifyRead,
    clearNotifyLog,
  }
})

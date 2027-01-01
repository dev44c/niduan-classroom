import type { NotifyItem, NotifyKind, NotifySeverity } from '@/stores/notifications'

export type NotifyFilterTab = 'all' | 'unread' | 'alert' | 'interaction'

function formatTimestamp(input?: string | number): string {
  if (!input) return ''
  try {
    const d = typeof input === 'number' ? new Date(input) : new Date(input)
    if (isNaN(d.getTime())) return String(input)
    const now = new Date()
    const time = d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
    if (d.toDateString() === now.toDateString()) {
      return time
    }
    const month = String(d.getMonth() + 1).padStart(2, '0')
    const day = String(d.getDate()).padStart(2, '0')
    if (d.getFullYear() === now.getFullYear()) {
      return `${month}-${day} ${time}`
    }
    return `${d.getFullYear()}-${month}-${day} ${time}`
  } catch {
    return String(input)
  }
}

/** 通知严重程度解析（仅通过自绘图标与色块传达，不使用左侧色条） */
export function severityOf(item: Pick<NotifyItem, 'kind' | 'severity'>): NotifySeverity {
  if (item.severity === 'critical' || item.severity === 'warning' || item.severity === 'info' || item.severity === 'success') {
    return item.severity
  }
  switch (item.kind) {
    case 'tamper_event':
      return 'critical'
    case 'system':
    default:
      return 'info'
  }
}

/** 通知分类：供通知中心分段筛选使用 */
export function categoryOf(_item: Pick<NotifyItem, 'kind'>): 'alert' | 'interaction' {
  return 'alert'
}

export function titleOf(item: NotifyItem): string {
  if (item.title && item.title.trim()) return item.title.trim()
  const who = item.deviceName || '系统'
  switch (item.kind) {
    case 'tamper_event':
      return `${who} 防篡改告警`
    case 'system':
      return who || '系统通知'
    default:
      return who
  }
}

export function kindLabel(item: Pick<NotifyItem, 'kind' | 'severity' | 'deviceName'>): string {
  switch (item.kind) {
    case 'tamper_event':
      return '安全告警'
    case 'system':
      return '系统通知'
    default:
      return '通知'
  }
}

export function previewOf(item: NotifyItem): string {
  const t = (item.text || '').trim()
  if (!t) return '收到一条新通知'
  return t.length > 180 ? t.slice(0, 180) + '…' : t
}

export function ctaOf(item: NotifyItem): string {
  if (item.cta !== undefined) return item.cta
  switch (item.kind) {
    case 'tamper_event':
      return '前往核查'
    case 'system':
      return item.route ? '前往查看' : ''
    default:
      return ''
  }
}

/** 贴近 iOS 的轻量时间格式：刚刚 / N 分钟前 / HH:mm / MM-dd HH:mm */
export function formatNotifTime(ts: number, nowMs = Date.now()): string {
  if (!ts) return ''
  const diff = nowMs - ts
  if (diff >= 0 && diff < 60_000) return '刚刚'
  if (diff >= 60_000 && diff < 3_600_000) {
    return `${Math.floor(diff / 60_000)} 分钟前`
  }
  return formatTimestamp(ts)
}

/** 按自然日分组键与标签：今天 / 昨天 / M月D日（近 7 天历史） */
export function dayGroupOf(ts: number, now = new Date()): { key: string; label: string } {
  const d = new Date(ts)
  const y = d.getFullYear()
  const m = d.getMonth()
  const day = d.getDate()
  const key = `${y}-${String(m + 1).padStart(2, '0')}-${String(day).padStart(2, '0')}`

  const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const targetStart = new Date(y, m, day).getTime()
  const diffDays = Math.round((todayStart - targetStart) / 86_400_000)

  if (diffDays === 0) return { key, label: '今天' }
  if (diffDays === 1) return { key, label: '昨天' }
  if (y === now.getFullYear()) return { key, label: `${m + 1}月${day}日` }
  return { key, label: `${y}年${m + 1}月${day}日` }
}

export function isKindKnown(kind: string): kind is NotifyKind {
  return kind === 'tamper_event' || kind === 'system'
}

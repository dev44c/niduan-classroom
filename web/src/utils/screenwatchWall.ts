import type { Device } from '@/stores/devices'

export type WallLayoutMode = '2x2' | '3x3' | '4x4' | '5x5' | 'auto'
export type QualityMode = 'auto' | 'eco' | 'standard' | 'hd' | 'custom'
export type WallScopeMode = 'all' | 'group' | 'checked_in' | 'custom' | 'pinned'

export interface WallLayoutSpec {
  key: WallLayoutMode
  label: string
  cols: number
  /** 0 表示自适应连续滚动模式（不分页，由 IntersectionObserver 按可见区推流） */
  pageSize: number
}

export const WALL_LAYOUTS: Record<WallLayoutMode, WallLayoutSpec> = {
  '2x2': { key: '2x2', label: '2×2', cols: 2, pageSize: 4 },
  '3x3': { key: '3x3', label: '3×3', cols: 3, pageSize: 9 },
  '4x4': { key: '4x4', label: '4×4', cols: 4, pageSize: 16 },
  '5x5': { key: '5x5', label: '5×5', cols: 5, pageSize: 25 },
  auto: { key: 'auto', label: '滚动', cols: 0, pageSize: 0 },
}

export interface WallStreamParams {
  fps: number
  max_width: number
  max_height: number
  quality: number
  monitor_index: number
}

export const FOCUS_STREAM_PARAMS: Omit<WallStreamParams, 'monitor_index'> = {
  fps: 3,
  max_width: 1280,
  max_height: 720,
  quality: 75,
}

export const CUSTOM_RESOLUTION_PRESETS: Array<{ key: string; label: string; width: number; height: number }> = [
  { key: '320x180', label: '极速 320×180', width: 320, height: 180 },
  { key: '480x270', label: '流畅 480×270', width: 480, height: 270 },
  { key: '640x360', label: '标清 640×360', width: 640, height: 360 },
  { key: '960x540', label: '高清 960×540', width: 960, height: 540 },
  { key: '1280x720', label: '超清 1280×720', width: 1280, height: 720 },
  { key: '1920x1080', label: '原画 1920×1080', width: 1920, height: 1080 },
]

function clampNum(v: number, min: number, max: number): number {
  if (!Number.isFinite(v)) return min
  return Math.max(min, Math.min(max, v))
}

/** 根据画质模式与分屏密度解析实际下发给学生端的推流参数。 */
export function resolveWallStreamParams(
  qualityMode: QualityMode,
  layoutMode: WallLayoutMode,
  custom?: Partial<WallStreamParams>,
): WallStreamParams {
  const monitorIndex = Math.max(0, Math.floor(Number(custom?.monitor_index ?? 0) || 0))

  if (qualityMode === 'eco') {
    return { fps: 1, max_width: 320, max_height: 180, quality: 40, monitor_index: monitorIndex }
  }
  if (qualityMode === 'standard') {
    return { fps: 1.5, max_width: 640, max_height: 360, quality: 55, monitor_index: monitorIndex }
  }
  if (qualityMode === 'hd') {
    return { fps: 2.5, max_width: 960, max_height: 540, quality: 68, monitor_index: monitorIndex }
  }
  if (qualityMode === 'custom') {
    return {
      fps: Number(clampNum(Number(custom?.fps ?? 1.5), 0.5, 5).toFixed(1)),
      max_width: Math.round(clampNum(Number(custom?.max_width ?? 640), 160, 1920)),
      max_height: Math.round(clampNum(Number(custom?.max_height ?? 360), 90, 1080)),
      quality: Math.round(clampNum(Number(custom?.quality ?? 55), 20, 90)),
      monitor_index: monitorIndex,
    }
  }

  // 智能自动档：按当前分屏单格大小自适应分辨率与帧率，兼顾清晰度与带宽
  switch (layoutMode) {
    case '2x2':
      return { fps: 2, max_width: 960, max_height: 540, quality: 65, monitor_index: monitorIndex }
    case '3x3':
      return { fps: 1.5, max_width: 640, max_height: 360, quality: 55, monitor_index: monitorIndex }
    case '4x4':
      return { fps: 1, max_width: 480, max_height: 270, quality: 48, monitor_index: monitorIndex }
    case '5x5':
      return { fps: 1, max_width: 320, max_height: 180, quality: 42, monitor_index: monitorIndex }
    case 'auto':
    default:
      return { fps: 1.5, max_width: 480, max_height: 270, quality: 50, monitor_index: monitorIndex }
  }
}

export interface WallFilterOptions {
  scopeMode: WallScopeMode
  groupId?: number | null
  checkedInIds?: ReadonlySet<string>
  customDeviceIds?: ReadonlySet<string>
  pinnedIds?: ReadonlySet<string>
  showOffline?: boolean
  search?: string
}

/** 按监看范围、在线态、关键词筛选设备，并按「星标置顶 → 在线优先 → 自然序名称」排序。 */
export function filterAndSortWallDevices<
  T extends Pick<
    Device,
    'id' | 'name' | 'ip' | 'online' | 'group_id' | 'group_name' | 'bound_student_name' | 'foreground_app' | 'foreground_title'
  >,
>(devices: readonly T[], opts: WallFilterOptions): T[] {
  const pinned = opts.pinnedIds ?? new Set<string>()
  const checkedIn = opts.checkedInIds ?? new Set<string>()
  const custom = opts.customDeviceIds ?? new Set<string>()
  const q = String(opts.search || '').trim().toLowerCase()

  const filtered = devices.filter((d) => {
    if (!opts.showOffline && !d.online) return false

    if (opts.scopeMode === 'group') {
      if (opts.groupId === null || opts.groupId === undefined) return false
      if (d.group_id !== opts.groupId) return false
    } else if (opts.scopeMode === 'checked_in') {
      if (!checkedIn.has(d.id)) return false
    } else if (opts.scopeMode === 'custom') {
      if (!custom.has(d.id)) return false
    } else if (opts.scopeMode === 'pinned') {
      if (!pinned.has(d.id)) return false
    }

    if (q) {
      const hay = [
        d.bound_student_name || '',
        d.name || '',
        d.id || '',
        d.ip || '',
        d.group_name || '',
        d.foreground_app || '',
        d.foreground_title || '',
      ]
        .join(' ')
        .toLowerCase()
      if (!hay.includes(q)) return false
    }
    return true
  })

  return filtered.sort((a, b) => {
    const ap = pinned.has(a.id) ? 1 : 0
    const bp = pinned.has(b.id) ? 1 : 0
    if (ap !== bp) return bp - ap
    if (a.online !== b.online) return a.online ? -1 : 1
    const an = (a.bound_student_name || a.name || a.id).trim()
    const bn = (b.bound_student_name || b.name || b.id).trim()
    return an.localeCompare(bn, undefined, { numeric: true, sensitivity: 'base' })
  })
}

export interface WallPaginationResult<T> {
  items: T[]
  page: number
  totalPages: number
  pageSize: number
}

/** 分屏分页切片；开启 pinAcrossPages 时星标机位常驻每页前排，其余格位按页轮巡。 */
export function paginateWallDevices<T extends { id: string }>(
  devices: readonly T[],
  layoutMode: WallLayoutMode,
  requestedPage: number,
  pinnedIds?: ReadonlySet<string>,
  pinAcrossPages = false,
): WallPaginationResult<T> {
  const spec = WALL_LAYOUTS[layoutMode] ?? WALL_LAYOUTS['4x4']
  if (spec.pageSize <= 0) {
    return {
      items: [...devices],
      page: 1,
      totalPages: 1,
      pageSize: 0,
    }
  }

  const pageSize = spec.pageSize
  const pinnedSet = pinnedIds ?? new Set<string>()
  if (pinAcrossPages && pinnedSet.size > 0) {
    const sticky = devices.filter((d) => pinnedSet.has(d.id))
    const rotating = devices.filter((d) => !pinnedSet.has(d.id))
    if (sticky.length > 0 && sticky.length < pageSize && rotating.length > 0) {
      const slots = pageSize - sticky.length
      const totalPages = Math.max(1, Math.ceil(rotating.length / slots))
      const page = Math.max(1, Math.min(totalPages, Math.floor(requestedPage) || 1))
      const start = (page - 1) * slots
      return {
        items: [...sticky, ...rotating.slice(start, start + slots)],
        page,
        totalPages,
        pageSize,
      }
    }
  }

  const totalPages = Math.max(1, Math.ceil(devices.length / pageSize))
  const page = Math.max(1, Math.min(totalPages, Math.floor(requestedPage) || 1))
  const start = (page - 1) * pageSize
  return {
    items: devices.slice(start, start + pageSize),
    page,
    totalPages,
    pageSize,
  }
}

/** 格式化单机画面鲜活度文案（优先本机 receivedAt，避免客户端时钟偏移）。 */
export function formatFrameFreshness(
  receivedAt?: number,
  capturedAt?: string,
  nowMs: number = Date.now(),
): { text: string; stale: boolean } {
  if (receivedAt && Number.isFinite(receivedAt) && receivedAt > 0) {
    const diffSec = Math.max(0, Math.floor((nowMs - receivedAt) / 1000))
    if (diffSec < 4) return { text: '实时', stale: false }
    if (diffSec < 60) return { text: `${diffSec}秒前`, stale: false }
    if (diffSec < 600) return { text: `静止 ${Math.floor(diffSec / 60)}分`, stale: true }
    return { text: '画面静止', stale: true }
  }
  if (capturedAt) {
    const m = /T(\d{2}:\d{2}:\d{2})/.exec(capturedAt)
    return { text: m ? m[1] : capturedAt, stale: false }
  }
  return { text: '-', stale: false }
}

/** 在当前列表中循环查找相邻设备 ID（供聚焦查看器 ← / → 极速切机）。 */
export function adjacentDeviceId<T extends { id: string }>(
  devices: readonly T[],
  currentId: string | null,
  delta: -1 | 1,
): string | null {
  if (!devices.length || !currentId) return null
  const idx = devices.findIndex((d) => d.id === currentId)
  if (idx < 0) return devices[0]?.id ?? null
  const nextIdx = (idx + delta + devices.length) % devices.length
  return devices[nextIdx]?.id ?? null
}

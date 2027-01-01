import { defineStore } from 'pinia'
import { ref } from 'vue'

/**
 * 仪表盘「设备概览」网格的排序 / 布局偏好。
 * 全部存 localStorage（按浏览器记忆），不同步服务器。
 *
 * - sortMode：智能(在线优先+自然名序) / 名称 / 电量 / 签到时间 / 自定义(手动拖拽)
 *   注：名称/智能排序锚定「计算机名」，不受签到后展示名(学生名前缀)影响。
 * - sortDir：对「名称 / 电量 / 签到时间」有意义(签到时间 asc=先到在前)
 * - cardSize / columns：网格密度与每行列数（列数 0 = 自动）
 * - gridHeight / fillAll：概览区域高度（fillAll = 不限高、铺满显示全部）
 * - customOrder：自定义模式下的 device_id 顺序；新设备排序时追加末尾
 */
export type DeviceSortMode = 'smart' | 'name' | 'battery' | 'checkin' | 'custom'
export type DeviceCardSize = 'small' | 'medium' | 'large'

const LS = {
  mode: 'dash.dev.sortMode',
  dir: 'dash.dev.sortDir',
  size: 'dash.dev.cardSize',
  cols: 'dash.dev.columns',
  height: 'dash.dev.gridHeight',
  fill: 'dash.dev.fillAll',
  order: 'dash.dev.customOrder',
}

function parseOrder(s: string | null): string[] {
  if (!s) return []
  try {
    const a = JSON.parse(s)
    return Array.isArray(a) ? a.filter((x): x is string => typeof x === 'string') : []
  } catch {
    return []
  }
}

const SORT_MODES: DeviceSortMode[] = ['smart', 'name', 'battery', 'checkin', 'custom']
const CARD_SIZES: DeviceCardSize[] = ['small', 'medium', 'large']

export interface DeviceSortLike {
  id: string
  name?: string
  online?: boolean
  battery_has?: boolean
  battery_percent?: number | null
}
export interface DeviceSortCtx {
  checkedInDeviceIdSet: Set<string>
  checkedInBoundAt: Record<string, string>
}

const _natural = (a: string, b: string) =>
  String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: 'base' })
const _nameOf = (d: DeviceSortLike) => d.name || d.id
const _batVal = (d: DeviceSortLike) =>
  (d.battery_has && d.battery_percent != null && d.battery_percent >= 0 ? d.battery_percent : -1)

/**
 * 设备排序：与仪表盘 arrangedDevices 完全一致（锚定计算机名 name||id）。
 * 返回排好序的新数组，不修改入参。供仪表盘与课堂签到座位图共用。
 */
export function sortDeviceList<T extends DeviceSortLike>(
  devices: T[],
  opts: { sortMode: DeviceSortMode; sortDir: 'asc' | 'desc'; customOrder: string[] },
  ctx: DeviceSortCtx,
): T[] {
  const list = devices.slice()
  const mode = opts.sortMode
  const dir = opts.sortDir === 'desc' ? -1 : 1

  if (mode === 'custom' && opts.customOrder.length) {
    const idx = new Map(opts.customOrder.map((id, i) => [id, i]))
    const at = (id: string) => (idx.has(id) ? idx.get(id)! : Number.MAX_SAFE_INTEGER)
    return list.sort((a, b) => {
      const r = at(a.id) - at(b.id)
      return r !== 0 ? r : _natural(_nameOf(a), _nameOf(b))
    })
  }

  const checkedIn = ctx.checkedInDeviceIdSet
  const boundAt = ctx.checkedInBoundAt
  return list.sort((a, b) => {
    switch (mode) {
      case 'name':
        return _natural(_nameOf(a), _nameOf(b)) * dir
      case 'battery': {
        const va = _batVal(a), vb = _batVal(b)
        if ((va < 0) !== (vb < 0)) return va < 0 ? 1 : -1
        if (va !== vb) return (va - vb) * dir
        return _natural(_nameOf(a), _nameOf(b))
      }
      case 'checkin': {
        const ina = checkedIn.has(a.id), inb = checkedIn.has(b.id)
        if (ina !== inb) return ina ? -1 : 1
        if (!ina) return _natural(_nameOf(a), _nameOf(b))
        const ta = boundAt[a.id] || '', tb = boundAt[b.id] || ''
        if (ta !== tb) return ta < tb ? -dir : dir
        return _natural(_nameOf(a), _nameOf(b))
      }
      case 'smart':
      default:
        if (a.online !== b.online) return a.online ? -1 : 1
        return _natural(_nameOf(a), _nameOf(b))
    }
  })
}

/**
 * 把设备列表按「大屏优先」拆分:大屏在前、常规在后,各组保持入参内的相对顺序(stable)。
 * 供所有设备选择器统一置顶大屏。入参应已按各自规则排好序,本函数不重排组内顺序。
 * @param isBigscreen 判定谓词;缺省读 item.is_bigscreen(store Device 形状)。
 *   行类型不带该字段的列表({value}/{device_id})请传自定义谓词,例如
 *   (o) => devicesStore.bigscreenIdSet.has(o.value)
 */
export function partitionBigscreen<T>(
  list: T[],
  isBigscreen: (item: T) => boolean = (item: any) => !!item?.is_bigscreen,
): { bigscreens: T[]; others: T[] } {
  const bigscreens: T[] = []
  const others: T[] = []
  for (const item of list) {
    if (isBigscreen(item)) bigscreens.push(item)
    else others.push(item)
  }
  return { bigscreens, others }
}

/** 大屏排前的展平版:给插不了分隔线的表格/作用域树等 ordering-only 站点用。 */
export function bigscreenFirst<T>(
  list: T[],
  isBigscreen?: (item: T) => boolean,
): T[] {
  const p = partitionBigscreen(list, isBigscreen)
  return [...p.bigscreens, ...p.others]
}

export const useDeviceLayoutStore = defineStore('deviceLayout', () => {
  const savedMode = localStorage.getItem(LS.mode) as DeviceSortMode
  const sortMode = ref<DeviceSortMode>(SORT_MODES.includes(savedMode) ? savedMode : 'smart')
  const sortDir = ref<'asc' | 'desc'>(localStorage.getItem(LS.dir) === 'desc' ? 'desc' : 'asc')
  const savedSize = localStorage.getItem(LS.size) as DeviceCardSize
  const cardSize = ref<DeviceCardSize>(CARD_SIZES.includes(savedSize) ? savedSize : 'medium')
  const columns = ref<number>(Math.max(0, Math.min(40, Number(localStorage.getItem(LS.cols) || '0') || 0)))
  const gridHeight = ref<number>(Number(localStorage.getItem(LS.height) || '0') || 0) // 0 = 默认 600
  const fillAll = ref<boolean>(localStorage.getItem(LS.fill) === 'true')
  const customOrder = ref<string[]>(parseOrder(localStorage.getItem(LS.order)))

  function setSortMode(m: DeviceSortMode) {
    sortMode.value = m
    localStorage.setItem(LS.mode, m)
  }
  function setSortDir(d: 'asc' | 'desc') {
    sortDir.value = d
    localStorage.setItem(LS.dir, d)
  }
  function toggleSortDir() {
    setSortDir(sortDir.value === 'asc' ? 'desc' : 'asc')
  }
  function setCardSize(s: DeviceCardSize) {
    cardSize.value = s
    localStorage.setItem(LS.size, s)
  }
  function setColumns(n: number) {
    const v = Math.max(0, Math.min(40, Math.floor(Number(n) || 0)))
    columns.value = v
    localStorage.setItem(LS.cols, String(v))
  }
  function setGridHeight(h: number) {
    const v = Math.max(0, Math.floor(Number(h) || 0))
    gridHeight.value = v
    localStorage.setItem(LS.height, String(v))
  }
  function setFillAll(v: boolean) {
    fillAll.value = v
    localStorage.setItem(LS.fill, String(v))
  }
  function setCustomOrder(ids: string[]) {
    customOrder.value = ids.slice()
    localStorage.setItem(LS.order, JSON.stringify(customOrder.value))
  }
  function clearCustomOrder() {
    customOrder.value = []
    localStorage.removeItem(LS.order)
    if (sortMode.value === 'custom') setSortMode('smart')
  }

  return {
    sortMode, sortDir, cardSize, columns, gridHeight, fillAll, customOrder,
    setSortMode, setSortDir, toggleSortDir, setCardSize, setColumns,
    setGridHeight, setFillAll, setCustomOrder, clearCustomOrder,
  }
})

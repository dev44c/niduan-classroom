<template>
  <el-card shadow="never" class="lsb">
    <div class="lsb-grid" @mousedown="onBoardMouseDown" @contextmenu.prevent>
      <!-- 概览：出勤环 + 数据砖 -->
      <div class="summary">
        <div class="ring-wrap">
          <svg width="148" height="148" viewBox="0 0 132 132">
            <circle cx="66" cy="66" r="58" fill="none" stroke="var(--bg-hover)" stroke-width="11" />
            <circle
              cx="66" cy="66" r="58" fill="none" stroke="var(--accent)" stroke-width="11"
              stroke-linecap="round" :stroke-dasharray="RING_C"
              :stroke-dashoffset="RING_C * (1 - stats.rate / 100)"
              transform="rotate(-90 66 66)" class="ring-fg"
            />
          </svg>
          <div class="ring-center">
            <div class="pct">{{ stats.rate }}%</div>
            <div class="lbl">出勤率</div>
          </div>
        </div>
        <div class="ring-foot">
          <b>{{ stats.hasRoster ? stats.attended : stats.present }}</b><span class="muted"> / {{ stats.total }} 人{{ stats.hasRoster ? '实到' : '已签到' }}</span>
        </div>
        <div class="tiles">
          <div class="tile" v-for="t in tiles" :key="t.t">
            <div class="n" :style="{ color: t.c }">{{ t.n }}</div>
            <div class="t">{{ t.t }}</div>
          </div>
        </div>
      </div>

      <!-- 座位板 -->
      <div class="seats">
        <div class="seats-bar">
          <div class="seg">
            <button v-for="f in FILTERS" :key="f.v" :class="{ on: filter === f.v }" @click="filter = f.v">
              {{ f.label }}
            </button>
          </div>
          <!-- 座位图是物理机位，只提供稳定顺序（名称/自定义），
               不提供 智能/电量/签到时间 —— 那些会让座位随签到跳位 -->
          <el-dropdown trigger="click" @command="onSort">
            <span class="sort-trigger">排序：{{ sortLabel }}<el-icon class="sort-caret"><ArrowDown /></el-icon></span>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="name">名称</el-dropdown-item>
                <el-dropdown-item v-if="layout.customOrder.length" command="custom">自定义（仪表盘拖出的顺序）</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
          <el-button v-if="sortDirApplicable" size="small" text @click="layout.toggleSortDir()">
            {{ layout.sortDir === 'asc' ? '升序' : '降序' }}
          </el-button>
          <div class="per-row">
            <span class="per-row-lbl">每排</span>
            <el-input-number
              v-model="seatsPerRow" :min="2" :max="12" size="small"
              controls-position="right" @change="persistPerRow"
            />
          </div>
          <el-checkbox
            v-if="stats.hasRoster && emptySeatCount > 0"
            v-model="showEmptySeats"
            size="small"
            class="empty-toggle"
            @change="persistShowEmpty"
          >显示未签到设备 ({{ emptySeatCount }})</el-checkbox>
          <el-button
            size="small"
            :type="multiSelectMode ? 'primary' : 'default'"
            :plain="!multiSelectMode"
            class="multi-toggle-btn"
            @click="toggleMultiSelectMode"
          >
            {{ multiSelectMode ? `多选点名中 (${selectedKeys.size})` : '多选点名' }}
          </el-button>
          <el-input v-model="q" placeholder="搜索姓名 / 学号" :prefix-icon="Search" size="small" clearable class="seat-search" />
        </div>

        <div v-if="multiSelectMode" class="multi-batch-bar">
          <span class="multi-batch-info">已选 <b>{{ selectedKeys.size }}</b> 人</span>
          <div class="multi-batch-actions">
            <el-button size="small" @click="selectAllVisible">全选当前</el-button>
            <el-button size="small" :disabled="selectedKeys.size === 0" @click="clearSelection">清空</el-button>
            <el-button
              size="small"
              type="primary"
              :disabled="selectedKeys.size === 0"
              @click.stop="openBatchMenuFromBar($event)"
            >
              批量操作
            </el-button>
            <el-button size="small" plain @click="toggleMultiSelectMode">完成</el-button>
          </div>
        </div>

        <div v-if="visibleSeats.length === 0" class="room-empty">
          <el-empty :image-size="60" description="暂无签到目标" />
        </div>
        <div v-else class="room" :class="{ 'is-multi-select': multiSelectMode }" ref="roomRef" @click.capture="onRoomClickCapture">
          <div v-if="selection.active" class="selection-rect" :style="selectionStyle"></div>
          <div class="block" :style="leftColsStyle">
            <SeatCell
              v-for="seat in leftSeats" :key="seat.key" :seat="seat"
              :dim="isDim(seat)" :hit="isHit(seat)" :selected="selectedKeys.has(seat.key)"
              @command="(cmd: string) => emit('command', { cmd, seat })"
              @seat-contextmenu="(e: MouseEvent) => onSeatContextMenu(e, seat)"
            />
          </div>
          <div class="aisle"></div>
          <div class="block" :style="rightColsStyle">
            <SeatCell
              v-for="seat in rightSeats" :key="seat.key" :seat="seat"
              :dim="isDim(seat)" :hit="isHit(seat)" :selected="selectedKeys.has(seat.key)"
              @command="(cmd: string) => emit('command', { cmd, seat })"
              @seat-contextmenu="(e: MouseEvent) => onSeatContextMenu(e, seat)"
            />
          </div>
        </div>

        <div class="legend">
          <i style="--c: var(--success)">已签到</i>
          <i style="--c: var(--warning)">迟到 / 请假 / 早退</i>
          <i style="--c: var(--danger)">缺勤</i>
          <i style="--c: var(--text-muted)">未签到</i>
          <span class="muted hint">
            {{ multiSelectMode ? '点击座位多选，点击上方「批量操作」统一标记' : '点击座位标记 / 拖拽框选或开启「多选点名」批量操作' }}
          </span>
        </div>
      </div>
    </div>
    <ContextMenu v-model="ctxMenu.visible" :x="ctxMenu.x" :y="ctxMenu.y" :items="menuItems" :header="menuHeader" />
  </el-card>
</template>

<script setup lang="ts">
import { ref, computed, reactive, onBeforeUnmount } from 'vue'
import { Search, ArrowDown } from '@element-plus/icons-vue'
import { useDeviceLayoutStore, type DeviceSortMode } from '@/stores/deviceLayout'
import SeatCell, { type BoardSeat } from './SeatCell.vue'
import ContextMenu, { type ContextMenuItem } from '@/components/common/ContextMenu.vue'

const props = defineProps<{
  seats: BoardSeat[]
  stats: {
    total: number; present: number; attended: number; pending: number; absent: number
    late: number; leave: number; early_leave: number; makeup: number
    extras: number; rate: number; hasRoster: boolean
  }
}>()

const emit = defineEmits<{
  command: [payload: { cmd: string; seat: BoardSeat }]
  batch: [payload: { cmd: string; seats: BoardSeat[] }]
}>()

const RING_C = 2 * Math.PI * 58

const FILTERS = [
  { v: 'all', label: '全部' },
  { v: 'present', label: '已签到' },
  { v: 'pending', label: '未签到' },
  { v: 'exception', label: '异常' },
]
const layout = useDeviceLayoutStore()
// 座位图实际生效的排序只有 名称/自定义（父级 deviceRank 对其余模式做了同样的坍缩）
const effectiveSortMode = computed(() =>
  layout.sortMode === 'custom' && layout.customOrder.length ? 'custom' : 'name')
const sortLabel = computed(() => (effectiveSortMode.value === 'custom' ? '自定义' : '名称'))
const sortDirApplicable = computed(() => effectiveSortMode.value === 'name')
function onSort(cmd: string) { layout.setSortMode(cmd as DeviceSortMode) }

const filter = ref('all')
const q = ref('')

const tiles = computed(() => {
  const s = props.stats
  const arr: { n: string | number; t: string; c: string }[] = [
    { n: s.present, t: '已签到', c: 'var(--success)' },
    { n: s.pending, t: '未签到', c: 'var(--text-muted)' },
  ]
  if (s.hasRoster) {
    arr.push({ n: s.late, t: '迟到', c: 'var(--warning)' })
    arr.push({ n: s.leave, t: '请假', c: 'var(--warning)' })
    if (s.early_leave) arr.push({ n: s.early_leave, t: '早退', c: 'var(--warning)' })
    if (s.absent) arr.push({ n: s.absent, t: '缺勤', c: 'var(--danger)' })
    if (s.makeup) arr.push({ n: s.makeup, t: '补课', c: 'var(--accent)' })
  }
  if (s.extras) arr.push({ n: '+' + s.extras, t: '临时签到', c: 'var(--text-muted)' })
  return arr
})

// 每排人数可调（左右居中平分，保留中间过道）；偏好存 localStorage。
const PER_ROW_KEY = 'checkin.seatsPerRow'
function loadPerRow(): number {
  const v = parseInt(localStorage.getItem(PER_ROW_KEY) || '', 10)
  return Number.isFinite(v) && v >= 2 && v <= 12 ? v : 6
}
const seatsPerRow = ref(loadPerRow())
function persistPerRow(v: number | undefined) {
  const n = Math.max(2, Math.min(12, Math.floor(Number(v) || 6)))
  seatsPerRow.value = n
  try { localStorage.setItem(PER_ROW_KEY, String(n)) } catch { /* ignore quota */ }
}
const leftCols = computed(() => Math.ceil(seatsPerRow.value / 2))
const rightCols = computed(() => seatsPerRow.value - leftCols.value)
const leftColsStyle = computed(() => ({ gridTemplateColumns: `repeat(${leftCols.value}, 1fr)` }))
const rightColsStyle = computed(() => ({ gridTemplateColumns: `repeat(${rightCols.value}, 1fr)` }))

// 有名册时未签到设备（空位）可选显示；默认显示，便于老师定位哪个座位空着。
const SHOW_EMPTY_KEY = 'checkin.showEmptySeats'
function loadShowEmpty(): boolean {
  try { return localStorage.getItem(SHOW_EMPTY_KEY) !== '0' } catch { return true }
}
const showEmptySeats = ref(loadShowEmpty())
function persistShowEmpty(v: boolean | string | number) {
  try { localStorage.setItem(SHOW_EMPTY_KEY, v ? '1' : '0') } catch { /* ignore quota */ }
}
const emptySeatCount = computed(() => props.seats.filter((s) => s.mode === 'device-unbound').length)

// 可见座位：按开关过滤空位后重编号（避免隐藏空位时出现断号）。
// 无名册模式下 device-unbound 是主体，不受开关影响。
const visibleSeats = computed<BoardSeat[]>(() => {
  const base = props.stats.hasRoster && !showEmptySeats.value
    ? props.seats.filter((s) => s.mode !== 'device-unbound')
    : props.seats
  return base.map((s, i) => ({ ...s, no: i + 1 }))
})

// 渲染全部座位、保留物理位次；不匹配的「变暗」而非移除。每排 N 个：左 leftCols、右 rightCols。
const leftSeats = computed(() => visibleSeats.value.filter((_, i) => (i % seatsPerRow.value) < leftCols.value))
const rightSeats = computed(() => visibleSeats.value.filter((_, i) => (i % seatsPerRow.value) >= leftCols.value))

function matchFilter(s: BoardSeat): boolean {
  if (filter.value === 'present') return s.statusKey === 'present'
  if (filter.value === 'pending') return s.statusKey === 'pending'
  if (filter.value === 'exception')
    return ['late', 'early_leave', 'leave', 'absent'].includes(s.statusKey)
  return true
}
function nameMatch(s: BoardSeat): boolean {
  const ql = q.value.trim().toLowerCase()
  if (!ql) return false
  return s.name.toLowerCase().includes(ql) || s.sub.toLowerCase().includes(ql)
}
function isDim(s: BoardSeat): boolean {
  return !matchFilter(s) || (!!q.value.trim() && !nameMatch(s))
}
function isHit(s: BoardSeat): boolean {
  return nameMatch(s)
}

// ===== 框选（marquee）+ 右键批量菜单：沿用仪表盘蓝本 =====
const roomRef = ref<HTMLElement | null>(null)
const selectedKeys = ref<Set<string>>(new Set())
const selection = reactive({ active: false, startX: 0, startY: 0, currentX: 0, currentY: 0 })
let isBoxSelecting = false
let preExisting: string[] = []
const DRAG_THRESHOLD = 4
// 控件类：点击它们时不动选区、不框选（让它们自己的点击/下拉/输入生效）
const multiSelectMode = ref(false)
const CONTROL_SEL = ['.el-dropdown', '.el-button', 'button', 'input', '.el-input-number', '.context-menu', '.el-popper', '.seg', '.seat-search', '.per-row', '.multi-batch-bar'].join(',')

function toggleMultiSelectMode() {
  multiSelectMode.value = !multiSelectMode.value
  if (!multiSelectMode.value) {
    selectedKeys.value = new Set()
    ctxMenu.visible = false
  }
}

function selectAllVisible() {
  const keys = visibleSeats.value.filter(s => !isDim(s)).map(s => s.key)
  selectedKeys.value = new Set(keys)
}

function clearSelection() {
  selectedKeys.value = new Set()
}

function onRoomClickCapture(e: MouseEvent) {
  if (!multiSelectMode.value) return
  const desk = (e.target as HTMLElement | null)?.closest('.desk[data-seat-key]') as HTMLElement | null
  if (!desk) return
  const key = desk.dataset.seatKey
  if (!key) return
  e.preventDefault()
  e.stopPropagation()
  const next = new Set(selectedKeys.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  selectedKeys.value = next
}

function openBatchMenuFromBar(e: MouseEvent) {
  const targets = visibleSeats.value.filter(s => selectedKeys.value.has(s.key))
  if (!targets.length) return
  menuTargets.value = targets
  if (!menuItems.value.length) return
  const rect = (e.currentTarget as HTMLElement | null)?.getBoundingClientRect()
  ctxMenu.x = rect ? rect.left : e.clientX
  ctxMenu.y = rect ? rect.bottom + 6 : e.clientY
  ctxMenu.visible = true
}

const selectionStyle = computed(() => ({
  left: Math.min(selection.startX, selection.currentX) + 'px',
  top: Math.min(selection.startY, selection.currentY) + 'px',
  width: Math.abs(selection.currentX - selection.startX) + 'px',
  height: Math.abs(selection.currentY - selection.startY) + 'px',
}))

function onBoardMouseDown(e: MouseEvent) {
  if (multiSelectMode.value) return
  if (e.button !== 0) return
  const t = e.target as HTMLElement | null
  if (!t || t.closest(CONTROL_SEL)) return        // 操作控件：不动选区
  const additive = e.ctrlKey || e.metaKey
  if (t.closest('.desk')) {
    // 左键点座位：清空框选（单座操作意图），放行其左键下拉，不起框选
    if (!additive) selectedKeys.value = new Set()
    return
  }
  // 空白处（整块看板）：清空（非追加）+ 起手框选
  e.preventDefault()
  isBoxSelecting = true
  selection.startX = e.clientX; selection.startY = e.clientY
  selection.currentX = e.clientX; selection.currentY = e.clientY
  selection.active = false
  preExisting = additive ? [...selectedKeys.value] : []
  if (!additive) selectedKeys.value = new Set()
  window.addEventListener('mousemove', onBoxMove)
  window.addEventListener('mouseup', onBoxUp)
}
function onBoxMove(e: MouseEvent) {
  if (!isBoxSelecting) return
  selection.currentX = e.clientX; selection.currentY = e.clientY
  if (!selection.active) {
    if (Math.abs(e.clientX - selection.startX) < DRAG_THRESHOLD &&
        Math.abs(e.clientY - selection.startY) < DRAG_THRESHOLD) return
    selection.active = true
  }
  recomputeBox()
}
function onBoxUp() {
  if (!isBoxSelecting) return
  isBoxSelecting = false; selection.active = false
  window.removeEventListener('mousemove', onBoxMove)
  window.removeEventListener('mouseup', onBoxUp)
}
function recomputeBox() {
  const root = roomRef.value
  if (!root) return
  const L = Math.min(selection.startX, selection.currentX)
  const T = Math.min(selection.startY, selection.currentY)
  const R = Math.max(selection.startX, selection.currentX)
  const B = Math.max(selection.startY, selection.currentY)
  const hits = new Set<string>(preExisting)
  root.querySelectorAll('.desk[data-seat-key]:not(.dim)').forEach((el) => {
    const r = (el as HTMLElement).getBoundingClientRect()
    if (r.right > L && r.left < R && r.bottom > T && r.top < B) {
      const k = (el as HTMLElement).dataset.seatKey
      if (k) hits.add(k)
    }
  })
  selectedKeys.value = hits
}
onBeforeUnmount(() => {
  window.removeEventListener('mousemove', onBoxMove)
  window.removeEventListener('mouseup', onBoxUp)
})

// 右键批量菜单
const ctxMenu = reactive({ visible: false, x: 0, y: 0 })
const menuTargets = ref<BoardSeat[]>([])

function onSeatContextMenu(e: MouseEvent, seat: BoardSeat) {
  if (selectedKeys.value.has(seat.key) && selectedKeys.value.size > 1) {
    menuTargets.value = visibleSeats.value.filter(s => selectedKeys.value.has(s.key))
  } else {
    selectedKeys.value = new Set([seat.key])
    menuTargets.value = [seat]
  }
  if (!menuItems.value.length) return
  ctxMenu.x = e.clientX; ctxMenu.y = e.clientY; ctxMenu.visible = true
}
function fireBatch(cmd: string) {
  emit('batch', { cmd, seats: menuTargets.value.slice() })
}
const menuHeader = computed(() => menuTargets.value.length > 1 ? `已选 ${menuTargets.value.length} 人` : undefined)
const menuItems = computed<ContextMenuItem[]>(() => {
  const seats = menuTargets.value
  const hasPresent = seats.some(s => s.statusKey === 'present')
  const hasBinding = seats.some(s => s.hasBinding)
  const hasRoster = seats.some(s => s.mode === 'roster')
  const hasPendingCheckout = seats.some(s => s.hasBinding && s.checkoutOpen && !s.checkedOutAt)
  const hasForce = seats.some(s => s.forceActive && s.deviceId)
  const items: ContextMenuItem[] = []
  if (hasPresent) items.push({ label: '批量补课', action: () => fireBatch('makeup') })
  if (hasPendingCheckout) items.push({ label: '批量代签退', action: () => fireBatch('proxy-checkout') })
  if (hasForce) items.push({ label: '取消强制签到', action: () => fireBatch('cancel-force') })
  if (hasBinding) items.push({ label: '批量解绑', action: () => fireBatch('unbind'), danger: true })
  if (hasRoster) {
    if (items.length) items.push({ separator: true })
    items.push({
      label: '批量标记状态',
      children: [
        { label: '补签（计出勤）', action: () => fireBatch('present') },
        { label: '请假', action: () => fireBatch('leave') },
        { label: '缺勤', action: () => fireBatch('absent') },
        { label: '迟到', action: () => fireBatch('late') },
        { label: '早退', action: () => fireBatch('early_leave') },
        { separator: true },
        { label: '清除标记', action: () => fireBatch('auto') },
      ],
    })
  }
  return items
})
</script>

<style scoped>
.lsb :deep(.el-card__body) { padding: 18px 20px; }
.lsb-grid { display: grid; grid-template-columns: 248px 1fr; gap: 22px; align-items: start; }
@media (max-width: 1080px) { .lsb-grid { grid-template-columns: 1fr; } }

/* summary */
.summary { padding-top: 4px; }
.ring-wrap { position: relative; width: 148px; height: 148px; margin: 0 auto 6px; }
.ring-fg { transition: stroke-dashoffset .8s cubic-bezier(.2, .8, .2, 1); }
.ring-center { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; }
.ring-center .pct { font-size: 34px; font-weight: 700; line-height: 1; font-variant-numeric: tabular-nums; }
.ring-center .lbl { font-size: 12px; color: var(--text-muted); margin-top: 4px; }
.ring-foot { text-align: center; font-size: 13px; margin-top: 2px; }
.ring-foot b { font-size: 17px; color: var(--success); font-variant-numeric: tabular-nums; }
.tiles { display: grid; grid-template-columns: 1fr 1fr; gap: 9px; margin-top: 16px; }
.tile { background: var(--bg-dark); border: 1px solid var(--border-color); border-radius: var(--radius-sm); padding: 9px 11px; }
.tile .n { font-size: 20px; font-weight: 700; line-height: 1; font-variant-numeric: tabular-nums; }
.tile .t { font-size: 12px; color: var(--text-muted); margin-top: 4px; }

/* seats */
.seats-bar { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 14px; flex-wrap: wrap; }
.seg { display: flex; background: var(--bg-dark); border: 1px solid var(--border-color); border-radius: 9px; padding: 3px; }
.seg button { appearance: none; border: none; background: none; font-family: inherit; cursor: pointer; padding: 5px 13px; border-radius: 7px; font-size: 12.5px; color: var(--text-muted); transition: .15s; }
.seg button.on { background: var(--bg-hover); color: var(--text-primary); box-shadow: var(--shadow-sm); }
.seat-search { width: 200px; }
.per-row { display: inline-flex; align-items: center; gap: 6px; }
.per-row-lbl { font-size: 12.5px; color: var(--text-muted); }
.per-row :deep(.el-input-number) { width: 96px; }
.empty-toggle :deep(.el-checkbox__label) { font-size: 12.5px; color: var(--text-muted); }

.room { display: flex; gap: 26px; align-items: flex-start; }
.aisle { width: 0; }
.block { display: grid; gap: 10px; flex: 1; align-content: start; }  /* 列数由每排人数动态内联设置 */
.multi-batch-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  margin-bottom: 12px;
  border-radius: var(--radius-sm);
  border: 1px solid color-mix(in srgb, var(--brand) 38%, var(--line));
  background: color-mix(in srgb, var(--brand) 8%, var(--surface));
  font-size: 13px;
}
.multi-batch-info b {
  color: var(--brand);
  font-variant-numeric: tabular-nums;
}
.multi-batch-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
@media (max-width: 680px) {
  .lsb :deep(.el-card__body) { padding: 12px; }
  .seat-search { width: 100%; }
  .room { flex-direction: column; gap: 10px; align-items: stretch; }
  .block { width: 100%; }
  .legend .hint { margin-left: 0; width: 100%; }
}
.room-empty { padding: 30px 0; }

.legend { display: flex; gap: 18px; flex-wrap: wrap; align-items: center; margin-top: 16px; padding-top: 14px; border-top: 1px solid var(--border-color); font-size: 12px; color: var(--text-muted); }
.legend i { display: inline-flex; align-items: center; gap: 6px; font-style: normal; }
.legend i::before { content: ""; width: 9px; height: 9px; border-radius: 50%; background: var(--c); }
.legend .hint { margin-left: auto; }
.muted { color: var(--text-muted); }
.sort-trigger { display: inline-flex; align-items: center; gap: 2px; font-size: 12.5px; color: var(--text-muted); cursor: pointer; padding: 4px 6px; border-radius: 6px; }
.sort-trigger:hover { background: var(--bg-hover); color: var(--text-primary); }
.sort-caret { font-size: 12px; }
.room { position: relative; }
.selection-rect { position: fixed; z-index: 50; border: 1px solid var(--accent); background: color-mix(in oklch, var(--accent), transparent 85%); pointer-events: none; border-radius: 2px; }
</style>

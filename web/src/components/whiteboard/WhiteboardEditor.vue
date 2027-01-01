<script setup lang="ts">
import { computed, nextTick, onActivated, onBeforeUnmount, onDeactivated, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { canCaptureScreen, captureScreenFrame, type CapturedFrame } from './screenCapture'
import ScreenCaptureModal from './ScreenCaptureModal.vue'
import {
  countPoints,
  countStrokes,
  createDocument,
  extractPages,
  MAX_COORD,
  MAX_EXTRA_PAGES,
  MAX_FILE_BYTES,
  MAX_IMAGES,
  MAX_IMAGE_SRC_CHARS,
  MAX_POINTS,
  MAX_SHAPES,
  MAX_STROKES,
  MAX_TEXTS,
  newId,
  packPages,
  parseDocument,
  type BoardPage,
  type BoardPattern,
  type BoardTheme,
  type BrushKind,
  type ImageItem,
  type Point,
  type ShapeItem,
  type ShapeKind,
  type Stroke,
  type TextItem,
  type WhiteboardDocument,
} from './document'
import {
  boxIntersectsLasso,
  BRUSH_META,
  drawSmoothPath,
  hexToRgba,
  hitTestBox,
  hitTestStroke,
  imageBounds,
  PALETTE,
  PATTERN_LIST,
  rectIntersects,
  renderBackground,
  renderPageThumbnail,
  renderShape,
  renderStroke,
  renderText,
  SHAPE_LIST,
  shapeBounds,
  sortInkItems,
  strokeBounds,
  strokeIntersectsLasso,
  textBounds,
  THEMES,
  type BBox,
  type Camera,
  type LaserPoint,
} from './engine/render'
import { scaleSvgPath, translateSvgPath } from './engine/svgPath'
import {
  captureLiveStreamToCanvas,
  listCameraDevices,
  openCameraLiveStream,
  openDisplayLiveStream,
  stopLiveStreamItem,
  type LiveStreamItem,
} from './engine/liveStream'

type ToolKind = 'select' | 'hand' | 'pen' | 'eraser' | 'shape' | 'text' | 'laser'
type EraserMode = 'pixel' | 'stroke' | 'area'
type PenSlot = { brush: BrushKind | 'laser'; color: string; width: number }
type FullPage = Required<BoardPage>
type PageSnapshot = { strokes: Stroke[]; shapes: ShapeItem[]; texts: TextItem[]; images: ImageItem[] }
type FullscreenRestoreState = { active: boolean; native: boolean }
type ResizeHandleKind = 'nw' | 'ne' | 'sw' | 'se' | 'n' | 's' | 'w' | 'e'
type SelectionHandle = {
  kind: ResizeHandleKind
  x: number
  y: number
  ax: number
  ay: number
  cursor: string
  isCorner: boolean
}

const props = withDefaults(
  defineProps<{
    modelValue?: WhiteboardDocument
    readonly?: boolean
    allowFiles?: boolean
    collaborative?: boolean
    allowEraser?: boolean
    notice?: string
  }>(),
  {
    readonly: false,
    allowFiles: true,
    collaborative: false,
    allowEraser: true,
    notice: '',
  },
)

const emit = defineEmits<{
  'update:modelValue': [document: WhiteboardDocument]
  'import-document': [document: WhiteboardDocument]
  'stroke': [stroke: Stroke]
}>()

const documentState = shallowRef<WhiteboardDocument>(props.modelValue || createDocument())
const pages = ref<FullPage[]>(extractPages(documentState.value))
const pageIndex = ref(0)

const container = ref<HTMLElement>()
const board = ref<HTMLCanvasElement>()
const spotCanvas = ref<HTMLCanvasElement>()
const brushPreviewCanvas = ref<HTMLCanvasElement>()
const jsonFileInput = ref<HTMLInputElement>()
const imgFileInput = ref<HTMLInputElement>()
const textEditorEl = ref<HTMLTextAreaElement>()
const slideWrapEl = ref<HTMLElement>()
const slideKnobEl = ref<HTMLElement>()

const error = ref('')
const toastMsg = ref('')
const redrawVersion = ref(0)
const isDrawing = ref(false)
const zenMode = ref(false)
const isFullscreen = ref(false)
const openPopover = ref<'' | 'menu' | 'pen' | 'eraser' | 'shape' | 'media' | 'live' | 'bg' | 'widgets' | 'pages'>('')
const helpOpen = ref(false)
const zoomHudVisible = ref(false)
const pageThumbs = ref<string[]>([])

// Screen capture crop modal state
const captureModalOpen = ref(false)
const capturedFrame = ref<CapturedFrame | null>(null)
const capturingScreen = ref(false)
let captureReturnFullscreen: FullscreenRestoreState | null = null
let localImgReturnFullscreen: FullscreenRestoreState | null = null
let pendingNativeFsCleanup: (() => void) | null = null
let pendingLocalImgFocusCleanup: (() => void) | null = null

// Ephemeral real-time live streams rendered in world coordinates beneath committed ink
const MAX_LIVE_STREAMS = 2
const liveStreams = ref<LiveStreamItem[]>([])
const liveBusy = ref(false)
const cameraDevices = ref<Array<{ deviceId: string; label: string }>>([])
const selectedCameraId = ref('')
const liveTick = ref(0)
let liveFallbackRaf = 0
let liveResizeSnapshot: Map<string, { x: number; y: number; w: number; h: number }> | null = null

const camera = reactive<Camera>({ x: 500, y: 300, zoom: 1 })
const tool = ref<ToolKind>('pen')
const activeSlot = ref(0)
const penSlots = reactive<PenSlot[]>([
  { brush: 'chalk', color: '#f4f6ee', width: 6 },
  { brush: 'pen', color: '#fde047', width: 5 },
  { brush: 'highlighter', color: '#fb7185', width: 22 },
])
const eraserMode = ref<EraserMode>('pixel')
const eraserSize = ref(36)
const shapeType = ref<ShapeKind>('line')
const shapeFill = ref(false)
const textSize = ref(28)
const stylusOnly = ref(false)
const palmErase = ref(true)

// Classroom overlay widgets
const spotlightActive = ref(false)
const spotPos = reactive({ x: 400, y: 300, r: 150, dragging: false })
const curtainActive = ref(false)
const curtainHeight = ref(240)
const timerActive = ref(false)
const timerSec = ref(180)
const timerRunning = ref(false)
let timerHandle: ReturnType<typeof setInterval> | undefined

// Inline text editor state
const textEditor = reactive({
  visible: false,
  left: 0,
  top: 0,
  fontSize: 28,
  color: '#f4f6ee',
  value: '',
  wx: 500,
  wy: 300,
  editingId: '' as string,
})

// Selection bar position & capabilities
const selBar = reactive({
  show: false,
  left: 0,
  top: 0,
  canReorder: false,
  canRecolor: false,
  currentColor: '' as string,
})
const recolorPickerOpen = ref(false)
const selectHoverCursor = ref('default')
let recolorCustomUndoPushed = false
let wasNativeFullscreen = false

// Slide-to-clear state
const slideDx = ref(0)
let slideDragging = false
let slideStartX = 0
let slideMax = 0

// Per-page undo/redo stacks (non-collaborative)
const undoStacks = new Map<string, PageSnapshot[]>()
const redoStacks = new Map<string, PageSnapshot[]>()
const historyTick = ref(0)

// Active interactive state & cached GPU layers (avoid re-rendering all committed strokes on every pointermove)
let bgCacheCanvas: HTMLCanvasElement | null = null
let committedInkCanvas: HTMLCanvasElement | null = null
let scratchInkCanvas: HTMLCanvasElement | null = null
let lastBgCacheKey = ''
let lastInkCacheKey = ''
let inkRev = 0
let imgRev = 0
let basePointCount = 0
let cachedBoardRect: { left: number; top: number; width: number; height: number } | null = null
let activeStroke: Stroke | null = null
let activeShape: ShapeItem | null = null
let lassoPoints: Array<[number, number]> | null = null
let marqueeBox: BBox | null = null
const selectedIds = new Set<string>()
const hoveredIds = new Set<string>()
let laserTrail: LaserPoint[] = []
let cursorScreen: { x: number; y: number } | null = null
let spaceDown = false
let shiftDown = false

const activePointers = new Map<number, { x: number; y: number; type: string; ts: number }>()
let primaryPointerId: number | null = null
let interactionMode:
  | null
  | 'pinch'
  | 'pan'
  | 'draw'
  | 'shape'
  | 'stroke-erase'
  | 'area-erase'
  | 'laser'
  | 'drag-sel'
  | 'resize-sel'
  | 'marquee' = null
let pinchStart: { dist: number; zoom: number; worldMid: [number, number] } | null = null
let dragStartWorld: [number, number] = [0, 0]
let dragStartScreen: [number, number] = [0, 0]
let dragCamStart: Camera = { x: 500, y: 300, zoom: 1 }
let resizeAnchor: [number, number] = [0, 0]
let resizeStartCorner: [number, number] = [0, 0]
let resizeSnapshot: PageSnapshot | null = null
let activeResizeHandle: ResizeHandleKind | null = null
let dragBeforeSnap: PageSnapshot | null = null
let dragUndoPending = false
let dragMutatedDoc = false

let frame = 0
let observer: ResizeObserver | undefined
let toastTimer: ReturnType<typeof setTimeout> | undefined
let zoomHudTimer: ReturnType<typeof setTimeout> | undefined

const imageCache = new Map<string, HTMLImageElement>()

const curPage = computed<FullPage>(() => pages.value[pageIndex.value] || pages.value[0])
const visibleLiveStreams = computed<LiveStreamItem[]>(() => {
  const pid = curPage.value?.id
  return liveStreams.value.filter(ls => ls.pinnedAllPages || ls.pageId === pid)
})
const hasActiveLiveStream = computed(() => liveStreams.value.length > 0)
const liveOverlays = computed(() => {
  void liveTick.value
  void camera.x
  void camera.y
  void camera.zoom
  if (zenMode.value || isDrawing.value || props.readonly || props.collaborative) return []
  const rect = getBoardRect()
  return visibleLiveStreams.value.map(item => {
    const [left, top] = worldToScreen(item.x, item.y)
    const [right] = worldToScreen(item.x + item.w, item.y)
    const cx = Math.max(150, Math.min(rect.width - 150, (left + right) / 2))
    const ty = Math.max(58, Math.min(rect.height - 96, top > 64 ? top - 36 : top + 8))
    return { item, left: cx, top: ty }
  })
})
const curPen = computed<PenSlot>(() => penSlots[activeSlot.value])
const currentTheme = computed(() => THEMES[curPage.value.theme] || THEMES.blackboard)
const zoomPercent = computed(() => `${Math.round(camera.zoom * 100)}%`)
const totalElementsOnCurrentPage = computed(
  () =>
    curPage.value.strokes.length +
    curPage.value.shapes.length +
    curPage.value.texts.length +
    curPage.value.images.length,
)
const canUndo = computed(() => {
  void historyTick.value
  return (undoStacks.get(curPage.value.id)?.length || 0) > 0
})
const canRedo = computed(() => {
  void historyTick.value
  return (redoStacks.get(curPage.value.id)?.length || 0) > 0
})
const formattedTimer = computed(() => {
  const m = String(Math.floor(timerSec.value / 60)).padStart(2, '0')
  const s = String(timerSec.value % 60).padStart(2, '0')
  return `${m}:${s}`
})
const canvasCursor = computed(() => {
  if (props.readonly) return interactionMode === 'pan' ? 'grabbing' : 'grab'
  if (spaceDown || tool.value === 'hand') return interactionMode === 'pan' ? 'grabbing' : 'grab'
  if (tool.value === 'select') return selectHoverCursor.value
  if (tool.value === 'text') return 'text'
  if (tool.value === 'eraser' && eraserMode.value === 'pixel') return 'none'
  return 'crosshair'
})
const eraserLabel = computed(() =>
  eraserMode.value === 'pixel' ? '橡皮' : eraserMode.value === 'stroke' ? '整笔擦' : '圈擦',
)
const eraserDesc = computed(() =>
  eraserMode.value === 'pixel'
    ? '精准局部擦除（不损背景和贴图）'
    : eraserMode.value === 'stroke'
      ? '划过笔画或图形即整条删除'
      : '画圈或框选，松手整块一键擦除',
)

watch(
  () => props.modelValue,
  value => {
    if (value && value !== documentState.value) {
      const sameDoc = value.id === documentState.value.id
      if (!props.collaborative) cancelActiveInteraction()
      if (!sameDoc) {
        undoStacks.clear()
        redoStacks.clear()
        historyTick.value++
        selectedIds.clear()
        pageIndex.value = 0
      }
      documentState.value = value
      pages.value = extractPages(value)
      if (pageIndex.value >= pages.value.length) pageIndex.value = Math.max(0, pages.value.length - 1)
      inkRev++
      imgRev++
      updateSelectionBar()
      schedule()
    }
  },
)

watch(
  () => props.readonly,
  locked => {
    if (locked) {
      cancelActiveInteraction()
      openPopover.value = ''
    }
  },
)

watch(
  () => props.allowEraser,
  allowed => {
    if (!allowed && tool.value === 'eraser') tool.value = 'pen'
  },
)

function showToast(msg: string) {
  toastMsg.value = msg
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => {
    toastMsg.value = ''
  }, 2400)
}

function getLoadedImage(src: string): HTMLImageElement | null {
  if (typeof Image === 'undefined') return null
  let img = imageCache.get(src)
  if (!img) {
    img = new Image()
    img.onload = () => {
      imgRev++
      schedule()
    }
    img.src = src
    imageCache.set(src, img)
  }
  return img
}

function cloneSnapshot(p: FullPage): PageSnapshot {
  return {
    strokes: JSON.parse(JSON.stringify(p.strokes)),
    shapes: JSON.parse(JSON.stringify(p.shapes)),
    texts: JSON.parse(JSON.stringify(p.texts)),
    images: JSON.parse(JSON.stringify(p.images)),
  }
}

function pushUndoSnapshot(page: FullPage, snapshot: PageSnapshot) {
  if (props.collaborative) return
  let stack = undoStacks.get(page.id)
  if (!stack) {
    stack = []
    undoStacks.set(page.id, stack)
  }
  stack.push(snapshot)
  if (stack.length > 80) stack.shift()
  redoStacks.set(page.id, [])
  historyTick.value++
}

function pushUndo(page: FullPage) {
  if (props.collaborative) return
  pushUndoSnapshot(page, cloneSnapshot(page))
}

function commitDocument(incrementalStroke?: Stroke) {
  const next = packPages(documentState.value, pages.value)
  documentState.value = next
  emit('update:modelValue', next)
  redrawVersion.value++
  if (incrementalStroke && committedInkCanvas && lastInkCacheKey && !hoveredIds.size) {
    const ic = committedInkCanvas.getContext('2d')
    const rect = getBoardRect()
    const dpr = Math.min(window.devicePixelRatio || 1, 2)
    if (ic) {
      ic.save()
      ic.setTransform(dpr, 0, 0, dpr, 0, 0)
      ic.translate(rect.width / 2, rect.height / 2)
      ic.scale(camera.zoom, camera.zoom)
      ic.translate(-camera.x, -camera.y)
      renderStroke(ic, incrementalStroke, false)
      ic.restore()
    } else {
      inkRev++
    }
  } else {
    inkRev++
    imgRev++
  }
  updateSelectionBar()
  schedule()
}

function round1(n: number): number {
  return Math.round(n * 10) / 10
}
function clampCoord(n: number): number {
  return Math.max(-MAX_COORD, Math.min(MAX_COORD, round1(n)))
}

function refreshBoardRect() {
  const rect = board.value?.getBoundingClientRect()
  cachedBoardRect = rect && rect.width && rect.height ? { left: rect.left, top: rect.top, width: rect.width, height: rect.height } : null
}

function getBoardRect() {
  if (cachedBoardRect) return cachedBoardRect
  const rect = board.value?.getBoundingClientRect()
  return rect && rect.width && rect.height ? rect : { left: 0, top: 0, width: 1000, height: 600 }
}

function screenToWorld(clientX: number, clientY: number): [number, number] {
  const rect = getBoardRect()
  const sx = clientX - rect.left
  const sy = clientY - rect.top
  return [
    clampCoord((sx - rect.width / 2) / camera.zoom + camera.x),
    clampCoord((sy - rect.height / 2) / camera.zoom + camera.y),
  ]
}

function worldToScreen(wx: number, wy: number): [number, number] {
  const rect = getBoardRect()
  return [(wx - camera.x) * camera.zoom + rect.width / 2, (wy - camera.y) * camera.zoom + rect.height / 2]
}

function schedule() {
  if (!frame) {
    frame = requestAnimationFrame(() => {
      frame = 0
      draw()
    })
  }
}

function getSelectionBounds(measureCtx?: CanvasRenderingContext2D | null): BBox | null {
  if (!selectedIds.size) return null
  const p = curPage.value
  let minX = Infinity
  let minY = Infinity
  let maxX = -Infinity
  let maxY = -Infinity
  const grow = (b: BBox) => {
    if (b.x < minX) minX = b.x
    if (b.y < minY) minY = b.y
    if (b.x + b.w > maxX) maxX = b.x + b.w
    if (b.y + b.h > maxY) maxY = b.y + b.h
  }
  for (const s of p.strokes) if (selectedIds.has(s.id)) grow(strokeBounds(s))
  for (const sh of p.shapes) if (selectedIds.has(sh.id)) grow(shapeBounds(sh))
  for (const tx of p.texts) if (selectedIds.has(tx.id)) grow(textBounds(tx, measureCtx))
  for (const im of p.images) if (selectedIds.has(im.id)) grow(imageBounds(im))
  for (const ls of visibleLiveStreams.value) {
    if (selectedIds.has(ls.id) && !ls.locked) grow({ x: ls.x, y: ls.y, w: ls.w, h: ls.h })
  }
  if (!Number.isFinite(minX)) return null
  return { x: minX, y: minY, w: maxX - minX, h: maxY - minY }
}

function getPageZBounds(p: FullPage): { minZ: number; maxZ: number; hasZ: boolean } {
  let minZ = Infinity
  let maxZ = -Infinity
  let hasZ = false
  const visit = (z: number | undefined, fallback: number) => {
    if (typeof z === 'number') hasZ = true
    const v = typeof z === 'number' ? z : fallback
    if (v < minZ) minZ = v
    if (v > maxZ) maxZ = v
  }
  for (const sh of p.shapes) visit(sh.z, 100)
  for (const st of p.strokes) visit(st.z, 200)
  for (const tx of p.texts) visit(tx.z, 600)
  for (const im of p.images) visit(im.z, 0)
  if (!Number.isFinite(minZ)) return { minZ: 100, maxZ: 300, hasZ: false }
  return { minZ, maxZ, hasZ }
}

function getSelectionSummary() {
  const p = curPage.value
  let strokes = 0
  let shapes = 0
  let texts = 0
  let images = 0
  let live = 0
  const colors = new Set<string>()
  for (const s of p.strokes) {
    if (selectedIds.has(s.id) && s.tool === 'pen') {
      strokes++
      colors.add(s.color.toLowerCase())
    }
  }
  for (const sh of p.shapes) {
    if (selectedIds.has(sh.id)) {
      shapes++
      colors.add(sh.color.toLowerCase())
    }
  }
  for (const tx of p.texts) {
    if (selectedIds.has(tx.id)) {
      texts++
      colors.add(tx.color.toLowerCase())
    }
  }
  for (const im of p.images) {
    if (selectedIds.has(im.id)) images++
  }
  for (const ls of visibleLiveStreams.value) {
    if (selectedIds.has(ls.id) && !ls.locked) live++
  }
  const hasInk = strokes + shapes + texts > 0
  const hasImage = images > 0
  const hasDocItems = hasInk || hasImage
  const commonColor = colors.size === 1 ? Array.from(colors)[0] : ''
  return { strokes, shapes, texts, images, live, hasInk, hasImage, hasDocItems, commonColor }
}

function getSelectionHandles(selBox: BBox, zoom: number): SelectionHandle[] {
  const x1 = selBox.x
  const y1 = selBox.y
  const x2 = selBox.x + selBox.w
  const y2 = selBox.y + selBox.h
  const cx = x1 + selBox.w / 2
  const cy = y1 + selBox.h / 2
  const handles: SelectionHandle[] = [
    { kind: 'nw', x: x1, y: y1, ax: x2, ay: y2, cursor: 'nwse-resize', isCorner: true },
    { kind: 'ne', x: x2, y: y1, ax: x1, ay: y2, cursor: 'nesw-resize', isCorner: true },
    { kind: 'sw', x: x1, y: y2, ax: x2, ay: y1, cursor: 'nesw-resize', isCorner: true },
    { kind: 'se', x: x2, y: y2, ax: x1, ay: y1, cursor: 'nwse-resize', isCorner: true },
  ]
  if (selBox.w >= 20 / zoom && selBox.h >= 20 / zoom) {
    handles.push(
      { kind: 'n', x: cx, y: y1, ax: cx, ay: y2, cursor: 'ns-resize', isCorner: false },
      { kind: 's', x: cx, y: y2, ax: cx, ay: y1, cursor: 'ns-resize', isCorner: false },
      { kind: 'w', x: x1, y: cy, ax: x2, ay: cy, cursor: 'ew-resize', isCorner: false },
      { kind: 'e', x: x2, y: cy, ax: x1, ay: cy, cursor: 'ew-resize', isCorner: false },
    )
  }
  return handles
}

function findSelectionHandle(selBox: BBox, wx: number, wy: number, zoom: number): SelectionHandle | null {
  const handles = getSelectionHandles(selBox, zoom)
  const cornerTol = 16 / zoom
  const edgeTol = 14 / zoom
  for (const h of handles) {
    if (h.isCorner && Math.hypot(wx - h.x, wy - h.y) <= cornerTol) return h
  }
  for (const h of handles) {
    if (!h.isCorner && Math.hypot(wx - h.x, wy - h.y) <= edgeTol) return h
  }
  return null
}

function updateSelectionBar(measureCtx?: CanvasRenderingContext2D | null) {
  const summary = getSelectionSummary()
  if (tool.value !== 'select' || props.readonly || props.collaborative || !summary.hasDocItems) {
    selBar.show = false
    recolorPickerOpen.value = false
    return
  }
  const ctx = measureCtx ?? board.value?.getContext('2d') ?? null
  const box = getSelectionBounds(ctx)
  if (!box) {
    selBar.show = false
    recolorPickerOpen.value = false
    return
  }
  const rect = getBoardRect()
  const [sx, topY] = worldToScreen(box.x + box.w / 2, box.y)
  const [, bottomY] = worldToScreen(box.x + box.w / 2, box.y + box.h)
  const left = Math.max(118, Math.min(rect.width - 118, sx))
  let top = topY - 48
  if (top < 66) {
    const belowTop = bottomY + 14
    top = belowTop <= rect.height - 120 ? belowTop : 66
  }

  for (const ov of liveOverlays.value) {
    const nearX = Math.abs(left - ov.left) < 250
    const nearY = Math.abs(top - ov.top) < 40
    if (nearX && nearY) {
      const candidateAbove = ov.top - 44
      const candidateBelow = ov.top + 44
      if (candidateAbove >= 62) top = candidateAbove
      else if (candidateBelow <= rect.height - 110) top = candidateBelow
    }
  }

  selBar.show = true
  selBar.left = left
  selBar.top = Math.max(62, Math.min(rect.height - 108, top))
  selBar.canRecolor = summary.hasInk
  selBar.canReorder = summary.hasInk || (summary.hasImage && curPage.value.images.length > 1)
  selBar.currentColor = summary.commonColor
  if (!selBar.canRecolor) recolorPickerOpen.value = false
}

function draw() {
  const canvas = board.value
  if (!canvas) return
  const rect = cachedBoardRect || canvas.getBoundingClientRect()
  if (!rect.width || !rect.height) return
  const ctx = canvas.getContext('2d')
  if (!ctx) return

  const dpr = Math.min(window.devicePixelRatio || 1, 2)
  const pw = Math.round(rect.width * dpr)
  const ph = Math.round(rect.height * dpr)
  if (canvas.width !== pw || canvas.height !== ph) {
    canvas.width = pw
    canvas.height = ph
    lastBgCacheKey = ''
    lastInkCacheKey = ''
  }
  if (!bgCacheCanvas) bgCacheCanvas = window.document.createElement('canvas')
  if (bgCacheCanvas.width !== pw || bgCacheCanvas.height !== ph) {
    bgCacheCanvas.width = pw
    bgCacheCanvas.height = ph
    lastBgCacheKey = ''
  }
  if (!committedInkCanvas) committedInkCanvas = window.document.createElement('canvas')
  if (committedInkCanvas.width !== pw || committedInkCanvas.height !== ph) {
    committedInkCanvas.width = pw
    committedInkCanvas.height = ph
    lastInkCacheKey = ''
  }

  const bgCtx = bgCacheCanvas.getContext('2d')
  const inkCtx = committedInkCanvas.getContext('2d')
  const page = curPage.value
  const { x: camX, y: camY, zoom } = camera
  const camKey = `${camX.toFixed(2)},${camY.toFixed(2)},${zoom.toFixed(4)}`
  const hoverKey = hoveredIds.size ? Array.from(hoveredIds).join(',') : ''

  // L1: Cached background + subject pattern + images
  const bgKey = `${pw}x${ph}|${page.id}|${page.theme}|${page.pattern}|${camKey}|${page.images.length}|${imgRev}|${hoverKey}`
  if (bgCtx) {
    if (bgKey !== lastBgCacheKey) {
      bgCtx.setTransform(dpr, 0, 0, dpr, 0, 0)
      renderBackground(bgCtx, rect.width, rect.height, page.theme, page.pattern, camera)
      if (page.images.length) {
        bgCtx.save()
        bgCtx.translate(rect.width / 2, rect.height / 2)
        bgCtx.scale(zoom, zoom)
        bgCtx.translate(-camX, -camY)
        for (const im of page.images) {
          const img = getLoadedImage(im.src)
          if (img && img.complete && img.naturalWidth) {
            bgCtx.save()
            if (typeof im.opacity === 'number' && im.opacity < 1) bgCtx.globalAlpha *= im.opacity
            bgCtx.drawImage(img, im.x, im.y, im.w, im.h)
            bgCtx.restore()
            if (hoveredIds.has(im.id)) {
              bgCtx.strokeStyle = '#fb7185'
              bgCtx.lineWidth = 3 / zoom
              bgCtx.strokeRect(im.x, im.y, im.w, im.h)
            }
          }
        }
        bgCtx.restore()
      }
      lastBgCacheKey = bgKey
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0)
    ctx.drawImage(bgCacheCanvas, 0, 0)
  } else {
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    renderBackground(ctx, rect.width, rect.height, page.theme, page.pattern, camera)
  }

  // L1.5: Real-time live streams rendered in world space BELOW committed ink so annotations sit on top
  const curStreams = visibleLiveStreams.value
  if (curStreams.length) {
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    ctx.save()
    ctx.translate(rect.width / 2, rect.height / 2)
    ctx.scale(zoom, zoom)
    ctx.translate(-camX, -camY)
    for (const ls of curStreams) {
      const src = ls.paused && ls.frozenCanvas ? ls.frozenCanvas : ls.videoEl
      const ready = src instanceof HTMLVideoElement ? src.readyState >= 2 && src.videoWidth > 0 : src.width > 0
      ctx.save()
      if (ls.opacity < 1) ctx.globalAlpha *= ls.opacity
      if (ready) {
        ctx.drawImage(src, ls.x, ls.y, ls.w, ls.h)
      } else {
        ctx.fillStyle = 'rgba(15, 23, 42, 0.82)'
        ctx.fillRect(ls.x, ls.y, ls.w, ls.h)
      }
      ctx.strokeStyle = ls.paused ? 'rgba(251, 191, 36, 0.85)' : 'rgba(56, 189, 248, 0.72)'
      ctx.lineWidth = 2 / zoom
      ctx.strokeRect(ls.x, ls.y, ls.w, ls.h)
      ctx.restore()
    }
    ctx.restore()
  }

  // L2: Cached committed ink layer (NEVER re-rendered during pointermove!)
  const inkKey = `${pw}x${ph}|${page.id}|${camKey}|${inkRev}|${hoverKey}`
  if (inkCtx) {
    if (inkKey !== lastInkCacheKey) {
      inkCtx.setTransform(1, 0, 0, 1, 0, 0)
      inkCtx.clearRect(0, 0, pw, ph)
      inkCtx.setTransform(dpr, 0, 0, dpr, 0, 0)
      inkCtx.save()
      inkCtx.translate(rect.width / 2, rect.height / 2)
      inkCtx.scale(zoom, zoom)
      inkCtx.translate(-camX, -camY)
      for (const entry of sortInkItems(page)) {
        if (entry.kind === 'shape') renderShape(inkCtx, entry.item, hoveredIds.has(entry.item.id))
        else if (entry.kind === 'stroke') renderStroke(inkCtx, entry.item, hoveredIds.has(entry.item.id))
        else if (entry.kind === 'text') renderText(inkCtx, entry.item, hoveredIds.has(entry.item.id))
      }
      inkCtx.restore()
      lastInkCacheKey = inkKey
    }

    // Active pixel eraser needs destination-out against committed ink without mutating cache
    if (activeStroke && activeStroke.tool === 'eraser') {
      if (!scratchInkCanvas) scratchInkCanvas = window.document.createElement('canvas')
      if (scratchInkCanvas.width !== pw || scratchInkCanvas.height !== ph) {
        scratchInkCanvas.width = pw
        scratchInkCanvas.height = ph
      }
      const sctx = scratchInkCanvas.getContext('2d')
      if (sctx) {
        sctx.setTransform(1, 0, 0, 1, 0, 0)
        sctx.clearRect(0, 0, pw, ph)
        sctx.drawImage(committedInkCanvas, 0, 0)
        sctx.setTransform(dpr, 0, 0, dpr, 0, 0)
        sctx.save()
        sctx.translate(rect.width / 2, rect.height / 2)
        sctx.scale(zoom, zoom)
        sctx.translate(-camX, -camY)
        renderStroke(sctx, activeStroke, false)
        sctx.restore()
        ctx.setTransform(1, 0, 0, 1, 0, 0)
        ctx.drawImage(scratchInkCanvas, 0, 0)
      }
    } else {
      ctx.setTransform(1, 0, 0, 1, 0, 0)
      ctx.drawImage(committedInkCanvas, 0, 0)
      if (activeStroke || activeShape) {
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
        ctx.save()
        ctx.translate(rect.width / 2, rect.height / 2)
        ctx.scale(zoom, zoom)
        ctx.translate(-camX, -camY)
        if (activeStroke) renderStroke(ctx, activeStroke, false)
        if (activeShape) renderShape(ctx, activeShape, false)
        ctx.restore()
      }
    }
  } else {
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    ctx.save()
    ctx.translate(rect.width / 2, rect.height / 2)
    ctx.scale(zoom, zoom)
    ctx.translate(-camX, -camY)
    for (const entry of sortInkItems(page)) {
      if (entry.kind === 'shape') renderShape(ctx, entry.item, hoveredIds.has(entry.item.id))
      else if (entry.kind === 'stroke') renderStroke(ctx, entry.item, hoveredIds.has(entry.item.id))
      else if (entry.kind === 'text') renderText(ctx, entry.item, hoveredIds.has(entry.item.id))
    }
    if (activeStroke) renderStroke(ctx, activeStroke, false)
    if (activeShape) renderShape(ctx, activeShape, false)
    ctx.restore()
  }

  // L3: Interactive overlay (lasso, marquee, selection handles, laser trail, eraser ring)
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.save()
  ctx.translate(rect.width / 2, rect.height / 2)
  ctx.scale(zoom, zoom)
  ctx.translate(-camX, -camY)

  if (lassoPoints && lassoPoints.length > 1) {
    ctx.save()
    ctx.beginPath()
    ctx.moveTo(lassoPoints[0][0], lassoPoints[0][1])
    for (let i = 1; i < lassoPoints.length; i++) ctx.lineTo(lassoPoints[i][0], lassoPoints[i][1])
    ctx.closePath()
    ctx.fillStyle = 'rgba(251, 113, 133, 0.16)'
    ctx.strokeStyle = '#fb7185'
    ctx.lineWidth = 2 / zoom
    ctx.setLineDash([6 / zoom, 4 / zoom])
    ctx.fill()
    ctx.stroke()
    ctx.restore()
  }

  if (marqueeBox) {
    ctx.save()
    ctx.fillStyle = 'rgba(56, 189, 248, 0.14)'
    ctx.strokeStyle = '#38bdf8'
    ctx.lineWidth = 1.5 / zoom
    ctx.setLineDash([5 / zoom, 3 / zoom])
    ctx.fillRect(marqueeBox.x, marqueeBox.y, marqueeBox.w, marqueeBox.h)
    ctx.strokeRect(marqueeBox.x, marqueeBox.y, marqueeBox.w, marqueeBox.h)
    ctx.restore()
  }

  const selBox = getSelectionBounds(ctx)
  if (selBox && tool.value === 'select' && !props.readonly && !props.collaborative) {
    ctx.save()
    ctx.strokeStyle = '#38bdf8'
    ctx.lineWidth = 1.6 / zoom
    ctx.setLineDash([6 / zoom, 4 / zoom])
    ctx.strokeRect(selBox.x, selBox.y, selBox.w, selBox.h)
    ctx.setLineDash([])
    const hs = 8 / zoom
    const handles = getSelectionHandles(selBox, zoom)
    ctx.fillStyle = '#fff'
    ctx.strokeStyle = '#0284c7'
    ctx.lineWidth = 1.8 / zoom
    for (const h of handles) {
      ctx.beginPath()
      if (h.isCorner) {
        ctx.arc(h.x, h.y, hs * 0.65, 0, Math.PI * 2)
      } else if (h.kind === 'n' || h.kind === 's') {
        const pw = hs * 1.4
        const ph = hs * 0.72
        if (typeof ctx.roundRect === 'function') ctx.roundRect(h.x - pw / 2, h.y - ph / 2, pw, ph, ph / 2)
        else ctx.rect(h.x - pw / 2, h.y - ph / 2, pw, ph)
      } else {
        const pw = hs * 0.72
        const ph = hs * 1.4
        if (typeof ctx.roundRect === 'function') ctx.roundRect(h.x - pw / 2, h.y - ph / 2, pw, ph, pw / 2)
        else ctx.rect(h.x - pw / 2, h.y - ph / 2, pw, ph)
      }
      ctx.fill()
      ctx.stroke()
    }
    ctx.restore()
  }

  if (laserTrail.length) {
    const now = performance.now()
    laserTrail = laserTrail.filter(p => now - p.t < 1200)
    if (laserTrail.length > 1) {
      ctx.save()
      ctx.lineCap = 'round'
      ctx.lineJoin = 'round'
      for (let i = 1; i < laserTrail.length; i++) {
        const p0 = laserTrail[i - 1]
        const p1 = laserTrail[i]
        if (p1.brk) continue
        const life = 1 - (now - p1.t) / 1200
        ctx.strokeStyle = `rgba(255, 56, 86, ${life * 0.45})`
        ctx.lineWidth = (14 * life + 3) / zoom
        ctx.beginPath()
        ctx.moveTo(p0.x, p0.y)
        ctx.lineTo(p1.x, p1.y)
        ctx.stroke()
        ctx.strokeStyle = `rgba(255, 240, 244, ${life * 0.95})`
        ctx.lineWidth = (4 * life + 1) / zoom
        ctx.beginPath()
        ctx.moveTo(p0.x, p0.y)
        ctx.lineTo(p1.x, p1.y)
        ctx.stroke()
      }
      const head = laserTrail[laserTrail.length - 1]
      const headLife = 1 - (now - head.t) / 1200
      ctx.fillStyle = `rgba(255, 64, 96, ${headLife})`
      ctx.beginPath()
      ctx.arc(head.x, head.y, 7 / zoom, 0, Math.PI * 2)
      ctx.fill()
      ctx.restore()
    }
    if (laserTrail.length) schedule()
  }

  ctx.restore()

  // Screen-space pixel eraser cursor preview
  if (cursorScreen && !props.readonly && tool.value === 'eraser' && eraserMode.value === 'pixel') {
    const r = (eraserSize.value * zoom) / 2
    ctx.save()
    ctx.beginPath()
    ctx.arc(cursorScreen.x, cursorScreen.y, Math.max(4, r), 0, Math.PI * 2)
    ctx.fillStyle = 'rgba(255, 255, 255, 0.14)'
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.85)'
    ctx.lineWidth = 1.5
    ctx.fill()
    ctx.stroke()
    ctx.restore()
  }

  updateSelectionBar(ctx)
}

function renderBrushPreview() {
  const pc = brushPreviewCanvas.value
  if (!pc) return
  const pctx = pc.getContext('2d')
  if (!pctx) return
  pctx.clearRect(0, 0, pc.width, pc.height)
  const pen = curPen.value
  const pts: Point[] = []
  for (let x = 22; x <= 298; x += 6) {
    const t = (x - 22) / 276
    pts.push([x, 20 + Math.sin(t * Math.PI * 2) * 8, 0.35 + Math.sin(t * Math.PI) * 0.55])
  }
  if (pen.brush === 'laser') {
    pctx.save()
    pctx.strokeStyle = 'rgba(255,56,86,0.45)'
    pctx.lineWidth = 10
    pctx.lineCap = 'round'
    drawSmoothPath(pctx, pts)
    pctx.strokeStyle = '#fff0f4'
    pctx.lineWidth = 3
    drawSmoothPath(pctx, pts)
    pctx.restore()
  } else {
    renderStroke(pctx, {
      id: 'preview',
      tool: 'pen',
      brush: pen.brush,
      color: pen.color,
      width: Math.min(22, pen.width),
      seed: 77,
      points: pts,
    })
  }
}

/* ==================== Pointer & Multi-Touch Pinch Engine ==================== */
function releasePointer(id: number | null) {
  if (id !== null && board.value?.hasPointerCapture(id)) {
    board.value.releasePointerCapture(id)
  }
}

function cancelActiveInteraction() {
  activeStroke = null
  activeShape = null
  lassoPoints = null
  marqueeBox = null
  hoveredIds.clear()
  resizeSnapshot = null
  dragBeforeSnap = null
  dragUndoPending = false
  dragMutatedDoc = false
  activeResizeHandle = null
  liveResizeSnapshot = null
  selectHoverCursor.value = 'default'
  isDrawing.value = false
  interactionMode = null
  pinchStart = null
  releasePointer(primaryPointerId)
  primaryPointerId = null
  activePointers.clear()
  schedule()
}

function startPinch() {
  activeStroke = null
  activeShape = null
  lassoPoints = null
  marqueeBox = null
  hoveredIds.clear()
  isDrawing.value = false
  interactionMode = 'pinch'

  const pts = Array.from(activePointers.values())
  const dx = pts[1].x - pts[0].x
  const dy = pts[1].y - pts[0].y
  const dist = Math.max(10, Math.hypot(dx, dy))
  const midX = (pts[0].x + pts[1].x) / 2
  const midY = (pts[0].y + pts[1].y) / 2
  const worldMid = screenToWorld(midX, midY)
  pinchStart = { dist, zoom: camera.zoom, worldMid }
  schedule()
}

function updatePinch() {
  if (!pinchStart || activePointers.size < 2) return
  const pts = Array.from(activePointers.values())
  const dx = pts[1].x - pts[0].x
  const dy = pts[1].y - pts[0].y
  const dist = Math.max(10, Math.hypot(dx, dy))
  const midX = (pts[0].x + pts[1].x) / 2
  const midY = (pts[0].y + pts[1].y) / 2
  const rect = getBoardRect()
  const sx = midX - rect.left
  const sy = midY - rect.top
  const newZoom = Math.max(0.25, Math.min(5, pinchStart.zoom * (dist / pinchStart.dist)))
  camera.zoom = newZoom
  camera.x = pinchStart.worldMid[0] - (sx - rect.width / 2) / newZoom
  camera.y = pinchStart.worldMid[1] - (sy - rect.height / 2) / newZoom
  flashZoomHud()
  schedule()
}

function hitTestSelected(wx: number, wy: number, tol: number): boolean {
  if (!selectedIds.size) return false
  const p = curPage.value
  const mctx = board.value?.getContext('2d')
  for (const s of p.strokes) {
    if (selectedIds.has(s.id) && hitTestStroke(s, wx, wy, tol)) return true
  }
  for (const sh of p.shapes) {
    if (selectedIds.has(sh.id) && hitTestBox(shapeBounds(sh), wx, wy, tol)) return true
  }
  for (const tx of p.texts) {
    if (selectedIds.has(tx.id) && hitTestBox(textBounds(tx, mctx), wx, wy, tol)) return true
  }
  for (const im of p.images) {
    if (selectedIds.has(im.id) && hitTestBox(imageBounds(im), wx, wy, tol)) return true
  }
  for (const ls of visibleLiveStreams.value) {
    if (selectedIds.has(ls.id) && !ls.locked && hitTestBox({ x: ls.x, y: ls.y, w: ls.w, h: ls.h }, wx, wy, tol)) {
      return true
    }
  }
  return false
}

function hitTestAny(wx: number, wy: number, tol: number): { kind: 'stroke' | 'shape' | 'text' | 'image' | 'live'; id: string } | null {
  const p = curPage.value
  const mctx = board.value?.getContext('2d')
  const ordered = sortInkItems(p)
  for (let i = ordered.length - 1; i >= 0; i--) {
    const entry = ordered[i]
    if (entry.kind === 'text') {
      if (hitTestBox(textBounds(entry.item, mctx), wx, wy, tol)) return { kind: 'text', id: entry.item.id }
    } else if (entry.kind === 'stroke') {
      if (hitTestStroke(entry.item, wx, wy, tol)) return { kind: 'stroke', id: entry.item.id }
    } else if (entry.kind === 'shape') {
      if (hitTestBox(shapeBounds(entry.item), wx, wy, tol)) return { kind: 'shape', id: entry.item.id }
    }
  }
  const streams = visibleLiveStreams.value
  for (let i = streams.length - 1; i >= 0; i--) {
    const ls = streams[i]
    if (!ls.locked && hitTestBox({ x: ls.x, y: ls.y, w: ls.w, h: ls.h }, wx, wy, tol)) {
      return { kind: 'live', id: ls.id }
    }
  }
  for (let i = p.images.length - 1; i >= 0; i--) {
    if (hitTestBox(imageBounds(p.images[i]), wx, wy, tol)) return { kind: 'image', id: p.images[i].id }
  }
  return null
}

function markStrokeEraseHits(wx: number, wy: number) {
  const tol = 12 / camera.zoom
  const p = curPage.value
  const mctx = board.value?.getContext('2d')
  for (const s of p.strokes) if (hitTestStroke(s, wx, wy, tol)) hoveredIds.add(s.id)
  for (const sh of p.shapes) if (hitTestBox(shapeBounds(sh), wx, wy, tol)) hoveredIds.add(sh.id)
  for (const tx of p.texts) if (hitTestBox(textBounds(tx, mctx), wx, wy, tol)) hoveredIds.add(tx.id)
}

function translateShapeInPlace(sh: ShapeItem, dx: number, dy: number) {
  sh.x1 = clampCoord(sh.x1 + dx)
  sh.y1 = clampCoord(sh.y1 + dy)
  sh.x2 = clampCoord(sh.x2 + dx)
  sh.y2 = clampCoord(sh.y2 + dy)
  if (sh.points?.length) {
    sh.points = sh.points.map(pt =>
      pt.length === 3 ? [clampCoord(pt[0] + dx), clampCoord(pt[1] + dy), pt[2]] : [clampCoord(pt[0] + dx), clampCoord(pt[1] + dy)],
    )
  }
  if (sh.shape === 'path' && sh.d) {
    sh.d = translateSvgPath(sh.d, dx, dy)
  }
}

function moveSelected(dx: number, dy: number): { movedDoc: boolean; movedLive: boolean } {
  const p = curPage.value
  let movedInk = false
  let movedImage = false
  for (const s of p.strokes) {
    if (!selectedIds.has(s.id)) continue
    s.points = s.points.map(pt =>
      pt.length === 3 ? [clampCoord(pt[0] + dx), clampCoord(pt[1] + dy), pt[2]] : [clampCoord(pt[0] + dx), clampCoord(pt[1] + dy)],
    )
    movedInk = true
  }
  for (const sh of p.shapes) {
    if (!selectedIds.has(sh.id)) continue
    translateShapeInPlace(sh, dx, dy)
    movedInk = true
  }
  for (const tx of p.texts) {
    if (!selectedIds.has(tx.id)) continue
    tx.x = clampCoord(tx.x + dx)
    tx.y = clampCoord(tx.y + dy)
    movedInk = true
  }
  for (const im of p.images) {
    if (!selectedIds.has(im.id)) continue
    im.x = clampCoord(im.x + dx)
    im.y = clampCoord(im.y + dy)
    movedImage = true
  }
  let movedLive = false
  for (const ls of visibleLiveStreams.value) {
    if (!selectedIds.has(ls.id) || ls.locked) continue
    ls.x = clampCoord(ls.x + dx)
    ls.y = clampCoord(ls.y + dy)
    movedLive = true
  }
  if (movedInk) inkRev++
  if (movedImage) imgRev++
  if (movedLive) liveTick.value++
  return { movedDoc: movedInk || movedImage, movedLive }
}

function scaleSelectedFromSnapshot(
  snap: PageSnapshot,
  originX: number,
  originY: number,
  sx: number,
  sy: number,
): { scaledDoc: boolean; scaledLive: boolean } {
  const p = curPage.value
  const next = JSON.parse(JSON.stringify(snap)) as PageSnapshot
  const factor = Math.sqrt(Math.abs(sx * sy))
  let scaledInk = false
  let scaledImage = false
  for (const s of next.strokes) {
    if (!selectedIds.has(s.id)) continue
    s.points = s.points.map(pt =>
      pt.length === 3
        ? [clampCoord(originX + (pt[0] - originX) * sx), clampCoord(originY + (pt[1] - originY) * sy), pt[2]]
        : [clampCoord(originX + (pt[0] - originX) * sx), clampCoord(originY + (pt[1] - originY) * sy)],
    )
    s.width = Math.max(1, Math.min(150, round1(s.width * factor)))
    scaledInk = true
  }
  for (const sh of next.shapes) {
    if (!selectedIds.has(sh.id)) continue
    sh.x1 = clampCoord(originX + (sh.x1 - originX) * sx)
    sh.y1 = clampCoord(originY + (sh.y1 - originY) * sy)
    sh.x2 = clampCoord(originX + (sh.x2 - originX) * sx)
    sh.y2 = clampCoord(originY + (sh.y2 - originY) * sy)
    if (sh.points?.length) {
      sh.points = sh.points.map(pt =>
        pt.length === 3
          ? [clampCoord(originX + (pt[0] - originX) * sx), clampCoord(originY + (pt[1] - originY) * sy), pt[2]]
          : [clampCoord(originX + (pt[0] - originX) * sx), clampCoord(originY + (pt[1] - originY) * sy)],
      )
    }
    if (sh.shape === 'path' && sh.d) {
      sh.d = scaleSvgPath(sh.d, originX, originY, sx, sy)
    }
    scaledInk = true
  }
  for (const tx of next.texts) {
    if (!selectedIds.has(tx.id)) continue
    tx.x = clampCoord(originX + (tx.x - originX) * sx)
    tx.y = clampCoord(originY + (tx.y - originY) * sy)
    tx.fontSize = Math.max(10, Math.min(160, Math.round(tx.fontSize * Math.abs(sy))))
    scaledInk = true
  }
  for (const im of next.images) {
    if (!selectedIds.has(im.id)) continue
    const origW = Math.max(1, im.w)
    const origH = Math.max(1, im.h)
    const newW = Math.max(24, Math.min(MAX_COORD, round1(origW * Math.abs(sx))))
    const newH = Math.max(24, Math.min(MAX_COORD, round1(origH * Math.abs(sy))))
    const effSx = newW / origW
    const effSy = newH / origH
    im.x = clampCoord(originX + (im.x - originX) * effSx)
    im.y = clampCoord(originY + (im.y - originY) * effSy)
    im.w = newW
    im.h = newH
    scaledImage = true
  }
  let scaledLive = false
  if (liveResizeSnapshot) {
    for (const ls of visibleLiveStreams.value) {
      const orig = liveResizeSnapshot.get(ls.id)
      if (!orig || ls.locked) continue
      const uScale = selectedIds.size === 1 ? (Math.abs(sx) + Math.abs(sy)) / 2 : null
      const lsx = uScale !== null ? uScale : Math.abs(sx)
      const lsy = uScale !== null ? uScale : Math.abs(sy)
      const origW = Math.max(1, orig.w)
      const origH = Math.max(1, orig.h)
      let newW = Math.max(80, Math.min(MAX_COORD, round1(origW * lsx)))
      let newH = Math.max(45, Math.min(MAX_COORD, round1(origH * lsy)))
      if (selectedIds.size === 1) {
        const aspect = ls.aspect || origW / origH
        const uniformEff = Math.max(newW / origW, newH / origH)
        newW = Math.max(80, Math.min(MAX_COORD, round1(origW * uniformEff)))
        newH = Math.max(45, Math.min(MAX_COORD, round1(newW / aspect)))
      }
      const effSx = newW / origW
      const effSy = newH / origH
      ls.x = clampCoord(originX + (orig.x - originX) * effSx)
      ls.y = clampCoord(originY + (orig.y - originY) * effSy)
      ls.w = newW
      ls.h = newH
      scaledLive = true
    }
  }
  if (scaledInk) inkRev++
  if (scaledImage) imgRev++
  if (scaledLive) liveTick.value++
  p.strokes = next.strokes
  p.shapes = next.shapes
  p.texts = next.texts
  p.images = next.images
  return { scaledDoc: scaledInk || scaledImage, scaledLive }
}

function onRootContextMenu(e: MouseEvent) {
  const target = e.target as HTMLElement | null
  if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)) return
  e.preventDefault()
}

function onCanvasTouchStart(e: TouchEvent) {
  // Prevent native long-press "Save Image" contextmenu & touch callout on touchscreens while PointerEvents stay active
  e.preventDefault()
}

function pruneStaleTouches(now: number) {
  for (const [id, info] of activePointers) {
    if (now - info.ts > 6000) activePointers.delete(id)
  }
}

function onPointerDown(e: PointerEvent) {
  if (e.button === 2) {
    e.preventDefault()
    return
  }
  refreshBoardRect()
  openPopover.value = ''
  recolorPickerOpen.value = false
  commitTextEditorIfOpen()
  const now = performance.now()
  pruneStaleTouches(now)

  // Readonly mode: allow two-finger touch pinch/pan only, never mutate or capture for drawing in tests
  if (props.readonly) {
    if (e.pointerId !== undefined && e.pointerType === 'touch') {
      activePointers.set(e.pointerId, { x: e.clientX, y: e.clientY, type: e.pointerType, ts: now })
      if (activePointers.size === 2) {
        startPinch()
        return
      }
    }
    return
  }

  if (e.button !== 0 && e.button !== 1) return

  const pid = e.pointerId ?? 0
  if (e.pointerType === 'touch') {
    activePointers.set(pid, { x: e.clientX, y: e.clientY, type: 'touch', ts: now })
    if (activePointers.size === 2) {
      startPinch()
      return
    }
    if (activePointers.size > 2) return
  }

  basePointCount = countPoints(documentState.value)
  primaryPointerId = pid
  try {
    board.value?.setPointerCapture(pid)
  } catch {
    /* jsdom synthetic MouseEvent may lack pointerId */
  }

  const [wx, wy] = screenToWorld(e.clientX, e.clientY)
  dragStartWorld = [wx, wy]
  dragStartScreen = [e.clientX, e.clientY]
  dragCamStart = { x: camera.x, y: camera.y, zoom: camera.zoom }

  // Middle click, Spacebar, Hand tool, or touch in stylus-only mode => Pan
  if (
    e.button === 1 ||
    spaceDown ||
    tool.value === 'hand' ||
    (stylusOnly.value && e.pointerType === 'touch' && tool.value !== 'select')
  ) {
    interactionMode = 'pan'
    return
  }

  // Large palm touch => automatic blackboard eraser (threshold 68px avoids wide fingertips on infrared boards)
  const isPalm =
    props.allowEraser &&
    palmErase.value &&
    e.pointerType === 'touch' &&
    Math.max(e.width || 0, e.height || 0) >= 68
  if (isPalm) {
    if (!canAddStroke()) return
    interactionMode = 'draw'
    isDrawing.value = true
    activeStroke = {
      id: newId(),
      tool: 'eraser',
      color: '#000000',
      width: Math.max(48, Math.min(130, Math.round(Math.max(e.width, e.height) / camera.zoom))),
      points: [[wx, wy]],
    }
    schedule()
    return
  }

  const makePoint = (): Point =>
    e.pointerType === 'pen' && Number.isFinite(e.pressure) && e.pressure > 0
      ? [wx, wy, Math.round(Math.max(0, Math.min(1, e.pressure)) * 100) / 100]
      : [wx, wy]

  if (tool.value === 'pen') {
    const pen = curPen.value
    if (pen.brush === 'laser') {
      interactionMode = 'laser'
      laserTrail.push({ x: wx, y: wy, t: performance.now(), brk: true })
      schedule()
      return
    }
    if (!canAddStroke()) return
    error.value = ''
    interactionMode = 'draw'
    isDrawing.value = true
    activeStroke = {
      id: newId(),
      tool: 'pen',
      brush: pen.brush,
      color: pen.color,
      width: pen.width,
      seed: Math.floor(Math.random() * 1e9),
      points: [makePoint()],
    }
    schedule()
  } else if (tool.value === 'laser') {
    interactionMode = 'laser'
    laserTrail.push({ x: wx, y: wy, t: performance.now(), brk: true })
    schedule()
  } else if (tool.value === 'eraser' && props.allowEraser) {
    if (eraserMode.value === 'pixel' || props.collaborative) {
      if (!canAddStroke()) return
      error.value = ''
      interactionMode = 'draw'
      isDrawing.value = true
      const zb = getPageZBounds(curPage.value)
      activeStroke = {
        id: newId(),
        tool: 'eraser',
        color: '#000000',
        width: eraserSize.value,
        points: [[wx, wy]],
        ...(zb.hasZ ? { z: zb.maxZ + 1 } : {}),
      }
    } else if (eraserMode.value === 'stroke') {
      interactionMode = 'stroke-erase'
      hoveredIds.clear()
      markStrokeEraseHits(wx, wy)
    } else {
      interactionMode = 'area-erase'
      lassoPoints = [[wx, wy]]
      hoveredIds.clear()
    }
    schedule()
  } else if (tool.value === 'shape' && !props.collaborative) {
    if (curPage.value.shapes.length >= MAX_SHAPES) {
      error.value = '白板图形数量已达上限。'
      return
    }
    error.value = ''
    interactionMode = 'shape'
    isDrawing.value = true
    const pen = curPen.value
    activeShape = {
      id: newId(),
      shape: shapeType.value,
      color: pen.color,
      ...(shapeFill.value ? { fill: hexToRgba(pen.color, 0.16) } : {}),
      width: Math.max(2, Math.min(14, pen.width)),
      x1: wx,
      y1: wy,
      x2: wx,
      y2: wy,
    }
    schedule()
  } else if (tool.value === 'text' && !props.collaborative) {
    const mctx = board.value?.getContext('2d')
    const hitTx = [...curPage.value.texts].reverse().find(tx => hitTestBox(textBounds(tx, mctx), wx, wy, 8))
    if (hitTx) openTextEditor(hitTx.x, hitTx.y, hitTx)
    else openTextEditor(wx, wy, null)
  } else if (tool.value === 'select' && !props.collaborative) {
    const mctx = board.value?.getContext('2d')
    const selBox = getSelectionBounds(mctx)
    if (selBox) {
      const hitHandle = findSelectionHandle(selBox, wx, wy, camera.zoom)
      if (hitHandle) {
        interactionMode = 'resize-sel'
        activeResizeHandle = hitHandle.kind
        selectHoverCursor.value = hitHandle.cursor
        resizeAnchor = [hitHandle.ax, hitHandle.ay]
        resizeStartCorner = [hitHandle.x, hitHandle.y]
        resizeSnapshot = cloneSnapshot(curPage.value)
        dragBeforeSnap = resizeSnapshot
        dragUndoPending = !props.collaborative
        dragMutatedDoc = false
        liveResizeSnapshot = new Map(
          visibleLiveStreams.value
            .filter(ls => selectedIds.has(ls.id) && !ls.locked)
            .map(ls => [ls.id, { x: ls.x, y: ls.y, w: ls.w, h: ls.h }]),
        )
        return
      }
    }
    if (!shiftDown && selectedIds.size && hitTestSelected(wx, wy, 10 / camera.zoom)) {
      interactionMode = 'drag-sel'
      selectHoverCursor.value = 'grabbing'
      dragBeforeSnap = cloneSnapshot(curPage.value)
      dragUndoPending = !props.collaborative
      dragMutatedDoc = false
      updateSelectionBar(mctx)
      schedule()
      return
    }
    const hit = hitTestAny(wx, wy, 10 / camera.zoom)
    if (hit) {
      if (hit.kind === 'live') {
        selectedIds.clear()
        selectedIds.add(hit.id)
      } else {
        for (const ls of liveStreams.value) selectedIds.delete(ls.id)
        if (!selectedIds.has(hit.id)) {
          if (!shiftDown) selectedIds.clear()
          selectedIds.add(hit.id)
        }
      }
      interactionMode = 'drag-sel'
      selectHoverCursor.value = 'grabbing'
      dragBeforeSnap = cloneSnapshot(curPage.value)
      dragUndoPending = !props.collaborative
      dragMutatedDoc = false
    } else {
      selectedIds.clear()
      interactionMode = 'marquee'
      selectHoverCursor.value = 'default'
      marqueeBox = { x: wx, y: wy, w: 0, h: 0 }
    }
    updateSelectionBar(mctx)
    schedule()
  }
}

function canAddStroke(): boolean {
  if (countStrokes(documentState.value) >= MAX_STROKES || countPoints(documentState.value) >= MAX_POINTS) {
    error.value = '白板已达容量上限，请保存后清空或新建白板。'
    return false
  }
  return true
}

function appendActiveStrokeSample(clientX: number, clientY: number, pointerType: string, pressure: number): boolean {
  if (!activeStroke) return false
  if (basePointCount + activeStroke.points.length >= MAX_POINTS) return false
  const [wx, wy] = screenToWorld(clientX, clientY)
  const last = activeStroke.points[activeStroke.points.length - 1]
  if (Math.hypot(wx - last[0], wy - last[1]) < 0.8 / camera.zoom) return false
  const pt: Point =
    pointerType === 'pen' && Number.isFinite(pressure) && pressure > 0
      ? [wx, wy, Math.round(Math.max(0, Math.min(1, pressure)) * 100) / 100]
      : [wx, wy]
  activeStroke.points.push(pt)
  return true
}

function onPointerMove(e: PointerEvent) {
  const rect = getBoardRect()
  cursorScreen = { x: e.clientX - rect.left, y: e.clientY - rect.top }
  const pid = e.pointerId ?? 0
  if (activePointers.has(pid)) {
    activePointers.set(pid, { x: e.clientX, y: e.clientY, type: e.pointerType || 'touch', ts: performance.now() })
  }
  if (interactionMode === 'pinch') {
    updatePinch()
    return
  }
  if (!interactionMode || pid !== primaryPointerId) {
    if (!props.readonly && tool.value === 'select' && !props.collaborative) {
      const [hwx, hwy] = screenToWorld(e.clientX, e.clientY)
      const mctx = board.value?.getContext('2d')
      const selBox = getSelectionBounds(mctx)
      const hitHandle = selBox ? findSelectionHandle(selBox, hwx, hwy, camera.zoom) : null
      if (hitHandle) {
        selectHoverCursor.value = hitHandle.cursor
      } else if (hitTestSelected(hwx, hwy, 10 / camera.zoom) || hitTestAny(hwx, hwy, 10 / camera.zoom)) {
        selectHoverCursor.value = 'move'
      } else {
        selectHoverCursor.value = 'default'
      }
    } else if (selectHoverCursor.value !== 'default') {
      selectHoverCursor.value = 'default'
    }
    if (!props.readonly && tool.value === 'eraser' && eraserMode.value === 'pixel') schedule()
    return
  }

  const [wx, wy] = screenToWorld(e.clientX, e.clientY)

  if (interactionMode === 'pan') {
    const dx = (e.clientX - dragStartScreen[0]) / camera.zoom
    const dy = (e.clientY - dragStartScreen[1]) / camera.zoom
    camera.x = dragCamStart.x - dx
    camera.y = dragCamStart.y - dy
    schedule()
  } else if (interactionMode === 'draw' && activeStroke) {
    // Capture ALL coalesced 120Hz-240Hz touch/stylus samples so fast curves (like "s") never collapse to straight lines
    const coalesced = typeof e.getCoalescedEvents === 'function' ? e.getCoalescedEvents() : null
    const samples = coalesced && coalesced.length ? coalesced : [e]
    let added = false
    for (const s of samples) {
      if (basePointCount + activeStroke.points.length >= MAX_POINTS) {
        finishPointer(e)
        return
      }
      if (appendActiveStrokeSample(s.clientX, s.clientY, s.pointerType || e.pointerType, s.pressure)) {
        added = true
      }
    }
    if (added) schedule()
  } else if (interactionMode === 'laser') {
    const coalesced = typeof e.getCoalescedEvents === 'function' ? e.getCoalescedEvents() : null
    const samples = coalesced && coalesced.length ? coalesced : [e]
    const now = performance.now()
    for (const s of samples) {
      const [lx, ly] = screenToWorld(s.clientX, s.clientY)
      laserTrail.push({ x: lx, y: ly, t: now, brk: false })
    }
    schedule()
  } else if (interactionMode === 'stroke-erase') {
    markStrokeEraseHits(wx, wy)
    schedule()
  } else if (interactionMode === 'area-erase' && lassoPoints) {
    const last = lassoPoints[lassoPoints.length - 1]
    if (Math.hypot(wx - last[0], wy - last[1]) >= 4 / camera.zoom) {
      lassoPoints.push([wx, wy])
      hoveredIds.clear()
      const p = curPage.value
      const mctx = board.value?.getContext('2d')
      for (const s of p.strokes) if (strokeIntersectsLasso(s, lassoPoints)) hoveredIds.add(s.id)
      for (const sh of p.shapes) if (boxIntersectsLasso(shapeBounds(sh), lassoPoints)) hoveredIds.add(sh.id)
      for (const tx of p.texts) if (boxIntersectsLasso(textBounds(tx, mctx), lassoPoints)) hoveredIds.add(tx.id)
      for (const im of p.images) if (boxIntersectsLasso(imageBounds(im), lassoPoints)) hoveredIds.add(im.id)
      schedule()
    }
  } else if (interactionMode === 'shape' && activeShape) {
    let tx = wx
    let ty = wy
    if (shiftDown) {
      const dx = tx - activeShape.x1
      const dy = ty - activeShape.y1
      if (['line', 'dashed', 'arrow', 'double-arrow'].includes(activeShape.shape)) {
        const ang = Math.round(Math.atan2(dy, dx) / (Math.PI / 12)) * (Math.PI / 12)
        const len = Math.hypot(dx, dy)
        tx = clampCoord(activeShape.x1 + Math.cos(ang) * len)
        ty = clampCoord(activeShape.y1 + Math.sin(ang) * len)
      } else {
        const side = Math.max(Math.abs(dx), Math.abs(dy))
        tx = clampCoord(activeShape.x1 + Math.sign(dx || 1) * side)
        ty = clampCoord(activeShape.y1 + Math.sign(dy || 1) * side)
      }
    }
    activeShape.x2 = tx
    activeShape.y2 = ty
    schedule()
  } else if (interactionMode === 'drag-sel') {
    const dx = wx - dragStartWorld[0]
    const dy = wy - dragStartWorld[1]
    dragStartWorld = [wx, wy]
    if (dx === 0 && dy === 0) return
    const { movedDoc } = moveSelected(dx, dy)
    if (movedDoc) {
      if (dragUndoPending && dragBeforeSnap) {
        pushUndoSnapshot(curPage.value, dragBeforeSnap)
        dragUndoPending = false
        dragBeforeSnap = null
      }
      dragMutatedDoc = true
    }
    updateSelectionBar()
    schedule()
  } else if (interactionMode === 'resize-sel' && resizeSnapshot) {
    const origDx = resizeStartCorner[0] - resizeAnchor[0]
    const origDy = resizeStartCorner[1] - resizeAnchor[1]
    const summary = getSelectionSummary()
    const isImageOnly = summary.images > 0 && summary.strokes === 0 && summary.shapes === 0 && summary.texts === 0 && summary.live === 0
    const isLiveOnly = summary.live > 0 && !summary.hasDocItems
    const handle = activeResizeHandle || 'se'
    let sx = 1
    let sy = 1
    if (handle === 'e' || handle === 'w') {
      sx = Math.max(0.1, Math.min(10, (wx - resizeAnchor[0]) / (origDx || 1)))
      if (isLiveOnly && selectedIds.size === 1) sy = sx
    } else if (handle === 'n' || handle === 's') {
      sy = Math.max(0.1, Math.min(10, (wy - resizeAnchor[1]) / (origDy || 1)))
      if (isLiveOnly && selectedIds.size === 1) sx = sy
    } else if ((isImageOnly && !shiftDown) || isLiveOnly) {
      const denom = origDx * origDx + origDy * origDy
      if (denom > 1e-6) {
        const t = Math.max(0.1, Math.min(10, ((wx - resizeAnchor[0]) * origDx + (wy - resizeAnchor[1]) * origDy) / denom))
        sx = t
        sy = t
      }
    } else {
      sx = Math.max(0.1, Math.min(10, (wx - resizeAnchor[0]) / (origDx || 1)))
      sy = Math.max(0.1, Math.min(10, (wy - resizeAnchor[1]) / (origDy || 1)))
      if (shiftDown && !isImageOnly) {
        const s = (sx + sy) / 2
        sx = sy = s
      }
    }
    const { scaledDoc } = scaleSelectedFromSnapshot(resizeSnapshot, resizeAnchor[0], resizeAnchor[1], sx, sy)
    if (scaledDoc) {
      if (dragUndoPending && dragBeforeSnap) {
        pushUndoSnapshot(curPage.value, dragBeforeSnap)
        dragUndoPending = false
        dragBeforeSnap = null
      }
      dragMutatedDoc = true
    }
    updateSelectionBar()
    schedule()
  } else if (interactionMode === 'marquee' && marqueeBox) {
    marqueeBox = {
      x: Math.min(dragStartWorld[0], wx),
      y: Math.min(dragStartWorld[1], wy),
      w: Math.abs(wx - dragStartWorld[0]),
      h: Math.abs(wy - dragStartWorld[1]),
    }
    selectedIds.clear()
    const p = curPage.value
    const mctx = board.value?.getContext('2d')
    for (const s of p.strokes) if (s.tool !== 'eraser' && rectIntersects(marqueeBox, strokeBounds(s))) selectedIds.add(s.id)
    for (const sh of p.shapes) if (rectIntersects(marqueeBox, shapeBounds(sh))) selectedIds.add(sh.id)
    for (const tx of p.texts) if (rectIntersects(marqueeBox, textBounds(tx, mctx))) selectedIds.add(tx.id)
    for (const im of p.images) if (rectIntersects(marqueeBox, imageBounds(im))) selectedIds.add(im.id)
    updateSelectionBar(mctx)
    schedule()
  }
}

function finishPointer(e?: PointerEvent) {
  const pid = e?.pointerId ?? primaryPointerId
  if (pid !== null && pid !== undefined) activePointers.delete(pid)

  if (interactionMode === 'pinch') {
    if (activePointers.size === 0) {
      interactionMode = null
      pinchStart = null
    }
    return
  }
  if (e && primaryPointerId !== null && (e.pointerId ?? 0) !== primaryPointerId) return

  releasePointer(primaryPointerId)
  primaryPointerId = null
  isDrawing.value = false

  if (interactionMode === 'draw' && activeStroke && !props.readonly) {
    if (e && e.type === 'pointerup' && Number.isFinite(e.clientX) && Number.isFinite(e.clientY) && (e.clientX !== 0 || e.clientY !== 0)) {
      appendActiveStrokeSample(e.clientX, e.clientY, e.pointerType, e.pressure)
    }
    const stroke = activeStroke
    activeStroke = null
    if (!props.collaborative) pushUndo(curPage.value)
    curPage.value.strokes = [...curPage.value.strokes, stroke]
    commitDocument(stroke)
    if (props.collaborative) emit('stroke', stroke)
  } else if (interactionMode === 'shape' && activeShape && !props.readonly) {
    const sh = activeShape
    activeShape = null
    if (Math.hypot(sh.x2 - sh.x1, sh.y2 - sh.y1) > 4) {
      pushUndo(curPage.value)
      curPage.value.shapes = [...curPage.value.shapes, sh]
      commitDocument()
    }
  } else if ((interactionMode === 'stroke-erase' || interactionMode === 'area-erase') && !props.readonly) {
    if (hoveredIds.size) {
      const count = hoveredIds.size
      const p = curPage.value
      pushUndo(p)
      p.strokes = p.strokes.filter(s => !hoveredIds.has(s.id))
      p.shapes = p.shapes.filter(sh => !hoveredIds.has(sh.id))
      p.texts = p.texts.filter(tx => !hoveredIds.has(tx.id))
      p.images = p.images.filter(im => !hoveredIds.has(im.id))
      commitDocument()
      showToast(interactionMode === 'area-erase' ? `已整块擦除 ${count} 项（可 Ctrl+Z 撤销）` : `已整笔擦除 ${count} 项`)
    }
    lassoPoints = null
    hoveredIds.clear()
  } else if (interactionMode === 'drag-sel' || interactionMode === 'resize-sel') {
    const mutated = dragMutatedDoc
    resizeSnapshot = null
    dragBeforeSnap = null
    dragUndoPending = false
    dragMutatedDoc = false
    activeResizeHandle = null
    liveResizeSnapshot = null
    selectHoverCursor.value = 'default'
    if (mutated) {
      commitDocument()
    } else {
      updateSelectionBar()
      schedule()
    }
  } else if (interactionMode === 'marquee') {
    marqueeBox = null
    updateSelectionBar()
  }

  interactionMode = null
  schedule()
}

function onPointerLeave() {
  cursorScreen = null
  if (tool.value === 'eraser') schedule()
}

function onWheel(e: WheelEvent) {
  e.preventDefault()
  const factor = e.deltaY < 0 ? 1.1 : 1 / 1.1
  zoomAt(e.clientX, e.clientY, camera.zoom * factor)
}

function zoomAt(clientX: number, clientY: number, targetZoom: number) {
  const newZoom = Math.max(0.25, Math.min(5, targetZoom))
  const rect = getBoardRect()
  const sx = clientX - rect.left
  const sy = clientY - rect.top
  const wx = (sx - rect.width / 2) / camera.zoom + camera.x
  const wy = (sy - rect.height / 2) / camera.zoom + camera.y
  camera.zoom = newZoom
  camera.x = wx - (sx - rect.width / 2) / newZoom
  camera.y = wy - (sy - rect.height / 2) / newZoom
  flashZoomHud()
  schedule()
}

function zoomByFactor(factor: number) {
  const rect = getBoardRect()
  zoomAt(rect.left + rect.width / 2, rect.top + rect.height / 2, camera.zoom * factor)
}

function resetCamera() {
  camera.x = 500
  camera.y = 300
  camera.zoom = 1
  flashZoomHud()
  schedule()
}

function fitContent() {
  const p = curPage.value
  const mctx = board.value?.getContext('2d')
  let minX = Infinity
  let minY = Infinity
  let maxX = -Infinity
  let maxY = -Infinity
  const grow = (b: BBox) => {
    if (b.x < minX) minX = b.x
    if (b.y < minY) minY = b.y
    if (b.x + b.w > maxX) maxX = b.x + b.w
    if (b.y + b.h > maxY) maxY = b.y + b.h
  }
  for (const s of p.strokes) if (s.tool !== 'eraser') grow(strokeBounds(s))
  for (const sh of p.shapes) grow(shapeBounds(sh))
  for (const tx of p.texts) grow(textBounds(tx, mctx))
  for (const im of p.images) grow(imageBounds(im))
  for (const ls of visibleLiveStreams.value) grow({ x: ls.x, y: ls.y, w: ls.w, h: ls.h })
  if (!Number.isFinite(minX)) {
    resetCamera()
    return
  }
  const rect = getBoardRect()
  const bw = Math.max(120, maxX - minX)
  const bh = Math.max(120, maxY - minY)
  camera.zoom = Math.max(0.25, Math.min(2.2, Math.min((rect.width - 140) / bw, (rect.height - 180) / bh)))
  camera.x = (minX + maxX) / 2
  camera.y = (minY + maxY) / 2
  flashZoomHud()
  schedule()
}

function flashZoomHud() {
  zoomHudVisible.value = true
  clearTimeout(zoomHudTimer)
  zoomHudTimer = setTimeout(() => {
    zoomHudVisible.value = false
  }, 700)
}

/* ==================== Undo / Redo / Clear ==================== */
function undoStroke() {
  if (props.readonly || props.collaborative) return
  finishPointer()
  const p = curPage.value
  const stack = undoStacks.get(p.id)
  if (!stack || !stack.length) return
  let rStack = redoStacks.get(p.id)
  if (!rStack) {
    rStack = []
    redoStacks.set(p.id, rStack)
  }
  rStack.push(cloneSnapshot(p))
  const prev = stack.pop()!
  p.strokes = prev.strokes
  p.shapes = prev.shapes
  p.texts = prev.texts
  p.images = prev.images
  selectedIds.clear()
  recolorPickerOpen.value = false
  historyTick.value++
  commitDocument()
}

function redoStroke() {
  if (props.readonly || props.collaborative) return
  const p = curPage.value
  const rStack = redoStacks.get(p.id)
  if (!rStack || !rStack.length) return
  let uStack = undoStacks.get(p.id)
  if (!uStack) {
    uStack = []
    undoStacks.set(p.id, uStack)
  }
  uStack.push(cloneSnapshot(p))
  const next = rStack.pop()!
  p.strokes = next.strokes
  p.shapes = next.shapes
  p.texts = next.texts
  p.images = next.images
  selectedIds.clear()
  recolorPickerOpen.value = false
  historyTick.value++
  commitDocument()
}

function clearBoard() {
  if (props.readonly || props.collaborative) return
  finishPointer()
  const p = curPage.value
  if (!p.strokes.length && !p.shapes.length && !p.texts.length && !p.images.length) return
  pushUndo(p)
  p.strokes = []
  p.shapes = []
  p.texts = []
  p.images = []
  selectedIds.clear()
  recolorPickerOpen.value = false
  openPopover.value = ''
  commitDocument()
  showToast('已清空当前页（可按 Ctrl+Z 撤销恢复）')
}

/* ==================== Inline Text Editor ==================== */
function openTextEditor(wx: number, wy: number, existing: TextItem | null) {
  const rect = getBoardRect()
  const [sx, sy] = worldToScreen(wx, wy)
  textEditor.editingId = existing?.id || ''
  textEditor.wx = wx
  textEditor.wy = wy
  textEditor.fontSize = existing?.fontSize || textSize.value
  textEditor.color = existing?.color || curPen.value.color
  textEditor.value = existing?.text || ''
  textEditor.left = Math.max(16, Math.min(rect.width - 220, sx))
  textEditor.top = Math.max(16, Math.min(rect.height - 120, sy))
  textEditor.visible = true
  void nextTick(() => textEditorEl.value?.focus())
}

function commitTextEditorIfOpen() {
  if (!textEditor.visible) return
  const val = textEditor.value.trim()
  textEditor.visible = false
  const p = curPage.value
  if (textEditor.editingId) {
    const idx = p.texts.findIndex(t => t.id === textEditor.editingId)
    if (idx !== -1) {
      if (val && val !== p.texts[idx].text) {
        pushUndo(p)
        p.texts = p.texts.map((t, i) => (i === idx ? { ...t, text: val } : t))
        commitDocument()
      } else if (!val) {
        pushUndo(p)
        p.texts = p.texts.filter((_, i) => i !== idx)
        commitDocument()
      }
    }
    textEditor.editingId = ''
  } else if (val) {
    if (p.texts.length >= MAX_TEXTS) {
      error.value = '白板文本数量已达上限。'
      return
    }
    pushUndo(p)
    p.texts = [
      ...p.texts,
      {
        id: newId(),
        x: clampCoord(textEditor.wx),
        y: clampCoord(textEditor.wy),
        text: val.slice(0, 2000),
        color: textEditor.color,
        fontSize: textEditor.fontSize,
      },
    ]
    commitDocument()
  }
}

/* ==================== Selection Floating Bar Actions ==================== */
function deleteSelected() {
  if (!selectedIds.size || props.readonly || props.collaborative) return
  const p = curPage.value
  const hadDocItems =
    p.strokes.some(s => selectedIds.has(s.id)) ||
    p.shapes.some(sh => selectedIds.has(sh.id)) ||
    p.texts.some(tx => selectedIds.has(tx.id)) ||
    p.images.some(im => selectedIds.has(im.id))
  if (!hadDocItems) return
  pushUndo(p)
  p.strokes = p.strokes.filter(s => !selectedIds.has(s.id))
  p.shapes = p.shapes.filter(sh => !selectedIds.has(sh.id))
  p.texts = p.texts.filter(tx => !selectedIds.has(tx.id))
  p.images = p.images.filter(im => !selectedIds.has(im.id))
  selectedIds.clear()
  recolorPickerOpen.value = false
  commitDocument()
}

function bringSelectedToFront() {
  if (!selectedIds.size || props.readonly || props.collaborative) return
  const summary = getSelectionSummary()
  if (!summary.hasDocItems) return
  const p = curPage.value
  const zb = getPageZBounds(p)
  let nextZ = zb.maxZ + 1
  pushUndo(p)
  p.shapes = p.shapes.map(sh => (selectedIds.has(sh.id) ? { ...sh, z: nextZ++ } : sh))
  p.strokes = p.strokes.map(st => (selectedIds.has(st.id) ? { ...st, z: nextZ++ } : st))
  p.texts = p.texts.map(tx => (selectedIds.has(tx.id) ? { ...tx, z: nextZ++ } : tx))
  if (summary.hasImage && p.images.length > 1) {
    const keep: ImageItem[] = []
    const moved: ImageItem[] = []
    for (const im of p.images) {
      if (selectedIds.has(im.id)) moved.push({ ...im, z: nextZ++ })
      else keep.push(im)
    }
    p.images = [...keep, ...moved]
  }
  recolorPickerOpen.value = false
  commitDocument()
}

function sendSelectedToBack() {
  if (!selectedIds.size || props.readonly || props.collaborative) return
  const summary = getSelectionSummary()
  if (!summary.hasDocItems) return
  const p = curPage.value
  const zb = getPageZBounds(p)
  let nextZ = zb.minZ - 1
  pushUndo(p)
  p.texts = p.texts.map(tx => (selectedIds.has(tx.id) ? { ...tx, z: nextZ-- } : tx))
  p.strokes = p.strokes.map(st => (selectedIds.has(st.id) ? { ...st, z: nextZ-- } : st))
  p.shapes = p.shapes.map(sh => (selectedIds.has(sh.id) ? { ...sh, z: nextZ-- } : sh))
  if (summary.hasImage && p.images.length > 1) {
    const moved: ImageItem[] = []
    const keep: ImageItem[] = []
    for (const im of p.images) {
      if (selectedIds.has(im.id)) moved.push({ ...im, z: nextZ-- })
      else keep.push(im)
    }
    p.images = [...moved, ...keep]
  }
  recolorPickerOpen.value = false
  commitDocument()
}

function duplicateSelected() {
  if (!selectedIds.size || props.readonly || props.collaborative) return
  const summary = getSelectionSummary()
  if (!summary.hasDocItems) return
  const p = curPage.value
  const addStrokesCount = p.strokes.filter(s => selectedIds.has(s.id)).length
  const addShapesCount = p.shapes.filter(sh => selectedIds.has(sh.id)).length
  const addTextsCount = p.texts.filter(tx => selectedIds.has(tx.id)).length
  const addImagesCount = p.images.filter(im => selectedIds.has(im.id)).length
  if (addStrokesCount && countStrokes(documentState.value) + addStrokesCount > MAX_STROKES) {
    error.value = '白板笔迹数量已达上限。'
    return
  }
  if (addStrokesCount) {
    const extraPts = p.strokes.reduce((acc, s) => acc + (selectedIds.has(s.id) ? s.points.length : 0), 0)
    if (countPoints(documentState.value) + extraPts > MAX_POINTS) {
      error.value = '白板已达容量上限，请保存后清空或新建白板。'
      return
    }
  }
  if (p.shapes.length + addShapesCount > MAX_SHAPES) {
    error.value = '白板图形数量已达上限。'
    return
  }
  if (p.texts.length + addTextsCount > MAX_TEXTS) {
    error.value = '白板文本数量已达上限。'
    return
  }
  if (p.images.length + addImagesCount > MAX_IMAGES) {
    error.value = '白板图片数量已达上限。'
    return
  }
  pushUndo(p)
  const nextSel = new Set<string>()
  const addedStrokes: Stroke[] = []
  for (const s of p.strokes) {
    if (!selectedIds.has(s.id)) continue
    const copy: Stroke = {
      ...JSON.parse(JSON.stringify(s)),
      id: newId(),
      points: s.points.map(pt =>
        pt.length === 3 ? [clampCoord(pt[0] + 26), clampCoord(pt[1] + 26), pt[2]] : [clampCoord(pt[0] + 26), clampCoord(pt[1] + 26)],
      ),
    }
    addedStrokes.push(copy)
    nextSel.add(copy.id)
  }
  const addedShapes: ShapeItem[] = []
  for (const sh of p.shapes) {
    if (!selectedIds.has(sh.id)) continue
    const copy: ShapeItem = {
      ...JSON.parse(JSON.stringify(sh)),
      id: newId(),
    }
    translateShapeInPlace(copy, 26, 26)
    addedShapes.push(copy)
    nextSel.add(copy.id)
  }
  const addedTexts: TextItem[] = []
  for (const tx of p.texts) {
    if (!selectedIds.has(tx.id)) continue
    const copy: TextItem = { ...tx, id: newId(), x: clampCoord(tx.x + 26), y: clampCoord(tx.y + 26) }
    addedTexts.push(copy)
    nextSel.add(copy.id)
  }
  const addedImages: ImageItem[] = []
  for (const im of p.images) {
    if (!selectedIds.has(im.id)) continue
    const copy: ImageItem = { ...im, id: newId(), x: clampCoord(im.x + 26), y: clampCoord(im.y + 26) }
    addedImages.push(copy)
    nextSel.add(copy.id)
  }
  p.strokes = [...p.strokes, ...addedStrokes]
  p.shapes = [...p.shapes, ...addedShapes]
  p.texts = [...p.texts, ...addedTexts]
  p.images = [...p.images, ...addedImages]
  selectedIds.clear()
  nextSel.forEach(id => selectedIds.add(id))
  recolorPickerOpen.value = false
  commitDocument()
}

function parseHexRgb(hex: string): [number, number, number] | null {
  const m = /^#([0-9a-f]{6})$/i.exec(hex.trim())
  if (!m) return null
  return [parseInt(m[1].slice(0, 2), 16), parseInt(m[1].slice(2, 4), 16), parseInt(m[1].slice(4, 6), 16)]
}

function recolorMatchingFill(oldColor: string, nextColor: string, fill?: string, noStroke?: boolean): string | undefined {
  if (!fill) return undefined
  const trimmed = fill.trim()
  if (/^#[0-9a-f]{6}$/i.test(trimmed)) {
    return noStroke || trimmed.toLowerCase() === oldColor.toLowerCase() ? nextColor : fill
  }
  const rgbaM = /^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*(0(?:\.\d+)?|1(?:\.0+)?))?\s*\)$/i.exec(trimmed)
  if (!rgbaM) return fill
  const oldRgb = parseHexRgb(oldColor)
  const r = Number(rgbaM[1])
  const g = Number(rgbaM[2])
  const b = Number(rgbaM[3])
  const matchesOld = oldRgb && Math.abs(r - oldRgb[0]) <= 1 && Math.abs(g - oldRgb[1]) <= 1 && Math.abs(b - oldRgb[2]) <= 1
  if (!noStroke && !matchesOld) return fill
  if (rgbaM[4] !== undefined) return hexToRgba(nextColor, Number(rgbaM[4]))
  return nextColor
}

function recolorSelected(color?: string, continuous = false) {
  if (!selectedIds.size || props.readonly || props.collaborative) return
  const summary = getSelectionSummary()
  if (!summary.hasInk) return
  const raw = (color || curPen.value.color).trim()
  if (!/^#[0-9a-f]{6}$/i.test(raw)) return
  const c = raw.toLowerCase()
  const p = curPage.value
  if (continuous) {
    if (!recolorCustomUndoPushed) {
      pushUndo(p)
      recolorCustomUndoPushed = true
    }
  } else {
    pushUndo(p)
    recolorCustomUndoPushed = false
  }
  p.strokes = p.strokes.map(s => (selectedIds.has(s.id) && s.tool === 'pen' ? { ...s, color: c } : s))
  p.shapes = p.shapes.map(sh => {
    if (!selectedIds.has(sh.id)) return sh
    const nextFill = recolorMatchingFill(sh.color, c, sh.fill, sh.noStroke)
    return nextFill !== undefined ? { ...sh, color: c, fill: nextFill } : { ...sh, color: c }
  })
  p.texts = p.texts.map(tx => (selectedIds.has(tx.id) ? { ...tx, color: c } : tx))
  selBar.currentColor = c
  commitDocument()
}

/* ==================== Image Insert, Screen Capture & Live Stream ==================== */
function insertCanvasAsImage(
  source: HTMLImageElement | HTMLCanvasElement,
  opts?: { rect?: { x: number; y: number; w: number; h: number }; toast?: string },
) {
  if (props.readonly || props.collaborative) return
  if (curPage.value.images.length >= MAX_IMAGES) {
    error.value = '白板图片数量已达上限。'
    return
  }
  const srcW = source instanceof HTMLImageElement ? source.naturalWidth : source.width
  const srcH = source instanceof HTMLImageElement ? source.naturalHeight : source.height
  if (!srcW || !srcH) return
  const maxDim = 1200
  const scale = Math.min(1, maxDim / Math.max(srcW, srcH))
  const cw = Math.max(16, Math.round(srcW * scale))
  const ch = Math.max(16, Math.round(srcH * scale))
  const off = window.document.createElement('canvas')
  off.width = cw
  off.height = ch
  const octx = off.getContext('2d')
  if (!octx) return
  octx.drawImage(source, 0, 0, cw, ch)
  let src = off.toDataURL('image/webp', 0.84)
  if (!src.startsWith('data:image/webp') || src.length > MAX_IMAGE_SRC_CHARS) {
    src = off.toDataURL('image/jpeg', 0.8)
  }
  if (src.length > MAX_IMAGE_SRC_CHARS) {
    src = off.toDataURL('image/jpeg', 0.62)
  }
  if (src.length > MAX_IMAGE_SRC_CHARS) {
    error.value = '图片体积过大，请选择更小的截图或图片。'
    return
  }
  const dispScale = Math.min(1, 560 / cw, 400 / ch)
  const dw = opts?.rect ? Math.max(24, Math.round(opts.rect.w)) : Math.round(cw * dispScale)
  const dh = opts?.rect ? Math.max(24, Math.round(opts.rect.h)) : Math.round(ch * dispScale)
  const ix = opts?.rect ? clampCoord(opts.rect.x) : clampCoord(camera.x - dw / 2)
  const iy = opts?.rect ? clampCoord(opts.rect.y) : clampCoord(camera.y - dh / 2)
  const p = curPage.value
  pushUndo(p)
  const item: ImageItem = {
    id: newId(),
    x: ix,
    y: iy,
    w: dw,
    h: dh,
    src,
  }
  p.images = [...p.images, item]
  tool.value = 'select'
  selectedIds.clear()
  selectedIds.add(item.id)
  imgRev++
  commitDocument()
  showToast(opts?.toast || '已插入图片（可拖拽缩放，再用粉笔直接圈画批注）')
}

function insertImageDataUrl(
  src: string,
  opts?: { w?: number; h?: number; toast?: string },
): boolean {
  if (props.readonly || props.collaborative) return false
  if (!/^data:image\/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+$/.test(src) || src.length > MAX_IMAGE_SRC_CHARS) {
    error.value = '课件页图格式或体积超出白板限制。'
    return false
  }
  if (curPage.value.images.length >= MAX_IMAGES) {
    error.value = '白板当前页图片数量已达上限，请新建一页后再插入。'
    return false
  }
  const rawW = Number(opts?.w || 640)
  const rawH = Number(opts?.h || 360)
  const scale = Math.min(1, 760 / Math.max(rawW, 1), 460 / Math.max(rawH, 1))
  const dw = Math.max(24, Math.round(rawW * scale))
  const dh = Math.max(24, Math.round(rawH * scale))
  const ix = clampCoord(camera.x - dw / 2)
  const iy = clampCoord(camera.y - dh / 2)
  const p = curPage.value
  pushUndo(p)
  const item: ImageItem = {
    id: newId(),
    x: ix,
    y: iy,
    w: dw,
    h: dh,
    src,
  }
  p.images = [...p.images, item]
  tool.value = 'select'
  selectedIds.clear()
  selectedIds.add(item.id)
  imgRev++
  commitDocument()
  schedule()
  showToast(opts?.toast || '已插入课件页到当前白板（可拖拽缩放，再用粉笔直接圈画批注）')
  return true
}

function compressAndInsertImage(file: Blob, toast?: string) {
  if (props.readonly || props.collaborative) return
  if (curPage.value.images.length >= MAX_IMAGES) {
    error.value = '白板图片数量已达上限。'
    return
  }
  const reader = new FileReader()
  reader.onload = () => {
    const rawUrl = String(reader.result || '')
    const img = new Image()
    img.onload = () => insertCanvasAsImage(img, { toast })
    img.src = rawUrl
  }
  reader.readAsDataURL(file)
}

async function startScreenCapture() {
  if (props.readonly || props.collaborative || capturingScreen.value) return
  openPopover.value = ''
  const cap = canCaptureScreen()
  if (!cap.supported) {
    error.value = cap.reason || '当前浏览器不支持直接截屏，可使用系统截图后 Ctrl+V 粘贴到白板。'
    return
  }
  if (captureReturnFullscreen === null) {
    captureReturnFullscreen = captureFullscreenState()
  }
  if (captureModalOpen.value) {
    captureModalOpen.value = false
  }
  if (window.document.fullscreenElement === container.value) {
    try {
      await window.document.exitFullscreen()
    } catch {
      // ignore
    }
  }
  capturingScreen.value = true
  error.value = ''
  try {
    const frame = await captureScreenFrame({ hideSelector: '.whiteboard-editor .ui-chrome', maxSide: 1920 })
    if (!frame) {
      const restore = captureReturnFullscreen
      captureReturnFullscreen = null
      await restoreFullscreenIfNeeded(restore)
      return
    }
    await restoreFullscreenIfNeeded(captureReturnFullscreen)
    capturedFrame.value = frame
    captureModalOpen.value = true
  } catch (err) {
    const restore = captureReturnFullscreen
    captureReturnFullscreen = null
    await restoreFullscreenIfNeeded(restore)
    error.value = err instanceof Error ? err.message : '屏幕捕获失败，请重试'
  } finally {
    capturingScreen.value = false
  }
}

function onScreenCaptureConfirm(file: File) {
  captureModalOpen.value = false
  capturedFrame.value = null
  const restore = captureReturnFullscreen
  captureReturnFullscreen = null
  void restoreFullscreenIfNeeded(restore)
  compressAndInsertImage(file, '已捕获屏幕截图并导入白板（可拖拽缩放或直接圈画批注）')
}

function closeCaptureModal() {
  captureModalOpen.value = false
  capturedFrame.value = null
  const restore = captureReturnFullscreen
  captureReturnFullscreen = null
  void restoreFullscreenIfNeeded(restore)
}

function pumpLiveFrameLoop() {
  if (liveFallbackRaf) return
  const step = () => {
    liveFallbackRaf = 0
    const active = visibleLiveStreams.value.some(ls => !ls.paused)
    if (!active) return
    schedule()
    liveFallbackRaf = requestAnimationFrame(step)
  }
  liveFallbackRaf = requestAnimationFrame(step)
}

function attachLiveFramePump(item: LiveStreamItem) {
  const v = item.videoEl as HTMLVideoElement & {
    requestVideoFrameCallback?: (cb: () => void) => number
  }
  if (typeof v.requestVideoFrameCallback === 'function') {
    const onFrame = () => {
      if (!liveStreams.value.includes(item)) return
      if (!item.paused && (item.pinnedAllPages || item.pageId === curPage.value.id)) {
        schedule()
      }
      item.vfcHandle = v.requestVideoFrameCallback!(onFrame)
    }
    item.vfcHandle = v.requestVideoFrameCallback(onFrame)
  } else {
    pumpLiveFrameLoop()
  }
}

function addLiveStreamItem(
  kind: 'display' | 'camera',
  opened: { stream: MediaStream; videoEl: HTMLVideoElement; width: number; height: number; label: string },
) {
  const aspect = opened.width / Math.max(1, opened.height)
  const targetW = Math.min(720, Math.max(360, Math.round(420 * aspect)))
  const targetH = Math.round(targetW / aspect)
  const offset = liveStreams.value.length * 28
  const item: LiveStreamItem = {
    id: newId(),
    label: opened.label,
    kind,
    pageId: curPage.value.id,
    pinnedAllPages: false,
    x: clampCoord(camera.x - targetW / 2 + offset),
    y: clampCoord(camera.y - targetH / 2 + offset),
    w: targetW,
    h: targetH,
    aspect,
    opacity: 1,
    locked: false,
    paused: false,
    stream: opened.stream,
    videoEl: opened.videoEl,
    frozenCanvas: null,
    savedRect: null,
  }
  const track = opened.stream.getVideoTracks()[0]
  if (track) {
    const onEnded = () => {
      if (liveStreams.value.some(x => x.id === item.id)) {
        removeLiveStream(item.id, '实时直播已结束')
      }
    }
    track.addEventListener('ended', onEnded)
    item.onEndedCleanup = () => track.removeEventListener('ended', onEnded)
  }
  liveStreams.value = [...liveStreams.value, item]
  attachLiveFramePump(item)
  liveTick.value++
  schedule()
  showToast(`已开启「${item.label}」（可直接在其上书写批注，切换选择工具可拖拽缩放）`)
}

async function startDisplayLiveStream() {
  if (props.readonly || props.collaborative || liveBusy.value) return
  if (liveStreams.value.length >= MAX_LIVE_STREAMS) {
    error.value = `白板最多同时开启 ${MAX_LIVE_STREAMS} 路实时直播，请先停止一路。`
    return
  }
  openPopover.value = ''
  const restore = captureFullscreenState()
  liveBusy.value = true
  error.value = ''
  try {
    const opened = await openDisplayLiveStream()
    if (opened) addLiveStreamItem('display', opened)
  } catch (err) {
    error.value = err instanceof Error ? err.message : '开启屏幕直播失败'
  } finally {
    liveBusy.value = false
    await restoreFullscreenIfNeeded(restore)
  }
}

async function startCameraLiveStream(deviceId?: string) {
  if (props.readonly || props.collaborative || liveBusy.value) return
  if (liveStreams.value.length >= MAX_LIVE_STREAMS) {
    error.value = `白板最多同时开启 ${MAX_LIVE_STREAMS} 路实时直播，请先停止一路。`
    return
  }
  openPopover.value = ''
  const restore = captureFullscreenState()
  liveBusy.value = true
  error.value = ''
  try {
    const opened = await openCameraLiveStream(deviceId || selectedCameraId.value || undefined)
    if (opened) {
      addLiveStreamItem('camera', opened)
      cameraDevices.value = await listCameraDevices()
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : '开启摄像头/展台直播失败'
  } finally {
    liveBusy.value = false
    await restoreFullscreenIfNeeded(restore)
  }
}

function toggleLivePause(item: LiveStreamItem) {
  if (!item.paused) {
    item.frozenCanvas = captureLiveStreamToCanvas(item, 1440)
    item.paused = true
    showToast('已暂停直播画面（当前画面已冻结，可继续批注）')
  } else {
    item.frozenCanvas = null
    item.paused = false
    pumpLiveFrameLoop()
    showToast('已恢复实时直播画面')
  }
  liveTick.value++
  schedule()
}

function snapshotLiveStreamToBoard(item: LiveStreamItem) {
  const shot = captureLiveStreamToCanvas(item, 1280)
  if (!shot) {
    error.value = '当前直播画面尚未就绪，请稍后再试。'
    return
  }
  insertCanvasAsImage(shot, {
    rect: { x: item.x, y: item.y, w: item.w, h: item.h },
    toast: '已将当前直播画面定格为永久图片导入白板',
  })
}

function toggleLiveFit(item: LiveStreamItem) {
  if (item.savedRect) {
    item.x = item.savedRect.x
    item.y = item.savedRect.y
    item.w = item.savedRect.w
    item.h = item.savedRect.h
    item.savedRect = null
  } else {
    item.savedRect = { x: item.x, y: item.y, w: item.w, h: item.h }
    const rect = getBoardRect()
    const viewW = rect.width / camera.zoom
    const viewH = rect.height / camera.zoom
    const scale = Math.min((viewW * 0.94) / item.aspect, viewH * 0.88)
    const fw = Math.max(160, Math.round(scale * item.aspect))
    const fh = Math.max(90, Math.round(scale))
    item.x = clampCoord(camera.x - fw / 2)
    item.y = clampCoord(camera.y - fh / 2)
    item.w = fw
    item.h = fh
  }
  liveTick.value++
  updateSelectionBar()
  schedule()
}

function toggleLiveLock(item: LiveStreamItem) {
  item.locked = !item.locked
  if (item.locked) selectedIds.delete(item.id)
  liveTick.value++
  updateSelectionBar()
  schedule()
  showToast(item.locked ? '已锁定直播画面位置（避免误拖）' : '已解锁直播画面（选择工具可拖拽缩放）')
}

function toggleLivePin(item: LiveStreamItem) {
  item.pinnedAllPages = !item.pinnedAllPages
  if (!item.pinnedAllPages) item.pageId = curPage.value.id
  liveTick.value++
  updateSelectionBar()
  schedule()
}

function removeLiveStream(id: string, toast?: string) {
  const target = liveStreams.value.find(ls => ls.id === id)
  if (!target) return
  stopLiveStreamItem(target)
  liveStreams.value = liveStreams.value.filter(ls => ls.id !== id)
  selectedIds.delete(id)
  liveTick.value++
  updateSelectionBar()
  schedule()
  if (toast) showToast(toast)
}

function stopAllLiveStreams() {
  for (const ls of liveStreams.value) stopLiveStreamItem(ls)
  liveStreams.value = []
  if (liveFallbackRaf) {
    cancelAnimationFrame(liveFallbackRaf)
    liveFallbackRaf = 0
  }
}

function clearLocalImageFocusFallback() {
  pendingLocalImgFocusCleanup?.()
  pendingLocalImgFocusCleanup = null
}

function consumeLocalImageFullscreenRestore() {
  clearLocalImageFocusFallback()
  const restore = localImgReturnFullscreen
  localImgReturnFullscreen = null
  void restoreFullscreenIfNeeded(restore)
}

function triggerLocalImagePicker() {
  openPopover.value = ''
  clearLocalImageFocusFallback()
  localImgReturnFullscreen = captureFullscreenState()
  if (localImgReturnFullscreen.active) {
    let timer: ReturnType<typeof setTimeout> | undefined
    const cleanup = () => {
      if (timer !== undefined) clearTimeout(timer)
      window.removeEventListener('focus', onFocusBack)
      if (pendingLocalImgFocusCleanup === cleanup) pendingLocalImgFocusCleanup = null
    }
    const onFocusBack = () => {
      timer = setTimeout(() => {
        cleanup()
        if (localImgReturnFullscreen) consumeLocalImageFullscreenRestore()
      }, 180)
    }
    pendingLocalImgFocusCleanup = cleanup
    window.addEventListener('focus', onFocusBack, { once: true })
  }
  imgFileInput.value?.click()
}

function onImageFileChange(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  consumeLocalImageFullscreenRestore()
  if (file) compressAndInsertImage(file)
}

function onImageFileCancel() {
  consumeLocalImageFullscreenRestore()
}

function onPaste(e: ClipboardEvent) {
  if (props.readonly || props.collaborative || !props.allowFiles) return
  const active = window.document.activeElement
  if (active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA')) return
  const items = e.clipboardData?.items
  if (!items) return
  for (const item of items) {
    if (item.type.startsWith('image/')) {
      const blob = item.getAsFile()
      if (blob) {
        compressAndInsertImage(blob)
        e.preventDefault()
        break
      }
    }
  }
}

/* ==================== Dock, Popovers, Themes & Pages ==================== */
function togglePop(name: typeof openPopover.value) {
  recolorPickerOpen.value = false
  openPopover.value = openPopover.value === name ? '' : name
  if (openPopover.value === 'pen') void nextTick(renderBrushPreview)
  if (openPopover.value === 'pages') {
    pageThumbs.value = pages.value.map(p => renderPageThumbnail(p, getLoadedImage))
  }
  if (openPopover.value === 'live') {
    void listCameraDevices().then(list => {
      cameraDevices.value = list
      if (!selectedCameraId.value && list.length) selectedCameraId.value = list[0].deviceId
    })
  }
}

function selectTool(next: ToolKind) {
  commitTextEditorIfOpen()
  recolorPickerOpen.value = false
  const same = tool.value === next
  tool.value = next
  if (next !== 'select') {
    selectedIds.clear()
    selectHoverCursor.value = 'default'
  }
  if (next === 'eraser') {
    openPopover.value = same && openPopover.value === 'eraser' ? '' : 'eraser'
  } else if (next === 'shape') {
    openPopover.value = same && openPopover.value === 'shape' ? '' : 'shape'
  } else {
    openPopover.value = ''
  }
  updateSelectionBar()
  schedule()
}

function selectPenSlot(idx: number) {
  commitTextEditorIfOpen()
  recolorPickerOpen.value = false
  const same = tool.value === 'pen' && activeSlot.value === idx
  activeSlot.value = idx
  tool.value = 'pen'
  selectedIds.clear()
  selectHoverCursor.value = 'default'
  if (same) togglePop('pen')
  else openPopover.value = ''
  updateSelectionBar()
  schedule()
}

function setBrushKind(kind: BrushKind | 'laser') {
  curPen.value.brush = kind
  if (kind === 'highlighter' && curPen.value.width < 16) curPen.value.width = 22
  if (kind === 'pencil' && curPen.value.width > 8) curPen.value.width = 3
  if (kind === 'chalk' && curPen.value.width > 18) curPen.value.width = 6
  void nextTick(renderBrushPreview)
}

function setPenWidth(w: number) {
  curPen.value.width = w
  void nextTick(renderBrushPreview)
}

function setPenColor(c: string) {
  curPen.value.color = c
  void nextTick(renderBrushPreview)
}

function setTheme(nextTheme: BoardTheme) {
  const oldDark = THEMES[curPage.value.theme].dark
  const newDark = THEMES[nextTheme].dark
  curPage.value.theme = nextTheme
  if (oldDark !== newDark) {
    const s0 = penSlots[0]
    if (newDark && s0.color.toLowerCase() === '#1e242b') s0.color = '#f4f6ee'
    if (!newDark && s0.color.toLowerCase() === '#f4f6ee') s0.color = '#1e242b'
  }
  commitDocument()
}

function setPattern(nextPattern: BoardPattern) {
  curPage.value.pattern = nextPattern
  commitDocument()
}

function switchPage(idx: number) {
  if (idx < 0 || idx >= pages.value.length) return
  commitTextEditorIfOpen()
  recolorPickerOpen.value = false
  pageIndex.value = idx
  selectedIds.clear()
  updateSelectionBar()
  schedule()
}

function addPage() {
  if (props.readonly || props.collaborative) return
  if (pages.value.length >= MAX_EXTRA_PAGES + 1) {
    error.value = `最多支持 ${MAX_EXTRA_PAGES + 1} 页板书。`
    return
  }
  const next: FullPage = {
    id: newId(),
    theme: curPage.value.theme,
    pattern: 'none',
    strokes: [],
    shapes: [],
    texts: [],
    images: [],
  }
  pages.value.splice(pageIndex.value + 1, 0, next)
  pageIndex.value = pageIndex.value + 1
  selectedIds.clear()
  recolorPickerOpen.value = false
  commitDocument()
  if (openPopover.value === 'pages') {
    pageThumbs.value = pages.value.map(p => renderPageThumbnail(p, getLoadedImage))
  }
  showToast(`已新建第 ${pageIndex.value + 1} 页`)
}

function duplicatePage(idx: number) {
  if (props.readonly || props.collaborative || pages.value.length >= MAX_EXTRA_PAGES + 1) return
  const src = pages.value[idx]
  const copy: FullPage = {
    id: newId(),
    theme: src.theme,
    pattern: src.pattern,
    strokes: src.strokes.map(s => ({ ...JSON.parse(JSON.stringify(s)), id: newId() })),
    shapes: src.shapes.map(sh => ({ ...sh, id: newId() })),
    texts: src.texts.map(tx => ({ ...tx, id: newId() })),
    images: src.images.map(im => ({ ...im, id: newId() })),
  }
  pages.value.splice(idx + 1, 0, copy)
  pageIndex.value = idx + 1
  commitDocument()
  pageThumbs.value = pages.value.map(p => renderPageThumbnail(p, getLoadedImage))
}

function deletePage(idx: number) {
  if (props.readonly || props.collaborative || pages.value.length <= 1) return
  pages.value.splice(idx, 1)
  pageIndex.value = Math.min(pageIndex.value, pages.value.length - 1)
  selectedIds.clear()
  recolorPickerOpen.value = false
  commitDocument()
  pageThumbs.value = pages.value.map(p => renderPageThumbnail(p, getLoadedImage))
}

/* ==================== Slide-to-Clear ==================== */
function onSlideDown(e: PointerEvent) {
  e.stopPropagation()
  slideDragging = true
  slideStartX = e.clientX
  slideMax = Math.max(40, (slideWrapEl.value?.clientWidth || 240) - (slideKnobEl.value?.clientWidth || 42) - 8)
  try {
    slideKnobEl.value?.setPointerCapture(e.pointerId)
  } catch {
    /* noop */
  }
}
function onSlideMove(e: PointerEvent) {
  if (!slideDragging) return
  slideDx.value = Math.max(0, Math.min(slideMax, e.clientX - slideStartX))
}
function onSlideUp() {
  if (!slideDragging) return
  slideDragging = false
  if (slideDx.value >= slideMax * 0.82) clearBoard()
  slideDx.value = 0
}

/* ==================== Classroom Overlays (Spotlight / Curtain / Timer) ==================== */
function drawSpotlight() {
  const sc = spotCanvas.value
  if (!sc || !spotlightActive.value) return
  const rect = container.value?.getBoundingClientRect()
  sc.width = Math.round(rect?.width || window.innerWidth)
  sc.height = Math.round(rect?.height || window.innerHeight)
  const sctx = sc.getContext('2d')
  if (!sctx) return
  sctx.clearRect(0, 0, sc.width, sc.height)
  sctx.fillStyle = 'rgba(0, 0, 0, 0.72)'
  sctx.fillRect(0, 0, sc.width, sc.height)
  sctx.globalCompositeOperation = 'destination-out'
  sctx.beginPath()
  sctx.arc(spotPos.x, spotPos.y, spotPos.r, 0, Math.PI * 2)
  sctx.fill()
  sctx.globalCompositeOperation = 'source-over'
  sctx.strokeStyle = 'rgba(56, 189, 248, 0.85)'
  sctx.lineWidth = 2.5
  sctx.beginPath()
  sctx.arc(spotPos.x, spotPos.y, spotPos.r, 0, Math.PI * 2)
  sctx.stroke()
}

function toggleSpotlight() {
  spotlightActive.value = !spotlightActive.value
  openPopover.value = ''
  if (spotlightActive.value) {
    const rect = container.value?.getBoundingClientRect()
    spotPos.x = (rect?.width || 800) / 2
    spotPos.y = (rect?.height || 500) / 2
    void nextTick(drawSpotlight)
    showToast('聚光灯已开启：拖动移动聚焦区，滚轮调半径，再点「教具→聚光灯」关闭')
  }
}
function onSpotDown(e: PointerEvent) {
  const rect = spotCanvas.value!.getBoundingClientRect()
  spotPos.dragging = true
  spotPos.x = e.clientX - rect.left
  spotPos.y = e.clientY - rect.top
  try {
    spotCanvas.value!.setPointerCapture(e.pointerId)
  } catch {
    /* noop */
  }
  drawSpotlight()
}
function onSpotMove(e: PointerEvent) {
  if (!spotPos.dragging) return
  const rect = spotCanvas.value!.getBoundingClientRect()
  spotPos.x = e.clientX - rect.left
  spotPos.y = e.clientY - rect.top
  drawSpotlight()
}
function onSpotWheel(e: WheelEvent) {
  e.preventDefault()
  spotPos.r = Math.max(60, Math.min(420, spotPos.r + (e.deltaY < 0 ? 18 : -18)))
  drawSpotlight()
}

let curtainDragging = false
function onCurtainDown(e: PointerEvent) {
  curtainDragging = true
  try {
    ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
  } catch {
    /* noop */
  }
}
function onCurtainMove(e: PointerEvent) {
  if (!curtainDragging) return
  const rect = container.value?.getBoundingClientRect()
  const relY = e.clientY - (rect?.top || 0)
  curtainHeight.value = Math.max(48, Math.min((rect?.height || 600) - 60, relY))
}
function onCurtainUp() {
  curtainDragging = false
}

function setTimerPreset(sec: number) {
  stopTimer()
  timerSec.value = sec
}
function toggleTimerRun() {
  if (timerRunning.value) {
    stopTimer()
  } else {
    if (timerSec.value <= 0) timerSec.value = 180
    timerRunning.value = true
    timerHandle = setInterval(() => {
      timerSec.value = Math.max(0, timerSec.value - 1)
      if (timerSec.value === 0) {
        stopTimer()
        showToast('随堂倒计时结束！')
      }
    }, 1000)
  }
}
function stopTimer() {
  timerRunning.value = false
  if (timerHandle) {
    clearInterval(timerHandle)
    timerHandle = undefined
  }
}
function closeTimer() {
  stopTimer()
  timerActive.value = false
}

/* ==================== Files, PNG Export & True Fullscreen ==================== */
function downloadBlob(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob)
  const link = window.document.createElement('a')
  link.href = url
  link.download = name
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function save() {
  if (!props.allowFiles) return
  finishPointer()
  openPopover.value = ''
  downloadBlob(
    new Blob([JSON.stringify(documentState.value)], { type: 'application/json' }),
    `${(documentState.value.title || '白板').trim()}.whiteboard.json`,
  )
}

function exportPng() {
  if (!props.allowFiles || !board.value) return
  finishPointer()
  openPopover.value = ''
  const link = window.document.createElement('a')
  link.href = board.value.toDataURL('image/png')
  link.download = `${(documentState.value.title || '白板').trim()}-第${pageIndex.value + 1}页.png`
  link.click()
  showToast('已导出当前页高清 PNG')
}

async function openFile(event: Event) {
  if (props.readonly || !props.allowFiles) return
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  try {
    if (file.size > MAX_FILE_BYTES) throw new Error('白板文件不能超过 2 MB')
    const next = parseDocument(await file.text())
    if (props.readonly) return
    if (
      countStrokes(documentState.value) &&
      !window.confirm('打开文件会替换当前白板，请确认已保存。')
    ) {
      return
    }
    cancelActiveInteraction()
    undoStacks.clear()
    redoStacks.clear()
    selectedIds.clear()
    recolorPickerOpen.value = false
    historyTick.value++
    documentState.value = next
    pages.value = extractPages(next)
    pageIndex.value = 0
    inkRev++
    imgRev++
    emit('update:modelValue', next)
    emit('import-document', next)
    error.value = ''
    openPopover.value = ''
    updateSelectionBar()
    schedule()
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '无法打开白板文件'
  }
}

function captureFullscreenState(): FullscreenRestoreState {
  const native = Boolean(container.value && window.document.fullscreenElement === container.value)
  return { active: isFullscreen.value || native, native }
}

function cancelPendingNativeFullscreenRestore() {
  pendingNativeFsCleanup?.()
  pendingNativeFsCleanup = null
}

function armNativeFullscreenUpgrade() {
  cancelPendingNativeFullscreenRestore()
  const cleanup = () => {
    window.removeEventListener('pointerdown', onGesture, true)
    window.removeEventListener('keydown', onKey, true)
    if (pendingNativeFsCleanup === cleanup) pendingNativeFsCleanup = null
  }
  const tryUpgrade = () => {
    cleanup()
    if (!isFullscreen.value || !container.value || window.document.fullscreenElement === container.value) return
    const req = container.value.requestFullscreen?.()
    if (req && typeof req.catch === 'function') void req.catch(() => {})
  }
  const onGesture = (e: PointerEvent) => {
    if (captureModalOpen.value) return
    const target = e.target as HTMLElement | null
    if (target?.closest('[data-test="wb-fullscreen-btn"]')) {
      cleanup()
      return
    }
    tryUpgrade()
  }
  const onKey = (e: KeyboardEvent) => {
    if (captureModalOpen.value) return
    const k = e.key.toLowerCase()
    if (k === 'escape' || k === 'f') {
      cleanup()
      return
    }
    tryUpgrade()
  }
  pendingNativeFsCleanup = cleanup
  window.addEventListener('pointerdown', onGesture, true)
  window.addEventListener('keydown', onKey, true)
}

async function restoreFullscreenIfNeeded(state: FullscreenRestoreState | null) {
  if (!state?.active) return
  const el = container.value
  if (!el) return
  if (window.document.fullscreenElement === el) {
    wasNativeFullscreen = true
    isFullscreen.value = true
    refreshBoardRect()
    liveTick.value++
    updateSelectionBar()
    schedule()
    return
  }
  if (state.native && typeof el.requestFullscreen === 'function') {
    try {
      await el.requestFullscreen()
      wasNativeFullscreen = true
      isFullscreen.value = true
      refreshBoardRect()
      liveTick.value++
      updateSelectionBar()
      schedule()
      return
    } catch {
      wasNativeFullscreen = false
      isFullscreen.value = true
      refreshBoardRect()
      liveTick.value++
      updateSelectionBar()
      schedule()
      armNativeFullscreenUpgrade()
      return
    }
  }
  isFullscreen.value = true
  refreshBoardRect()
  liveTick.value++
  updateSelectionBar()
  schedule()
}

async function fullscreen() {
  cancelPendingNativeFullscreenRestore()
  try {
    if (window.document.fullscreenElement === container.value) {
      await window.document.exitFullscreen()
      wasNativeFullscreen = window.document.fullscreenElement === container.value
      isFullscreen.value = wasNativeFullscreen
    } else if (isFullscreen.value) {
      wasNativeFullscreen = false
      isFullscreen.value = false
    } else if (container.value?.requestFullscreen) {
      await container.value.requestFullscreen()
      wasNativeFullscreen = true
      isFullscreen.value = true
    } else {
      isFullscreen.value = true
    }
  } catch {
    isFullscreen.value = !isFullscreen.value
    if (!isFullscreen.value) wasNativeFullscreen = false
  }
  refreshBoardRect()
  liveTick.value++
  updateSelectionBar()
  schedule()
  if (spotlightActive.value) drawSpotlight()
}

function onFullscreenChange() {
  const nativeFs = window.document.fullscreenElement === container.value
  if (nativeFs) {
    wasNativeFullscreen = true
    cancelPendingNativeFullscreenRestore()
    isFullscreen.value = true
  } else if (wasNativeFullscreen) {
    wasNativeFullscreen = false
    isFullscreen.value = false
  }
  refreshBoardRect()
  liveTick.value++
  updateSelectionBar()
  schedule()
  if (spotlightActive.value) drawSpotlight()
}

/* ==================== Keyboard Shortcuts ==================== */
function onKeyDown(e: KeyboardEvent) {
  const active = window.document.activeElement
  if (active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || (active as HTMLElement).isContentEditable)) {
    return
  }
  if (e.key === 'Shift') shiftDown = true
  if (e.code === 'Space' && !spaceDown) {
    spaceDown = true
    return
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
    e.preventDefault()
    if (e.shiftKey) redoStroke()
    else undoStroke()
    return
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'y') {
    e.preventDefault()
    redoStroke()
    return
  }
  const k = e.key.toLowerCase()
  if (k === 'escape') {
    openPopover.value = ''
    recolorPickerOpen.value = false
    helpOpen.value = false
    zenMode.value = false
    return
  }
  if (k === 'f' && !e.ctrlKey && !e.metaKey) {
    void fullscreen()
    return
  }
  if (k === '0' && !e.ctrlKey && !e.metaKey) {
    resetCamera()
    return
  }
  if (props.readonly) return
  if (k === 'v' && !props.collaborative) selectTool('select')
  else if (k === 'p') selectTool('pen')
  else if (k === 'e' && props.allowEraser) selectTool('eraser')
  else if (k === 'h') selectTool('hand')
  else if (k === 's' && !props.collaborative) selectTool('shape')
  else if (k === 't' && !props.collaborative) selectTool('text')
  else if (k === 'l') selectTool('laser')
  else if ((k === 'delete' || k === 'backspace') && selectedIds.size) deleteSelected()
}

function onKeyUp(e: KeyboardEvent) {
  if (e.key === 'Shift') shiftDown = false
  if (e.code === 'Space') spaceDown = false
}

function onWindowBlur() {
  spaceDown = false
  shiftDown = false
  cancelActiveInteraction()
}

onMounted(() => {
  refreshBoardRect()
  observer = new ResizeObserver(() => {
    refreshBoardRect()
    liveTick.value++
    updateSelectionBar()
    schedule()
    if (spotlightActive.value) drawSpotlight()
  })
  if (board.value) observer.observe(board.value)
  window.addEventListener('keydown', onKeyDown)
  window.addEventListener('keyup', onKeyUp)
  window.addEventListener('paste', onPaste)
  window.addEventListener('blur', onWindowBlur)
  window.document.addEventListener('fullscreenchange', onFullscreenChange)
  schedule()
})

onActivated(() => {
  refreshBoardRect()
  schedule()
})

onDeactivated(() => {
  cancelPendingNativeFullscreenRestore()
  clearLocalImageFocusFallback()
  onWindowBlur()
})

onBeforeUnmount(() => {
  cancelPendingNativeFullscreenRestore()
  clearLocalImageFocusFallback()
  stopAllLiveStreams()
  cancelActiveInteraction()
  stopTimer()
  clearTimeout(toastTimer)
  clearTimeout(zoomHudTimer)
  observer?.disconnect()
  cancelAnimationFrame(frame)
  window.removeEventListener('keydown', onKeyDown)
  window.removeEventListener('keyup', onKeyUp)
  window.removeEventListener('paste', onPaste)
  window.removeEventListener('blur', onWindowBlur)
  window.document.removeEventListener('fullscreenchange', onFullscreenChange)
})

defineExpose({ fullscreen, resetCamera, fitContent, exportPng, save, insertImageDataUrl, openFileDialog: () => jsonFileInput.value?.click() })
</script>

<template>
  <section
    ref="container"
    class="whiteboard-editor"
    :class="{ 'is-drawing': isDrawing, 'zen-mode': zenMode, 'pseudo-fullscreen': isFullscreen }"
    :style="{ background: currentTheme.bg }"
    :data-revision="redrawVersion"
    @contextmenu="onRootContextMenu"
  >
    <!-- 100% 满屏主画布 -->
    <canvas
      ref="board"
      class="wb-canvas"
      :class="{ locked: readonly }"
      :style="{ cursor: canvasCursor }"
      aria-label="白板画布"
      draggable="false"
      @contextmenu.prevent
      @dragstart.prevent
      @touchstart="onCanvasTouchStart"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="finishPointer"
      @pointercancel="cancelActiveInteraction"
      @lostpointercapture="finishPointer"
      @pointerleave="onPointerLeave"
      @wheel="onWheel"
    />

    <!-- 课堂教具叠加层：聚光灯 / 幕布 / 倒计时 -->
    <canvas
      v-if="spotlightActive"
      ref="spotCanvas"
      class="spotlight-layer"
      draggable="false"
      @contextmenu.prevent
      @dragstart.prevent
      @touchstart.prevent
      @pointerdown="onSpotDown"
      @pointermove="onSpotMove"
      @pointerup="spotPos.dragging = false"
      @wheel="onSpotWheel"
    />

    <div v-if="curtainActive" class="curtain-layer" :style="{ height: `${curtainHeight}px` }">
      <div
        class="curtain-handle"
        @pointerdown="onCurtainDown"
        @pointermove="onCurtainMove"
        @pointerup="onCurtainUp"
      >
        <span>上下拖动揭晓板书</span>
        <button type="button" class="curtain-close" @pointerdown.stop @click="curtainActive = false">✕</button>
      </div>
    </div>

    <div v-if="timerActive" class="timer-widget">
      <div class="timer-head">
        <span>随堂倒计时</span>
        <button type="button" class="wb-btn mini" @click="closeTimer">✕</button>
      </div>
      <div class="timer-display" :class="{ urgent: timerSec > 0 && timerSec <= 15 }">{{ formattedTimer }}</div>
      <div class="timer-controls">
        <button type="button" @click="setTimerPreset(60)">1分</button>
        <button type="button" @click="setTimerPreset(180)">3分</button>
        <button type="button" @click="setTimerPreset(300)">5分</button>
        <button type="button" class="primary" @click="toggleTimerRun">{{ timerRunning ? '暂停' : '开始' }}</button>
      </div>
    </div>

    <!-- 原地文本输入框 -->
    <textarea
      v-if="textEditor.visible"
      ref="textEditorEl"
      v-model="textEditor.value"
      class="inline-text-editor"
      rows="1"
      placeholder="输入板书文字，Ctrl+Enter 确认"
      :style="{
        left: `${textEditor.left}px`,
        top: `${textEditor.top}px`,
        fontSize: `${Math.round(textEditor.fontSize * camera.zoom)}px`,
        color: textEditor.color,
      }"
      @keydown.ctrl.enter.prevent="commitTextEditorIfOpen"
      @keydown.meta.enter.prevent="commitTextEditorIfOpen"
      @keydown.esc="textEditor.visible = false"
    />

    <!-- 选中对象浮动操作条 -->
    <div
      v-if="selBar.show"
      class="selection-bar"
      data-test="wb-selection-bar"
      :style="{ left: `${selBar.left}px`, top: `${selBar.top}px` }"
      @pointerdown.stop
    >
      <button v-if="selBar.canReorder" type="button" class="wb-btn" data-test="wb-sel-front-btn" title="置于顶层" @click="bringSelectedToFront">置顶</button>
      <button v-if="selBar.canReorder" type="button" class="wb-btn" data-test="wb-sel-back-btn" title="置于底层" @click="sendSelectedToBack">置底</button>
      <button type="button" class="wb-btn" data-test="wb-sel-dup-btn" @click="duplicateSelected">复制</button>
      <button
        v-if="selBar.canRecolor"
        type="button"
        class="wb-btn sel-recolor-btn"
        :class="{ active: recolorPickerOpen }"
        data-test="wb-sel-recolor-btn"
        title="修改选中对象颜色"
        @click="recolorPickerOpen = !recolorPickerOpen"
      >
        <span
          class="sel-color-dot"
          :style="{ '--sel-dot-color': selBar.currentColor || curPen.color }"
        />
        <span>改色</span>
      </button>
      <button type="button" class="wb-btn danger" data-test="wb-sel-del-btn" @click="deleteSelected">删除</button>

      <div
        v-if="recolorPickerOpen && selBar.canRecolor"
        class="sel-color-popover"
        :class="{ below: selBar.top < 150 }"
        data-test="wb-sel-color-popover"
        @pointerdown.stop
      >
        <button
          v-for="c in PALETTE"
          :key="c"
          type="button"
          class="swatch sel-swatch"
          :class="{ active: selBar.currentColor.toLowerCase() === c.toLowerCase() }"
          :style="{ background: c }"
          :aria-label="`修改颜色为 ${c}`"
          @click="recolorSelected(c)"
        />
        <label class="custom-color-wrap sel-swatch" title="自定义任意颜色">
          <input
            type="color"
            :value="selBar.currentColor || curPen.color"
            @focus="recolorCustomUndoPushed = false"
            @input="recolorSelected(($event.target as HTMLInputElement).value, true)"
            @change="recolorCustomUndoPushed = false"
          />
        </label>
      </div>
    </div>

    <!-- 实时直播画面悬浮控制条 -->
    <div
      v-for="ov in liveOverlays"
      :key="ov.item.id"
      class="live-control-bar ui-chrome"
      data-test="wb-live-bar"
      :style="{ left: `${ov.left}px`, top: `${ov.top}px` }"
      @pointerdown.stop
    >
      <span class="live-dot" :class="{ paused: ov.item.paused }" />
      <span class="live-label" :title="ov.item.label">{{ ov.item.label }}</span>
      <span v-if="ov.item.paused" class="live-paused-tag">已暂停</span>
      <button type="button" class="live-act-btn" :title="ov.item.paused ? '继续实时画面' : '暂停冻结画面'" @click="toggleLivePause(ov.item)">
        {{ ov.item.paused ? '继续' : '暂停' }}
      </button>
      <button type="button" class="live-act-btn accent" title="定格当前画面为永久图片导入白板" @click="snapshotLiveStreamToBoard(ov.item)">
        定格入板
      </button>
      <button type="button" class="live-act-btn" :title="ov.item.savedRect ? '还原原始尺寸' : '铺满当前视口'" @click="toggleLiveFit(ov.item)">
        {{ ov.item.savedRect ? '还原' : '铺满' }}
      </button>
      <button type="button" class="live-act-btn" :class="{ on: ov.item.locked }" :title="ov.item.locked ? '解锁位置' : '锁定位置防止误拖'" @click="toggleLiveLock(ov.item)">
        {{ ov.item.locked ? '已锁' : '锁定' }}
      </button>
      <button type="button" class="live-act-btn" :class="{ on: ov.item.pinnedAllPages }" title="翻页时保持显示" @click="toggleLivePin(ov.item)">
        跨页
      </button>
      <button type="button" class="live-act-btn danger" title="停止实时直播" @click="removeLiveStream(ov.item.id, '已停止实时直播')">
        ✕
      </button>
    </div>

    <!-- 错误与提示条 -->
    <p v-if="error" class="wb-error" role="alert">{{ error }}</p>
    <div v-if="toastMsg" class="wb-toast" role="status">{{ toastMsg }}</div>
    <div v-if="zoomHudVisible" class="zoom-hud">{{ zoomPercent }}</div>

    <!-- 左上角轻悬浮胶囊 -->
    <div class="float-pill top-left ui-chrome auto-fade">
      <button type="button" class="wb-btn" title="菜单与文件操作" @click="togglePop('menu')">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M4 7h16M4 12h16M4 17h16" stroke-linecap="round" /></svg>
      </button>
      <slot name="top-left">
        <div class="wb-title">
          <strong>{{ documentState.title }}</strong>
          <span>{{ totalElementsOnCurrentPage }} 笔{{ readonly ? ' · 只读' : '' }}</span>
        </div>
      </slot>
    </div>

    <!-- 右上角轻悬浮胶囊 -->
    <div class="float-pill top-right ui-chrome auto-fade">
      <slot name="top-right" />
      <button type="button" class="wb-btn" title="隐藏悬浮栏（专注展示）" @click="openPopover = ''; zenMode = true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor">
          <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z" />
          <circle cx="12" cy="12" r="3" />
        </svg>
      </button>
      <button type="button" class="wb-btn" :class="{ active: isFullscreen }" data-test="wb-fullscreen-btn" title="真·全屏黑板 (F)" @click="fullscreen">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor">
          <path d="M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3" stroke-linecap="round" />
        </svg>
        <span class="btn-txt">{{ isFullscreen ? '退出全屏' : '全屏' }}</span>
      </button>
    </div>

    <!-- 专注模式恢复浮标 -->
    <button v-if="zenMode" type="button" class="zen-exit-btn" @click="zenMode = false">恢复工具栏</button>

    <!-- 左下角胶囊：撤销 / 重做 + 多页翻页 -->
    <div v-if="(!readonly && !collaborative) || pages.length > 1" class="float-pill bottom-left ui-chrome auto-fade">
      <template v-if="!readonly && !collaborative">
        <button type="button" class="wb-btn" :disabled="!canUndo" title="撤销 (Ctrl+Z)" @click="undoStroke">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor">
            <path d="M9 14L4 9l5-5" />
            <path d="M20 20v-7a4 4 0 0 0-4-4H4" stroke-linecap="round" />
          </svg>
          <span class="sr-only">撤销</span>
        </button>
        <button type="button" class="wb-btn" :disabled="!canRedo" title="重做 (Ctrl+Y)" @click="redoStroke">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor">
            <path d="M15 14l5-5-5-5" />
            <path d="M4 20v-7a4 4 0 0 1 4-4h12" stroke-linecap="round" />
          </svg>
          <span class="sr-only">重做</span>
        </button>
        <div class="wb-divider" />
      </template>

      <template v-if="!collaborative">
        <button type="button" class="wb-btn" :disabled="pageIndex === 0" title="上一页" @click="switchPage(pageIndex - 1)">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M15 18l-6-6 6-6" stroke-linecap="round" stroke-linejoin="round" /></svg>
        </button>
        <button type="button" class="wb-btn num" title="页面缩略图管理" @click="togglePop('pages')">
          {{ pageIndex + 1 }} / {{ pages.length }}
        </button>
        <button type="button" class="wb-btn" :disabled="pageIndex >= pages.length - 1" title="下一页" @click="switchPage(pageIndex + 1)">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M9 18l6-6-6-6" stroke-linecap="round" stroke-linejoin="round" /></svg>
        </button>
        <button v-if="!readonly" type="button" class="wb-btn" title="新建一页黑板" @click="addPage">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M12 5v14M5 12h14" stroke-linecap="round" /></svg>
        </button>
      </template>
    </div>

    <!-- 正底部悬浮主工具坞 -->
    <div v-if="!readonly" class="float-pill bottom-dock ui-chrome">
      <button v-if="!collaborative" type="button" class="wb-btn dock-tool" :class="{ active: tool === 'select' }" title="选择与移动 (V)" @click="selectTool('select')">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M5 3l14 8-6.5 1.8L10 19.5 5 3z" stroke-linejoin="round" /></svg>
        <span class="lbl">选择</span>
      </button>
      <button type="button" class="wb-btn dock-tool" :class="{ active: tool === 'hand' }" title="抓手漫游 (H / 空格)" @click="selectTool('hand')">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M18 11V6a2 2 0 0 0-4 0v4M14 10V4a2 2 0 0 0-4 0v6M10 10.5V6a2 2 0 0 0-4 0v8l-1.5-1.5a2 2 0 0 0-2.8 2.8l5.1 5.1A4 4 0 0 0 9.6 22H15a5 5 0 0 0 5-5v-4a2 2 0 0 0-2-2z" stroke-linecap="round" stroke-linejoin="round" /></svg>
        <span class="lbl">漫游</span>
      </button>

      <div class="wb-divider" />

      <!-- 3支一键快捷画笔槽 -->
      <div class="pen-slots" aria-label="画笔快捷槽">
        <button
          v-for="(slot, idx) in penSlots"
          :key="idx"
          type="button"
          class="pen-slot"
          :class="{ active: tool === 'pen' && activeSlot === idx }"
          :title="`${BRUSH_META[slot.brush].label}（再次点击调粗细/颜色/材质）`"
          @click="selectPenSlot(idx)"
        >
          <span class="pen-nib" :style="{ background: slot.color, opacity: slot.brush === 'highlighter' ? 0.68 : 1 }">
            <span
              class="pen-nib-dot"
              :style="{ width: `${Math.max(4, Math.min(13, Math.round(slot.width * 0.45 + 3)))}px`, height: `${Math.max(4, Math.min(13, Math.round(slot.width * 0.45 + 3)))}px` }"
            />
          </span>
          <span class="pen-slot-tag">{{ BRUSH_META[slot.brush].label }}</span>
        </button>
      </div>
      <span class="sr-only">画笔</span>

      <button
        v-if="allowEraser"
        type="button"
        class="wb-btn dock-tool"
        :class="{ active: tool === 'eraser' }"
        title="橡皮擦：再次点击切换大小与整块擦除 (E)"
        @click="selectTool('eraser')"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M20 20H7L3 16a2 2 0 0 1 0-2.83l9.59-9.58a2 2 0 0 1 2.82 0l5.18 5.18a2 2 0 0 1 0 2.82L12.17 20" stroke-linecap="round" stroke-linejoin="round" /></svg>
        <span class="lbl">{{ eraserLabel }}</span>
      </button>

      <template v-if="!collaborative">
        <div class="wb-divider" />
        <button type="button" class="wb-btn dock-tool" :class="{ active: tool === 'shape' }" title="几何图形与坐标轴 (S)" @click="selectTool('shape')">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><rect x="3" y="3" width="8" height="8" rx="1.5" /><circle cx="17" cy="7" r="4" /><path d="M12 13l7 8H5l7-8z" stroke-linejoin="round" /></svg>
          <span class="lbl">图形</span>
        </button>
        <button type="button" class="wb-btn dock-tool" :class="{ active: tool === 'text' }" title="文字工具 (T)" @click="selectTool('text')">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M4 7V4h16v3M12 4v16M9 20h6" stroke-linecap="round" stroke-linejoin="round" /></svg>
          <span class="lbl">文字</span>
        </button>
        <button
          v-if="allowFiles"
          type="button"
          class="wb-btn dock-tool"
          :class="{ active: openPopover === 'media' }"
          title="插入本地图片、捕获屏幕截图或 Ctrl+V 粘贴"
          data-test="wb-media-btn"
          @click="togglePop('media')"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><rect x="3" y="4" width="18" height="16" rx="2" /><circle cx="8.5" cy="9.5" r="1.5" /><path d="M21 15l-5-5L5 20" stroke-linecap="round" stroke-linejoin="round" /></svg>
          <span class="lbl">贴图</span>
        </button>
        <button
          v-if="allowFiles"
          type="button"
          class="wb-btn dock-tool live-dock-btn"
          :class="{ active: openPopover === 'live' || hasActiveLiveStream }"
          title="实时直播屏幕/窗口或摄像头/实物展台到白板"
          data-test="wb-live-btn"
          @click="togglePop('live')"
        >
          <span v-if="hasActiveLiveStream" class="live-badge-dot" />
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><rect x="2.5" y="4.5" width="19" height="13" rx="2" /><path d="M8 21h8M12 17.5V21" stroke-linecap="round" /><polygon points="10,8.5 15.5,11 10,13.5" fill="currentColor" stroke="none" /></svg>
          <span class="lbl">直播</span>
        </button>
      </template>

      <button type="button" class="wb-btn dock-tool" :class="{ active: tool === 'laser' }" title="激光笔：圈画重点后自动消散 (L)" @click="selectTool('laser')">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M12 2v4M12 18v4M4.93 4.93l2.83 2.83M16.24 16.24l2.83 2.83M2 12h4M18 12h4M4.93 19.07l2.83-2.83M16.24 7.76l2.83-2.83" stroke-linecap="round" /><circle cx="12" cy="12" r="2.5" fill="currentColor" /></svg>
        <span class="lbl">激光</span>
      </button>

      <template v-if="!collaborative">
        <div class="wb-divider" />
        <button type="button" class="wb-btn dock-tool" :class="{ active: openPopover === 'bg' }" title="板面底色与学科底纹" @click="togglePop('bg')">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><rect x="3" y="3" width="18" height="18" rx="2" /><path d="M3 9h18M9 21V9" /></svg>
          <span class="lbl">板面</span>
        </button>
        <button type="button" class="wb-btn dock-tool" :class="{ active: openPopover === 'widgets' || spotlightActive || curtainActive || timerActive }" title="课堂教具：聚光灯 / 幕布 / 倒计时" @click="togglePop('widgets')">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z" stroke-linejoin="round" /></svg>
          <span class="lbl">教具</span>
        </button>
      </template>
    </div>

    <!-- 右下角缩放胶囊 -->
    <div class="float-pill bottom-right ui-chrome auto-fade">
      <button type="button" class="wb-btn" title="缩小画布" @click="zoomByFactor(1 / 1.2)">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M5 12h14" stroke-linecap="round" /></svg>
      </button>
      <button type="button" class="wb-btn num" title="点击复位到 100% (0)" @click="resetCamera">{{ zoomPercent }}</button>
      <button type="button" class="wb-btn" title="放大画布" @click="zoomByFactor(1.2)">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M12 5v14M5 12h14" stroke-linecap="round" /></svg>
      </button>
      <button type="button" class="wb-btn" title="自适应全部板书" @click="fitContent">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7" stroke-linecap="round" stroke-linejoin="round" /></svg>
      </button>
    </div>

    <!-- ============== 二级悬浮气泡 ============== -->

    <!-- 1. 左上菜单 -->
    <div v-if="openPopover === 'menu'" class="popover popover-top-left">
      <div class="menu-list">
        <slot name="menu-actions" />
        <template v-if="allowFiles">
          <button type="button" class="menu-item" @click="exportPng"><span>导出当前页高清 PNG</span><kbd>PNG</kbd></button>
          <button type="button" class="menu-item" @click="save"><span>保存文件</span><kbd>JSON</kbd></button>
          <button v-if="!readonly" type="button" class="menu-item" @click="jsonFileInput?.click()"><span>打开文件</span></button>
          <div class="menu-sep" />
        </template>
        <template v-if="!readonly">
          <div class="toggle-row">
            <span>仅触控笔书写（防手掌误触）</span>
            <button type="button" class="wb-switch" :class="{ on: stylusOnly }" @click="stylusOnly = !stylusOnly" />
          </div>
          <div v-if="allowEraser" class="toggle-row">
            <span>大面积手掌自动黑板擦</span>
            <button type="button" class="wb-switch" :class="{ on: palmErase }" @click="palmErase = !palmErase" />
          </div>
          <div class="menu-sep" />
        </template>
        <button type="button" class="menu-item" @click="openPopover = ''; helpOpen = true"><span>快捷键与手势指南</span><kbd>?</kbd></button>
        <button
          v-if="!readonly && !collaborative"
          type="button"
          class="menu-item danger"
          :disabled="!totalElementsOnCurrentPage"
          @click="clearBoard"
        >
          <span>清空</span>
        </button>
        <p v-if="notice" class="menu-notice">{{ notice }}</p>
      </div>
    </div>

    <!-- 2. 画笔属性气泡 -->
    <div v-if="openPopover === 'pen' && !readonly" class="popover popover-bottom">
      <div class="pop-section-title">
        <span>画笔材质</span>
        <span class="pop-hint">{{ BRUSH_META[curPen.brush].desc }}</span>
      </div>
      <div class="grid-btns">
        <button
          v-for="kind in (['chalk', 'pen', 'pencil', 'marker', 'highlighter', 'laser'] as const)"
          :key="kind"
          type="button"
          class="chip-btn"
          :class="{ active: curPen.brush === kind }"
          @click="setBrushKind(kind)"
        >
          <span>{{ BRUSH_META[kind].label }}</span>
        </button>
      </div>

      <div class="brush-preview-box" :style="{ background: currentTheme.bg }">
        <canvas ref="brushPreviewCanvas" width="320" height="40" />
      </div>

      <div class="pop-section-title">
        <span>笔迹粗细</span>
        <span class="num">{{ curPen.width }} px</span>
      </div>
      <div class="size-row">
        <div class="size-presets">
          <button
            v-for="sz in [2, 5, 10, 18, 28]"
            :key="sz"
            type="button"
            class="size-dot-btn"
            :class="{ active: curPen.width === sz }"
            @click="setPenWidth(sz)"
          >
            <i :style="{ width: `${Math.min(18, Math.max(4, Math.round(sz * 0.55 + 3)))}px`, height: `${Math.min(18, Math.max(4, Math.round(sz * 0.55 + 3)))}px` }" />
          </button>
        </div>
        <input type="range" min="1" max="48" :value="curPen.width" @input="setPenWidth(Number(($event.target as HTMLInputElement).value))" />
      </div>

      <div class="pop-section-title">
        <span>教学色彩</span>
        <span class="mono">{{ curPen.color.toUpperCase() }}</span>
      </div>
      <div class="color-grid">
        <button
          v-for="c in PALETTE"
          :key="c"
          type="button"
          class="swatch"
          :class="{ active: curPen.color.toLowerCase() === c.toLowerCase() }"
          :style="{ background: c }"
          :aria-label="`画笔颜色 ${c}`"
          :aria-pressed="curPen.color.toLowerCase() === c.toLowerCase()"
          @click="setPenColor(c)"
        />
        <label class="custom-color-wrap" title="自定义任意颜色">
          <input type="color" :value="curPen.color" @input="setPenColor(($event.target as HTMLInputElement).value)" />
        </label>
      </div>
    </div>

    <!-- 3. 橡皮擦气泡 -->
    <div v-if="openPopover === 'eraser' && !readonly && allowEraser" class="popover popover-bottom">
      <div class="pop-section-title">
        <span>擦除方式</span>
        <span class="pop-hint">{{ eraserDesc }}</span>
      </div>
      <div v-if="!collaborative" class="grid-btns">
        <button type="button" class="chip-btn" :class="{ active: eraserMode === 'pixel' }" @click="eraserMode = 'pixel'">
          <span>局部橡皮</span><small>调大小精擦</small>
        </button>
        <button type="button" class="chip-btn" :class="{ active: eraserMode === 'stroke' }" @click="eraserMode = 'stroke'">
          <span>整笔擦除</span><small>划过即消</small>
        </button>
        <button type="button" class="chip-btn" :class="{ active: eraserMode === 'area' }" @click="eraserMode = 'area'">
          <span>圈选擦整块</span><small>画圈清一片</small>
        </button>
      </div>

      <div v-if="eraserMode === 'pixel' || collaborative" style="display:flex;flex-direction:column;gap:8px">
        <div class="pop-section-title">
          <span>橡皮大小</span>
          <span class="num">{{ eraserSize }} px</span>
        </div>
        <div class="size-row">
          <div class="size-presets">
            <button
              v-for="sz in [18, 36, 64, 100]"
              :key="sz"
              type="button"
              class="size-dot-btn"
              :class="{ active: eraserSize === sz }"
              @click="eraserSize = sz"
            >
              <i :style="{ width: `${Math.round(sz * 0.16 + 4)}px`, height: `${Math.round(sz * 0.16 + 4)}px` }" />
            </button>
          </div>
          <input type="range" min="10" max="120" :value="eraserSize" @input="eraserSize = Number(($event.target as HTMLInputElement).value)" />
        </div>
      </div>

      <div v-if="!collaborative" ref="slideWrapEl" class="slide-clear">
        <div class="slide-clear-fill" :style="{ width: `${slideDx ? slideDx + 24 : 0}px` }" />
        <div
          ref="slideKnobEl"
          class="slide-clear-knob"
          :style="{ transform: `translateX(${slideDx}px)` }"
          @pointerdown="onSlideDown"
          @pointermove="onSlideMove"
          @pointerup="onSlideUp"
          @pointercancel="onSlideUp"
        >
          »
        </div>
        <span>向右滑动清空当前页</span>
      </div>
    </div>

    <!-- 4. 几何图形气泡 -->
    <div v-if="openPopover === 'shape' && !readonly && !collaborative" class="popover popover-bottom">
      <div class="pop-section-title">
        <span>几何与教学图形</span>
        <span style="font-weight:400">按住 Shift 正圆/水平</span>
      </div>
      <div class="grid-btns">
        <button
          v-for="item in SHAPE_LIST"
          :key="item.id"
          type="button"
          class="chip-btn"
          :class="{ active: shapeType === item.id }"
          @click="shapeType = item.id; tool = 'shape'; openPopover = ''"
        >
          <span>{{ item.label }}</span>
        </button>
      </div>
      <div class="toggle-row">
        <span>图形半透明填充</span>
        <button type="button" class="wb-switch" :class="{ on: shapeFill }" @click="shapeFill = !shapeFill" />
      </div>
    </div>

    <!-- 4.5 贴图与截屏气泡 -->
    <div v-if="openPopover === 'media' && !readonly && !collaborative && allowFiles" class="popover popover-bottom">
      <div class="pop-section-title">
        <span>贴图与屏幕截屏导入</span>
        <span class="pop-hint">也支持 Ctrl+V 粘贴</span>
      </div>
      <div class="grid-btns cols-2">
        <button
          type="button"
          class="chip-btn"
          data-test="wb-capture-screen-btn"
          :disabled="capturingScreen"
          @click="startScreenCapture"
        >
          <span>{{ capturingScreen ? '正在捕获屏幕…' : '捕获屏幕截图' }}</span>
          <small>选屏幕/窗口并框选裁剪导入</small>
        </button>
        <button
          type="button"
          class="chip-btn"
          data-test="wb-import-local-img-btn"
          @click="triggerLocalImagePicker"
        >
          <span>导入本地图片</span>
          <small>支持 PNG / JPG / WebP</small>
        </button>
      </div>
    </div>

    <!-- 4.6 实时直播气泡 -->
    <div v-if="openPopover === 'live' && !readonly && !collaborative && allowFiles" class="popover popover-bottom live-popover">
      <div class="pop-section-title">
        <span>白板实时直播（可直接在其上批注）</span>
        <span class="pop-hint">最多 {{ MAX_LIVE_STREAMS }} 路</span>
      </div>
      <div class="grid-btns cols-2">
        <button
          type="button"
          class="chip-btn"
          data-test="wb-live-display-btn"
          :disabled="liveBusy || liveStreams.length >= MAX_LIVE_STREAMS"
          @click="startDisplayLiveStream"
        >
          <span>直播屏幕 / 窗口</span>
          <small>投屏 PPT、仿真实验、网页</small>
        </button>
        <button
          type="button"
          class="chip-btn"
          data-test="wb-live-camera-btn"
          :disabled="liveBusy || liveStreams.length >= MAX_LIVE_STREAMS"
          @click="startCameraLiveStream()"
        >
          <span>摄像头 / 实物展台</span>
          <small>实时展示纸质题目与实验</small>
        </button>
      </div>
      <div v-if="cameraDevices.length > 1" class="live-cam-row">
        <span>选择镜头</span>
        <select v-model="selectedCameraId" class="live-cam-select">
          <option v-for="cam in cameraDevices" :key="cam.deviceId" :value="cam.deviceId">{{ cam.label }}</option>
        </select>
      </div>
      <div v-if="liveStreams.length" class="live-active-list">
        <div class="pop-section-title">
          <span>正在直播（{{ liveStreams.length }}）</span>
          <button type="button" class="wb-btn mini-danger" @click="stopAllLiveStreams(); openPopover = ''; showToast('已停止全部实时直播')">全部停止</button>
        </div>
        <div v-for="ls in liveStreams" :key="ls.id" class="live-active-item">
          <div class="live-active-meta">
            <span class="live-dot" :class="{ paused: ls.paused }" />
            <span class="live-active-name">{{ ls.label }}</span>
          </div>
          <div class="live-active-actions">
            <button type="button" class="live-act-btn" @click="toggleLivePause(ls)">{{ ls.paused ? '继续' : '暂停' }}</button>
            <button type="button" class="live-act-btn accent" @click="snapshotLiveStreamToBoard(ls); openPopover = ''">定格入板</button>
            <button type="button" class="live-act-btn danger" @click="removeLiveStream(ls.id, '已停止实时直播')">停止</button>
          </div>
        </div>
      </div>
    </div>

    <!-- 5. 板面与学科底纹气泡 -->
    <div v-if="openPopover === 'bg' && !readonly && !collaborative" class="popover popover-bottom">
      <div class="pop-section-title"><span>板面底色</span><span style="font-weight:400">纯净无杂点</span></div>
      <div class="theme-grid">
        <button
          v-for="tKey in (['blackboard', 'slate', 'whiteboard', 'warm'] as const)"
          :key="tKey"
          type="button"
          class="theme-card"
          :class="{ active: curPage.theme === tKey }"
          @click="setTheme(tKey)"
        >
          <span class="theme-swatch" :style="{ background: THEMES[tKey].bg }" />
          <span>{{ THEMES[tKey].name }}</span>
        </button>
      </div>
      <div class="pop-section-title"><span>学科辅助底纹（默认关闭）</span></div>
      <div class="grid-btns cols-4">
        <button
          v-for="pat in PATTERN_LIST"
          :key="pat.id"
          type="button"
          class="chip-btn"
          :class="{ active: curPage.pattern === pat.id }"
          @click="setPattern(pat.id)"
        >
          <span>{{ pat.label }}</span>
        </button>
      </div>
    </div>

    <!-- 6. 课堂教具气泡 -->
    <div v-if="openPopover === 'widgets' && !readonly && !collaborative" class="popover popover-bottom">
      <div class="pop-section-title"><span>课堂辅助教具（不污染板书）</span></div>
      <div class="grid-btns">
        <button type="button" class="chip-btn" :class="{ active: spotlightActive }" @click="toggleSpotlight">
          <span>聚光灯</span><small>聚焦重点</small>
        </button>
        <button type="button" class="chip-btn" :class="{ active: curtainActive }" @click="curtainActive = !curtainActive; openPopover = ''">
          <span>遮挡幕布</span><small>逐步揭晓</small>
        </button>
        <button type="button" class="chip-btn" :class="{ active: timerActive }" @click="timerActive = !timerActive; openPopover = ''">
          <span>倒计时</span><small>随堂测验</small>
        </button>
      </div>
    </div>

    <!-- 7. 多页缩略图抽屉 -->
    <div v-if="openPopover === 'pages' && !collaborative" class="popover popover-bottom-left">
      <div class="pop-section-title">
        <span>板书页面管理</span>
        <button v-if="!readonly" type="button" class="wb-btn mini-accent" @click="addPage">+ 新建页</button>
      </div>
      <div class="pages-list">
        <div
          v-for="(p, idx) in pages"
          :key="p.id"
          class="page-card"
          :class="{ active: idx === pageIndex }"
          :style="{ background: THEMES[p.theme].bg }"
          @click="switchPage(idx); openPopover = ''"
        >
          <img v-if="pageThumbs[idx]" :src="pageThumbs[idx]" :alt="`第 ${idx + 1} 页`" />
          <div class="page-card-bar">
            <span>第 {{ idx + 1 }} 页</span>
            <div v-if="!readonly" class="page-mini-actions">
              <button type="button" @click.stop="duplicatePage(idx)">复制</button>
              <button v-if="pages.length > 1" type="button" @click.stop="deletePage(idx)">删</button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 快捷键帮助弹窗 -->
    <div v-if="helpOpen" class="help-modal" @click.self="helpOpen = false">
      <div class="help-card">
        <h3>
          <span>手势与快捷键指南</span>
          <button type="button" class="wb-btn mini" @click="helpOpen = false">✕</button>
        </h3>
        <div class="help-grid">
          <div class="help-row"><span>双指捏合 / 张开</span><kbd>缩放画布</kbd></div>
          <div class="help-row"><span>双指同时拖动</span><kbd>平移画布</kbd></div>
          <div class="help-row"><span>鼠标滚轮</span><kbd>光标缩放</kbd></div>
          <div class="help-row"><span>空格 + 拖动 / 中键</span><kbd>临时抓手</kbd></div>
          <div class="help-row"><span>选择 / 画笔 / 橡皮</span><kbd>V / P / E</kbd></div>
          <div class="help-row"><span>图形 / 文字 / 激光</span><kbd>S / T / L</kbd></div>
          <div class="help-row"><span>真·全屏 / 复位 100%</span><kbd>F / 0</kbd></div>
          <div class="help-row"><span>撤销 / 重做</span><kbd>Ctrl+Z / Y</kbd></div>
          <div class="help-row"><span>粘贴截图贴题</span><kbd>Ctrl+V</kbd></div>
          <div class="help-row"><span>删除选中对象</span><kbd>Delete</kbd></div>
        </div>
      </div>
    </div>

    <!-- 隐藏文件选择器（仅 allowFiles=true 时挂载，兼容桌面端安全约束） -->
    <input v-if="allowFiles" ref="jsonFileInput" class="wb-file" type="file" accept=".json,application/json" @change="openFile" />
    <input v-if="allowFiles && !readonly && !collaborative" ref="imgFileInput" class="wb-file" type="file" accept="image/*" @change="onImageFileChange" @cancel="onImageFileCancel" />

    <!-- 屏幕截屏预览与框选裁剪弹窗（复用助教截屏裁剪组件） -->
    <ScreenCaptureModal
      v-if="captureModalOpen && capturedFrame"
      :visible="captureModalOpen"
      :frame="capturedFrame"
      :busy="capturingScreen"
      :teleport-to="isFullscreen && container ? container : 'body'"
      @confirm="onScreenCaptureConfirm"
      @recapture="startScreenCapture"
      @close="closeCaptureModal"
    />

    <!-- 非协作场景隐藏语义快捷按钮：便于键盘/辅助工具与测试直接触发清空 -->
    <button
      v-if="!readonly && !collaborative"
      type="button"
      class="sr-only"
      :disabled="!totalElementsOnCurrentPage"
      @click="clearBoard"
    >
      清空
    </button>
  </section>
</template>

<style scoped>
.whiteboard-editor {
  --dock-bg: rgba(18, 24, 22, 0.86);
  --dock-border: rgba(255, 255, 255, 0.14);
  --dock-shadow: 0 12px 36px rgba(0, 0, 0, 0.42), 0 2px 8px rgba(0, 0, 0, 0.24);
  --wb-text: #f1f5f2;
  --wb-dim: #9fb0a8;
  --wb-accent: #38bdf8;
  --wb-accent-bg: rgba(56, 189, 248, 0.2);

  position: relative;
  width: 100%;
  height: 100%;
  min-height: 360px;
  overflow: hidden;
  user-select: none;
  -webkit-user-select: none;
  -webkit-touch-callout: none;
  -webkit-user-drag: none;
  color: var(--wb-text);
  font-family: 'Microsoft YaHei UI', 'PingFang SC', system-ui, sans-serif;
  box-sizing: border-box;
}

.whiteboard-editor:fullscreen,
.whiteboard-editor.pseudo-fullscreen {
  position: fixed;
  inset: 0;
  z-index: 3500;
  width: 100vw;
  height: 100vh;
  border-radius: 0;
  margin: 0;
  padding: 0;
}

.wb-canvas {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  display: block;
  touch-action: none;
  -webkit-touch-callout: none;
  -webkit-user-drag: none;
}
.wb-canvas.locked {
  touch-action: none;
}

/* 通用毛玻璃悬浮胶囊 */
.float-pill {
  position: absolute;
  z-index: 30;
  display: flex;
  align-items: center;
  gap: 5px;
  padding: 5px 7px;
  background: var(--dock-bg);
  border: 1px solid var(--dock-border);
  border-radius: 16px;
  backdrop-filter: blur(18px) saturate(1.4);
  -webkit-backdrop-filter: blur(18px) saturate(1.4);
  box-shadow: var(--dock-shadow);
  transition: opacity 0.2s ease, transform 0.2s ease;
}

.whiteboard-editor.is-drawing .auto-fade {
  opacity: 0.24;
  pointer-events: none;
}
.whiteboard-editor.zen-mode .ui-chrome {
  opacity: 0 !important;
  pointer-events: none !important;
  transform: translateY(10px);
}

.top-left { top: 12px; left: 12px; max-width: calc(100% - 220px); }
.top-right { top: 12px; right: 12px; }
.bottom-left { bottom: 14px; left: 12px; }
.bottom-right { bottom: 14px; right: 12px; }

.bottom-dock {
  bottom: 14px;
  left: 50%;
  transform: translateX(-50%);
  padding: 5px 8px;
  gap: 4px;
  border-radius: 20px;
  max-width: calc(100% - 310px);
}
.whiteboard-editor.zen-mode .bottom-dock {
  transform: translateX(-50%) translateY(20px);
}

.zen-exit-btn {
  position: absolute;
  top: 14px;
  right: 14px;
  z-index: 60;
  padding: 8px 14px;
  border-radius: 999px;
  border: 1px solid var(--dock-border);
  background: var(--dock-bg);
  color: var(--wb-text);
  backdrop-filter: blur(14px);
  cursor: pointer;
  font: inherit;
  font-size: 13px;
  box-shadow: var(--dock-shadow);
}

.wb-title {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 0 6px;
  min-width: 0;
}
.wb-title strong {
  font-size: 13.5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 180px;
}
.wb-title span {
  font-size: 11.5px;
  color: var(--wb-dim);
  white-space: nowrap;
}

.wb-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-width: 36px;
  height: 36px;
  padding: 0 8px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: var(--wb-text);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  transition: background 0.14s ease, color 0.14s ease;
  white-space: nowrap;
}
.wb-btn:hover { background: rgba(255, 255, 255, 0.12); }
.wb-btn:disabled { opacity: 0.34; cursor: default; pointer-events: none; }
.wb-btn.active {
  background: var(--wb-accent-bg);
  color: #7dd3fc;
  box-shadow: inset 0 0 0 1px rgba(56, 189, 248, 0.45);
}
.wb-btn.danger { color: #fda4af; }
.wb-btn.mini { min-width: 26px; height: 26px; padding: 0; }
.wb-btn.mini-accent { height: 26px; background: var(--wb-accent-bg); color: #7dd3fc; font-size: 12px; }
.wb-btn.num { font-variant-numeric: tabular-nums; min-width: 48px; font-weight: 600; }
.wb-btn svg { width: 18px; height: 18px; flex: 0 0 auto; stroke-width: 1.9; }

.dock-tool {
  flex-direction: column;
  gap: 2px;
  min-width: 46px;
  height: 48px;
  padding: 4px 7px;
  border-radius: 12px;
}
.dock-tool .lbl { font-size: 10.5px; line-height: 1; color: var(--wb-dim); }
.dock-tool.active .lbl { color: #bae6fd; font-weight: 600; }

.pen-slots {
  display: flex;
  align-items: center;
  gap: 3px;
  padding: 0 4px;
  background: rgba(255, 255, 255, 0.05);
  border-radius: 12px;
  height: 48px;
}
.pen-slot {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  width: 40px;
  height: 42px;
  border: 0;
  border-radius: 9px;
  background: transparent;
  cursor: pointer;
  color: var(--wb-dim);
  transition: background 0.14s, transform 0.14s;
}
.pen-slot:hover { background: rgba(255, 255, 255, 0.09); }
.pen-slot.active {
  background: rgba(255, 255, 255, 0.16); /* intentional light: active slot highlight on dark dock */
  box-shadow: inset 0 0 0 1.5px rgba(255, 255, 255, 0.36);
  transform: translateY(-2px);
}
.pen-nib {
  width: 21px;
  height: 21px;
  border-radius: 50%;
  border: 2px solid rgba(255, 255, 255, 0.8);
  box-shadow: 0 2px 6px rgba(0, 0, 0, 0.35);
  display: grid;
  place-items: center;
}
.pen-nib-dot { border-radius: 50%; background: rgba(0, 0, 0, 0.25); }
.pen-slot-tag { font-size: 9.5px; line-height: 1; }
.pen-slot.active .pen-slot-tag { color: #fff; font-weight: 600; }

.wb-divider {
  width: 1px;
  height: 24px;
  background: rgba(255, 255, 255, 0.14);
  margin: 0 2px;
  flex: 0 0 auto;
}

/* 二级弹出气泡 */
.popover {
  position: absolute;
  z-index: 45;
  background: rgba(20, 27, 25, 0.94);
  border: 1px solid rgba(255, 255, 255, 0.15);
  border-radius: 18px;
  padding: 14px;
  box-shadow: 0 18px 50px rgba(0, 0, 0, 0.55);
  backdrop-filter: blur(22px) saturate(1.4);
  display: flex;
  flex-direction: column;
  gap: 12px;
  color: var(--wb-text);
  width: min(356px, calc(100% - 16px));
  max-width: calc(100vw - 16px);
  min-width: 0;
  box-sizing: border-box;
}
.popover-bottom {
  bottom: 74px;
  left: 50%;
  transform: translateX(-50%);
  max-height: calc(100vh - 150px);
  max-height: calc(100dvh - 150px);
  overflow-y: auto;
}
.popover-top-left {
  top: 60px;
  left: 12px;
  width: min(260px, calc(100% - 24px));
  max-height: calc(100vh - 120px);
  max-height: calc(100dvh - 120px);
  overflow-y: auto;
}
.popover-bottom-left {
  bottom: 62px;
  left: 12px;
  width: min(320px, calc(100% - 24px));
  max-height: 60vh;
  max-height: 60dvh;
  overflow-y: auto;
}

.pop-section-title {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--wb-dim);
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.pop-hint { font-weight: 400; color: #7dd3fc; }
.mono { font-family: ui-monospace, Consolas, monospace; font-size: 11px; }

.grid-btns { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }
.grid-btns.cols-4 { grid-template-columns: repeat(4, 1fr); }
.chip-btn {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  padding: 8px 6px;
  border-radius: 11px;
  border: 1px solid rgba(255, 255, 255, 0.1);
  background: rgba(255, 255, 255, 0.04);
  color: var(--wb-text);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.chip-btn:hover { background: rgba(255, 255, 255, 0.11); }
.chip-btn.active {
  background: var(--wb-accent-bg);
  border-color: rgba(56, 189, 248, 0.65);
  color: #bae6fd;
  font-weight: 600;
}
.chip-btn small { font-size: 10px; color: var(--wb-dim); font-weight: 400; }

.brush-preview-box {
  height: 40px;
  border-radius: 10px;
  border: 1px solid rgba(255, 255, 255, 0.1);
  overflow: hidden;
}
.brush-preview-box canvas { width: 100%; height: 100%; display: block; }

.size-row { display: flex; align-items: center; gap: 10px; }
.size-presets { display: flex; align-items: center; gap: 5px; }
.size-dot-btn {
  width: 28px; height: 28px; border-radius: 8px; border: 1px solid transparent;
  background: rgba(255, 255, 255, 0.05); cursor: pointer; display: grid; place-items: center;
}
.size-dot-btn.active { background: var(--wb-accent-bg); border-color: rgba(56, 189, 248, 0.6); }
.size-dot-btn i { display: block; border-radius: 50%; background: #eef2f0; /* intentional light: brush size dot on dark dock */ }
.size-row input[type='range'] { flex: 1; accent-color: #38bdf8; cursor: pointer; }

.color-grid { display: grid; grid-template-columns: repeat(7, 1fr); gap: 7px; align-items: center; }
.swatch {
  width: 26px; height: 26px; border-radius: 50%; padding: 0;
  border: 2px solid rgba(255, 255, 255, 0.22); cursor: pointer; justify-self: center;
}
.swatch.active { border-color: #fff; box-shadow: 0 0 0 2.5px #38bdf8; }
.custom-color-wrap {
  width: 26px; height: 26px; border-radius: 50%; overflow: hidden;
  border: 2px dashed rgba(255, 255, 255, 0.45); cursor: pointer; justify-self: center; position: relative;
  background: conic-gradient(from 0deg, #f87171, #fbbf24, #34d399, #38bdf8, #a78bfa, #f472b6, #f87171);
}
.custom-color-wrap input { position: absolute; inset: -6px; width: 42px; height: 42px; opacity: 0; cursor: pointer; }

.slide-clear {
  position: relative; height: 38px; border-radius: 12px;
  background: rgba(251, 113, 133, 0.14); border: 1px solid rgba(251, 113, 133, 0.35);
  display: flex; align-items: center; justify-content: center; overflow: hidden;
  font-size: 12px; color: #fda4af; touch-action: none;
}
.slide-clear-fill { position: absolute; left: 0; top: 0; bottom: 0; background: rgba(244, 63, 94, 0.45); pointer-events: none; }
.slide-clear-knob {
  position: absolute; left: 4px; top: 4px; bottom: 4px; width: 40px; border-radius: 8px;
  background: #f43f5e; color: #fff; display: grid; place-items: center; cursor: grab; font-weight: 700;
}

.theme-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }
.theme-card {
  display: flex; flex-direction: column; align-items: center; gap: 5px; padding: 6px;
  border-radius: 11px; border: 1.5px solid rgba(255, 255, 255, 0.1);
  background: rgba(255, 255, 255, 0.03); cursor: pointer; color: var(--wb-text); font: inherit; font-size: 11.5px;
}
.theme-card.active { border-color: #38bdf8; background: var(--wb-accent-bg); }
.theme-swatch { width: 100%; height: 30px; border-radius: 7px; border: 1px solid rgba(255, 255, 255, 0.18); }

.pages-list { display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px; overflow-y: auto; max-height: 44vh; }
.page-card { border-radius: 10px; overflow: hidden; border: 2px solid rgba(255, 255, 255, 0.12); cursor: pointer; }
.page-card.active { border-color: #38bdf8; }
.page-card img { width: 100%; aspect-ratio: 16 / 10; object-fit: cover; display: block; }
.page-card-bar { display: flex; align-items: center; justify-content: space-between; padding: 4px 7px; font-size: 11px; background: rgba(0, 0, 0, 0.45); }
.page-mini-actions { display: flex; gap: 4px; }
.page-mini-actions button { border: 0; background: rgba(255, 255, 255, 0.14); color: #fff; border-radius: 5px; padding: 2px 5px; font-size: 10.5px; cursor: pointer; }

.menu-list { display: flex; flex-direction: column; gap: 3px; }
.menu-item {
  display: flex; align-items: center; justify-content: space-between; gap: 10px;
  padding: 8px 10px; border: 0; border-radius: 9px; background: transparent;
  color: var(--wb-text); font: inherit; font-size: 13px; cursor: pointer; text-align: left;
}
.menu-item:hover { background: rgba(255, 255, 255, 0.1); }
.menu-item:disabled { opacity: 0.4; cursor: default; }
.menu-item.danger { color: #fda4af; }
.menu-item kbd { font-family: ui-monospace, Consolas, monospace; font-size: 11px; color: var(--wb-dim); background: rgba(255, 255, 255, 0.08); padding: 2px 6px; border-radius: 5px; }
.menu-sep { height: 1px; background: rgba(255, 255, 255, 0.1); margin: 4px 0; }
.menu-notice { margin: 4px 6px 0; font-size: 11.5px; color: var(--wb-dim); line-height: 1.5; }

.toggle-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 4px 6px; font-size: 12.5px; }
.wb-switch {
  position: relative; width: 36px; height: 20px; border-radius: 999px;
  background: rgba(255, 255, 255, 0.2); /* intentional light: translucent track on dark glass dock */
  border: 0; cursor: pointer; padding: 0; flex: 0 0 auto;
}
.wb-switch::after {
  content: ''; position: absolute; left: 2px; top: 2px; width: 16px; height: 16px;
  border-radius: 50%; background: #fff; /* intentional light: switch thumb on dark glass dock */
  transition: transform 0.15s;
}
.wb-switch.on { background: #0ea5e9; }
.wb-switch.on::after { transform: translateX(16px); }

/* 文本 / 选中条 / 教具 / 反馈 */
.inline-text-editor {
  position: absolute; z-index: 42; min-width: 160px; min-height: 40px; padding: 6px 10px;
  border: 1.5px dashed rgba(56, 189, 248, 0.85); border-radius: 8px;
  background: rgba(15, 25, 22, 0.65); outline: none; resize: both;
  font-family: inherit; line-height: 1.35;
}
.selection-bar {
  position: absolute; z-index: 38; transform: translateX(-50%);
  display: flex; align-items: center; gap: 4px; padding: 4px 6px; border-radius: 12px;
  background: var(--dock-bg); border: 1px solid var(--dock-border); box-shadow: var(--dock-shadow);
}
.sel-recolor-btn {
  gap: 5px;
}
.sel-color-dot {
  width: 11px;
  height: 11px;
  border-radius: 50%;
  background: var(--sel-dot-color, currentColor);
  border: 1.5px solid rgba(255, 255, 255, 0.72);
  flex: 0 0 auto;
}
.sel-color-popover {
  position: absolute;
  left: 50%;
  bottom: calc(100% + 8px);
  transform: translateX(-50%);
  display: grid;
  grid-template-columns: repeat(7, 24px);
  gap: 6px;
  padding: 8px 10px;
  border-radius: 14px;
  background: var(--dock-bg);
  border: 1px solid var(--dock-border);
  box-shadow: var(--dock-shadow);
  backdrop-filter: blur(18px) saturate(1.4);
  -webkit-backdrop-filter: blur(18px) saturate(1.4);
  z-index: 40;
}
.sel-color-popover.below {
  bottom: auto;
  top: calc(100% + 8px);
}
.sel-swatch {
  width: 24px;
  height: 24px;
}
.spotlight-layer { position: absolute; inset: 0; z-index: 20; cursor: move; }
.curtain-layer {
  position: absolute; left: 0; right: 0; top: 0; z-index: 21;
  background: linear-gradient(180deg, #101916 0%, #16241f 100%);
  border-bottom: 3px solid #38bdf8; box-shadow: 0 12px 32px rgba(0, 0, 0, 0.55);
}
.curtain-handle {
  position: absolute; bottom: -17px; left: 50%; transform: translateX(-50%);
  padding: 5px 16px; border-radius: 999px; background: #0ea5e9; color: #fff;
  font-size: 12px; font-weight: 600; cursor: ns-resize; display: flex; align-items: center; gap: 8px;
}
.curtain-close { border: 0; background: transparent; color: #fff; cursor: pointer; font: inherit; }

.timer-widget {
  position: absolute; top: 68px; right: 14px; z-index: 35;
  display: flex; flex-direction: column; gap: 8px; padding: 12px 14px; min-width: 190px;
  border-radius: 16px; background: var(--dock-bg); border: 1px solid var(--dock-border); box-shadow: var(--dock-shadow);
}
.timer-head { display: flex; justify-content: space-between; align-items: center; font-size: 12px; color: var(--wb-dim); }
.timer-display { font-size: 30px; font-weight: 700; text-align: center; font-variant-numeric: tabular-nums; color: #7dd3fc; }
.timer-display.urgent { color: #fb7185; }
.timer-controls { display: flex; gap: 6px; justify-content: center; }
.timer-controls button { border: 0; border-radius: 8px; padding: 5px 9px; cursor: pointer; background: rgba(255, 255, 255, 0.12); color: #fff; font: inherit; font-size: 12px; }
.timer-controls button.primary { background: #0ea5e9; }

.wb-error {
  position: absolute; top: 64px; left: 50%; transform: translateX(-50%); z-index: 65;
  margin: 0; background: rgba(127, 29, 29, 0.92); color: #fecaca;
  border: 1px solid rgba(252, 165, 165, 0.35); padding: 8px 14px; border-radius: 10px; font-size: 13px;
}
.wb-toast {
  position: absolute; top: 66px; left: 50%; transform: translateX(-50%); z-index: 62;
  padding: 7px 16px; border-radius: 999px; background: rgba(15, 23, 20, 0.92);
  border: 1px solid rgba(255, 255, 255, 0.16); color: var(--wb-text); font-size: 12.5px; pointer-events: none;
}
.wb-ai-banner {
  position: absolute;
  top: 64px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 61;
  pointer-events: none;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  max-width: min(560px, calc(100% - 32px));
  padding: 7px 14px;
  border-radius: 999px;
  background: rgba(15, 23, 42, 0.84);
  border: 1px solid rgba(148, 163, 184, 0.28);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.26);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  color: #f1f5f9;
  font-size: 12.5px;
  line-height: 1.3;
}
.wb-ai-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #38bdf8;
  box-shadow: 0 0 0 0 rgba(56, 189, 248, 0.65);
  flex-shrink: 0;
  animation: wb-ai-pulse 1.5s ease-in-out infinite;
}
.wb-ai-label {
  font-weight: 500;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wb-ai-detail {
  color: #94a3b8;
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  flex-shrink: 0;
}
@keyframes wb-ai-pulse {
  0%, 100% { opacity: 1; box-shadow: 0 0 0 0 rgba(56, 189, 248, 0.6); }
  50% { opacity: 0.72; box-shadow: 0 0 0 6px rgba(56, 189, 248, 0); }
}
.wb-fade-enter-active,
.wb-fade-leave-active {
  transition: opacity 0.18s ease, transform 0.18s ease;
}
.wb-fade-enter-from,
.wb-fade-leave-to {
  opacity: 0;
  transform: translate(-50%, -6px);
}
.zoom-hud {
  position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%); z-index: 25;
  padding: 8px 18px; border-radius: 999px; background: rgba(15, 23, 20, 0.78);
  font-size: 16px; font-weight: 600; font-variant-numeric: tabular-nums; pointer-events: none;
}

.help-modal {
  position: absolute; inset: 0; z-index: 80; display: flex; align-items: center; justify-content: center;
  background: rgba(0, 0, 0, 0.55); backdrop-filter: blur(4px);
}
.help-card {
  width: min(500px, 92vw); max-height: 80vh; overflow-y: auto;
  background: #161f1c; border: 1px solid rgba(255, 255, 255, 0.15); border-radius: 18px; padding: 18px 20px;
}
.help-card h3 { margin: 0 0 12px; font-size: 15px; display: flex; justify-content: space-between; align-items: center; }
.help-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px 16px; font-size: 12.5px; }
.help-row { display: flex; justify-content: space-between; align-items: center; padding: 5px 0; border-bottom: 1px solid rgba(255, 255, 255, 0.06); }
.help-row kbd { font-family: ui-monospace, Consolas, monospace; font-size: 11px; padding: 2px 6px; border-radius: 5px; background: rgba(255, 255, 255, 0.1); color: #bae6fd; }

.wb-file { display: none; }
.sr-only {
  position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
  overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0;
}

.live-dock-btn {
  position: relative;
}
.live-badge-dot {
  position: absolute;
  top: 4px;
  right: 6px;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #ef4444;
  box-shadow: 0 0 0 0 rgba(239, 68, 68, 0.7);
  animation: wb-live-pulse 1.4s ease-in-out infinite;
}
@keyframes wb-live-pulse {
  0%, 100% { box-shadow: 0 0 0 0 rgba(239, 68, 68, 0.65); }
  50% { box-shadow: 0 0 0 6px rgba(239, 68, 68, 0); }
}

.live-control-bar {
  position: absolute;
  z-index: 28;
  transform: translateX(-50%);
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 8px;
  max-width: min(94%, 560px);
  border-radius: 999px;
  background: rgba(15, 23, 28, 0.88);
  border: 1px solid rgba(56, 189, 248, 0.4);
  box-shadow: 0 6px 20px rgba(0, 0, 0, 0.36);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  font-size: 11.5px;
  white-space: nowrap;
}
.live-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #ef4444;
  flex-shrink: 0;
  animation: wb-live-pulse 1.4s ease-in-out infinite;
}
.live-dot.paused {
  background: #fbbf24;
  animation: none;
}
.live-label {
  max-width: 130px;
  overflow: hidden;
  text-overflow: ellipsis;
  color: #e2e8f0;
  font-weight: 500;
}
.live-paused-tag {
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(251, 191, 36, 0.2);
  color: #fde68a;
  font-size: 10.5px;
}
.live-act-btn {
  padding: 3px 7px;
  border-radius: 7px;
  border: 1px solid rgba(255, 255, 255, 0.14);
  background: rgba(255, 255, 255, 0.08);
  color: #f1f5f9;
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
  transition: background 0.12s ease, border-color 0.12s ease;
}
.live-act-btn:hover { background: rgba(255, 255, 255, 0.18); /* intentional light: hover highlight on dark live control bar */ }
.live-act-btn.accent {
  background: rgba(56, 189, 248, 0.22);
  border-color: rgba(56, 189, 248, 0.45);
  color: #bae6fd;
}
.live-act-btn.on {
  background: rgba(74, 222, 128, 0.2);
  border-color: rgba(74, 222, 128, 0.45);
  color: #bbf7d0;
}
.live-act-btn.danger {
  background: rgba(239, 68, 68, 0.18);
  border-color: rgba(239, 68, 68, 0.4);
  color: #fecaca;
}
.live-popover {
  min-width: 310px;
}
.grid-btns.cols-2 {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
.live-cam-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
  font-size: 12px;
  color: var(--wb-dim);
}
.live-cam-select {
  flex: 1;
  min-width: 0;
  padding: 4px 8px;
  border-radius: 8px;
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(255, 255, 255, 0.08);
  color: var(--wb-text);
  font: inherit;
  font-size: 12px;
}
.live-cam-select option {
  background: #141c1a;
  color: #f1f5f2;
}
.live-active-list {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px solid rgba(255, 255, 255, 0.1);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.live-active-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.06);
}
.live-active-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.live-active-name {
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 130px;
}
.live-active-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}
.wb-btn.mini-danger {
  height: 24px;
  min-width: auto;
  padding: 0 8px;
  font-size: 11px;
  color: #fecaca;
  background: rgba(239, 68, 68, 0.18);
}

@media (max-width: 960px) {
  .top-left {
    top: 8px;
    left: 8px;
    max-width: calc(100% - 216px);
    min-width: 0;
    overflow: hidden;
  }
  .top-left .wb-title {
    min-width: 0;
    overflow: hidden;
  }
  .top-left .wb-title strong {
    display: block;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .top-right {
    top: 8px;
    right: 8px;
    max-width: calc(100% - 16px);
  }
  .bottom-dock { max-width: calc(100% - 16px); bottom: 10px; overflow-x: auto; }
  .bottom-left { bottom: 72px; left: 10px; }
  .bottom-right { bottom: 72px; right: 10px; }
  .btn-txt { display: none; }
}

@media (max-width: 600px) {
  .top-left {
    max-width: calc(100% - 200px);
  }
  .popover-bottom {
    bottom: 68px;
  }
  .help-grid {
    grid-template-columns: 1fr;
  }
}
</style>

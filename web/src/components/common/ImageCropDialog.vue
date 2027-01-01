<template>
  <el-dialog
    :model-value="visible"
    title="裁剪图片"
    width="640px"
    align-center
    destroy-on-close
    @update:model-value="onUpdateVisible"
    @closed="onClosed"
  >
    <div class="crop-wrap" ref="wrapRef">
      <div
        class="crop-stage"
        :style="ready ? stageStyle : loadingStageStyle"
        @mousedown.self="ready && onStageMouseDown($event)"
        @touchstart.self="ready && onStageMouseDown($event)"
      >
        <!-- ⚠ <img> 必须无条件挂载，否则 @load 永远不触发，ready 永远 false -->
        <img
          v-show="ready && imgUrl"
          :src="imgUrl"
          class="crop-image"
          :style="imgStyle"
          draggable="false"
          @load="onImgLoad"
          @error="onImgError"
        />
        <div
          v-if="cropReady"
          class="crop-box"
          :style="cropBoxStyle"
          @mousedown="onBoxDragStart"
          @touchstart="onBoxDragStart"
        >
          <div
            v-for="h in HANDLES"
            :key="h"
            :class="['crop-handle', `crop-handle-${h}`]"
            @mousedown.stop="(e: MouseEvent) => onHandleDragStart(e, h)"
            @touchstart.stop="(e: TouchEvent) => onHandleDragStart(e, h)"
          ></div>
        </div>
        <div v-if="!ready" class="crop-loading-overlay">正在加载图片…</div>
      </div>
      <div v-if="ready" class="crop-meta">
        <span class="crop-meta-item">原图 {{ rawW }} × {{ rawH }} px</span>
        <span class="crop-meta-item">裁剪 {{ cropOutW }} × {{ cropOutH }} px</span>
        <span class="crop-meta-item">输出 {{ targetSize }} × {{ targetSize }} px</span>
      </div>
    </div>

    <template #footer>
      <el-button @click="cancel">取消</el-button>
      <el-button type="primary" :disabled="!ready" @click="confirm">
        确认裁剪
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

interface Props {
  visible: boolean
  /** 待裁剪的原始文件 */
  source: File | null
  /** 输出方形边长（默认 512） */
  targetSize?: number
  /** 输出文件名前缀（默认 cropped） */
  outputName?: string
}

const props = withDefaults(defineProps<Props>(), {
  targetSize: 512,
  outputName: 'cropped',
})

const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  (e: 'confirm', file: File): void
  (e: 'cancel'): void
}>()

type Handle = 'nw' | 'ne' | 'sw' | 'se'
const HANDLES: Handle[] = ['nw', 'ne', 'sw', 'se']

const MAX_STAGE_W = 560
const MAX_STAGE_H = 420
const MIN_CROP = 40 // 屏幕像素，过小没法拖

const ready = ref(false)
const cropReady = ref(false)
const imgUrl = ref('')
const rawW = ref(0)
const rawH = ref(0)
const dispW = ref(0)
const dispH = ref(0)
const wrapRef = ref<HTMLElement | null>(null)

// 裁剪框（屏幕像素，相对 stage 左上）
const box = reactive({ x: 0, y: 0, size: 0 })

let drag: {
  mode: 'move' | Handle
  startX: number
  startY: number
  origX: number
  origY: number
  origSize: number
} | null = null

const stageStyle = computed(() => ({
  width: `${dispW.value}px`,
  height: `${dispH.value}px`,
}))

// 占位 stage 尺寸——图还没加载完时给一个合理大小，不至于塌成 0
const loadingStageStyle = {
  width: `${MAX_STAGE_W}px`,
  height: `${MAX_STAGE_H}px`,
}

const imgStyle = computed(() => ({
  width: `${dispW.value}px`,
  height: `${dispH.value}px`,
}))

const cropBoxStyle = computed(() => ({
  left: `${box.x}px`,
  top: `${box.y}px`,
  width: `${box.size}px`,
  height: `${box.size}px`,
}))

const cropOutW = computed(() => Math.round((box.size / dispW.value || 0) * rawW.value))
const cropOutH = computed(() => Math.round((box.size / dispH.value || 0) * rawH.value))

watch(
  () => props.visible,
  (v) => {
    if (v) void openFromSource()
    else reset()
  },
)

watch(() => props.source, () => {
  if (props.visible) void openFromSource()
})

async function openFromSource() {
  reset()
  if (!props.source) return
  imgUrl.value = URL.createObjectURL(props.source)
  await nextTick()
  // 等 <img> @load 触发 onImgLoad 完成尺寸计算
}

function onImgLoad(e: Event) {
  const img = e.target as HTMLImageElement
  rawW.value = img.naturalWidth
  rawH.value = img.naturalHeight
  const ratio = Math.min(MAX_STAGE_W / rawW.value, MAX_STAGE_H / rawH.value, 1)
  dispW.value = Math.max(1, Math.round(rawW.value * ratio))
  dispH.value = Math.max(1, Math.round(rawH.value * ratio))
  const side = Math.min(dispW.value, dispH.value)
  box.size = side
  box.x = (dispW.value - side) / 2
  box.y = (dispH.value - side) / 2
  cropReady.value = true
  ready.value = true
}

function onImgError() {
  ElMessage.error('图片加载失败')
  emit('update:visible', false)
  emit('cancel')
}

function reset() {
  ready.value = false
  cropReady.value = false
  rawW.value = 0
  rawH.value = 0
  dispW.value = 0
  dispH.value = 0
  box.x = 0
  box.y = 0
  box.size = 0
  if (imgUrl.value) {
    URL.revokeObjectURL(imgUrl.value)
    imgUrl.value = ''
  }
}

onBeforeUnmount(reset)

// ── 拖拽：移动 ───────────────────────────────────────────────────────
function eventXY(e: MouseEvent | TouchEvent): { x: number; y: number } {
  if ('touches' in e) {
    const t = e.touches[0] || e.changedTouches[0]
    return { x: t.clientX, y: t.clientY }
  }
  return { x: e.clientX, y: e.clientY }
}

function onStageMouseDown(e: MouseEvent | TouchEvent) {
  // 点空白区域：把裁剪框中心移到点击处
  const stage = (e.currentTarget as HTMLElement).getBoundingClientRect()
  const { x, y } = eventXY(e)
  box.x = clamp(x - stage.left - box.size / 2, 0, dispW.value - box.size)
  box.y = clamp(y - stage.top - box.size / 2, 0, dispH.value - box.size)
}

function onBoxDragStart(e: MouseEvent | TouchEvent) {
  e.preventDefault()
  const { x, y } = eventXY(e)
  drag = {
    mode: 'move',
    startX: x,
    startY: y,
    origX: box.x,
    origY: box.y,
    origSize: box.size,
  }
  bindDocMove()
}

function onHandleDragStart(e: MouseEvent | TouchEvent, h: Handle) {
  e.preventDefault()
  const { x, y } = eventXY(e)
  drag = {
    mode: h,
    startX: x,
    startY: y,
    origX: box.x,
    origY: box.y,
    origSize: box.size,
  }
  bindDocMove()
}

function bindDocMove() {
  document.addEventListener('mousemove', onDocMove)
  document.addEventListener('mouseup', onDocUp)
  document.addEventListener('touchmove', onDocMove, { passive: false })
  document.addEventListener('touchend', onDocUp)
}

function unbindDocMove() {
  document.removeEventListener('mousemove', onDocMove)
  document.removeEventListener('mouseup', onDocUp)
  document.removeEventListener('touchmove', onDocMove)
  document.removeEventListener('touchend', onDocUp)
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v))
}

function onDocMove(e: MouseEvent | TouchEvent) {
  if (!drag) return
  if ('preventDefault' in e) e.preventDefault()
  const { x, y } = eventXY(e)
  const dx = x - drag.startX
  const dy = y - drag.startY

  if (drag.mode === 'move') {
    box.x = clamp(drag.origX + dx, 0, dispW.value - box.size)
    box.y = clamp(drag.origY + dy, 0, dispH.value - box.size)
    return
  }

  // 角点缩放——保持正方形：取主导轴的位移作为 size delta
  let signX = 0
  let signY = 0
  if (drag.mode === 'nw') { signX = -1; signY = -1 }
  else if (drag.mode === 'ne') { signX = 1; signY = -1 }
  else if (drag.mode === 'sw') { signX = -1; signY = 1 }
  else if (drag.mode === 'se') { signX = 1; signY = 1 }
  const delta = (dx * signX + dy * signY) / 2

  // 由对角不动点反推 size 上下限
  const fixedRight = drag.origX + drag.origSize
  const fixedBottom = drag.origY + drag.origSize
  const fixedLeft = drag.origX
  const fixedTop = drag.origY

  let newSize = drag.origSize + delta
  // 限幅：不超出画面 + 不小于 MIN_CROP
  if (signX === 1 && signY === 1) {
    newSize = clamp(newSize, MIN_CROP, Math.min(dispW.value - fixedLeft, dispH.value - fixedTop))
    box.size = newSize
    box.x = fixedLeft
    box.y = fixedTop
  } else if (signX === -1 && signY === 1) {
    newSize = clamp(newSize, MIN_CROP, Math.min(fixedRight, dispH.value - fixedTop))
    box.size = newSize
    box.x = fixedRight - newSize
    box.y = fixedTop
  } else if (signX === 1 && signY === -1) {
    newSize = clamp(newSize, MIN_CROP, Math.min(dispW.value - fixedLeft, fixedBottom))
    box.size = newSize
    box.x = fixedLeft
    box.y = fixedBottom - newSize
  } else {
    newSize = clamp(newSize, MIN_CROP, Math.min(fixedRight, fixedBottom))
    box.size = newSize
    box.x = fixedRight - newSize
    box.y = fixedBottom - newSize
  }
}

function onDocUp() {
  drag = null
  unbindDocMove()
}

// ── 输出 ──────────────────────────────────────────────────────────────
function onUpdateVisible(v: boolean) {
  emit('update:visible', v)
  if (!v) emit('cancel')
}

function onClosed() {
  reset()
}

function cancel() {
  emit('update:visible', false)
  emit('cancel')
}

async function confirm() {
  if (!ready.value || !props.source) return
  const scaleX = rawW.value / dispW.value
  const scaleY = rawH.value / dispH.value
  const sx = Math.round(box.x * scaleX)
  const sy = Math.round(box.y * scaleY)
  const sw = Math.round(box.size * scaleX)
  const sh = Math.round(box.size * scaleY)

  const target = Math.max(32, Math.min(2048, props.targetSize | 0))

  const canvas = document.createElement('canvas')
  canvas.width = target
  canvas.height = target
  const ctx = canvas.getContext('2d')
  if (!ctx) return

  const img = new Image()
  img.src = imgUrl.value
  await new Promise<void>((resolve, reject) => {
    if (img.complete) return resolve()
    img.onload = () => resolve()
    img.onerror = () => reject(new Error('image decode failed'))
  })
  ctx.drawImage(img, sx, sy, sw, sh, 0, 0, target, target)

  // PNG 保持透明（PNG 源），否则 JPEG 减小体积
  const isPng = (props.source.type || '').toLowerCase().includes('png')
  const mime = isPng ? 'image/png' : 'image/jpeg'
  const quality = isPng ? undefined : 0.92
  const blob = await new Promise<Blob>((resolve, reject) => {
    canvas.toBlob(
      (b) => (b ? resolve(b) : reject(new Error('toBlob returned null'))),
      mime,
      quality,
    )
  })
  const ext = isPng ? '.png' : '.jpg'
  const file = new File([blob], `${props.outputName}-${Date.now()}${ext}`, { type: mime })
  emit('confirm', file)
  emit('update:visible', false)
}
</script>

<style scoped>
.crop-wrap {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
}
.crop-stage {
  position: relative;
  background: #1e1f22 repeating-conic-gradient(#2a2b2f 0% 25%, #1e1f22 25% 50%) 0 0 / 16px 16px;
  user-select: none;
  border-radius: 4px;
  overflow: hidden;
  max-width: 100%;
}
.crop-image {
  display: block;
  pointer-events: none;
  user-select: none;
  -webkit-user-drag: none;
}
.crop-box {
  position: absolute;
  border: 2px solid #5865f2;
  box-shadow: 0 0 0 9999px rgba(0, 0, 0, 0.45);
  border-radius: 50%;
  cursor: move;
  box-sizing: border-box;
}
.crop-handle {
  position: absolute;
  width: 14px;
  height: 14px;
  background: #fff;
  border: 1px solid #5865f2;
  border-radius: 50%;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.4);
}
.crop-handle-nw { left: -8px; top: -8px; cursor: nwse-resize; }
.crop-handle-ne { right: -8px; top: -8px; cursor: nesw-resize; }
.crop-handle-sw { left: -8px; bottom: -8px; cursor: nesw-resize; }
.crop-handle-se { right: -8px; bottom: -8px; cursor: nwse-resize; }

.crop-meta {
  display: flex;
  gap: 18px;
  font-size: 12px;
  color: var(--text-regular, #9aa6be);
  flex-wrap: wrap;
  justify-content: center;
}
.crop-loading-overlay {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--text-regular, #9aa6be);
  font-size: 13px;
  background: rgba(30, 31, 34, 0.55);
}
</style>

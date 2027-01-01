<template>
  <Teleport :to="props.teleportTo">
    <Transition name="ai-fade">
      <div
        v-if="visible && frame"
        class="ai-cap-backdrop"
        data-test="screen-capture-modal"
        role="dialog"
        aria-modal="true"
        aria-label="截屏预览与裁剪"
        @pointerdown.self="onCancel"
      >
        <div class="ai-cap-dialog">
          <header class="ai-cap-head">
            <div class="ai-cap-title-group">
              <span class="ai-cap-title">截屏预览</span>
              <span class="ai-cap-tip">可在图上拖拽框选局部区域，或直接添加整图</span>
            </div>
            <span class="ai-cap-size" data-test="capture-size">{{ sizeLabel }}</span>
            <button type="button" class="ai-cap-close" title="关闭" data-test="capture-close" @click="onCancel">
              <el-icon><Close /></el-icon>
            </button>
          </header>

          <div class="ai-cap-stage">
            <div
              ref="wrapEl"
              class="ai-cap-canvas-wrap"
              data-test="capture-stage"
              @pointerdown.prevent="onPointerDown"
              @pointermove="onPointerMove"
              @pointerup="onPointerUp"
              @pointercancel="onPointerUp"
            >
              <img
                ref="imgEl"
                :src="frame.dataUrl"
                alt="截屏预览"
                class="ai-cap-img"
                draggable="false"
              />
              <div
                v-if="selectionStyle"
                class="ai-cap-selection"
                data-test="capture-selection"
                :style="selectionStyle"
              >
                <span class="ai-cap-sel-badge">{{ crop!.width }} × {{ crop!.height }}</span>
              </div>
            </div>
          </div>

          <footer class="ai-cap-foot">
            <div class="ai-cap-foot-left">
              <el-button size="small" :disabled="exporting || busy" data-test="capture-recapture" @click="emit('recapture')">
                重新截屏
              </el-button>
              <el-button
                v-if="hasCrop"
                size="small"
                text
                :disabled="exporting || busy"
                data-test="capture-clear-crop"
                @click="crop = null"
              >
                清除选区
              </el-button>
            </div>
            <div class="ai-cap-foot-right">
              <el-button size="small" :disabled="exporting" data-test="capture-cancel" @click="onCancel">
                取消
              </el-button>
              <el-button
                size="small"
                type="primary"
                :loading="exporting || busy"
                data-test="capture-confirm"
                @click="onConfirm"
              >
                {{ hasCrop ? '裁剪并添加' : '直接添加整图' }}
              </el-button>
            </div>
          </footer>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Close } from '@element-plus/icons-vue'
import { exportCroppedFile, normalizeCropRect, type CapturedFrame, type CropRect } from './screenCapture'

const props = withDefaults(
  defineProps<{
    visible: boolean
    frame: CapturedFrame | null
    busy?: boolean
    teleportTo?: string | HTMLElement
  }>(),
  {
    teleportTo: 'body',
  },
)

const emit = defineEmits<{
  confirm: [file: File]
  recapture: []
  close: []
}>()

const wrapEl = ref<HTMLElement | null>(null)
const imgEl = ref<HTMLImageElement | null>(null)
const crop = ref<CropRect | null>(null)
const exporting = ref(false)

let dragging = false
let dragStart = { x: 0, y: 0 }

const hasCrop = computed(() => !!crop.value && crop.value.width >= 8 && crop.value.height >= 8)

const sizeLabel = computed(() => {
  if (!props.frame) return ''
  if (hasCrop.value && crop.value) return `已选 ${crop.value.width} × ${crop.value.height}`
  return `整图 ${props.frame.width} × ${props.frame.height}`
})

const selectionStyle = computed(() => {
  if (!props.frame || !hasCrop.value || !crop.value) return null
  const fw = props.frame.width || 1
  const fh = props.frame.height || 1
  return {
    left: `${(crop.value.x / fw) * 100}%`,
    top: `${(crop.value.y / fh) * 100}%`,
    width: `${(crop.value.width / fw) * 100}%`,
    height: `${(crop.value.height / fh) * 100}%`,
  }
})

function clientToSource(clientX: number, clientY: number): { x: number; y: number } | null {
  const el = imgEl.value ?? wrapEl.value
  if (!el || !props.frame) return null
  const rect = el.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return null
  const rx = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width))
  const ry = Math.max(0, Math.min(1, (clientY - rect.top) / rect.height))
  return {
    x: rx * props.frame.width,
    y: ry * props.frame.height,
  }
}

function onPointerDown(e: PointerEvent) {
  if (e.button !== 0 || !props.frame) return
  const pt = clientToSource(e.clientX, e.clientY)
  if (!pt) return
  dragging = true
  dragStart = pt
  crop.value = { x: Math.round(pt.x), y: Math.round(pt.y), width: 0, height: 0 }
  try {
    (e.currentTarget as HTMLElement | null)?.setPointerCapture?.(e.pointerId)
  } catch {
    // ignore pointer capture issues in synthetic tests
  }
}

function onPointerMove(e: PointerEvent) {
  if (!dragging || !props.frame) return
  const pt = clientToSource(e.clientX, e.clientY)
  if (!pt) return
  crop.value = normalizeCropRect(dragStart.x, dragStart.y, pt.x, pt.y, props.frame.width, props.frame.height)
}

function onPointerUp(e: PointerEvent) {
  if (!dragging) return
  dragging = false
  try {
    (e.currentTarget as HTMLElement | null)?.releasePointerCapture?.(e.pointerId)
  } catch {
    // ignore
  }
  if (!hasCrop.value) crop.value = null
}

function onCancel() {
  if (exporting.value) return
  crop.value = null
  emit('close')
}

async function onConfirm() {
  if (!props.frame || exporting.value || props.busy) return
  exporting.value = true
  try {
    const file = await exportCroppedFile(props.frame.canvas, hasCrop.value ? crop.value : null)
    crop.value = null
    emit('confirm', file)
  } finally {
    exporting.value = false
  }
}

function onKeydown(e: KeyboardEvent) {
  if (!props.visible || !props.frame) return
  if (e.key === 'Escape') {
    e.preventDefault()
    onCancel()
  } else if (e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.metaKey) {
    e.preventDefault()
    void onConfirm()
  }
}

watch(() => props.frame, () => {
  crop.value = null
  dragging = false
})

watch(() => props.visible, (open) => {
  if (typeof window === 'undefined') return
  if (open) {
    window.addEventListener('keydown', onKeydown)
  } else {
    window.removeEventListener('keydown', onKeydown)
    crop.value = null
    dragging = false
  }
}, { immediate: true })

onBeforeUnmount(() => {
  if (typeof window !== 'undefined') window.removeEventListener('keydown', onKeydown)
})
</script>

<style scoped>
.ai-cap-backdrop {
  position: fixed;
  inset: 0;
  z-index: 4200;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background: rgba(15, 23, 42, 0.72);
  backdrop-filter: blur(4px);
}
.ai-cap-dialog {
  display: flex;
  flex-direction: column;
  max-width: min(92vw, 1120px);
  max-height: 90vh;
  background: var(--surface, #fff);
  color: var(--ink-900, #111827);
  border: 1px solid var(--line, #e5e7eb);
  border-radius: 14px;
  box-shadow: 0 24px 64px rgba(0, 0, 0, 0.35);
  overflow: hidden;
}
.ai-cap-head {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--line-soft, #f1f5f9);
}
.ai-cap-title-group {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex: 1;
  min-width: 0;
}
.ai-cap-title {
  font-size: 14px;
  font-weight: 600;
  flex-shrink: 0;
}
.ai-cap-tip {
  font-size: 12px;
  color: var(--ink-500, #64748b);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ai-cap-size {
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  color: var(--ink-600, #475569);
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--surface-2, #f8fafc);
  border: 1px solid var(--line-soft, #e2e8f0);
  flex-shrink: 0;
}
.ai-cap-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border: none;
  border-radius: 7px;
  background: transparent;
  color: var(--ink-500, #64748b);
  cursor: pointer;
}
.ai-cap-close:hover {
  background: var(--line-soft, #f1f5f9);
  color: var(--ink-900, #111827);
}
.ai-cap-stage {
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 14px;
  background: #0f172a;
  overflow: auto;
}
.ai-cap-canvas-wrap {
  position: relative;
  display: inline-block;
  line-height: 0;
  cursor: crosshair;
  user-select: none;
  touch-action: none;
  overflow: hidden;
  border-radius: 6px;
}
.ai-cap-img {
  display: block;
  max-width: min(86vw, 1060px);
  max-height: 68vh;
  width: auto;
  height: auto;
  pointer-events: none;
}
.ai-cap-selection {
  position: absolute;
  border: 2px solid #38bdf8;
  box-shadow: 0 0 0 9999px rgba(0, 0, 0, 0.56);
  pointer-events: none;
  box-sizing: border-box;
}
.ai-cap-sel-badge {
  position: absolute;
  left: 4px;
  top: 4px;
  padding: 2px 6px;
  border-radius: 4px;
  background: rgba(15, 23, 42, 0.86);
  color: #f8fafc;
  font-size: 11px;
  line-height: 1.2;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.ai-cap-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  border-top: 1px solid var(--line-soft, #f1f5f9);
}
.ai-cap-foot-left,
.ai-cap-foot-right {
  display: flex;
  align-items: center;
  gap: 8px;
}
</style>

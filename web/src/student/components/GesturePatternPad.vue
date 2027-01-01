<template>
  <div
    class="gesture-pad-wrap"
    :class="{ 'is-disabled': disabled, 'is-readonly': readonly }"
    data-testid="gesture-pattern-pad"
  >
    <svg
      ref="svgRef"
      class="gesture-svg"
      :viewBox="`0 0 ${VIEW} ${VIEW}`"
      :style="{ width: `${size}px`, height: `${size}px` }"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="onPointerUp"
      @pointercancel="onPointerUp"
    >
      <!-- Connected segments -->
      <polyline
        v-if="nodes.length >= 2"
        class="gesture-line"
        :points="polylinePoints"
        fill="none"
        stroke-linecap="round"
        stroke-linejoin="round"
      />
      <!-- Live trailing drag line -->
      <line
        v-if="dragging && nodes.length >= 1 && dragPoint"
        class="gesture-line-live"
        :x1="coordOf(nodes[nodes.length - 1]).x"
        :y1="coordOf(nodes[nodes.length - 1]).y"
        :x2="dragPoint.x"
        :y2="dragPoint.y"
        stroke-linecap="round"
      />
      <!-- 9 nodes -->
      <g
        v-for="n in 9"
        :key="n"
        class="gesture-node"
        :class="{ active: nodeIndex(n) >= 0, first: nodes[0] === n }"
        :data-node="n"
      >
        <circle
          class="node-halo"
          :cx="coordOf(n).x"
          :cy="coordOf(n).y"
          r="24"
        />
        <circle
          class="node-ring"
          :cx="coordOf(n).x"
          :cy="coordOf(n).y"
          r="19"
        />
        <circle
          class="node-core"
          :cx="coordOf(n).x"
          :cy="coordOf(n).y"
          :r="nodeIndex(n) >= 0 ? 7 : 5"
        />
        <text
          v-if="showSequence && nodeIndex(n) >= 0"
          class="node-order"
          :x="coordOf(n).x + 17"
          :y="coordOf(n).y - 14"
          text-anchor="middle"
        >
          {{ nodeIndex(n) + 1 }}
        </text>
      </g>
    </svg>

    <div v-if="!readonly" class="gesture-bar">
      <span class="gesture-hint" :class="{ ok: nodes.length >= minNodes }">
        <template v-if="nodes.length === 0">按住拖动连接至少 {{ minNodes }} 个点</template>
        <template v-else-if="nodes.length < minNodes">已连 {{ nodes.length }} 个点（至少 {{ minNodes }} 个）</template>
        <template v-else>已连 {{ nodes.length }} 个点</template>
      </span>
      <button
        v-if="nodes.length > 0 && !disabled"
        type="button"
        class="gesture-clear-btn"
        data-testid="gesture-clear-btn"
        @click="clear"
      >
        重画
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'

const props = withDefaults(defineProps<{
  modelValue: string
  readonly?: boolean
  disabled?: boolean
  size?: number
  minNodes?: number
  showSequence?: boolean
}>(), {
  readonly: false,
  disabled: false,
  size: 216,
  minNodes: 4,
  showSequence: true,
})

const emit = defineEmits<{
  'update:modelValue': [value: string]
  complete: [value: string]
}>()

const VIEW = 240
const STEP = 76
const OFFSET = 44
const HIT_RADIUS = 26

const MIDPOINTS: Record<string, number> = {
  '1-3': 2, '3-1': 2,
  '4-6': 5, '6-4': 5,
  '7-9': 8, '9-7': 8,
  '1-7': 4, '7-1': 4,
  '2-8': 5, '8-2': 5,
  '3-9': 6, '9-3': 6,
  '1-9': 5, '9-1': 5,
  '3-7': 5, '7-3': 5,
}

function parseNodes(val: string): number[] {
  if (!val) return []
  const parts = val.includes('-') ? val.split('-') : val.split('')
  const out: number[] = []
  for (const p of parts) {
    const n = Number(p)
    if (Number.isInteger(n) && n >= 1 && n <= 9 && !out.includes(n)) {
      out.push(n)
    }
  }
  return out
}

const nodes = ref<number[]>(parseNodes(props.modelValue))
const dragging = ref(false)
const dragPoint = ref<{ x: number; y: number } | null>(null)
const svgRef = ref<SVGSVGElement | null>(null)
let activePointerId: number | null = null

watch(() => props.modelValue, (val) => {
  if (!dragging.value) {
    nodes.value = parseNodes(val)
  }
})

function coordOf(n: number): { x: number; y: number } {
  const idx = n - 1
  const r = Math.floor(idx / 3)
  const c = idx % 3
  return { x: OFFSET + c * STEP, y: OFFSET + r * STEP }
}

function nodeIndex(n: number): number {
  return nodes.value.indexOf(n)
}

const polylinePoints = computed(() =>
  nodes.value.map((n) => {
    const p = coordOf(n)
    return `${p.x},${p.y}`
  }).join(' ')
)

function toSvgPoint(e: PointerEvent): { x: number; y: number } | null {
  const el = svgRef.value
  if (!el) return null
  const rect = el.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return null
  return {
    x: ((e.clientX - rect.left) / rect.width) * VIEW,
    y: ((e.clientY - rect.top) / rect.height) * VIEW,
  }
}

function hitNode(pt: { x: number; y: number }): number | null {
  for (let n = 1; n <= 9; n++) {
    const c = coordOf(n)
    const dx = pt.x - c.x
    const dy = pt.y - c.y
    if (dx * dx + dy * dy <= HIT_RADIUS * HIT_RADIUS) {
      return n
    }
  }
  return null
}

function appendNode(n: number | null) {
  if (n === null || nodes.value.includes(n)) return
  if (nodes.value.length > 0) {
    const prev = nodes.value[nodes.value.length - 1]
    const mid = MIDPOINTS[`${prev}-${n}`]
    if (mid && !nodes.value.includes(mid)) {
      nodes.value.push(mid)
    }
  }
  nodes.value.push(n)
  emit('update:modelValue', nodes.value.join('-'))
}

function onPointerDown(e: PointerEvent) {
  if (props.readonly || props.disabled) return
  const pt = toSvgPoint(e)
  if (!pt) return
  e.preventDefault()
  activePointerId = e.pointerId
  try {
    svgRef.value?.setPointerCapture(e.pointerId)
  } catch {
    // ignore capture error in jsdom / unsupported browsers
  }
  nodes.value = []
  emit('update:modelValue', '')
  dragging.value = true
  dragPoint.value = pt
  appendNode(hitNode(pt))
}

function onPointerMove(e: PointerEvent) {
  if (!dragging.value || props.readonly || props.disabled) return
  if (activePointerId !== null && e.pointerId !== activePointerId) return
  const pt = toSvgPoint(e)
  if (!pt) return
  dragPoint.value = pt
  appendNode(hitNode(pt))
}

function onPointerUp(e: PointerEvent) {
  if (!dragging.value) return
  if (activePointerId !== null && e.pointerId !== activePointerId) return
  dragging.value = false
  dragPoint.value = null
  activePointerId = null
  const pattern = nodes.value.join('-')
  emit('update:modelValue', pattern)
  if (nodes.value.length >= props.minNodes) {
    emit('complete', pattern)
  }
}

function clear() {
  if (props.readonly || props.disabled) return
  nodes.value = []
  dragging.value = false
  dragPoint.value = null
  emit('update:modelValue', '')
}

defineExpose({ clear })
</script>

<style scoped>
.gesture-pad-wrap {
  display: inline-flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  user-select: none;
  -webkit-user-select: none;
}

.gesture-pad-wrap.is-disabled {
  opacity: 0.6;
  pointer-events: none;
}

.gesture-svg {
  display: block;
  max-width: 100%;
  height: auto;
  border-radius: 14px;
  background: var(--bg-input, var(--bg-surface, var(--el-fill-color-light)));
  border: 1px solid var(--border-strong, var(--border-color, var(--el-border-color)));
  touch-action: none;
  cursor: crosshair;
}

.gesture-pad-wrap.is-readonly .gesture-svg {
  cursor: default;
}

.gesture-line {
  stroke: var(--accent, var(--el-color-primary));
  stroke-width: 5;
  opacity: 0.9;
}

.gesture-line-live {
  stroke: var(--accent, var(--el-color-primary));
  stroke-width: 3;
  stroke-dasharray: 6 5;
  opacity: 0.65;
}

.node-halo {
  fill: transparent;
  transition: fill 0.14s ease;
}

.gesture-node.active .node-halo {
  fill: var(--accent-soft, color-mix(in srgb, var(--el-color-primary) 16%, transparent));
}

.node-ring {
  fill: var(--bg-card, var(--el-bg-color));
  stroke: var(--border-strong, var(--border-color, var(--el-border-color)));
  stroke-width: 2;
  transition: stroke 0.14s ease, fill 0.14s ease;
}

.gesture-node.active .node-ring {
  stroke: var(--accent, var(--el-color-primary));
  stroke-width: 2.5;
}

.gesture-node.first .node-ring {
  stroke-width: 3;
}

.node-core {
  fill: var(--fg-dim, var(--text-muted, var(--el-text-color-secondary)));
  transition: fill 0.14s ease;
}

.gesture-node.active .node-core {
  fill: var(--accent, var(--el-color-primary));
}

.node-order {
  font-size: 11px;
  font-weight: 700;
  fill: var(--accent, var(--el-color-primary));
  pointer-events: none;
  font-variant-numeric: tabular-nums;
}

.gesture-bar {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  min-height: 26px;
}

.gesture-hint {
  font-size: 12px;
  color: var(--fg-dim, var(--text-muted, var(--el-text-color-secondary)));
}

.gesture-hint.ok {
  color: var(--ok-ink, var(--success, var(--el-color-success)));
  font-weight: 600;
}

.gesture-clear-btn {
  padding: 3px 10px;
  border-radius: 6px;
  border: 1px solid var(--border, var(--border-color, var(--el-border-color)));
  background: var(--bg-card, var(--el-fill-color-blank));
  color: var(--fg, var(--text-primary, var(--el-text-color-primary)));
  font-size: 12px;
  cursor: pointer;
}

.gesture-clear-btn:hover {
  border-color: var(--accent, var(--el-color-primary));
  color: var(--accent, var(--el-color-primary));
}
</style>

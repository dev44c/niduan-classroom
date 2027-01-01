<template>
  <Teleport to="body">
    <div
      v-if="modelValue"
      ref="rootRef"
      class="context-menu"
      :style="positionStyle"
      role="menu"
      aria-orientation="vertical"
    >
      <div v-if="header" class="ctx-header">{{ header }}</div>
      <template v-for="(item, idx) in items" :key="idx">
        <div v-if="isSeparator(item)" class="ctx-separator" />
        <div
          v-else-if="isSubmenu(item)"
          class="ctx-item has-submenu"
          :class="{ disabled: item.disabled, active: openedSubmenuIdx === idx }"
          @mouseenter="onSubmenuTriggerEnter($event, idx, item)"
          @mouseleave="onSubmenuTriggerLeave"
          @click.stop
        >
          <el-icon v-if="item.icon"><component :is="item.icon" /></el-icon>
          <span class="ctx-label">{{ item.label }}</span>
          <span class="ctx-arrow">▸</span>
        </div>
        <div
          v-else
          class="ctx-item"
          :class="{ disabled: item.disabled, danger: item.danger }"
          role="menuitem"
          @click="onItemClick(item)"
        >
          <el-icon v-if="item.icon"><component :is="item.icon" /></el-icon>
          <span class="ctx-label">{{ item.label }}</span>
        </div>
      </template>
    </div>

    <!-- 二级菜单 -->
    <div
      v-if="modelValue && openedSubmenuIdx !== null && submenuItems.length > 0"
      ref="submenuRef"
      class="context-menu ctx-submenu"
      :style="submenuStyle"
      @mouseenter="onSubmenuEnter"
      @mouseleave="onSubmenuLeave"
    >
      <template v-for="(item, idx) in submenuItems" :key="'sub-' + idx">
        <div v-if="isSeparator(item)" class="ctx-separator" />
        <div
          v-else-if="!isSubmenu(item)"
          class="ctx-item"
          :class="{ disabled: item.disabled, danger: item.danger }"
          role="menuitem"
          @click="onItemClick(item)"
        >
          <el-icon v-if="item.icon"><component :is="item.icon" /></el-icon>
          <span class="ctx-label">{{ item.label }}</span>
        </div>
      </template>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useContextMenuDismiss, clampMenuPosition } from '@/composables/useContextMenuDismiss'

export interface ContextMenuLeaf {
  label: string
  icon?: unknown
  action: () => void | Promise<void>
  disabled?: boolean
  danger?: boolean
}
export interface ContextMenuSeparator {
  separator: true
}
export interface ContextMenuSubmenu {
  label: string
  icon?: unknown
  children: Array<ContextMenuLeaf | ContextMenuSeparator>
  disabled?: boolean
}
export type ContextMenuItem = ContextMenuLeaf | ContextMenuSeparator | ContextMenuSubmenu

const props = defineProps<{
  modelValue: boolean
  x: number
  y: number
  items: ContextMenuItem[]
  header?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [val: boolean]
}>()

const rootRef = ref<HTMLElement | null>(null)
const submenuRef = ref<HTMLElement | null>(null)

const clamped = ref<{ x: number; y: number }>({ x: props.x, y: props.y })
const positionStyle = computed(() => ({
  left: clamped.value.x + 'px',
  top: clamped.value.y + 'px',
}))

// ── 二级菜单(hover) ──
// 注意:必须在下面的 immediate watch 之前声明,否则同步触发时会落入 TDZ
const openedSubmenuIdx = ref<number | null>(null)

// 打开 / 位置变化时,在下一帧根据真实尺寸 clamp 到视口内
watch(
  () => [props.modelValue, props.x, props.y] as const,
  async ([visible]) => {
    if (!visible) {
      openedSubmenuIdx.value = null
      return
    }
    clamped.value = { x: props.x, y: props.y }
    await nextTick()
    const el = rootRef.value
    if (!el) return
    clamped.value = clampMenuPosition(el, props.x, props.y)
  },
  { immediate: true },
)

function close() {
  emit('update:modelValue', false)
}
useContextMenuDismiss(
  computed(() => props.modelValue),
  close,
)

function isSeparator(item: ContextMenuItem): item is ContextMenuSeparator {
  return (item as ContextMenuSeparator).separator === true
}
function isSubmenu(item: ContextMenuItem): item is ContextMenuSubmenu {
  return Array.isArray((item as ContextMenuSubmenu).children)
}

function onItemClick(item: ContextMenuLeaf) {
  if (item.disabled) return
  close()
  // 让 close 同步刷,然后执行回调,避免回调里弹 dialog 时菜单还在
  Promise.resolve().then(() => item.action())
}

const submenuItems = computed<Array<ContextMenuLeaf | ContextMenuSeparator>>(() => {
  if (openedSubmenuIdx.value === null) return []
  const it = props.items[openedSubmenuIdx.value]
  if (!it || !isSubmenu(it)) return []
  return it.children
})

const submenuStyle = ref<Record<string, string>>({})
let submenuCloseTimer: number | null = null
const SUBMENU_PRE_W = 220

function cancelSubmenuClose() {
  if (submenuCloseTimer !== null) {
    window.clearTimeout(submenuCloseTimer)
    submenuCloseTimer = null
  }
}

async function onSubmenuTriggerEnter(e: MouseEvent, idx: number, item: ContextMenuSubmenu) {
  if (item.disabled) return
  cancelSubmenuClose()
  openedSubmenuIdx.value = idx
  // 第一次显示时按触发条目位置预估,然后下一帧根据真实尺寸 clamp
  const trigger = e.currentTarget as HTMLElement
  const rect = trigger.getBoundingClientRect()
  const vw = window.innerWidth
  const fitsRight = rect.right + SUBMENU_PRE_W + 8 < vw
  submenuStyle.value = {
    left: (fitsRight ? rect.right - 2 : rect.left - SUBMENU_PRE_W + 2) + 'px',
    top: rect.top + 'px',
  }
  await nextTick()
  const subEl = submenuRef.value
  if (!subEl) return
  const subRect = subEl.getBoundingClientRect()
  const realFitsRight = rect.right + subRect.width + 8 < vw
  const desiredX = realFitsRight ? rect.right - 2 : rect.left - subRect.width + 2
  const desiredY = rect.top
  const clampedSub = clampMenuPosition(subEl, desiredX, desiredY)
  submenuStyle.value = {
    left: clampedSub.x + 'px',
    top: clampedSub.y + 'px',
  }
}

function onSubmenuTriggerLeave() {
  // 离开触发条目后 180ms 内若没进二级菜单则关闭
  cancelSubmenuClose()
  submenuCloseTimer = window.setTimeout(() => {
    openedSubmenuIdx.value = null
    submenuCloseTimer = null
  }, 180)
}

function onSubmenuEnter() {
  cancelSubmenuClose()
}
function onSubmenuLeave() {
  cancelSubmenuClose()
  submenuCloseTimer = window.setTimeout(() => {
    openedSubmenuIdx.value = null
    submenuCloseTimer = null
  }, 180)
}
</script>

<style lang="scss">
// 不加 scoped — 菜单 Teleport 到 body,作用域 CSS 不会生效。
// .context-menu 的视口约束 / 滚动 / 定位 在 styles/index.scss 全局生效。
// 这里只放结构性子元素 (item / separator / header / submenu) 样式,
// 同样用全局选择器以便 Teleport 后仍能命中。
.context-menu {
  background: var(--bg-panel);
  border: 1px solid var(--border-color);
  border-radius: 6px;
  padding: 4px 0;
  min-width: 140px;
  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.3);
  user-select: none;

  .ctx-header {
    padding: 6px 16px;
    font-size: 12px;
    color: var(--accent);
    font-weight: 500;
    border-bottom: 1px solid var(--border-color);
    margin-bottom: 2px;
  }

  .ctx-item {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 8px 16px;
    font-size: 13px;
    color: var(--text-primary);
    cursor: pointer;
    transition: background 0.15s;

    .ctx-label { flex: 1; }

    &:hover, &.active {
      background: var(--bg-hover);
    }

    &.disabled {
      color: var(--text-muted);
      cursor: not-allowed;
      &:hover {
        background: transparent;
      }
    }

    &.danger {
      color: var(--danger);
      &:hover {
        background: rgba(255, 93, 93, 0.12);
      }
    }

    &.has-submenu {
      .ctx-arrow {
        margin-left: 4px;
        color: var(--text-muted);
        font-size: 12px;
      }
    }
  }

  .ctx-separator {
    height: 1px;
    background: var(--border-color);
    margin: 4px 0;
  }
}

.ctx-submenu {
  // 视口约束已由 .context-menu 全局规则提供
  min-width: 180px;
}
</style>

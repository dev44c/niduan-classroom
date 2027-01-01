<template>
  <div class="tab-bar">
    <el-icon v-if="!atStart" class="scroll-arrow left" @click="scrollBy(-200)"><ArrowLeft /></el-icon>
    <div
      ref="scrollRef"
      class="tab-bar-scroll"
      :class="{ 'fade-left': !atStart, 'fade-right': !atEnd }"
      @scroll="updateArrows"
    >
      <div
        v-for="tab in tabStore.tabs"
        :key="tab.path"
        :data-tab-path="tab.path"
        class="tab-item"
        :class="{ active: tab.path === tabStore.activeTab }"
        @click="switchTo(tab)"
        @contextmenu.prevent="openCtxMenu($event, tab)"
      >
        <span class="tab-title">{{ tab.title }}</span>
        <el-icon
          v-if="tab.closable"
          class="close-btn"
          @click.stop="closeTab(tab.path)"
        >
          <Close />
        </el-icon>
      </div>
    </div>
    <el-icon v-if="!atEnd" class="scroll-arrow right" @click="scrollBy(200)"><ArrowRight /></el-icon>

    <!-- 全局进度面板开关（始终显示） -->
    <div
      class="progress-toggle"
      :class="{ active: ftStore.progressDrawerVisible }"
      @click="ftStore.progressDrawerVisible = !ftStore.progressDrawerVisible"
      title="任务进度"
    >
      <template v-if="hasActiveProgress">
        <el-icon v-if="isProgressRunning" class="is-loading" :size="14"><Loading /></el-icon>
        <el-icon v-else :size="14" color="var(--success, #16a34a)"><CircleCheck /></el-icon>
        <span class="progress-label">{{ progressLabel }}</span>
      </template>
      <template v-else>
        <el-icon :size="14"><List /></el-icon>
      </template>
    </div>

    <!-- 右键菜单 -->
    <ContextMenu v-model="ctx.visible" :x="ctx.x" :y="ctx.y" :items="tabMenuItems" />
  </div>
</template>

<script setup lang="ts">
import { reactive, nextTick, onMounted, onBeforeUnmount, ref, watch, computed } from 'vue'
import { useRouter } from 'vue-router'
import { Close, ArrowLeft, ArrowRight, Loading, CircleCheck, List } from '@element-plus/icons-vue'
import { useTabStore, type Tab } from '@/stores/tabs'
import { useFileTransferStore } from '@/stores/fileTransfer'
import ContextMenu, { type ContextMenuItem } from '@/components/common/ContextMenu.vue'

const tabStore = useTabStore()
const ftStore = useFileTransferStore()
const router = useRouter()

// 进度面板相关 - 覆盖所有同时进行中的下发任务与远程拉取任务
const hasActiveProgress = computed(
  () => ftStore.dispatchTaskList.length > 0 || ftStore.remotePullTaskList.length > 0,
)

const isProgressRunning = computed(() => {
  const s = ftStore.aggregatedDispatchSummary
  const hasPullRunning = ftStore.remotePullTaskList.some(
    pt => pt.status !== 'done' && pt.status !== 'error',
  )
  return s.downloadingCount > 0 || s.queuedCount > 0 || s.pausedCount > 0 || hasPullRunning
})

const progressLabel = computed(() => {
  const s = ftStore.aggregatedDispatchSummary
  const pullTotal = ftStore.remotePullTaskList.length
  const pullDone = ftStore.remotePullTaskList.filter(pt => pt.status === 'done').length
  if (s.total > 0 && pullTotal > 0) return `${s.okCount + pullDone}/${s.total + pullTotal}`
  if (pullTotal > 0) return `${pullDone}/${pullTotal}`
  return `${s.okCount}/${s.total}`
})
const scrollRef = ref<HTMLElement>()
const atStart = ref(true)
const atEnd = ref(true)

function updateArrows() {
  const el = scrollRef.value
  if (!el) return
  const overflow = el.scrollWidth - el.clientWidth
  if (overflow <= 0) {
    atStart.value = true
    atEnd.value = true
    return
  }
  atStart.value = el.scrollLeft <= 1
  atEnd.value = el.scrollLeft >= overflow - 1
}

function scrollBy(delta: number) {
  scrollRef.value?.scrollBy({ left: delta, behavior: 'smooth' })
}

function scrollActiveTabIntoView() {
  const container = scrollRef.value
  const path = tabStore.activeTab
  if (!container || !path) return
  const escaped = (window.CSS && CSS.escape) ? CSS.escape(path) : path.replace(/"/g, '\\"')
  const el = container.querySelector<HTMLElement>(`[data-tab-path="${escaped}"]`)
  if (!el) return
  // 用 viewport 相对的 getBoundingClientRect + scrollBy(delta) 计算，而非 el.offsetLeft。
  // offsetLeft 相对 offsetParent，而滚动容器是非定位元素 → offsetParent 并非它本身（会把侧边栏
  // 宽度等常量算进去），坐标错位导致激活标签在视口外却判定为可见、不滚动 —— 这正是「从别处切回
  // 标签时不自动定位」的根因。rect 方案与 offsetParent 无关，稳。留 24px 余量越过两侧渐隐遮罩。
  const MARGIN = 24
  const cRect = container.getBoundingClientRect()
  const eRect = el.getBoundingClientRect()
  if (eRect.left < cRect.left + MARGIN) {
    container.scrollBy({ left: eRect.left - cRect.left - MARGIN, behavior: 'smooth' })
  } else if (eRect.right > cRect.right - MARGIN) {
    container.scrollBy({ left: eRect.right - cRect.right + MARGIN, behavior: 'smooth' })
  }
}

function onWheel(e: WheelEvent) {
  const el = scrollRef.value
  if (!el) return
  if (el.scrollWidth <= el.clientWidth) return
  if (e.deltaY !== 0 && Math.abs(e.deltaY) >= Math.abs(e.deltaX)) {
    e.preventDefault()
    el.scrollLeft += e.deltaY
  }
}

// 标签变化时检查是否需要箭头，并滚动到激活标签
watch(() => tabStore.tabs.length, async () => {
  await nextTick()
  updateArrows()
  scrollActiveTabIntoView()
})

watch(() => tabStore.activeTab, async () => {
  await nextTick()
  scrollActiveTabIntoView()
})

function switchTo(tab: Tab) {
  // 切回该 section 最后访问的子页（如「网络管控」回到上次的「规则」而非默认「总控」）
  const target = tab.fullPath || tab.path
  if (target !== router.currentRoute.value.fullPath) {
    router.push(target)
  }
}

function closeTab(path: string) {
  const next = tabStore.removeTab(path)
  if (next !== router.currentRoute.value.fullPath) {
    router.push(next)
  }
}

// ---- 右键菜单 ----
const ctx = reactive({ visible: false, x: 0, y: 0, path: '' })

function openCtxMenu(e: MouseEvent, tab: Tab) {
  ctx.x = e.clientX
  ctx.y = e.clientY
  ctx.path = tab.path
  ctx.visible = true
}

async function ctxRefresh() {
  const path = ctx.path
  const tab = tabStore.tabs.find(t => t.path === path)
  if (!tab) return
  // 先切到该标签（若非当前），确保它是被挂载的那个实例
  if (tabStore.activeTab !== path) {
    await router.push(path)
  }
  const fullPath = router.currentRoute.value.fullPath
  // 移出缓存 → keep-alive 在下一步导航离开时销毁旧实例（而非缓存）
  tabStore.markRefreshing(path)
  await nextTick()
  // 经中转空白页 replace 回原路由 → 强制重新挂载
  await router.replace('/redirect' + fullPath)
  // Redirect.vue 已 replace 回 fullPath；恢复缓存，使其之后正常被缓存
  tabStore.unmarkRefreshing(path)
}

function ctxAction(action: string) {
  let next = tabStore.activeFullPath()
  switch (action) {
    case 'closeCurrent':
      if (tabStore.tabs.find(t => t.path === ctx.path)?.closable) {
        next = tabStore.removeTab(ctx.path)
      }
      break
    case 'closeOthers':
      next = tabStore.closeOthers(ctx.path)
      break
    case 'closeRight':
      next = tabStore.closeRight(ctx.path)
      break
    case 'closeAll':
      next = tabStore.closeAll()
      break
  }
  if (next !== router.currentRoute.value.fullPath) {
    router.push(next)
  }
}

const tabMenuItems = computed<ContextMenuItem[]>(() => [
  { label: '刷新', action: ctxRefresh },
  { separator: true },
  { label: '关闭当前', action: () => ctxAction('closeCurrent') },
  { label: '关闭其他', action: () => ctxAction('closeOthers') },
  { label: '关闭右侧', action: () => ctxAction('closeRight') },
  { label: '关闭所有', action: () => ctxAction('closeAll') },
])

let ro: ResizeObserver | null = null

onMounted(() => {
  if (scrollRef.value) {
    ro = new ResizeObserver(updateArrows)
    ro.observe(scrollRef.value)
    scrollRef.value.addEventListener('wheel', onWheel, { passive: false })
  }
  updateArrows()
  scrollActiveTabIntoView()
})

onBeforeUnmount(() => {
  ro?.disconnect()
  scrollRef.value?.removeEventListener('wheel', onWheel)
})
</script>

<style scoped lang="scss">
.tab-bar {
  display: flex;
  align-items: center;
  height: 36px;
  min-height: 36px;
  background: var(--bg-panel);
  border-bottom: 1px solid var(--border-color);
  padding: 0 4px;
  user-select: none;
}

.tab-bar-scroll {
  display: flex;
  overflow-x: auto;
  gap: 2px;
  flex: 1;
  align-items: stretch;
  height: 100%;
  scrollbar-width: none;
  -ms-overflow-style: none;

  &::-webkit-scrollbar { display: none; }

  &.fade-left.fade-right {
    -webkit-mask-image: linear-gradient(to right, transparent 0, #000 20px, #000 calc(100% - 20px), transparent 100%);
    mask-image: linear-gradient(to right, transparent 0, #000 20px, #000 calc(100% - 20px), transparent 100%);
  }
  &.fade-left:not(.fade-right) {
    -webkit-mask-image: linear-gradient(to right, transparent 0, #000 20px);
    mask-image: linear-gradient(to right, transparent 0, #000 20px);
  }
  &:not(.fade-left).fade-right {
    -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 20px), transparent 100%);
    mask-image: linear-gradient(to right, #000 calc(100% - 20px), transparent 100%);
  }
}

.scroll-arrow {
  flex-shrink: 0;
  width: 20px;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  color: var(--text-muted);
  font-size: 12px;
  opacity: 0.55;
  transition: opacity 0.15s, color 0.15s, background 0.15s;

  &:hover {
    opacity: 1;
    color: var(--text-primary);
    background: var(--bg-hover);
  }
}

.tab-item {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 0 14px;
  font-size: 13px;
  color: var(--text-muted);
  cursor: pointer;
  white-space: nowrap;
  flex-shrink: 0;
  border-bottom: 2px solid transparent;
  transition: color 0.2s, background 0.2s, border-color 0.2s;

  &:hover {
    background: var(--bg-hover);
    color: var(--text-primary);
  }

  &.active {
    color: var(--accent);
    border-bottom-color: var(--accent);
  }

  .close-btn {
    font-size: 12px;
    width: 16px;
    height: 16px;
    border-radius: 50%;
    display: flex;
    align-items: center;
    justify-content: center;
    transition: background 0.15s, color 0.15s;

    &:hover {
      background: var(--danger, #ef4444);
      color: #fff;
    }
  }
}

.progress-toggle {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 0 10px;
  height: 100%;
  font-size: 12px;
  color: var(--text-muted);
  cursor: pointer;
  border-left: 1px solid var(--border-color);
  transition: color 0.2s, background 0.2s;
  user-select: none;

  &:hover {
    background: var(--bg-hover);
    color: var(--text-primary);
  }

  &.active {
    color: var(--accent);
  }
}

.progress-label {
  white-space: nowrap;
}
</style>


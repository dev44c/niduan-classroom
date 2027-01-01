<template>
  <div class="layout" :class="{ 'is-mobile': isMobile }">
    <Sidebar
      v-if="!isMobile"
      @navigate="() => {}"
      @collapse-change="onCollapseChange"
    />

    <el-drawer
      v-else
      v-model="drawerOpen"
      direction="ltr"
      size="min(272px, 84vw)"
      class="mobile-sidebar-drawer"
      :with-header="false"
      :append-to-body="true"
    >
      <Sidebar in-drawer @navigate="drawerOpen = false" @collapse-change="() => {}" />
    </el-drawer>

    <div class="main-content">
      <Header :is-mobile="isMobile" @toggle-sidebar="drawerOpen = true" />
      <!-- 快捷工具栏：移动端单独成行；桌面端默认并入 Header，关闭"并入"时独立成行 -->
      <QuickActionToolbar v-if="isMobile" :is-mobile="true" />
      <QuickActionToolbar v-else-if="!uiPrefs.mergeQuickToolbar" />
      <TabBar v-if="!isMobile && uiPrefs.showTabBar" />
      <div class="page-content" :class="{ mobile: isMobile, 'full-bleed': Boolean(currentRoute.meta?.fullBleed) }">
        <PageLoadingOverlay />
        <router-view v-slot="{ Component, route }">
          <keep-alive :include="tabStore.cachedViews">
            <component :is="wrapWithTabName(Component, tabKeyOf(route))" :key="tabKeyOf(route)" />
          </keep-alive>
        </router-view>
      </div>
      <BottomNav v-if="isMobile" @open-menu="drawerOpen = true" />
    </div>

    <DispatchProgressDrawer />
    <NotificationToastStack />
    <CommandPalette />
    <BackToTop />
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount, h, defineComponent, type Component as VueComponent } from 'vue'
import { useRoute, type RouteLocationNormalizedLoaded } from 'vue-router'
import Sidebar from './Sidebar.vue'
import Header from './Header.vue'
import QuickActionToolbar from './QuickActionToolbar.vue'
import TabBar from './TabBar.vue'
import BottomNav from './BottomNav.vue'
import CommandPalette from './CommandPalette.vue'
import DispatchProgressDrawer from '@/components/files/DispatchProgressDrawer.vue'
import BackToTop from '@/components/common/BackToTop.vue'
import PageLoadingOverlay from '@/components/common/PageLoadingOverlay.vue'
import NotificationToastStack from './NotificationToastStack.vue'
import { useIsMobile } from '@/utils/responsive'
import { useTabStore } from '@/stores/tabs'
import { useUiPrefsStore } from '@/stores/uiPrefs'
import { useAdminWebSocketStore } from '@/stores/adminWebSocket'
import { useNotificationsStore } from '@/stores/notifications'
import { useFileTransferStore } from '@/stores/fileTransfer'
import { useAuthStore } from '@/stores/auth'

const currentRoute = useRoute()
const isMobile = useIsMobile(900)
const tabStore = useTabStore()
const uiPrefs = useUiPrefsStore()
const drawerOpen = ref(false)

// —— 标签页缓存：用「标签 path」作为 keep-alive 的缓存键 ——
// 顶级标签 = MainLayout 的第一级子路由（matched[1]），其 path 始终存在且唯一。
// 子路由（/files/dispatch、/files/collect）归并到同一标签 → 共用同一缓存实例，
// 切子页不重挂外层；切顶级标签才换实例。
function tabKeyOf(route: RouteLocationNormalizedLoaded): string {
  return route.matched[1]?.path || route.path
}

// keep-alive 的 include 是按「组件 name」匹配的，但视图多为匿名 <script setup>，
// name 由文件名推断（大量 Index.vue 互相冲突），靠它匹配会漏缓存。
// 这里把每个标签的组件包一层、强制 name = 标签 path，使 include（也用 path）稳定命中。
// 包装组件按 name 记忆化，保证 keep-alive 识别为同一类型 → 正确缓存/复用。
const wrapperCache = new Map<string, VueComponent>()
function wrapWithTabName(comp: VueComponent, name: string): VueComponent {
  if (!name) return comp
  let wrapper = wrapperCache.get(name)
  if (!wrapper) {
    wrapper = defineComponent({
      name,
      render: () => h(comp),
    })
    wrapperCache.set(name, wrapper)
  }
  return wrapper
}

function onKeydown(e: KeyboardEvent) {
  // 全局命令面板：Ctrl/⌘ + K
  if ((e.ctrlKey || e.metaKey) && (e.key === 'k' || e.key === 'K')) {
    e.preventDefault()
    uiPrefs.openCommandPalette()
  }
}

const adminWs = useAdminWebSocketStore()
const notify = useNotificationsStore()
const fileTransferStore = useFileTransferStore()
const authStore = useAuthStore()

// 全局级订阅：整个 MainLayout 生命周期内保持
notify.init()

let lastVisibilityRefresh = 0
function onVisibilityChange() {
  if (document.hidden) return
  const now = Date.now()
  if (now - lastVisibilityRefresh < 30_000) return
  lastVisibilityRefresh = now
  void notify.hydrateHistory?.()
  authStore.refreshProfile().catch(() => { /* 忽略：token 过期等由既有流程处理 */ })
}

onMounted(async () => {
  // 按当前用户名恢复上次的标签页(persistTabs 开启时)。放在最前,先重建再叠加当前路由标签。
  tabStore.hydrate(authStore.username)
  window.addEventListener('keydown', onKeydown)
  document.addEventListener('visibilitychange', onVisibilityChange)
  adminWs.connect()
  // 刷新后从服务端拉取仍在进行中的文件下发任务，重建右侧"任务进度"抽屉
  fileTransferStore.hydrateActiveDispatches()
  // 拉取近 7 天通知历史（服务端持久化 + 本机客户端提醒合并）
  void notify.hydrateHistory?.(true)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  document.removeEventListener('visibilitychange', onVisibilityChange)
  adminWs.disconnect()
  notify.teardown()
})

function onCollapseChange(_collapsed: boolean) {
  // Layout adjusts automatically via CSS flex
}
</script>

<style scoped lang="scss">
.layout {
  display: flex;
  height: 100vh;
  height: 100dvh;
  width: 100%;
  overflow: hidden;
}

.main-content {
  flex: 1;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  min-width: 0;
}

.page-content {
  flex: 1;
  padding: 20px;
  overflow: auto;
  background: var(--bg-dark);
  position: relative;

  &.mobile {
    padding: 10px 8px;
  }

  &.full-bleed {
    padding: 0;
    overflow: hidden;
  }
}

// Prevent page content from being hidden behind bottom nav
.is-mobile .page-content {
  padding-bottom: 12px;
}
</style>

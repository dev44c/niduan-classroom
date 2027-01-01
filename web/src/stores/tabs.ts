import { defineStore } from 'pinia'
import { ref, computed, watch } from 'vue'
import type { RouteLocationNormalized } from 'vue-router'
import router from '@/router'
import { useUiPrefsStore } from './uiPrefs'

export interface Tab {
  path: string
  name: string
  title: string
  closable: boolean
  // 该 section 内最后访问的完整子路由（含子页 + query）。
  // 一个顶级标签可能聚合多个子页（如「网络管控」= 总控/规则/大屏/诊断），
  // 点标签栏切回时回到这里，而不是退回父级默认子路由。
  fullPath?: string
}

// 资源密集型页面不缓存（WebSocket 推流等），按路由 name 标识
const NO_CACHE_VIEWS = new Set(['ScreenWatch', 'RemoteDesktop', 'ScreenBroadcast'])

export const useTabStore = defineStore('tabs', () => {
  const HOME_TAB: Tab = { path: '/dashboard', name: 'Dashboard', title: '仪表盘', closable: false, fullPath: '/dashboard' }

  // 当前激活标签应导航到的完整路由（恢复其最后访问的子页）
  function activeFullPath(): string {
    const t = tabs.value.find(tab => tab.path === activeTab.value)
    return t?.fullPath || t?.path || activeTab.value
  }

  const tabs = ref<Tab[]>([{ ...HOME_TAB }])
  const activeTab = ref('/dashboard')

  // 正在刷新的标签 path：临时移出缓存，使 keep-alive 在失活时销毁旧实例而非缓存。
  const refreshingPaths = ref<string[]>([])

  // keep-alive 的 include 列表。注意：用 tab.path（与 MainLayout 里强制赋予组件的 name 一致），
  // 而不是 tab.name —— 多数视图是 <script setup> 匿名组件（name 由文件名推断，Index.vue 互相冲突），
  // 用路由 name 匹配会漏缓存。用 path 作为缓存键则与组件是否声明 name 无关，稳定可靠。
  const cachedViews = computed(() =>
    tabs.value
      .filter(t => !NO_CACHE_VIEWS.has(t.name) && !refreshingPaths.value.includes(t.path))
      .map(t => t.path)
  )

  function markRefreshing(path: string) {
    if (!refreshingPaths.value.includes(path)) {
      refreshingPaths.value = [...refreshingPaths.value, path]
    }
  }

  function unmarkRefreshing(path: string) {
    refreshingPaths.value = refreshingPaths.value.filter(p => p !== path)
  }

  function addTab(tab: Tab) {
    const existing = tabs.value.find(t => t.path === tab.path)
    if (existing) {
      // 已存在 → 仅更新最后访问的子路由，使切回时定位到该子页
      existing.fullPath = tab.fullPath || tab.path
    } else {
      // 上限 20，超出淘汰最早的可关闭标签
      if (tabs.value.length >= 20) {
        const idx = tabs.value.findIndex(t => t.closable)
        if (idx !== -1) tabs.value.splice(idx, 1)
      }
      tabs.value.push({ ...tab, fullPath: tab.fullPath || tab.path })
    }
    activeTab.value = tab.path
  }

  function removeTab(path: string): string {
    const idx = tabs.value.findIndex(t => t.path === path)
    if (idx === -1 || !tabs.value[idx].closable) return activeFullPath()

    tabs.value.splice(idx, 1)
    if (activeTab.value === path) {
      const newIdx = Math.min(idx, tabs.value.length - 1)
      activeTab.value = tabs.value[newIdx].path
    }
    return activeFullPath()
  }

  function closeOthers(path: string): string {
    tabs.value = tabs.value.filter(t => !t.closable || t.path === path)
    activeTab.value = path
    return activeFullPath()
  }

  function closeRight(path: string): string {
    const idx = tabs.value.findIndex(t => t.path === path)
    tabs.value = tabs.value.filter((t, i) => i <= idx || !t.closable)
    if (!tabs.value.find(t => t.path === activeTab.value)) {
      activeTab.value = path
    }
    return activeFullPath()
  }

  function closeAll(): string {
    tabs.value = tabs.value.filter(t => !t.closable)
    activeTab.value = tabs.value[0]?.path || '/dashboard'
    return activeFullPath()
  }

  function reset() {
    // 登出会走这里:先清空持久化身份,阻止下面的 deep watch 用旧用户名把快照写成仅 HOME
    //（快照按用户保留、登出不清除是既定需求)。currentUser 在下方声明,闭包内引用运行期已就绪。
    currentUser = ''
    tabs.value = [{ ...HOME_TAB }]
    activeTab.value = '/dashboard'
  }

  // ---- 按用户名的跨刷新持久化 ----
  const STORAGE_PREFIX = 'ui.tabs.'
  let currentUser = ''

  function tabsStorageKey(username: string): string {
    return STORAGE_PREFIX + (username || '__anon__')
  }

  // 「路由 → 标签」的唯一映射,router.afterEach 与 hydrate 共用(DRY)。
  function addTabFromRoute(route: RouteLocationNormalized): void {
    if (route.meta?.public) return
    // matched[0] = MainLayout 本身,matched[1] = 一级子路由(标签标识)
    const tabRoute = route.matched[1]
    if (!tabRoute || !tabRoute.meta?.title) return
    const tabPath = tabRoute.path.startsWith('/') ? tabRoute.path : '/' + tabRoute.path
    addTab({
      path: tabPath,
      name: (tabRoute.name as string) || '',
      title: tabRoute.meta.title as string,
      closable: tabPath !== '/dashboard',
      fullPath: route.fullPath,
    })
  }

  function persistNow(): void {
    if (!useUiPrefsStore().persistTabs) return
    if (!currentUser) return
    try {
      // 只存可关闭的标签(排除恒在的 HOME/仪表盘),水合时单独补 HOME
      localStorage.setItem(tabsStorageKey(currentUser), JSON.stringify(tabs.value.filter(t => t.closable)))
    } catch { /* 配额满等 → 忽略 */ }
  }

  function clearPersisted(username: string): void {
    try { localStorage.removeItem(tabsStorageKey(username)) } catch { /* 忽略 */ }
  }

  // 读取 + 校验持久化快照:剔除已删除/改名的路由、去重、排除 HOME、上限 19(+HOME=20)。
  function loadValidatedTabs(username: string): Tab[] {
    let raw: string | null = null
    try { raw = localStorage.getItem(tabsStorageKey(username)) } catch { return [] }
    if (!raw) return []
    let parsed: unknown
    try { parsed = JSON.parse(raw) } catch { return [] }
    if (!Array.isArray(parsed)) return []
    const seen = new Set<string>()
    const out: Tab[] = []
    for (const item of parsed) {
      if (!item || typeof item !== 'object') continue
      const t = item as Partial<Tab>
      if (typeof t.path !== 'string' || typeof t.title !== 'string') continue
      if (t.path === '/dashboard') continue          // HOME 单独补,避免重复
      if (seen.has(t.path)) continue
      const target = typeof t.fullPath === 'string' ? t.fullPath : t.path
      let ok = false
      try {
        const r = router.resolve(target)
        ok = r.matched.length > 1 && !!r.matched[1]?.meta?.title
      } catch { ok = false }
      if (!ok) continue
      seen.add(t.path)
      out.push({
        path: t.path,
        name: typeof t.name === 'string' ? t.name : '',
        title: t.title,
        closable: t.path !== '/dashboard',
        fullPath: typeof t.fullPath === 'string' ? t.fullPath : t.path,
      })
      if (out.length >= 19) break
    }
    return out
  }

  // 按用户名重建标签列表(登录外壳挂载时调用)。对 router.afterEach 与本函数的先后都健壮:
  // 先从快照重建,再用当前路由补上活动标签。
  function hydrate(username: string): void {
    currentUser = username || ''
    const restored = loadValidatedTabs(currentUser)
    tabs.value = [{ ...HOME_TAB }, ...restored]
    activeTab.value = '/dashboard'
    addTabFromRoute(router.currentRoute.value)
  }

  // 标签列表任何变化 → 持久化(persistNow 内部按 persistTabs + currentUser 守卫)。
  watch(tabs, () => persistNow(), { deep: true })

  // 开关切换:开 → 立即存;关 → 清除当前用户快照。
  watch(() => useUiPrefsStore().persistTabs, (on) => {
    if (on) persistNow()
    else clearPersisted(currentUser)
  })

  return {
    tabs, activeTab, cachedViews,
    addTab, removeTab, closeOthers, closeRight, closeAll, reset,
    markRefreshing, unmarkRefreshing, activeFullPath,
    addTabFromRoute, hydrate,
  }
})

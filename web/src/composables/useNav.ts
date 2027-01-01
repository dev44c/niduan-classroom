import { computed, type Component } from 'vue'
import {
  ChatDotRound, ChatLineSquare, Connection, CopyDocument, Cpu, DataAnalysis, Document,
  DocumentChecked, Download, Edit, EditPen, Files, Folder, FolderOpened, FullScreen,
  List, Lock, Management, Memo, Mouse, Operation, Platform, Reading, Setting, SetUp,
  Stamp, Switch, Upload, UserFilled, View,
} from '@element-plus/icons-vue'
import type { RouteRecordRaw } from 'vue-router'
import router from '@/router'
import { useLicenseStore } from '@/stores/license'
import { useAuthStore } from '@/stores/auth'

/**
 * 全局导航的单一数据源。侧边栏、侧边栏搜索、Ctrl+K 命令面板共用，
 * 避免菜单项与权限门控在多处重复维护。
 */

export interface NavItem {
  path: string
  label: string
  icon: Component
  /** 可选角标数字；>0 才显示 */
  badge?: number
  /** 角标是否高危（红色） */
  badgeDanger?: boolean
}

export interface NavGroup {
  /** el-sub-menu 的稳定 index */
  key: string
  label: string
  icon: Component
  items: NavItem[]
}

export type NavSection =
  | { type: 'item'; item: NavItem }
  | { type: 'group'; group: NavGroup }

/** 命令面板 / 搜索用的扁平条目（带所属分组名） */
export interface NavFlatItem extends NavItem {
  group: string
}

/** 子页（页面内标签）的轻量 meta，用于按子路由自身门控决定搜索可见性 */
interface TabRouteMeta {
  title?: string
  feature?: string
  featureAny?: string[]
  adminOnly?: boolean
}

interface TabRoute {
  path: string
  title: string
  meta?: TabRouteMeta
}

interface ContainerRoute {
  path: string
  defaultPath?: string
  tabs: TabRoute[]
}

let _containerRoutes: ContainerRoute[] | null = null
function getContainerRoutes(): ContainerRoute[] {
  if (_containerRoutes) return _containerRoutes
  const join = (base: string, p: string) =>
    p.startsWith('/') ? p : base.replace(/\/$/, '') + '/' + p

  const out: ContainerRoute[] = []
  const root = router.options.routes.find(r => r.path === '/')
  const topChildren = (root?.children ?? []) as RouteRecordRaw[]
  for (const c of topChildren) {
    const children = (c as any).children as RouteRecordRaw[] | undefined
    if (!children?.length) continue
    const containerPath = join('/', c.path)
    let defaultPath: string | undefined
    const tabs: TabRoute[] = []
    for (const child of children) {
      const rel = child.path
      if (rel === '' && typeof child.redirect === 'string') {
        defaultPath = join(containerPath, child.redirect)
        continue
      }
      if (!rel || rel.includes('/') || rel.includes(':')) continue
      if (child.redirect) continue
      const meta = child.meta as TabRouteMeta | undefined
      if (!meta?.title) continue
      tabs.push({ path: join(containerPath, rel), title: meta.title, meta })
    }
    if (tabs.length) out.push({ path: containerPath, defaultPath, tabs })
  }
  _containerRoutes = out
  return out
}

export function useNav() {
  const lic = useLicenseStore()
  const auth = useAuthStore()

  const has = (f: string) => lic.hasFeature(f) && auth.hasFeature(f)
  const hasAny = (...f: string[]) => lic.hasAnyFeature(...f) && auth.hasAnyFeature(...f)
  const isAdmin = () => auth.isAdmin

  const it = (
    cond: boolean,
    path: string,
    label: string,
    icon: Component,
    extra?: Partial<NavItem>,
  ): NavItem | null => (cond ? { path, label, icon, ...extra } : null)

  const sections = computed<NavSection[]>(() => {
    const out: NavSection[] = []

    out.push({ type: 'item', item: { path: '/dashboard', label: '仪表盘', icon: DataAnalysis } })

    const groups: NavGroup[] = []
    const grp = (key: string, label: string, icon: Component, items: (NavItem | null)[]) => {
      const visible = items.filter((x): x is NavItem => !!x)
      if (visible.length) groups.push({ key, label, icon, items: visible })
    }

    // 课堂教学
    grp('teaching', '课堂教学', Reading, [
      it(has('whiteboard'), '/whiteboard', '教学白板', EditPen),
      it(has('classroom.lock'), '/classroom-control', '课堂控制', Operation),
      it(has('screenwatch'), '/screen-watch', '屏幕监看', View),
      it(has('screenbroadcast'), '/screen-broadcast', '屏幕广播', Platform),
      it(has('screenbroadcast'), '/broadcast-input', '广播键鼠', Mouse),
      it(has('remotedesktop'), '/remote-desktop', '远程桌面', FullScreen),
      it(has('announce'), '/announce', '公告管理', ChatLineSquare),
    ])

    // 课堂互动
    grp('interaction', '课堂互动', ChatDotRound, [
      it(has('classroom.checkin'), '/class-session', '课堂考勤', Stamp),
      it(has('classroom.checkin'), '/interactions', '互动答题', Edit),
      it(has('rollcall'), '/rollcall-byod', 'BYOD 点名', Stamp),
      it(true, '/students', '学生管理', UserFilled),
    ])

    // 文件管理
    grp('files', '文件管理', FolderOpened, [
      ...(has('filetransfer') ? [
        it(true, '/files/dispatch', '文件下发', Upload),
        it(true, '/files/collect', '作业回收', Download),
        it(true, '/files/submissions', '回收记录', List),
        it(true, '/files/browse', '文件浏览', Folder),
        it(true, '/files/pending', '提交审批', DocumentChecked),
      ] : []),
    ])

    // 管控
    grp('control', '管控', Management, [
      it(has('classroom.process'), '/app-policy', '应用管控', Files),
      it(has('netguard'), '/netguard', '网络管控', Connection),
      it(has('filemanager'), '/file-control', '文件管控', Lock),
    ])

    // 系统 · 运维
    grp('ops', '系统 · 运维', Cpu, [
      it(isAdmin(), '/sync-providers', '持久化同步', Switch),
      it(isAdmin(), '/backup', '数据备份', CopyDocument),
      it(true, '/audit', '操作审计', Document),
      it(true, '/client-logs', '客户端日志', Memo),
    ])

    // 设置
    grp('settings', '设置', Setting, [
      it(true, '/settings', '系统设置', SetUp),
      it(true, '/account/security', '账号安全', Lock),
    ])

    for (const g of groups) out.push({ type: 'group', group: g })
    return out
  })

  const childAllowed = (meta?: TabRouteMeta): boolean => {
    if (!meta) return true
    if (meta.adminOnly && !isAdmin()) return false
    if (meta.feature && !(has(meta.feature) && auth.hasFeature(meta.feature))) return false
    if (meta.featureAny?.length &&
        !(hasAny(...meta.featureAny) && auth.hasAnyFeature(...meta.featureAny))) return false
    return true
  }

  const flatItems = computed<NavFlatItem[]>(() => {
    const out: NavFlatItem[] = []
    const seen = new Set<string>()
    const containerByPath = new Map(getContainerRoutes().map(c => [c.path, c]))

    const addItem = (item: NavFlatItem) => {
      if (seen.has(item.path)) return
      seen.add(item.path)
      out.push(item)
      const container = containerByPath.get(item.path)
      if (!container) return
      for (const tab of container.tabs) {
        if (tab.path === container.defaultPath) continue
        if (seen.has(tab.path)) continue
        if (!childAllowed(tab.meta)) continue
        seen.add(tab.path)
        out.push({ path: tab.path, label: tab.title, icon: item.icon, group: item.label })
      }
    }

    for (const s of sections.value) {
      if (s.type === 'item') addItem({ ...s.item, group: '常用' })
      else for (const i of s.group.items) addItem({ ...i, group: s.group.label })
    }
    return out
  })

  function matchNavPath(path: string): string {
    const clean = (path || '').split('?')[0]
    let best = ''
    for (const s of sections.value) {
      const items = s.type === 'item' ? [s.item] : s.group.items
      for (const item of items) {
        if (clean === item.path || clean.startsWith(item.path + '/')) {
          if (item.path.length > best.length) best = item.path
        }
      }
    }
    return best || clean
  }

  function groupKeyForPath(path: string): string | undefined {
    const matched = matchNavPath(path)
    for (const s of sections.value) {
      if (s.type !== 'group') continue
      if (s.group.items.some(i => i.path === matched || path === i.path || path.startsWith(i.path + '/'))) {
        return s.group.key
      }
    }
    return undefined
  }

  return { sections, flatItems, groupKeyForPath, matchNavPath }
}

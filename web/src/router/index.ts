import { createRouter, createWebHistory, isNavigationFailure, NavigationFailureType } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useNotificationsStore } from '@/stores/notifications'
import { useAuthStore } from '@/stores/auth'
import { useLicenseStore } from '@/stores/license'
import { useNavProgressStore } from '@/stores/navProgress'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/whiteboard/join',
      name: 'WhiteboardJoin',
      component: () => import('@/views/WhiteboardJoin.vue'),
      meta: { public: true }
    },
    {
      path: '/whiteboard/share',
      name: 'WhiteboardShare',
      component: () => import('@/views/WhiteboardShare.vue'),
      meta: { public: true }
    },
    {
      path: '/login',
      name: 'Login',
      component: () => import('@/views/Login.vue'),
      meta: { public: true }
    },
    {
      path: '/rollcall/join',
      name: 'RollcallJoin',
      component: () => import('@/views/rollcall/Join.vue'),
      meta: { public: true }
    },
    {
      path: '/m/login',
      name: 'MobileLogin',
      component: () => import('@/views/MobileLogin.vue'),
      meta: { public: true }
    },
    {
      // Standalone (no MainLayout) embedding of RemoteDesktop for in-dialog iframe use.
      path: '/remote-desktop/embed',
      name: 'RemoteDesktopEmbed',
      component: () => import('@/views/RemoteDesktop.vue'),
      meta: { title: '远程桌面', feature: 'remotedesktop' }
    },
    {
      path: '/',
      component: () => import('@/components/layout/MainLayout.vue'),
      children: [
        {
          path: '',
          redirect: '/dashboard'
        },
        {
          // 刷新标签页中转：跳到此处再 replace 回原路由，强制目标组件重新挂载。
          // 无 meta.title → 不会生成标签；保留在 MainLayout 下 → 侧栏/标签栏不闪。
          path: 'redirect/:pathMatch(.*)*',
          name: 'RedirectView',
          component: () => import('@/views/Redirect.vue')
        },
        {
          path: 'dashboard',
          name: 'Dashboard',
          component: () => import('@/views/Dashboard.vue'),
          meta: { title: '仪表盘' }
        },
        {
          // /devices 已并入仪表盘「设备概览」，保留重定向兼容旧书签
          path: 'devices',
          redirect: '/dashboard'
        },
        {
          path: 'files',
          name: 'FileTransfer',
          component: () => import('@/views/files/Index.vue'),
          meta: { title: '文件传输', feature: 'filetransfer' },
          children: [
            {
              path: '',
              redirect: '/files/dispatch'
            },
            {
              path: 'dispatch',
              name: 'FileDispatch',
              component: () => import('@/views/files/Dispatch.vue'),
              meta: { title: '文件下发' }
            },
            {
              path: 'collect',
              name: 'FileCollect',
              component: () => import('@/views/files/Collect.vue'),
              meta: { title: '作业回收' }
            },
            {
              path: 'submissions',
              name: 'FileSubmissions',
              component: () => import('@/views/files/Submissions.vue'),
              meta: { title: '回收记录' }
            },
            {
              path: 'browse',
              name: 'FileManager',
              component: () => import('@/views/files/RemoteBrowse.vue'),
              meta: { title: '文件管理' }
            },
            {
              path: 'pending',
              name: 'SubmissionQueue',
              component: () => import('@/views/files/SubmissionQueue.vue'),
              meta: { title: '提交审批' }
            },
            {
              path: 'locks',
              redirect: '/file-control'
            }
          ]
        },
        {
          path: 'interactions',
          name: 'Interactions',
          component: () => import('@/views/Interactions.vue'),
          meta: { title: '课堂互动', feature: 'classroom.checkin' }
        },
        {
          path: 'whiteboard',
          name: 'Whiteboard',
          component: () => import('@/views/Whiteboard.vue'),
          meta: { title: '教学白板', feature: 'whiteboard', fullBleed: true }
        },
        {
          path: 'app-policy',
          name: 'AppPolicy',
          component: () => import('@/views/AppPolicy/Index.vue'),
          meta: { title: '应用管控', feature: 'classroom.process' },
          children: [
            { path: '', redirect: '/app-policy/scope' },
            { path: 'scope', name: 'AppPolicyScope', component: () => import('@/views/AppPolicy/ScopeRules.vue'), meta: { title: '三层规则' } },
            { path: 'rules', name: 'AppPolicyRules', component: () => import('@/views/AppPolicy/KeywordsSync.vue'), meta: { title: '关键词与同步' } },
            { path: 'templates', name: 'AppPolicyTemplates', component: () => import('@/views/AppPolicy/Templates.vue'), meta: { title: '策略模板' } },
            { path: 'schedules', name: 'AppPolicySchedules', component: () => import('@/views/AppPolicy/Schedules.vue'), meta: { title: '定时计划' } },
            { path: 'logs', name: 'AppPolicyLogs', component: () => import('@/views/AppPolicy/EnforcementLogs.vue'), meta: { title: '拦截日志' } },
            { path: 'processes', name: 'AppPolicyProcesses', component: () => import('@/views/AppPolicy/ProcessList.vue'), meta: { title: '进程列表' } },
          ]
        },
        {
          path: 'file-control',
          name: 'FileControl',
          component: () => import('@/views/files/FileControl.vue'),
          meta: { title: '文件管控', feature: 'filemanager' }
        },
        {
          path: 'classroom-control',
          name: 'ClassroomControl',
          component: () => import('@/views/ClassroomControl.vue'),
          meta: { title: '课堂控制', feature: 'classroom.lock' }
        },
        {
          path: 'announce',
          name: 'Announce',
          component: () => import('@/views/Announce.vue'),
          meta: { title: '公告管理', feature: 'announce' }
        },
        {
          path: 'screen-watch',
          name: 'ScreenWatch',
          component: () => import('@/views/ScreenWatch.vue'),
          meta: { title: '屏幕监看', feature: 'screenwatch' }
        },
        {
          path: 'remote-desktop',
          name: 'RemoteDesktop',
          component: () => import('@/views/RemoteDesktop.vue'),
          meta: { title: '远程桌面', feature: 'remotedesktop' }
        },
        {
          path: 'screen-broadcast',
          name: 'ScreenBroadcast',
          component: () => import('@/views/ScreenBroadcast.vue'),
          meta: { title: '屏幕广播', feature: 'screenbroadcast' }
        },
        {
          path: 'broadcast-input',
          name: 'BroadcastInput',
          component: () => import('@/views/BroadcastInput.vue'),
          meta: { title: '广播键鼠', feature: 'screenbroadcast' }
        },
        {
          path: 'class-session',
          name: 'ClassSession',
          component: () => import('@/views/classroom/ClassAttendance.vue'),
          meta: { title: '课堂考勤', feature: 'classroom.checkin' }
        },
        {
          path: 'attendance-center',
          redirect: '/class-session',
        },
        {
          path: 'students',
          name: 'Students',
          component: () => import('@/views/students/Index.vue'),
          meta: { title: '学生管理' },
          children: [
            { path: '', redirect: '/students/list' },
            {
              path: 'list',
              name: 'StudentsList',
              component: () => import('@/views/students/List.vue'),
              meta: { title: '学生名单' }
            }
          ]
        },
        {
          path: 'rollcall-byod',
          name: 'RollcallByod',
          component: () => import('@/views/RollcallByod.vue'),
          meta: { title: 'BYOD 点名', feature: 'rollcall' }
        },
        {
          path: 'netguard',
          name: 'NetGuard',
          component: () => import('@/views/netguard/Index.vue'),
          meta: { title: '网络管控', feature: 'netguard' },
          children: [
            { path: '', redirect: '/netguard/scope' },
            { path: 'dashboard', redirect: '/netguard/control' },
            { path: 'settings', redirect: '/netguard/control' },
            { path: 'temp-allow', redirect: '/netguard/control' },
            { path: 'rules', redirect: '/netguard/scope' },
            { path: 'query-log', redirect: '/netguard/stats' },
            { path: 'statistics', redirect: '/netguard/stats' },
            {
              path: 'scope',
              name: 'NgScope',
              component: () => import('@/views/netguard/ScopeRules.vue'),
              meta: { title: '三层规则' },
            },
            {
              path: 'control',
              name: 'NgControl',
              component: () => import('@/views/netguard/Dashboard.vue'),
              meta: { title: '总控' },
            },
            {
              path: 'stats',
              name: 'NgStats',
              component: () => import('@/views/netguard/Statistics.vue'),
              meta: { title: '数据统计' },
            },
            {
              path: 'diagnostics',
              name: 'NgDiagnostics',
              component: () => import('@/views/netguard/Diagnostics.vue'),
              meta: { title: '诊断' },
            },
          ],
        },
        {
          path: 'sync-providers',
          name: 'SyncProviders',
          component: () => import('@/views/SyncProviders.vue'),
          meta: { title: '持久化同步', adminOnly: true }
        },
        {
          path: 'backup',
          name: 'BackupManage',
          component: () => import('@/views/BackupManage.vue'),
          meta: { title: '数据备份', adminOnly: true }
        },
        {
          path: 'settings',
          name: 'Settings',
          component: () => import('@/views/Settings.vue'),
          meta: { title: '系统设置' }
        },
        {
          path: 'account/security',
          name: 'AccountSecurity',
          component: () => import('@/views/account/SecuritySettings.vue'),
          meta: { title: '账号安全' }
        },
        {
          path: 'audit',
          name: 'AuditLogs',
          component: () => import('@/views/AuditLogs.vue'),
          meta: { title: '操作审计' }
        },
        {
          path: 'client-logs',
          name: 'ClientLogs',
          component: () => import('@/views/ClientLogs.vue'),
          meta: { title: '客户端日志' }
        }
      ]
    }
  ]
})

// 导航后自动创建标签(映射逻辑收敛到 tabStore.addTabFromRoute,与 hydrate 共用)
router.afterEach((to) => {
  if (to.meta.public) return
  import('@/stores/tabs').then(({ useTabStore }) => {
    useTabStore().addTabFromRoute(to)
  })
})

// 导航加载指示器:最先注册,确保点击后进度条即时出现(含守卫内 await 期间)
router.beforeEach(() => {
  useNavProgressStore().start()
})

// 社区版单管理员简化路由守卫
router.beforeEach(async (to, _from, next) => {
  const authStore = useAuthStore()

  if (to.meta.public) {
    next()
    return
  }

  if (!authStore.isLoggedIn) {
    next('/login')
    return
  }

  // 强制改密：未完成改密时，仅允许进入“系统设置”
  if (authStore.mustChangePassword && to.path !== '/settings') {
    next('/settings')
    return
  }

  const licenseStore = useLicenseStore()
  const requiredFeatures = to.matched
    .map((r) => r.meta?.feature as string | undefined)
    .filter((f): f is string => !!f)
  const featureAnyList = to.matched
    .map((r) => r.meta?.featureAny as string[] | undefined)
    .filter((f): f is string[] => Array.isArray(f) && f.length > 0)

  if (requiredFeatures.length > 0 && !requiredFeatures.every((f) => licenseStore.hasFeature(f))) {
    ElMessage.warning('当前社区版不包含该功能')
    next('/dashboard')
    return
  }
  for (const anyList of featureAnyList) {
    if (!licenseStore.hasAnyFeature(...anyList)) {
      ElMessage.warning('当前社区版不包含该功能')
      next('/dashboard')
      return
    }
  }

  next()
})

router.afterEach((_to, _from, failure) => {
  if (isNavigationFailure(failure, NavigationFailureType.cancelled)) return
  useNavProgressStore().finish()
})

// —— 懒加载 chunk 下载失败容错 ——
const CHUNK_ERR_RE =
  /Failed to fetch dynamically imported module|error loading dynamically imported module|Importing a module script failed|dynamically imported module/i
const notifiedChunkErrors = new Set<string>()

router.onError((err, to) => {
  useNavProgressStore().fail()
  const msg = (err && (err as Error).message) || String(err)
  if (!CHUNK_ERR_RE.test(msg)) return
  const key = to?.fullPath || 'unknown'
  if (notifiedChunkErrors.has(key)) return
  notifiedChunkErrors.add(key)
  useNotificationsStore().pushNotice({
    kind: 'system',
    severity: 'warning',
    title: '页面加载失败',
    text: '网络波动导致页面未能加载，点击卡片可重试加载或刷新页面。',
    cta: '点击重试加载',
    dedupeKey: `chunk-err:${key}`,
    forceToast: true,
    persistLocal: true,
    onAction: () => {
      notifiedChunkErrors.delete(key)
      if (to?.fullPath) router.replace(to.fullPath).catch(() => { /* 重试再失败由 onError 再次处理 */ })
    },
    onDismiss: () => {
      notifiedChunkErrors.delete(key)
    },
  })
})

export default router

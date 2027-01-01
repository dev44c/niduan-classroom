<template>
  <header class="header" :class="{ mobile: isMobile }">
    <div class="header-left">
      <el-button v-if="isMobile" class="menu-btn" text @click="emit('toggle-sidebar')">
        <el-icon :size="20"><Menu /></el-icon>
      </el-button>

      <!-- Mobile: page title only -->
      <span v-if="isMobile" class="page-title">{{ currentTitle }}</span>

      <!-- Desktop: full breadcrumb -->
      <el-breadcrumb v-else separator="/">
        <el-breadcrumb-item
          v-for="(crumb, idx) in breadcrumbs"
          :key="idx"
          :to="idx < breadcrumbs.length - 1 ? crumb.path : undefined"
        >
          {{ crumb.title }}
        </el-breadcrumb-item>
      </el-breadcrumb>
    </div>

    <!-- 桌面端：快捷工具栏并入顶栏中部（可在头像菜单切换为独立成行） -->
    <QuickActionToolbar v-if="!isMobile && uiPrefs.mergeQuickToolbar" embedded class="header-quick" />
    <div v-else-if="!isMobile" class="header-spacer" />

    <div class="header-right">
      <DeviceSelector :compact="isMobile" />
      <NotificationCenter />

      <el-tag
        v-if="authStore.mustChangePassword && !isMobile"
        type="danger"
        effect="dark"
        size="small"
        class="pwd-tag"
        @click="router.push('/settings')"
      >
        需要改密
      </el-tag>

      <el-dropdown trigger="click" @command="handleCommand">
        <span class="user-info" :class="{ 'has-pwd-dot': authStore.mustChangePassword && isMobile }">
          <el-icon><User /></el-icon>
          <span v-if="!isMobile">{{ username }}</span>
          <el-icon v-if="!isMobile"><ArrowDown /></el-icon>
        </span>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item v-if="authStore.mustChangePassword && isMobile" command="settings-pwd">
              <span style="color: var(--bad); font-weight: 600">需要修改密码</span>
            </el-dropdown-item>
            <el-dropdown-item v-if="!isMobile" command="cmdk">
              <el-icon><Search /></el-icon>命令面板 (Ctrl K)
            </el-dropdown-item>
            <el-dropdown-item command="dnd" :divided="!isMobile">
              <el-icon><component :is="notifyStore.doNotDisturb ? Mute : Bell" /></el-icon>
              {{ notifyStore.doNotDisturb ? '关闭免打扰' : '开启免打扰' }}
            </el-dropdown-item>
            <el-dropdown-item command="theme">
              <el-icon><component :is="themeStore.theme === 'dark' ? Sunny : Moon" /></el-icon>
              {{ themeStore.theme === 'dark' ? '切换浅色' : '切换深色' }}
            </el-dropdown-item>
            <el-dropdown-item v-if="!isMobile" command="toolbar-merge">
              <el-icon><Operation /></el-icon>
              {{ uiPrefs.mergeQuickToolbar ? '快捷栏独立成行' : '快捷栏并入顶栏' }}
            </el-dropdown-item>
            <el-dropdown-item v-if="!isMobile" command="tabbar">
              <el-icon><Files /></el-icon>
              {{ uiPrefs.showTabBar ? '隐藏多标签页' : '显示多标签页' }}
            </el-dropdown-item>
            <el-dropdown-item v-if="!isMobile && uiPrefs.showTabBar" command="tab-persist">
              <el-icon><RefreshRight /></el-icon>
              {{ uiPrefs.persistTabs ? '关闭标签页保留' : '刷新后保留标签页' }}
            </el-dropdown-item>
            <el-dropdown-item command="logout" divided>
              <el-icon><SwitchButton /></el-icon>退出登录
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>
  </header>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { useThemeStore } from '@/stores/theme'
import { Moon, Sunny, User, ArrowDown, Menu, Bell, Mute, Search, Files, SwitchButton, Operation, RefreshRight } from '@element-plus/icons-vue'
import DeviceSelector from '@/components/common/DeviceSelector.vue'
import NotificationCenter from './NotificationCenter.vue'
import QuickActionToolbar from './QuickActionToolbar.vue'
import { useNotificationsStore } from '@/stores/notifications'
import { useUiPrefsStore } from '@/stores/uiPrefs'

const props = defineProps<{ isMobile?: boolean }>()
const emit = defineEmits<{ (e: 'toggle-sidebar'): void }>()

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const themeStore = useThemeStore()
const notifyStore = useNotificationsStore()
const uiPrefs = useUiPrefsStore()

const isMobile = computed(() => Boolean(props.isMobile))
const username = computed(() => authStore.username)

const currentTitle = computed(() => {
  const matched = route.matched.filter(r => r.meta?.title)
  if (matched.length === 0) return ''
  return matched[matched.length - 1].meta.title as string
})

const breadcrumbs = computed(() => {
  const matched = route.matched.filter(r => r.meta?.title)
  return matched.map(r => ({
    title: r.meta.title as string,
    path: r.path
  }))
})

function handleCommand(command: string) {
  switch (command) {
    case 'logout':
      notifyStore.resetSessionState?.()
      authStore.logout()
      router.push('/login')
      break
    case 'dnd':
      notifyStore.setDoNotDisturb(!notifyStore.doNotDisturb)
      break
    case 'tabbar':
      uiPrefs.toggleTabBar()
      break
    case 'tab-persist':
      uiPrefs.togglePersistTabs()
      break
    case 'toolbar-merge':
      uiPrefs.toggleMergeQuickToolbar()
      break
    case 'cmdk':
      uiPrefs.openCommandPalette()
      break
    case 'theme':
      themeStore.toggleTheme()
      break
    case 'settings-pwd':
      router.push('/settings')
      break
  }
}
</script>

<style scoped lang="scss">
.header {
  height: 60px;
  padding: 0 20px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: var(--bg-panel);
  border-bottom: 1px solid var(--border-color);

  &.mobile {
    height: 48px;
    padding: 0 10px;
  }
}

.header-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex-shrink: 0;
  max-width: 40%;
}

// 嵌入顶栏的快捷工具栏占据中部弹性空间
.header-quick {
  margin: 0 16px;
}

// 快捷栏独立成行时，用占位元素把右侧控件推到最右
.header-spacer {
  flex: 1;
}

.page-title {
  font-size: 15px;
  font-weight: 500;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.header-right {
  display: flex;
  align-items: center;
  gap: 16px;

  .mobile & {
    gap: 8px;
  }
}

.menu-btn {
  padding: 0 6px;
  color: var(--text-primary);
}

.user-info {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--text-muted);
  cursor: pointer;
  padding: 6px 12px;
  border-radius: 8px;

  &:hover {
    background: rgba(255, 255, 255, 0.05);
  }

  .mobile & {
    padding: 6px;
  }

  &.has-pwd-dot {
    position: relative;

    &::after {
      content: '';
      position: absolute;
      top: 4px;
      right: 4px;
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--bad);
    }
  }
}

.pwd-tag {
  cursor: pointer;
}

:deep(.el-breadcrumb) {
  .el-breadcrumb__inner {
    color: var(--text-muted);
    font-size: 15px;
    font-weight: 400;
  }

  .el-breadcrumb__item:last-child .el-breadcrumb__inner {
    color: var(--text-primary);
    font-weight: 500;
  }

  .el-breadcrumb__separator {
    color: var(--text-muted);
  }
}
</style>

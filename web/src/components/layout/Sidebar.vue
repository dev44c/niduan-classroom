<template>
  <div class="sidebar" :class="{ collapsed: effectiveCollapsed, 'in-drawer': inDrawer }">
    <div class="logo">
      <BrandLogo :size="30" class="brand-logo" />
      <SidebarBrandTitle v-show="!effectiveCollapsed" title="拟端电子教室" />
    </div>

    <!-- 功能搜索（折叠态隐藏） -->
    <div v-show="!effectiveCollapsed" class="sidebar-search">
        <el-input
          v-model="searchQuery"
          size="small"
          placeholder="搜索功能…"
          clearable
        >
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
      </div>

      <!-- 搜索结果：扁平直达 -->
      <el-menu
        v-if="!effectiveCollapsed && searchQuery.trim()"
        :default-active="activeMenu"
        :background-color="menuBgColor"
        :text-color="menuTextColor"
        :active-text-color="menuActiveColor"
        router
        @select="handleSelect"
      >
        <el-menu-item
          v-for="r in searchResults"
          :key="r.path"
          :index="r.path"
          @mouseenter="prefetchRoute(r.path)"
          @focus="prefetchRoute(r.path)"
          @touchstart.passive="prefetchRoute(r.path)"
        >
          <el-icon><component :is="r.icon" /></el-icon>
          <span class="search-item-label">{{ r.label }}</span>
          <span class="search-item-group">{{ r.group }}</span>
        </el-menu-item>
        <div v-if="searchResults.length === 0" class="sidebar-search-empty">无匹配功能</div>
      </el-menu>

      <!-- 正常分组菜单：手风琴单开，仅展开当前所在分组 -->
      <el-menu
        v-else
        ref="menuRef"
        :default-active="activeMenu"
        :default-openeds="defaultOpeneds"
        :background-color="menuBgColor"
        :text-color="menuTextColor"
        :active-text-color="menuActiveColor"
        :collapse="effectiveCollapsed"
        unique-opened
        router
        @select="handleSelect"
      >
        <template v-for="section in sections" :key="sectionKey(section)">
          <!-- 顶层单项 -->
          <el-menu-item
            v-if="section.type === 'item'"
            :index="section.item.path"
            @mouseenter="prefetchRoute(section.item.path)"
            @focus="prefetchRoute(section.item.path)"
            @touchstart.passive="prefetchRoute(section.item.path)"
          >
            <el-icon><component :is="section.item.icon" /></el-icon>
            <span>{{ section.item.label }}</span>
          </el-menu-item>

          <!-- 分组 -->
          <el-sub-menu v-else :index="section.group.key">
            <template #title>
              <el-icon><component :is="section.group.icon" /></el-icon>
              <span>{{ section.group.label }}</span>
            </template>
            <el-menu-item
              v-for="item in section.group.items"
              :key="item.path"
              :index="item.path"
              @mouseenter="prefetchRoute(item.path)"
              @focus="prefetchRoute(item.path)"
              @touchstart.passive="prefetchRoute(item.path)"
            >
              <el-icon><component :is="item.icon" /></el-icon>
              <span>{{ item.label }}</span>
              <span
                v-if="item.badge && item.badge > 0"
                class="sidebar-menu-badge"
                :class="{ danger: item.badgeDanger }"
                :title="`${item.badge} 条待处理`"
              >{{ item.badge > 99 ? '99+' : item.badge }}</span>
            </el-menu-item>
          </el-sub-menu>
        </template>
      </el-menu>

    <div class="sidebar-footer">
      <div v-show="!effectiveCollapsed" class="online-stats">
        <el-icon><CircleCheck /></el-icon>
        <span>{{ onlineCount }} / {{ totalCount }} 在线</span>
      </div>
      <div v-show="effectiveCollapsed" class="online-stats-mini">
        <el-icon><CircleCheck /></el-icon>
        <span>{{ onlineCount }}</span>
      </div>
      <el-button v-if="!inDrawer" class="collapse-btn" text @click="toggleCollapse">
        <el-icon :size="18">
          <DArrowLeft v-if="!effectiveCollapsed" />
          <DArrowRight v-else />
        </el-icon>
      </el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useDevicesStore } from '@/stores/devices'
import { loadDeviceIdDisplay } from '@/api/devices'
import { useThemeStore } from '@/stores/theme'
import SidebarBrandTitle from '@/components/common/SidebarBrandTitle.vue'
import BrandLogo from '@/components/common/BrandLogo.vue'
import { useNav, type NavSection } from '@/composables/useNav'
import { prefetchRoute } from '@/composables/useRoutePrefetch'
import {
  CircleCheck, DArrowLeft, DArrowRight, Search,
} from '@element-plus/icons-vue'

const props = defineProps<{ inDrawer?: boolean }>()
const emit = defineEmits<{ (e: 'navigate'): void; (e: 'collapse-change', collapsed: boolean): void }>()

const route = useRoute()
const devicesStore = useDevicesStore()
// 拉取全局"设备标签 id 展示策略"并应用（管理员在系统设置里配置）
loadDeviceIdDisplay()
const themeStore = useThemeStore()

const { sections, flatItems, groupKeyForPath, matchNavPath } = useNav()

const COLLAPSE_KEY = 'sidebar-collapsed'
const collapsed = ref(localStorage.getItem(COLLAPSE_KEY) === 'true')
const effectiveCollapsed = computed(() => (props.inDrawer ? false : collapsed.value))

const activeMenu = computed(() => matchNavPath(route.path))
const onlineCount = computed(() => devicesStore.onlineCount)
const totalCount = computed(() => devicesStore.totalCount)

// ---- 功能搜索 ----
const searchQuery = ref('')
const searchResults = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  if (!q) return []
  return flatItems.value.filter(
    i => i.label.toLowerCase().includes(q) || i.group.toLowerCase().includes(q),
  )
})

// ---- 当前所在分组（用于手风琴自动展开） ----
const activeGroupKey = computed(() => groupKeyForPath(route.path))
const defaultOpeneds = computed(() => (activeGroupKey.value ? [activeGroupKey.value] : []))

const menuRef = ref<{ open: (i: string) => void } | null>(null)

// 程序化导航（命令面板 / 标签页跳转）后，自动展开目标所在分组
watch(activeGroupKey, (k) => {
  if (k && !searchQuery.value.trim()) {
    menuRef.value?.open(k)
  }
})

function sectionKey(s: NavSection): string {
  return s.type === 'item' ? s.item.path : s.group.key
}

const menuBgColor = computed(() => themeStore.theme === 'dark' ? '#151b27' : '#ffffff')
const menuTextColor = computed(() => themeStore.theme === 'dark' ? '#9aa6be' : '#6b7280')
const menuActiveColor = computed(() => themeStore.theme === 'dark' ? '#4cc9f0' : '#3b82f6')

let refreshTimer: number | null = null

function handleSelect(_index: string) {
  searchQuery.value = ''
  emit('navigate')
}

function toggleCollapse() {
  collapsed.value = !collapsed.value
  localStorage.setItem(COLLAPSE_KEY, String(collapsed.value))
  emit('collapse-change', collapsed.value)
}

onMounted(async () => {
  await devicesStore.fetchDevices()
  devicesStore.refreshCheckinSession()
  refreshTimer = window.setInterval(() => {
    devicesStore.fetchDevices()
    devicesStore.refreshCheckinSession()
  }, 10000)
  emit('collapse-change', collapsed.value)
})

onBeforeUnmount(() => {
  if (refreshTimer) {
    window.clearInterval(refreshTimer)
    refreshTimer = null
  }
})
</script>

<style scoped lang="scss">
.sidebar {
  width: 220px;
  background: var(--bg-panel);
  border-right: 1px solid var(--border-color);
  display: flex;

  &.in-drawer {
    width: 100%;
    height: 100%;
    border-right: 0;
  }
  flex-direction: column;
  transition: width 0.3s ease;

  &.collapsed {
    width: 64px;
  }
}

.logo {
  padding: 20px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 18px;
  font-weight: 600;
  color: var(--text-primary);
  border-bottom: 1px solid var(--border-color);

  .brand-logo {
    flex-shrink: 0;
  }
}

.collapsed .logo {
  padding: 20px 18px;
  justify-content: center;
}

.sidebar-search {
  padding: 10px 12px 4px;
}

.el-menu {
  flex: 1;
  border: none;
  padding: 6px 0;
  overflow-y: auto;
  overflow-x: hidden;
}

// 搜索结果项：右侧淡显所属分组
.search-item-label {
  flex: 1;
}

.search-item-group {
  font-size: 11px;
  color: var(--text-muted);
  margin-left: 8px;
}

.sidebar-search-empty {
  padding: 16px;
  text-align: center;
  font-size: 13px;
  color: var(--text-muted);
}

.sidebar-footer {
  padding: 12px;
  border-top: 1px solid var(--border-color);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.online-stats {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--text-muted);
  font-size: 13px;
  white-space: nowrap;

  .el-icon {
    color: var(--success);
  }
}

.online-stats-mini {
  display: flex;
  align-items: center;
  gap: 4px;
  color: var(--text-muted);
  font-size: 12px;

  .el-icon {
    color: var(--success);
  }
}

.collapse-btn {
  padding: 4px;
  color: var(--text-muted);

  &:hover {
    color: var(--accent);
  }
}

.sidebar-menu-badge {
  margin-left: auto;
  background: var(--accent);
  color: #fff;
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
  padding: 3px 7px;
  border-radius: 10px;
  min-width: 18px;
  text-align: center;

  &.danger {
    background: var(--danger);
  }
}

.sidebar.collapsed .sidebar-menu-badge {
  display: none;
}
</style>

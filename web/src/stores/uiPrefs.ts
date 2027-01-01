import { defineStore } from 'pinia'
import { ref } from 'vue'

/**
 * 桌面端外壳的 UI 偏好（本地持久化）。
 * - showTabBar：多标签页栏是否显示（默认关闭，给需要的高级用户开）。
 * - mergeQuickToolbar：快捷工具栏是否并入顶栏中部（默认开；关闭则独立成行）。
 * - commandPaletteOpen：Ctrl+K 命令面板开关（跨组件共享：头像菜单项 / 全局热键 / MainLayout）。
 * - persistTabs：刷新后是否保留标签页(默认开;按用户名持久化标签列表到 localStorage）。
 */
export const useUiPrefsStore = defineStore('uiPrefs', () => {
  const showTabBar = ref(localStorage.getItem('ui.showTabBar') === 'true')

  function setShowTabBar(v: boolean) {
    showTabBar.value = v
    localStorage.setItem('ui.showTabBar', String(v))
  }

  function toggleTabBar() {
    setShowTabBar(!showTabBar.value)
  }

  // 默认并入顶栏（仅当显式存过 'false' 才独立成行）
  const mergeQuickToolbar = ref(localStorage.getItem('ui.mergeQuickToolbar') !== 'false')

  function setMergeQuickToolbar(v: boolean) {
    mergeQuickToolbar.value = v
    localStorage.setItem('ui.mergeQuickToolbar', String(v))
  }

  function toggleMergeQuickToolbar() {
    setMergeQuickToolbar(!mergeQuickToolbar.value)
  }

  // 刷新后保留标签页(默认开;仅当显式存过 'false' 才关)。
  const persistTabs = ref(localStorage.getItem('ui.persistTabs') !== 'false')

  function setPersistTabs(v: boolean) {
    persistTabs.value = v
    localStorage.setItem('ui.persistTabs', String(v))
  }

  function togglePersistTabs() {
    setPersistTabs(!persistTabs.value)
  }

  const commandPaletteOpen = ref(false)

  function openCommandPalette() {
    commandPaletteOpen.value = true
  }

  function closeCommandPalette() {
    commandPaletteOpen.value = false
  }

  return {
    showTabBar,
    setShowTabBar,
    toggleTabBar,
    mergeQuickToolbar,
    setMergeQuickToolbar,
    toggleMergeQuickToolbar,
    commandPaletteOpen,
    openCommandPalette,
    closeCommandPalette,
    persistTabs,
    setPersistTabs,
    togglePersistTabs,
  }
})

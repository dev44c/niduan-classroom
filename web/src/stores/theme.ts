import { defineStore } from 'pinia'
import { ref } from 'vue'

export type Theme = 'light' | 'dark'
const THEMES: Theme[] = ['light', 'dark']

export const useThemeStore = defineStore('theme', () => {
  const raw = localStorage.getItem('theme')
  // 旧 'md3' 偏好归一到浅色;其余非法值回落 light
  const initial: Theme = raw === 'dark' ? 'dark' : 'light'
  const theme = ref<Theme>(initial)

  function applyTheme(t: Theme) {
    document.documentElement.setAttribute('data-theme', t)
    document.body.className = t === 'dark' ? 'dark-theme' : 'light-theme'
  }
  function setTheme(t: Theme) {
    theme.value = t
    localStorage.setItem('theme', t)
    applyTheme(t)
  }
  function toggleTheme() {
    setTheme(THEMES[(THEMES.indexOf(theme.value) + 1) % THEMES.length])
  }

  // 启动即归一(把历史 'md3' 写回 localStorage)
  if (raw !== initial) localStorage.setItem('theme', initial)
  applyTheme(theme.value)

  return { theme, setTheme, toggleTheme }
})

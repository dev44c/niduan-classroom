import { createApp } from 'vue'
import { createPinia } from 'pinia'
import ElementPlus from 'element-plus'
import 'element-plus/dist/index.css'
import * as ElementPlusIconsVue from '@element-plus/icons-vue'

import App from './App.vue'
import router from './router'
import './styles/index.scss'
import { useAuthStore } from './stores/auth'

const app = createApp(App)
const pinia = createPinia()

// 注册所有图标
for (const [key, component] of Object.entries(ElementPlusIconsVue)) {
  app.component(key, component)
}

app.use(pinia)
app.use(router)
app.use(ElementPlus)

// 初始化主题
import { useThemeStore } from './stores/theme'
useThemeStore(pinia)
// 主题已在 store 中自动初始化

async function bootstrap() {
  if (window.__BROWSER_UNSUPPORTED__) {
    return
  }
  try {
    await useAuthStore(pinia).restoreSession()
  } catch (error) {
    // 鉴权失败时由拦截器和 store 统一清理状态，这里仅记录诊断日志。
    console.warn('app bootstrap auth restore failed', error)
  }
  // 表单自动保存草稿：启动时清理过期 / 超量条目，防止 localStorage 无限增长
  try {
    const { purgeExpiredDrafts } = await import('./composables/useFormAutosave')
    purgeExpiredDrafts()
  } catch (error) {
    console.warn('app bootstrap autosave purge failed', error)
  }
  if (window.__BROWSER_UNSUPPORTED__) {
    return
  }
  app.mount('#app')
  window.__APP_MOUNTED__ = true
}

bootstrap().catch(error => {
  console.error('app bootstrap failed', error)
  if (!window.__BROWSER_UNSUPPORTED__) {
    app.mount('#app')
    window.__APP_MOUNTED__ = true
  }
})

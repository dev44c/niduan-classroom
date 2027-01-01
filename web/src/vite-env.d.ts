/// <reference types="vite/client" />

declare module '*.vue' {
  import type { DefineComponent } from 'vue'
  const component: DefineComponent<{}, {}, any>
  export default component
}

interface Window {
  __BROWSER_UNSUPPORTED__?: boolean
  __BROWSER_UNSUPPORTED_SHOWN__?: boolean
  __APP_MOUNTED__?: boolean
}

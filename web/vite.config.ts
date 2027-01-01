import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import { resolve } from 'path'

export default defineConfig({
  plugins: [vue()],
  test: {
    include: ['src/**/*.test.ts'],
  },
  resolve: {
    alias: {
      '@': resolve(import.meta.dirname, 'src')
    }
  },
  server: {
    port: 3000,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8080',
        changeOrigin: true
      },
      '/ws': {
        target: 'ws://127.0.0.1:8080',
        ws: true
      },
      '/manual': {
        target: 'http://127.0.0.1:8080',
        changeOrigin: true
      }
    }
  },
  css: {
    preprocessorOptions: {
      scss: {
        // 改用 Dart Sass 现代编译器 API，消除 legacy-js-api 弃用告警
        api: 'modern-compiler'
      }
    }
  },
  build: {
    outDir: 'dist',
    target: 'esnext',
    // 跳过对每个 chunk 计算 gzip 体积的报告——对 monaco-editor 这类大包能省下
    // 可观的构建时间（仅影响构建末尾打印的体积统计，不影响产物）。
    reportCompressedSize: false,
    // monaco-editor / echarts 等大包本就按需懒加载且体积无法压到 500KB 以内，
    // 抬高阈值以消除 "chunks larger than 500 kB" 噪音告警（不影响产物）。
    chunkSizeWarningLimit: 3500,
    rollupOptions: {
      // PLUGIN_TIMINGS 是 Rolldown 的构建性能诊断提示（非错误）：当插件耗时远超
      // 链接阶段时列出耗时占比最高的插件。本项目占比最高的是 vite:vue、vite:css、
      // vite:css-post——均为 Vite 内置插件，分别负责 Vue SFC 编译与 Sass/PostCSS
      // 处理，属于框架固有开销，无法通过更换插件优化。静音此提示不影响产物正确性。
      // 注：键名在 rolldown 1.0.x 里叫 pluginTimings（早期写作 bundlerTimings，
      // 现在会被 reject 成 "Invalid key: Expected never"）。
      checks: {
        pluginTimings: false
      },
      // @vueuse/core（element-plus 传依赖）的 dist 里有位置不规范的
      // /* #__PURE__ */ 注释，Rolldown 会刷 INVALID_ANNOTATION 告警。
      // 上游产物问题无法通过升级解决，只静音 node_modules 来源的这一种告警，
      // 自家代码里的注释错误仍会正常报出。
      onwarn(warning, warn) {
        if (warning.code === 'INVALID_ANNOTATION' && /node_modules/.test(warning.message ?? '')) return
        warn(warning)
      }
    }
  }
})

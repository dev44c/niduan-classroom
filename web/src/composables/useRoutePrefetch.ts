import router from '@/router'

/**
 * 悬停/聚焦侧边栏项时提前预下载目标页的懒加载 chunk,
 * 使真正点击时往往秒开。只预热静态 JS,不发任何数据 API。
 */

const HOVER_INTENT_MS = 150
const prefetched = new Set<string>()          // 已预热(每会话每 chunk 至多一次)
const hoverTimers = new Map<string, number>() // 悬停意图计时中的 path

function warm(path: string) {
  if (prefetched.has(path)) return
  prefetched.add(path)
  let resolved
  try {
    resolved = router.resolve(path)
  } catch {
    return
  }
  // resolve 不触发加载;遍历 matched 手动调用懒加载 loader 以预热浏览器模块缓存。
  for (const record of resolved.matched) {
    const comps = (record as unknown as { components?: Record<string, unknown> }).components || {}
    for (const key of Object.keys(comps)) {
      const loader = comps[key]
      if (typeof loader === 'function') {
        try {
          const ret = (loader as () => unknown)()
          if (ret && typeof (ret as Promise<unknown>).then === 'function') {
            (ret as Promise<unknown>).catch(() => { /* 预加载失败静默;真正点击时由 onError 暴露 */ })
          }
        } catch { /* 忽略 */ }
      }
    }
  }
}

export function prefetchRoute(path: string): void {
  if (!path || prefetched.has(path) || hoverTimers.has(path)) return
  const t = window.setTimeout(() => {
    hoverTimers.delete(path)
    warm(path)
  }, HOVER_INTENT_MS)
  hoverTimers.set(path, t)
}

export function cancelPrefetch(path: string): void {
  const t = hoverTimers.get(path)
  if (t !== undefined) {
    window.clearTimeout(t)
    hoverTimers.delete(path)
  }
}

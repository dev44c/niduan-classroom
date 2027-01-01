/**
 * fetch-on-open 刷新原语：进行中请求去重 + 短新鲜窗口。
 *
 * 用于下拉框 @visible-change：打开即拉最新数据，但把「连点 / 同页多个同源下拉」
 * 的突发折叠为一次请求，避免打爆单事件循环的服务端。
 *
 * - 并发去重：已有在途请求时，复用同一个 Promise。
 * - 新鲜窗口：距上次成功 < freshMs 时，直接返回不发请求（force=true 可跳过，
 *   供 mutation 后强制失效）。
 */
export function createOnDemandRefresh<T>(
  fetcher: () => Promise<T>,
  opts: { freshMs?: number } = {},
) {
  const freshMs = opts.freshMs ?? 2500
  let lastAt = 0
  let inflight: Promise<T> | null = null
  return function refresh(force = false): Promise<T | void> {
    if (inflight) return inflight
    if (!force && Date.now() - lastAt < freshMs) return Promise.resolve()
    inflight = fetcher()
      .then((r) => {
        lastAt = Date.now()
        return r
      })
      .finally(() => {
        inflight = null
      })
    return inflight
  }
}

import { ref, watch, onBeforeUnmount, type Ref } from 'vue'

export interface SmoothValueOptions {
  /** 是否开启 60fps rAF 指数平滑（默认 true） */
  smooth?: () => boolean
  /** 收敛速度系数（默认 6：约 0.17s 收敛 63%，与更新包上传进度条一致） */
  speed?: number
  /** 最小值（默认 0） */
  min?: number
  /** 最大值（默认 100） */
  max?: number
}

function clamp(v: number, min: number, max: number): number {
  if (!Number.isFinite(v)) return min
  return Math.max(min, Math.min(max, v))
}

function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

/**
 * 帧率无关的 rAF 指数平滑数值插值。
 * 离散的网络/WS 进度事件（如一次 +2%/+5%）喂入后，以 60fps 小步丝滑逼近目标值；
 * 收敛到 < 0.05 时自动停掉 rAF，静息态零 CPU 占用。
 */
export function useSmoothValue(
  source: () => number,
  options: SmoothValueOptions = {},
): Ref<number> {
  const min = options.min ?? 0
  const max = options.max ?? 100
  const speed = options.speed ?? 6
  const isSmooth = () => (options.smooth ? options.smooth() : true)

  const display = ref<number>(clamp(source(), min, max))
  let target = display.value
  let rafId: number | undefined
  let lastFrameAt = 0

  function stop() {
    if (rafId !== undefined && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(rafId)
    }
    rafId = undefined
  }

  function start() {
    if (rafId !== undefined) return
    if (typeof requestAnimationFrame !== 'function' || prefersReducedMotion()) {
      display.value = target
      return
    }
    lastFrameAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
    const step = (now: number) => {
      rafId = undefined
      const dt = Math.min(0.1, Math.max(0, (now - lastFrameAt) / 1000))
      lastFrameAt = now
      const diff = target - display.value
      if (Math.abs(diff) < 0.05) {
        display.value = target
        return
      }
      display.value += diff * Math.min(1, speed * dt)
      rafId = requestAnimationFrame(step)
    }
    rafId = requestAnimationFrame(step)
  }

  watch(
    source,
    (next) => {
      target = clamp(next, min, max)
      if (!isSmooth() || Math.abs(target - display.value) < 0.05) {
        stop()
        display.value = target
        return
      }
      start()
    },
  )

  onBeforeUnmount(stop)

  return display
}

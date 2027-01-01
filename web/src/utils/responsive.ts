import { onBeforeUnmount, ref, type Ref } from 'vue'

export function useMediaQuery(query: string): Ref<boolean> {
  const matches = ref(false)
  let mql: MediaQueryList | null = null
  let listener: ((ev: MediaQueryListEvent) => void) | null = null

  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    mql = window.matchMedia(query)
    matches.value = mql.matches

    listener = (ev: MediaQueryListEvent) => {
      matches.value = ev.matches
    }

    if (typeof mql.addEventListener === 'function') {
      mql.addEventListener('change', listener)
    } else if (typeof (mql as any).addListener === 'function') {
      ;(mql as any).addListener(listener)
    }
  }

  onBeforeUnmount(() => {
    if (!mql || !listener) return
    if (typeof mql.removeEventListener === 'function') {
      mql.removeEventListener('change', listener)
    } else if (typeof (mql as any).removeListener === 'function') {
      ;(mql as any).removeListener(listener)
    }
  })

  return matches
}

export function useIsMobile(breakpointPx = 768): Ref<boolean> {
  const max = Math.max(1, Math.floor(Number(breakpointPx) || 768) - 1)
  return useMediaQuery(`(max-width: ${max}px)`)
}


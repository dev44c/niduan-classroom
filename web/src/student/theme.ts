import { ref } from 'vue'
import { hostBridge } from './bridge'

export type StudentColorScheme = 'dark' | 'light'

const currentScheme = ref<StudentColorScheme>('dark')

export function useStudentColorScheme() {
  return currentScheme
}

export function normalizeColorScheme(raw: unknown): StudentColorScheme | null {
  if (typeof raw !== 'string') return null
  const val = raw.trim().toLowerCase()
  if (val === 'light' || val === 'dark') return val
  return null
}

/**
 * Resolve the initial student UI color scheme.
 * Priority:
 *   1. Explicit URL query `?theme=light|dark` supplied by the native Windows host
 *      (which reads HKCU\...\Themes\Personalize\AppsUseLightTheme and defaults to dark).
 *   2. Browser `matchMedia('(prefers-color-scheme: light)')` when available and strictly matching.
 *   3. Fallback to `'dark'` whenever system theme cannot be determined.
 */
export function resolveInitialColorScheme(
  search: string = typeof window !== 'undefined' ? window.location.search : '',
  matchMediaFn: ((query: string) => MediaQueryList) | undefined =
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia.bind(window)
      : undefined
): StudentColorScheme {
  try {
    const params = new URLSearchParams(search)
    const fromQuery = normalizeColorScheme(params.get('theme'))
    if (fromQuery) return fromQuery
  } catch {
    // Ignore malformed query string
  }

  if (typeof matchMediaFn === 'function') {
    try {
      const mql = matchMediaFn('(prefers-color-scheme: light)')
      if (mql && mql.media !== 'not all' && mql.matches === true) {
        return 'light'
      }
    } catch {
      // Fall back to dark when matchMedia is unavailable or throws
    }
  }

  return 'dark'
}

export function applyColorScheme(scheme: StudentColorScheme): void {
  currentScheme.value = scheme
  if (typeof document === 'undefined') return
  const root = document.documentElement
  root.dataset.colorScheme = scheme
  root.classList.toggle('dark', scheme === 'dark')
  root.classList.toggle('light', scheme === 'light')
  root.style.colorScheme = scheme
}

export function initStudentTheme(): () => void {
  const hasExplicitHostTheme = (() => {
    try {
      const params = new URLSearchParams(typeof window !== 'undefined' ? window.location.search : '')
      return normalizeColorScheme(params.get('theme')) !== null
    } catch {
      return false
    }
  })()

  applyColorScheme(resolveInitialColorScheme())

  const unsubHost = hostBridge.onEvent((op, payload) => {
    if (op !== 'theme_changed') return
    const next = normalizeColorScheme(payload?.theme)
    if (next) {
      applyColorScheme(next)
    }
  })

  let mql: MediaQueryList | null = null
  let onMediaChange: ((ev: MediaQueryListEvent) => void) | null = null
  if (!hasExplicitHostTheme && typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    try {
      const query = window.matchMedia('(prefers-color-scheme: light)')
      if (query && query.media !== 'not all') {
        mql = query
        onMediaChange = (ev: MediaQueryListEvent) => {
          applyColorScheme(ev.matches ? 'light' : 'dark')
        }
        if (typeof mql.addEventListener === 'function') {
          mql.addEventListener('change', onMediaChange)
        } else if (typeof mql.addListener === 'function') {
          mql.addListener(onMediaChange)
        }
      }
    } catch {
      // Ignore matchMedia subscription errors; default dark remains active
    }
  }

  return () => {
    unsubHost()
    if (mql && onMediaChange) {
      if (typeof mql.removeEventListener === 'function') {
        mql.removeEventListener('change', onMediaChange)
      } else if (typeof mql.removeListener === 'function') {
        mql.removeListener(onMediaChange)
      }
    }
  }
}

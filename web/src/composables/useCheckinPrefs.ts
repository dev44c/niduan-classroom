import { getMyPrefs, setMyPref } from '@/api/userPrefs'
import type { CheckinMode, CheckoutMode, CheckoutTrigger } from '@/api/classSession'

export interface CheckinCachedPrefs {
  expires_in_min: number
  checkin_mode: CheckinMode
  checkin_secret: string
  late_enabled: boolean
  late_after_min: number
  force_checkin: boolean
  force_topmost_interval_sec: number
  force_emergency_code: string
  checkout_enabled: boolean
  checkout_trigger: CheckoutTrigger
  checkout_before_end_min: number
  checkout_mode: CheckoutMode
  checkout_secret: string
  checkout_force: boolean
}

const PREF_KEY = 'class_session_checkin_defaults'
const LOCAL_KEY = 'classSession.checkinPrefs.v2'
const LEGACY_PASSWORDLESS_KEY = 'classSession.passwordlessCheckin'

export const DEFAULT_CHECKIN_PREFS: CheckinCachedPrefs = {
  expires_in_min: 45,
  checkin_mode: 'password',
  checkin_secret: '',
  late_enabled: false,
  late_after_min: 10,
  force_checkin: false,
  force_topmost_interval_sec: 3,
  force_emergency_code: '',
  checkout_enabled: false,
  checkout_trigger: 'auto',
  checkout_before_end_min: 5,
  checkout_mode: 'button',
  checkout_secret: '',
  checkout_force: false,
}

function clampInt(v: unknown, min: number, max: number, fallback: number): number {
  const n = Math.floor(Number(v))
  return Number.isFinite(n) ? Math.max(min, Math.min(max, n)) : fallback
}

function sanitizePrefs(raw: Record<string, unknown> | null | undefined): CheckinCachedPrefs {
  if (!raw || typeof raw !== 'object') return { ...DEFAULT_CHECKIN_PREFS }
  const modeRaw = String(raw.checkin_mode || '').toLowerCase()
  const checkin_mode: CheckinMode = (['none', 'password', 'passcode', 'gesture'].includes(modeRaw)
    ? modeRaw
    : DEFAULT_CHECKIN_PREFS.checkin_mode) as CheckinMode
  const coModeRaw = String(raw.checkout_mode || '').toLowerCase()
  const checkout_mode: CheckoutMode = (['button', 'password', 'passcode', 'gesture'].includes(coModeRaw)
    ? coModeRaw
    : DEFAULT_CHECKIN_PREFS.checkout_mode) as CheckoutMode
  const trigRaw = String(raw.checkout_trigger || '').toLowerCase()
  const checkout_trigger: CheckoutTrigger = trigRaw === 'manual' ? 'manual' : 'auto'

  return {
    expires_in_min: clampInt(raw.expires_in_min, 1, 480, DEFAULT_CHECKIN_PREFS.expires_in_min),
    checkin_mode,
    checkin_secret: String(raw.checkin_secret || '').slice(0, 64),
    late_enabled: Boolean(raw.late_enabled),
    late_after_min: clampInt(raw.late_after_min, 1, 480, DEFAULT_CHECKIN_PREFS.late_after_min),
    force_checkin: Boolean(raw.force_checkin),
    force_topmost_interval_sec: clampInt(raw.force_topmost_interval_sec, 1, 30, DEFAULT_CHECKIN_PREFS.force_topmost_interval_sec),
    force_emergency_code: String(raw.force_emergency_code || '').slice(0, 32),
    checkout_enabled: Boolean(raw.checkout_enabled),
    checkout_trigger,
    checkout_before_end_min: clampInt(raw.checkout_before_end_min, 1, 120, DEFAULT_CHECKIN_PREFS.checkout_before_end_min),
    checkout_mode,
    checkout_secret: String(raw.checkout_secret || '').slice(0, 64),
    checkout_force: Boolean(raw.checkout_force),
  }
}

export function loadLocalCheckinPrefs(): CheckinCachedPrefs {
  try {
    const raw = localStorage.getItem(LOCAL_KEY)
    if (raw) {
      return sanitizePrefs(JSON.parse(raw))
    }
    const legacy = localStorage.getItem(LEGACY_PASSWORDLESS_KEY)
    if (legacy === '1') {
      return { ...DEFAULT_CHECKIN_PREFS, checkin_mode: 'none' }
    }
  } catch {
    // ignore storage errors
  }
  return { ...DEFAULT_CHECKIN_PREFS }
}

export function saveLocalCheckinPrefs(prefs: CheckinCachedPrefs): void {
  const clean = sanitizePrefs(prefs as unknown as Record<string, unknown>)
  try {
    localStorage.setItem(LOCAL_KEY, JSON.stringify(clean))
    localStorage.setItem(LEGACY_PASSWORDLESS_KEY, clean.checkin_mode === 'none' ? '1' : '0')
  } catch {
    // ignore storage errors
  }
}

export async function fetchServerCheckinPrefs(): Promise<CheckinCachedPrefs | null> {
  try {
    const res = await getMyPrefs()
    const raw = res?.prefs?.[PREF_KEY]
    if (!raw) return null
    const parsed = sanitizePrefs(JSON.parse(raw))
    saveLocalCheckinPrefs(parsed)
    return parsed
  } catch {
    return null
  }
}

let _saveTimer: ReturnType<typeof setTimeout> | null = null

export function persistCheckinPrefs(prefs: CheckinCachedPrefs, immediate = false): void {
  const clean = sanitizePrefs(prefs as unknown as Record<string, unknown>)
  saveLocalCheckinPrefs(clean)
  const doPut = () => {
    void setMyPref(PREF_KEY, JSON.stringify(clean)).catch(() => {
      // localStorage already updated as fallback
    })
  }
  if (_saveTimer) {
    clearTimeout(_saveTimer)
    _saveTimer = null
  }
  if (immediate) {
    doPut()
  } else {
    _saveTimer = setTimeout(doPut, 400)
  }
}

export function generateRandomDigits(len = 4): string {
  const digits = '0123456789'
  let out = ''
  for (let i = 0; i < len; i++) {
    out += digits[Math.floor(Math.random() * digits.length)]
  }
  return out
}

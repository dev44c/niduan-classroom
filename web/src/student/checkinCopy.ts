/**
 * Unified copy constants for student client windows that require classroom check-in.
 * Keep wording aligned with Python fallback dialogs.
 */

export const CHECKIN_GATE_TITLE = '尚未完成课堂签到'
export const CHECKIN_HEADER_SUBTITLE = '请先完成课堂签到'
export const CHECKIN_BTN_IDLE = '立即检查签到状态'
export const CHECKIN_BTN_BUSY = '正在检查签到状态…'

export function checkinGateDescription(featureName: string): string {
  return `请先完成课堂签到，签到成功后将自动同步并开启${featureName}。`
}

/**
 * Filter out redundant generic "not signed in" backend messages so the main
 * gate card always displays the consistent copy; preserve actionable diagnostics
 * (e.g. network offline, outdated server, unlicensed feature).
 */
export function filterActionableIdentityError(raw?: string): string {
  const text = String(raw || '').trim()
  if (!text) return ''
  const low = text.toLowerCase()
  if (
    low.includes('device not signed in') ||
    low.includes('not signed in') ||
    text.includes('未签到') ||
    text.includes('未查到本机签到') ||
    text.includes('尚未签到') ||
    text.includes('尚未完成课堂签到')
  ) {
    return ''
  }
  return text
}

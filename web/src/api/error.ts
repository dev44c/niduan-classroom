import axios, { type AxiosError } from 'axios'

export interface ApiErrorPayload {
  ok?: boolean
  error?: string
  detail?: unknown
  path?: string
  request_id?: string
}

export interface ApiError extends Error {
  status?: number
  code?: string
  payload?: ApiErrorPayload
  requestId?: string
  path?: string
  notified?: boolean
  isApiError: true
}

/**
 * 把已知机器错误码转成人话。处理两类授权拒绝码：
 *   - `feature_not_licensed:<keys>` —— 授权文件里没有此功能（需重新签发授权）。
 *   - `feature_not_granted:<keys>`  —— 授权有、但当前账号未被管理员授予。
 * 服务端一般已给出中文 error 文案；这里是兜底，防止旧服务端/任何路径把原始机器码
 * 直接抛给用户。前端没有 feature 中文目录，用 key 括注即可，管理员可辨识。
 */
function humanizeKnownError(message: string): string {
  const LICENSED = 'feature_not_licensed:'
  const GRANTED = 'feature_not_granted:'
  const keysOf = (msg: string, prefix: string) =>
    msg.slice(prefix.length).split(',').map((s) => s.trim()).filter(Boolean)
  if (message.startsWith(LICENSED)) {
    const keys = keysOf(message, LICENSED)
    const suffix = keys.length ? `（${keys.join('、')}）` : ''
    return `当前授权未包含此功能${suffix}，请联系管理员开通授权后重试`
  }
  if (message.startsWith(GRANTED)) {
    const keys = keysOf(message, GRANTED)
    const suffix = keys.length ? `（${keys.join('、')}）` : ''
    return `当前账号未被授予此功能${suffix}，请联系管理员为你的账号开通后重试`
  }
  return message
}

function detailToMessage(detail: unknown): string {
  if (typeof detail === 'string' && detail.trim()) {
    return detail.trim()
  }
  if (Array.isArray(detail)) {
    const first = detail[0]
    if (typeof first === 'string' && first.trim()) {
      return first.trim()
    }
    if (first && typeof first === 'object' && 'msg' in first) {
      const msg = (first as { msg?: unknown }).msg
      if (typeof msg === 'string' && msg.trim()) {
        return msg.trim()
      }
    }
  }
  if (detail && typeof detail === 'object' && 'msg' in detail) {
    const msg = (detail as { msg?: unknown }).msg
    if (typeof msg === 'string' && msg.trim()) {
      return msg.trim()
    }
  }
  return ''
}

export function extractApiErrorMessage(error: unknown, fallback = '请求失败，请稍后重试'): string {
  if (!error) {
    return fallback
  }
  if (typeof error === 'string') {
    return error
  }
  if (isApiError(error)) {
    return error.message || fallback
  }
  if (axios.isAxiosError(error)) {
    const data = (error.response?.data ?? {}) as ApiErrorPayload
    return humanizeKnownError(
      data.error ||
      detailToMessage(data.detail) ||
      error.message ||
      fallback
    )
  }
  if (error instanceof Error) {
    return error.message || fallback
  }
  return fallback
}

/** Axios retains responseType=blob even for JSON error responses from download endpoints. */
export async function normalizeAxiosDownloadError(error: unknown): Promise<ApiError> {
  if (axios.isAxiosError(error)) {
    const data = error.response?.data
    if (typeof Blob !== 'undefined' && data instanceof Blob && data.size <= 256 * 1024 &&
        /^application\/(?:[\w.-]+\+)?json(?:\s*;|$)/i.test(data.type)) {
      try {
        const payload = JSON.parse(await data.text())
        if (payload && typeof payload === 'object' && !Array.isArray(payload) && error.response) {
          error.response.data = payload
        }
      } catch {
        // Invalid JSON must not hide the original status or network error.
      }
    }
  }
  return normalizeAxiosError(error)
}

export function normalizeAxiosError(error: unknown, fallback = '请求失败，请稍后重试'): ApiError {
  if (isApiError(error)) {
    return error
  }
  if (axios.isAxiosError(error)) {
    const axiosError = error as AxiosError<ApiErrorPayload>
    const payload = axiosError.response?.data
    const apiError = new Error(
      humanizeKnownError(
        payload?.error ||
        detailToMessage(payload?.detail) ||
        axiosError.message ||
        fallback
      )
    ) as ApiError
    apiError.status = axiosError.response?.status
    apiError.code = axiosError.code
    apiError.payload = payload
    apiError.requestId = payload?.request_id
    apiError.path = payload?.path
    apiError.isApiError = true
    return apiError
  }
  const apiError = new Error(extractApiErrorMessage(error, fallback)) as ApiError
  apiError.isApiError = true
  return apiError
}

export function isApiError(error: unknown): error is ApiError {
  return Boolean(error && typeof error === 'object' && (error as ApiError).isApiError)
}

export function markApiErrorNotified(error: unknown): void {
  if (isApiError(error)) {
    error.notified = true
  }
}

export function isApiErrorNotified(error: unknown): boolean {
  return Boolean(isApiError(error) && error.notified)
}

import axios, { type AxiosInstance, type AxiosRequestConfig } from 'axios'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import router from '@/router'
import { markApiErrorNotified, normalizeAxiosDownloadError } from './error'

interface ApiRequestConfig extends AxiosRequestConfig {
  skipErrorToast?: boolean
  sessionStamp?: { generation:number; token:string; shared:boolean }
}

let lastToastAt = 0
let lastToastMessage = ''
// 结构化 409 code:页面自行处理(runtime 补传引导/查重弹窗),拦截器静默,不弹通用 toast
const SILENCED_409_CODES = ['needs_runtime', 'duplicate', 'cross_layer_duplicate']

function showErrorToast(message: string) {
  const now = Date.now()
  if (message === lastToastMessage && now - lastToastAt < 1200) {
    return
  }
  lastToastMessage = message
  lastToastAt = now
  ElMessage.error(message)
}

function isLoginApiRequest(url?: string): boolean {
  if (!url) {
    return false
  }
  return /\/auth\/login(?:\?.*)?$/.test(url)
}

const instance: AxiosInstance = axios.create({
  baseURL: '/api',
  timeout: 30000
})

// 请求拦截器
instance.interceptors.request.use(config => {
  const authStore = useAuthStore()
  // 允许业务侧显式指定 Authorization（例如学生端 token），避免被后台 token 覆盖。
  if (authStore.token) {
    const headers: any = (config.headers || {}) as any
    const hasAuth = !!(headers.Authorization || headers.authorization)
    if (!hasAuth) {
      headers.Authorization = `Bearer ${authStore.token}`
      config.headers = headers
    }
  }
  const authorization = String(config.headers?.Authorization || config.headers?.authorization || '')
  ;(config as ApiRequestConfig).sessionStamp = { generation: authStore.sessionGeneration, token: authStore.token, shared: !!authStore.token && authorization === 'Bearer ' + authStore.token }
  return config
})

function stale(config?: ApiRequestConfig): boolean {
  const stamp = config?.sessionStamp
  const auth = useAuthStore()
  return !!config?.signal?.aborted || (!!stamp && (stamp.generation !== auth.sessionGeneration || stamp.token !== auth.token))
}

// 响应拦截器
instance.interceptors.response.use(
  response => {
    if (stale(response.config)) return Promise.reject(new axios.CanceledError('Session changed'))
    return response.data
  },
  async error => {
    const normalized = await normalizeAxiosDownloadError(error)
    if (axios.isCancel(error) || stale(error?.config)) return Promise.reject(normalized)
    const reqUrl = String(error?.config?.url || '')
    const requestConfig = (error?.config || {}) as ApiRequestConfig
    console.warn('[api] request failed', {
      url: reqUrl || normalized.path,
      status: normalized.status,
      requestId: normalized.requestId,
      message: normalized.message
    })

    if (normalized.status === 401 && requestConfig.sessionStamp?.shared && !isLoginApiRequest(reqUrl)) {
      const authStore = useAuthStore()
      authStore.logout()
      if (router.currentRoute.value.path !== '/login') {
        router.push('/login')
      }
    }

    const detailCode = (normalized.payload?.detail as any)?.code
    const isSilenced409 =
      normalized.status === 409 &&
      typeof detailCode === 'string' &&
      SILENCED_409_CODES.includes(detailCode)

    if (!requestConfig.skipErrorToast && !isSilenced409 && normalized.message) {
      showErrorToast(normalized.message)
      markApiErrorNotified(normalized)
    }
    return Promise.reject(normalized)
  }
)

// Axios 的类型签名默认返回 AxiosResponse；这里统一返回 response.data，便于业务侧直接使用。
const api = {
  get<T = any>(url: string, config?: ApiRequestConfig): Promise<T> {
    return instance.get(url, config) as unknown as Promise<T>
  },
  delete<T = any>(url: string, config?: ApiRequestConfig): Promise<T> {
    return instance.delete(url, config) as unknown as Promise<T>
  },
  post<T = any>(url: string, data?: unknown, config?: ApiRequestConfig): Promise<T> {
    return instance.post(url, data, config) as unknown as Promise<T>
  },
  put<T = any>(url: string, data?: unknown, config?: ApiRequestConfig): Promise<T> {
    return instance.put(url, data, config) as unknown as Promise<T>
  },
  patch<T = any>(url: string, data?: unknown, config?: ApiRequestConfig): Promise<T> {
    return instance.patch(url, data, config) as unknown as Promise<T>
  }
}

export default api

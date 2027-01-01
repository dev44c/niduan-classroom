import { defineStore, getActivePinia } from 'pinia'
import { ref, computed, watch } from 'vue'
import api from '@/api/index'
import {
  login as apiLogin,
  me as apiMe,
  mfaVerify as apiMfaVerify,
  passkeyLoginOptions,
  passkeyLoginVerify,
  type LoginResponse
} from '@/api/auth'
import { getPasskey } from '@/utils/webauthn'
import { useLicenseStore } from '@/stores/license'
import { createLatestRequest } from '@/utils/latestRequest'

function readFeaturesFromStorage(): string[] {
  const raw = localStorage.getItem('features') || ''
  if (!raw) return []
  try {
    const arr = JSON.parse(raw)
    return Array.isArray(arr) ? arr.filter((x) => typeof x === 'string') : []
  } catch {
    return []
  }
}

const TRUSTED_DEVICE_KEY = 'trusted_device_token'

export const useAuthStore = defineStore('auth', () => {
  const pinia = getActivePinia()!
  const sessionGeneration = ref(0)
  const profileGuard = createLatestRequest()
  let loginAttempt = 0
  function invalidateSession() {
    sessionGeneration.value++
    loginAttempt++
    profileGuard.invalidate()
    ;(pinia as any)?._s?.get('notifications')?.resetSessionState?.()
  }
  const token = ref(localStorage.getItem('token') || '')
  watch(token, invalidateSession, { flush: 'sync' })
  const username = ref(localStorage.getItem('username') || '')
  const role = ref(localStorage.getItem('role') || '')
  const mustChangePassword = ref(localStorage.getItem('must_change_password') === 'true')
  const mustEnrollMfa = ref(localStorage.getItem('must_enroll_mfa') === 'true')
  const mfaEnabled = ref(localStorage.getItem('mfa_enabled') === 'true')
  const features = ref<string[]>(readFeaturesFromStorage())

  // MFA 中间态：login 第一步返回需要二次验证时由此 store 持有
  const pendingMfa = ref<{
    mfaToken: string
    username: string
    role: string
    methods: string[]
  } | null>(null)

  const isLoggedIn = computed(() => !!token.value)
  const isAdmin = computed(() => role.value === 'admin')
  const isTeacher = computed(() => role.value === 'teacher')

  function hasFeature(key: string): boolean {
    if (isAdmin.value) return true
    return features.value.includes(key)
  }

  function hasAnyFeature(...keys: string[]): boolean {
    if (isAdmin.value) return true
    return keys.some((k) => features.value.includes(k))
  }

  function _persistFromLoginResponse(res: LoginResponse) {
    invalidateSession()
    token.value = res.token
    localStorage.setItem('token', res.token)
    if (res.trusted_device_token) {
      localStorage.setItem(TRUSTED_DEVICE_KEY, res.trusted_device_token)
    }
  }

  async function login(user: string, password: string) {
    // 上次"信任此设备"留存的 token：每次登录顺手带上，命中可跳 MFA
    const attempt = ++loginAttempt, session = sessionGeneration.value
    const trustToken = localStorage.getItem(TRUSTED_DEVICE_KEY) || ''
    const res = await apiLogin(user, password, trustToken)

    if (attempt !== loginAttempt || session !== sessionGeneration.value) return res
    if (res.mfa_required) {
      pendingMfa.value = {
        mfaToken: res.mfa_token || '',
        username: res.username || user,
        role: res.role || '',
        methods: res.mfa_methods || ['totp', 'backup_code']
      }
      return res
    }

    if (res.ok && res.token) {
      _persistFromLoginResponse(res)
      pendingMfa.value = null
      await refreshProfile()
    }
    return res
  }

  async function completeMfa(args: { code?: string; backupCode?: string; trustThisDevice?: boolean }) {
    if (!pendingMfa.value) throw new Error('当前不在 MFA 验证流程中')
    const attempt = ++loginAttempt, session = sessionGeneration.value
    const res = await apiMfaVerify({
      mfa_token: pendingMfa.value.mfaToken,
      code: args.code,
      backup_code: args.backupCode,
      trust_this_device: !!args.trustThisDevice
    })
    if (attempt !== loginAttempt || session !== sessionGeneration.value) return res
    if (res.ok && res.token) {
      _persistFromLoginResponse(res)
      pendingMfa.value = null
      await refreshProfile()
    }
    return res
  }

  async function loginWithPasskey(trustThisDevice = false): Promise<LoginResponse> {
    const attempt = ++loginAttempt, session = sessionGeneration.value
    const stale = () => attempt !== loginAttempt || session !== sessionGeneration.value
    const optResp = await passkeyLoginOptions()
    if (stale()) throw new Error('登录已取消')
    const cred = await getPasskey(optResp.options)
    if (stale()) throw new Error('登录已取消')
    const res = await passkeyLoginVerify(cred, trustThisDevice)
    if (stale()) return res
    if (res.ok && res.token) {
      _persistFromLoginResponse(res)
      pendingMfa.value = null
      await refreshProfile()
    }
    return res
  }

  async function refreshProfile() {
    if (!token.value) {
      profileGuard.invalidate()
      username.value = ''
      role.value = ''
      mustChangePassword.value = false
      mustEnrollMfa.value = false
      mfaEnabled.value = false
      features.value = []
      localStorage.removeItem('username')
      localStorage.removeItem('role')
      localStorage.removeItem('must_change_password')
      localStorage.removeItem('must_enroll_mfa')
      localStorage.removeItem('mfa_enabled')
      localStorage.removeItem('features')
      return
    }

    const reqToken = profileGuard.next()
    const session = sessionGeneration.value, accessToken = token.value
    const profile = await apiMe()
    if (!profileGuard.isCurrent(reqToken) || session !== sessionGeneration.value || accessToken !== token.value) return
    username.value = profile.username || ''
    role.value = profile.role || ''
    mustChangePassword.value = !!profile.must_change_password
    mustEnrollMfa.value = !!profile.must_enroll_mfa
    mfaEnabled.value = !!profile.mfa_enabled
    features.value = Array.isArray(profile.features) ? profile.features : []
    localStorage.setItem('username', username.value)
    localStorage.setItem('role', role.value)
    localStorage.setItem('must_change_password', String(mustChangePassword.value))
    localStorage.setItem('must_enroll_mfa', String(mustEnrollMfa.value))
    localStorage.setItem('mfa_enabled', String(mfaEnabled.value))
    localStorage.setItem('features', JSON.stringify(features.value))
  }

  async function restoreSession() {
    if (!token.value) return
    const session = sessionGeneration.value, accessToken = token.value
    try {
      await refreshProfile()
    } catch (error) {
      if (session !== sessionGeneration.value || accessToken !== token.value) return
      console.warn('restore session failed', error)
      logout()
    }
  }

  function logout() {
    invalidateSession()
    // 主动告知后端吊销当前会话；忽略失败（token 可能已过期）
    if (token.value) {
      api.post('/auth/logout', {}, { headers: { Authorization: 'Bearer ' + token.value }, skipErrorToast: true }).catch(() => {
        /* noop */
      })
    }
    token.value = ''
    username.value = ''
    role.value = ''
    mustChangePassword.value = false
    mustEnrollMfa.value = false
    mfaEnabled.value = false
    features.value = []
    pendingMfa.value = null
    localStorage.removeItem('token')
    localStorage.removeItem('username')
    localStorage.removeItem('role')
    localStorage.removeItem('must_change_password')
    localStorage.removeItem('must_enroll_mfa')
    localStorage.removeItem('mfa_enabled')
    localStorage.removeItem('features')

    import('@/stores/tabs').then(({ useTabStore }) => {
      useTabStore().reset()
    })
    useLicenseStore().reset()
  }

  function cancelMfa() {
    loginAttempt++
    pendingMfa.value = null
  }

  return {
    token,
    sessionGeneration,
    username,
    role,
    mustChangePassword,
    mustEnrollMfa,
    mfaEnabled,
    features,
    pendingMfa,
    isLoggedIn,
    isAdmin,
    isTeacher,
    hasFeature,
    hasAnyFeature,
    login,
    completeMfa,
    loginWithPasskey,
    refreshProfile,
    restoreSession,
    logout,
    cancelMfa
  }
})

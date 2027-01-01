<template>
  <div class="login-page">
    <div class="login-main">
      <div class="login-card">
      <div class="login-header">
        <BrandLogo :size="52" class="login-brand-logo" />
        <h1>拟端电子教室</h1>
        <p class="edition-badge">社区版</p>
        <p v-if="stepHint">{{ stepHint }}</p>
      </div>

      <!-- 第一步：账号密码 -->
      <el-form
        v-if="step === 'password'"
        ref="formRef"
        :model="form"
        :rules="rules"
        @submit.prevent="handleLogin"
      >
        <el-form-item prop="username">
          <el-input
            v-model="form.username"
            placeholder="用户名"
            :prefix-icon="User"
            size="large"
            autocomplete="username"
          />
        </el-form-item>

        <el-form-item prop="password">
          <el-input
            v-model="form.password"
            type="password"
            placeholder="密码"
            :prefix-icon="Lock"
            size="large"
            show-password
            autocomplete="current-password"
          />
        </el-form-item>

        <el-form-item>
          <el-button
            type="primary"
            size="large"
            :loading="loading"
            native-type="submit"
            style="width: 100%"
          >
            登录
          </el-button>
        </el-form-item>

        <el-form-item>
          <el-button
            v-if="passkeySupported"
            size="large"
            :icon="Key"
            :loading="passkeyLoading"
            style="width: 100%"
            @click="handlePasskeyLogin"
          >
            使用通行密钥登录
          </el-button>
        </el-form-item>
      </el-form>

      <!-- 第二步：MFA -->
      <el-form
        v-else
        ref="mfaFormRef"
        :model="mfaForm"
        :rules="mfaRules"
        @submit.prevent="handleMfaSubmit"
      >
        <div class="mfa-tab-bar">
          <span
            class="mfa-tab"
            :class="{ active: mfaForm.method === 'totp' }"
            @click="mfaForm.method = 'totp'"
          >动态口令</span>
          <span
            class="mfa-tab"
            :class="{ active: mfaForm.method === 'backup' }"
            @click="mfaForm.method = 'backup'"
          >备份码</span>
        </div>

        <el-form-item v-if="mfaForm.method === 'totp'" prop="code">
          <el-input
            v-model="mfaForm.code"
            placeholder="6 位动态口令"
            :prefix-icon="Cellphone"
            size="large"
            maxlength="6"
            autocomplete="one-time-code"
            inputmode="numeric"
          />
        </el-form-item>

        <el-form-item v-else prop="backupCode">
          <el-input
            v-model="mfaForm.backupCode"
            placeholder="备份码（如 XXXX-XXXX）"
            :prefix-icon="Document"
            size="large"
            maxlength="16"
          />
        </el-form-item>

        <el-form-item>
          <el-checkbox v-model="mfaForm.trust">在此浏览器信任 30 天（下次免 MFA）</el-checkbox>
        </el-form-item>

        <el-form-item>
          <el-button
            type="primary"
            size="large"
            :loading="loading"
            native-type="submit"
            style="width: 100%"
          >
            验证并登录
          </el-button>
        </el-form-item>

        <el-form-item>
          <el-button text @click="cancelMfa" style="width: 100%">返回输入密码</el-button>
        </el-form-item>
      </el-form>

      <div class="login-footer">
        <p v-if="step === 'password'">开源社区版（AGPL-3.0）</p>
        <p v-else>请打开身份验证 App（Microsoft Authenticator / Google Authenticator 等）查看 6 位口令</p>
      </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { User, Lock, Key, Cellphone, Document } from '@element-plus/icons-vue'
import BrandLogo from '@/components/common/BrandLogo.vue'
import { extractApiErrorMessage, isApiErrorNotified } from '@/api/error'
import { isPasskeySupported } from '@/utils/webauthn'

const router = useRouter()
const authStore = useAuthStore()

const step = computed<'password' | 'mfa'>(() => (authStore.pendingMfa ? 'mfa' : 'password'))
const stepHint = computed(() =>
  step.value === 'password' ? '' : `继续登录 ${authStore.pendingMfa?.username || ''}`
)

const formRef = ref<FormInstance>()
const mfaFormRef = ref<FormInstance>()
const loading = ref(false)
const passkeyLoading = ref(false)
const passkeySupported = ref(false)

const form = reactive({ username: '', password: '' })
const mfaForm = reactive<{
  method: 'totp' | 'backup'
  code: string
  backupCode: string
  trust: boolean
}>({
  method: 'totp',
  code: '',
  backupCode: '',
  trust: false
})

const rules: FormRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }]
}

const mfaRules: FormRules = {
  code: [
    { required: true, message: '请输入动态口令', trigger: 'blur' },
    { pattern: /^\d{6}$/, message: '动态口令为 6 位数字', trigger: 'blur' }
  ],
  backupCode: [
    { required: true, message: '请输入备份码', trigger: 'blur' },
    { min: 6, message: '备份码格式不正确', trigger: 'blur' }
  ]
}

onMounted(() => {
  passkeySupported.value = isPasskeySupported()
})

// 方法切换时清除校验状态，避免 v-if 摘除 DOM 后残留 error 显示
watch(() => mfaForm.method, () => {
  mfaFormRef.value?.clearValidate()
})

function routeAfterLogin(res: { must_change_password?: boolean; password_change_reason?: string | null }) {
  if (res.must_change_password) {
    ElMessage.warning((res.password_change_reason || '检测到当前使用初始密码') + '，请先修改密码')
    router.push('/settings')
  } else {
    // 动态口令（TOTP）改为完全可选：即便服务端返回 must_enroll_mfa 也不再强制跳转绑定，
    // 用户可自行在「账号安全」里自愿启用。
    router.push('/dashboard')
  }
}

async function handleLogin() {
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid) return
  loading.value = true
  try {
    const res = await authStore.login(form.username, form.password)
    if (res.mfa_required) {
      ElMessage.info('请输入动态口令完成登录')
      return
    }
    if (res.ok && res.token) {
      ElMessage.success('登录成功')
      routeAfterLogin(res)
    } else {
      ElMessage.error('用户名或密码错误')
    }
  } catch (e: unknown) {
    if (!isApiErrorNotified(e)) {
      ElMessage.error(extractApiErrorMessage(e, '登录失败'))
    }
  } finally {
    loading.value = false
  }
}

async function handleMfaSubmit() {
  const valid = await mfaFormRef.value?.validate().catch(() => false)
  if (!valid) return
  const isTotp = mfaForm.method === 'totp'
  const code = isTotp ? mfaForm.code.trim() : ''
  const backup = !isTotp ? mfaForm.backupCode.trim() : ''
  loading.value = true
  try {
    const res = await authStore.completeMfa({
      code: code || undefined,
      backupCode: backup || undefined,
      trustThisDevice: mfaForm.trust
    })
    if (res.ok && res.token) {
      ElMessage.success('登录成功')
      routeAfterLogin(res)
    }
  } catch (e: unknown) {
    if (!isApiErrorNotified(e)) {
      ElMessage.error(extractApiErrorMessage(e, '验证失败'))
    }
  } finally {
    loading.value = false
  }
}

function cancelMfa() {
  authStore.cancelMfa()
  mfaForm.code = ''
  mfaForm.backupCode = ''
}

async function handlePasskeyLogin() {
  if (!passkeySupported.value) {
    ElMessage.warning('当前浏览器不支持通行密钥')
    return
  }
  passkeyLoading.value = true
  try {
    const res = await authStore.loginWithPasskey(false)
    if (res.ok && res.token) {
      ElMessage.success('登录成功')
      routeAfterLogin(res)
    }
  } catch (e: unknown) {
    if (!isApiErrorNotified(e)) {
      const msg = (e as any)?.message || extractApiErrorMessage(e, '通行密钥登录失败')
      ElMessage.error(msg)
    }
  } finally {
    passkeyLoading.value = false
  }
}
</script>

<style scoped lang="scss">
.edition-badge {
  color: var(--accent);
  font-size: 13px;
  margin-bottom: 4px;
}
.login-page {
  min-height: 100vh;
  min-height: 100dvh;
  padding: 16px 0 0;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  align-items: center;
  background: radial-gradient(ellipse at top, #1a2233, #0e121a);
}

.login-main {
  flex: 1;
  width: 100%;
  padding-bottom: 16px;
  box-sizing: border-box;
  display: flex;
  align-items: center;
  justify-content: center;
}

.login-card {
  width: 380px;
  padding: 40px;
  background: var(--bg-panel);
  border: 1px solid var(--border-color);
  border-radius: 16px;
}

.login-header {
  text-align: center;
  margin-bottom: 30px;

  .el-icon {
    color: var(--accent);
    margin-bottom: 16px;
  }

  h1 {
    font-size: 24px;
    font-weight: 600;
    color: var(--text-primary);
    margin-bottom: 8px;
  }

  p {
    color: var(--text-muted);
    font-size: 14px;
  }
}

.mfa-tab-bar {
  display: flex;
  gap: 16px;
  margin-bottom: 14px;
  border-bottom: 1px solid var(--border-color);
  padding-bottom: 6px;

  .mfa-tab {
    cursor: pointer;
    color: var(--text-muted);
    font-size: 14px;
    padding: 4px 0;
    transition: color 0.15s;

    &.active {
      color: var(--accent);
      border-bottom: 2px solid var(--accent);
    }

    &:hover {
      color: var(--text-primary);
    }
  }
}

.login-footer {
  text-align: center;
  margin-top: 20px;

  p {
    color: var(--text-muted);
    font-size: 12px;
  }
}

@media (max-width: 900px) {
  .login-card {
    width: calc(100vw - 32px);
    max-width: 380px;
    padding: 28px 20px;
  }

  .login-header h1 {
    font-size: 20px;
  }
}
</style>

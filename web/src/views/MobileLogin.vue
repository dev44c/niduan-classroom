<template>
  <div class="m-login-page">
    <div class="m-login-main">
      <div class="m-login-card">
        <template v-if="state === 'loading'">
          <UiSpinner class="m-icon" :size="48" />
          <p class="m-title">正在验证扫码凭证...</p>
          <p class="m-sub">即将跳转到目标页面</p>
        </template>
        <template v-else-if="state === 'error'">
          <el-icon class="m-icon error" :size="48"><WarningFilled /></el-icon>
          <p class="m-title">扫码登录失败</p>
          <p class="m-sub">{{ errorMsg }}</p>
          <UiButton variant="primary" style="width: 100%" @click="goLogin">
            前往登录页
          </UiButton>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { exchangeMobileTicket } from '@/api/auth'
import { WarningFilled } from '@element-plus/icons-vue'
import { UiButton, UiSpinner } from '@/components/ui'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const state = ref<'loading' | 'error'>('loading')
const errorMsg = ref('')

function sanitizeNext(raw: string): string {
  // 仅允许同源相对路径,防 open redirect
  if (!raw || !raw.startsWith('/') || raw.startsWith('//')) return '/dashboard'
  return raw
}

function goLogin() {
  router.replace({ path: '/login', query: { redirect: sanitizeNext(String(route.query.next || '')) } })
}

onMounted(async () => {
  const ticket = String(route.query.t || '').trim()
  const next = sanitizeNext(String(route.query.next || ''))
  if (!ticket) {
    state.value = 'error'
    errorMsg.value = '二维码无效:缺少凭证参数'
    return
  }
  try {
    const res = await exchangeMobileTicket(ticket)
    if (!res?.ok || !res.token) throw new Error('exchange failed')
    authStore.token = res.token
    localStorage.setItem('token', res.token)
    await authStore.refreshProfile()
    await router.replace(next)
  } catch (e: any) {
    state.value = 'error'
    errorMsg.value = e?.response?.data?.detail || e?.message || '请回到桌面端重新生成二维码'
  }
})
</script>

<style scoped lang="scss">
.m-login-page {
  min-height: 100vh;
  min-height: 100dvh;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 24px 24px 0;
  background: var(--bg-dark);
}

.m-login-main {
  flex: 1;
  width: 100%;
  padding-bottom: 24px;
  box-sizing: border-box;
  display: flex;
  align-items: center;
  justify-content: center;
}

.m-login-card {
  width: 100%;
  max-width: 360px;
  background: var(--bg-panel);
  border-radius: 12px;
  padding: 32px 24px;
  box-shadow: 0 4px 20px rgba(0, 0, 0, 0.08);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
}

.m-icon {
  color: var(--accent, #4cc9f0);

  &.error {
    color: var(--danger, #ff5d5d);
  }
}

.m-title {
  font-size: 16px;
  font-weight: 600;
  color: var(--text-primary, #222);
  margin: 4px 0 0;
}

.m-sub {
  font-size: 13px;
  color: var(--text-muted, #909399);
  margin: 0 0 12px;
  text-align: center;
}
</style>

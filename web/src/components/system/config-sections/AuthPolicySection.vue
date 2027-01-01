<template>
  <div class="auth-policy-section">
    <el-skeleton v-if="loading" :rows="10" animated />
    <template v-else>
      <!-- 基础策略 -->
      <el-card shadow="never" class="cfg-group">
        <template #header><span>基础策略</span></template>
        <el-form label-width="180px">
          <el-form-item label="令牌有效期(小时)">
            <el-input-number v-model="form.token_expire_hours" :min="1" :max="8760" />
          </el-form-item>
          <el-form-item label="最小密码长度">
            <el-input-number v-model="form.min_password_length" :min="4" :max="128" />
          </el-form-item>
          <el-form-item label="默认密码强制改密">
            <el-switch v-model="form.force_password_change_on_default" />
            <span class="cfg-hint">首次以默认密码登录时强制改密</span>
          </el-form-item>
        </el-form>
      </el-card>

      <!-- MFA -->
      <el-card shadow="never" class="cfg-group">
        <template #header><span>多因素认证 (mfa)</span></template>
        <el-form label-width="180px">
          <el-form-item label="启用 MFA">
            <el-switch v-model="form.mfa.enabled" />
          </el-form-item>
          <el-form-item label="启用 TOTP">
            <el-switch v-model="form.mfa.totp_enabled" />
          </el-form-item>
          <el-form-item label="强制 TOTP 的角色">
            <el-select
              v-model="form.mfa.totp_required_for_role"
              multiple
              placeholder="选择需强制绑定 TOTP 的角色"
              style="width: 320px"
            >
              <el-option v-for="r in KNOWN_ROLES" :key="r" :label="r" :value="r" />
            </el-select>
          </el-form-item>
          <el-form-item label="备用码数量">
            <el-input-number v-model="form.mfa.backup_code_count" :min="1" :max="50" />
          </el-form-item>
          <el-form-item label="TOTP 容错窗口">
            <el-input-number v-model="form.mfa.totp_window" :min="0" :max="10" />
            <span class="cfg-hint">前后各允许 N 个时间步</span>
          </el-form-item>
          <el-form-item label="MFA 令牌有效期(秒)">
            <el-input-number v-model="form.mfa.mfa_token_ttl_sec" :min="30" :max="3600" :step="30" />
          </el-form-item>
        </el-form>
      </el-card>

      <!-- WebAuthn / Passkey -->
      <el-card shadow="never" class="cfg-group">
        <template #header><span>Passkey / WebAuthn (webauthn)</span></template>
        <el-form label-width="180px">
          <el-form-item label="启用 Passkey">
            <el-switch v-model="form.webauthn.enabled" />
          </el-form-item>
          <el-form-item label="RP ID">
            <el-input v-model="form.webauthn.rp_id" style="width: 320px" placeholder="须与浏览器主机名一致" />
          </el-form-item>
          <el-form-item label="RP 名称">
            <el-input v-model="form.webauthn.rp_name" style="width: 320px" />
          </el-form-item>
          <el-form-item label="允许的 Origin">
            <el-select
              v-model="form.webauthn.allowed_origins"
              multiple
              filterable
              allow-create
              default-first-option
              placeholder="输入完整 Origin 回车添加，如 https://host:port"
              style="width: 100%; max-width: 520px"
            />
          </el-form-item>
          <el-form-item label="要求用户验证">
            <el-switch v-model="form.webauthn.require_user_verification" />
          </el-form-item>
          <el-form-item label="挑战有效期(秒)">
            <el-input-number v-model="form.webauthn.challenge_ttl_sec" :min="30" :max="3600" :step="30" />
          </el-form-item>
        </el-form>
      </el-card>

      <!-- 登录锁定 -->
      <el-card shadow="never" class="cfg-group">
        <template #header><span>登录锁定 (lockout)</span></template>
        <el-form label-width="180px">
          <el-form-item label="启用锁定">
            <el-switch v-model="form.lockout.enabled" />
          </el-form-item>
          <el-form-item label="用户最大失败次数">
            <el-input-number v-model="form.lockout.user_max_failures" :min="1" :max="1000" />
          </el-form-item>
          <el-form-item label="用户统计窗口(分钟)">
            <el-input-number v-model="form.lockout.user_window_minutes" :min="1" :max="10080" />
          </el-form-item>
          <el-form-item label="用户锁定时长(分钟)">
            <el-input-number v-model="form.lockout.user_lockout_minutes" :min="1" :max="10080" />
          </el-form-item>
          <el-form-item label="IP 最大失败次数">
            <el-input-number v-model="form.lockout.ip_max_failures" :min="1" :max="100000" />
          </el-form-item>
          <el-form-item label="IP 统计窗口(分钟)">
            <el-input-number v-model="form.lockout.ip_window_minutes" :min="1" :max="10080" />
          </el-form-item>
          <el-form-item label="IP 封禁时长(分钟)">
            <el-input-number v-model="form.lockout.ip_block_minutes" :min="1" :max="10080" />
          </el-form-item>
          <el-form-item label="失败记录保留(天)">
            <el-input-number v-model="form.lockout.retention_days" :min="0" :max="3650" />
          </el-form-item>
        </el-form>
      </el-card>

      <!-- 会话 -->
      <el-card shadow="never" class="cfg-group">
        <template #header><span>会话 (session)</span></template>
        <el-form label-width="180px">
          <el-form-item label="启用 JTI 吊销">
            <el-switch v-model="form.session.jti_enabled" />
            <span class="cfg-hint">吊销缓存启动时加载，改后建议重启服务</span>
          </el-form-item>
          <el-form-item label="受信设备天数">
            <el-input-number v-model="form.session.trusted_device_days" :min="1" :max="3650" />
          </el-form-item>
          <el-form-item label="每用户最大会话数">
            <el-input-number v-model="form.session.max_sessions_per_user" :min="0" :max="10000" />
            <span class="cfg-hint">0 = 不限</span>
          </el-form-item>
        </el-form>
      </el-card>

      <div class="save-bar">
        <el-button type="primary" :loading="saving" @click="save">保存认证策略</el-button>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { reactive, ref, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import { getAuthPolicyCfg, setAuthPolicyCfg, type AuthPolicyCfgResponse } from '@/api/system'

const KNOWN_ROLES = ['admin', 'teacher']

function errMsg(e: any, fallback: string): string {
  return e?.response?.data?.detail || e?.message || fallback
}

const loading = ref(false)
const saving = ref(false)

const form = reactive({
  token_expire_hours: 24,
  min_password_length: 8,
  force_password_change_on_default: true,
  mfa: {
    enabled: false,
    totp_enabled: false,
    totp_required_for_role: [] as string[],
    backup_code_count: 10,
    totp_window: 1,
    mfa_token_ttl_sec: 300,
  },
  webauthn: {
    enabled: false,
    rp_id: '',
    rp_name: '',
    allowed_origins: [] as string[],
    require_user_verification: false,
    challenge_ttl_sec: 300,
  },
  lockout: {
    enabled: true,
    user_max_failures: 5,
    user_window_minutes: 15,
    user_lockout_minutes: 15,
    ip_max_failures: 20,
    ip_window_minutes: 15,
    ip_block_minutes: 30,
    retention_days: 30,
  },
  session: {
    jti_enabled: false,
    trusted_device_days: 30,
    max_sessions_per_user: 0,
  },
})

function applyResponse(r: AuthPolicyCfgResponse) {
  form.token_expire_hours = r.token_expire_hours
  form.min_password_length = r.min_password_length
  form.force_password_change_on_default = r.force_password_change_on_default
  form.mfa.enabled = r.mfa.enabled
  form.mfa.totp_enabled = r.mfa.totp_enabled
  form.mfa.totp_required_for_role = [...(r.mfa.totp_required_for_role || [])]
  form.mfa.backup_code_count = r.mfa.backup_code_count
  form.mfa.totp_window = r.mfa.totp_window
  form.mfa.mfa_token_ttl_sec = r.mfa.mfa_token_ttl_sec
  form.webauthn.enabled = r.webauthn.enabled
  form.webauthn.rp_id = r.webauthn.rp_id
  form.webauthn.rp_name = r.webauthn.rp_name
  form.webauthn.allowed_origins = [...(r.webauthn.allowed_origins || [])]
  form.webauthn.require_user_verification = r.webauthn.require_user_verification
  form.webauthn.challenge_ttl_sec = r.webauthn.challenge_ttl_sec
  form.lockout.enabled = r.lockout.enabled
  form.lockout.user_max_failures = r.lockout.user_max_failures
  form.lockout.user_window_minutes = r.lockout.user_window_minutes
  form.lockout.user_lockout_minutes = r.lockout.user_lockout_minutes
  form.lockout.ip_max_failures = r.lockout.ip_max_failures
  form.lockout.ip_window_minutes = r.lockout.ip_window_minutes
  form.lockout.ip_block_minutes = r.lockout.ip_block_minutes
  form.lockout.retention_days = r.lockout.retention_days
  form.session.jti_enabled = r.session.jti_enabled
  form.session.trusted_device_days = r.session.trusted_device_days
  form.session.max_sessions_per_user = r.session.max_sessions_per_user
}

async function load() {
  loading.value = true
  try {
    applyResponse(await getAuthPolicyCfg())
  } catch (e: any) {
    ElMessage.error(errMsg(e, '加载认证策略失败'))
  } finally {
    loading.value = false
  }
}

async function save() {
  saving.value = true
  try {
    const payload = {
      token_expire_hours: form.token_expire_hours,
      min_password_length: form.min_password_length,
      force_password_change_on_default: form.force_password_change_on_default,
      mfa: { ...form.mfa, totp_required_for_role: [...form.mfa.totp_required_for_role] },
      webauthn: { ...form.webauthn, allowed_origins: [...form.webauthn.allowed_origins] },
      lockout: { ...form.lockout },
      session: { ...form.session },
    }
    applyResponse(await setAuthPolicyCfg(payload))
    ElMessage.success('认证策略已保存')
  } catch (e: any) {
    ElMessage.error(errMsg(e, '保存失败'))
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.auth-policy-section {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.cfg-group :deep(.el-card__header) {
  font-weight: 600;
}

.cfg-hint {
  margin-left: 8px;
  color: var(--text-secondary);
  font-size: 12px;
}

.save-bar {
  position: sticky;
  bottom: 0;
  padding: 8px 0;
  background: var(--el-bg-color, #fff);
}
</style>

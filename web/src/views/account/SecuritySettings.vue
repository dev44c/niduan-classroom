<template>
  <div class="security-settings">
    <UiPageHeader title="账号安全" summary="管理登录方式：动态口令、通行密钥、活跃会话与可信设备。" />

    <!-- 动态口令 -->
    <UiCard class="card">
      <template #header>
        <div class="card-hd" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;width:100%">
          <div style="display:flex;align-items:center;gap:6px">
            <el-icon><Cellphone /></el-icon>
            <span class="card-title">动态口令 (TOTP)</span>
          </div>
          <el-tag v-if="totp.enabled" type="success" size="small">已启用</el-tag>
          <el-tag v-else type="info" size="small">未启用</el-tag>
        </div>
      </template>

      <div v-if="totp.enabled">
        <p>
          已于 <strong>{{ totp.enrolled_at || '—' }}</strong> 完成绑定。
          <span v-if="totp.last_used_at"> 最近使用：{{ totp.last_used_at }}</span>
        </p>
        <p>
          剩余备份码：<strong>{{ totp.backup_codes_remaining }}</strong> 个。
          <UiButton variant="text" @click="onRegenBackup">重新生成备份码</UiButton>
        </p>
        <UiButton variant="danger" @click="showDisableDialog = true">解绑动态口令</UiButton>
      </div>
      <div v-else>
        <p v-if="totp.required_by_role" class="warn-text">
          ⚠ 当前角色（{{ auth.role }}）要求启用动态口令，请尽快完成绑定。
        </p>
        <p>使用 Microsoft Authenticator / Google Authenticator 等 App 扫码绑定，每次登录额外输入 6 位口令。</p>
        <UiButton variant="primary" @click="startEnroll">开始绑定</UiButton>
      </div>
    </UiCard>

    <!-- 通行密钥 -->
    <UiCard class="card">
      <template #header>
        <div class="card-hd" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;width:100%">
          <div style="display:flex;align-items:center;gap:6px">
            <el-icon><Key /></el-icon>
            <span class="card-title">通行密钥 (Passkey)</span>
          </div>
          <el-tag v-if="passkeys.length > 0" type="success" size="small">{{ passkeys.length }} 个已绑定</el-tag>
          <el-tag v-else type="info" size="small">未绑定</el-tag>
        </div>
      </template>

      <p v-if="!passkeySupported" class="warn-text">⚠ 当前浏览器或环境不支持通行密钥（要求 HTTPS / localhost）。</p>
      <p v-else>使用 Windows Hello、Touch ID、指纹、安全钥匙等本机认证器，无需密码即可登录。</p>

      <el-table v-if="passkeys.length > 0" :data="passkeys" size="small" class="passkey-table">
        <el-table-column prop="nickname" label="名称">
          <template #default="{ row }">
            <span @dblclick="renamePasskeyInline(row)">{{ row.nickname }}</span>
            <UiButton variant="text" @click="renamePasskeyInline(row)">改名</UiButton>
          </template>
        </el-table-column>
        <el-table-column v-if="!isMobile" label="传输" width="120">
          <template #default="{ row }">{{ (row.transports || []).join(', ') || '—' }}</template>
        </el-table-column>
        <el-table-column v-if="!isMobile" prop="created_at" label="创建时间" width="160" />
        <el-table-column v-if="!isMobile" prop="last_used_at" label="上次使用" width="160">
          <template #default="{ row }">{{ row.last_used_at || '—' }}</template>
        </el-table-column>
        <el-table-column label="操作" :width="isMobile ? 70 : 100">
          <template #default="{ row }">
            <UiButton variant="text" style="color:var(--bad)" @click="deletePasskey(row)">删除</UiButton>
          </template>
        </el-table-column>
      </el-table>

      <div style="margin-top: 12px">
        <UiButton variant="primary" :disabled="!passkeySupported" @click="enrollPasskey">绑定新通行密钥</UiButton>
      </div>
    </UiCard>

    <!-- 活跃会话 -->
    <UiCard class="card">
      <template #header>
        <div class="card-hd" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;width:100%">
          <div style="display:flex;align-items:center;gap:6px">
            <el-icon><Monitor /></el-icon>
            <span class="card-title">活跃会话</span>
          </div>
          <UiButton variant="text" @click="loadSessions">刷新</UiButton>
        </div>
      </template>
      <el-table :data="sessions" size="small">
        <el-table-column label="设备" min-width="160">
          <template #default="{ row }">
            <div :title="row.user_agent">{{ summarizeUA(row.user_agent) }}</div>
            <div v-if="row.is_current" style="font-size: 12px; color: var(--accent)">— 当前会话</div>
            <div v-if="isMobile" class="mobile-sub">{{ row.client_ip }} · {{ row.last_seen }}</div>
          </template>
        </el-table-column>
        <el-table-column v-if="!isMobile" prop="client_ip" label="IP" width="140" />
        <el-table-column v-if="!isMobile" prop="last_seen" label="最近活动" width="160" />
        <el-table-column v-if="!isMobile" prop="expires_at" label="过期时间" width="160" />
        <el-table-column label="操作" :width="isMobile ? 70 : 110">
          <template #default="{ row }">
            <UiButton
              variant="text"
              style="color:var(--bad)"
              :disabled="row.is_current"
              @click="revokeSessionRow(row)"
            >注销</UiButton>
          </template>
        </el-table-column>
      </el-table>
    </UiCard>

    <!-- 可信设备 -->
    <UiCard class="card">
      <template #header>
        <div class="card-hd" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;width:100%">
          <div style="display:flex;align-items:center;gap:6px">
            <el-icon><Stopwatch /></el-icon>
            <span class="card-title">可信设备（30 天免 MFA）</span>
          </div>
          <UiButton variant="text" @click="loadTrustedDevices">刷新</UiButton>
        </div>
      </template>
      <el-table :data="trustedDevices" size="small">
        <el-table-column label="设备" min-width="180">
          <template #default="{ row }">
            <div :title="row.user_agent">{{ summarizeUA(row.user_agent) }}</div>
            <div v-if="isMobile" class="mobile-sub">{{ row.client_ip }} · 至 {{ row.expires_at }}</div>
          </template>
        </el-table-column>
        <el-table-column v-if="!isMobile" prop="client_ip" label="IP" width="140" />
        <el-table-column v-if="!isMobile" prop="created_at" label="信任开始" width="160" />
        <el-table-column v-if="!isMobile" prop="expires_at" label="到期时间" width="160" />
        <el-table-column label="操作" :width="isMobile ? 70 : 100">
          <template #default="{ row }">
            <UiButton variant="text" style="color:var(--bad)" @click="revokeTrustedDeviceRow(row)">删除</UiButton>
          </template>
        </el-table-column>
      </el-table>
    </UiCard>

    <!-- 绑定 TOTP 对话框 -->
    <el-dialog v-model="enrollDialog" title="绑定动态口令" width="480" :close-on-click-modal="false">
      <div v-if="enroll.qrDataUrl" style="text-align: center">
        <p>用身份验证 App 扫描下方二维码：</p>
        <img :src="enroll.qrDataUrl" style="width: 220px; height: 220px" alt="otpauth QR" />
        <p style="margin-top: 12px">无法扫码？请手动输入密钥：</p>
        <div class="secret-display">{{ enroll.secret }}</div>
      </div>
      <el-divider />
      <p>请输入 App 显示的 6 位动态口令以完成绑定：</p>
      <el-input v-model="enroll.code" maxlength="6" placeholder="6 位数字" inputmode="numeric" />
      <template #footer>
        <el-button @click="enrollDialog = false">取消</el-button>
        <el-button type="primary" :loading="enroll.loading" @click="confirmEnroll">确认绑定</el-button>
      </template>
    </el-dialog>

    <!-- 备份码展示对话框 -->
    <el-dialog v-model="backupDialog" title="备份码（仅本次可见）" width="420" :close-on-click-modal="false" :close-on-press-escape="false">
      <p class="warn-text">⚠ 请立即复制并妥善保管。这些备份码是丢失手机时唯一的找回手段，关闭后将无法再次查看。</p>
      <div class="backup-codes">
        <span v-for="c in backupCodes" :key="c">{{ c }}</span>
      </div>
      <template #footer>
        <el-button type="primary" @click="copyBackupCodes">复制全部</el-button>
        <el-button @click="backupDialog = false">我已保存</el-button>
      </template>
    </el-dialog>

    <!-- 解绑 TOTP 对话框 -->
    <el-dialog v-model="showDisableDialog" title="解绑动态口令" width="420">
      <p>解绑需重新验证密码 + 当前动态口令（或备份码）。</p>
      <el-form :model="disableForm" label-width="80px">
        <el-form-item label="当前密码">
          <el-input v-model="disableForm.password" type="password" show-password />
        </el-form-item>
        <el-form-item label="动态口令">
          <el-input v-model="disableForm.code" maxlength="6" placeholder="6 位数字（与备份码二选一）" />
        </el-form-item>
        <el-form-item label="备份码">
          <el-input v-model="disableForm.backup" placeholder="XXXX-XXXX" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showDisableDialog = false">取消</el-button>
        <el-button type="danger" :loading="disableLoading" @click="confirmDisable">确认解绑</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import {
  ElMessage,
  ElMessageBox
} from 'element-plus'
import { Cellphone, Key, Monitor, Stopwatch } from '@element-plus/icons-vue'
import QRCode from 'qrcode'
import {
  totpStatus,
  totpEnroll,
  totpConfirm,
  totpDisable,
  regenerateBackupCodes,
  passkeyList,
  passkeyRegisterOptions,
  passkeyRegisterVerify,
  passkeyDelete,
  passkeyRename,
  listSessions,
  revokeSession,
  listTrustedDevices,
  revokeTrustedDevice,
  type PasskeyInfo,
  type SessionItem,
  type TrustedDeviceItem,
  type TotpStatus
} from '@/api/auth'
import { useAuthStore } from '@/stores/auth'
import { isPasskeySupported, createPasskey } from '@/utils/webauthn'
import { extractApiErrorMessage } from '@/api/error'
import { useIsMobile } from '@/utils/responsive'
import { createLatestRequest } from '@/utils/latestRequest'
import UiCard from '@/components/ui/UiCard.vue'
import UiButton from '@/components/ui/UiButton.vue'
import UiPageHeader from '@/components/ui/UiPageHeader.vue'

const isMobile = useIsMobile(900)
const auth = useAuthStore()
const passkeySupported = ref(false)

const totp = ref<TotpStatus>({
  bound: false,
  enabled: false,
  enrolled_at: '',
  last_used_at: '',
  backup_codes_remaining: 0,
  required_by_role: false,
  mfa_globally_enabled: true
})

const passkeys = ref<PasskeyInfo[]>([])
const sessions = ref<SessionItem[]>([])
const trustedDevices = ref<TrustedDeviceItem[]>([])

const enrollDialog = ref(false)
const backupDialog = ref(false)
const backupCodes = ref<string[]>([])
const showDisableDialog = ref(false)
const disableLoading = ref(false)

const enroll = reactive({
  secret: '',
  otpauthUri: '',
  qrDataUrl: '',
  code: '',
  loading: false
})

const disableForm = reactive({ password: '', code: '', backup: '' })

onMounted(async () => {
  passkeySupported.value = isPasskeySupported()
  await loadAll()
})

const totpGuard = createLatestRequest()
const passkeysGuard = createLatestRequest()
const sessionsGuard = createLatestRequest()
const trustedGuard = createLatestRequest()

async function loadAll() {
  await Promise.all([loadTotp(), loadPasskeys(), loadSessions(), loadTrustedDevices()])
}

async function loadTotp() {
  const token = totpGuard.next()
  try {
    const res = await totpStatus()
    if (!totpGuard.isCurrent(token)) return
    totp.value = res
  } catch (e) {
    /* noop */
  }
}

async function loadPasskeys() {
  const token = passkeysGuard.next()
  try {
    const res = await passkeyList()
    if (!passkeysGuard.isCurrent(token)) return
    passkeys.value = res.items || []
  } catch {
    if (!passkeysGuard.isCurrent(token)) return
    passkeys.value = []
  }
}

async function loadSessions() {
  const token = sessionsGuard.next()
  try {
    const res = await listSessions()
    if (!sessionsGuard.isCurrent(token)) return
    sessions.value = res.items || []
  } catch {
    if (!sessionsGuard.isCurrent(token)) return
    sessions.value = []
  }
}

async function loadTrustedDevices() {
  const token = trustedGuard.next()
  try {
    const res = await listTrustedDevices()
    if (!trustedGuard.isCurrent(token)) return
    trustedDevices.value = res.items || []
  } catch {
    if (!trustedGuard.isCurrent(token)) return
    trustedDevices.value = []
  }
}

// ---- TOTP enroll ----
async function startEnroll() {
  try {
    const res = await totpEnroll()
    enroll.secret = res.secret_base32
    enroll.otpauthUri = res.otpauth_uri
    enroll.code = ''
    enroll.qrDataUrl = await QRCode.toDataURL(res.otpauth_uri, { margin: 1, width: 220 })
    enrollDialog.value = true
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '生成密钥失败'))
  }
}

async function confirmEnroll() {
  if (enroll.code.length !== 6) {
    ElMessage.warning('动态口令为 6 位数字')
    return
  }
  enroll.loading = true
  try {
    const res = await totpConfirm(enroll.code)
    backupCodes.value = res.backup_codes || []
    enrollDialog.value = false
    backupDialog.value = true
    await loadTotp()
    await auth.refreshProfile()
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '绑定失败'))
  } finally {
    enroll.loading = false
  }
}

async function onRegenBackup() {
  try {
    await ElMessageBox.confirm(
      '重新生成会立即作废所有旧备份码，确定继续？',
      '确认',
      { type: 'warning' }
    )
  } catch {
    return
  }
  try {
    const res = await regenerateBackupCodes()
    backupCodes.value = res.backup_codes || []
    backupDialog.value = true
    await loadTotp()
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '重新生成失败'))
  }
}

async function confirmDisable() {
  if (!disableForm.password) {
    ElMessage.warning('请输入密码')
    return
  }
  if (!disableForm.code && !disableForm.backup) {
    ElMessage.warning('请输入动态口令或备份码')
    return
  }
  disableLoading.value = true
  try {
    await totpDisable(disableForm.password, disableForm.code, disableForm.backup)
    ElMessage.success('已解绑动态口令')
    showDisableDialog.value = false
    disableForm.password = ''
    disableForm.code = ''
    disableForm.backup = ''
    await loadTotp()
    await auth.refreshProfile()
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '解绑失败'))
  } finally {
    disableLoading.value = false
  }
}

function copyBackupCodes() {
  const text = backupCodes.value.join('\n')
  navigator.clipboard.writeText(text).then(
    () => ElMessage.success('已复制到剪贴板'),
    () => ElMessage.error('复制失败，请手动选中复制')
  )
}

// ---- Passkey ----
async function enrollPasskey() {
  if (!passkeySupported.value) {
    ElMessage.warning('当前浏览器不支持通行密钥')
    return
  }
  let nickname: string
  try {
    const v = await ElMessageBox.prompt('为此通行密钥起个名字', '绑定通行密钥', {
      inputPlaceholder: '例如：我的 Windows Hello / Mac Touch ID',
      inputPattern: /.+/,
      inputErrorMessage: '请输入名称'
    })
    nickname = String(v.value || '').slice(0, 64)
  } catch {
    return
  }
  try {
    const optResp = await passkeyRegisterOptions()
    const cred = await createPasskey(optResp.options)
    await passkeyRegisterVerify(cred, nickname)
    ElMessage.success('通行密钥已绑定')
    await loadPasskeys()
  } catch (e) {
    const msg = (e as any)?.message || extractApiErrorMessage(e, '绑定失败')
    ElMessage.error(msg)
  }
}

async function deletePasskey(row: PasskeyInfo) {
  try {
    await ElMessageBox.confirm(`确定删除「${row.nickname}」？删除后该设备无法再用此凭据登录。`, '确认', { type: 'warning' })
  } catch {
    return
  }
  try {
    await passkeyDelete(row.id)
    ElMessage.success('已删除')
    await loadPasskeys()
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '删除失败'))
  }
}

async function renamePasskeyInline(row: PasskeyInfo) {
  let nickname: string
  try {
    const v = await ElMessageBox.prompt('新的名称', '重命名', {
      inputValue: row.nickname,
      inputPattern: /.+/,
      inputErrorMessage: '请输入名称'
    })
    nickname = String(v.value || '').slice(0, 64)
  } catch {
    return
  }
  try {
    await passkeyRename(row.id, nickname)
    ElMessage.success('已重命名')
    await loadPasskeys()
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '重命名失败'))
  }
}

// ---- Sessions ----
async function revokeSessionRow(row: SessionItem) {
  try {
    await ElMessageBox.confirm('注销后该会话将立即失效，确定继续？', '确认', { type: 'warning' })
  } catch {
    return
  }
  try {
    await revokeSession(row.jti)
    ElMessage.success('已注销该会话')
    await loadSessions()
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '注销失败'))
  }
}

// ---- Trusted devices ----
async function revokeTrustedDeviceRow(row: TrustedDeviceItem) {
  try {
    await ElMessageBox.confirm('删除后该浏览器下次登录将重新要求 MFA，确定继续？', '确认', { type: 'warning' })
  } catch {
    return
  }
  try {
    await revokeTrustedDevice(row.id)
    ElMessage.success('已删除可信设备')
    await loadTrustedDevices()
  } catch (e) {
    ElMessage.error(extractApiErrorMessage(e, '删除失败'))
  }
}

// 简化 UA 串
function summarizeUA(ua: string): string {
  if (!ua) return '未知设备'
  const m =
    ua.match(/Edg\/[\d.]+/) ||
    ua.match(/Chrome\/[\d.]+/) ||
    ua.match(/Firefox\/[\d.]+/) ||
    ua.match(/Safari\/[\d.]+/)
  const os = /Windows/.test(ua)
    ? 'Windows'
    : /Mac OS X/.test(ua)
      ? 'macOS'
      : /Linux/.test(ua)
        ? 'Linux'
        : /Android/.test(ua)
          ? 'Android'
          : /iPhone|iPad/.test(ua)
            ? 'iOS'
            : '未知系统'
  return `${m ? m[0] : 'Browser'} · ${os}`
}
</script>

<style scoped lang="scss">
.security-settings {
  padding: 20px;
  max-width: 1100px;
  margin: 0 auto;

  .card {
    margin-bottom: 16px;
  }

  .card-title {
    font-weight: 600;
  }

  .warn-text {
    color: var(--warning);
  }

  .secret-display {
    margin: 8px auto;
    font-family: Consolas, monospace;
    background: var(--bg-panel);
    border: 1px dashed var(--border-color);
    padding: 8px;
    user-select: all;
    word-break: break-all;
  }

  .backup-codes {
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 8px;
    margin: 14px 0;
    font-family: Consolas, monospace;
    font-size: 15px;

    span {
      padding: 8px;
      background: var(--bg-panel);
      border: 1px solid var(--border-color);
      border-radius: 6px;
      text-align: center;
      user-select: all;
    }
  }

  .passkey-table {
    margin-top: 10px;
  }

  .mobile-sub {
    font-size: 12px;
    color: var(--text-muted);
    margin-top: 2px;
  }

  @media (max-width: 900px) {
    padding: 12px;

    .backup-codes {
      grid-template-columns: 1fr;
    }
  }
}
</style>

<template>
  <div class="secrets-section">
    <el-alert
      type="error"
      :closable="false"
      show-icon
      title="危险操作区 · 密钥轮换"
      description="以下操作不可撤销，会立即影响所有已登录用户或所有学生端。即使只有管理员能看到本页，也请务必阅读每项警告后再操作。"
      style="margin-bottom: 16px"
    />

    <el-skeleton v-if="loading" :rows="4" animated />
    <template v-else>
      <!-- 状态 -->
      <el-card shadow="never" class="cfg-group">
        <template #header><span>当前状态</span></template>
        <el-descriptions :column="1" border>
          <el-descriptions-item label="JWT 密钥 (jwt_secret)">
            <el-tag :type="status.jwt_secret_set ? 'success' : 'info'" disable-transitions>
              {{ status.jwt_secret_set ? '已配置' : '未配置' }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="学生端连接密钥 (secret_key)">
            <el-tag :type="status.secret_key_set ? 'success' : 'info'" disable-transitions>
              {{ status.secret_key_set ? '已配置' : '未配置' }}
            </el-tag>
          </el-descriptions-item>
        </el-descriptions>
        <div class="cfg-hint" style="margin-top: 8px">出于安全，本页从不回显任何密钥明文，仅显示是否已配置。</div>
      </el-card>

      <!-- JWT 轮换 -->
      <el-card shadow="never" class="cfg-group">
        <template #header><span>轮换 JWT 密钥 (jwt_secret)</span></template>
        <el-alert
          type="warning"
          :closable="false"
          show-icon
          style="margin-bottom: 12px"
          title="轮换后果"
          description="所有登录会话立即失效，全体用户需重新登录；所有已绑定的 TOTP 动态口令全部作废，用户须重新绑定（Fernet 密钥由 jwt_secret 派生）。"
        />
        <el-button type="danger" :loading="jwtRotating" @click="rotateJwt">轮换 JWT 密钥</el-button>
      </el-card>

      <!-- secret_key 轮换（最重防护）-->
      <el-card shadow="never" class="cfg-group danger-zone">
        <template #header><span style="color: var(--el-color-error)">⚠ 轮换学生端连接密钥 (secret_key)</span></template>
        <el-alert
          type="error"
          :closable="false"
          show-icon
          style="margin-bottom: 12px"
          title="极高风险 · 全班学生端将立即掉线"
        >
          <template #default>
            <div style="line-height: 1.7">
              轮换后<strong>全班学生端将立即与服务器断开</strong>，且<strong>必须逐台把新密钥手动填回各自的
              <code>client_config.yaml</code> 才能恢复连接</strong>——本系统<strong>没有</strong>向已部署客户端下发新密钥的通道。<br />
              新密钥仅在轮换成功后<strong>一次性明文显示</strong>，关闭后无法再次查看，请立即抄录保存。
            </div>
          </template>
        </el-alert>
        <el-button type="danger" plain :loading="secretRotating" @click="rotateSecret">
          轮换连接密钥（需输入 ROTATE 确认）
        </el-button>
      </el-card>
    </template>
  </div>
</template>

<script setup lang="ts">
import { reactive, ref, onMounted, h } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  getSecretsStatus,
  rotateJwtSecret,
  rotateSecretKey,
  type SecretsStatusResponse,
} from '@/api/system'

function errMsg(e: any, fallback: string): string {
  return e?.response?.data?.detail || e?.message || fallback
}

const loading = ref(false)
const jwtRotating = ref(false)
const secretRotating = ref(false)

const status = reactive<Omit<SecretsStatusResponse, 'ok'>>({
  jwt_secret_set: false,
  secret_key_set: false,
})

function applyStatus(r: SecretsStatusResponse) {
  status.jwt_secret_set = r.jwt_secret_set
  status.secret_key_set = r.secret_key_set
}

async function load() {
  loading.value = true
  try {
    applyStatus(await getSecretsStatus())
  } catch (e: any) {
    ElMessage.error(errMsg(e, '加载密钥状态失败'))
  } finally {
    loading.value = false
  }
}

// 轮换后刷新状态标签，但不触发页面级 skeleton（避免闪烁）
async function refreshStatus() {
  try {
    applyStatus(await getSecretsStatus())
  } catch {
    // 静默：状态刷新失败不影响轮换结果
  }
}

async function rotateJwt() {
  try {
    await ElMessageBox.confirm(
      '所有登录会话立即失效，全体用户需重新登录；所有已绑定的 TOTP 全部作废需重新绑定。确定要轮换 JWT 密钥吗？',
      '轮换 JWT 密钥',
      {
        type: 'warning',
        confirmButtonText: '确认轮换',
        cancelButtonText: '取消',
        confirmButtonClass: 'el-button--danger',
      },
    )
  } catch {
    return // 用户取消
  }
  jwtRotating.value = true
  try {
    await rotateJwtSecret()
    ElMessage.success('JWT 密钥已轮换，当前会话即将失效，请重新登录')
    await refreshStatus()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '轮换失败'))
  } finally {
    jwtRotating.value = false
  }
}

async function rotateSecret() {
  let confirmValue = ''
  try {
    const { value } = await ElMessageBox.prompt(
      '此操作会使全班学生端立即掉线，且必须逐台把新密钥填回各自 client_config.yaml 才能恢复。请输入 ROTATE 确认继续。',
      '轮换学生端连接密钥',
      {
        type: 'error',
        confirmButtonText: '确认轮换',
        cancelButtonText: '取消',
        confirmButtonClass: 'el-button--danger',
        inputPlaceholder: '在此输入 ROTATE',
        inputValidator: (v: string) => (v === 'ROTATE' ? true : '请输入 ROTATE（区分大小写）'),
      },
    )
    confirmValue = value
  } catch {
    return // 用户取消
  }
  if (confirmValue !== 'ROTATE') return // 双重拦截
  secretRotating.value = true
  try {
    const r = await rotateSecretKey(confirmValue)
    await refreshStatus()
    // 一次性展示新密钥（关闭后无法再次查看）
    await ElMessageBox({
      title: '新连接密钥（请立即抄录）',
      showClose: true,
      confirmButtonText: '我已抄录，关闭',
      dangerouslyUseHTMLString: false,
      message: h('div', { style: 'line-height:1.8' }, [
        h('div', { style: 'color:var(--el-color-error);font-weight:600;margin-bottom:8px' },
          '关闭后无法再次查看，请立即复制并逐台填回 client_config.yaml：'),
        h('code', {
          style: 'display:block;user-select:all;word-break:break-all;padding:8px;background:var(--el-fill-color-light);border-radius:4px;font-size:14px',
        }, r.new_secret_key),
      ]),
    })
    ElMessage.success('连接密钥已轮换')
  } catch (e: any) {
    ElMessage.error(errMsg(e, '轮换失败'))
  } finally {
    secretRotating.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.secrets-section {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.cfg-group :deep(.el-card__header) {
  font-weight: 600;
}

.danger-zone {
  border-color: var(--el-color-error-light-5);
}

.cfg-hint {
  color: var(--text-secondary);
  font-size: 12px;
}
</style>

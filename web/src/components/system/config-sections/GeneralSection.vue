<template>
  <div class="general-section">
    <!-- 公告 -->
    <el-card shadow="never" class="cfg-group">
      <template #header><span>公告 (announce)</span></template>
      <el-skeleton v-if="announceLoading" :rows="2" animated />
      <el-form v-else label-width="160px">
        <el-form-item label="标题最大长度">
          <el-input-number v-model="announceForm.title_max_length" :min="1" :max="10000" />
        </el-form-item>
        <el-form-item label="正文最大长度">
          <el-input-number v-model="announceForm.message_max_length" :min="1" :max="100000" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="announceSaving" @click="saveAnnounce">保存</el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <!-- 屏幕巡查 -->
    <el-card shadow="never" class="cfg-group">
      <template #header><span>屏幕巡查 (screenwatch)</span></template>
      <el-skeleton v-if="screenwatchLoading" :rows="6" animated />
      <el-form v-else label-width="160px">
        <el-form-item label="默认宽/高">
          <el-input-number v-model="screenwatchForm.default_width" :min="16" :max="7680" style="width: 130px" />
          <span class="cfg-x">×</span>
          <el-input-number v-model="screenwatchForm.default_height" :min="16" :max="4320" style="width: 130px" />
        </el-form-item>
        <el-form-item label="默认质量/帧率">
          <el-input-number v-model="screenwatchForm.default_quality" :min="1" :max="100" style="width: 130px" />
          <span class="cfg-x">/</span>
          <el-input-number
            v-model="screenwatchForm.default_fps"
            :min="0.1" :max="60" :step="0.1" :precision="1"
            style="width: 130px"
          />
        </el-form-item>
        <el-form-item label="上限宽/高">
          <el-input-number v-model="screenwatchForm.max_width" :min="16" :max="7680" style="width: 130px" />
          <span class="cfg-x">×</span>
          <el-input-number v-model="screenwatchForm.max_height" :min="16" :max="4320" style="width: 130px" />
        </el-form-item>
        <el-form-item label="上限质量/帧率">
          <el-input-number v-model="screenwatchForm.max_quality" :min="1" :max="100" style="width: 130px" />
          <span class="cfg-x">/</span>
          <el-input-number
            v-model="screenwatchForm.max_fps"
            :min="0.1" :max="60" :step="0.1" :precision="1"
            style="width: 130px"
          />
        </el-form-item>
        <el-form-item label="高清宽/高/质量上限">
          <el-input-number v-model="screenwatchForm.highres_max_width" :min="16" :max="7680" style="width: 120px" />
          <span class="cfg-x">×</span>
          <el-input-number v-model="screenwatchForm.highres_max_height" :min="16" :max="4320" style="width: 120px" />
          <span class="cfg-x">/</span>
          <el-input-number v-model="screenwatchForm.highres_max_quality" :min="1" :max="100" style="width: 100px" />
        </el-form-item>
        <el-form-item label="命令超时(秒)">
          <el-input-number
            v-model="screenwatchForm.command_timeout_sec"
            :min="0.5" :max="120" :step="0.5" :precision="1"
          />
        </el-form-item>
        <el-form-item label="单帧 Base64 长度上限">
          <el-input-number
            v-model="screenwatchForm.max_image_base64_length"
            :min="1000" :max="20000000" :step="1000"
          />
        </el-form-item>
        <el-form-item label="缓存设备数上限">
          <el-input-number v-model="screenwatchForm.max_cached_devices" :min="1" :max="100000" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="screenwatchSaving" @click="saveScreenwatch">保存</el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <!-- 远程桌面 STUN/TURN -->
    <el-card shadow="never" class="cfg-group">
      <template #header>
        <div class="ice-card-header">
          <span>远程桌面 STUN/TURN (remote_desktop.ice_servers)</span>
          <div class="ice-header-actions">
            <el-button
              size="small"
              plain
              :loading="iceTesting"
              :disabled="remoteDesktopLoading"
              @click="testRemoteDesktopIce"
            >
              测试连通性
            </el-button>
            <el-button
              size="small"
              type="primary"
              plain
              :disabled="remoteDesktopLoading"
              @click="turnDialogVisible = true"
            >
              自动配置 TURN
            </el-button>
          </div>
        </div>
      </template>
      <el-skeleton v-if="remoteDesktopLoading" :rows="3" animated />
      <template v-else>
        <div class="ice-helper-tip">
          跨网段 / 跨公网 IP 远程桌面需要配置 UDP TURN 中继（原生学生端仅支持 UDP TURN，如
          <code>turn:公网IP:3478</code>）。点击「自动配置 TURN」可检测服务器权限并自动选择原生 coturn 或 Docker
          部署，无权限时自动生成手动命令与防火墙指引。
        </div>
        <div v-for="(row, idx) in remoteDesktopForm.ice_servers" :key="idx" class="ice-row">
          <el-input v-model="row.urls" placeholder="urls，如 turn:example.com:3478" style="flex: 2" />
          <el-input v-model="row.username" placeholder="username（可选）" style="flex: 1" />
          <el-input v-model="row.credential" placeholder="credential（可选）" show-password style="flex: 1" />
          <el-button :icon="DeleteIcon" circle @click="removeIceRow(idx)" />
        </div>
        <el-button :icon="PlusIcon" style="margin-top: 8px" @click="addIceRow">添加一行</el-button>
        <div style="margin-top: 12px">
          <el-button type="primary" :loading="remoteDesktopSaving" @click="saveRemoteDesktop">保存</el-button>
        </div>

        <div v-if="iceTestResult" class="ice-test-panel">
          <el-alert
            :type="iceTestResult.has_working_turn ? 'success' : 'warning'"
            :title="
              iceTestResult.has_working_turn
                ? '已检测到可用的 UDP TURN 中继服务'
                : iceTestResult.has_working_stun
                  ? '仅 STUN 可达，尚未检测到可用 UDP TURN 中继（跨公网 / 严格 NAT 场景可能建连失败）'
                  : '未检测到可用的 STUN 或 UDP TURN 服务'
            "
            :closable="true"
            show-icon
            @close="iceTestResult = null"
          />
          <div v-if="iceTestResult.results.length" class="ice-test-list">
            <div v-for="(item, idx) in iceTestResult.results" :key="idx" class="ice-test-item">
              <div class="ice-test-item-head">
                <el-tag size="small" :type="item.ok ? 'success' : 'danger'">
                  {{ item.ok ? '通过' : '失败' }}
                </el-tag>
                <el-tag size="small" effect="plain">{{ item.kind.toUpperCase() }}</el-tag>
                <span class="ice-test-url">{{ item.urls }}</span>
                <span v-if="item.rtt_ms !== undefined" class="ice-test-rtt">{{ item.rtt_ms }} ms</span>
              </div>
              <div v-if="item.relayed_address" class="ice-test-detail">
                分配中继地址：{{ item.relayed_address }}
                <template v-if="item.mapped_address">（反射地址：{{ item.mapped_address }}）</template>
              </div>
              <div v-else-if="item.mapped_address" class="ice-test-detail">
                反射地址：{{ item.mapped_address }}
              </div>
              <div v-if="item.warnings?.length" class="ice-test-warn">
                警告：{{ item.warnings.join('；') }}
              </div>
              <div v-if="item.error" class="ice-test-err">
                {{ item.error }}
              </div>
            </div>
          </div>
        </div>
      </template>
    </el-card>

    <TurnAutoSetupDialog v-model="turnDialogVisible" @applied="onTurnApplied" />
  </div>
</template>

<script setup lang="ts">
import { reactive, ref, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import { Plus as PlusIcon, Delete as DeleteIcon } from '@element-plus/icons-vue'
import {
  getAnnounceCfg,
  setAnnounceCfg,
  getScreenwatchCfg,
  setScreenwatchCfg,
  getRemoteDesktopCfg,
  setRemoteDesktopCfg,
  testRemoteDesktopTurn,
  type IceServerEntry,
  type TurnTestResponse,
} from '@/api/system'
import { invalidateIceServersCache } from '@/utils/iceServers'
import TurnAutoSetupDialog from './TurnAutoSetupDialog.vue'

function errMsg(e: any, fallback: string): string {
  return e?.response?.data?.detail || e?.message || fallback
}

// ── 公告 ──
const announceLoading = ref(false)
const announceSaving = ref(false)
const announceForm = reactive({ title_max_length: 100, message_max_length: 2000 })

async function loadAnnounce() {
  announceLoading.value = true
  try {
    const r = await getAnnounceCfg()
    announceForm.title_max_length = r.title_max_length
    announceForm.message_max_length = r.message_max_length
  } catch {
    // 静默：初始加载失败不阻塞其他分组
  } finally {
    announceLoading.value = false
  }
}

async function saveAnnounce() {
  announceSaving.value = true
  try {
    const r = await setAnnounceCfg({
      title_max_length: announceForm.title_max_length,
      message_max_length: announceForm.message_max_length,
    })
    announceForm.title_max_length = r.title_max_length
    announceForm.message_max_length = r.message_max_length
    ElMessage.success('公告设置已保存')
  } catch (e: any) {
    ElMessage.error(errMsg(e, '保存失败'))
  } finally {
    announceSaving.value = false
  }
}

// ── 屏幕巡查 ──
const screenwatchLoading = ref(false)
const screenwatchSaving = ref(false)
const screenwatchForm = reactive({
  default_width: 1280,
  default_height: 720,
  default_quality: 60,
  default_fps: 8,
  max_width: 1920,
  max_height: 1080,
  max_quality: 90,
  max_fps: 15,
  highres_max_width: 2560,
  highres_max_height: 1440,
  highres_max_quality: 95,
  command_timeout_sec: 10,
  max_image_base64_length: 5_000_000,
  max_cached_devices: 200,
})

async function loadScreenwatch() {
  screenwatchLoading.value = true
  try {
    const r = await getScreenwatchCfg()
    screenwatchForm.default_width = r.default_width
    screenwatchForm.default_height = r.default_height
    screenwatchForm.default_quality = r.default_quality
    screenwatchForm.default_fps = r.default_fps
    screenwatchForm.max_width = r.max_width
    screenwatchForm.max_height = r.max_height
    screenwatchForm.max_quality = r.max_quality
    screenwatchForm.max_fps = r.max_fps
    screenwatchForm.highres_max_width = r.highres_max_width
    screenwatchForm.highres_max_height = r.highres_max_height
    screenwatchForm.highres_max_quality = r.highres_max_quality
    screenwatchForm.command_timeout_sec = r.command_timeout_sec
    screenwatchForm.max_image_base64_length = r.max_image_base64_length
    screenwatchForm.max_cached_devices = r.max_cached_devices
  } catch {
    // 静默
  } finally {
    screenwatchLoading.value = false
  }
}

async function saveScreenwatch() {
  screenwatchSaving.value = true
  try {
    const r = await setScreenwatchCfg({ ...screenwatchForm })
    screenwatchForm.default_width = r.default_width
    screenwatchForm.default_height = r.default_height
    screenwatchForm.default_quality = r.default_quality
    screenwatchForm.default_fps = r.default_fps
    screenwatchForm.max_width = r.max_width
    screenwatchForm.max_height = r.max_height
    screenwatchForm.max_quality = r.max_quality
    screenwatchForm.max_fps = r.max_fps
    screenwatchForm.highres_max_width = r.highres_max_width
    screenwatchForm.highres_max_height = r.highres_max_height
    screenwatchForm.highres_max_quality = r.highres_max_quality
    screenwatchForm.command_timeout_sec = r.command_timeout_sec
    screenwatchForm.max_image_base64_length = r.max_image_base64_length
    screenwatchForm.max_cached_devices = r.max_cached_devices
    ElMessage.success('屏幕巡查设置已保存')
  } catch (e: any) {
    ElMessage.error(errMsg(e, '保存失败'))
  } finally {
    screenwatchSaving.value = false
  }
}

// ── 远程桌面 ICE 服务器 ──
interface IceRow {
  urls: string
  username: string
  credential: string
}

const remoteDesktopLoading = ref(false)
const remoteDesktopSaving = ref(false)
const iceTesting = ref(false)
const turnDialogVisible = ref(false)
const iceTestResult = ref<TurnTestResponse | null>(null)
const remoteDesktopForm = reactive<{ ice_servers: IceRow[] }>({ ice_servers: [] })

async function loadRemoteDesktop() {
  remoteDesktopLoading.value = true
  try {
    const r = await getRemoteDesktopCfg()
    remoteDesktopForm.ice_servers = (r.ice_servers || []).map((s) => ({
      urls: s.urls || '',
      username: s.username || '',
      credential: s.credential || '',
    }))
  } catch {
    // 静默
  } finally {
    remoteDesktopLoading.value = false
  }
}

function addIceRow() {
  remoteDesktopForm.ice_servers.push({ urls: '', username: '', credential: '' })
}

function removeIceRow(idx: number) {
  remoteDesktopForm.ice_servers.splice(idx, 1)
}

function collectIceServersPayload(): IceServerEntry[] {
  return remoteDesktopForm.ice_servers
    .map((s) => {
      const urls = s.urls.trim()
      const username = s.username.trim()
      const credential = s.credential.trim()
      const entry: IceServerEntry = { urls }
      if (username) entry.username = username
      if (credential) entry.credential = credential
      return entry
    })
    .filter((s) => s.urls)
}

async function saveRemoteDesktop() {
  remoteDesktopSaving.value = true
  try {
    const servers = collectIceServersPayload()
    const r = await setRemoteDesktopCfg({ ice_servers: servers })
    invalidateIceServersCache()
    remoteDesktopForm.ice_servers = (r.ice_servers || []).map((s) => ({
      urls: s.urls || '',
      username: s.username || '',
      credential: s.credential || '',
    }))
    ElMessage.success('远程桌面 ICE 服务器已保存')
  } catch (e: any) {
    ElMessage.error(errMsg(e, '保存失败'))
  } finally {
    remoteDesktopSaving.value = false
  }
}

async function testRemoteDesktopIce() {
  const servers = collectIceServersPayload()
  if (!servers.length) {
    ElMessage.warning('请先添加至少一条 STUN 或 TURN 服务器地址')
    return
  }
  iceTesting.value = true
  iceTestResult.value = null
  try {
    iceTestResult.value = await testRemoteDesktopTurn({ ice_servers: servers })
  } catch (e: any) {
    ElMessage.error(errMsg(e, '连通性测试失败'))
  } finally {
    iceTesting.value = false
  }
}

function onTurnApplied(servers: IceServerEntry[], saved: boolean) {
  remoteDesktopForm.ice_servers = (servers || []).map((s) => ({
    urls: s.urls || '',
    username: s.username || '',
    credential: s.credential || '',
  }))
  invalidateIceServersCache()
  iceTestResult.value = null
  if (saved) {
    ElMessage.success('TURN 已自动部署并写入服务器配置')
  } else {
    ElMessage.info('已将 STUN/TURN 填入配置列表，完成手动部署后请点击“保存”并测试连通性')
  }
}

onMounted(() => {
  loadAnnounce()
  loadScreenwatch()
  loadRemoteDesktop()
})
</script>

<style scoped>
.general-section {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.cfg-group :deep(.el-card__header) {
  font-weight: 600;
}

.cfg-x {
  margin: 0 8px;
  color: var(--text-muted);
}

.cfg-hint {
  margin-left: 8px;
  color: var(--text-secondary);
  font-size: 12px;
}

.ice-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.ice-card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.ice-header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.ice-helper-tip {
  margin-bottom: 12px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}

.ice-helper-tip code {
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--el-fill-color-light);
  color: var(--el-text-color-primary);
}

.ice-test-panel {
  margin-top: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.ice-test-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  padding: 10px 12px;
  background: var(--el-fill-color-lighter);
}

.ice-test-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding-bottom: 8px;
  border-bottom: 1px dashed var(--el-border-color-lighter);
}

.ice-test-item:last-child {
  padding-bottom: 0;
  border-bottom: none;
}

.ice-test-item-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ice-test-url {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
  color: var(--el-text-color-primary);
}

.ice-test-rtt {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.ice-test-detail {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.ice-test-warn {
  font-size: 12px;
  color: var(--el-color-warning);
}

.ice-test-err {
  font-size: 12px;
  color: var(--el-color-danger);
  word-break: break-word;
}
</style>

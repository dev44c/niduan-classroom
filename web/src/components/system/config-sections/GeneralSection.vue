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
      <template #header><span>远程桌面 STUN/TURN (remote_desktop.ice_servers)</span></template>
      <el-skeleton v-if="remoteDesktopLoading" :rows="3" animated />
      <template v-else>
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
      </template>
    </el-card>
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
} from '@/api/system'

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

async function saveRemoteDesktop() {
  remoteDesktopSaving.value = true
  try {
    const servers = remoteDesktopForm.ice_servers
      .map((s) => ({ urls: s.urls.trim(), username: s.username.trim(), credential: s.credential.trim() }))
      .filter((s) => s.urls)
    const r = await setRemoteDesktopCfg({ ice_servers: servers })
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
</style>

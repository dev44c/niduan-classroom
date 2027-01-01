<template>
  <div class="screen-watch-page">
    <!-- 控制栏 -->
    <UiToolbar>
      <DeviceSelector />
      <el-tag v-if="streaming" type="success" effect="dark" size="small">
        推流中 ({{ streamingCount }} 台)
      </el-tag>
      <el-tag v-if="wsConnected" type="info" size="small">WS 已连接</el-tag>
      <template #right>
        <el-select v-model="preset" class="preset-select" :disabled="streaming">
          <el-option label="低清 320×180" value="low" />
          <el-option label="中清 480×270" value="mid" />
          <el-option label="标清 640×360" value="sd" />
          <el-option label="高清 960×540" value="hd" />
          <el-option label="超清 1280×720" value="fhd" />
          <el-option label="原画 1920×1080" value="raw" />
        </el-select>

        <div class="control-field">
          <span class="control-label">FPS</span>
          <el-input-number
            v-model="store.streamFps"
            :min="0.5"
            :max="5"
            :step="0.5"
            :precision="1"
            controls-position="right"
            class="num-input"
            :disabled="streaming"
          />
        </div>

        <div class="control-field">
          <span class="control-label">画质</span>
          <el-input-number
            v-model="store.streamQuality"
            :min="20"
            :max="80"
            :step="5"
            controls-position="right"
            class="num-input"
            :disabled="streaming"
          />
        </div>

        <UiButton
          v-if="!streaming"
          variant="primary"
          :loading="store.loading"
          :disabled="selectedIds.length === 0"
          @click="handleStart"
        >
          开始监看
        </UiButton>
        <UiButton
          v-else
          variant="danger"
          :loading="store.loading"
          @click="handleStop"
        >
          停止监看
        </UiButton>
      </template>
    </UiToolbar>

    <!-- 错误提示 -->
    <el-alert
      v-if="store.error"
      :title="store.error"
      type="error"
      show-icon
      closable
      style="margin-bottom: 16px"
      @close="store.error = ''"
    />

    <!-- 提示 -->
    <div v-if="!streaming && streamingCount === 0" class="empty-hint">
      <el-empty description="选择设备后点击「开始监看」，实时查看学生屏幕" />
    </div>

    <!-- 缩略图网格 -->
    <div v-else class="thumbnail-grid">
      <div
        v-for="id in displayDeviceIds"
        :key="id"
        class="thumbnail-card"
        @click="handleClickThumbnail(id)"
      >
        <div class="thumbnail-header">
          <span class="thumbnail-name">{{ deviceNameMap[id] || id }}</span>
          <el-tag :type="deviceOnlineMap[id] ? 'success' : 'danger'" size="small">
            {{ deviceOnlineMap[id] ? '在线' : '离线' }}
          </el-tag>
        </div>
        <div class="thumbnail-body">
          <img
            v-if="store.frames[id]?.image_data_url"
            class="thumbnail-img"
            :src="store.frames[id].image_data_url"
            :alt="`screen-${id}`"
          />
          <div v-else class="thumbnail-placeholder">
            {{ deviceOnlineMap[id] ? '等待画面...' : '设备离线' }}
          </div>
        </div>
        <div class="thumbnail-footer">
          <span class="muted">{{ store.frames[id]?.captured_at || '-' }}</span>
        </div>
      </div>
    </div>

    <!-- 放大抽屉 -->
    <el-drawer
      v-model="drawerVisible"
      :title="focusDeviceName"
      direction="rtl"
      :size="isMobile ? '100%' : '70%'"
      :destroy-on-close="true"
    >
      <div class="focus-panel">
        <!-- 当前流帧（大图） -->
        <div class="focus-image-wrap">
          <img
            v-if="currentFocusImage"
            class="focus-img"
            :src="currentFocusImage"
            alt="screen-focus"
          />
          <div v-else class="thumbnail-placeholder" style="height: 300px">
            暂无画面
          </div>
        </div>

        <!-- 高清截图 -->
        <div class="focus-actions">
          <UiButton variant="primary" :loading="store.hiresLoading" @click="handleHires">
            请求高清截图 (1920x1080)
          </UiButton>
          <UiButton @click="handleListMonitors">
            查询显示器
          </UiButton>
        </div>

        <!-- 高清结果 -->
        <div v-if="store.hiresFrame" class="focus-hires">
          <p class="muted">
            高清截图 {{ store.hiresFrame.width }}x{{ store.hiresFrame.height }}
            - {{ store.hiresFrame.captured_at }}
          </p>
          <img
            class="focus-img"
            :src="store.hiresFrame.image_data_url"
            alt="hires"
          />
        </div>

        <!-- 显示器列表 -->
        <div v-if="monitors.length > 0" class="focus-monitors">
          <p class="muted">可用显示器：</p>
          <el-table :data="monitors" size="small" style="width: 100%">
            <el-table-column prop="label" label="名称" :min-width="isMobile ? 96 : 120" show-overflow-tooltip />
            <template v-if="isMobile">
              <el-table-column label="分辨率" width="96">
                <template #default="{ row }">{{ row.width }}×{{ row.height }}</template>
              </el-table-column>
              <el-table-column label="位置" width="84">
                <template #default="{ row }">{{ row.left }}, {{ row.top }}</template>
              </el-table-column>
            </template>
            <template v-else>
              <el-table-column prop="width" label="宽" width="80" />
              <el-table-column prop="height" label="高" width="80" />
              <el-table-column prop="left" label="X" width="60" />
              <el-table-column prop="top" label="Y" width="60" />
            </template>
          </el-table>
        </div>
      </div>
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'ScreenWatch' })
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { useDevicesStore } from '@/stores/devices'
import { useAdminWebSocketStore } from '@/stores/adminWebSocket'
import { deviceDisplayName } from '@/api/devices'
import { useScreenwatchStore } from '@/stores/screenwatch'
import { useIsMobile } from '@/utils/responsive'
import { createLatestRequest } from '@/utils/latestRequest'
import type { MonitorInfo } from '@/api/screenwatch'
import DeviceSelector from '@/components/common/DeviceSelector.vue'
import UiToolbar from '@/components/ui/UiToolbar.vue'
import UiButton from '@/components/ui/UiButton.vue'

const devicesStore = useDevicesStore()
const adminWs = useAdminWebSocketStore()
const store = useScreenwatchStore()
const isMobile = useIsMobile(900)

type PresetKey = 'low' | 'mid' | 'sd' | 'hd' | 'fhd' | 'raw'
const preset = ref<PresetKey>('mid')
const monitors = ref<MonitorInfo[]>([])

const presetMap: Record<PresetKey, [number, number]> = {
  low:  [320,  180],
  mid:  [480,  270],
  sd:   [640,  360],
  hd:   [960,  540],
  fhd:  [1280, 720],
  raw:  [1920, 1080],
}


// ── 计算属性 ──

const selectedIds = computed(() => devicesStore.selectedIds)
const streaming = computed(() => store.streaming)
const streamingCount = computed(() => store.streamingCount)
const wsConnected = computed(() => store.wsConnected)

const displayDeviceIds = computed(() =>
  streaming.value ? store.streamingDeviceIds : []
)

// 设备名和在线状态的 Map（避免每次渲染 Array.find）
const deviceNameMap = computed(() => {
  const map: Record<string, string> = {}
  for (const d of devicesStore.devices) {
    map[d.id] = deviceDisplayName(d)
  }
  return map
})

const deviceOnlineMap = computed(() => {
  const map: Record<string, boolean> = {}
  for (const d of devicesStore.devices) {
    map[d.id] = d.online
  }
  return map
})

const monitorsGuard = createLatestRequest()

const drawerVisible = computed({
  get: () => store.focusDeviceId !== null,
  set: (val: boolean) => {
    if (!val) {
      monitorsGuard.invalidate()
      monitors.value = []
      store.closeFocus()
    }
  },
})

const focusDeviceName = computed(() => {
  if (!store.focusDeviceId) return ''
  return deviceNameMap.value[store.focusDeviceId] || store.focusDeviceId
})

const currentFocusImage = computed(() => {
  if (!store.focusDeviceId) return ''
  // 优先显示高清截图
  if (store.hiresFrame?.image_data_url) return store.hiresFrame.image_data_url
  return store.frames[store.focusDeviceId]?.image_data_url || ''
})

// ── 预设联动 ──

watch(preset, (val) => {
  const [w, h] = presetMap[val] ?? presetMap.mid
  store.streamWidth = w
  store.streamHeight = h
}, { immediate: true })

// ── 操作 ──

async function handleStart() {
  await store.startStreaming(selectedIds.value)
  // 加载可能已有的缓存帧
  await store.loadCachedFrames()
}

async function handleStop() {
  await store.stopStreaming()
}

function handleClickThumbnail(deviceId: string) {
  monitorsGuard.invalidate()
  monitors.value = []
  store.openFocus(deviceId)
}

async function handleHires() {
  if (store.focusDeviceId) {
    await store.fetchHires(store.focusDeviceId)
  }
}

async function handleListMonitors() {
  const deviceId = store.focusDeviceId
  if (!deviceId) return
  const token = monitorsGuard.next()
  const list = await store.fetchMonitors(deviceId)
  if (!monitorsGuard.isCurrent(token) || store.focusDeviceId !== deviceId) return
  monitors.value = list
}

// ── 重连自动续推 & 离开页面时清理 ──

let unsubDeviceStatus: (() => void) | null = null
const lastConnEpochByDevice = new Map<string, number>()

onMounted(() => {
  adminWs.connect()
  unsubDeviceStatus = adminWs.subscribe('device_status', (msg: any) => {
    const id = String(msg?.device_id || '')
    if (!id || !store.streaming || !store.streamingDeviceIds.includes(id)) return
    const nowOnline = msg?.status === 'online'
    let epochChanged = false
    if (typeof msg?.conn_epoch === 'number') {
      const prev = lastConnEpochByDevice.get(id)
      epochChanged = prev !== undefined && msg.conn_epoch !== prev
      lastConnEpochByDevice.set(id, msg.conn_epoch)
    }
    const dev = devicesStore.devices.find(d => d.id === id)
    const wasOnline = !!dev?.online
    if (dev) dev.online = nowOnline
    if (nowOnline && (!wasOnline || epochChanged)) {
      void store.streamSpecific([id], {
        fps: store.streamFps,
        max_width: store.streamWidth,
        max_height: store.streamHeight,
        quality: store.streamQuality,
        monitor_index: store.streamMonitorIndex,
      })
    }
  })
})

onBeforeUnmount(() => {
  if (unsubDeviceStatus) { unsubDeviceStatus(); unsubDeviceStatus = null }
  // 停止推流（Dashboard 会在进入时以低画质重新启动）
  store.stopStreaming()
})
</script>

<style scoped lang="scss">
.screen-watch-page {
  padding: 0;
}

.control-label {
  font-size: 13px;
  color: var(--text-muted);
}

.empty-hint {
  padding: 60px 0;
}

// ── 缩略图网格 ──

.thumbnail-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 12px;
}

.thumbnail-card {
  border: 1px solid var(--border-color);
  border-radius: 8px;
  overflow: hidden;
  cursor: pointer;
  transition: box-shadow 0.2s, border-color 0.2s;
  background: var(--bg-panel);

  &:hover {
    border-color: var(--accent);
    box-shadow: 0 2px 12px rgba(0, 0, 0, 0.1);
  }
}

.thumbnail-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 10px;
  border-bottom: 1px solid var(--border-color);
}

.thumbnail-name {
  font-size: 13px;
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 140px;
}

.thumbnail-body {
  position: relative;
  width: 100%;
  aspect-ratio: 16 / 9;
  background: #1a1a2e;
  display: flex;
  align-items: center;
  justify-content: center;
}

.thumbnail-img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}

.thumbnail-placeholder {
  color: var(--text-muted);
  font-size: 13px;
  text-align: center;
  padding: 20px;
}

.thumbnail-footer {
  padding: 4px 10px;
  font-size: 12px;
  border-top: 1px solid var(--border-color);
}

.muted {
  color: var(--text-muted);
}

// ── 放大面板 ──

.focus-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.focus-image-wrap {
  width: 100%;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  overflow: hidden;
  background: #1a1a2e;
}

.focus-img {
  width: 100%;
  display: block;
}

.preset-select {
  width: 180px;
}

.control-field {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.num-input {
  width: 100px;
}

.focus-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.focus-hires {
  border: 1px solid var(--border-color);
  border-radius: 8px;
  overflow: hidden;
  padding: 8px;
}

.focus-monitors {
  margin-top: 8px;
}

// ── 响应式 ──

@media (max-width: 1400px) {
  .thumbnail-grid {
    grid-template-columns: repeat(3, 1fr);
  }
}

@media (max-width: 1000px) {
  .thumbnail-grid {
    grid-template-columns: repeat(2, 1fr);
  }
}

@media (max-width: 640px) {
  .thumbnail-grid {
    grid-template-columns: 1fr;
    gap: 8px;
  }

  .preset-select {
    width: 100%;
  }

  .control-label {
    font-size: 12px;
    white-space: nowrap;
  }

  .num-input {
    width: 88px;
  }

  :deep(.ui-toolbar__right) {
    width: 100%;
    margin-left: 0;
  }

  .thumbnail-header {
    padding: 6px 8px;
  }

  .thumbnail-name {
    font-size: 12px;
    max-width: 120px;
  }

  .thumbnail-footer {
    padding: 3px 8px;
    font-size: 11px;
  }
}
</style>

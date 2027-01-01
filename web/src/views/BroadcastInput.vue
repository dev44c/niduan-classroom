<template>
  <div class="broadcast-input-page">
    <UiPageHeader title="广播键鼠" summary="将鼠标键盘操作同步广播到多台设备，适用于批量运维" />

    <el-alert
      v-if="isMobile"
      type="info"
      :closable="false"
      show-icon
      class="mobile-tip"
      title="移动端触控模式：单指轻点/拖动参考画面即可同步左键点击与移动；键盘输入广播建议在桌面端使用。"
    />

    <div class="main-layout">
      <!-- 左侧: 视频流 + 控制 -->
      <div class="video-panel">
        <div class="control-bar">
          <el-select
            v-model="referenceDeviceId"
            placeholder="选择参考设备 (显示其屏幕)"
            filterable
            class="ref-device-select"
            :disabled="broadcasting"
          >
            <DeviceOptions :devices="onlineDevices">
              <template #default="{ device }">
                <el-option
                  :label="`${deviceDisplayName(device)} (${device.ip || ''})`"
                  :value="device.id"
                />
              </template>
            </DeviceOptions>
          </el-select>

          <UiButton
            v-if="!broadcasting"
            variant="primary"
            :loading="connecting"
            :disabled="!referenceDeviceId || selectedDeviceIds.length === 0"
            @click="startBroadcast"
          >
            开始广播
          </UiButton>
          <template v-else>
            <el-button
              :type="paused ? 'warning' : 'info'"
              @click="paused = !paused"
            >
              {{ paused ? '恢复广播' : '暂停广播' }}
            </el-button>
            <el-button type="danger" @click="stopBroadcast">结束广播</el-button>
          </template>

          <UiButton :disabled="!broadcasting" @click="toggleFullscreen">全屏</UiButton>
        </div>

        <div ref="videoContainer" class="video-container" :class="{ fullscreen: isFullscreen }">
          <video
            ref="videoEl"
            autoplay
            playsinline
            muted
            :style="{ cursor: broadcasting && !paused ? 'crosshair' : 'default' }"
            @mousemove="onMouseMove"
            @mousedown="onMouseDown"
            @mouseup="onMouseUp"
            @pointerdown="onPointerDown"
            @pointermove="onPointerMove"
            @pointerup="onPointerUp"
            @pointercancel="onPointerUp"
            @wheel.prevent="onWheel"
            @contextmenu.prevent
            @dblclick.prevent="onDblClick"
          />
          <div v-if="!broadcasting" class="placeholder">
            <el-icon :size="64"><Monitor /></el-icon>
            <p>选择参考设备和目标设备后点击"开始广播"</p>
          </div>
          <div v-if="broadcasting" class="status-overlay">
            <el-tag :type="paused ? 'warning' : 'danger'" effect="dark" size="small">
              {{ paused ? '已暂停' : '广播中' }}
            </el-tag>
            <el-tag type="info" effect="plain" size="small">
              {{ activeCount }} / {{ totalCount }} 设备
            </el-tag>
            <el-button
              v-if="isFullscreen"
              size="small"
              type="primary"
              @pointerdown.stop
              @mousedown.stop
              @click="toggleFullscreen"
            >
              退出全屏
            </el-button>
          </div>
        </div>
      </div>

      <!-- 右侧: 设备选择列表 -->
      <div class="device-panel">
        <div class="panel-header">
          <h3>目标设备</h3>
          <div class="panel-actions">
            <UiButton variant="text" size="sm" @click="selectAll">全选</UiButton>
            <UiButton variant="text" size="sm" @click="selectOnline">在线设备</UiButton>
            <el-tooltip
              :content="devicesStore.checkinSessionActive ? '只选择已签到的学生' : '尚未发起签到'"
              placement="top"
            >
              <span>
                <UiButton
                  variant="text"
                  size="sm"
                  :disabled="!devicesStore.checkinSessionActive"
                  @click="selectCheckedIn"
                >
                  仅签到
                </UiButton>
              </span>
            </el-tooltip>
            <UiButton variant="text" size="sm" @click="selectedDeviceIds = []">清空</UiButton>
          </div>
        </div>

        <div class="device-list">
          <el-checkbox-group v-model="selectedDeviceIds" :disabled="broadcasting">
            <template v-if="biGroups.bigscreens.length">
              <div class="dev-group-hd">大屏</div>
              <div
                v-for="d in biGroups.bigscreens"
                :key="d.id"
                class="device-item"
                :class="{ offline: !d.online, reference: d.id === referenceDeviceId }"
              >
                <el-checkbox :value="d.id" :disabled="!d.online">
                  <div class="device-info">
                    <span class="device-name">{{ deviceDisplayName(d) }}</span>
                    <span class="device-ip">{{ d.ip || '' }}</span>
                  </div>
                </el-checkbox>
                <div class="device-status">
                  <el-tag
                    v-if="broadcasting && deviceStatuses[d.id]"
                    :type="deviceStatuses[d.id].active ? 'success' : 'danger'"
                    size="small"
                    effect="plain"
                  >
                    {{ deviceStatuses[d.id].active ? (d.id === referenceDeviceId ? '参考' : '已连接') : '未连接' }}
                  </el-tag>
                  <span v-else-if="d.online" class="online-dot" />
                  <span v-else class="offline-text">离线</span>
                </div>
              </div>
              <el-divider style="margin: 6px 0" />
            </template>
            <div
              v-for="d in biGroups.others"
              :key="d.id"
              class="device-item"
              :class="{ offline: !d.online, reference: d.id === referenceDeviceId }"
            >
              <el-checkbox :value="d.id" :disabled="!d.online">
                <div class="device-info">
                  <span class="device-name">{{ deviceDisplayName(d) }}</span>
                  <span class="device-ip">{{ d.ip || '' }}</span>
                </div>
              </el-checkbox>
              <div class="device-status">
                <el-tag
                  v-if="broadcasting && deviceStatuses[d.id]"
                  :type="deviceStatuses[d.id].active ? 'success' : 'danger'"
                  size="small"
                  effect="plain"
                >
                  {{ deviceStatuses[d.id].active ? (d.id === referenceDeviceId ? '参考' : '已连接') : '未连接' }}
                </el-tag>
                <span v-else-if="d.online" class="online-dot" />
                <span v-else class="offline-text">离线</span>
              </div>
            </div>
          </el-checkbox-group>
        </div>

        <div class="panel-footer">
          已选 {{ selectedDeviceIds.length }} 台设备
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'BroadcastInput' })
import { ref, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import { useDevicesStore } from '@/stores/devices'
import { partitionBigscreen } from '@/stores/deviceLayout'
import { deviceDisplayName } from '@/api/devices'
import { Monitor } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import UiPageHeader from '@/components/ui/UiPageHeader.vue'
import UiButton from '@/components/ui/UiButton.vue'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import { useIsMobile } from '@/utils/responsive'
import {
  createBroadcastSession,
  sendBroadcastSignal,
  sendBroadcastInput,
  destroyBroadcastSession,
  getBroadcastStatus,
} from '@/api/broadcastInput'

const devicesStore = useDevicesStore()
const isMobile = useIsMobile(900)

// --- State ---
const referenceDeviceId = ref('')
const selectedDeviceIds = ref<string[]>([])
const broadcasting = ref(false)
const connecting = ref(false)
const paused = ref(false)
const isFullscreen = ref(false)
const videoEl = ref<HTMLVideoElement | null>(null)
const videoContainer = ref<HTMLDivElement | null>(null)

let sessionId = ''
let peerConnection: RTCPeerConnection | null = null
let inputThrottleTimer: number | null = null
let pendingInputEvents: Array<Record<string, unknown>> = []
let statusTimer: number | null = null

const activeCount = ref(0)
const totalCount = ref(0)
const deviceStatuses = ref<Record<string, { online: boolean; active: boolean; mode: string }>>({})

// --- Computed ---
const onlineDevices = computed(() => devicesStore.devices.filter(d => d.online))
const allDevices = computed(() => {
  // 在线设备排前面
  return [...devicesStore.devices].sort((a, b) => {
    if (a.online === b.online) return 0
    return a.online ? -1 : 1
  })
})
const biGroups = computed(() => partitionBigscreen(allDevices.value))

// --- Device selection helpers ---
// 范围展开走偏好感知(默认剔除大屏);列表里单击勾选大屏仍然放行
function selectAll() {
  selectedDeviceIds.value = devicesStore.commandTargetIds(devicesStore.devices)
}

function selectOnline() {
  selectedDeviceIds.value = devicesStore.commandTargetIds(onlineDevices.value)
}

function selectCheckedIn() {
  const idSet = devicesStore.checkedInDeviceIdSet
  selectedDeviceIds.value = devicesStore.commandTargetIds(
    devicesStore.devices.filter(d => idSet.has(d.id)))
}

// Auto-select reference device when it's selected in the list
watch(referenceDeviceId, (newId) => {
  if (newId && !selectedDeviceIds.value.includes(newId)) {
    selectedDeviceIds.value.push(newId)
  }
})

// ====================================================================
// Broadcast lifecycle
// ====================================================================

async function startBroadcast() {
  if (!referenceDeviceId.value || selectedDeviceIds.value.length === 0) return

  try {
    await ElMessageBox.confirm(
      `即将向 ${selectedDeviceIds.value.length} 台设备广播键鼠操作。\n参考设备: ${referenceDeviceId.value}\n\n确定开始？`,
      '确认广播',
      { type: 'warning', confirmButtonText: '开始', cancelButtonText: '取消' }
    )
  } catch {
    return
  }

  connecting.value = true

  try {
    // 1. 创建广播会话
    const res = await createBroadcastSession(selectedDeviceIds.value, referenceDeviceId.value)
    if (!res.ok) throw new Error('创建广播会话失败')

    sessionId = res.session_id
    activeCount.value = res.active_count
    totalCount.value = res.total_count

    // 2. 建立 WebRTC (参考设备视频流)
    peerConnection = new RTCPeerConnection({
      iceServers: [{ urls: 'stun:stun.l.google.com:19302' }],
    })

    peerConnection.ontrack = (event) => {
      if (videoEl.value && event.streams[0]) {
        videoEl.value.srcObject = event.streams[0]
        setTimeout(() => {
          videoEl.value?.play().catch(() => {})
        }, 500)
      }
    }

    peerConnection.onicecandidate = async (event) => {
      if (event.candidate) {
        try {
          await sendBroadcastSignal(sessionId, {
            type: 'candidate',
            candidate: event.candidate.toJSON(),
          })
        } catch { /* ignore */ }
      }
    }

    peerConnection.onconnectionstatechange = () => {
      const state = peerConnection?.connectionState
      if (state === 'connected') {
        broadcasting.value = true
        connecting.value = false
        ElMessage.success(`广播已开始 (${activeCount.value}/${totalCount.value} 设备)`)
        startStatusPolling()
      } else if (state === 'failed' || state === 'closed') {
        stopBroadcast()
      }
    }

    // 3. SDP exchange
    if (res.sdp_offer) {
      await peerConnection.setRemoteDescription(new RTCSessionDescription(res.sdp_offer))
      const answer = await peerConnection.createAnswer()
      await peerConnection.setLocalDescription(answer)

      await sendBroadcastSignal(sessionId, {
        type: 'answer',
        sdp: answer.sdp,
      })
    }

    // 4. Add ICE candidates
    if (res.ice_candidates) {
      for (const c of res.ice_candidates) {
        try {
          await peerConnection.addIceCandidate(new RTCIceCandidate(c))
        } catch { /* ignore */ }
      }
    }

    // 超时检测
    setTimeout(() => {
      if (!broadcasting.value) {
        connecting.value = false
        ElMessage.warning('连接超时，请重试')
        stopBroadcast()
      }
    }, 15000)

  } catch (err: any) {
    ElMessage.error(err.message || '广播启动失败')
    connecting.value = false
    stopBroadcast()
  }
}

async function stopBroadcast() {
  broadcasting.value = false
  connecting.value = false
  paused.value = false
  stopStatusPolling()

  if (peerConnection) {
    peerConnection.close()
    peerConnection = null
  }

  if (videoEl.value) {
    videoEl.value.srcObject = null
  }

  if (sessionId) {
    destroyBroadcastSession(sessionId).catch(() => {})
    sessionId = ''
  }

  deviceStatuses.value = {}
}

// --- Status polling ---
function startStatusPolling() {
  stopStatusPolling()
  statusTimer = window.setInterval(async () => {
    if (!sessionId) return
    try {
      const status = await getBroadcastStatus(sessionId)
      activeCount.value = status.active_count
      totalCount.value = status.total_count
      deviceStatuses.value = status.devices
    } catch { /* ignore */ }
  }, 5000)
}

function stopStatusPolling() {
  if (statusTimer) {
    clearInterval(statusTimer)
    statusTimer = null
  }
}

// ====================================================================
// Input events — 使用归一化坐标
// ====================================================================

function getVideoNormalizedCoords(e: MouseEvent): { x: number; y: number } | null {
  const video = videoEl.value
  if (!video || !video.videoWidth || !video.videoHeight) return null

  const rect = video.getBoundingClientRect()

  // object-fit: contain 计算
  const videoAspect = video.videoWidth / video.videoHeight
  const containerAspect = rect.width / rect.height

  let renderW: number, renderH: number, offsetX: number, offsetY: number
  if (videoAspect > containerAspect) {
    renderW = rect.width
    renderH = rect.width / videoAspect
    offsetX = 0
    offsetY = (rect.height - renderH) / 2
  } else {
    renderH = rect.height
    renderW = rect.height * videoAspect
    offsetX = (rect.width - renderW) / 2
    offsetY = 0
  }

  const localX = e.clientX - rect.left - offsetX
  const localY = e.clientY - rect.top - offsetY

  if (localX < 0 || localX > renderW || localY < 0 || localY > renderH) return null

  // 归一化到 0.0~1.0
  return {
    x: localX / renderW,
    y: localY / renderH,
  }
}

function queueInput(event: Record<string, unknown>) {
  if (!broadcasting.value || paused.value) return
  pendingInputEvents.push(event)
  flushInputThrottled()
}

function flushInputThrottled() {
  if (inputThrottleTimer) return
  inputThrottleTimer = window.setTimeout(() => {
    inputThrottleTimer = null
    if (pendingInputEvents.length > 0) {
      const batch = pendingInputEvents.splice(0)
      sendBroadcastInput(sessionId, batch).catch(() => {})
    }
  }, 16)
}

function onMouseMove(e: MouseEvent) {
  const coords = getVideoNormalizedCoords(e)
  if (coords) queueInput({ type: 'mousemove', ...coords, normalized: true })
}

function onMouseDown(e: MouseEvent) {
  const coords = getVideoNormalizedCoords(e)
  if (coords) queueInput({ type: 'mousedown', ...coords, button: e.button, normalized: true })
}

function onMouseUp(e: MouseEvent) {
  const coords = getVideoNormalizedCoords(e)
  if (coords) queueInput({ type: 'mouseup', ...coords, button: e.button, normalized: true })
}

let activeTouchPointerId: number | null = null
let lastTouchCoords: { x: number; y: number } | null = null

function onPointerDown(e: PointerEvent) {
  if (e.pointerType !== 'touch' && e.pointerType !== 'pen') return
  if (!broadcasting.value || paused.value) return
  if (activeTouchPointerId !== null && activeTouchPointerId !== e.pointerId) return
  const coords = getVideoNormalizedCoords(e)
  if (!coords) return
  e.preventDefault()
  activeTouchPointerId = e.pointerId
  lastTouchCoords = coords
  try { videoEl.value?.setPointerCapture?.(e.pointerId) } catch { /* ignore */ }
  queueInput({ type: 'mousemove', ...coords, normalized: true })
  queueInput({ type: 'mousedown', ...coords, button: 0, normalized: true })
}

function onPointerMove(e: PointerEvent) {
  if (e.pointerType !== 'touch' && e.pointerType !== 'pen') return
  if (activeTouchPointerId !== e.pointerId) return
  e.preventDefault()
  const coords = getVideoNormalizedCoords(e)
  if (coords) {
    lastTouchCoords = coords
    queueInput({ type: 'mousemove', ...coords, normalized: true })
  }
}

function onPointerUp(e: PointerEvent) {
  if (e.pointerType !== 'touch' && e.pointerType !== 'pen') return
  if (activeTouchPointerId !== e.pointerId) return
  e.preventDefault()
  const coords = getVideoNormalizedCoords(e) || lastTouchCoords
  try { videoEl.value?.releasePointerCapture?.(e.pointerId) } catch { /* ignore */ }
  activeTouchPointerId = null
  lastTouchCoords = null
  if (coords) {
    queueInput({ type: 'mouseup', ...coords, button: 0, normalized: true })
  }
}

function onDblClick(e: MouseEvent) {
  const coords = getVideoNormalizedCoords(e)
  if (coords) queueInput({ type: 'dblclick', ...coords, normalized: true })
}

function onWheel(e: WheelEvent) {
  const clicks = e.deltaY > 0 ? -3 : 3
  queueInput({ type: 'scroll', clicks })
}

function onKeyDown(e: KeyboardEvent) {
  if (!broadcasting.value || paused.value) return
  e.preventDefault()
  e.stopPropagation()
  queueInput({ type: 'keydown', key: e.key, code: e.code })
}

function onKeyUp(e: KeyboardEvent) {
  if (!broadcasting.value || paused.value) return
  e.preventDefault()
  e.stopPropagation()
  queueInput({ type: 'keyup', key: e.key, code: e.code })
}

// --- Fullscreen ---
function toggleFullscreen() {
  const el = videoContainer.value
  if (!el) return
  if (!document.fullscreenElement) {
    el.requestFullscreen().then(() => { isFullscreen.value = true }).catch(() => {})
  } else {
    document.exitFullscreen().catch(() => {})
  }
}

function onFullscreenChange() {
  isFullscreen.value = !!document.fullscreenElement
}

// --- Keyboard listeners ---
function setupKeyboardListeners() {
  window.addEventListener('keydown', onKeyDown)
  window.addEventListener('keyup', onKeyUp)
}

function removeKeyboardListeners() {
  window.removeEventListener('keydown', onKeyDown)
  window.removeEventListener('keyup', onKeyUp)
}

watch(broadcasting, (val) => {
  if (val) setupKeyboardListeners()
  else removeKeyboardListeners()
})

onMounted(() => {
  document.addEventListener('fullscreenchange', onFullscreenChange)
})

onBeforeUnmount(() => {
  document.removeEventListener('fullscreenchange', onFullscreenChange)
  stopBroadcast()
  removeKeyboardListeners()
})
</script>

<style scoped lang="scss">
.broadcast-input-page {
  padding: 24px;
  height: 100%;
  display: flex;
  flex-direction: column;
}

.main-layout {
  display: flex;
  gap: 20px;
  flex: 1;
  min-height: 0;
}

.video-panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.mobile-tip {
  margin-bottom: 12px;
}

.control-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}

.ref-device-select {
  width: 260px;
}

.video-container {
  position: relative;
  background: #000;
  border-radius: 8px;
  overflow: hidden;
  flex: 1;
  min-height: 400px;
  display: flex;
  align-items: center;
  justify-content: center;

  &.fullscreen {
    border-radius: 0;
  }

  video {
    width: 100%;
    height: 100%;
    object-fit: contain;
    outline: none;
    touch-action: none;
  }
}

.placeholder {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 16px;
  color: var(--text-muted);

  .el-icon {
    opacity: 0.3;
  }

  p {
    font-size: 14px;
    opacity: 0.5;
  }
}

.status-overlay {
  position: absolute;
  top: 12px;
  left: 12px;
  display: flex;
  gap: 8px;
  z-index: 10;
}

// --- Device panel ---
.device-panel {
  width: 300px;
  flex-shrink: 0;
  background: var(--bg-panel);
  border: 1px solid var(--border-color);
  border-radius: 8px;
  display: flex;
  flex-direction: column;
}

.panel-header {
  padding: 16px 16px 12px;
  border-bottom: 1px solid var(--border-color);
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;

  h3 {
    font-size: 15px;
    font-weight: 600;
    color: var(--text-primary);
    margin: 0;
  }

  .panel-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
  }
}

.device-list {
  flex: 1;
  overflow-y: auto;
  padding: 8px 0;

  .el-checkbox-group {
    display: flex;
    flex-direction: column;
  }
}

.dev-group-hd {
  font-size: 12px;
  color: var(--text-muted);
  padding: 4px 0 4px 16px;
}

.device-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 16px;
  transition: background 0.15s;

  &:hover {
    background: var(--bg-hover);
  }

  &.offline {
    opacity: 0.5;
  }

  &.reference {
    background: rgba(59, 130, 246, 0.08);
  }

  .el-checkbox {
    flex: 1;
    min-width: 0;
  }
}

.device-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;

  .device-name {
    font-size: 13px;
    font-weight: 500;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .device-ip {
    font-size: 11px;
    color: var(--text-muted);
  }
}

.device-status {
  flex-shrink: 0;
  margin-left: 8px;
}

.online-dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--success);
}

.offline-text {
  font-size: 11px;
  color: var(--text-muted);
}

.panel-footer {
  padding: 12px 16px;
  border-top: 1px solid var(--border-color);
  font-size: 13px;
  color: var(--text-muted);
  text-align: center;
}

@media (max-width: 900px) {
  .broadcast-input-page {
    padding: 8px;
    height: auto;
    min-height: 100%;
  }

  .main-layout {
    flex-direction: column;
    gap: 10px;
    flex: none;
  }

  .ref-device-select {
    width: 100%;
  }

  .device-panel {
    width: 100%;
    max-height: none;
  }

  .device-list {
    overflow-y: visible;
  }

  .video-container {
    min-height: 220px;
    aspect-ratio: 16 / 10;
  }
}
</style>

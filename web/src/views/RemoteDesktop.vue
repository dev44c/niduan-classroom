<template>
  <div
    class="remote-desktop-page"
    :class="{
      embedded: isEmbedded,
      'route-embed': isRouteEmbed,
      'drawer-preview': isDrawerPreview,
    }"
  >
    <div v-if="!isEmbedded && !isDrawerPreview" class="page-header">
      <h2>远程桌面</h2>
    </div>

    <!-- ============ 统一控制栏 ============ -->
    <UiToolbar v-show="!isDrawerPreview" class="control-bar">
      <!-- 模式 + 设备 + 连接 -->
      <el-radio-group v-model="activeTab" size="small" :disabled="isConnected || isConnecting">
        <el-radio-button value="webrtc">WebRTC · 低延迟</el-radio-button>
        <el-radio-button value="vnc">VNC · 兼容</el-radio-button>
      </el-radio-group>

      <el-select
        v-model="selectedDeviceId" placeholder="选择设备" filterable size="small"
        style="width: 220px" :disabled="isConnected || isConnecting"
      >
        <DeviceOptions :devices="deviceOptions" :is-bigscreen="isBigscreenOpt">
          <template #default="{ device }">
            <el-option :label="device.label" :value="device.id" :disabled="!device.online" />
          </template>
        </DeviceOptions>
      </el-select>

      <UiButton v-if="!isConnected" variant="primary" size="sm" :loading="isConnecting" :disabled="!selectedDeviceId" @click="connect">
        {{ isConnecting ? connectStage : '连接' }}
      </UiButton>
      <el-button v-else type="danger" size="small" @click="userDisconnect">断开</el-button>

      <el-divider direction="vertical" />

      <!-- 控制模式：仅观看 / 协同控制 / 独占控制 -->
      <el-dropdown trigger="click" :disabled="!isConnected" @command="applyControlMode">
        <el-button
          size="small" plain
          :type="controlMode === 'teacher_only' ? 'danger' : (controlMode === 'shared' ? 'success' : 'info')"
          :disabled="!isConnected"
        >
          <el-icon>
            <Lock v-if="controlMode === 'teacher_only'" />
            <Mouse v-else-if="controlMode === 'shared'" />
            <View v-else />
          </el-icon>
          <span style="margin-left:4px">{{ CONTROL_MODE_META[controlMode].label }}</span>
          <el-icon class="el-icon--right"><ArrowDown /></el-icon>
        </el-button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="view_only">仅观看</el-dropdown-item>
            <el-dropdown-item command="shared">协同控制</el-dropdown-item>
            <el-dropdown-item command="teacher_only" divided>独占控制（锁学生键鼠）</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>

      <!-- 画质 -->
      <el-dropdown trigger="click" @command="onTierCommand" :disabled="!isConnected && !isConnecting">
        <el-button size="small" :disabled="!isConnected">
          <el-icon><VideoCamera /></el-icon>
          <span style="margin-left:4px">画质：{{ tierLabel }}</span>
          <el-icon class="el-icon--right"><ArrowDown /></el-icon>
        </el-button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="smooth">流畅（15fps）</el-dropdown-item>
            <el-dropdown-item command="balanced">均衡（24fps）</el-dropdown-item>
            <el-dropdown-item command="hd">高清（30fps）</el-dropdown-item>
            <el-dropdown-item command="ultra">原画（30fps）</el-dropdown-item>
            <el-dropdown-item command="custom" divided>自定义…</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>

      <!-- 显示器 -->
      <el-select
        v-model="selectedMonitor" size="small" style="width: 120px"
        :disabled="!isConnected || monitors.length <= 1" placeholder="显示器" @change="onMonitorChange"
      >
        <el-option v-for="m in monitors" :key="m.index" :label="m.label" :value="m.index" />
      </el-select>
    </UiToolbar>

    <!-- ============ 第二行：工具 ============ -->
    <UiToolbar v-show="!isDrawerPreview" class="control-bar">
      <!-- 组合键 -->
      <el-dropdown trigger="click" @command="onComboCommand">
        <el-button size="small" :disabled="!isConnected">
          <el-icon><Operation /></el-icon>
          <span style="margin-left:4px">组合键</span>
          <el-icon class="el-icon--right"><ArrowDown /></el-icon>
        </el-button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item v-for="c in COMBOS" :key="c.label" :command="c.label">{{ c.label }}</el-dropdown-item>
            <el-dropdown-item command="__sas__" divided>Ctrl+Alt+Del</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>

      <!-- 剪贴板 / 声音 / 录制 / 传文件 / 全屏 -->
      <el-tooltip content="双向剪贴板同步" placement="bottom">
        <el-button size="small" :type="clipboardEnabled ? 'primary' : 'default'" plain circle @click="clipboardEnabled = !clipboardEnabled">
          <el-icon><DocumentCopy /></el-icon>
        </el-button>
      </el-tooltip>
      <el-tooltip v-if="!isVnc" :content="audioEnabled ? '关闭远端声音（实时切换）' : '开启远端声音（实时切换）'" placement="bottom">
        <el-button size="small" :type="audioEnabled ? 'primary' : 'default'" plain circle @click="toggleAudio">
          <el-icon><Headset v-if="audioEnabled" /><Mute v-else /></el-icon>
        </el-button>
      </el-tooltip>
      <el-tooltip v-if="!isVnc" :content="recording ? `停止录制并保存（${recordingStatusText || '录制中'}）` : '录制本次画面（优先无损 MP4）'" placement="bottom">
        <el-button size="small" :type="recording ? 'danger' : 'default'" plain circle :disabled="!connected" @click="toggleRecording">
          <el-icon><VideoPlay v-if="!recording" /><VideoPause v-else /></el-icon>
        </el-button>
      </el-tooltip>
      <el-tooltip content="向该设备投送文件（新标签页打开）" placement="bottom">
        <el-button size="small" plain circle :disabled="!selectedDeviceId" @click="openFileTransfer">
          <el-icon><FolderOpened /></el-icon>
        </el-button>
      </el-tooltip>
      <el-button v-if="isTouch" size="small" :type="kbActive ? 'primary' : 'default'" plain :disabled="!isConnected" @click="toggleKeyboard">
        键盘
      </el-button>
      <el-button size="small" :disabled="!isConnected" @click="toggleFullscreen">
        <el-icon><FullScreen /></el-icon>
      </el-button>

      <template v-if="!isMobile">
        <span class="scroll-speed-label">滚轮</span>
        <el-slider v-model="scrollSpeed" :min="1" :max="100" :step="1" style="width: 90px" />
      </template>
    </UiToolbar>

    <!-- ============ 状态条 ============ -->
    <div v-if="isConnected && !isDrawerPreview" class="status-bar">
      <span class="dot" :class="statusClass" />
      <span class="dev-name">{{ selectedDeviceName }}</span>
      <template v-if="!isVnc">
        <span class="metric">RTT {{ stats.rtt != null ? stats.rtt + 'ms' : '—' }}</span>
        <span class="metric">{{ stats.fps != null ? stats.fps + 'fps' : '—' }}</span>
        <span class="metric">{{ stats.resolution || '—' }}</span>
        <span v-if="stats.bitrate" class="metric">{{ stats.bitrate }}</span>
      </template>
      <span v-else class="metric">VNC 兼容模式</span>
      <button
        v-if="!isVnc && recording"
        type="button"
        class="rec-pill"
        title="点击停止录制并保存"
        @click="toggleRecording"
      >
        <span class="rec-dot" />
        <span>REC {{ recordingStatusText }}</span>
        <span v-if="recordingModeLabel" class="rec-mode">{{ recordingModeLabel }}</span>
      </button>
      <span v-if="reconnecting" class="metric reconnecting">重连中…（{{ reconnectAttempt }}/{{ MAX_RECONNECT }}）</span>
    </div>

    <!-- ============ 视口 ============ -->
    <!-- WebRTC -->
    <div
      v-show="activeTab === 'webrtc'"
      ref="webrtcContainer" class="video-container" :class="{ fullscreen: isFullscreen }"
      tabindex="0" @keydown="onKeyDown" @keyup="onKeyUp" @mousemove="onFsMouseMove" @mouseleave="cancelFsDwell"
    >
      <img
        v-if="posterUrl && !hasVideoFrame"
        :src="posterUrl"
        class="rd-poster"
        alt=""
      />
      <video
        ref="videoEl" autoplay playsinline :muted="!audioEnabled"
        :class="{ 'is-poster-hidden': (!!posterUrl || isDrawerPreview) && !hasVideoFrame }"
        :style="{ cursor: inputEnabled && connected ? (videoDims.width > 0 && cursorOverlay.vis && cursorPngUrl ? 'none' : 'crosshair') : 'default' }"
        @loadedmetadata="onVideoMetadata" @loadeddata="onVideoFrameReady" @resize="syncVideoDims" @playing="onVideoFrameReady"
        @mousemove="onMouseMove" @mousedown.stop="onMouseDown" @wheel="onWheel" @contextmenu.prevent
      />
      <img
        v-show="connected && videoDims.width > 0 && cursorOverlay.vis && cursorPngUrl"
        :src="cursorPngUrl"
        class="remote-cursor"
        :style="cursorStyle"
        draggable="false"
        @load="onCursorImgLoad"
      />
      <!-- 抽屉内嵌态：只显示简洁的主题自适应「正在获取屏幕…」，不暴露远程连接流程细节 -->
      <template v-if="isDrawerPreview">
        <div
          v-if="!connected && webrtcFailed && !connecting && !reconnecting"
          class="rd-drawer-failed"
        >
          <span>未能获取实时画面</span>
          <el-button size="small" type="primary" plain @click="connect">重试</el-button>
        </div>
        <div
          v-else-if="(!connected || !hasVideoFrame) && !!posterUrl"
          class="rd-preview-badge"
        >
          <span class="rd-preview-dot" />
          <span>正在获取屏幕…</span>
        </div>
        <div
          v-else-if="!connected || !hasVideoFrame"
          class="rd-drawer-loading"
        >
          <span class="rd-loading-ring" />
          <span>正在获取屏幕…</span>
        </div>
      </template>
      <RemoteConnectingOverlay
        v-else-if="!connected"
        :state="webrtcOverlayState"
        mode="webrtc"
        :device-name="selectedDeviceName"
        :attempt="reconnectAttempt"
        :max-attempts="MAX_RECONNECT"
        @retry="connect"
      />
      <!-- 触屏/移动端全屏顶部轻量常驻入口：不依赖 hover/mousemove 也能随时唤出工具栏或退出全屏 -->
      <div
        v-if="isFullscreen && (isTouch || isMobile) && !fsToolbarShown"
        class="fs-touch-pill"
        @touchstart.stop
        @mousedown.stop
      >
        <el-button size="small" @click="toggleFsToolbar">工具栏</el-button>
        <el-button size="small" type="primary" @click="toggleFullscreen">退出全屏</el-button>
      </div>
      <!-- 全屏顶部 2 秒悬停进度条与无遮挡轻量提示 -->
      <div v-if="isFullscreen && !isVnc && recording && !fsToolbarShown" class="fs-rec-badge" aria-live="polite">
        <span class="rec-dot" />
        <span>REC {{ recordingStatusText }}</span>
      </div>
      <div v-if="isFullscreen && fsDwellActive" class="fs-dwell-track" aria-hidden="true">
        <div class="fs-dwell-fill" :style="{ width: fsDwellProgress + '%' }" />
      </div>
      <div v-if="isFullscreen && fsDwellActive" class="fs-dwell-hint">
        顶部停留 {{ fsDwellRemainSec }}s 呼出工具栏
      </div>
      <transition name="fade">
        <div v-if="isFullscreen && fsEntryToastVisible" class="fs-entry-toast">
          已进入全屏 · 鼠标停留在最顶部 2 秒呼出工具栏 · 按 Esc 退出
        </div>
      </transition>
      <!-- 全屏悬浮工具条（鼠标在顶部 14px 停留满 2 秒后显现，跟随主题色） -->
      <transition name="fade">
        <div
          v-if="isFullscreen && fsToolbarShown"
          class="fs-toolbar"
          @mouseenter="onFsToolbarEnter"
          @mouseleave="onFsToolbarLeave"
          @touchstart.stop
          @mousedown.stop
        >
          <div class="fs-identity">
            <span class="fs-name">{{ selectedDeviceName }}</span>
            <span v-if="fsSecondaryName" class="fs-sub-tag">{{ fsSecondaryName }}</span>
          </div>
          <span class="fs-sep" />
          <div class="fs-mode-seg" role="tablist" aria-label="控制模式">
            <button
              v-for="m in FS_MODE_OPTIONS"
              :key="m.mode"
              type="button"
              class="fs-mode-btn"
              :class="{ active: controlMode === m.mode }"
              :data-mode="m.mode"
              @click="applyControlMode(m.mode)"
            >
              {{ CONTROL_MODE_META[m.mode].label }}
            </button>
          </div>
          <el-dropdown trigger="click" :teleported="false" :disabled="!inputEnabled" @visible-change="onFsMenuVisibleChange" @command="onComboCommand">
            <el-button size="small" :disabled="!inputEnabled">组合键<el-icon class="el-icon--right"><ArrowDown /></el-icon></el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item v-for="c in COMBOS" :key="c.label" :command="c.label">{{ c.label }}</el-dropdown-item>
                <el-dropdown-item command="__sas__" divided>Ctrl+Alt+Del</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
          <el-dropdown trigger="click" :teleported="false" @visible-change="onFsMenuVisibleChange" @command="onTierCommand">
            <el-button size="small">画质：{{ tierLabel }}<el-icon class="el-icon--right"><ArrowDown /></el-icon></el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="smooth">流畅（15fps）</el-dropdown-item>
                <el-dropdown-item command="balanced">均衡（24fps）</el-dropdown-item>
                <el-dropdown-item command="hd">高清（30fps）</el-dropdown-item>
                <el-dropdown-item command="ultra">原画（30fps）</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
          <el-button
            v-if="!isVnc"
            size="small"
            :type="audioEnabled ? 'primary' : 'default'"
            :plain="!audioEnabled"
            :disabled="!connected"
            @click="toggleAudio"
          >
            {{ audioEnabled ? '声音：开' : '声音：关' }}
          </el-button>
          <el-button
            v-if="!isVnc"
            size="small"
            :type="recording ? 'danger' : 'default'"
            :plain="!recording"
            :disabled="!connected"
            @click="toggleRecording"
          >
            <span v-if="recording" class="rec-dot in-btn" />
            {{ recording ? `停止 ${recordingStatusText}` : '录制' }}
          </el-button>
          <el-button size="small" :type="fsToolbarPinned ? 'primary' : 'default'" plain @click="toggleFsPin">
            {{ fsToolbarPinned ? '已固定' : '固定' }}
          </el-button>
          <el-button size="small" plain @click="hideFsToolbar">收起</el-button>
          <el-button size="small" type="primary" @click="toggleFullscreen">退出全屏</el-button>
          <el-button v-if="!props.drawerPreview" size="small" type="danger" plain @click="userDisconnect">断开</el-button>
        </div>
      </transition>
    </div>

    <!-- VNC -->
    <div
      v-show="activeTab === 'vnc'"
      ref="vncContainer" class="vnc-container" :class="{ fullscreen: isFullscreen }"
    >
      <div ref="vncCanvas" class="vnc-canvas"></div>
      <div
        v-if="isFullscreen"
        class="fs-touch-pill"
        @touchstart.stop
        @mousedown.stop
      >
        <el-button size="small" type="primary" @click="toggleFullscreen">退出全屏</el-button>
        <el-button size="small" type="danger" @click="userDisconnect">断开</el-button>
      </div>
      <RemoteConnectingOverlay
        v-if="!vncConnected"
        :state="vncOverlayState"
        mode="vnc"
        :device-name="selectedDeviceName"
        @retry="connect"
      />
    </div>

    <!-- 软键盘捕获（隐藏输入框；移动端点"键盘"聚焦弹出系统键盘） -->
    <input
      ref="kbInput" class="kb-capture" type="text"
      autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false"
      @input="onKbInput" @keydown="onKbKeydown"
      @compositionstart="composing = true" @compositionend="onKbCompEnd"
      @blur="kbActive = false"
    />
  </div>
</template>

<script lang="ts">
const cachedIceServersState: { data: RTCIceServer[] | null; expiresAt: number; version: number } = {
  data: null,
  expiresAt: 0,
  version: -1,
}
let sharedIceServersInflight: Promise<RTCIceServer[]> | null = null

export function resetIceServersCacheForTest() {
  cachedIceServersState.data = null
  cachedIceServersState.expiresAt = 0
  cachedIceServersState.version = -1
  sharedIceServersInflight = null
}
</script>

<script setup lang="ts">
import { ref, reactive, computed, onBeforeUnmount, onMounted, nextTick, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useDevicesStore } from '@/stores/devices'
import { useAdminWebSocketStore } from '@/stores/adminWebSocket'
import { deviceFriendlyName } from '@/api/devices'
import UiButton from '@/components/ui/UiButton.vue'
import UiToolbar from '@/components/ui/UiToolbar.vue'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import RemoteConnectingOverlay from '@/components/remote/RemoteConnectingOverlay.vue'
import { createWsTicket } from '@/api/auth'
import { createLatestRequest } from '@/utils/latestRequest'
import {
  RemoteDesktopRecorder,
  formatRecordingDuration,
  formatRecordingBytes,
  shouldUseEncodedInsertableStreamsConfig,
  type RecordingStopReason,
} from '@/utils/remoteRecorder'
import {
  FullScreen, Mouse, View, VideoCamera, ArrowDown, Operation,
  DocumentCopy, Headset, Mute, VideoPlay, VideoPause, FolderOpened, Lock,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  createSession, destroySession, sendSignal, sendInputEvents, getRemoteClipboard,
  setSessionParams, listSessionMonitors, getIceServers, setControlMode, type ControlMode,
} from '@/api/remotedesktop'
import { getIceServersCacheVersion, normalizeIceServers } from '@/utils/iceServers'

defineOptions({ name: 'RemoteDesktop' })

const props = withDefaults(defineProps<{
  deviceId?: string
  deviceName?: string
  computerName?: string
  embed?: boolean
  autoconnect?: boolean
  initialControlMode?: ControlMode
  initialClipboard?: boolean
  drawerPreview?: boolean
  posterUrl?: string
  silentConnectToast?: boolean
}>(), {
  deviceId: undefined,
  deviceName: '',
  computerName: '',
  embed: false,
  autoconnect: false,
  initialControlMode: 'shared',
  initialClipboard: undefined,
  drawerPreview: false,
  posterUrl: '',
  silentConnectToast: false,
})

const emit = defineEmits<{
  (e: 'state-change', payload: {
    connected: boolean
    connecting: boolean
    failed: boolean
    mode: 'webrtc' | 'vnc'
    controlMode: ControlMode
    tier: Tier
    tierLabel: string
    fps: number | null
    rtt: number | null
    monitors: { index: number; label: string }[]
    selectedMonitor: number
    clipboardEnabled: boolean
    audioEnabled: boolean
    recording: boolean
    recordingStatusText?: string
    recordingModeLabel?: string
    scrollSpeed: number
    kbActive: boolean
    isTouch: boolean
  }): void
  (e: 'webrtc-failed', reason?: string): void
}>()

const route = useRoute()
const devicesStore = useDevicesStore()
const adminWs = useAdminWebSocketStore()
// 谓词须为常量:内联箭头每次渲染换新身份,会击穿 DeviceOptions 的分组缓存
// (本页会话中 stats 每秒刷新触发重渲染,尤其不能内联)
const isBigscreenOpt = (o: { id: string }) => devicesStore.bigscreenIdSet.has(o.id)

const activeTab = ref<'webrtc' | 'vnc'>('webrtc')
const selectedDeviceId = ref(props.deviceId ?? ((route.query.device as string) || ''))
const isRouteEmbed = computed(() => !props.deviceId && String(route.query.embed || '') === '1')
const isEmbedded = computed(() => props.embed || String(route.query.embed || '') === '1')

// --- 连接状态 ---
const connected = ref(false)
const connecting = ref(false)
const vncConnected = ref(false)
const vncConnecting = ref(false)
const connectStage = ref('连接中…')
const hasVideoFrame = ref(false)

// 结构化连接阶段，驱动黑屏覆盖层动画（与 connectStage 文案并行维护）
type ConnPhase = 'creating' | 'negotiating' | 'waiting'
const connectPhase = ref<ConnPhase>('creating')
const webrtcFailed = ref(false)   // 超时/失败后持久显示「连接失败 + 重试」
const vncFailed = ref(false)

const isVnc = computed(() => activeTab.value === 'vnc')
const isConnected = computed(() => (isVnc.value ? vncConnected.value : connected.value))
const isConnecting = computed(() => (isVnc.value ? vncConnecting.value : connecting.value))
const isFullscreen = ref(false)
const isDrawerPreview = computed(() => props.drawerPreview && !isFullscreen.value)

// 覆盖层状态：reconnecting/connecting 优先，其次 failed，否则 idle
const webrtcOverlayState = computed(() => {
  if (reconnecting.value) return 'reconnecting'
  if (connecting.value) return connectPhase.value
  if (webrtcFailed.value) return 'failed'
  return 'idle'
})
const vncOverlayState = computed(() => {
  if (vncConnecting.value) return connectPhase.value
  if (vncFailed.value) return 'failed'
  return 'idle'
})

// --- 控制选项 ---
// --- 三态控制模式：仅观看 / 协同控制 / 独占控制 ---
const controlMode = ref<ControlMode>(props.initialControlMode)   // 默认协同控制，抽屉预览传 view_only
// 老师是否发输入(轴A)：view_only 不发；shared/teacher_only 发
const inputEnabled = computed(() => controlMode.value !== 'view_only')

const FS_MODE_OPTIONS: Array<{ mode: ControlMode }> = [
  { mode: 'view_only' },
  { mode: 'shared' },
  { mode: 'teacher_only' },
]

const CONTROL_MODE_META: Record<ControlMode, { label: string; tip: string }> = {
  view_only: { label: '仅观看', tip: '老师只看，学生自由操作' },
  shared: { label: '协同控制', tip: '老师和学生同时控制' },
  teacher_only: { label: '独占控制', tip: '仅老师操作，学生键鼠已锁定' },
}

// 切换控制模式：更新 VNC viewOnly + (已连接时)下发到客户端
async function applyControlMode(mode: ControlMode) {
  const prev = controlMode.value
  controlMode.value = mode
  if (rfbInstance) rfbInstance.viewOnly = mode === 'view_only'
  const sid = activeTab.value === 'vnc' ? vncSessionId : sessionId
  if (sid && isConnected.value) {
    try {
      await setControlMode(sid, mode)
      if (mode === 'teacher_only') ElMessage.success('已切换为独占控制，学生键鼠已锁定')
      if (mode !== 'view_only') nextTick(() => webrtcContainer.value?.focus())
    } catch {
      // 下发失败：回滚 UI，避免显示"已锁定"但实际未锁的误导状态
      controlMode.value = prev
      if (rfbInstance) rfbInstance.viewOnly = prev === 'view_only'
      ElMessage.error('切换控制模式失败')
    }
  } else if (mode !== 'view_only' && connected.value) {
    nextTick(() => webrtcContainer.value?.focus())
  }
}

// 仅观看→协同控制→独占控制→仅观看
function cycleControlMode() {
  const order: ControlMode[] = ['view_only', 'shared', 'teacher_only']
  const next = order[(order.indexOf(controlMode.value) + 1) % order.length]
  applyControlMode(next)
}
const audioEnabled = ref(false)
const clipboardEnabled = ref(props.initialClipboard !== undefined ? props.initialClipboard : true)
const scrollSpeed = ref(Number(localStorage.getItem('rd_scroll_speed')) || 65)
const recording = ref(false)
const recordingElapsedMs = ref(0)
const recordingBytes = ref(0)
const recordingModeLabel = ref('')
const recordingStatusText = computed(() => {
  if (!recording.value) return ''
  const dur = formatRecordingDuration(recordingElapsedMs.value)
  const size = recordingBytes.value > 0 ? ` · ${formatRecordingBytes(recordingBytes.value)}` : ''
  return `${dur}${size}`
})

// --- 移动端 ---
// 仅当主指针是粗指针(触摸/触控笔)时才算触摸设备：避免带触摸屏却用鼠标操作的
// Windows 笔记本被误判 → 误弹触控提示语、误显示「键盘」按钮。
const isTouch = ref(
  typeof window.matchMedia === 'function'
    ? window.matchMedia('(pointer: coarse)').matches
    : (('ontouchstart' in window) || (navigator.maxTouchPoints || 0) > 0),
)
const isMobile = ref(window.innerWidth < 768)
const kbInput = ref<HTMLInputElement | null>(null)
const kbActive = ref(false)
let composing = false
let gestureHintShown = false

// --- 画质档位 ---
type Tier = 'smooth' | 'balanced' | 'hd' | 'ultra' | 'custom'
const TIERS: Record<string, { label: string; fps: number; quality: number; width: number; height: number }> = {
  smooth: { label: '流畅', fps: 15, quality: 55, width: 1280, height: 720 },
  balanced: { label: '均衡', fps: 24, quality: 72, width: 1920, height: 1080 },
  hd: { label: '高清', fps: 30, quality: 88, width: 2560, height: 1440 },
  ultra: { label: '原画', fps: 30, quality: 95, width: 3840, height: 2160 },
}
const savedTier = localStorage.getItem('rd_tier') || ''
const initialTier: Tier =
  savedTier === 'custom' || Object.prototype.hasOwnProperty.call(TIERS, savedTier)
    ? (savedTier as Tier)
    : 'hd'
const tier = ref<Tier>(initialTier)
const custom = reactive({ fps: 30, quality: 85, width: 1920, height: 1080 })
const tierLabel = computed(() => (tier.value === 'custom' ? '自定义' : TIERS[tier.value].label))
function currentParams() {
  if (tier.value === 'custom') return { fps: custom.fps, quality: custom.quality, max_width: custom.width, max_height: custom.height }
  const t = TIERS[tier.value]
  return { fps: t.fps, quality: t.quality, max_width: t.width, max_height: t.height }
}

// --- 显示器 ---
const monitors = ref<{ index: number; label: string }[]>([])
const selectedMonitor = ref<number>(1)

// --- 状态指标 ---
const stats = reactive<{ rtt: number | null; fps: number | null; resolution: string; bitrate: string }>({
  rtt: null, fps: null, resolution: '', bitrate: '',
})
const statusClass = computed(() => {
  if (stats.rtt == null) return 'ok'
  if (stats.rtt > 200) return 'bad'
  if (stats.rtt > 80) return 'warn'
  return 'ok'
})

// --- 组合键 (下发注入器键名) ---
const COMBOS = [
  { label: 'Win', keys: ['win'] },
  { label: 'Alt+Tab', keys: ['alt', 'tab'] },
  { label: 'Esc', keys: ['escape'] },
  { label: 'Alt+F4', keys: ['alt', 'f4'] },
  { label: '任务管理器', keys: ['ctrl', 'shift', 'escape'] },
  { label: 'PrtSc', keys: ['printscreen'] },
]

// --- 设备列表 ---
const deviceOptions = computed(() =>
  devicesStore.devices.map(d => ({
    id: d.id,
    online: !!d.online,
    label: `${deviceFriendlyName(d)}${d.name && d.bound_student_name ? ' (' + d.name + ')' : ''}${d.ip ? ' · ' + d.ip : ''}${d.online ? '' : ' · 离线'}`,
  })),
)
const selectedDeviceObj = computed(() =>
  devicesStore.devices.find(x => x.id === selectedDeviceId.value) || null,
)
// 优先展示已签到学生姓名，未签到时展示计算机名；仅当两者都缺失时才兜底设备 ID
const selectedDeviceName = computed(() => {
  const d = selectedDeviceObj.value
  if (d) return deviceFriendlyName(d)
  const explicitName = props.deviceName.trim()
  if (explicitName) return explicitName
  const explicitPc = props.computerName.trim()
  if (explicitPc) return explicitPc
  return selectedDeviceId.value
})
// 已签到且同时具备计算机名时，全屏栏可并列显示轻量计算机名副标
const fsSecondaryName = computed(() => {
  const d = selectedDeviceObj.value
  const pc = (d?.name || props.computerName || '').trim()
  if (!pc || pc === selectedDeviceName.value) return ''
  const hasStudent = Boolean(d?.bound_student_name?.trim() || props.deviceName.trim())
  return hasStudent ? pc : ''
})

// --- 模块级（非响应式）句柄 ---
let sessionId = ''
let vncSessionId = ''
let peerConnection: RTCPeerConnection | null = null
let inputChannel: RTCDataChannel | null = null
let rfbInstance: any = null
let isUnmounted = false
let connectSeq = 0
let mouseDownInViewport = false

// 解耦光标覆盖层（客户端不再烘焙光标时，浏览器侧自绘）
const cursorOverlay = ref<{ x: number; y: number; vis: boolean }>({ x: 0, y: 0, vis: false })
const cursorPngUrl = ref<string>('')          // object URL of the current cursor PNG
const cursorHotspot = ref<{ hx: number; hy: number }>({ hx: 0, hy: 0 })
const cursorSize = ref<{ w: number; h: number }>({ w: 32, h: 32 })
const cursorSourceDims = ref<{ cw: number; ch: number }>({ cw: 0, ch: 0 })
const videoDims = reactive({ width: 0, height: 0 })
// 视频显示尺寸/元数据变化时需要重新计算覆盖层位置（光标本身没动时服务端不会推 pos），
// resize / 全屏切换 / 视频元数据就绪都会 bump 这个 tick 让 cursorStyle 重新求值
const cursorLayoutTick = ref(0)
let cursorSizeExplicit = false
let cursorResizeObserver: ResizeObserver | null = null
let cursorChannel: RTCDataChannel | null = null

let inputThrottleTimer: number | null = null
let pendingInputEvents: Array<Record<string, unknown>> = []
let clipboardPullTimer: number | null = null
let clipboardPushTimer: number | null = null
let lastRemoteClipboard = ''
let lastLocalClipboard = ''
let statsTimer: number | null = null
let connectTimeoutTimer: number | null = null
let candidatePollTimer: number | null = null

let remoteMediaStream: MediaStream | null = null
let lastVideoBitrateBps = 0

// 重连
const MAX_RECONNECT = 5
const reconnecting = ref(false)
const reconnectAttempt = ref(0)
let intentionalDisconnect = false
let reconnectTimer: number | null = null
let disconnectedWatchdogTimer: number | null = null
let activeConnEpoch: number | null = null
let waitingForDeviceOnline = false
let everConnectedInSession = false
let unsubDeviceStatus: (() => void) | null = null

function clearDisconnectedWatchdog() {
  if (disconnectedWatchdogTimer) {
    clearTimeout(disconnectedWatchdogTimer)
    disconnectedWatchdogTimer = null
  }
}

// 全屏悬浮工具条：仅当鼠标在顶部 14px 内连续停留 2 秒后显现，避免遮挡目标桌面顶部标签栏
const FS_DWELL_MS = 2000
const FS_TOP_ENTER_Y = 14
const FS_TOP_LEAVE_Y = 20
const FS_HIDE_DELAY_MS = 1500

const fsToolbarVisible = ref(false)
const fsToolbarPinned = ref(false)
const fsDwellActive = ref(false)
const fsDwellProgress = ref(0)
const fsDwellRemainSec = ref('2.0')
const fsEntryToastVisible = ref(false)
const fsToolbarShown = computed(() => fsToolbarVisible.value || fsToolbarPinned.value)

let fsToolbarHovered = false
let fsMenuOpenCount = 0
let fsHideTimer: number | null = null
let fsDwellTimer: number | null = null
let fsDwellTickTimer: number | null = null
let fsDwellStartedAt = 0
let fsEntryToastTimer: number | null = null

const videoEl = ref<HTMLVideoElement | null>(null)
const webrtcContainer = ref<HTMLDivElement | null>(null)
const vncContainer = ref<HTMLDivElement | null>(null)
const vncCanvas = ref<HTMLDivElement | null>(null)

function syncVideoDims() {
  const v = videoEl.value
  videoDims.width = v?.videoWidth || 0
  videoDims.height = v?.videoHeight || 0
  cursorLayoutTick.value++
}

function onVideoMetadata() {
  syncVideoDims()
  const v = videoEl.value
  if (v && v.videoWidth > 0) {
    hasVideoFrame.value = true
  }
  if (v && v.paused) {
    tryPlayVideo(v)
  }
}

function onVideoFrameReady() {
  syncVideoDims()
  const v = videoEl.value
  if (v && v.videoWidth > 0) {
    hasVideoFrame.value = true
  }
}

function onCursorImgLoad(e: Event) {
  if (cursorSizeExplicit) return
  const img = e.target as HTMLImageElement | null
  if (img && img.naturalWidth > 0 && img.naturalHeight > 0) {
    cursorSize.value = { w: img.naturalWidth, h: img.naturalHeight }
  }
}

// 光标覆盖层位置：把归一化坐标映射到 object-fit:contain letterbox 后的像素坐标
const cursorStyle = computed(() => {
  // 在任何早退分支之前读取全部响应式依赖，防止首次求值走早退导致依赖追踪丢失
  void cursorLayoutTick.value
  const isConnected = connected.value
  const pngUrl = cursorPngUrl.value
  const dimW = videoDims.width
  const dimH = videoDims.height
  const { x, y, vis } = cursorOverlay.value
  const { hx, hy } = cursorHotspot.value
  const { w: cursorW, h: cursorH } = cursorSize.value
  const { cw: srcW, ch: srcH } = cursorSourceDims.value
  void cursorH
  void srcH

  const hiddenStyle = {
    position: 'absolute' as const,
    visibility: 'hidden' as const,
    pointerEvents: 'none' as const,
    zIndex: 5,
  }
  const v = videoEl.value
  const vw = v?.videoWidth || dimW
  const vh = v?.videoHeight || dimH
  if (!isConnected || !vis || !pngUrl || !v || !vw || !vh || !v.parentElement) {
    return hiddenStyle
  }
  const rect = v.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return hiddenStyle
  const contRect = v.parentElement.getBoundingClientRect()
  // object-fit: contain → compute the drawn video box inside the element
  const scale = Math.min(rect.width / vw, rect.height / vh)
  const drawW = vw * scale, drawH = vh * scale
  const offX = rect.left - contRect.left + (rect.width - drawW) / 2
  const offY = rect.top - contRect.top + (rect.height - drawH) / 2
  const cursorScale = srcW > 0 ? drawW / srcW : scale
  const px = offX + x * drawW - hx * cursorScale
  const py = offY + y * drawH - hy * cursorScale
  const effW = cursorW > 0 ? cursorW : 32
  return {
    position: 'absolute' as const,
    left: `${px}px`, top: `${py}px`,
    width: `${effW * cursorScale}px`,
    pointerEvents: 'none' as const, zIndex: 5,
  }
})

function onCursorMessage(data: string) {
  try {
    const msg = JSON.parse(data)
    if (msg.t === 'pos') {
      cursorOverlay.value = { x: msg.x, y: msg.y, vis: !!msg.vis }
      if (msg.cw !== undefined || msg.ch !== undefined) {
        const cw = Number(msg.cw)
        const ch = Number(msg.ch)
        const nextCw = Number.isFinite(cw) && cw > 0 ? cw : 0
        const nextCh = Number.isFinite(ch) && ch > 0 ? ch : 0
        if (cursorSourceDims.value.cw !== nextCw || cursorSourceDims.value.ch !== nextCh) {
          cursorSourceDims.value = { cw: nextCw, ch: nextCh }
        }
      }
    } else if (msg.t === 'shape') {
      cursorHotspot.value = { hx: msg.hx | 0, hy: msg.hy | 0 }
      const w = Number(msg.w)
      const h = Number(msg.h)
      if (Number.isFinite(w) && w > 0 && Number.isFinite(h) && h > 0) {
        cursorSizeExplicit = true
        cursorSize.value = { w, h }
      } else if (Number.isFinite(w) && w > 0) {
        cursorSizeExplicit = true
        cursorSize.value = { w, h: w }
      } else {
        cursorSizeExplicit = false
        cursorSize.value = { w: 32, h: 32 }
      }
      const bin = atob(msg.png)
      const bytes = new Uint8Array(bin.length)
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
      const blob = new Blob([bytes], { type: 'image/png' })
      if (cursorPngUrl.value) URL.revokeObjectURL(cursorPngUrl.value)
      cursorPngUrl.value = URL.createObjectURL(blob)
    }
  } catch { /* ignore malformed cursor frame */ }
}

// ====================================================================
// 通用
// ====================================================================

let sessionStartControlMode: ControlMode = 'shared'
let sessionStartAudioEnabled = false
const audioToggleGuard = createLatestRequest()
let audioSyncPromise: Promise<void> | null = null
let pendingAudioSync: { sid: string; want: boolean } | null = null
let autoplayFallbackTipShown = false

function tryPlayVideo(v: HTMLVideoElement | null, opts?: { fromUserAction?: boolean }) {
  if (!v) return
  const p = v.play?.()
  if (!p || typeof p.catch !== 'function') return
  p.catch(() => {
    if (isUnmounted) return
    if (!v.muted) {
      // 浏览器拦截带声自动播放时立即静音恢复画面，避免视频冻结黑屏
      v.muted = true
      if (audioEnabled.value) {
        audioEnabled.value = false
        if (connected.value && !isVnc.value && sessionId) {
          void sendAudioEnableToPeer(sessionId, false)
        }
      }
      v.play?.()?.catch?.(() => {})
      if (opts?.fromUserAction || !autoplayFallbackTipShown) {
        autoplayFallbackTipShown = true
        ElMessage.warning(
          opts?.fromUserAction
            ? '浏览器阻止了音频播放，请点击画面后重试'
            : '浏览器拦截了自动发声，已静音恢复画面，请点击声音按钮开启',
        )
      }
    }
  })
}

async function ensureIceServers(): Promise<RTCIceServer[]> {
  const curVersion = getIceServersCacheVersion()
  if (
    cachedIceServersState.data &&
    cachedIceServersState.version === curVersion &&
    Date.now() < cachedIceServersState.expiresAt
  ) {
    return cachedIceServersState.data
  }
  if (sharedIceServersInflight) return sharedIceServersInflight
  sharedIceServersInflight = (async () => {
    try {
      const res = await getIceServers()
      const list = normalizeIceServers(res?.ice_servers)
      cachedIceServersState.data = list
      cachedIceServersState.expiresAt = Date.now() + 300_000
      cachedIceServersState.version = curVersion
      return list
    } catch {
      return []
    } finally {
      sharedIceServersInflight = null
    }
  })()
  return sharedIceServersInflight
}

function stripCandidatesFromSdp(sdp: string): string {
  return sdp
    .split(/\r?\n/)
    .filter((line) => !line.startsWith('a=candidate:') && !line.startsWith('a=end-of-candidates'))
    .join('\r\n')
}

function candRank(c: RTCIceCandidateInit): number {
  const s = String(c?.candidate || '')
  const isHost = s.includes(' typ host')
  const isSrflx = s.includes(' typ srflx')
  const isRelay = s.includes(' typ relay')
  const parts = s.trim().split(/\s+/)
  const addr = parts[4] || ''
  const isIpv6 = addr.includes(':')
  const isIpv4 = !isIpv6 && addr.includes('.')
  if (isHost && isIpv4) return 0
  if (isSrflx && isIpv4) return 1
  if (isRelay && isIpv4) return 2
  if (isHost && isIpv6) return 3
  if (isSrflx) return 4
  if (isRelay) return 5
  return 6
}

function prioritizeCandidates(list: RTCIceCandidateInit[]): RTCIceCandidateInit[] {
  return list
    .filter((c) => {
      const s = String(c?.candidate || '')
      return s && !s.includes(' 169.254.')
    })
    .sort((a, b) => candRank(a) - candRank(b))
}

function connect() {
  if (isUnmounted) return
  if (isVnc.value) connectVNC()
  else connectWebRTC()
}

function userDisconnect() {
  intentionalDisconnect = true
  cancelReconnect()
  // 全屏下断开需退出全屏，否则看不到控制栏里的"连接"按钮
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {})
  if (isVnc.value) disconnectVNC()
  else disconnect()
}

// ====================================================================
// WebRTC
// ====================================================================

async function connectWebRTC() {
  if (!selectedDeviceId.value) return
  const mySeq = ++connectSeq
  intentionalDisconnect = false
  everConnectedInSession = false
  connecting.value = true
  webrtcFailed.value = false
  hasVideoFrame.value = false
  connectStage.value = '创建会话…'
  connectPhase.value = 'creating'

  try {
    const p = currentParams()
    const devId = selectedDeviceId.value
    const initialMode = controlMode.value
    sessionStartControlMode = initialMode
    sessionStartAudioEnabled = audioEnabled.value
    const [servers, res] = await Promise.all([
      ensureIceServers(),
      createSession(devId, 'webrtc', {
        enable_audio: audioEnabled.value,
        enable_clipboard: clipboardEnabled.value,
        control_mode: initialMode,
        monitor_index: selectedMonitor.value,
        ...p,
      }),
    ])
    if (mySeq !== connectSeq || intentionalDisconnect) {
      if (res?.ok && res.session_id) {
        destroySession(res.session_id).catch(() => {})
      }
      return
    }
    if (!res.ok) throw new Error('创建会话失败')
    sessionId = res.session_id
    connectStage.value = '协商连接…'
    connectPhase.value = 'negotiating'

    const pcConfig: RTCConfiguration & { encodedInsertableStreams?: boolean } = { iceServers: servers }
    if (shouldUseEncodedInsertableStreamsConfig()) {
      pcConfig.encodedInsertableStreams = true
    }
    const pc = new RTCPeerConnection(pcConfig)
    peerConnection = pc
    remoteMediaStream = null

    const addedRemoteCandidates = new Set<string>()
    let clientGatheringDone = res.gathering_done === true

    const addRemoteCands = async (list?: RTCIceCandidateInit[]) => {
      if (!list?.length || peerConnection !== pc || mySeq !== connectSeq) return
      await Promise.allSettled(
        list.map(async (c) => {
          const raw = String(c?.candidate || '').trim()
          if (!raw || raw.includes(' 169.254.')) return
          // 规范化为 W3C RTCIceCandidateInit 格式（去除旧客户端可能带入的 "a=" 前缀）
          const normalizedCand = raw.startsWith('a=') ? raw.slice(2) : raw
          const dedupKey = `${c?.sdpMid ?? ''}|${c?.sdpMLineIndex ?? ''}|${normalizedCand}`
          if (addedRemoteCandidates.has(dedupKey)) return
          addedRemoteCandidates.add(dedupKey)
          try {
            await pc.addIceCandidate(new RTCIceCandidate({ ...c, candidate: normalizedCand }))
          } catch (err) {
            console.warn('[RemoteDesktop] addIceCandidate failed', normalizedCand, err)
          }
        }),
      )
    }

    const POLL_DELAYS_MS = [350, 500, 700, 1000, 1500, 2000, 2500]
    let pollIdx = 0
    const scheduleClientCandidatePoll = () => {
      clearCandidatePoll()
      if (
        clientGatheringDone ||
        connected.value ||
        peerConnection !== pc ||
        mySeq !== connectSeq ||
        pollIdx >= POLL_DELAYS_MS.length
      ) {
        return
      }
      const delay = POLL_DELAYS_MS[pollIdx++]
      candidatePollTimer = window.setTimeout(async () => {
        candidatePollTimer = null
        if (clientGatheringDone || connected.value || peerConnection !== pc || mySeq !== connectSeq) return
        try {
          const pollRes = await sendSignal(sessionId, { type: 'poll' })
          if (peerConnection !== pc || mySeq !== connectSeq) return
          if (!pollRes?.ok) {
            // 兼容旧版客户端（不识别 poll 指令）：立即停止轮询
            clientGatheringDone = true
            return
          }
          if (pollRes.ice_candidates?.length) {
            await addRemoteCands(prioritizeCandidates(pollRes.ice_candidates))
          }
          if (pollRes.gathering_done === true) {
            clientGatheringDone = true
            return
          }
        } catch {
          // 单次网络抖动不终止，继续下一次退避轮询
        }
        scheduleClientCandidatePoll()
      }, delay)
    }

    pc.ondatachannel = (event) => {
      if (peerConnection !== pc || mySeq !== connectSeq) return
      const ch = event.channel
      if (ch.label === 'input') {
        inputChannel = ch
        ch.onopen = () => {
          sendCursorOverlayCap(!recording.value)
        }
        if (ch.readyState === 'open') {
          sendCursorOverlayCap(!recording.value)
        }
      } else if (ch.label === 'cursor') {
        cursorChannel = ch
        ch.onmessage = (m) => onCursorMessage(m.data)
      }
    }

    pc.ontrack = (event) => {
      if (peerConnection !== pc || mySeq !== connectSeq) return
      const kind = event.track?.kind
      if (event.receiver && (kind === 'video' || kind === 'audio')) {
        recorder.attachReceiver(event.receiver, kind)
      }
      if (!videoEl.value) return
      let stream: MediaStream | null = null
      if (event.track && typeof MediaStream !== 'undefined') {
        if (!remoteMediaStream) remoteMediaStream = new MediaStream()
        if (!remoteMediaStream.getTracks().includes(event.track)) {
          remoteMediaStream.addTrack(event.track)
        }
        stream = remoteMediaStream
      } else if (event.streams?.[0]) {
        stream = event.streams[0]
      }
      if (stream) {
        if (videoEl.value.srcObject !== stream) {
          videoEl.value.srcObject = stream
        }
        connectStage.value = '等待画面…'
        connectPhase.value = 'waiting'
        tryPlayVideo(videoEl.value)
      }
    }

    let answerSent = false
    const pendingCandidates: RTCIceCandidateInit[] = []

    pc.onicecandidate = (event) => {
      if (peerConnection !== pc || mySeq !== connectSeq) return
      if (event.candidate) {
        const candJson = event.candidate.toJSON()
        const cstr = String(candJson?.candidate || '')
        if (cstr.includes(' 169.254.')) return
        if (!answerSent) {
          pendingCandidates.push(candJson)
          return
        }
        sendSignal(sessionId, { type: 'candidate', candidate: candJson })
          .then((sigRes) => {
            if (sigRes?.gathering_done === true) clientGatheringDone = true
            return addRemoteCands(sigRes?.ice_candidates)
          })
          .catch(() => {})
      }
    }

    pc.onconnectionstatechange = () => {
      if (peerConnection !== pc) return
      const state = pc.connectionState
      if (state === 'connected') {
        everConnectedInSession = true
        connected.value = true
        connecting.value = false
        reconnecting.value = false
        reconnectAttempt.value = 0
        waitingForDeviceOnline = false
        webrtcFailed.value = false
        clearConnectTimeout()
        clearCandidatePoll()
        clearDisconnectedWatchdog()
        if (!props.silentConnectToast) {
          ElMessage.success('远程桌面已连接')
        }
        onConnectedWebRTC()
      } else if (state === 'disconnected') {
        connectStage.value = '网络波动，尝试恢复…'
        // 不死等 Chromium 15s ICE 超时，也给会话热切换留足缓冲：5 秒仍未恢复则主动重建连接
        clearDisconnectedWatchdog()
        disconnectedWatchdogTimer = window.setTimeout(() => {
          if (peerConnection === pc && !intentionalDisconnect && pc.connectionState === 'disconnected') {
            disconnect()
            scheduleReconnect(300)
          }
        }, 5000)
      } else if (state === 'failed' || state === 'closed') {
        clearCandidatePoll()
        clearDisconnectedWatchdog()
        if (!intentionalDisconnect) {
          if (props.drawerPreview && !everConnectedInSession) {
            const reason = state === 'failed' ? '网络连接失败或被防火墙阻断' : '连接已关闭'
            disconnect()
            webrtcFailed.value = true
            emit('webrtc-failed', reason)
            if (!props.silentConnectToast) {
              ElMessage.warning('连接失败' + (state === 'failed' ? '（网络/防火墙阻断）' : ''))
            }
            return
          }
          if (!props.silentConnectToast) {
            ElMessage.warning('连接已断开' + (state === 'failed' ? '（网络/防火墙阻断）' : ''))
          }
          disconnect()
          scheduleReconnect()
        } else {
          disconnect()
        }
      }
    }

    if (res.sdp_offer) {
      const remoteCands = prioritizeCandidates(res.ice_candidates || [])
      const offerDesc: RTCSessionDescriptionInit =
        remoteCands.length > 0 && res.sdp_offer.sdp
          ? { type: res.sdp_offer.type, sdp: stripCandidatesFromSdp(res.sdp_offer.sdp) }
          : res.sdp_offer
      await pc.setRemoteDescription(new RTCSessionDescription(offerDesc))
      if (peerConnection !== pc || mySeq !== connectSeq) return
      // 立即注入客户端初始候选，让浏览器与 createAnswer/sendSignal 并行启动 ICE 检查与 NAT 打洞
      if (remoteCands.length > 0) {
        await addRemoteCands(remoteCands)
        if (peerConnection !== pc || mySeq !== connectSeq) return
      }
      const answer = await pc.createAnswer()
      if (peerConnection !== pc || mySeq !== connectSeq) return
      // 浏览器端优先使用 a=setup:passive（DTLS Server），让原生客户端（MbedTLS 3.6）担任 DTLS Client。
      // MbedTLS 3.6 DTLS Server 不支持现代浏览器（如 Chrome PQC X25519MLKEM768）的分片 ClientHello；
      // Python aiortc 同样兼容对端 passive，失败时自动回退浏览器原始 answer。
      const preferredAnswer: RTCSessionDescriptionInit = answer.sdp
        ? { type: answer.type, sdp: answer.sdp.replace(/a=setup:active\b/g, 'a=setup:passive') }
        : answer
      try {
        await pc.setLocalDescription(preferredAnswer)
      } catch {
        await pc.setLocalDescription(answer)
      }
      if (peerConnection !== pc || mySeq !== connectSeq) return
      const localSdp = pc.localDescription?.sdp || answer.sdp
      const initialCands = pendingCandidates.splice(0)
      const sigRes = await sendSignal(sessionId, {
        type: 'answer',
        sdp: localSdp,
        ...(initialCands.length ? { candidates: initialCands } : {}),
      })
      if (peerConnection !== pc || mySeq !== connectSeq) return
      answerSent = true
      if (sigRes?.gathering_done === true) {
        clientGatheringDone = true
      }
      await addRemoteCands(sigRes?.ice_candidates)
      if (pendingCandidates.length > 0 && peerConnection === pc && mySeq === connectSeq) {
        const extra = pendingCandidates.splice(0)
        void Promise.allSettled(
          extra.map((cand) =>
            sendSignal(sessionId, { type: 'candidate', candidate: cand })
              .then((r) => {
                if (r?.gathering_done === true) clientGatheringDone = true
                return addRemoteCands(r?.ice_candidates)
              })
              .catch(() => {}),
          ),
        )
      }
      if (!connected.value && !clientGatheringDone) {
        scheduleClientCandidatePoll()
      }
    } else if (res.ice_candidates?.length) {
      await addRemoteCands(prioritizeCandidates(res.ice_candidates))
    }

    if (peerConnection !== pc || mySeq !== connectSeq) return
    clearConnectTimeout()
    const timeoutMs = props.drawerPreview && !inputEnabled.value ? 8000 : 15000
    connectTimeoutTimer = window.setTimeout(() => {
      if (peerConnection === pc && !connected.value) {
        console.warn('[RemoteDesktop] WebRTC connect timeout', {
          iceServersCount: servers.length,
          iceConnectionState: pc.iceConnectionState,
          iceGatheringState: pc.iceGatheringState,
          connectionState: pc.connectionState,
          remoteCandidatesAdded: addedRemoteCandidates.size,
          clientGatheringDone,
        })
        disconnect()
        webrtcFailed.value = true
        emit('webrtc-failed', '连接超时')
        if (!props.silentConnectToast) {
          ElMessage.warning('连接超时，请重试')
        }
      }
    }, timeoutMs)
  } catch (err: any) {
    if (mySeq !== connectSeq) return
    disconnect()
    if (!intentionalDisconnect && !(props.drawerPreview && !everConnectedInSession) && reconnecting.value && reconnectAttempt.value < MAX_RECONNECT) {
      // 重连窗口内客户端可能尚未就绪（设备正在切换会话/重启），继续调度重试而非直接放弃
      scheduleReconnect(1500)
    } else {
      const reason = err?.message || '连接失败'
      if (!props.silentConnectToast) {
        ElMessage.error(reason)
      }
      webrtcFailed.value = true
      emit('webrtc-failed', reason)
      reconnecting.value = false
    }
  }
}

function onConnectedWebRTC() {
  syncVideoDims()
  setupClipboardSync()
  startStatsLoop()
  loadMonitors()
  maybeShowGestureHint()
  if (inputEnabled.value) {
    nextTick(() => webrtcContainer.value?.focus())
  }
  if (controlMode.value !== sessionStartControlMode || controlMode.value !== 'shared') {
    applyControlMode(controlMode.value)
  }
  if (audioEnabled.value !== sessionStartAudioEnabled) {
    void setAudioEnabled(audioEnabled.value)
  }
}

function disconnect() {
  connectSeq++
  mouseDownInViewport = false
  connected.value = false
  connecting.value = false
  hasVideoFrame.value = false
  clearConnectTimeout()
  clearCandidatePoll()
  clearDisconnectedWatchdog()
  stopStatsLoop()
  audioToggleGuard.invalidate()
  pendingAudioSync = null
  autoplayFallbackTipShown = false
  void stopRecording(isUnmounted ? 'unmount' : 'disconnect')
  recorder.resetPeerTap()
  remoteMediaStream = null
  if (inputChannel) { try { inputChannel.close() } catch { /* */ } inputChannel = null }
  if (cursorChannel) { try { cursorChannel.close() } catch { /* */ } cursorChannel = null }
  if (cursorPngUrl.value) { URL.revokeObjectURL(cursorPngUrl.value); cursorPngUrl.value = '' }
  cursorOverlay.value = { x: 0, y: 0, vis: false }
  cursorHotspot.value = { hx: 0, hy: 0 }
  cursorSizeExplicit = false
  cursorSize.value = { w: 32, h: 32 }
  cursorSourceDims.value = { cw: 0, ch: 0 }
  videoDims.width = 0
  videoDims.height = 0
  if (peerConnection) { try { peerConnection.close() } catch { /* */ } peerConnection = null }
  if (videoEl.value) videoEl.value.srcObject = null
  if (sessionId) { destroySession(sessionId).catch(() => {}); sessionId = '' }
  if (!vncConnected.value) stopClipboardSync()
  if (intentionalDisconnect) {
    everConnectedInSession = false
    controlMode.value = props.initialControlMode
  }
}

// ====================================================================
// VNC
// ====================================================================

async function connectVNC() {
  if (!selectedDeviceId.value) return
  intentionalDisconnect = false
  vncConnecting.value = true
  vncFailed.value = false
  connectStage.value = '创建会话…'
  connectPhase.value = 'creating'
  try {
    const p = currentParams()
    const res = await createSession(selectedDeviceId.value, 'vnc', {
      enable_clipboard: clipboardEnabled.value,
      monitor_index: selectedMonitor.value,
      fps: p.fps, quality: p.quality,
    })
    if (!res.ok) throw new Error('创建 VNC 会话失败')
    vncSessionId = res.session_id
    connectPhase.value = 'negotiating'
    await nextTick()

    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const ticket = await createWsTicket('vnc_ws')
    const wsUrl = `${proto}//${location.host}/ws/vnc/${vncSessionId}?ticket=${encodeURIComponent(ticket)}`

    let RFB: any
    try {
      // @ts-ignore noVNC 无类型声明，动态按需加载
      RFB = (await import('@novnc/novnc')).default
    } catch (importErr) {
      console.warn('noVNC not available', importErr)
      ElMessage.warning('noVNC 库未安装，请运行 npm install @novnc/novnc')
      vncFailed.value = true
      disconnectVNC()   // 释放服务端会话，避免设备被僵尸会话锁死
      return
    }

    const target = vncCanvas.value
    if (!target) throw new Error('VNC canvas not found')
    rfbInstance = new RFB(target, wsUrl, { wsProtocols: ['binary'] })
    connectPhase.value = 'waiting'
    rfbInstance.scaleViewport = true
    rfbInstance.resizeSession = false
    rfbInstance.showDotCursor = true
    rfbInstance.viewOnly = controlMode.value === 'view_only'

    rfbInstance.addEventListener('connect', () => {
      vncConnected.value = true
      vncConnecting.value = false
      vncFailed.value = false
      reconnecting.value = false
      reconnectAttempt.value = 0
      waitingForDeviceOnline = false
      ElMessage.success('VNC 已连接')
      setupClipboardSync()
      loadMonitors()
      if (controlMode.value !== 'shared') applyControlMode(controlMode.value)
    })
    rfbInstance.addEventListener('disconnect', (e: any) => {
      vncConnected.value = false
      vncConnecting.value = false
      rfbInstance = null
      if (!e?.detail?.clean && !intentionalDisconnect) {
        ElMessage.warning('VNC 连接已断开，正在重连…')
        scheduleReconnect(1000)
      }
    })
  } catch (err: any) {
    ElMessage.error(err.message || 'VNC 连接失败')
    vncConnecting.value = false
    vncFailed.value = true
    if (vncSessionId) { destroySession(vncSessionId).catch(() => {}); vncSessionId = '' }
  }
}

function disconnectVNC() {
  vncConnected.value = false
  vncConnecting.value = false
  if (rfbInstance) { try { rfbInstance.disconnect() } catch { /* */ } rfbInstance = null }
  if (vncSessionId) { destroySession(vncSessionId).catch(() => {}); vncSessionId = '' }
  if (!connected.value) stopClipboardSync()
  if (intentionalDisconnect) controlMode.value = props.initialControlMode
}

// ====================================================================
// 自动重连
// ====================================================================

function scheduleReconnect(delayMs = 2000) {
  if (intentionalDisconnect || reconnectAttempt.value >= MAX_RECONNECT) {
    if (reconnectAttempt.value >= MAX_RECONNECT) {
      if (!props.silentConnectToast) {
        ElMessage.error('多次重连失败，请手动重试')
      }
      if (isVnc.value) vncFailed.value = true
      else {
        webrtcFailed.value = true
        emit('webrtc-failed', '多次重连失败')
      }
    }
    reconnecting.value = false
    waitingForDeviceOnline = false
    return
  }
  reconnecting.value = true
  reconnectAttempt.value += 1
  if (reconnectTimer) clearTimeout(reconnectTimer)
  reconnectTimer = window.setTimeout(() => {
    reconnectTimer = null
    if (intentionalDisconnect) return
    if (isVnc.value) connectVNC()
    else connectWebRTC()
  }, delayMs)
}

function cancelReconnect() {
  reconnecting.value = false
  reconnectAttempt.value = 0
  waitingForDeviceOnline = false
  clearDisconnectedWatchdog()
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null }
}

function clearConnectTimeout() {
  if (connectTimeoutTimer) { clearTimeout(connectTimeoutTimer); connectTimeoutTimer = null }
}

function clearCandidatePoll() {
  if (candidatePollTimer) { clearTimeout(candidatePollTimer); candidatePollTimer = null }
}

// ====================================================================
// 输入（DataChannel 优先，REST 降级）
// ====================================================================

function activeSessionId(): string {
  return isVnc.value ? vncSessionId : sessionId
}

function queueInput(event: Record<string, unknown>) {
  if (!connected.value || !inputEnabled.value) return
  pendingInputEvents.push(event)
  if (inputThrottleTimer) return
  inputThrottleTimer = window.setTimeout(() => { inputThrottleTimer = null; flushInput() }, 16)
}

function flushInput() {
  if (pendingInputEvents.length === 0) return
  const batch = pendingInputEvents.splice(0)
  if (inputChannel && inputChannel.readyState === 'open') {
    try { inputChannel.send(JSON.stringify({ events: batch })); return } catch { /* fallthrough */ }
  }
  if (sessionId) sendInputEvents(sessionId, batch).catch(() => {})
}

// 立即下发（组合键/SAS/剪贴板等），兼容 VNC（走 REST input_event）
function sendImmediate(event: Record<string, unknown>) {
  if (inputChannel && inputChannel.readyState === 'open') {
    try { inputChannel.send(JSON.stringify({ events: [event] })); return } catch { /* */ }
  }
  const sid = activeSessionId()
  if (sid) sendInputEvents(sid, [event]).catch(() => {})
}

// 由客户端坐标算归一化坐标(0~1)；鼠标与触摸共用
function normFromClient(clientX: number, clientY: number, clamp = false): { x: number; y: number } | null {
  const video = videoEl.value
  if (!video || !video.videoWidth || !video.videoHeight) return null
  const rect = video.getBoundingClientRect()
  const videoAspect = video.videoWidth / video.videoHeight
  const containerAspect = rect.width / rect.height
  let renderW: number, renderH: number, offsetX: number, offsetY: number
  if (videoAspect > containerAspect) {
    renderW = rect.width; renderH = rect.width / videoAspect; offsetX = 0; offsetY = (rect.height - renderH) / 2
  } else {
    renderH = rect.height; renderW = rect.height * videoAspect; offsetX = (rect.width - renderW) / 2; offsetY = 0
  }
  let localX = clientX - rect.left - offsetX
  let localY = clientY - rect.top - offsetY
  if (localX < 0 || localX > renderW || localY < 0 || localY > renderH) {
    if (!clamp) return null
    localX = Math.max(0, Math.min(renderW, localX))
    localY = Math.max(0, Math.min(renderH, localY))
  }
  // 归一化坐标(0~1)：客户端按真实屏幕分辨率还原，与推流缩放/分辨率无关
  return { x: localX / renderW, y: localY / renderH }
}

function getVideoCoords(e: MouseEvent, clamp = false): { x: number; y: number } | null {
  return normFromClient(e.clientX, e.clientY, clamp)
}

function onMouseMove(e: MouseEvent) {
  const c = getVideoCoords(e)
  if (c) queueInput({ type: 'mousemove', ...c, normalized: true })
}
function onMouseDown(e: MouseEvent) {
  if (connected.value && videoEl.value?.paused) {
    tryPlayVideo(videoEl.value, { fromUserAction: true })
  }
  if (!connected.value || !inputEnabled.value) return
  mouseDownInViewport = true
  webrtcContainer.value?.focus()
  const c = getVideoCoords(e, true)
  if (c) queueInput({ type: 'mousedown', ...c, normalized: true, button: e.button })
}
// 鼠标在视频外松开也补发 mouseup（钳制坐标），消除"远端按键卡住"；仅限从当前视口按下后释放
function onWindowMouseUp(e: MouseEvent) {
  if (!mouseDownInViewport) return
  mouseDownInViewport = false
  if (!connected.value || !inputEnabled.value || activeTab.value !== 'webrtc') return
  const c = getVideoCoords(e, true)
  if (c) queueInput({ type: 'mouseup', ...c, normalized: true, button: e.button })
}
function onWheel(e: WheelEvent) {
  if (!connected.value || !inputEnabled.value) return
  e.preventDefault()
  let pixels = e.deltaY
  if (e.deltaMode === 1) pixels *= 16
  else if (e.deltaMode === 2) pixels *= 400
  let clicks = Math.round(-pixels * scrollSpeed.value / 100)
  if (clicks === 0) clicks = pixels > 0 ? -1 : 1
  queueInput({ type: 'scroll', clicks })
}
function onKeyDown(e: KeyboardEvent) {
  if (!connected.value || !inputEnabled.value) return
  e.preventDefault(); e.stopPropagation()
  queueInput({ type: 'keydown', key: e.key, code: e.code, ctrlKey: e.ctrlKey, shiftKey: e.shiftKey, altKey: e.altKey, metaKey: e.metaKey })
}
function onKeyUp(e: KeyboardEvent) {
  if (!connected.value || !inputEnabled.value) return
  e.preventDefault(); e.stopPropagation()
  queueInput({ type: 'keyup', key: e.key, code: e.code, ctrlKey: e.ctrlKey, shiftKey: e.shiftKey, altKey: e.altKey, metaKey: e.metaKey })
}

// ====================================================================
// 触摸手势（移动端）
//   单指轻点 = 左键单击 · 单指拖动 = 移动光标 · 长按后拖动 = 左键拖拽
//   双指轻点 = 右键 · 双指上下滑 = 滚动
// ====================================================================

const TAP_MS = 250, TAP_MOVE_PX = 12, LONG_PRESS_MS = 500
let tStartT = 0, tStartX = 0, tStartY = 0, tLastX = 0, tLastY = 0
let tMoved = false, tDragging = false, tTwoFinger = false, tTwoMoved = false
let tTwoX = 0, tTwoY = 0, tScrollY = 0
let longPressTimer: number | null = null

function clearLongPress() { if (longPressTimer) { clearTimeout(longPressTimer); longPressTimer = null } }

function onTouchStart(e: TouchEvent) {
  if (!connected.value || !inputEnabled.value || activeTab.value !== 'webrtc') return
  e.preventDefault()
  if (e.touches.length === 1) {
    tTwoFinger = false
    const t = e.touches[0]
    tStartT = Date.now(); tStartX = tLastX = t.clientX; tStartY = tLastY = t.clientY
    tMoved = false; tDragging = false
    const c = normFromClient(t.clientX, t.clientY, true)
    if (c) queueInput({ type: 'mousemove', ...c, normalized: true })
    clearLongPress()
    longPressTimer = window.setTimeout(() => {
      const c2 = normFromClient(tLastX, tLastY, true)
      if (c2) { queueInput({ type: 'mousedown', ...c2, normalized: true, button: 0 }); tDragging = true; flushInput() }
    }, LONG_PRESS_MS)
  } else if (e.touches.length === 2) {
    tTwoFinger = true; tTwoMoved = false
    clearLongPress()
    tTwoX = (e.touches[0].clientX + e.touches[1].clientX) / 2
    tTwoY = (e.touches[0].clientY + e.touches[1].clientY) / 2
    tScrollY = tTwoY
  }
}

function onTouchMove(e: TouchEvent) {
  if (!connected.value || !inputEnabled.value || activeTab.value !== 'webrtc') return
  e.preventDefault()
  if (e.touches.length === 1 && !tTwoFinger) {
    const t = e.touches[0]
    tLastX = t.clientX; tLastY = t.clientY
    if (Math.abs(t.clientX - tStartX) > TAP_MOVE_PX || Math.abs(t.clientY - tStartY) > TAP_MOVE_PX) {
      tMoved = true
      if (!tDragging) clearLongPress()
    }
    const c = normFromClient(t.clientX, t.clientY, true)
    if (c) queueInput({ type: 'mousemove', ...c, normalized: true })
  } else if (e.touches.length === 2) {
    const y = (e.touches[0].clientY + e.touches[1].clientY) / 2
    const dy = y - tScrollY
    if (Math.abs(dy) > 6) {
      tTwoMoved = true
      const mag = Math.max(1, Math.round(Math.abs(dy) / 18))
      queueInput({ type: 'scroll', clicks: dy > 0 ? -mag : mag })  // 双指下滑→内容下滚
      tScrollY = y
    }
  }
}

function onTouchEnd(e: TouchEvent) {
  if (!connected.value || !inputEnabled.value || activeTab.value !== 'webrtc') return
  e.preventDefault()
  clearLongPress()
  if (tTwoFinger) {
    if (!tTwoMoved) {  // 双指轻点 → 右键
      const c = normFromClient(tTwoX, tTwoY, true)
      if (c) { queueInput({ type: 'mousemove', ...c, normalized: true }); queueInput({ type: 'mousedown', ...c, normalized: true, button: 2 }); queueInput({ type: 'mouseup', ...c, normalized: true, button: 2 }) }
    }
    if (e.touches.length === 0) tTwoFinger = false
    flushInput()
    return
  }
  if (tDragging) {  // 结束拖拽 → 抬起左键
    const c = normFromClient(tLastX, tLastY, true)
    if (c) queueInput({ type: 'mouseup', ...c, normalized: true, button: 0 })
    tDragging = false
  } else if (!tMoved && (Date.now() - tStartT) < TAP_MS) {  // 轻点 → 左键单击
    const c = normFromClient(tStartX, tStartY, true)
    if (c) { queueInput({ type: 'mousedown', ...c, normalized: true, button: 0 }); queueInput({ type: 'mouseup', ...c, normalized: true, button: 0 }) }
  }
  flushInput()
}

// ====================================================================
// 软键盘（移动端）—— 隐藏输入框捕获，文本经 type 通道按 Unicode 键入
// ====================================================================

const KB_SENTINEL = ' '  // 占位符，保证退格总有可删字符

function toggleKeyboard() {
  const el = kbInput.value
  if (!el) return
  if (kbActive.value) { el.blur(); kbActive.value = false; return }
  el.value = KB_SENTINEL
  el.focus()
  kbActive.value = true
}

function sendKeyTap(key: string) {
  sendImmediate({ type: 'keydown', key })
  sendImmediate({ type: 'keyup', key })
}

function onKbInput(e: Event) {
  if (composing) return
  const ie = e as InputEvent
  const it = ie.inputType || ''
  if (it.startsWith('delete')) sendKeyTap('Backspace')
  else if (it === 'insertLineBreak' || it === 'insertParagraph') sendKeyTap('Enter')
  else if (ie.data) sendImmediate({ type: 'text', text: ie.data })
  // 恢复占位符，让下次退格仍有可删字符
  const el = kbInput.value
  if (el) el.value = KB_SENTINEL
}

function onKbCompEnd(e: CompositionEvent) {
  composing = false
  if (e.data) sendImmediate({ type: 'text', text: e.data })
  const el = kbInput.value
  if (el) el.value = KB_SENTINEL
}

function onKbKeydown(e: KeyboardEvent) {
  // 仅处理不会触发 input 事件的特殊键，避免与 onKbInput 的退格/回车重复下发
  const k = e.key
  if (k === 'Tab' || k === 'Escape' || k.startsWith('Arrow')) {
    e.preventDefault()
    sendKeyTap(k)
  }
}

// ====================================================================
// 组合键 / SAS
// ====================================================================

function onComboCommand(cmd: string) {
  if (cmd === '__sas__') { sendSas(); return }
  const combo = COMBOS.find(c => c.label === cmd)
  if (combo) {
    sendImmediate({ type: 'key_combo', keys: combo.keys })
    ElMessage.success(`已发送 ${cmd}`)
  }
  webrtcContainer.value?.focus()
}

function sendSas() {
  // Ctrl+Alt+Del 经学生机后台服务(LocalSystem)发出，约 1~2 秒生效。
  // 学生机需已安装服务并启用 SAS 策略；否则不生效，可改用"任务管理器"。
  sendImmediate({ type: 'sas' })
  ElMessage({ type: 'info', message: '已请求 Ctrl+Alt+Del（约 1~2 秒生效；需学生机已安装服务）', duration: 4000 })
  webrtcContainer.value?.focus()
}

// ====================================================================
// 画质 / 显示器
// ====================================================================

async function onTierCommand(cmd: Tier) {
  if (cmd === 'custom') {
    await openCustomDialog()
  } else {
    tier.value = cmd
  }
  localStorage.setItem('rd_tier', tier.value)
  applyParams()
}

async function openCustomDialog() {
  try {
    const { value } = await ElMessageBox.prompt(
      '输入：帧率,质量,宽,高（如 30,85,1920,1080）', '自定义画质',
      { inputValue: `${custom.fps},${custom.quality},${custom.width},${custom.height}` },
    )
    const [f, q, w, h] = String(value).split(',').map(s => parseInt(s.trim(), 10))
    if (f) custom.fps = Math.max(1, Math.min(60, f))
    if (q) custom.quality = Math.max(10, Math.min(95, q))
    if (w) custom.width = Math.max(640, w)
    if (h) custom.height = Math.max(360, h)
    tier.value = 'custom'
  } catch { /* cancelled, keep previous */ }
}

async function applyParams() {
  const sid = activeSessionId()
  if (!sid || !isConnected.value) return
  const p = currentParams()
  try {
    await setSessionParams(sid, { ...p, monitor_index: selectedMonitor.value })
    ElMessage.success(`画质：${tierLabel.value}`)
  } catch { /* ignore */ }
}

const monitorsGuard = createLatestRequest()

async function loadMonitors() {
  const sid = activeSessionId()
  if (!sid) {
    monitorsGuard.invalidate()
    return
  }
  const token = monitorsGuard.next()
  try {
    const res = await listSessionMonitors(sid)
    if (!monitorsGuard.isCurrent(token) || activeSessionId() !== sid) return
    if (res.ok && res.monitors?.length) {
      monitors.value = res.monitors.map(m => ({ index: m.index, label: m.label }))
      if (!monitors.value.find(m => m.index === selectedMonitor.value)) {
        selectedMonitor.value = monitors.value.find(m => m.index === 1)?.index ?? monitors.value[0].index
      }
    }
  } catch { /* ignore */ }
}

async function onMonitorChange(idx: number) {
  if (isVnc.value) {
    // VNC 帧缓冲尺寸在握手时固定，切显示器需重连
    if (vncConnected.value) {
      ElMessage.info('切换显示器，正在重连…')
      const wasIntentional = intentionalDisconnect
      intentionalDisconnect = true
      disconnectVNC()
      intentionalDisconnect = wasIntentional
      setTimeout(() => connectVNC(), 400)
    }
  } else {
    const sid = sessionId
    if (sid && connected.value) {
      try { await setSessionParams(sid, { monitor_index: idx }); ElMessage.success('已切换显示器') } catch { /* */ }
    }
  }
}

// ====================================================================
// 连接质量统计
// ====================================================================

let lastVideoBytes: number | null = null
let lastVideoTs: number | null = null

function formatBitrate(bps: number): string {
  if (!Number.isFinite(bps) || bps <= 0) return ''
  if (bps >= 1000000) return `${(bps / 1000000).toFixed(1)} Mbps`
  return `${Math.round(bps / 1000)} kbps`
}

function startStatsLoop() {
  stopStatsLoop()
  lastVideoBytes = null
  lastVideoTs = null
  statsTimer = window.setInterval(async () => {
    if (!peerConnection) return
    try {
      const report = await peerConnection.getStats()
      report.forEach((r: any) => {
        if (r.type === 'candidate-pair' && (r.nominated || r.selected) && r.currentRoundTripTime != null) {
          stats.rtt = Math.round(r.currentRoundTripTime * 1000)
        }
        if (r.type === 'inbound-rtp' && r.kind === 'video') {
          if (r.framesPerSecond != null) stats.fps = Math.round(r.framesPerSecond)
          if (r.frameWidth && r.frameHeight) stats.resolution = `${r.frameWidth}×${r.frameHeight}`
          if (typeof r.bytesReceived === 'number' && typeof r.timestamp === 'number') {
            if (
              lastVideoBytes != null &&
              lastVideoTs != null &&
              r.timestamp > lastVideoTs &&
              r.bytesReceived >= lastVideoBytes
            ) {
              const dtSec = (r.timestamp - lastVideoTs) / 1000
              const bps = ((r.bytesReceived - lastVideoBytes) * 8) / dtSec
              if (Number.isFinite(bps) && bps > 0) lastVideoBitrateBps = bps
              const formatted = formatBitrate(bps)
              if (formatted) stats.bitrate = formatted
            }
            lastVideoBytes = r.bytesReceived
            lastVideoTs = r.timestamp
          }
        }
      })
    } catch { /* ignore */ }
  }, 1000)
}
function stopStatsLoop() {
  if (statsTimer) { clearInterval(statsTimer); statsTimer = null }
  lastVideoBytes = null
  lastVideoTs = null
  lastVideoBitrateBps = 0
  stats.rtt = null; stats.fps = null; stats.resolution = ''; stats.bitrate = ''
}

// ====================================================================
// 剪贴板（事件 + 轮询；仅在标签页聚焦时读取本地剪贴板）
// ====================================================================

function setupClipboardSync() {
  stopClipboardSync()
  if (!clipboardEnabled.value) return
  clipboardPullTimer = window.setInterval(async () => {
    const sid = activeSessionId()
    if (!sid) return
    try {
      const res = await getRemoteClipboard(sid)
      const text = res?.text || ''
      if (text && text !== lastRemoteClipboard) {
        lastRemoteClipboard = text; lastLocalClipboard = text
        try { await navigator.clipboard.writeText(text) } catch { /* 未授权 */ }
      }
    } catch { /* ignore */ }
  }, 1500)
  clipboardPushTimer = window.setInterval(async () => {
    const sid = activeSessionId()
    if (!sid || !document.hasFocus()) return   // 仅聚焦时读，避免后台权限报错/隐私
    try {
      const text = await navigator.clipboard.readText()
      if (text && text !== lastLocalClipboard) {
        lastLocalClipboard = text; lastRemoteClipboard = text
        sendImmediate({ type: 'clipboard_set', text })
      }
    } catch { /* ignore */ }
  }, 1500)
}
function stopClipboardSync() {
  if (clipboardPullTimer) { clearInterval(clipboardPullTimer); clipboardPullTimer = null }
  if (clipboardPushTimer) { clearInterval(clipboardPushTimer); clipboardPushTimer = null }
  lastRemoteClipboard = ''; lastLocalClipboard = ''
}

// ====================================================================
// 录制（优先 WebRTC Encoded Transform 无损直录 H.264/Opus → fMP4；
//       不支持或非 H.264 自动降级为高码率 MP4/WebM MediaRecorder）
// ====================================================================

function sendCursorOverlayCap(enabled: boolean) {
  if (inputChannel && inputChannel.readyState === 'open') {
    try {
      inputChannel.send(JSON.stringify({ cursor_caps: { overlay: enabled } }))
    } catch { /* ignore */ }
  }
}

function sendKeyframeRequest() {
  if (inputChannel && inputChannel.readyState === 'open') {
    try {
      inputChannel.send(JSON.stringify({ request_keyframe: true }))
    } catch { /* ignore */ }
  }
}

function onBeforeUnload(e: BeforeUnloadEvent) {
  if (!recording.value) return
  e.preventDefault()
  e.returnValue = ''
}

watch(recording, (active) => {
  if (active) {
    window.addEventListener('beforeunload', onBeforeUnload)
  } else {
    window.removeEventListener('beforeunload', onBeforeUnload)
  }
})

const recorder = new RemoteDesktopRecorder({
  onStateChange(t) {
    recording.value = t.active
    recordingElapsedMs.value = t.elapsedMs
    recordingBytes.value = t.bytes
    recordingModeLabel.value = t.modeLabel
  },
  onStarted(info) {
    ElMessage.success(`开始录制（${info.modeLabel}）`)
  },
  onSaved(info) {
    if (info.reason === 'rotate') return
    const sizeText = formatRecordingBytes(info.bytes)
    if (info.reason === 'disconnect') {
      if (!isUnmounted) {
        ElMessage.warning(`连接已断开，已自动保存录制文件（${sizeText}）`)
      }
      return
    }
    if (info.reason === 'user') {
      ElMessage.success(`录制已保存：${info.filename}（${sizeText}）`)
    }
  },
  onNotice(level, message) {
    if (isUnmounted) return
    if (level === 'error') ElMessage.error(message)
    else if (level === 'warning') ElMessage.warning(message)
    else ElMessage.info(message)
  },
  onCursorOverlayControl(enabled) {
    sendCursorOverlayCap(enabled)
  },
  onRequestKeyframe() {
    sendKeyframeRequest()
  },
})

async function toggleRecording() {
  if (recording.value || recorder.isActive) {
    await stopRecording('user')
    return
  }
  const stream = (videoEl.value?.srcObject as MediaStream | null) || remoteMediaStream
  if (!stream) {
    ElMessage.warning('无画面可录制')
    return
  }
  const p = currentParams()
  await recorder.start({
    stream,
    pc: peerConnection,
    deviceName: selectedDeviceName.value,
    width: videoEl.value?.videoWidth || videoDims.width || p.max_width,
    height: videoEl.value?.videoHeight || videoDims.height || p.max_height,
    fps: stats.fps || p.fps,
    measuredBitrateBps: lastVideoBitrateBps || undefined,
  })
}

async function stopRecording(reason: RecordingStopReason) {
  await recorder.stop(reason)
}

// ====================================================================
// 文件投送
// ====================================================================

function openFileTransfer() {
  window.open(`/files?device=${encodeURIComponent(selectedDeviceId.value)}`, '_blank')
}

// ====================================================================
// 全屏
// ====================================================================

function toggleFullscreen() {
  const el = isVnc.value ? vncContainer.value : webrtcContainer.value
  if (!el) return
  if (!document.fullscreenElement) {
    el.requestFullscreen().then(() => { enterFullscreenState() }).catch(() => {})
  } else {
    document.exitFullscreen().catch(() => {})
  }
}
function enterFullscreenState() {
  isFullscreen.value = true
  fsToolbarVisible.value = false
  fsToolbarPinned.value = false
  fsToolbarHovered = false
  fsMenuOpenCount = 0
  cancelFsDwell()
  clearFsHideTimer()
  showFsEntryToast()
}
function resetFullscreenState() {
  isFullscreen.value = false
  fsToolbarVisible.value = false
  fsToolbarPinned.value = false
  fsToolbarHovered = false
  fsMenuOpenCount = 0
  cancelFsDwell()
  clearFsHideTimer()
  if (fsEntryToastTimer) {
    clearTimeout(fsEntryToastTimer)
    fsEntryToastTimer = null
  }
  fsEntryToastVisible.value = false
}
function onFullscreenChange() {
  if (document.fullscreenElement) {
    enterFullscreenState()
  } else {
    resetFullscreenState()
  }
  syncVideoDims()   // 全屏切换会改变视频显示尺寸，光标覆盖层需要重新定位
}
function showFsEntryToast() {
  if (fsEntryToastTimer) clearTimeout(fsEntryToastTimer)
  fsEntryToastVisible.value = true
  fsEntryToastTimer = window.setTimeout(() => {
    fsEntryToastVisible.value = false
    fsEntryToastTimer = null
  }, 3200)
}
function clearFsHideTimer() {
  if (fsHideTimer) {
    clearTimeout(fsHideTimer)
    fsHideTimer = null
  }
}
function cancelFsDwell() {
  if (fsDwellTimer) {
    clearTimeout(fsDwellTimer)
    fsDwellTimer = null
  }
  if (fsDwellTickTimer) {
    clearInterval(fsDwellTickTimer)
    fsDwellTickTimer = null
  }
  fsDwellStartedAt = 0
  fsDwellActive.value = false
  fsDwellProgress.value = 0
  fsDwellRemainSec.value = (FS_DWELL_MS / 1000).toFixed(1)
}
function startFsDwell() {
  if (fsDwellActive.value || fsToolbarShown.value) return
  fsDwellActive.value = true
  fsDwellStartedAt = Date.now()
  fsDwellProgress.value = 0
  fsDwellRemainSec.value = (FS_DWELL_MS / 1000).toFixed(1)
  fsDwellTickTimer = window.setInterval(() => {
    if (!fsDwellActive.value || !isFullscreen.value) return
    const elapsed = Date.now() - fsDwellStartedAt
    const pct = Math.min(100, (elapsed / FS_DWELL_MS) * 100)
    fsDwellProgress.value = Math.round(pct)
    fsDwellRemainSec.value = Math.max(0, (FS_DWELL_MS - elapsed) / 1000).toFixed(1)
  }, 50)
  fsDwellTimer = window.setTimeout(() => {
    cancelFsDwell()
    if (!isFullscreen.value) return
    fsToolbarVisible.value = true
    scheduleFsAutoHide()
  }, FS_DWELL_MS)
}
function scheduleFsAutoHide() {
  clearFsHideTimer()
  if (fsToolbarPinned.value || fsToolbarHovered || fsMenuOpenCount > 0) return
  const delay = (isTouch.value || isMobile.value) ? 6000 : FS_HIDE_DELAY_MS
  fsHideTimer = window.setTimeout(() => {
    if (!fsToolbarPinned.value && !fsToolbarHovered && fsMenuOpenCount <= 0) {
      fsToolbarVisible.value = false
    }
  }, delay)
}
function onFsMouseMove(e: MouseEvent) {
  if (!isFullscreen.value || isTouch.value || isMobile.value) return
  const container = isVnc.value ? vncContainer.value : webrtcContainer.value
  const top = container?.getBoundingClientRect?.().top ?? 0
  const relY = e.clientY - top
  if (fsToolbarShown.value) {
    if (fsToolbarPinned.value || fsToolbarHovered || fsMenuOpenCount > 0 || relY <= 64) {
      clearFsHideTimer()
    } else {
      scheduleFsAutoHide()
    }
    return
  }
  if (relY >= 0 && relY <= FS_TOP_ENTER_Y) {
    startFsDwell()
  } else if (relY > FS_TOP_LEAVE_Y && fsDwellActive.value) {
    cancelFsDwell()
  }
}
function onFsToolbarEnter() {
  fsToolbarHovered = true
  clearFsHideTimer()
}
function onFsToolbarLeave() {
  fsToolbarHovered = false
  scheduleFsAutoHide()
}
function onFsMenuVisibleChange(visible: boolean) {
  fsMenuOpenCount = Math.max(0, fsMenuOpenCount + (visible ? 1 : -1))
  if (visible) clearFsHideTimer()
  else scheduleFsAutoHide()
}
function toggleFsToolbar() {
  if (fsToolbarShown.value) {
    hideFsToolbar()
  } else {
    cancelFsDwell()
    fsToolbarVisible.value = true
    scheduleFsAutoHide()
  }
}
function toggleFsPin() {
  fsToolbarPinned.value = !fsToolbarPinned.value
  if (fsToolbarPinned.value) {
    fsToolbarVisible.value = true
    clearFsHideTimer()
  } else {
    scheduleFsAutoHide()
  }
}
function hideFsToolbar() {
  clearFsHideTimer()
  cancelFsDwell()
  fsToolbarPinned.value = false
  fsToolbarVisible.value = false
}

// ====================================================================
// 监听 & 生命周期
// ====================================================================

watch(scrollSpeed, (val) => localStorage.setItem('rd_scroll_speed', String(val)))
watch(clipboardEnabled, (val) => {
  if (val && isConnected.value) setupClipboardSync()
  else stopClipboardSync()
})
// 切换 WebRTC/VNC tab 时断开另一通道仍存活或连接中的会话
watch(activeTab, (_, oldTab) => {
  if (oldTab === 'webrtc' && (connected.value || connecting.value || reconnecting.value)) {
    intentionalDisconnect = true
    cancelReconnect()
    disconnect()
  }
  if (oldTab === 'vnc' && (vncConnected.value || vncConnecting.value)) {
    intentionalDisconnect = true
    disconnectVNC()
  }
  webrtcFailed.value = false
  vncFailed.value = false
})

function onResize() { isMobile.value = window.innerWidth < 768 }

onMounted(() => {
  document.addEventListener('fullscreenchange', onFullscreenChange)
  window.addEventListener('mouseup', onWindowMouseUp)
  window.addEventListener('resize', onResize)
  // 触摸手势监听（passive:false 才能 preventDefault 阻止浏览器平移/缩放）
  nextTick(() => {
    const v = videoEl.value
    if (v) {
      v.addEventListener('touchstart', onTouchStart, { passive: false })
      v.addEventListener('touchmove', onTouchMove, { passive: false })
      v.addEventListener('touchend', onTouchEnd, { passive: false })
      v.addEventListener('touchcancel', onTouchEnd, { passive: false })
      // 视频元素显示尺寸变化（窗口 resize、布局变化等）时重新定位光标覆盖层
      if (typeof ResizeObserver !== 'undefined') {
        cursorResizeObserver = new ResizeObserver(() => { syncVideoDims() })
        cursorResizeObserver.observe(v)
      }
    }
  })
  ensureIceServers()
  if (selectedDeviceId.value && !devicesStore.devices.length && typeof (devicesStore as any).fetchDevices === 'function') {
    ;(devicesStore as any).fetchDevices().catch(() => {})
  }
  // 订阅设备上下线与连接代数变化（内嵌 /remote-desktop/embed 不经 MainLayout，需主动 connect）
  // - C++ Session 0 服务切换登录屏/桌面时 conn_epoch 不变 → 不触发重连，无缝切换；
  // - 旧版 Python 客户端或真重启时 offline / 新 conn_epoch → 0 延迟触发重连，避免 15s ICE 死等。
  adminWs.connect()
  unsubDeviceStatus = adminWs.subscribe('device_status', (msg: any) => {
    const devId = String(msg?.device_id || '')
    if (!devId || devId !== selectedDeviceId.value || intentionalDisconnect) return

    const st = String(msg?.status || '')
    const epoch = typeof msg?.conn_epoch === 'number' ? msg.conn_epoch : null
    const wasActive = connected.value || connecting.value || vncConnected.value || vncConnecting.value || reconnecting.value

    if (st === 'offline') {
      if (wasActive) {
        waitingForDeviceOnline = true
        reconnecting.value = true
        connectStage.value = '设备正在切换会话/重连中…'
        if (isVnc.value) disconnectVNC()
        else disconnect()
      }
      return
    }

    if (st === 'online') {
      const epochAdvanced = epoch !== null && activeConnEpoch !== null && epoch !== activeConnEpoch
      if (epoch !== null) activeConnEpoch = epoch
      if (waitingForDeviceOnline || (epochAdvanced && wasActive)) {
        waitingForDeviceOnline = false
        reconnectAttempt.value = 0
        if (isVnc.value) disconnectVNC()
        else disconnect()
        scheduleReconnect(150)
      }
    }
  })

  const want = props.autoconnect || String(route.query.autoconnect || '') === '1'
  if (want && selectedDeviceId.value) {
    const method = String(route.query.method || 'webrtc').toLowerCase()
    activeTab.value = method === 'vnc' ? 'vnc' : 'webrtc'
    nextTick(() => {
      if (!isConnected.value && !isConnecting.value) connect()
    })
  }
})

function setClipboardEnabled(val: boolean) {
  clipboardEnabled.value = val
}
function sendAudioEnableToPeer(sid: string, want: boolean): Promise<void> {
  // 1) 经有序 DataChannel 毫秒级通知学生端实时启停 WASAPI 采集
  if (inputChannel && inputChannel.readyState === 'open') {
    try {
      inputChannel.send(JSON.stringify({ audio_enable: want }))
    } catch { /* ignore */ }
  }
  // 2) 串行合并 HTTP set_params，防止快速连点导致并发请求乱序覆盖最终状态
  pendingAudioSync = { sid, want }
  if (!audioSyncPromise) {
    audioSyncPromise = flushAudioSyncQueue().finally(() => {
      audioSyncPromise = null
    })
  }
  return audioSyncPromise
}

async function flushAudioSyncQueue() {
  while (pendingAudioSync && !isUnmounted) {
    const job = pendingAudioSync
    pendingAudioSync = null
    if (!connected.value || isVnc.value || sessionId !== job.sid) continue
    const token = audioToggleGuard.next()
    try {
      const res = await setSessionParams(job.sid, { enable_audio: job.want })
      if (!audioToggleGuard.isCurrent(token) || sessionId !== job.sid || isUnmounted) continue
      const nextQueued = pendingAudioSync as { sid: string; want: boolean } | null
      if (nextQueued && nextQueued.sid === job.sid) continue
      if (job.want && !res?.ignored) {
        if (res?.audio_available === false) {
          audioEnabled.value = false
          if (videoEl.value) videoEl.value.muted = true
          if (inputChannel && inputChannel.readyState === 'open') {
            try {
              inputChannel.send(JSON.stringify({ audio_enable: false }))
            } catch { /* ignore */ }
          }
          ElMessage.warning(res.audio_reason ? `远端音频暂不可用：${res.audio_reason}` : '学生端暂无可用音频输出设备')
          continue
        }
        const stream = (videoEl.value?.srcObject as MediaStream | null) || remoteMediaStream
        const hasAudioTrack =
          (stream?.getAudioTracks?.().length ?? 0) > 0 ||
          (peerConnection?.getReceivers?.().some((r) => r.track?.kind === 'audio') ?? false)
        if (!hasAudioTrack) {
          ElMessage.info('当前学生端为旧版本，此次连接未预协商音频轨，断开重连后即可收听声音')
        }
      }
    } catch { /* DataChannel 已同步通知，忽略网络偶发错误 */ }
  }
}

function toggleAudio() {
  void setAudioEnabled(!audioEnabled.value)
}
async function setAudioEnabled(val: boolean) {
  const next = !!val
  audioEnabled.value = next

  const v = videoEl.value
  if (v) {
    v.muted = !next
    if (next && connected.value && !isVnc.value) {
      tryPlayVideo(v, { fromUserAction: true })
    }
  }

  const sid = sessionId
  if (!connected.value || isVnc.value || !sid) return

  await sendAudioEnableToPeer(sid, next)
}
function setScrollSpeed(val: number) {
  scrollSpeed.value = Math.max(1, Math.min(100, Number(val) || 65))
}
function switchProtocol(tab: 'webrtc' | 'vnc') {
  if (activeTab.value === tab) return
  activeTab.value = tab
  if (selectedDeviceId.value) {
    nextTick(() => connect())
  }
}

function captureVideoFrame(): { image_data_url: string; width: number; height: number; captured_at: string } | null {
  const v = videoEl.value
  if (!v || !connected.value || !v.videoWidth || !v.videoHeight) return null
  try {
    const canvas = document.createElement('canvas')
    canvas.width = v.videoWidth
    canvas.height = v.videoHeight
    const ctx = canvas.getContext('2d')
    if (!ctx) return null
    ctx.drawImage(v, 0, 0, canvas.width, canvas.height)
    const dataUrl = canvas.toDataURL('image/jpeg', 0.92)
    if (!dataUrl || !dataUrl.startsWith('data:image/')) return null
    return {
      image_data_url: dataUrl,
      width: canvas.width,
      height: canvas.height,
      captured_at: new Date().toISOString(),
    }
  } catch {
    return null
  }
}

watch(
  [
    connected, connecting, vncConnected, vncConnecting, webrtcFailed, vncFailed,
    activeTab, controlMode, tier, () => stats.fps, () => stats.rtt,
    () => monitors.value.length, selectedMonitor, clipboardEnabled, audioEnabled,
    recording, recordingStatusText, recordingModeLabel, scrollSpeed, kbActive,
  ],
  () => {
    emit('state-change', {
      connected: isConnected.value,
      connecting: isConnecting.value,
      failed: isVnc.value ? vncFailed.value : webrtcFailed.value,
      mode: activeTab.value,
      controlMode: controlMode.value,
      tier: tier.value,
      tierLabel: tierLabel.value,
      fps: stats.fps,
      rtt: stats.rtt,
      monitors: monitors.value,
      selectedMonitor: selectedMonitor.value,
      clipboardEnabled: clipboardEnabled.value,
      audioEnabled: audioEnabled.value,
      recording: recording.value,
      recordingStatusText: recordingStatusText.value,
      recordingModeLabel: recordingModeLabel.value,
      scrollSpeed: scrollSpeed.value,
      kbActive: kbActive.value,
      isTouch: isTouch.value,
    })
  },
  { immediate: true },
)

watch(
  () => props.deviceId,
  (nextId, prevId) => {
    if (props.deviceId === undefined || nextId === prevId) return
    intentionalDisconnect = true
    cancelReconnect()
    disconnect()
    disconnectVNC()
    webrtcFailed.value = false
    vncFailed.value = false
    hasVideoFrame.value = false
    controlMode.value = props.initialControlMode
    audioEnabled.value = false
    clipboardEnabled.value = props.initialClipboard !== undefined ? props.initialClipboard : true
    selectedDeviceId.value = nextId || ''
    const want = props.autoconnect || String(route.query.autoconnect || '') === '1'
    if (want && selectedDeviceId.value) {
      nextTick(() => connect())
    }
  },
)

watch(
  () => props.drawerPreview,
  (isPrev, wasPrev) => {
    if (wasPrev && !isPrev) {
      nextTick(() => {
        syncVideoDims()
        if (connected.value && inputEnabled.value) {
          webrtcContainer.value?.focus()
        }
      })
    } else if (!wasPrev && isPrev) {
      nextTick(() => syncVideoDims())
    }
  },
)

defineExpose({
  connect,
  disconnect: userDisconnect,
  applyControlMode,
  cycleControlMode,
  toggleFullscreen,
  toggleKeyboard,
  captureVideoFrame,
  onComboCommand,
  onTierCommand,
  onMonitorChange,
  toggleRecording,
  openFileTransfer,
  setClipboardEnabled,
  setAudioEnabled,
  toggleAudio,
  setScrollSpeed,
  switchProtocol,
  isConnected,
  isConnecting,
  isTouch,
  kbActive,
  controlMode,
  activeTab,
  resetIceServersCacheForTest,
})

function maybeShowGestureHint() {
  if (gestureHintShown || !isTouch.value) return
  gestureHintShown = true
  ElMessage({
    message: '触控：轻点=单击 · 拖动=移动 · 长按后拖动=拖拽 · 双指轻点=右键 · 双指上下滑=滚动 · "键盘"按钮可打字',
    type: 'info', duration: 6000, showClose: true,
  })
}

onBeforeUnmount(() => {
  isUnmounted = true
  intentionalDisconnect = true
  window.removeEventListener('beforeunload', onBeforeUnload)
  cancelReconnect()
  disconnect()
  recorder.dispose()
  disconnectVNC()
  stopClipboardSync()
  document.removeEventListener('fullscreenchange', onFullscreenChange)
  window.removeEventListener('mouseup', onWindowMouseUp)
  window.removeEventListener('resize', onResize)
  const v = videoEl.value
  if (v) {
    v.removeEventListener('touchstart', onTouchStart)
    v.removeEventListener('touchmove', onTouchMove)
    v.removeEventListener('touchend', onTouchEnd)
    v.removeEventListener('touchcancel', onTouchEnd)
  }
  cursorResizeObserver?.disconnect()
  cursorResizeObserver = null
  if (unsubDeviceStatus) { unsubDeviceStatus(); unsubDeviceStatus = null }
  clearLongPress()
  clearFsHideTimer()
  cancelFsDwell()
  if (fsEntryToastTimer) clearTimeout(fsEntryToastTimer)
})
</script>

<style scoped lang="scss">
.remote-desktop-page { padding: 24px; }

.remote-desktop-page.embedded {
  padding: 12px;
  width: 100%;
  height: 100%;
  display: flex;
  flex-direction: column;
  box-sizing: border-box;

  .video-container,
  .vnc-container { flex: 1 1 auto; min-height: 0; }
}

.remote-desktop-page.embedded.route-embed {
  height: 100vh;
  height: 100dvh;
}

.remote-desktop-page.drawer-preview {
  padding: 0;
  width: 100%;
  height: 100%;

  .video-container,
  .vnc-container {
    min-height: 0;
    border-radius: 0;
  }
}

.page-header {
  margin-bottom: 16px;
  h2 { font-size: 20px; font-weight: 600; color: var(--text-primary); margin: 0; }
}

.control-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  flex-wrap: wrap;

  // 工具按钮(尤其圆形)不被窄屏压扁：保持原始尺寸，放不下时换行而非缩小宽度
  > * { flex-shrink: 0; }

  .scroll-speed-label {
    font-size: 13px;
    color: var(--text-secondary);
    white-space: nowrap;
  }
}

.status-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 16px;
  margin-bottom: 10px;
  padding: 4px 12px;
  background: var(--el-fill-color-light, #1e1f22);
  border-radius: 6px;
  font-size: 12px;
  color: var(--text-secondary);

  .dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
  .dot.ok { background: var(--good); }
  .dot.warn { background: var(--warning); }
  .dot.bad { background: var(--bad); }
  .dev-name { font-weight: 600; color: var(--text-primary); }
  .metric { font-variant-numeric: tabular-nums; }
  .reconnecting { color: var(--warning); }
}

.rec-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 9px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--bad) 45%, transparent);
  background: color-mix(in srgb, var(--bad) 14%, transparent);
  color: var(--bad);
  font-size: 11.5px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  line-height: 1.4;
  transition: background 0.15s ease;

  &:hover {
    background: color-mix(in srgb, var(--bad) 22%, transparent);
  }
}

.rec-mode {
  font-weight: 500;
  opacity: 0.85;
}

.rec-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--bad);
  display: inline-block;
  flex-shrink: 0;
  animation: rec-pulse 1.2s ease-in-out infinite;

  &.in-btn {
    background: currentColor;
    margin-right: 5px;
  }
}

@keyframes rec-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.35; }
}

.fs-rec-badge {
  position: absolute;
  top: max(12px, env(safe-area-inset-top, 0px));
  left: 14px;
  z-index: 12;
  pointer-events: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--surface) 88%, transparent);
  border: 1px solid color-mix(in srgb, var(--bad) 45%, transparent);
  color: var(--bad);
  font-size: 12px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  backdrop-filter: blur(8px);
  box-shadow: var(--e1);
}

.video-container,
.vnc-container {
  position: relative;
  background: var(--surface-2);
  border-radius: 8px;
  overflow: hidden;
  min-height: 480px;
  display: flex;
  align-items: center;
  justify-content: center;
  outline: none;

  &.fullscreen {
    background: var(--canvas);
    border-radius: 0;
  }

  video {
    position: relative;
    z-index: 2;
    width: 100%; height: 100%; object-fit: contain; outline: none;
    touch-action: none;   // 触摸手势由 JS 接管，禁止浏览器平移/缩放
    transition: opacity 0.16s ease;
    &.is-poster-hidden { opacity: 0; }
  }
}

.rd-poster {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: contain;
  pointer-events: none;
  z-index: 1;
}

.rd-drawer-loading,
.rd-drawer-failed {
  position: absolute;
  inset: 0;
  z-index: 6;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  background: var(--surface-2);
  color: var(--ink-500);
  font-size: 13px;
}

.rd-loading-ring {
  width: 26px;
  height: 26px;
  border-radius: 50%;
  border: 2.5px solid var(--line);
  border-top-color: var(--brand);
  animation: rd-spin 0.9s linear infinite;
}

@keyframes rd-spin {
  to { transform: rotate(360deg); }
}

.rd-preview-badge {
  position: absolute;
  top: 10px;
  right: 10px;
  z-index: 6;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 11px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--surface) 88%, transparent);
  border: 1px solid var(--line);
  color: var(--ink-700);
  box-shadow: var(--e1);
  font-size: 12px;
  backdrop-filter: blur(8px);
  pointer-events: none;
}

.rd-preview-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--brand);
  animation: rd-pulse 1.2s ease-in-out infinite;
}

@keyframes rd-pulse {
  0%, 100% { opacity: 0.4; transform: scale(0.9); }
  50% { opacity: 1; transform: scale(1.15); }
}

.remote-cursor { position: absolute; pointer-events: none; image-rendering: auto; }

// 软键盘捕获输入：不可见但可聚焦（不能用 display:none，否则无法弹出系统键盘）
.kb-capture {
  position: fixed;
  left: 0;
  bottom: 0;
  width: 1px;
  height: 1px;
  padding: 0;
  border: 0;
  opacity: 0;
  font-size: 16px;          // 防止 iOS 聚焦时页面缩放
  background: transparent;
  caret-color: transparent;
  z-index: -1;
}

.vnc-canvas {
  width: 100%;
  height: 100%;
  min-height: 480px;
  /* 让 noVNC 的 scaleViewport 独占 canvas 尺寸控制：不要用 CSS 覆写 canvas 宽高，
     否则显示尺寸与 noVNC 内部 _scale 不一致，点击坐标会按错误比例反算回帧缓冲
     → 被控端鼠标偏移。仅用 flex 让画面在黑边内居中。 */
  display: flex;
  align-items: center;
  justify-content: center;
}

.fs-touch-pill {
  position: absolute;
  top: max(10px, env(safe-area-inset-top, 0px));
  right: 12px;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px;
  background: color-mix(in srgb, var(--surface) 92%, transparent);
  border: 1px solid var(--line);
  border-radius: 999px;
  z-index: 12;
  box-shadow: var(--e2);
  backdrop-filter: blur(10px);
}

.fs-dwell-track {
  position: absolute;
  top: 0;
  left: 50%;
  transform: translateX(-50%);
  width: 240px;
  height: 3px;
  background: var(--line);
  border-radius: 0 0 3px 3px;
  overflow: hidden;
  z-index: 12;
  pointer-events: none;
}

.fs-dwell-fill {
  height: 100%;
  background: linear-gradient(90deg, var(--brand), var(--good));
  transition: width 0.05s linear;
}

.fs-dwell-hint {
  position: absolute;
  top: 8px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 12;
  pointer-events: none;
  padding: 3px 10px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--surface) 88%, transparent);
  border: 1px solid var(--line);
  color: var(--ink-700);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  backdrop-filter: blur(8px);
  box-shadow: var(--e1);
}

.fs-entry-toast {
  position: absolute;
  bottom: 24px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 11;
  pointer-events: none;
  padding: 7px 14px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--surface) 90%, transparent);
  border: 1px solid var(--line);
  color: var(--ink-700);
  font-size: 12px;
  backdrop-filter: blur(10px);
  box-shadow: var(--e2);
  white-space: nowrap;
}

.fs-toolbar {
  position: absolute;
  top: max(12px, env(safe-area-inset-top, 0px)); left: 50%;
  transform: translateX(-50%);
  display: flex;
  align-items: center;
  flex-wrap: nowrap;
  gap: 8px;
  max-width: calc(100vw - 20px);
  overflow: visible;
  box-sizing: border-box;
  padding: 6px 12px;
  background: color-mix(in srgb, var(--surface) 92%, transparent);
  border: 1px solid var(--line);
  color: var(--ink-900);
  border-radius: 12px;
  z-index: 14;
  box-shadow: var(--e2);
  backdrop-filter: blur(12px);

  > * { flex-shrink: 0; }
}

.fs-identity {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.fs-name {
  color: var(--ink-900);
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
}

.fs-sub-tag {
  font-size: 11px;
  color: var(--ink-500);
  background: var(--surface-2);
  border: 1px solid var(--line);
  padding: 1px 6px;
  border-radius: 999px;
  white-space: nowrap;
}

.fs-sep {
  width: 1px;
  height: 16px;
  background: var(--line);
}

.fs-mode-seg {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border-radius: 8px;
  background: var(--surface-2);
  border: 1px solid var(--line);
}

.fs-mode-btn {
  border: none;
  background: transparent;
  color: var(--ink-500);
  font-size: 12px;
  font-weight: 500;
  height: 24px;
  padding: 0 9px;
  border-radius: 6px;
  cursor: pointer;
  transition: background 0.16s var(--ease), color 0.16s var(--ease);
  white-space: nowrap;

  &:hover {
    color: var(--ink-900);
    background: var(--line-soft);
  }

  &.active[data-mode="view_only"] {
    background: var(--surface);
    color: var(--ink-900);
    box-shadow: var(--e1);
  }

  &.active[data-mode="shared"] {
    background: var(--good);
    color: #fff;
  }

  &.active[data-mode="teacher_only"] {
    background: var(--bad);
    color: #fff;
  }
}

.fade-enter-active, .fade-leave-active { transition: opacity 0.25s; }
.fade-enter-from, .fade-leave-to { opacity: 0; }

@media (max-width: 900px) {
  .remote-desktop-page:not(.drawer-preview) { padding: 8px; }
  .remote-desktop-page:not(.drawer-preview) .video-container,
  .remote-desktop-page:not(.drawer-preview) .vnc-container { min-height: 240px; }
  .remote-desktop-page:not(.drawer-preview) .vnc-canvas { min-height: 240px; }
}

/* 手机端：独立页面控制栏改为单行横向滚动；抽屉内嵌预览保持 16:9 容器比例不被 64dvh 撑破 */
@media (max-width: 768px) {
  .remote-desktop-page:not(.drawer-preview) { padding: 6px; }
  .remote-desktop-page:not(.drawer-preview) .page-header { display: none; }

  .control-bar {
    flex-wrap: nowrap;
    overflow-x: auto;
    overflow-y: hidden;
    -webkit-overflow-scrolling: touch;
    margin-bottom: 8px;
    padding-bottom: 2px;
  }
  .control-bar::-webkit-scrollbar { height: 0; }
  .control-bar > * { flex: 0 0 auto; }

  .remote-desktop-page:not(.drawer-preview) .video-container,
  .remote-desktop-page:not(.drawer-preview) .vnc-container { min-height: 64vh; min-height: 64dvh; }
  .remote-desktop-page:not(.drawer-preview) .vnc-canvas { min-height: 64vh; min-height: 64dvh; }

  .status-bar { gap: 4px 10px; font-size: 11px; }
}
</style>

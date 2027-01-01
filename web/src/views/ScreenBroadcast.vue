<template>
  <div class="screen-broadcast-page">
    <!-- 页头 + 模式切换 -->
    <div class="sb-header">
      <div class="sb-title">
        <span class="t">屏幕广播</span>
        <span class="s">把一个屏幕实时投到学生机上</span>
      </div>
      <div class="mode-switch" :class="{ 'prefer-student': !supportsDisplayMedia }">
        <el-tooltip :disabled="!teacherTabDisabled" content="请先停止当前学生投屏" placement="bottom">
          <button
            class="ms-btn ms-btn-teacher"
            :class="{ active: activeMode === 'teacher' }"
            :disabled="teacherTabDisabled"
            @click="switchMode('teacher')"
          >
            <el-icon><Monitor /></el-icon>广播我的屏幕
            <span v-if="broadcasting" class="ms-run">进行中</span>
          </button>
        </el-tooltip>
        <el-tooltip :disabled="!studentTabDisabled" content="请先停止当前屏幕广播" placement="bottom">
          <button
            class="ms-btn ms-btn-student"
            :class="{ active: activeMode === 'student' }"
            :disabled="studentTabDisabled"
            @click="switchMode('student')"
          >
            <el-icon><User /></el-icon>投屏学生屏幕
            <span v-if="presenting" class="ms-run">进行中</span>
          </button>
        </el-tooltip>
<!--        <span v-if="broadcasting || presenting" class="ms-locked">运行中已锁定,停止后可切换</span>-->
      </div>
    </div>

    <!-- ===== 模式 A:广播我的屏幕 ===== -->
    <div v-show="activeMode === 'teacher'">
      <el-alert
        v-if="!supportsDisplayMedia"
        type="warning"
        show-icon
        :closable="false"
        class="mobile-capture-alert"
      >
        <template #title>当前浏览器不支持采集本机屏幕（缺少 getDisplayMedia）</template>
        <div class="mobile-capture-body">
          <span>手机/平板浏览器通常无法直接共享本机画面。您可优先使用「投屏学生屏幕」将任意学生机投到全班，或在桌面端 Chrome/Edge 中广播您的屏幕。</span>
          <el-button
            v-if="!studentTabDisabled"
            size="small"
            type="primary"
            @click="switchMode('student')"
          >
            切换到「投屏学生屏幕」
          </el-button>
        </div>
      </el-alert>
<!--    <div class="mode-intro">
      <div class="mi-badge"><el-icon><Monitor /></el-icon></div>
      <div class="mi-txt"><b>广播我的屏幕</b> · 把您的电脑屏幕实时推送给学生,学生端将全屏看到您的画面。</div>
    </div>-->

    <!-- 控制栏 -->
    <UiCard class="control-card">
      <div class="control-bar">
        <div class="control-left">
          <DeviceSelector />
          <el-tag v-if="broadcasting" type="success" effect="dark" size="small">
            广播中 ({{ targetCount }} 台接收)
          </el-tag>
          <el-tag v-if="broadcasting" type="info" size="small">
            {{ frameStats }}
          </el-tag>
        </div>
        <div class="control-right">
          <BroadcastProfileControls
            v-model="broadcastProfile"
            :running="broadcasting"
            @params-change="onProfileParamsChange"
            @mode-change="onProfileModeChange"
          />

          <UiButton
            v-if="!broadcasting"
            variant="primary"
            :loading="loading"
            @click="handleStart"
          >
            开始广播
          </UiButton>
          <template v-else>
            <el-button
              v-if="!paused"
              type="warning"
              @click="handlePause"
            >
              暂停
            </el-button>
            <el-button
              v-else
              type="success"
              @click="handleResume"
            >
              继续
            </el-button>
            <UiButton @click="handleForceKeyframe">
              请求关键帧
            </UiButton>
            <UiButton
              variant="danger"
              :loading="loading"
              @click="handleStop"
            >
              停止广播
            </UiButton>
          </template>
        </div>
      </div>
    </UiCard>

    <!-- 提示 -->
    <div v-if="!broadcasting && !previewSrc" class="empty-hint">
      <el-empty description="点击「开始广播」后，您的屏幕将实时推送给所有学生">
        <template #image>
          <el-icon :size="64" style="color: var(--accent)"><Monitor /></el-icon>
        </template>
      </el-empty>
      <div class="hint-steps">
        <p>1. 选择目标设备（不选则广播给所有在线学生，未开机的开机后自动加入）</p>
        <p>2. 点击「开始广播」，浏览器将弹出屏幕选择器</p>
        <p>3. 选择要共享的屏幕或窗口</p>
        <p>4. 学生端将全屏显示您的画面</p>
        <p>5. 广播过程中可随时在设备选择器里增减接收设备，实时生效</p>
      </div>
      <el-alert
        v-if="!isSecureContext"
        type="warning"
        show-icon
        :closable="false"
        style="margin-top: 16px; display: inline-block; max-width: 520px; text-align: left"
      >
        <template #title>当前为非安全上下文，屏幕采集不可用</template>
        <p style="margin: 4px 0 0">
          请使用 <b>https://</b> 或 <b>http://localhost</b> / <b>http://127.0.0.1</b> 访问本页面。
        </p>
      </el-alert>
    </div>

    <!-- 预览区 -->
    <UiCard v-if="broadcasting || previewSrc" class="preview-card">
      <template #header>
        <div class="preview-header">
          <span>本地预览</span>
          <el-tag v-if="broadcasting" type="success" size="small">直播中</el-tag>
          <el-tag
            v-if="broadcasting && activeEncoder"
            :type="encoderAccel === 'software' ? 'warning' : 'info'"
            size="small"
          >
            编码: {{ activeEncoder === 'h264' ? (encoderAccel === 'software' ? 'H.264 (软件)' : 'H.264 (硬件)') : 'MJPEG (兼容)' }}
          </el-tag>
          <el-tag v-if="paused" type="warning" size="small">已暂停</el-tag>
          <div v-if="broadcasting" class="preview-controls">
            <el-button
              size="small"
              :type="clientMode === 'windowed' ? 'primary' : 'default'"
              @click="toggleMode"
            >
              {{ clientMode === 'fullscreen' ? '学生端: 切换为窗口模式' : '学生端: 切换为全屏模式' }}
            </el-button>
            <span class="control-hint">
              {{ clientMode === 'fullscreen' ? '学生端当前全屏，无法操作' : '窗口模式下学生可置顶、截图、缩放' }}
            </span>
          </div>
        </div>
      </template>
      <div class="preview-body">
        <video
          ref="previewVideoRef"
          class="preview-video"
          autoplay
          muted
          playsinline
        />
        <canvas ref="captureCanvasRef" style="display: none" />
      </div>
    </UiCard>

    <!-- 学生端性能面板 -->
    <UiCard v-if="broadcasting && healthRows.length > 0" class="health-card">
      <BroadcastPerformancePanel
        v-model:selected-ids="selectedHealthIds"
        :target-fps="fps"
        :source="sourceTelemetry"
        :devices="healthRows"
        :mode-changing="modeChanging"
        @set-mode="setModeForDevices"
      />
    </UiCard>
    </div>
    <!-- /模式 A -->

    <!-- ===== 模式 B:投屏学生屏幕 ===== -->
    <div v-show="activeMode === 'student'">
      <!-- 控制栏(与「广播我的屏幕」同款工具条) -->
      <UiCard class="control-card">
        <div class="control-bar">
          <div class="control-left">
            <!-- 接收设备:紧凑弹出选择器(镜像 DeviceSelector,独立于全局设备选择) -->
            <el-popover
              placement="bottom-start"
              :width="isMobile ? 'calc(100vw - 24px)' : 320"
              trigger="click"
              :disabled="receiverPickerDisabled"
            >
              <template #reference>
                <el-button
                  type="primary"
                  plain
                  :disabled="receiverPickerDisabled"
                  :title="receiverPickerTip"
                >
                  <el-icon><Monitor /></el-icon>
                  接收: 已选 {{ selectedTargets.length }} 台
                  <el-icon><ArrowDown /></el-icon>
                </el-button>
              </template>
              <div class="device-selector">
                <div class="selector-header">
                  <el-button size="small" :disabled="!availableTargets.length" @click="selectAllTargets">全选</el-button>
                  <el-button size="small" :disabled="!selectedTargets.length" @click="clearTargets">取消</el-button>
                  <el-button size="small" :disabled="!availableTargets.length" @click="invertTargets">反选</el-button>
                </div>
                <el-divider style="margin: 10px 0" />
                <div class="device-list">
                  <div
                    v-for="d in availableTargets"
                    :key="d.id"
                    class="device-item"
                    :class="{ selected: selectedTargets.includes(d.id) }"
                    @click="toggleTarget(d.id)"
                  >
                    <el-checkbox :model-value="selectedTargets.includes(d.id)" />
                    <span class="device-name">{{ deviceDisplayName(d) }}</span>
                    <el-tag v-if="d.is_bigscreen" size="small" type="warning">大屏</el-tag>
                    <span class="device-status online">在线</span>
                  </div>
                  <el-empty v-if="!availableTargets.length" :image-size="60" description="无可接收设备" />
                </div>
              </div>
            </el-popover>

            <el-tag v-if="presenting" type="success" effect="dark" size="small">
              投屏中 ({{ presentTargetCount }} 台接收)
            </el-tag>
            <el-tag v-if="presenting && spSourceName" type="info" size="small">
              来源: {{ spSourceName }}
            </el-tag>
            <el-tag v-else-if="!presenting && sourceDeviceId" type="info" size="small">
              已选 {{ selectedTargets.length }} / {{ availableTargets.length }} 台接收
            </el-tag>
          </div>

          <div class="control-right">
            <span class="control-label">来源</span>
            <el-select
              v-model="sourceDeviceId"
              filterable
              clearable
              placeholder="选择在线学生"
              class="sp-source-select"
              :disabled="presenting"
            >
              <DeviceOptions :devices="onlineDevices">
                <template #default="{ device }">
                  <el-option :label="deviceDisplayName(device)" :value="device.id" />
                </template>
              </DeviceOptions>
            </el-select>

            <el-checkbox
              v-model="spNotifySource"
              :disabled="presenting"
              title="被投屏的学生屏幕右下角弹出提示并保留一个小圆点,让其知道屏幕正在共享;关闭=静默共享(学生不知情)。"
            >
              提示学生
            </el-checkbox>

            <BroadcastProfileControls
              v-model="broadcastProfile"
              :running="presenting"
              @params-change="onProfileParamsChange"
              @mode-change="onProfileModeChange"
            />

            <UiButton
              v-if="!presenting"
              variant="primary"
              :disabled="!sourceDeviceId || selectedTargets.length === 0"
              :title="!sourceDeviceId ? '请先选择投屏来源' : (selectedTargets.length === 0 ? '请至少选择一台接收设备' : '')"
              @click="handleStartStudentPresent"
            >
              开始投屏
            </UiButton>
            <UiButton
              v-else
              variant="danger"
              @click="handleStopStudentPresent"
            >
              停止投屏
            </UiButton>
          </div>
        </div>
      </UiCard>

      <!-- 来源预览(投屏中):与教师广播的本地预览同款卡片 -->
      <UiCard v-if="presenting" class="preview-card">
        <template #header>
          <div class="preview-header">
            <span>来源预览</span>
            <el-tag v-if="presentTransport === 'v3' && previewFirstFrame" type="success" size="small">实时</el-tag>
            <el-tag v-else-if="presentTransport === 'v3'" type="info" size="small">等待画面…</el-tag>
            <span v-if="spSourceName" class="control-hint">{{ spSourceName }} 的屏幕(与学生同帧)</span>
          </div>
        </template>
        <div class="preview-body">
          <canvas
            v-if="presentTransport === 'v3' && previewSupported"
            ref="previewCanvasRef"
            class="preview-video"
          />
          <div v-else class="preview-empty">
            <template v-if="presentTransport !== 'v3'">兼容模式暂不支持来源预览</template>
            <template v-else>当前浏览器不支持 WebCodecs 解码，无法预览(请用 Chrome / Edge)</template>
          </div>
        </div>
      </UiCard>

      <UiCard v-if="presenting" class="health-card">
        <BroadcastPerformancePanel
          v-model:selected-ids="selectedHealthIds"
          :target-fps="fps"
          :source="sourceTelemetry"
          :devices="healthRows"
          :mode-changing="modeChanging"
          @set-mode="setModeForDevices"
        />
      </UiCard>

      <!-- 空态引导(与「广播我的屏幕」同款) -->
      <div v-if="!presenting" class="empty-hint">
        <el-empty description="选择一台在线学生作为投屏来源，再选接收设备后点「开始投屏」">
          <template #image>
            <el-icon :size="64" style="color: var(--accent)"><User /></el-icon>
          </template>
        </el-empty>
        <div class="hint-steps">
          <p>1. 在「来源」里选 1 台在线学生（其屏幕将被共享给其他人）</p>
          <p>2. 点「接收: 已选 N 台」勾选要观摩的学生机（默认全选其余在线设备）</p>
          <p>3. 可选：开启「提示学生」告知来源学生，或「锁定键鼠」防止观看学生乱动</p>
          <p>4. 点「开始投屏」，被选学生即可全屏看到来源画面</p>
        </div>
      </div>
    </div>
    <!-- /模式 B -->
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'ScreenBroadcast' })
import { ref, computed, onBeforeUnmount, nextTick, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ArrowDown, Monitor, User } from '@element-plus/icons-vue'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'
import { createWsTicket } from '@/api/auth'
import {
  startBroadcast, stopBroadcast,
  broadcastSetParams,
  broadcastPause, broadcastResume,
  broadcastSetMode, broadcastRequestKeyframe,
  broadcastUpdateTargets, getBroadcastStatus,
  startStudentPresent, stopStudentPresent, studentPresentDisplay,
  startStudentPresentV3, stopStudentPresentV3,
  reportEncoderEvent,
} from '@/api/screenbroadcast'
import DeviceSelector from '@/components/common/DeviceSelector.vue'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import BroadcastProfileControls from '@/components/screenbroadcast/BroadcastProfileControls.vue'
import BroadcastPerformancePanel from '@/components/screenbroadcast/BroadcastPerformancePanel.vue'
import { bigscreenFirst } from '@/stores/deviceLayout'
import { UiCard, UiButton } from '@/components/ui'
import { useIsMobile } from '@/utils/responsive'
import {
  normalizeBroadcastProfile,
  profileDimensions,
  qualityToBitrateKbps,
  sourceStreamMode,
  type BroadcastProfile,
} from './screenbroadcast.profile'
import { buildStudentPresentPayload } from './screenbroadcast.present-payload'
import {
  WebCodecsEncoder,
  packBcfrFrame,
  type EncodedFrame,
} from './screenbroadcast.encoder'
import { BroadcastPreviewDecoder, unpackBcfrFrame } from './screenbroadcast.decoder'
import {
  SOURCE_STATS_INTERVAL_MS,
  SlidingRate,
  StaticFrameMode,
} from './screenbroadcast.metrics'
import {
  BroadcastSessionGeneration,
  rebindBroadcastSession,
} from './screenbroadcast.session-generation'
import {
  COMPAT_WORKER_CONFIG,
  CompatStreamController,
  CompatWorkerLifecycle,
  StaticFrameSnapshot,
  acceptsCompatControlMessage,
  buildCompatBcfrParts,
  requestSourceKeyframes,
  routeBroadcastKeyframeRequest,
  shouldCaptureAtFps,
  shouldEmitStaticRefresh,
  sourceStreamsForEncoderMode,
  type CompatWorkerContext,
  type CompatWorkerPayload,
} from './screenbroadcast.compat'

const devicesStore = useDevicesStore()
const route = useRoute()
const router = useRouter()

// ── 控制状态 ──

const SETTINGS_KEY = 'screenbroadcast.settings.v1'

function loadSettings(): BroadcastProfile {
  try {
    const raw = localStorage.getItem(SETTINGS_KEY)
    if (raw) {
      const obj = JSON.parse(raw)
      return normalizeBroadcastProfile(obj)
    }
  } catch { /* ignore */ }
  return normalizeBroadcastProfile({ resolution: '720p', fps: 15, quality: 60, mode: 'fullscreen', lockInput: true })
}

function saveSettings() {
  try {
    localStorage.setItem(SETTINGS_KEY, JSON.stringify({
      resolution: resolution.value,
      fps: fps.value,
      quality: quality.value,
      encoderMode: encoderMode.value,
      mode: clientMode.value,
      lockInput: lockInput.value,
    }))
  } catch { /* ignore */ }
}

const _settings = loadSettings()

const broadcasting = ref(false)
const loading = ref(false)
const paused = ref(false)
const targetCount = ref(0)
const resolution = ref<'720p' | '1080p'>(_settings.resolution)
const fps = ref(_settings.fps)
const quality = ref(_settings.quality)
// 'auto' = 先试 hardware H.264, 失败回退 mjpeg tile
// 'hardware' = 强制 H.264 (老 GPU 不支持时报错)
// 'software' = 强制 mjpeg tile (现有 Worker 路径, 兼容性最好)
const encoderMode = ref<'auto' | 'hardware' | 'software'>(_settings.encoderMode)
const activeEncoder = ref<'h264' | 'mjpeg' | ''>('')
// H.264 编码器当前是否被"强制软件"(硬件编码器被后台标签页回收后的降级态)。
// ''  = 正常(硬件优先,浏览器自选)；'software' = 已降级为软件 openh264。
// 决定编码指示器文案 + 切回前台时是否需要升回硬件。
const encoderAccel = ref<'' | 'software'>('')
interface StreamDemand {
  compat_required: boolean
  compat_fps: number
  compat_quality: number
  force_keyframe: boolean
}

const streamDemand = ref<StreamDemand>({
  compat_required: false,
  compat_fps: _settings.fps,
  compat_quality: _settings.quality,
  force_keyframe: false,
})
const compatController = new CompatStreamController()
compatController.updateDemand(streamDemand.value)

function applyStreamDemand(raw: any) {
  if (!raw || typeof raw !== 'object') return
  const demand = {
    compat_required: !!raw.compat_required,
    compat_fps: Math.max(1, Math.min(60, Number(raw.compat_fps) || fps.value)),
    compat_quality: Math.max(20, Math.min(90, Number(raw.compat_quality) || quality.value)),
    force_keyframe: !!raw.force_keyframe,
  }
  compatController.updateDemand(demand)
  streamDemand.value = demand
  if (broadcasting.value) _syncCompatWorkerLifecycle()
  if (demand.force_keyframe) requestKeyframeNow()
}

// 来源采集/编码严格保持用户配置；慢接收端只切换自己的 route。
const effectiveQuality = computed(() => quality.value)
const effectiveFps = computed(() => fps.value)

watch([resolution, fps, quality, encoderMode], saveSettings)

// ── 模式切换(广播我的屏幕 / 投屏学生屏幕,互斥) ──
// 顶部分段二选一,下方只显示当前模式面板;某模式进行中时另一标签禁用,
// 杜绝"看不见却仍在跑的投屏"。上次所选模式持久化到 localStorage。
const isMobile = useIsMobile(900)
const supportsDisplayMedia = computed(() =>
  typeof navigator !== 'undefined' &&
  !!navigator.mediaDevices &&
  typeof navigator.mediaDevices.getDisplayMedia === 'function',
)

const MODE_KEY = 'screenbroadcast.activeMode.v1'
function loadActiveMode(): 'teacher' | 'student' {
  const canCapture =
    typeof navigator !== 'undefined' &&
    !!navigator.mediaDevices &&
    typeof navigator.mediaDevices.getDisplayMedia === 'function'
  if (!canCapture) return 'student'
  try {
    return localStorage.getItem(MODE_KEY) === 'student' ? 'student' : 'teacher'
  } catch { return 'teacher' }
}
const activeMode = ref<'teacher' | 'student'>(loadActiveMode())
const teacherTabDisabled = computed(() => presenting.value)
const studentTabDisabled = computed(() => broadcasting.value)
function switchMode(m: 'teacher' | 'student') {
  if (m === 'teacher' && teacherTabDisabled.value) return
  if (m === 'student' && studentTabDisabled.value) return
  activeMode.value = m
}
watch(activeMode, (m) => {
  try { localStorage.setItem(MODE_KEY, m) } catch { /* ignore */ }
})

const isSecureContext = computed(() =>
  window.isSecureContext ||
  location.hostname === 'localhost' ||
  location.hostname === '127.0.0.1'
)

// ── 帧统计 ──

const sentFrames = ref(0)
const lastSentAt = ref(0)
const captureRate = new SlidingRate()
const captureRate1s = new SlidingRate(1000)
const encodeRate = new SlidingRate()
const encodeRate1s = new SlidingRate(1000)
const sendRate = new SlidingRate()
const staticFrameMode = new StaticFrameMode()
const broadcastSessionGeneration = new BroadcastSessionGeneration()
let sourceStatsTimer: number | null = null
let sourceStatsSessionId = ''
let sourceGenerationToken = 0
const sourceTelemetry = ref({
  capture_fps: null as number | null,
  encode_fps: null as number | null,
  capture_fps_1s: null as number | null,
  encode_fps_1s: null as number | null,
  ingress_fps: null as number | null,
  ingress_fps_1s: null as number | null,
  static_mode: false,
})

function markCaptureRate() {
  captureRate.mark()
  captureRate1s.mark()
}

function markEncodeRate() {
  encodeRate.mark()
  encodeRate1s.mark()
}

function reportSourceStats() {
  if (!ws || ws.readyState !== WebSocket.OPEN) return
  if (!sourceStatsSessionId) return
  if (mediaStream) {
    const track = mediaStream.getVideoTracks()[0]
    if (!track || track.readyState !== 'live') return
  }
  const capture_fps = captureRate.snapshot()
  const encode_fps = encodeRate.snapshot()
  const capture_fps_1s = captureRate1s.snapshot()
  const encode_fps_1s = encodeRate1s.snapshot()
  const send_fps = sendRate.snapshot()
  sourceTelemetry.value = {
    capture_fps,
    encode_fps,
    capture_fps_1s,
    encode_fps_1s,
    ingress_fps: sourceTelemetry.value.ingress_fps,
    ingress_fps_1s: sourceTelemetry.value.ingress_fps_1s,
    static_mode: staticFrameMode.active,
  }
  try {
    ws.send(JSON.stringify({
      type: 'broadcast_source_stats', session_id: sourceStatsSessionId,
      capture_fps, encode_fps, capture_fps_1s, encode_fps_1s, send_fps,
      encode_queue_size: 0,
      static_mode: staticFrameMode.active,
    }))
  } catch { /* ignore */ }
  // Safety belt if a server does not send periodic_refresh: keep static screen
  // broadcasts alive locally so receiver deadman unlock (60s) never trips.
  if (
    broadcasting.value
    && !paused.value
    && Number.isFinite(lastFrameSentMs)
    && performance.now() - lastFrameSentMs >= STATIC_KEEPALIVE_FALLBACK_MS
  ) {
    requestKeyframeNow()
    void _emitStaticRefreshFrame()
  }
}

function startSourceStats(sessionId: string) {
  if (sourceStatsTimer != null) window.clearInterval(sourceStatsTimer)
  captureRate.reset()
  captureRate1s.reset()
  encodeRate.reset()
  encodeRate1s.reset()
  sendRate.reset()
  staticFrameMode.reset()
  sourceStatsSessionId = sessionId
  sourceGenerationToken = broadcastSessionGeneration.start(sessionId)
  sourceStatsTimer = window.setInterval(reportSourceStats, SOURCE_STATS_INTERVAL_MS)
}
const frameStats = computed(() => {
  if (!broadcasting.value) return ''
  return `已发送 ${sentFrames.value} 帧`
})

// ── 教师控制学生端显示模式 ──

// 开播前可选初始模式（全屏/窗口）；广播中由下方 toggleMode 实时切换。
const clientMode = ref<'fullscreen' | 'windowed'>(_settings.mode)
const confirmedClientMode = ref<'fullscreen' | 'windowed'>(_settings.mode)
const modeChanging = ref(false)
// 全屏投屏时是否锁定学生端键鼠 + 隐藏指针（默认开，仅开播前可改）。
const lockInput = ref<boolean>(_settings.lockInput)

const broadcastProfile = computed<BroadcastProfile>({
  get: () => ({
    resolution: resolution.value,
    fps: fps.value,
    quality: quality.value,
    encoderMode: encoderMode.value,
    mode: clientMode.value,
    lockInput: lockInput.value,
  }),
  set: (value) => {
    const normalized = normalizeBroadcastProfile(value)
    resolution.value = normalized.resolution
    fps.value = normalized.fps
    quality.value = normalized.quality
    encoderMode.value = normalized.encoderMode
    clientMode.value = normalized.mode
    lockInput.value = normalized.lockInput
  },
})

watch([clientMode, lockInput], saveSettings)

async function toggleMode() {
  if (modeChanging.value) return
  const newMode = clientMode.value === 'fullscreen' ? 'windowed' : 'fullscreen'
  modeChanging.value = true
  try {
    const result = await broadcastSetMode(newMode)
    if (!result.ok) throw new Error(result.error || `切换失败：${result.failed_ids?.length || 0} 台未响应`)
    clientMode.value = newMode
    confirmedClientMode.value = newMode
  } catch (e: any) {
    clientMode.value = confirmedClientMode.value
    ElMessage.error(e?.message || '切换显示模式失败')
  } finally {
    modeChanging.value = false
  }
}

function onProfileParamsChange() {
  if (presenting.value && presentTransport.value === 'v3') {
    void onPresentV3ParamChange()
    return
  }
  void onParamChange()
}

async function onProfileModeChange(mode: 'fullscreen' | 'windowed') {
  const previousMode = confirmedClientMode.value
  if (!broadcasting.value && !presenting.value) return
  if (modeChanging.value) {
    clientMode.value = previousMode
    return
  }
  modeChanging.value = true
  try {
    if (broadcasting.value || presentTransport.value === 'v3') {
      const res = await broadcastSetMode(mode)
      if (!res.ok) throw new Error(res.error || `切换失败：${res.failed_ids?.length || 0} 台未响应`)
    } else {
      const res = await studentPresentDisplay(mode)
      if (!res.ok) throw new Error(res.error || '切换显示模式失败')
    }
    confirmedClientMode.value = mode
  } catch (e: any) {
    broadcastProfile.value = { ...broadcastProfile.value, mode: previousMode }
    ElMessage.error(e?.message || '切换显示模式失败')
  } finally {
    modeChanging.value = false
  }
}

async function setModeForDevices(mode: 'fullscreen' | 'windowed', targetIds: string[]) {
  if (!targetIds.length || modeChanging.value) return
  modeChanging.value = true
  try {
    const result = await broadcastSetMode(mode, targetIds)
    if (!result.ok) {
      const failed = result.failed_ids?.length || 0
      const succeeded = Math.max(0, targetIds.length - failed)
      if (result.partial) ElMessage.warning(`已切换 ${succeeded} 台，${failed} 台失败`)
      else ElMessage.error(result.error || `${failed || targetIds.length} 台切换失败`)
      return
    }
    ElMessage.success(`已对 ${targetIds.length} 台设备切到${mode === 'fullscreen' ? '全屏' : '窗口'}模式`)
  } catch (e: any) {
    ElMessage.error(e?.message || '切换显示模式失败')
  } finally {
    modeChanging.value = false
  }
}

async function handlePause() {
  try {
    await broadcastPause()
    paused.value = true
  } catch (e: any) {
    ElMessage.error(`暂停失败: ${e.message || e}`)
  }
}

async function handleResume() {
  try {
    await broadcastResume()
    paused.value = false
    // 恢复后强制下一帧关键帧，并在桌面静止时主动补发一帧
    requestKeyframeNow()
    void _emitStaticRefreshFrame()
  } catch (e: any) {
    ElMessage.error(`继续失败: ${e.message || e}`)
  }
}

async function handleForceKeyframe() {
  if (h264Encoder) {
    requestKeyframeNow()
    if (shouldEmitStaticRefresh(performance.now(), lastFrameSentMs, effectiveFps.value, 'manual')) {
      void _emitStaticRefreshFrame()
    }
    ElMessage.success('已请求下一帧为关键帧')
  } else {
    // mjpeg 路径: 通过 server keyframe 端点反向触发 worker reset
    try {
      await broadcastRequestKeyframe()
      if (captureWorker) {
        captureWorker.postMessage({ type: 'reset' })
      }
      resetCompatKeyframe()
      if (shouldEmitStaticRefresh(performance.now(), lastFrameSentMs, effectiveFps.value, 'manual')) {
        void _emitStaticRefreshFrame()
      }
      ElMessage.success('已请求关键帧')
    } catch { /* ignore */ }
  }
}

// 热改参数: FPS / 画质 -> 通知 server 持久化 + 本地路径生效
let paramChangeTimer: number | null = null
let presentV3ParamChangeTimer: number | null = null
async function onParamChange() {
  if (!broadcasting.value) return
  // debounce 300ms (输入框频繁触发)
  if (paramChangeTimer != null) window.clearTimeout(paramChangeTimer)
  paramChangeTimer = window.setTimeout(async () => {
    paramChangeTimer = null
    try {
      await broadcastSetParams(quality.value, fps.value)
    } catch { /* ignore */ }
    // MJPEG 路径: worker 支持热改 quality, fps 通过 lastCaptureMs 间隔自动生效
    if (captureWorker) {
      captureWorker.postMessage({ type: 'config', quality: effectiveQuality.value })
    }
    // H.264 路径: 码率/帧率改动需要重建 encoder (configure 不支持运行时改 framerate);
    // 简化处理: 仅当 fps 跨档变化或 quality 大幅改变时才重建; 这里全部重建图省事
    if (activeEncoder.value === 'h264' && mediaStream) {
      const maxRes = resolutionMap[resolution.value]
      const old = h264Encoder
      h264Encoder = null
      const ok = await _initH264Encoder(maxRes)
      if (!ok) {
        h264Encoder = old  // 复用旧的, 别让画面断
        ElMessage.warning('参数热改失败, 沿用原编码器')
      } else if (old) {
        try { old.close() } catch { /* ignore */ }
      }
    }
  }, 300)
}

async function onPresentV3ParamChange() {
  if (presentV3ParamChangeTimer != null) window.clearTimeout(presentV3ParamChangeTimer)
  presentV3ParamChangeTimer = window.setTimeout(async () => {
    presentV3ParamChangeTimer = null
    if (!presenting.value || presentTransport.value !== 'v3') return
    try {
      await broadcastSetParams(
        quality.value,
        fps.value,
        qualityToBitrateKbps(broadcastProfile.value),
      )
    } catch {
      ElMessage.error('学生投屏参数热更新失败')
    }
  }, 300)
}

// ── DOM 引用 ──

const previewVideoRef = ref<HTMLVideoElement>()
const captureCanvasRef = ref<HTMLCanvasElement>()

// ── 采集状态 ──

let mediaStream: MediaStream | null = null
let captureTimer: number | null = null
let captureRvfcId: number | null = null
let captureReader: any = null
let lastCaptureMs = Number.NEGATIVE_INFINITY
let lastFrameSentMs = Number.NEGATIVE_INFINITY
let staticRefreshInFlight = false
const staticFrameSnapshot = new StaticFrameSnapshot()
const STATIC_KEEPALIVE_FALLBACK_MS = 6500
let ws: WebSocket | null = null
// ── admin WS 韧性（心跳 + 断线自愈） ──
// 老 bug：admin WS 一断（空闲代理踢连 / 瞬断），服务端会把整场广播停掉（给所有学生发
// stop），而 WebUI 只把 ws 置 null、broadcasting 仍为 true → 学生窗全没了、网页却还显示
// "投屏中"。这里加：①心跳保活 + 快速感知断线；②意外断开时自动重连并续播。
let wsHeartbeatTimer: number | null = null
let wsReconnecting = false
let wsIntentionalClose = false       // cleanup() 主动关闭时置位，避免触发自愈重连
const WS_HEARTBEAT_MS = 15000
const WS_MAX_RECONNECT = 8
let h264Encoder: WebCodecsEncoder | null = null
let h264Seq = 0
// 本场采集分辨率(供后台回收后重建编码器、切回前台升回硬件时复用)
let currentMaxRes: { width: number, height: number } | null = null
// 本场采集源真实分辨率(采集轨道/预览视频报告的原始宽高) —— 供 H.264 编码器按
// 源宽高比配置目标尺寸,避免非 16:9 屏(16:10 / 带鱼屏)被强拉成 16:9 而压扁。
let captureSrcDims: { width: number, height: number } | null = null
// 编码器正在重建中(降级/升级),防止 onEncoderError 与可见性回调并发重入
let encoderRebuilding = false

// ── 分辨率映射 ──

const resolutionMap = {
  '720p': { width: 1280, height: 720 },
  '1080p': { width: 1920, height: 1080 },
}

const previewSrc = ref(false)

// ── 操作 ──

function buildStartReq() {
  const maxRes = profileDimensions(broadcastProfile.value)
  const selectedIds = devicesStore.selectedIds
  return {
    source_type: 'teacher' as const,
    source_stream_mode: sourceStreamMode(broadcastProfile.value),
    device_ids: selectedIds.length > 0 ? selectedIds : undefined,
    quality: broadcastProfile.value.quality,
    fps: broadcastProfile.value.fps,
    max_width: maxRes.width,
    max_height: maxRes.height,
    mode: broadcastProfile.value.mode,
    lock_input: broadcastProfile.value.lockInput,
  }
}

async function handleStart() {
  loading.value = true
  activeMode.value = 'teacher'   // 广播我的屏幕始终在教师模式
  try {
    // 1. 检查安全上下文（getDisplayMedia 仅在 HTTPS 或 localhost 下可用）
    if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia) {
      ElMessage.error('浏览器不支持屏幕采集。请使用 https:// 或 localhost 访问本页面。')
      loading.value = false
      return
    }

    // 2. 请求屏幕采集权限
    // 给系统选屏器"减负":选屏器要为每个屏幕/窗口/标签页渲染实时预览,配置一般的
    // 机房 PC + 开着很多窗口时又重又慢(打开/取消都卡)。下面几个选项能减轻负担:
    //  - selfBrowserSurface:'exclude' 从候选里排除本控制页自身,消除"标签页预览
    //    自己"的递归采集开销(最大头);老师本就不会投这个控制页。
    //  - displaySurface:'monitor'     默认落在"整个屏幕"页(老师投屏常态),减少一进
    //    去就渲染大量窗口/标签缩略图。
    //  - surfaceSwitching:'exclude'   去掉"共享时切换来源"入口。
    // 未支持这些字段的浏览器会自动忽略(安全降级)。注:原生对话框的关闭速度最终由
    // 浏览器掌控,JS 只在其关闭后才拿到结果,这里只能减负、无法直接让它关得更快。
    const maxRes = resolutionMap[resolution.value]
    const displayOpts: any = {
      video: {
        displaySurface: 'monitor',
        width: { ideal: maxRes.width },
        height: { ideal: maxRes.height },
        frameRate: { ideal: fps.value },
      },
      audio: false,
      selfBrowserSurface: 'exclude',
      surfaceSwitching: 'exclude',
    }
    mediaStream = await navigator.mediaDevices.getDisplayMedia(displayOpts)

    // 用户取消了屏幕选择
    if (!mediaStream || mediaStream.getVideoTracks().length === 0) {
      ElMessage.warning('未选择屏幕')
      loading.value = false
      return
    }

    // 监听用户在浏览器 UI 中点击「停止共享」
    mediaStream.getVideoTracks()[0].onended = () => {
      handleStop()
    }

    // 3. 先让预览卡片渲染出来，再绑定 srcObject
    previewSrc.value = true
    await nextTick()
    if (previewVideoRef.value) {
      previewVideoRef.value.srcObject = mediaStream
    }

    // 4. 通知服务端开始广播
    const res: any = await startBroadcast(buildStartReq())

    if (!res.ok) {
      throw new Error(res.error || '启动广播失败')
    }

    targetCount.value = res.target_count || 0
    applyStreamDemand(res.stream_demand)
    sentFrames.value = 0
    broadcasting.value = true

    // 5. 建立 WebSocket 并等待连通后再开始抽帧
    wsIntentionalClose = false
    await connectWS()
    startSourceStats(String(res.session_id || ''))
    await startCapture()

    ElMessage.success(`屏幕广播已开始，${targetCount.value} 台设备接收`)
  } catch (err: any) {
    if (err.name === 'NotAllowedError' || err.name === 'AbortError') {
      // 用户取消了屏幕选择
    } else {
      ElMessage.error(err.message || '启动广播失败')
    }
    cleanup()
  } finally {
    loading.value = false
  }
}

// 顶栏「屏幕广播」快捷按钮带 ?autostart=1 进入时，自动触发开始广播，
// 立即弹出浏览器屏幕选择器 —— 用户无需再点一次「开始广播」。
// immediate 既覆盖首次挂载，也覆盖已在本页时再次点击快捷按钮(query 变化)。
// getDisplayMedia 依赖按钮点击的瞬时激活仍在有效期内；直接刷新 URL 无手势时
// handleStart 会以 NotAllowedError 静默结束，不会报错打扰。
watch(
  () => route.query.autostart,
  (val) => {
    if (val == null) return
    // 消费掉 query，避免刷新页面 / 浏览器前进后退时重复自动触发
    router.replace({ query: { ...route.query, autostart: undefined } }).catch(() => {})
    // 已在广播 / 正在启动中则只清理 URL，不重复触发
    if (broadcasting.value || loading.value) return
    handleStart()
  },
  { immediate: true },
)

async function handleStop() {
  loading.value = true
  try {
    await stopBroadcast()
    ElMessage.info('屏幕广播已停止')
  } catch {
    // ignore
  } finally {
    cleanup()
    loading.value = false
  }
}

// ── 广播中实时跟随设备选择器 ──
// 教师在设备选择器里增减勾选 → 实时调整谁在接收投屏：
//   取消勾选 → 该设备立即停止接收；重新勾选 → 重新接收；
//   一台都没选 → 广播给全部在线设备，之后才开机的设备也自动加入。
// 仅在广播进行中生效；未广播时改选择只是为下次开播做准备。
let targetsSyncTimer: number | null = null
watch(
  () => devicesStore.selectedIds.slice().sort().join('|'),
  () => {
    if (!broadcasting.value) return
    // debounce 400ms：连续勾选合并为一次请求
    if (targetsSyncTimer != null) window.clearTimeout(targetsSyncTimer)
    targetsSyncTimer = window.setTimeout(async () => {
      targetsSyncTimer = null
      if (!broadcasting.value) return
      try {
        const res = await broadcastUpdateTargets(devicesStore.selectedIds)
        if (res.ok && typeof res.target_count === 'number') {
          targetCount.value = res.target_count
          if (res.added || res.removed) {
            const delta: string[] = []
            if (res.added) delta.push(`+${res.added}`)
            if (res.removed) delta.push(`-${res.removed}`)
            ElMessage.success(`广播目标已更新：${res.target_count} 台接收（${delta.join(' ')}）`)
          }
        }
      } catch {
        ElMessage.error('更新广播目标失败')
      }
    }, 400)
  },
)

function startHeartbeat() {
  stopHeartbeat()
  // 定期 ping 保活：穿透空闲代理超时 + 快速暴露死连接（服务端回 pong，本端忽略）。
  wsHeartbeatTimer = window.setInterval(() => {
    if (ws && ws.readyState === WebSocket.OPEN) {
      try { ws.send(JSON.stringify({ type: 'ping' })) } catch { /* ignore */ }
    }
  }, WS_HEARTBEAT_MS)
}

function stopHeartbeat() {
  if (wsHeartbeatTimer != null) {
    window.clearInterval(wsHeartbeatTimer)
    wsHeartbeatTimer = null
  }
}

function requestKeyframeNow() {
  requestSourceKeyframes({
    hasPrimary: !!h264Encoder,
    hasSoftwareCompat: !!captureWorker,
  }, {
    requestPrimary: () => h264Encoder?.requestKeyframe(),
    resetSoftwareCompat: () => captureWorker?.postMessage({ type: 'reset' }),
    resetDemandedCompat: resetCompatKeyframe,
  })
}

function handleWsMessage(ev: MessageEvent, sourceSocket: WebSocket) {
  try {
    const m = JSON.parse(ev.data)
    if (!m) return
    const isCurrentSource = sourceSocket === ws
    if (m.type === 'broadcast_source_telemetry') {
      if (!isCurrentSource || String(m.session_id || '') !== sourceStatsSessionId) return
      sourceTelemetry.value = {
        capture_fps: nullableNumber(m.capture_fps),
        encode_fps: nullableNumber(m.encode_fps),
        capture_fps_1s: nullableNumber(m.capture_fps_1s),
        encode_fps_1s: nullableNumber(m.encode_fps_1s),
        ingress_fps: nullableNumber(m.ingress_fps),
        ingress_fps_1s: nullableNumber(m.ingress_fps_1s),
        static_mode: !!m.static_mode,
      }
    } else if (m.type === 'broadcast_keyframe_request') {
      // 学生端解码失败 / 新加入 / 服务端 5s periodic_refresh -> 强制关键帧；
      // 若桌面静止导致 getDisplayMedia 未吐新帧，主动从最新帧快照编码发送一帧，
      // 既防服务端 30s 僵尸清理误杀，也防学生端 60s 无帧死信解锁。
      routeBroadcastKeyframeRequest(
        m, sourceStatsSessionId, isCurrentSource, reason => {
          requestKeyframeNow()
          if (
            broadcasting.value
            && !paused.value
            && shouldEmitStaticRefresh(
              performance.now(), lastFrameSentMs, effectiveFps.value, reason,
            )
          ) {
            void _emitStaticRefreshFrame()
          }
        },
      )
    } else if (m.type === 'broadcast_stream_demand') {
      if (!acceptsCompatControlMessage(m, sourceStatsSessionId, isCurrentSource)) return
      applyStreamDemand(m)
    } else if (m.type === 'broadcast_device_event') {
      if (!isCurrentSource) return
      handleDeviceEvent(m)
    } else if (m.type === 'broadcast_ended') {
      if (!isCurrentSource) return
      // 服务端已结束本场广播（僵尸清理 / 源丢失收尾）→ 立即复位界面，
      // 不再停留在"投屏中"的假象。
      if (broadcasting.value) {
        ElMessage.warning('屏幕广播已被服务端结束' + (m.reason ? `（${m.reason}）` : ''))
        wsIntentionalClose = true
        cleanup()
      }
    }
  } catch { /* ignore */ }
}

async function connectWS(): Promise<void> {
  const ticket = await createWsTicket('admin_ws')
  return new Promise((resolve, reject) => {
    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
    let settled = false
    const socket = new WebSocket(
      `${protocol}//${location.host}/ws/admin?ticket=${encodeURIComponent(ticket)}`,
    )

    socket.onopen = () => {
      if (settled) { try { socket.close() } catch { /* ignore */ } ; return }
      ws = socket
      settled = true
      startHeartbeat()
      resolve()
    }

    socket.onmessage = event => handleWsMessage(event, socket)

    socket.onclose = () => {
      stopHeartbeat()
      if (ws === socket) ws = null
      if (!settled) { settled = true; reject(new Error('WebSocket 连接已关闭')); return }
      // 已建立过的连接意外断开：非主动关闭且仍在广播 → 自愈重连续播。
      if (wsIntentionalClose || !broadcasting.value) return
      void scheduleReconnect()
    }

    socket.onerror = () => {
      if (!settled) { settled = true; reject(new Error('WebSocket 连接失败')) }
    }

    // 超时保护
    setTimeout(() => {
      if (!settled && socket.readyState !== WebSocket.OPEN) {
        settled = true
        try { socket.close() } catch { /* ignore */ }
        reject(new Error('WebSocket 连接超时'))
      }
    }, 5000)
  })
}

async function reconcileAfterReconnect(): Promise<boolean> {
  // admin WS 重连成功后核对服务端会话状态：
  //   仍 active → 命中服务端宽限期，帧会自动经新 ws 续传，请求关键帧让学生快速恢复；
  //   已结束   → 复用仍存活的本地采集流原参数重开一场（无需教师再次选屏）。
  try {
    const st: any = await getBroadcastStatus()
    if (st && st.active) {
      requestKeyframeNow()
      return true
    }
    const track = mediaStream?.getVideoTracks?.()[0]
    if (mediaStream && track && track.readyState === 'live') {
      const res: any = await startBroadcast(buildStartReq())
      if (res && res.ok) {
        targetCount.value = res.target_count || 0
        return await rebindBroadcastSession({
          previousSessionId: sourceStatsSessionId,
          nextSessionId: String(res.session_id || ''),
          hasLiveMediaStream: true,
          initialDemand: res.stream_demand,
        }, {
          invalidatePipeline: stopCapturePipelineForRebind,
          startSession: startSourceStats,
          applyInitialDemand: applyStreamDemand,
          rebuildPipelineFromExistingStream: startCapture,
          forceKeyframe: requestKeyframeNow,
        })
      }
    }
    return false
  } catch {
    return false
  }
}

async function scheduleReconnect(): Promise<void> {
  if (wsReconnecting) return
  wsReconnecting = true
  try {
    for (let attempt = 1; attempt <= WS_MAX_RECONNECT; attempt++) {
      if (!broadcasting.value || wsIntentionalClose) return
      const delay = Math.min(1000 * attempt, 4000)
      await new Promise(r => window.setTimeout(r, delay))
      if (!broadcasting.value || wsIntentionalClose) return
      try {
        await connectWS()
      } catch {
        continue   // 本次没连上，继续重试
      }
      if (await reconcileAfterReconnect()) {
        ElMessage.success('屏幕广播连接已恢复')
        return
      }
      break   // 连上了但服务端会话无法恢复 → 放弃
    }
  } finally {
    wsReconnecting = false
  }
  // 重连耗尽 / 无法恢复：明确停止，别让界面停在"投屏中"假象。
  if (broadcasting.value && !wsIntentionalClose) {
    ElMessage.error('屏幕广播连接已断开且无法恢复，已停止广播')
    try { await stopBroadcast() } catch { /* ignore */ }
    cleanup()
  }
}

// ── 设备性能反馈 (来自学生端 stats / thumbnail 上报) ──
interface DeviceHealth {
  deviceId: string
  lastSeen: number
  target_fps: number | null
  received_fps: number | null
  received_fps_1s: number | null
  displayed_fps: number | null
  displayed_fps_1s: number | null
  renderer: string
  route: string
  queue_depth: number | null
  frame_age_ms: number | null
  static_mode: boolean
  reason: string
  primary_ready: boolean | null
  primary_capable: boolean | null
  thumbnail?: string
}
const deviceHealth = ref<Record<string, DeviceHealth>>({})

const selectedHealthIds = ref<string[]>([])

const healthRows = computed(() => {
  const rows = Object.values(deviceHealth.value).map(h => {
    const dev = devicesStore.devices.find((d: any) => d.id === h.deviceId)
    return {
      ...h,
      id: h.deviceId,
      name: dev ? deviceDisplayName(dev) : h.deviceId,
    }
  })
  // 稳定排序: 按 deviceId 字典序, 避免每 5s stats 刷新时行顺序跳动
  // (跳动会让用户视觉上的选择目标"漂移"; 慢端仍可通过 lag_high 红字一眼识别)
  rows.sort((a, b) => a.deviceId.localeCompare(b.deviceId))
  return rows
})

function handleDeviceEvent(m: any) {
  const did = String(m.device_id || '')
  if (!did) return
  const action = String(m.action || '')
  const data = m.data || {}
  const existing = deviceHealth.value[did] || {
    deviceId: did,
    lastSeen: 0,
    target_fps: null,
    received_fps: null,
    received_fps_1s: null,
    displayed_fps: null,
    displayed_fps_1s: null,
    renderer: '',
    route: '',
    queue_depth: null,
    frame_age_ms: null,
    static_mode: false,
    reason: '',
    primary_ready: null,
    primary_capable: null,
  }
  if (action === 'stats') {
    existing.lastSeen = Date.now()
    existing.target_fps = nullableNumber(data.target_fps)
    existing.received_fps = nullableNumber(data.received_fps)
    existing.received_fps_1s = nullableNumber(data.received_fps_1s)
    existing.displayed_fps = nullableNumber(data.displayed_fps)
    existing.displayed_fps_1s = nullableNumber(data.displayed_fps_1s)
    existing.renderer = String(data.renderer || '')
    existing.route = String(data.route || '')
    existing.queue_depth = nullableNumber(data.queue_depth)
    existing.frame_age_ms = nullableNumber(data.frame_age_ms)
    existing.static_mode = !!data.static_mode
    existing.reason = String(data.reason || '')
    existing.primary_ready = nullableBoolean(data.primary_ready)
    existing.primary_capable = nullableBoolean(data.primary_capable)
  } else if (action === 'thumbnail') {
    const fmt = String(data.format || 'webp')
    const b64 = String(data.data || '')
    if (b64) existing.thumbnail = `data:image/${fmt};base64,${b64}`
    existing.lastSeen = Date.now()
  }
  deviceHealth.value = { ...deviceHealth.value, [did]: existing }
}

function nullableNumber(value: unknown): number | null {
  if (value == null || value === '') return null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

function nullableBoolean(value: unknown): boolean | null {
  return value == null ? null : !!value
}

// ── 学生投屏 ──

const spNotifySource = ref(true)
const presenting = ref(false)
const presentTransport = ref<'v3' | 'webrtc' | ''>('')
const presentSourceId = ref('')
const presentTargetCount = ref(0)
let studentPerformanceTimer: number | null = null

function stopStudentPerformance() {
  if (studentPerformanceTimer != null) {
    window.clearInterval(studentPerformanceTimer)
    studentPerformanceTimer = null
  }
}

async function refreshStudentPerformance() {
  if (!presenting.value || presentTransport.value !== 'v3') return
  try {
    const status = await getBroadcastStatus()
    if (
      !status.active
      || status.source_type !== 'student'
      || status.source_device_id !== presentSourceId.value
    ) return
    const source = status.source_stats || {}
    const expectedStream = status.source_stream_mode === 'compat_only' ? 'compat' : 'primary'
    sourceTelemetry.value = {
      capture_fps: nullableNumber(source.capture_fps),
      encode_fps: nullableNumber(source.encode_fps),
      capture_fps_1s: nullableNumber(source.capture_fps_1s),
      encode_fps_1s: nullableNumber(source.encode_fps_1s),
      ingress_fps: nullableNumber(status.ingress_fps_by_stream?.[expectedStream]),
      ingress_fps_1s: nullableNumber(status.ingress_fps_1s_by_stream?.[expectedStream]),
      static_mode: !!source.static_mode,
    }
    const next: Record<string, DeviceHealth> = {}
    for (const row of status.devices || []) {
      next[row.id] = {
        deviceId: row.id,
        lastSeen: row.telemetry_updated_at ? row.telemetry_updated_at * 1000 : Date.now(),
        target_fps: nullableNumber(row.target_fps),
        received_fps: nullableNumber(row.received_fps),
        received_fps_1s: nullableNumber(row.received_fps_1s),
        displayed_fps: nullableNumber(row.displayed_fps),
        displayed_fps_1s: nullableNumber(row.displayed_fps_1s),
        renderer: row.renderer || '', route: row.route || '',
        queue_depth: nullableNumber(row.queue_depth),
        frame_age_ms: nullableNumber(row.frame_age_ms),
        static_mode: !!row.static_mode, reason: row.reason || '',
        primary_ready: nullableBoolean(row.primary_ready),
        primary_capable: nullableBoolean(row.primary_capable),
      }
    }
    deviceHealth.value = next
  } catch { /* polling retries on the next bounded tick */ }
}

function startStudentPerformance() {
  stopStudentPerformance()
  void refreshStudentPerformance()
  studentPerformanceTimer = window.setInterval(refreshStudentPerformance, 1000)
}

// ── 来源预览(v3):教师 WebUI 用 admin WS 收编码帧 + WebCodecs 解码显示 ──
const previewCanvasRef = ref<HTMLCanvasElement>()
const previewFirstFrame = ref(false)   // 已收到并解出第一帧
const previewSupported = BroadcastPreviewDecoder.isSupported()
let previewWs: WebSocket | null = null
let previewDecoder: BroadcastPreviewDecoder | null = null

// 投屏来源:面板内独立选择(在线设备),与上方设备选择器解耦,
// 消除"同一个选择框在两个模式里含义不同"的混淆。
const sourceDeviceId = ref('')
const selectedTargets = ref<string[]>([])
// 教师是否手动改过接收设备:默认"全选在线",一旦手动增删/全选/反选/取消就置位,
// 之后不再主动全选(保留教师的选择),直到刷新页面(组件重挂 → 复位 false)。
const targetsTouched = ref(false)

const onlineDevices = computed(() =>
  (devicesStore.devices as any[]).filter((d: any) => d.online),
)

// 可接收设备 = 在线设备里排除来源本身;大屏排前(投屏给大屏是主用例)。
// 仅影响展示顺序,全选/反选/默认全选只取 id 集合,不受重排影响。
const availableTargets = computed(() =>
  bigscreenFirst(onlineDevices.value.filter((d: any) => d.id !== sourceDeviceId.value)),
)

// 接收选择器禁用:未投屏时须先选来源;投屏中仅 v3 支持实时增减(兼容路无端点)。
const receiverPickerDisabled = computed(() =>
  presenting.value ? presentTransport.value !== 'v3' : !sourceDeviceId.value,
)
const receiverPickerTip = computed(() => {
  if (presenting.value && presentTransport.value !== 'v3') return '兼容模式下不支持投屏中调整接收设备'
  if (!presenting.value && !sourceDeviceId.value) return '请先选择投屏来源'
  return ''
})

// 换来源时:新来源不能同时当接收方,先从已选里剔除;未手动改过则默认全选其余在线设备。
watch(sourceDeviceId, () => {
  if (sourceDeviceId.value) {
    selectedTargets.value = selectedTargets.value.filter(id => id !== sourceDeviceId.value)
  }
  if (!targetsTouched.value) {
    selectedTargets.value = availableTargets.value.map((d: any) => d.id)
  }
})

const spSourceName = computed(() => {
  if (!presentSourceId.value) return ''
  const dev = devicesStore.devices.find((d: any) => d.id === presentSourceId.value)
  return dev ? deviceDisplayName(dev) : presentSourceId.value
})

function selectAllTargets() {
  targetsTouched.value = true
  selectedTargets.value = availableTargets.value.map((d: any) => d.id)
}

function clearTargets() {
  targetsTouched.value = true
  selectedTargets.value = []
}

function toggleTarget(id: string) {
  targetsTouched.value = true
  const i = selectedTargets.value.indexOf(id)
  if (i >= 0) selectedTargets.value.splice(i, 1)
  else selectedTargets.value.push(id)
}

function invertTargets() {
  targetsTouched.value = true
  const allIds = availableTargets.value.map((d: any) => d.id)
  selectedTargets.value = allIds.filter(id => !selectedTargets.value.includes(id))
}

async function handleStartStudentPresent() {
  const sourceId = sourceDeviceId.value
  if (!sourceId) {
    ElMessage.warning('请先选择投屏来源')
    return
  }
  if (selectedTargets.value.length === 0) {
    ElMessage.warning('请至少选择一台接收设备')
    return
  }
  const sourceDev = (devicesStore.devices as any[]).find((d: any) => d.id === sourceId)
  const source_label = sourceDev
    ? (sourceDev.bound_student_name
        ? `${sourceDev.name}/${sourceDev.bound_student_name}`
        : sourceDev.name)
    : sourceId
  const payload = buildStudentPresentPayload({
    sourceDeviceId: sourceId,
    targetDeviceIds: selectedTargets.value,
    notifySource: spNotifySource.value,
    sourceLabel: source_label,
    profile: broadcastProfile.value,
  })
  try {
    // 首选 v3 二进制管道: 源端硬/软编一次,服务端零转码扇出,规避
    // aiortc MediaRelay 每订阅者重编码(实为 MCU)的服务器 CPU 瓶颈
    const res = await startStudentPresentV3(payload)
    if (res.ok) {
      presentTransport.value = 'v3'
      presenting.value = true
      activeMode.value = 'student'
      presentSourceId.value = res.source_device_id || sourceId
      presentTargetCount.value = res.target_count ?? 0
      confirmedClientMode.value = broadcastProfile.value.mode
      ElMessage.success(`已开始学生投屏（v3），接收 ${res.target_count ?? 0} 台`)
      await applyInitialPresentMode()
      void startPreview()
      startStudentPerformance()
      return
    } else if (res.error !== 'publisher_unavailable') {
      ElMessage.error(res.error || '启动失败')
      return
    }
    // 源学生端不支持 v3 发布(老客户端/缺 PyAV) → 回退 WebRTC 路径。
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '启动失败')
    return
  }
  try {
    const res = await startStudentPresent(payload)
    if (res.ok) {
      presentTransport.value = 'webrtc'
      presenting.value = true
      activeMode.value = 'student'
      presentSourceId.value = res.source_device_id || sourceId
      presentTargetCount.value = res.target_count ?? 0
      ElMessage.success(`已开始学生投屏（兼容模式），接收 ${res.target_count ?? 0} 台`)
      await applyInitialPresentMode()
    } else {
      ElMessage.error(res.error || '启动失败')
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '启动失败')
  }
}

// 兼容 WebRTC 开始端点尚未将初始 mode 合入 start 命令，因此窗口模式需补发一次。
// v3 会话的 mode 已在启动请求中创建，不能再发送一次矫正请求。
async function applyInitialPresentMode() {
  if (presentTransport.value !== 'webrtc' || broadcastProfile.value.mode !== 'windowed') return
  try {
    await studentPresentDisplay('windowed')
  } catch { /* ignore */ }
}

// ── 投屏中实时增减接收设备(仅 v3 管道,复用 /update-targets;与教师广播同款) ──
// 兼容(webrtc)管道无实时调整端点 → 该场次接收设备在开播时固定,不触发更新。
let presentTargetsSyncTimer: number | null = null
watch(
  () => selectedTargets.value.slice().sort().join('|'),
  () => {
    if (!presenting.value || presentTransport.value !== 'v3') return
    // debounce 400ms:连续勾选合并为一次请求
    if (presentTargetsSyncTimer != null) window.clearTimeout(presentTargetsSyncTimer)
    presentTargetsSyncTimer = window.setTimeout(async () => {
      presentTargetsSyncTimer = null
      if (!presenting.value || presentTransport.value !== 'v3') return
      try {
        const res = await broadcastUpdateTargets(selectedTargets.value)
        if (res.ok && typeof res.target_count === 'number') {
          presentTargetCount.value = res.target_count
          if (res.added || res.removed) {
            const delta: string[] = []
            if (res.added) delta.push(`+${res.added}`)
            if (res.removed) delta.push(`-${res.removed}`)
            ElMessage.success(`接收设备已更新:${res.target_count} 台接收（${delta.join(' ')}）`)
          }
        }
      } catch {
        ElMessage.error('更新接收设备失败')
      }
    }, 400)
  },
)

async function handleStopStudentPresent() {
  stopPreview()
  stopStudentPerformance()
  try {
    if (presentTransport.value === 'v3') {
      await stopStudentPresentV3()
    } else {
      await stopStudentPresent()
    }
  } finally {
    presenting.value = false
    presentTransport.value = ''
    presentSourceId.value = ''
    presentTargetCount.value = 0
    deviceHealth.value = {}
    selectedHealthIds.value = []
  }
}

// 把解出的 VideoFrame 画到预览 canvas(按帧尺寸设内部分辨率,CSS object-fit 保比例)。
function onPreviewFrame(frame: any) {
  const canvas = previewCanvasRef.value
  if (!canvas) { try { frame.close() } catch { /* ignore */ } ; return }
  const w = frame.displayWidth || frame.codedWidth
  const h = frame.displayHeight || frame.codedHeight
  if (w && h && (canvas.width !== w || canvas.height !== h)) {
    canvas.width = w
    canvas.height = h
  }
  try {
    const ctx = canvas.getContext('2d')
    if (ctx) ctx.drawImage(frame, 0, 0)
  } catch { /* ignore */ } finally {
    try { frame.close() } catch { /* ignore */ }
  }
}

// 开启来源预览:另开一条 admin WS,订阅 v3 编码帧 → WebCodecs 解码画到 canvas。
// 仅 v3 投屏有服务端可转发的编码帧;兼容(webrtc)与不支持 WebCodecs 的浏览器不启用。
async function startPreview() {
  if (presentTransport.value !== 'v3' || !previewSupported) return
  stopPreview()
  previewFirstFrame.value = false
  try {
    const ticket = await createWsTicket('admin_ws')
    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const sock = new WebSocket(
      `${protocol}//${location.host}/ws/admin?ticket=${encodeURIComponent(ticket)}`,
    )
    sock.binaryType = 'arraybuffer'
    previewWs = sock
    previewDecoder = new BroadcastPreviewDecoder(
      (f) => onPreviewFrame(f),
      () => {
        // 解码器请求关键帧(起解/丢包恢复)→ 让服务端向源要一帧 IDR
        try {
          if (sock.readyState === WebSocket.OPEN) {
            sock.send(JSON.stringify({ type: 'request_broadcast_preview_keyframe' }))
          }
        } catch { /* ignore */ }
      },
    )
    sock.onopen = () => {
      try { sock.send(JSON.stringify({ type: 'subscribe_broadcast_preview' })) } catch { /* ignore */ }
    }
    sock.onmessage = (ev: MessageEvent) => {
      if (typeof ev.data === 'string') return   // admin WS 的 JSON(init/设备状态)忽略
      const parsed = unpackBcfrFrame(ev.data as ArrayBuffer)
      if (!parsed) return
      if (parsed.header.paused) return          // 暂停帧无 payload
      if (!previewFirstFrame.value) previewFirstFrame.value = true
      previewDecoder?.decode(parsed.header, parsed.payload)
    }
    sock.onclose = () => { if (previewWs === sock) previewWs = null }
    sock.onerror = () => { /* onclose 会接手 */ }
  } catch { /* ignore — 预览失败不影响投屏本身 */ }
}

function stopPreview() {
  previewFirstFrame.value = false
  if (previewWs) {
    const sock = previewWs
    previewWs = null
    try {
      if (sock.readyState === WebSocket.OPEN) {
        sock.send(JSON.stringify({ type: 'unsubscribe_broadcast_preview' }))
      }
    } catch { /* ignore */ }
    try { sock.close() } catch { /* ignore */ }
  }
  if (previewDecoder) {
    try { previewDecoder.close() } catch { /* ignore */ }
    previewDecoder = null
  }
}

// ── tile 差分采集（Worker 加速版） ──
//
// 主线程仅做 video → ImageBitmap 抓帧 + post 给 Worker；
// Worker 在 OffscreenCanvas 上完成 hash + JPEG 编码，零阻塞主线程。
// 若浏览器不支持 OffscreenCanvas/Worker，自动降级到主线程内联实现。

let captureWorker: Worker | null = null
let workerSupported = false
let compatWorkerLifecycle: CompatWorkerLifecycle | null = null

function _compatContext(): CompatWorkerContext {
  return { token: sourceGenerationToken, sessionId: sourceStatsSessionId }
}

function _handleCompatWorkerMessage(
  m: any,
  context: CompatWorkerContext,
  countAsSourceRate: boolean,
) {
  if (!broadcastSessionGeneration.accepts(context.token, context.sessionId)) return
  if (!m) return
  staticFrameMode.recordWorkerMessage(m.type, m.reason)
  if (m.type !== 'payload' || m.streamId !== 'compat') return
  if (!ws || ws.readyState !== WebSocket.OPEN) return
  const parts = buildCompatBcfrParts(
    m as CompatWorkerPayload,
    context.sessionId,
    Date.now(),
  )
  try {
    if (countAsSourceRate) markEncodeRate()
    ws.send(packBcfrFrame(parts.header, parts.payload))
    sentFrames.value++
    lastSentAt.value = Date.now()
    lastFrameSentMs = performance.now()
    if (countAsSourceRate) sendRate.mark()
  } catch { /* ignore */ }
}

function _ensureCompatWorkerLifecycle(): CompatWorkerLifecycle | null {
  if (compatWorkerLifecycle) return compatWorkerLifecycle
  if (typeof OffscreenCanvas === 'undefined' || typeof Worker === 'undefined') return null
  compatWorkerLifecycle = new CompatWorkerLifecycle({
    createWorker: () => new Worker(
      new URL('./screenbroadcast.worker.ts', import.meta.url),
      { type: 'module' },
    ),
    accepts: (token, sessionId) => broadcastSessionGeneration.accepts(token, sessionId),
    onMessage: (message, context) => _handleCompatWorkerMessage(message, context, false),
  })
  return compatWorkerLifecycle
}

function _syncCompatWorkerLifecycle() {
  const context = _compatContext()
  if (!context.token || !context.sessionId) return
  const streamPlan = sourceStreamsForEncoderMode(
    encoderMode.value,
    streamDemand.value.compat_required,
  )
  const enabled = activeEncoder.value === 'h264' && streamPlan.compat
  if (!enabled) {
    compatWorkerLifecycle?.update(false, streamDemand.value, context)
    return
  }
  try {
    _ensureCompatWorkerLifecycle()?.update(true, streamDemand.value, context)
  } catch (e) {
    console.warn('[broadcast] compat worker init failed:', e)
    compatWorkerLifecycle?.close()
    compatWorkerLifecycle = null
  }
}

function resetCompatKeyframe() {
  compatController.resetKeyframe()
  compatWorkerLifecycle?.resetKeyframe(_compatContext())
}

function _initWorker(): boolean {
  if (typeof OffscreenCanvas === 'undefined' || typeof Worker === 'undefined') {
    return false
  }
  try {
    captureWorker = new Worker(
      new URL('./screenbroadcast.worker.ts', import.meta.url),
      { type: 'module' },
    )
  } catch {
    captureWorker = null
    return false
  }
  const callbackToken = sourceGenerationToken
  const callbackSessionId = sourceStatsSessionId
  captureWorker.onmessage = (ev: MessageEvent) => {
    _handleCompatWorkerMessage(
      ev.data,
      { token: callbackToken, sessionId: callbackSessionId },
      true,
    )
  }
  captureWorker.postMessage({
    type: 'init',
    config: {
      ...COMPAT_WORKER_CONFIG,
      quality: effectiveQuality.value,
    },
  })
  return true
}

async function _processCapture(
  source: CanvasImageSource,
  vw: number,
  vh: number,
  canvas: HTMLCanvasElement,
  ctx: CanvasRenderingContext2D,
  maxRes: { width: number, height: number },
  callbackToken: number,
  callbackSessionId: string,
) {
  if (!broadcasting.value || !mediaStream || !ws || ws.readyState !== WebSocket.OPEN) return
  if (!vw || !vh) return
  if (!broadcastSessionGeneration.accepts(callbackToken, callbackSessionId)) return

  const ratio = Math.min(maxRes.width / vw, maxRes.height / vh, 1)
  const cw = Math.round(vw * ratio)
  const ch = Math.round(vh * ratio)

  if (workerSupported && captureWorker) {
    // ── Worker 路径：抓 ImageBitmap 后零拷贝 transfer 给 Worker ──
    try {
      const bitmap = await createImageBitmap(source as any, 0, 0, vw, vh, {
        resizeWidth: cw,
        resizeHeight: ch,
        resizeQuality: 'medium',
      })
      if (!broadcastSessionGeneration.accepts(callbackToken, callbackSessionId)) {
        bitmap.close()
        return
      }
      captureWorker.postMessage(
        { type: 'frame', bitmap, width: cw, height: ch, ts: Date.now() },
        [bitmap],
      )
    } catch {
      // 抓帧失败：降级到本帧丢弃
    }
    return
  }

  // ── 降级路径：主线程内联（兼容不支持 Worker+OffscreenCanvas 的环境）──
  staticFrameMode.reset()
  if (canvas.width !== cw || canvas.height !== ch) {
    canvas.width = cw
    canvas.height = ch
  }
  ctx.drawImage(source as any, 0, 0, cw, ch)
  const dataUrl = canvas.toDataURL('image/jpeg', effectiveQuality.value / 100)
  const b64 = dataUrl.split(',')[1]
  if (b64 && b64.length < 1_500_000
      && broadcastSessionGeneration.accepts(callbackToken, callbackSessionId)) {
    markEncodeRate()
    ws.send(JSON.stringify({
      type: 'broadcast_frame',
      data: {
        stream_id: 'compat',
        session_id: callbackSessionId,
        image_base64: b64,
        width: cw,
        height: ch,
        format: 'jpeg',
        captured_at: new Date().toISOString(),
      },
    }))
    sentFrames.value++
    lastSentAt.value = Date.now()
    lastFrameSentMs = performance.now()
    sendRate.mark()
  }
}

function _kickCompatCapture(
  source: CanvasImageSource,
  vw: number,
  vh: number,
  maxRes: { width: number, height: number },
  context: CompatWorkerContext,
) {
  if (activeEncoder.value !== 'h264' || !streamDemand.value.compat_required) return
  if (!compatWorkerLifecycle || !vw || !vh) return
  const now = performance.now()
  if (!compatController.shouldCapture(now)) return

  const ratio = Math.min(maxRes.width / vw, maxRes.height / vh, 1)
  const width = Math.round(vw * ratio)
  const height = Math.round(vh * ratio)
  let bitmapPromise: Promise<ImageBitmap>
  try {
    bitmapPromise = createImageBitmap(source as any, 0, 0, vw, vh, {
      resizeWidth: width,
      resizeHeight: height,
      resizeQuality: 'medium',
    })
  } catch {
    return
  }
  void bitmapPromise.then(bitmap => {
    if (!broadcastSessionGeneration.accepts(context.token, context.sessionId)) {
      bitmap.close()
      return
    }
    try {
      if (!compatWorkerLifecycle?.postFrame(bitmap, width, height, Date.now(), context)) {
        bitmap.close()
      }
    } catch {
      try { bitmap.close() } catch { /* ignore */ }
    }
  }).catch(() => { /* capture failed; primary remains unaffected */ })
}

async function _doCaptureOnce(
  video: HTMLVideoElement,
  canvas: HTMLCanvasElement,
  ctx: CanvasRenderingContext2D,
  maxRes: { width: number, height: number },
  callbackToken: number,
  callbackSessionId: string,
) {
  if (!broadcastSessionGeneration.accepts(callbackToken, callbackSessionId)) return
  const track = mediaStream?.getVideoTracks()[0]
  if (!track || track.readyState !== 'live') {
    handleStop()
    return
  }
  markCaptureRate()
  if (activeEncoder.value === 'h264' && h264Encoder) {
    const context = { token: callbackToken, sessionId: callbackSessionId }
    _kickCompatCapture(video, video.videoWidth, video.videoHeight, maxRes, context)
    const VF = (window as any).VideoFrame
    if (VF) {
      const frame = new VF(video, { timestamp: Math.round(performance.now() * 1000) })
      try { await h264Encoder.encode(frame) } finally {
        try { frame.close() } catch { /* ignore */ }
      }
    }
    return
  }
  await _processCapture(
    video, video.videoWidth, video.videoHeight, canvas, ctx, maxRes,
    callbackToken, callbackSessionId,
  )
}

async function _emitStaticRefreshFrame() {
  if (staticRefreshInFlight || !broadcasting.value || paused.value || encoderRebuilding) return
  if (!ws || ws.readyState !== WebSocket.OPEN) return
  const callbackToken = sourceGenerationToken
  const callbackSessionId = sourceStatsSessionId
  if (!broadcastSessionGeneration.accepts(callbackToken, callbackSessionId)) return
  const track = mediaStream?.getVideoTracks?.()[0]
  if (!track || track.readyState !== 'live') {
    handleStop()
    return
  }
  const maxRes = currentMaxRes || resolutionMap[resolution.value]
  const canvas = captureCanvasRef.value
  const ctx = canvas?.getContext('2d', { willReadFrequently: true }) || null

  let source: CanvasImageSource | null = null
  let srcW = 0
  let srcH = 0
  const cached = staticFrameSnapshot.getSource()
  if (cached) {
    source = cached.source as unknown as CanvasImageSource
    srcW = cached.width
    srcH = cached.height
  } else {
    const video = previewVideoRef.value
    if (video && video.readyState >= 2 && video.videoWidth > 0 && video.videoHeight > 0) {
      source = video
      srcW = video.videoWidth
      srcH = video.videoHeight
    }
  }
  if (!source || !srcW || !srcH) return

  staticRefreshInFlight = true
  try {
    if (
      !broadcasting.value
      || paused.value
      || encoderRebuilding
      || !broadcastSessionGeneration.accepts(callbackToken, callbackSessionId)
    ) return
    lastCaptureMs = performance.now()
    markCaptureRate()
    if (activeEncoder.value === 'h264' && h264Encoder) {
      const context = { token: callbackToken, sessionId: callbackSessionId }
      if (streamDemand.value.compat_required) {
        resetCompatKeyframe()
        _kickCompatCapture(source, srcW, srcH, maxRes, context)
      }
      const VF = (window as any).VideoFrame
      if (VF) {
        h264Encoder.requestKeyframe()
        const frame = new VF(source as any, { timestamp: Math.round(performance.now() * 1000) })
        try {
          await h264Encoder.encode(frame)
        } finally {
          try { frame.close() } catch { /* ignore */ }
        }
      }
    } else if (canvas && ctx) {
      captureWorker?.postMessage({ type: 'reset' })
      await _processCapture(
        source, srcW, srcH, canvas, ctx, maxRes, callbackToken, callbackSessionId,
      )
    }
  } catch {
    // 静态补帧失败不中断会话，等待下一轮周期刷新或真实帧
  } finally {
    staticRefreshInFlight = false
  }
}

// MediaStreamTrackProcessor 主路径:直接从轨道 readable 流读 VideoFrame,
// 这条路径**不经过定时器和渲染管线**,后台标签页里也照常产帧 —— 这是 setInterval
// 和 requestVideoFrameCallback 都解不掉的根本问题(两者在隐藏标签页里都会节流)。
// Chromium 94+ / Edge 94+ / Safari 16.4+ 支持,Firefox 暂不支持。
async function _startTrackProcessorLoop(
  track: MediaStreamTrack,
  canvas: HTMLCanvasElement,
  ctx: CanvasRenderingContext2D,
  maxRes: { width: number, height: number },
  callbackToken: number,
  callbackSessionId: string,
) {
  const TrackProcessor = (window as any).MediaStreamTrackProcessor
  const processor = new TrackProcessor({ track })
  const reader = processor.readable.getReader()
  captureReader = reader

  try {
    while (
      broadcasting.value
      && broadcastSessionGeneration.accepts(callbackToken, callbackSessionId)
    ) {
      const result: any = await reader.read()
      if (result.done) break
      const frame: any = result.value
      if (!frame) continue
      try {
        const now = performance.now()
        if (shouldCaptureAtFps(now, lastCaptureMs, effectiveFps.value)) {
          lastCaptureMs = now
          markCaptureRate()
          if (paused.value) {
            // 暂停时仍消费 VideoFrame (避免反压), 但不编码也不发送
          } else if (encoderRebuilding) {
            // 编码器降级/升级重建中,丢这一帧,避免落入尚未就绪的路径
          } else if (!broadcastSessionGeneration.accepts(callbackToken, callbackSessionId)) {
            // A reconnect replaced this capture pipeline while read() awaited.
          } else {
            staticFrameSnapshot.capture(frame, maxRes)
            if (activeEncoder.value === 'h264' && h264Encoder) {
              _kickCompatCapture(
                frame, frame.displayWidth, frame.displayHeight, maxRes,
                { token: callbackToken, sessionId: callbackSessionId },
              )
              await h264Encoder.encode(frame)
            } else {
              await _processCapture(
                frame, frame.displayWidth, frame.displayHeight, canvas, ctx, maxRes,
                callbackToken, callbackSessionId,
              )
            }
          }
        }
      } finally {
        try { frame.close() } catch { /* ignore */ }
      }
    }
  } catch {
    // reader 被 cancel / 流出错 -> 退出循环
  } finally {
    if (captureReader === reader) captureReader = null
  }
}

// 把采集源尺寸等比缩入 maxRes 盒子,得到编码器目标宽高(偶数,H.264 要求)。
// 源尺寸未知时回退盒子本身(维持旧行为)。这样非 16:9 屏也能保持原比例,不再压扁。
function _fitEncoderDims(
  src: { width: number, height: number } | null,
  box: { width: number, height: number },
): { width: number, height: number } {
  if (!src || !src.width || !src.height) return { width: box.width, height: box.height }
  const ratio = Math.min(box.width / src.width, box.height / src.height, 1)
  let w = Math.round(src.width * ratio)
  let h = Math.round(src.height * ratio)
  w -= w % 2   // H.264 需要偶数尺寸
  h -= h % 2
  return { width: Math.max(2, w), height: Math.max(2, h) }
}

async function _initH264Encoder(
  maxRes: { width: number, height: number },
  accelOverride?: 'prefer-hardware' | 'prefer-software' | 'no-preference',
): Promise<boolean> {
  // 编码尺寸按采集源宽高比等比缩入 maxRes 盒子(而非强行拉成 16:9)——
  // WebCodecsEncoder.encode() 会把每帧 resize 到这里配置的宽高,尺寸不匹配源比例
  // 就会压扁(16:10 / 带鱼屏等非 16:9 屏的"扁"画面根因)。
  const dims = _fitEncoderDims(captureSrcDims, maxRes)
  // 估算码率: 1080p@30 = 5Mbps 基准, 按面积+fps 线性缩放
  const pixels = dims.width * dims.height
  const bitrateKbps = Math.round(pixels / (1920 * 1080) * 5000 * (effectiveFps.value / 30) * (effectiveQuality.value / 60))
  const callbackToken = sourceGenerationToken
  const callbackSessionId = sourceStatsSessionId
  try {
    h264Encoder = new WebCodecsEncoder(
      {
        codec: 'h264',
        width: dims.width,
        height: dims.height,
        framerate: effectiveFps.value,
        bitrateKbps: Math.max(500, Math.min(20000, bitrateKbps)),
        keyframeIntervalSec: 2,
        // accelOverride 用于降级(prefer-software,后台不会被回收)/升回(prefer-hardware);
        // 未指定时沿用用户设定(硬件模式偏好硬件,其余不偏好)。
        hardwarePref: accelOverride
          ?? (encoderMode.value === 'hardware' ? 'prefer-hardware' : 'no-preference'),
      },
      chunk => onEncodedChunk(chunk, callbackToken, callbackSessionId),
      err => {
        if (broadcastSessionGeneration.accepts(callbackToken, callbackSessionId)) {
          void onEncoderError(err)
        }
      },
    )
    await h264Encoder.init()
    return true
  } catch (e) {
    console.warn('[broadcast] H.264 encoder init failed:', e)
    if (h264Encoder) {
      try { h264Encoder.close() } catch { /* ignore */ }
      h264Encoder = null
    }
    return false
  }
}

function onEncodedChunk(chunk: EncodedFrame, callbackToken: number, callbackSessionId: string) {
  if (!broadcastSessionGeneration.accepts(callbackToken, callbackSessionId)) return
  if (!ws || ws.readyState !== WebSocket.OPEN) return
  h264Seq++
  const header = {
    type: 'broadcast_frame',
    codec: chunk.codec,
    stream_id: 'primary',
    session_id: callbackSessionId,
    key: chunk.key,
    w: chunk.width,
    h: chunk.height,
    ts: Date.now(),
  }
  try {
    markEncodeRate()
    const ab = packBcfrFrame(header, chunk.payload)
    ws.send(ab)
    sentFrames.value++
    lastSentAt.value = Date.now()
    lastFrameSentMs = performance.now()
    sendRate.mark()
  } catch (e) {
    console.warn('[broadcast] send H.264 chunk failed:', e)
  }
}

// 编码器状态上报(纯诊断,fire-and-forget,永不抛)
function _reportEncoderEvent(event: string, detail?: Record<string, any>) {
  try { reportEncoderEvent(event, detail).catch(() => { /* ignore */ }) } catch { /* ignore */ }
}

async function onEncoderError(err: Error) {
  console.warn('[broadcast] encoder error:', err)
  _reportEncoderEvent('encoder_error', { message: err?.message, accel: encoderAccel.value || 'hardware' })
  if (!broadcasting.value || encoderRebuilding) return
  if (activeEncoder.value !== 'h264') return   // 已在 MJPEG,无需再处理
  encoderRebuilding = true
  try {
    // 关掉已崩的编码器
    if (h264Encoder) { try { h264Encoder.close() } catch { /* ignore */ } ; h264Encoder = null }
    // 硬件编码器多半是被后台标签页回收(QuotaExceededError: Codec reclaimed due to
    // inactivity)。软件 openh264 不是稀缺硬件资源、后台不会被回收,且帧远小于 MJPEG →
    // 先尝试软件 H.264;只有软件也起不来才最终退回 MJPEG。
    if (encoderAccel.value !== 'software' && currentMaxRes) {
      const ok = await _initH264Encoder(currentMaxRes, 'prefer-software')
      if (ok && broadcasting.value) {
        encoderAccel.value = 'software'
        activeEncoder.value = 'h264'
        // _initH264Encoder 已把新编码器写入模块级 h264Encoder(TS 追踪不到该副作用)
        const enc = h264Encoder as WebCodecsEncoder | null
        enc?.requestKeyframe()
        _reportEncoderEvent('degraded_to_software_h264', { reason: err?.message })
        ElMessage.warning('硬件编码器被后台回收，已切换为软件 H.264（清晰不卡，略占 CPU）')
        return
      }
      // 软件也起不来 → _initH264Encoder 失败时已自行把 h264Encoder 置空,无需再清理
    }
    // 最终兜底:MJPEG(整张 JPEG,较重但兼容性最好)
    encoderAccel.value = ''
    compatWorkerLifecycle?.close()
    compatWorkerLifecycle = null
    workerSupported = _initWorker()
    activeEncoder.value = 'mjpeg'
    _reportEncoderEvent('degraded_to_mjpeg', { reason: err?.message })
    ElMessage.warning(`硬件编码异常, 已自动降级为兼容模式: ${err.message}`)
  } finally {
    encoderRebuilding = false
  }
}

// 切回前台 / bfcache 恢复时,若已降级(软件 H.264 或 MJPEG)则尝试升回硬件 H.264。
// 硬件编码器只在前台可用,故仅在页面可见时尝试;失败(仍在后台/不支持)则保持现状。
async function _tryUpgradeToHardwareH264() {
  if (!broadcasting.value || encoderRebuilding) return
  if (document.visibilityState !== 'visible') return
  const degraded = activeEncoder.value === 'mjpeg' || encoderAccel.value === 'software'
  if (!degraded || !currentMaxRes) return
  // 仅在用户本就想要 H.264 时升回(兼容模式不动)
  const wantsH264 = encoderMode.value === 'hardware' || encoderMode.value === 'auto'
  if (!wantsH264) return
  encoderRebuilding = true
  try {
    const old = h264Encoder
    h264Encoder = null
    const ok = await _initH264Encoder(currentMaxRes, 'prefer-hardware')
    if (ok && broadcasting.value) {
      if (old) { try { old.close() } catch { /* ignore */ } }
      // MJPEG 兜底路径的 worker 不再需要
      if (captureWorker) { try { captureWorker.terminate() } catch { /* ignore */ } ; captureWorker = null }
      encoderAccel.value = ''
      activeEncoder.value = 'h264'
      _syncCompatWorkerLifecycle()
      const enc = h264Encoder as WebCodecsEncoder | null
      enc?.requestKeyframe()
      _reportEncoderEvent('restored_hardware_h264', {})
      ElMessage.success('已恢复硬件 H.264 编码')
    } else {
      h264Encoder = old   // 升级失败,沿用原状态,别让画面断
    }
  } finally {
    encoderRebuilding = false
  }
}

function _onVisibilityChange() {
  if (document.visibilityState === 'visible') void _tryUpgradeToHardwareH264()
}

function _onPageShow(e: PageTransitionEvent) {
  // bfcache 恢复:admin WS 可能已被浏览器关闭(Page entered Back-Forward Cache)→
  // 触发自愈重连;并尝试升回硬件编码。
  if (e.persisted && broadcasting.value && (!ws || ws.readyState !== WebSocket.OPEN)) {
    void scheduleReconnect()
  }
  void _tryUpgradeToHardwareH264()
}

async function startCapture() {
  if (!mediaStream || !captureCanvasRef.value) return

  const canvas = captureCanvasRef.value
  const ctx = canvas.getContext('2d', { willReadFrequently: true })!
  const video = previewVideoRef.value!
  const maxRes = resolutionMap[resolution.value]
  const callbackToken = sourceGenerationToken
  const callbackSessionId = sourceStatsSessionId
  currentMaxRes = maxRes          // 供后台回收后降级重建 / 切回前台升回硬件复用
  encoderAccel.value = ''         // 新一场从"正常(硬件优先)"开始

  // 采集源真实分辨率:优先取轨道 settings,回退预览视频元素;供 H.264 编码器按源
  // 宽高比配置尺寸(避免非 16:9 屏被压扁)。须在 _initH264Encoder 之前就绪。
  captureSrcDims = null
  try {
    const s: any = mediaStream.getVideoTracks()[0]?.getSettings?.()
    if (s && s.width && s.height) captureSrcDims = { width: s.width, height: s.height }
  } catch { /* ignore */ }
  if (!captureSrcDims && video.videoWidth && video.videoHeight) {
    captureSrcDims = { width: video.videoWidth, height: video.videoHeight }
  }

  // 选择编码路径
  let useH264 = false
  if (encoderMode.value === 'hardware' || encoderMode.value === 'auto') {
    useH264 = await _initH264Encoder(maxRes)
    if (!useH264 && encoderMode.value === 'hardware') {
      ElMessage.error('当前设备不支持硬件 H.264 编码, 请改用兼容模式')
      handleStop()
      return
    }
  }
  activeEncoder.value = useH264 ? 'h264' : 'mjpeg'
  h264Seq = 0

  if (!useH264) {
    compatWorkerLifecycle?.close()
    compatWorkerLifecycle = null
    workerSupported = _initWorker()
  } else {
    _syncCompatWorkerLifecycle()
  }
  lastCaptureMs = Number.NEGATIVE_INFINITY
  lastFrameSentMs = Number.NEGATIVE_INFINITY
  staticRefreshInFlight = false
  staticFrameSnapshot.clear()

  const track = mediaStream.getVideoTracks()[0]
  const hasTrackProcessor = typeof (window as any).MediaStreamTrackProcessor !== 'undefined'

  if (hasTrackProcessor && track) {
    // 主路径:MediaStreamTrackProcessor 直读轨道帧,后台标签页不节流。
    void _startTrackProcessorLoop(
      track, canvas, ctx, maxRes, callbackToken, callbackSessionId,
    )
    return
  }

  // 降级 1:rvfc 跟视频帧节奏(仍受后台标签页节流,但比 setInterval 强一点)
  const vidAny = video as any
  const supportsRvfc = typeof vidAny.requestVideoFrameCallback === 'function'

  if (supportsRvfc) {
    const tick = () => {
      if (
        !broadcasting.value
        || !broadcastSessionGeneration.accepts(callbackToken, callbackSessionId)
      ) return
      const now = performance.now()
      if (shouldCaptureAtFps(now, lastCaptureMs, effectiveFps.value)) {
        lastCaptureMs = now
        void _doCaptureOnce(
          video, canvas, ctx, maxRes, callbackToken, callbackSessionId,
        )
      }
      if (
        broadcasting.value
        && broadcastSessionGeneration.accepts(callbackToken, callbackSessionId)
      ) {
        captureRvfcId = vidAny.requestVideoFrameCallback(tick)
      }
    }
    captureRvfcId = vidAny.requestVideoFrameCallback(tick)
  } else {
    // 降级 2:setInterval (会被后台标签页 throttle, 已知限制)
    captureTimer = window.setInterval(() => {
      void _doCaptureOnce(
        video, canvas, ctx, maxRes, callbackToken, callbackSessionId,
      )
    }, 1000 / Math.max(1, effectiveFps.value))
  }
}

function stopCapturePipelineForRebind() {
  broadcastSessionGeneration.invalidate()
  sourceGenerationToken = 0

  if (h264Encoder) {
    try { h264Encoder.close() } catch { /* ignore */ }
    h264Encoder = null
  }
  if (captureTimer != null) {
    clearInterval(captureTimer)
    captureTimer = null
  }
  if (captureRvfcId != null) {
    const vidAny = previewVideoRef.value as any
    if (vidAny && typeof vidAny.cancelVideoFrameCallback === 'function') {
      try { vidAny.cancelVideoFrameCallback(captureRvfcId) } catch { /* ignore */ }
    }
    captureRvfcId = null
  }
  if (captureReader) {
    try { captureReader.cancel() } catch { /* ignore */ }
    captureReader = null
  }
  if (captureWorker) {
    try { captureWorker.terminate() } catch { /* ignore */ }
    captureWorker = null
  }
  compatWorkerLifecycle?.close()
  compatWorkerLifecycle = null
  workerSupported = false
  staticFrameSnapshot.clear()
  staticRefreshInFlight = false
  lastCaptureMs = Number.NEGATIVE_INFINITY
  lastFrameSentMs = Number.NEGATIVE_INFINITY
}

function cleanup() {
  if (sourceStatsTimer != null) {
    window.clearInterval(sourceStatsTimer)
    sourceStatsTimer = null
  }
  staticFrameMode.reset()
  broadcastSessionGeneration.invalidate()
  sourceGenerationToken = 0
  sourceStatsSessionId = ''
  broadcasting.value = false
  sourceTelemetry.value = {
    capture_fps: null,
    encode_fps: null,
    capture_fps_1s: null,
    encode_fps_1s: null,
    ingress_fps: null,
    ingress_fps_1s: null,
    static_mode: false,
  }
  deviceHealth.value = {}
  selectedHealthIds.value = []
  previewSrc.value = false
  paused.value = false
  activeEncoder.value = ''
  encoderAccel.value = ''
  currentMaxRes = null
  captureSrcDims = null
  encoderRebuilding = false
  streamDemand.value = {
    compat_required: false,
    compat_fps: fps.value,
    compat_quality: quality.value,
    force_keyframe: false,
  }
  compatController.updateDemand(streamDemand.value)

  if (targetsSyncTimer != null) {
    clearTimeout(targetsSyncTimer)
    targetsSyncTimer = null
  }

  if (h264Encoder) {
    try { h264Encoder.close() } catch { /* ignore */ }
    h264Encoder = null
  }

  if (captureTimer) {
    clearInterval(captureTimer)
    captureTimer = null
  }

  if (captureRvfcId != null) {
    const vidAny = previewVideoRef.value as any
    if (vidAny && typeof vidAny.cancelVideoFrameCallback === 'function') {
      try { vidAny.cancelVideoFrameCallback(captureRvfcId) } catch { /* ignore */ }
    }
    captureRvfcId = null
  }

  if (captureReader) {
    try { captureReader.cancel() } catch { /* ignore */ }
    captureReader = null
  }

  if (captureWorker) {
    try { captureWorker.terminate() } catch { /* ignore */ }
    captureWorker = null
  }
  compatWorkerLifecycle?.close()
  compatWorkerLifecycle = null
  staticFrameSnapshot.clear()
  staticRefreshInFlight = false
  lastCaptureMs = Number.NEGATIVE_INFINITY
  lastFrameSentMs = Number.NEGATIVE_INFINITY

  if (mediaStream) {
    mediaStream.getTracks().forEach(t => t.stop())
    mediaStream = null
  }

  if (previewVideoRef.value) {
    previewVideoRef.value.srcObject = null
  }

  // 主动关闭：阻止 onclose 触发自愈重连，并停掉心跳。
  wsIntentionalClose = true
  stopHeartbeat()
  if (ws) {
    try { ws.close() } catch { /* ignore */ }
    ws = null
  }
}

onBeforeUnmount(() => {
  if (broadcasting.value) {
    // 离开页面时停止广播 (Vue 卸载已无法弹确认, 直接停)
    stopBroadcast().catch(() => {})
  }
  if (presenting.value) {
    (presentTransport.value === 'v3' ? stopStudentPresentV3() : stopStudentPresent())
      .catch(() => {})
  }
  stopPreview()
  stopStudentPerformance()
  cleanup()
  window.removeEventListener('beforeunload', _onWindowBeforeUnload)
  document.removeEventListener('visibilitychange', _onVisibilityChange)
  window.removeEventListener('pageshow', _onPageShow)
})

function _onWindowBeforeUnload(e: BeforeUnloadEvent) {
  if (broadcasting.value) {
    // 大多数现代浏览器只看是否 preventDefault, returnValue 字符串内容会被忽略
    e.preventDefault()
    e.returnValue = '屏幕广播正在进行, 关闭页面将停止广播'
  }
}
window.addEventListener('beforeunload', _onWindowBeforeUnload)
// 教师切走讲课(标签页后台/bfcache)会让硬件 H.264 编码器被浏览器回收 → 降级;
// 切回前台时自动尝试升回硬件编码,并在 bfcache 恢复后重连 admin WS。
document.addEventListener('visibilitychange', _onVisibilityChange)
window.addEventListener('pageshow', _onPageShow)

onBeforeRouteLeave(async (_to, _from, next) => {
  if (!broadcasting.value) {
    next()
    return
  }
  try {
    await ElMessageBox.confirm(
      '屏幕广播正在进行, 离开本页将停止广播。确定继续吗?',
      '确认离开',
      { confirmButtonText: '停止并离开', cancelButtonText: '取消', type: 'warning' },
    )
    try { await stopBroadcast() } catch { /* ignore */ }
    cleanup()
    next()
  } catch {
    next(false)
  }
})
</script>

<style scoped lang="scss">
.screen-broadcast-page {
  padding: 0;
}

// ── 页头 + 模式切换 ──
.sb-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 16px;
}

.sb-title {
  display: flex;
  align-items: baseline;
  gap: 12px;
  min-width: 0;

  .t {
    font-weight: 700;
    font-size: 18px;
    color: var(--text-primary);
  }
  .s {
    font-size: 13px;
    color: var(--text-muted);
  }
}

.mode-switch {
  display: inline-flex;
  align-items: center;
  background: var(--surface-2);
  border: 1px solid var(--line);
  border-radius: 11px;
  padding: 4px;
  gap: 3px;
  flex-wrap: wrap;
}

.ms-btn {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  border: 0;
  background: transparent;
  cursor: pointer;
  font: inherit;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink-500);
  padding: 9px 18px;
  border-radius: 8px;
  transition: all 0.18s var(--ease);
  white-space: nowrap;

  .el-icon {
    font-size: 16px;
  }

  &.active {
    background: var(--surface);
    color: var(--brand);
    box-shadow: var(--e1);
  }
  &:not(.active):not(:disabled):hover {
    color: var(--ink-700);
  }
  &:disabled {
    cursor: not-allowed;
    opacity: 0.42;
  }
}

.ms-run {
  font-size: 10px;
  font-weight: 700;
  background: var(--good);
  color: #fff;
  border-radius: 5px;
  padding: 1px 5px;
  line-height: 1.5;
  letter-spacing: 0.3px;
}

.ms-locked {
  font-size: 12px;
  color: var(--text-muted);
  margin-left: 4px;
  padding: 0 6px;
}

// ── 模式说明条 ──
.mode-intro {
  display: flex;
  align-items: center;
  gap: 13px;
  padding: 14px 18px;
  margin-bottom: 16px;
  background: var(--brand-soft);
  border: 1px solid color-mix(in srgb, var(--brand) 18%, transparent);
  border-radius: 12px;
}

.mi-badge {
  width: 38px;
  height: 38px;
  border-radius: 10px;
  flex: none;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--surface);
  box-shadow: var(--e1);

  .el-icon {
    font-size: 20px;
    color: var(--brand);
  }
}

.mi-txt {
  font-size: 13.5px;
  line-height: 1.5;
  color: var(--text-regular, var(--ink-700));

  b {
    color: var(--text-primary);
    font-weight: 700;
  }
}

@media (max-width: 900px) {
  .mode-switch {
    width: 100%;
  }
  .ms-btn {
    flex: 1;
    justify-content: center;
  }
  .ms-locked {
    width: 100%;
    text-align: center;
  }
}

.card-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
}

.control-card {
  margin-bottom: 16px;
}

.control-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
}

.control-left,
.control-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.control-label {
  font-size: 13px;
  color: var(--text-muted);
}

.empty-hint {
  padding: 40px 0;
  text-align: center;
}

.hint-steps {
  margin-top: 16px;
  text-align: left;
  display: inline-block;
  color: var(--text-muted);
  font-size: 14px;
  line-height: 2;
}

// ── 预览 ──

.preview-card {
  margin-bottom: 16px;
}

.mobile-capture-alert {
  margin-bottom: 12px;
}

.mobile-capture-body {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  margin-top: 4px;
  line-height: 1.5;
}

.mode-switch.prefer-student {
  .ms-btn-student {
    order: -1;
  }
}

.sp-source-select {
  width: 200px;
}

.preview-header {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.preview-controls {
  margin-left: auto;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.control-hint {
  font-size: 12px;
  color: var(--text-muted);
}

.preview-body {
  width: 100%;
  background: #1a1a2e;
  border-radius: 8px;
  overflow: hidden;
  position: relative;
  aspect-ratio: 16 / 9;
}

.preview-video {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}

.preview-empty {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--text-muted);
  font-size: 13px;
  text-align: center;
  padding: 20px;
}

// ── 响应式 ──

@media (max-width: 900px) {
  .control-bar {
    flex-direction: column;
    align-items: stretch;
  }

  .control-left,
  .control-right {
    width: 100%;
    flex-wrap: wrap;
  }

  .sp-source-select {
    width: 100%;
  }

  .preview-controls {
    margin-left: 0;
    width: 100%;
  }
}

// ── 健康面板 ──
.health-card {
  margin-bottom: 16px;
}

// ── 学生投屏(控制栏复用 .control-bar / .control-left / .control-right / .control-label) ──

// 接收设备弹出选择器(镜像 common/DeviceSelector 的观感)
.device-selector {
  max-height: 400px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.selector-header {
  display: flex;
  gap: 8px;
}

.device-list {
  flex: 1;
  overflow-y: auto;
  max-height: 300px;
}

.device-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border-radius: 6px;
  cursor: pointer;

  &:hover {
    background: rgba(255, 255, 255, 0.05);
  }

  &.selected {
    background: rgba(76, 201, 240, 0.1);
  }
}

.device-name {
  flex: 1;
  color: var(--text-primary);
  font-size: 14px;
}

.device-status {
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 10px;

  &.online {
    background: #163b2c;
    color: var(--success);
  }
}
</style>

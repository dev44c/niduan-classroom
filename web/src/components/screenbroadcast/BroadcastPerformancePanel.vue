<template>
  <section class="performance-panel" aria-label="广播性能">
    <header class="panel-header">
      <div>
        <h3>学生端接收状态</h3>
        <p>配置目标与实际显示分列展示</p>
      </div>
      <div class="selected-actions" aria-label="选中设备显示模式">
        <span>{{ selectedIds.length }} 台已选</span>
        <button
          data-test="selected-fullscreen"
          type="button"
          :disabled="selectedIds.length === 0 || modeChanging"
          @click="emitMode('fullscreen')"
        >选中切全屏</button>
        <button
          data-test="selected-windowed"
          type="button"
          :disabled="selectedIds.length === 0 || modeChanging"
          @click="emitMode('windowed')"
        >选中切窗口</button>
      </div>
    </header>

    <div class="source-strip" :class="{ warning: sourceWarning }">
      <span class="strip-label">来源</span>
      <span>目标 {{ formatRate(targetFps) }}</span>
      <span>采集 {{ formatRate(source.capture_fps) }}</span>
      <span>编码 {{ formatRate(source.encode_fps) }}</span>
      <span>入口 {{ formatRate(source.ingress_fps) }}</span>
      <span v-if="source.static_mode" class="state-label static">静态画面</span>
      <span v-else-if="sourceWarning" class="state-label warning">来源未达目标</span>
    </div>

    <div class="table-scroll" tabindex="0" aria-label="设备性能表，可横向滚动">
      <table>
        <thead>
          <tr>
            <th class="select-col"><span class="sr-only">选择</span></th>
            <th>设备</th>
            <th>通道</th>
            <th class="numeric">配置目标</th>
            <th class="numeric">实际接收</th>
            <th class="numeric">实际显示</th>
            <th>渲染器</th>
            <th class="numeric">队列</th>
            <th class="numeric">帧龄</th>
            <th>状态 / 原因</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="device in devices"
            :key="device.id"
            :data-device-id="device.id"
          >
            <td class="select-col">
              <input
                type="checkbox"
                :aria-label="`选择 ${device.name || device.id}`"
                :checked="selectedIds.includes(device.id)"
                @change="toggleDevice(device.id)"
              />
            </td>
            <td class="device-cell">
              <img v-if="device.thumbnail" :src="device.thumbnail" alt="" />
              <span>{{ device.name || device.id }}</span>
            </td>
            <td>
              <span class="route-chip" :class="routeClass(device.route)">
                <i aria-hidden="true" />{{ routeLabel(device.route) }}
              </span>
            </td>
            <td class="numeric">目标 {{ formatRate(device.target_fps ?? targetFps) }}</td>
            <td class="numeric">接收 {{ formatRate(device.received_fps) }}</td>
            <td class="numeric">显示 {{ formatRate(device.displayed_fps) }}</td>
            <td>{{ rendererLabel(device.renderer, device.route, device.primary_ready) }}</td>
            <td class="numeric">{{ formatCount(device.queue_depth) }}</td>
            <td class="numeric">{{ formatAge(device.frame_age_ms) }}</td>
            <td class="state-cell">
              <span v-if="device.static_mode" class="state-label static">静态画面</span>
              <span v-if="device.reason" class="reason">{{ reasonLabel(device.reason) }}</span>
              <span v-else-if="device.primary_capable === false" class="reason">主通道不可用</span>
              <span v-else-if="device.primary_ready === false" class="reason">主通道未就绪</span>
              <span v-else class="reason quiet">正常</span>
            </td>
          </tr>
          <tr v-if="devices.length === 0">
            <td colspan="10" class="empty">等待学生端上报性能数据</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'

export interface BroadcastSourceTelemetry {
  capture_fps?: number | null
  encode_fps?: number | null
  capture_fps_1s?: number | null
  encode_fps_1s?: number | null
  ingress_fps?: number | null
  ingress_fps_1s?: number | null
  static_mode?: boolean
}

export interface BroadcastDeviceTelemetry {
  id: string
  name?: string
  thumbnail?: string
  target_fps?: number | null
  received_fps?: number | null
  received_fps_1s?: number | null
  displayed_fps?: number | null
  displayed_fps_1s?: number | null
  renderer?: string
  route?: string
  queue_depth?: number | null
  frame_age_ms?: number | null
  static_mode?: boolean
  reason?: string
  primary_ready?: boolean | null
  primary_capable?: boolean | null
}

const props = withDefaults(defineProps<{
  targetFps: number
  source: BroadcastSourceTelemetry
  devices: BroadcastDeviceTelemetry[]
  selectedIds?: string[]
  modeChanging?: boolean
}>(), {
  selectedIds: () => [],
  modeChanging: false,
})

const modeChanging = computed(() => props.modeChanging)

const emit = defineEmits<{
  'update:selectedIds': [ids: string[]]
  'set-mode': [mode: 'fullscreen' | 'windowed', ids: string[]]
}>()

const sourceWarning = computed(() => {
  if (props.source.static_mode) return false
  const threshold = props.targetFps * 0.8
  return [props.source.capture_fps, props.source.encode_fps, props.source.ingress_fps]
    .some(value => value != null && Number(value) < threshold)
})

function toggleDevice(id: string) {
  const next = props.selectedIds.includes(id)
    ? props.selectedIds.filter(value => value !== id)
    : [...props.selectedIds, id]
  emit('update:selectedIds', next)
}

function emitMode(mode: 'fullscreen' | 'windowed') {
  if (!props.selectedIds.length) return
  emit('set-mode', mode, [...props.selectedIds])
}

function formatRate(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(Number(value))) return '未上报'
  const number = Number(value)
  return Number.isInteger(number) ? String(number) : number.toFixed(1)
}

function formatCount(value: number | null | undefined): string {
  return value == null ? '未知' : String(value)
}

function formatAge(value: number | null | undefined): string {
  return value == null ? '未知' : `${Math.round(value)} ms`
}

function routeLabel(route?: string): string {
  return ({
    primary: '主通道',
    compat: '兼容通道',
    primary_probe: '探测中',
  } as Record<string, string>)[route || ''] || '通道未知'
}

function routeClass(route?: string): string {
  return `route-${route || 'unknown'}`
}

function rendererLabel(
  renderer?: string,
  route?: string,
  primaryReady?: boolean | null,
): string {
  if (renderer === 'mpv_hw') return route === 'primary' ? '硬件主通道' : '硬件 MPV'
  if (renderer === 'mpv' && route === 'primary' && primaryReady) return '硬件主通道'
  return ({
    mpv: 'MPV',
    mpv_sw: '软件 MPV',
    software_tk: '软件兼容渲染',
  } as Record<string, string>)[renderer || ''] || '未上报'
}

function reasonLabel(reason?: string): string {
  return ({
    initial_primary: '初始主通道',
    initial_primary_probe: '初始主通道探测',
    initial_compat: '初始兼容通道',
    start_response_hardware_active: '客户端硬件渲染已激活',
    send_backlog: '发送积压',
    send_timeout: '发送超时',
    display_fps_low: '显示帧率不足',
    receive_fps_low: '接收帧率不足',
    frame_stale: '画面延迟过高',
    renderer_write_failed: '渲染器写入失败',
    renderer_state_failed: '渲染器状态异常',
    renderer_start_failed: '硬件渲染器启动失败',
    renderer_prepare_failed: '硬件渲染器准备失败',
    renderer_surface_unavailable: '渲染表面不可用',
    renderer_pause_failed: '渲染器暂停失败',
    renderer_screenshot_failed: '渲染器截图失败',
    runtime_unavailable: '硬件运行时不可用',
    process_start_failed: '硬件渲染进程启动失败',
    pipe_unavailable: '硬件渲染管道不可用',
    ipc_connect_failed: '硬件渲染连接失败',
    pipe_write_failed: '硬件渲染管道写入失败',
    ipc_read_failed: '硬件渲染状态读取失败',
    ipc_command_failed: '硬件渲染指令失败',
    recovery_probe: '恢复探测',
    primary_key_received: '主通道已恢复',
    primary_not_ready: '主通道未就绪',
    recovery_observing: '正在观察恢复状态',
    route_cooldown: '通道切换冷却中',
    renderer_terminal_failure: '渲染器不可恢复故障',
    telemetry_unknown: '性能数据未上报',
    healthy: '运行正常',
    active: '硬件渲染已激活',
    fallback: '已切换软件兼容渲染',
  } as Record<string, string>)[reason || ''] || reason || ''
}
</script>

<style scoped>
.performance-panel {
  color: var(--text-primary);
  font-size: 12px;
}

.panel-header,
.selected-actions,
.source-strip {
  display: flex;
  align-items: center;
}

.panel-header {
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

h3 {
  margin: 0;
  font-size: 14px;
  letter-spacing: .01em;
}

p {
  margin: 2px 0 0;
  color: var(--text-muted);
}

.selected-actions {
  gap: 6px;
  color: var(--text-muted);
}

button {
  min-height: 30px;
  padding: 0 10px;
  border: 1px solid var(--border-light, #3a465b);
  border-radius: 6px;
  color: var(--text-primary);
  background: var(--surface, #172033);
  cursor: pointer;
}

button:hover:not(:disabled) { border-color: var(--brand); }
button:disabled { cursor: not-allowed; opacity: .45; }
button:focus-visible,
.table-scroll:focus-visible,
input:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }

.source-strip {
  gap: 16px;
  min-height: 34px;
  padding: 0 10px;
  border-block: 1px solid var(--border-light, #303a4b);
  color: var(--text-regular, #cbd5e1);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow-x: auto;
}

.source-strip.warning { border-left: 3px solid var(--warn, #d89a35); }
.strip-label { color: var(--text-muted); font-weight: 600; }

.table-scroll {
  max-width: 100%;
  overflow-x: auto;
}

table {
  width: 100%;
  min-width: 980px;
  border-collapse: collapse;
}

th,
td {
  padding: 8px 9px;
  border-bottom: 1px solid var(--border-light, #303a4b);
  text-align: left;
  white-space: nowrap;
}

th {
  color: var(--text-muted);
  font-size: 11px;
  font-weight: 600;
}

.numeric { text-align: right; font-variant-numeric: tabular-nums; }
.select-col { width: 32px; text-align: center; }
.device-cell { min-width: 150px; font-weight: 600; }
.device-cell img { width: 48px; height: 27px; margin-right: 8px; border-radius: 3px; object-fit: cover; vertical-align: middle; }

.route-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 74px;
  padding: 3px 7px;
  border-radius: 4px;
  background: color-mix(in srgb, currentColor 10%, transparent);
  font-weight: 600;
}

.route-chip i { width: 3px; height: 14px; border-radius: 2px; background: currentColor; }
.route-primary { color: var(--good, #3bb273); }
.route-compat { color: var(--warn, #d89a35); }
.route-primary_probe { color: var(--brand, #6b78ff); }
.route-unknown { color: var(--text-muted); }

.state-cell { display: flex; align-items: center; gap: 6px; }
.state-label { padding: 2px 6px; border-radius: 4px; font-weight: 600; }
.state-label.static { color: #79a9e8; background: rgba(76, 127, 191, .14); }
.state-label.warning { color: var(--warn, #d89a35); background: rgba(216, 154, 53, .12); }
.reason { color: var(--text-regular, #cbd5e1); }
.reason.quiet { color: var(--good, #3bb273); }
.empty { padding: 22px; color: var(--text-muted); text-align: center; }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0, 0, 0, 0); }

@media (max-width: 720px) {
  .panel-header { align-items: flex-start; flex-direction: column; }
  .selected-actions { width: 100%; flex-wrap: wrap; }
}

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { transition-duration: .01ms !important; }
}
</style>

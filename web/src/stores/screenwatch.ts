import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { createWsTicket } from '@/api/auth'
import { useAuthStore } from './auth'
import { createLatestRequest } from '@/utils/latestRequest'
import {
  startStream as apiStartStream,
  stopStream as apiStopStream,
  getCachedFrames as apiGetCachedFrames,
  requestHires as apiRequestHires,
  listMonitors as apiListMonitors,
  type MonitorInfo,
  type StartStreamRequest,
} from '@/api/screenwatch'

export interface ScreenwatchFrame {
  device_id: string
  image_data_url: string
  width: number
  height: number
  captured_at: string
  monitor_index: number
  frame_hash: string
}

export const useScreenwatchStore = defineStore('screenwatch', () => {
  // ── 状态 ──
  const frames = ref<Record<string, ScreenwatchFrame>>({})
  const streaming = ref(false)
  const streamingDeviceIds = ref<string[]>([])
  const wsConnected = ref(false)
  const loading = ref(false)
  const error = ref('')

  // 流参数
  const streamFps = ref(1)
  const streamWidth = ref(320)
  const streamHeight = ref(180)
  const streamQuality = ref(45)
  const streamMonitorIndex = ref(0)

  // 聚焦模式（点击放大）
  const focusDeviceId = ref<string | null>(null)
  const hiresFrame = ref<ScreenwatchFrame | null>(null)
  const hiresLoading = ref(false)
  const hiresGuard = createLatestRequest()
  const cachedFramesGuard = createLatestRequest()

  // WebSocket
  let ws: WebSocket | null = null
  let wsReconnectTimer: number | null = null

  // 二进制帧 → Blob object URL；按设备保存以便替换/清理时回收，避免内存泄漏。
  // 注意：来自 REST /cached-frames 的是 data: URL（不在此表），无需 revoke。
  const objectUrls: Record<string, string> = {}

  function setFrameUrl(deviceId: string, url: string) {
    const prev = objectUrls[deviceId]
    objectUrls[deviceId] = url
    if (prev && prev !== url) URL.revokeObjectURL(prev)
  }

  function revokeFrameUrl(deviceId: string) {
    const prev = objectUrls[deviceId]
    if (prev) {
      URL.revokeObjectURL(prev)
      delete objectUrls[deviceId]
    }
  }

  function revokeAllFrameUrls() {
    for (const id of Object.keys(objectUrls)) {
      URL.revokeObjectURL(objectUrls[id])
      delete objectUrls[id]
    }
  }

  // 解析 BCFR 明文二进制帧：magic(4)=BCFR + headerLen(4,BE) + headerJson + payload
  function parseBcfrFrame(buf: ArrayBuffer): { header: any; payload: Uint8Array } | null {
    if (buf.byteLength < 8) return null
    const view = new DataView(buf)
    // "BCFR" = 0x42 0x43 0x46 0x52
    if (view.getUint8(0) !== 0x42 || view.getUint8(1) !== 0x43 ||
        view.getUint8(2) !== 0x46 || view.getUint8(3) !== 0x52) return null
    const headerLen = view.getUint32(4, false)
    if (headerLen > 64 * 1024 || 8 + headerLen > buf.byteLength) return null
    let header: any
    try {
      header = JSON.parse(new TextDecoder('utf-8').decode(new Uint8Array(buf, 8, headerLen)))
    } catch {
      return null
    }
    return { header, payload: new Uint8Array(buf, 8 + headerLen) }
  }

  function bytesToArrayBuffer(bytes: Uint8Array): ArrayBuffer {
    const copy = new Uint8Array(bytes.byteLength)
    copy.set(bytes)
    return copy.buffer
  }

  function handleBinaryFrame(buf: ArrayBuffer) {
    const parsed = parseBcfrFrame(buf)
    if (!parsed) return
    const { header, payload } = parsed
    if (header.type !== 'screenwatch_frame') return
    const deviceId = String(header.device_id || '')
    if (!deviceId) return
    const url = URL.createObjectURL(new Blob([bytesToArrayBuffer(payload)], { type: 'image/jpeg' }))
    setFrameUrl(deviceId, url)
    frames.value[deviceId] = {
      device_id: deviceId,
      image_data_url: url,
      width: header.w || 0,
      height: header.h || 0,
      captured_at: header.captured_at || '',
      monitor_index: header.monitor_index || 0,
      frame_hash: header.frame_hash || '',
    }
  }

  // ── 计算属性 ──
  const frameCount = computed(() => Object.keys(frames.value).length)
  const streamingCount = computed(() => streamingDeviceIds.value.length)

  // ── WebSocket ──

  async function connectWebSocket() {
    const authStore = useAuthStore()
    if (!authStore.token) return

    if (ws && (ws.readyState === WebSocket.CONNECTING || ws.readyState === WebSocket.OPEN)) {
      return
    }

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    let ticket = ''
    try {
      ticket = await createWsTicket('admin_ws')
    } catch (e) {
      console.warn('[screenwatch] Failed to create WebSocket ticket:', e)
      if (streaming.value) {
        if (wsReconnectTimer) clearTimeout(wsReconnectTimer)
        wsReconnectTimer = window.setTimeout(() => {
          if (streaming.value) connectWebSocket()
        }, 5000)
      }
      return
    }
    const wsUrl = `${protocol}//${window.location.host}/ws/admin?ticket=${encodeURIComponent(ticket)}`

    ws = new WebSocket(wsUrl)
    ws.binaryType = 'arraybuffer'

    ws.onopen = () => {
      wsConnected.value = true
      // 登记为帧订阅者：只有本连接收高频二进制帧，不影响其它 admin WS
      try { ws?.send(JSON.stringify({ type: 'subscribe_screenwatch' })) } catch { /* ignore */ }
      console.log('[screenwatch] WebSocket connected')
    }

    ws.onmessage = (event) => {
      if (event.data instanceof ArrayBuffer) {
        handleBinaryFrame(event.data)
        return
      }
      try {
        const msg = JSON.parse(event.data)
        handleWsMessage(msg)
      } catch (e) {
        console.warn('[screenwatch] Failed to parse WebSocket message:', e)
      }
    }

    ws.onclose = () => {
      wsConnected.value = false
      ws = null
      if (wsReconnectTimer) clearTimeout(wsReconnectTimer)
      wsReconnectTimer = window.setTimeout(() => {
        if (streaming.value) {
          connectWebSocket()
        }
      }, 5000)
    }

    ws.onerror = (err) => {
      console.warn('[screenwatch] WebSocket error:', err)
    }
  }

  function disconnectWebSocket() {
    if (wsReconnectTimer) {
      clearTimeout(wsReconnectTimer)
      wsReconnectTimer = null
    }
    if (ws) {
      ws.close()
      ws = null
    }
    wsConnected.value = false
  }

  function handleWsMessage(msg: any) {
    if (msg.type === 'screenwatch_frame') {
      const deviceId = msg.device_id
      if (!deviceId) return

      frames.value[deviceId] = {
        device_id: deviceId,
        image_data_url: `data:image/jpeg;base64,${msg.image_base64}`,
        width: msg.width || 0,
        height: msg.height || 0,
        captured_at: msg.captured_at || '',
        monitor_index: msg.monitor_index || 0,
        frame_hash: msg.frame_hash || '',
      }
    }
  }

  // ── 流控制 ──

  async function startStreaming(deviceIds: string[], overrideParams?: Partial<StartStreamRequest>) {
    if (!deviceIds.length) return

    loading.value = true
    error.value = ''

    try {
      const req: StartStreamRequest = {
        device_ids: deviceIds,
        fps: overrideParams?.fps ?? streamFps.value,
        max_width: overrideParams?.max_width ?? streamWidth.value,
        max_height: overrideParams?.max_height ?? streamHeight.value,
        quality: overrideParams?.quality ?? streamQuality.value,
        monitor_index: overrideParams?.monitor_index ?? streamMonitorIndex.value,
      }
      const res = await apiStartStream(req)
      if (res.ok) {
        streaming.value = true
        streamingDeviceIds.value = [...deviceIds]
        connectWebSocket()
      } else {
        error.value = '启动流失败'
      }
    } catch (e: any) {
      error.value = e?.message || '启动流失败'
    } finally {
      loading.value = false
    }
  }

  // 对指定设备（重新）开流：用于按可见性/聚焦精细控制。已在流中的设备会以新参数重发，
  // 因此也用于把聚焦设备从缩略图升到 HD、或聚焦关闭后降回缩略图。
  async function streamSpecific(ids: string[], params: Partial<StartStreamRequest>) {
    if (!ids.length) return
    connectWebSocket()
    try {
      const req: StartStreamRequest = {
        device_ids: ids,
        fps: params.fps ?? streamFps.value,
        max_width: params.max_width ?? streamWidth.value,
        max_height: params.max_height ?? streamHeight.value,
        quality: params.quality ?? streamQuality.value,
        monitor_index: params.monitor_index ?? streamMonitorIndex.value,
      }
      const res = await apiStartStream(req)
      if (res.ok) {
        const set = new Set(streamingDeviceIds.value)
        for (const id of ids) set.add(id)
        streamingDeviceIds.value = [...set]
        streaming.value = streamingDeviceIds.value.length > 0
      }
    } catch {
      // 静默失败，不影响其它流
    }
  }

  // 停止指定设备的流并回收其帧资源（不关闭 WS，便于其余设备继续）。
  async function stopSpecific(ids: string[]) {
    if (!ids.length) return
    try {
      await apiStopStream({ device_ids: ids })
    } catch {
      // 忽略停止错误
    }
    const remove = new Set(ids)
    streamingDeviceIds.value = streamingDeviceIds.value.filter(id => !remove.has(id))
    for (const id of ids) {
      revokeFrameUrl(id)
      delete frames.value[id]
    }
    streaming.value = streamingDeviceIds.value.length > 0
  }

  async function stopStreaming() {
    cachedFramesGuard.invalidate()
    if (!streamingDeviceIds.value.length) {
      streaming.value = false
      return
    }

    loading.value = true
    try {
      await apiStopStream({ device_ids: streamingDeviceIds.value })
    } catch {
      // 忽略停止错误
    } finally {
      streaming.value = false
      streamingDeviceIds.value = []
      revokeAllFrameUrls()
      frames.value = {}
      loading.value = false
      disconnectWebSocket()
    }
  }

  async function loadCachedFrames() {
    const token = cachedFramesGuard.next()
    try {
      const res = await apiGetCachedFrames()
      if (!cachedFramesGuard.isCurrent(token)) return
      if (res.ok && res.frames) {
        for (const [deviceId, item] of Object.entries(res.frames)) {
          if (item.ok && item.thumbnail) {
            // 若该设备已有 blob URL，先回收，再用 REST 的 data: URL 覆盖
            revokeFrameUrl(deviceId)
            frames.value[deviceId] = {
              device_id: deviceId,
              image_data_url: item.thumbnail.image_data_url,
              width: item.thumbnail.width,
              height: item.thumbnail.height,
              captured_at: item.thumbnail.captured_at,
              monitor_index: item.thumbnail.monitor_index || 0,
              frame_hash: item.thumbnail.frame_hash || '',
            }
          }
        }
      }
    } catch {
      // 静默失败
    }
  }

  // ── 高清截图 ──

  async function fetchHires(deviceId: string): Promise<ScreenwatchFrame | null> {
    const token = hiresGuard.next()
    hiresLoading.value = true
    hiresFrame.value = null
    try {
      const res = await apiRequestHires({
        device_id: deviceId,
        max_width: 1920,
        max_height: 1080,
        quality: 85,
        monitor_index: streamMonitorIndex.value,
      })
      if (!hiresGuard.isCurrent(token)) return null
      // 仅当外部（如全屏看屏聚焦弹窗）显式聚焦到另一台设备时才丢弃；
      // 设备抽屉等未设置 focusDeviceId（保持 null）的调用场景需正常保留结果。
      if (focusDeviceId.value !== null && focusDeviceId.value !== deviceId) return null
      if (res?.ok && res?.thumbnail?.image_data_url) {
        const frame: ScreenwatchFrame = {
          device_id: deviceId,
          image_data_url: res.thumbnail.image_data_url,
          width: res.thumbnail.width,
          height: res.thumbnail.height,
          captured_at: res.thumbnail.captured_at || '',
          monitor_index: res.thumbnail.monitor_index || 0,
          frame_hash: '',
        }
        hiresFrame.value = frame
        return frame
      }
    } catch {
      // 静默
    } finally {
      if (hiresGuard.isCurrent(token)) hiresLoading.value = false
    }
    return null
  }

  // ── 显示器枚举 ──

  async function fetchMonitors(deviceId: string): Promise<MonitorInfo[]> {
    try {
      const res = await apiListMonitors({ device_id: deviceId })
      if (res.ok && res.monitors) {
        return res.monitors
      }
    } catch {
      // 静默
    }
    return []
  }

  // ── 聚焦 ──

  function openFocus(deviceId: string) {
    hiresGuard.invalidate()
    hiresLoading.value = false
    focusDeviceId.value = deviceId
    hiresFrame.value = null
  }

  function closeFocus() {
    hiresGuard.invalidate()
    hiresLoading.value = false
    focusDeviceId.value = null
    hiresFrame.value = null
  }

  // ── 清理 ──

  function cleanup() {
    stopStreaming()
    disconnectWebSocket()
  }

  return {
    // 状态
    frames,
    streaming,
    streamingDeviceIds,
    wsConnected,
    loading,
    error,
    streamFps,
    streamWidth,
    streamHeight,
    streamQuality,
    streamMonitorIndex,
    focusDeviceId,
    hiresFrame,
    hiresLoading,
    // 计算
    frameCount,
    streamingCount,
    // 方法
    connectWebSocket,
    disconnectWebSocket,
    startStreaming,
    streamSpecific,
    stopSpecific,
    stopStreaming,
    loadCachedFrames,
    fetchHires,
    fetchMonitors,
    openFocus,
    closeFocus,
    cleanup,
  }
})

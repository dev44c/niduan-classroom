import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { createWsTicket } from '@/api/auth'
import { useAuthStore } from './auth'
import { createLatestRequest } from '@/utils/latestRequest'
import { createWebSocketOpenGate } from '@/utils/webSocketOpenGate'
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
  /** 浏览器本机收到该帧的时间戳 (ms)，用于鲜活度展示，避免学生端系统时钟偏差 */
  received_at?: number
}

export interface FetchHiresOptions {
  max_width?: number
  max_height?: number
  quality?: number
  monitor_index?: number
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

  // WebSocket 生命周期管理（与 adminWebSocket 对齐：防并发建链、退避重连、心跳保活）
  let ws: WebSocket | null = null
  let wsReconnectTimer: ReturnType<typeof setTimeout> | null = null
  let wsHeartbeatTimer: ReturnType<typeof setInterval> | null = null
  let shouldConnect = false
  let reconnectAttempts = 0
  let hasConnectedOnce = false
  const wsOpenGate = createWebSocketOpenGate()

  // 流启停序列化：防止页面切换时旧页 stopStreaming 与新页 startStreaming 乱序互相打断
  let streamSessionEpoch = 0
  let pendingStopPromise: Promise<void> | null = null
  // 单设备操作序号：防止慢返回的 streamSpecific 把已被 stopSpecific 停掉的设备写回
  let deviceOpCounter = 0
  const deviceOpSeq = new Map<string, number>()

  // 二进制帧 → Blob object URL；按设备保留最近 3 帧延迟回收，防止双缓冲解帧或
  // 多视图（墙面卡片 + 放大弹窗）并发切换瞬间提前 revoke 引发黑闪/破图；停流时立即全量释放。
  // 注意：来自 REST /cached-frames 或 JSON 回退路径的是 data: URL（不在此表），无需 revoke。
  const MAX_RETAINED_URLS_PER_DEVICE = 3
  const objectUrls: Record<string, string[]> = {}

  function setFrameUrl(deviceId: string, url: string) {
    let list = objectUrls[deviceId]
    if (!list) {
      list = []
      objectUrls[deviceId] = list
    }
    if (list[list.length - 1] !== url) {
      list.push(url)
    }
    while (list.length > MAX_RETAINED_URLS_PER_DEVICE) {
      const oldest = list.shift()
      if (oldest && oldest !== url) {
        URL.revokeObjectURL(oldest)
      }
    }
  }

  function revokeFrameUrl(deviceId: string) {
    const list = objectUrls[deviceId]
    if (list) {
      for (const u of list) {
        URL.revokeObjectURL(u)
      }
      delete objectUrls[deviceId]
    }
  }

  function revokeAllFrameUrls() {
    for (const id of Object.keys(objectUrls)) {
      const list = objectUrls[id]
      if (list) {
        for (const u of list) {
          URL.revokeObjectURL(u)
        }
      }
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
    if (payload.byteLength === 0) return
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
      received_at: Date.now(),
    }
  }

  // ── 计算属性 ──
  const frameCount = computed(() => Object.keys(frames.value).length)
  const streamingCount = computed(() => streamingDeviceIds.value.length)

  // ── WebSocket ──

  function _clearWsTimers() {
    if (wsReconnectTimer) {
      clearTimeout(wsReconnectTimer)
      wsReconnectTimer = null
    }
    if (wsHeartbeatTimer) {
      clearInterval(wsHeartbeatTimer)
      wsHeartbeatTimer = null
    }
  }

  function _scheduleWsReconnect() {
    if (!shouldConnect) return
    reconnectAttempts += 1
    const delay = Math.min(10_000, 1000 * Math.pow(2, Math.min(reconnectAttempts - 1, 4)))
    if (wsReconnectTimer) clearTimeout(wsReconnectTimer)
    wsReconnectTimer = setTimeout(() => {
      if (shouldConnect) {
        void connectWebSocket()
      }
    }, delay)
  }

  async function connectWebSocket() {
    const authStore = useAuthStore()
    if (!authStore.token) return

    shouldConnect = true
    if (ws && (ws.readyState === WebSocket.CONNECTING || ws.readyState === WebSocket.OPEN)) {
      return
    }

    const openToken = wsOpenGate.begin()
    if (openToken === null) return

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    let ticket = ''
    try {
      ticket = await createWsTicket('admin_ws')
      if (!shouldConnect || !wsOpenGate.isCurrent(openToken)) return
    } catch (e) {
      console.warn('[screenwatch] Failed to create WebSocket ticket:', e)
      if (wsOpenGate.isCurrent(openToken)) {
        _scheduleWsReconnect()
      }
      return
    } finally {
      wsOpenGate.finish(openToken)
    }

    if (!shouldConnect) return
    const wsUrl = `${protocol}//${window.location.host}/ws/admin?ticket=${encodeURIComponent(ticket)}`
    let socket: WebSocket
    try {
      socket = new WebSocket(wsUrl)
    } catch (e) {
      console.warn('[screenwatch] Failed to construct WebSocket:', e)
      _scheduleWsReconnect()
      return
    }
    socket.binaryType = 'arraybuffer'
    ws = socket

    socket.onopen = () => {
      if (ws !== socket) {
        try { socket.close() } catch { /* ignore */ }
        return
      }
      wsConnected.value = true
      reconnectAttempts = 0
      const isReconnect = hasConnectedOnce
      hasConnectedOnce = true
      // 登记为帧订阅者：只有本连接收高频二进制帧，不影响其它 admin WS
      try { socket.send(JSON.stringify({ type: 'subscribe_screenwatch' })) } catch { /* ignore */ }
      if (wsHeartbeatTimer) clearInterval(wsHeartbeatTimer)
      wsHeartbeatTimer = setInterval(() => {
        if (ws === socket && socket.readyState === WebSocket.OPEN) {
          try { socket.send(JSON.stringify({ type: 'ping', ts: Date.now() })) } catch { /* ignore */ }
        }
      }, 30_000)
      if (isReconnect && streamingDeviceIds.value.length > 0) {
        void loadCachedFrames(streamingDeviceIds.value)
      }
    }

    socket.onmessage = (event) => {
      if (ws !== socket) return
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

    socket.onclose = () => {
      if (ws !== socket) return
      wsConnected.value = false
      if (wsHeartbeatTimer) {
        clearInterval(wsHeartbeatTimer)
        wsHeartbeatTimer = null
      }
      ws = null
      _scheduleWsReconnect()
    }

    socket.onerror = (err) => {
      console.warn('[screenwatch] WebSocket error:', err)
    }
  }

  function disconnectWebSocket() {
    shouldConnect = false
    reconnectAttempts = 0
    wsOpenGate.invalidate()
    _clearWsTimers()
    if (ws) {
      const socket = ws
      ws = null
      socket.onmessage = null
      socket.onerror = null
      socket.onclose = null
      if (socket.readyState === WebSocket.CONNECTING) {
        socket.onopen = () => {
          try { socket.close() } catch { /* ignore */ }
        }
      } else {
        socket.onopen = null
        try {
          if (socket.readyState === WebSocket.OPEN) {
            socket.send(JSON.stringify({ type: 'unsubscribe_screenwatch' }))
          }
        } catch { /* ignore */ }
        try { socket.close() } catch { /* ignore */ }
      }
    }
    wsConnected.value = false
  }

  function handleWsMessage(msg: any) {
    if (msg.type === 'screenwatch_error') {
      error.value = String(msg.detail || '无屏幕监看权限')
      streaming.value = false
      streamingDeviceIds.value = []
      revokeAllFrameUrls()
      frames.value = {}
      disconnectWebSocket()
      return
    }
    if (msg.type === 'screenwatch_frame') {
      const deviceId = String(msg.device_id || '')
      if (!deviceId) return

      // 若此前是二进制 Blob URL，切回 JSON 回退帧时务必释放旧 object URL
      revokeFrameUrl(deviceId)
      frames.value[deviceId] = {
        device_id: deviceId,
        image_data_url: `data:image/jpeg;base64,${msg.image_base64}`,
        width: msg.width || 0,
        height: msg.height || 0,
        captured_at: msg.captured_at || '',
        monitor_index: msg.monitor_index || 0,
        frame_hash: msg.frame_hash || '',
        received_at: Date.now(),
      }
    }
  }

  async function _waitPendingStop() {
    if (pendingStopPromise) {
      try {
        await pendingStopPromise
      } catch {
        // ignore
      }
    }
  }

  // ── 流控制 ──

  async function startStreaming(deviceIds: string[], overrideParams?: Partial<StartStreamRequest>) {
    if (!deviceIds.length) return

    const epoch = ++streamSessionEpoch
    const mySeqs = new Map<string, number>()
    for (const id of deviceIds) {
      deviceOpCounter += 1
      deviceOpSeq.set(id, deviceOpCounter)
      mySeqs.set(id, deviceOpCounter)
    }
    loading.value = true
    error.value = ''

    try {
      await _waitPendingStop()
      if (epoch !== streamSessionEpoch) return

      const req: StartStreamRequest = {
        device_ids: deviceIds,
        fps: overrideParams?.fps ?? streamFps.value,
        max_width: overrideParams?.max_width ?? streamWidth.value,
        max_height: overrideParams?.max_height ?? streamHeight.value,
        quality: overrideParams?.quality ?? streamQuality.value,
        monitor_index: overrideParams?.monitor_index ?? streamMonitorIndex.value,
      }
      const res = await apiStartStream(req)
      if (epoch !== streamSessionEpoch) return
      if (res.ok) {
        const activeIds = deviceIds.filter(id => deviceOpSeq.get(id) === mySeqs.get(id))
        streamingDeviceIds.value = activeIds
        streaming.value = activeIds.length > 0
        if (streaming.value) {
          void connectWebSocket()
        }
      } else {
        error.value = '启动流失败'
      }
    } catch (e: any) {
      if (epoch === streamSessionEpoch) {
        error.value = e?.response?.data?.detail || e?.message || '启动流失败'
      }
    } finally {
      if (epoch === streamSessionEpoch) {
        loading.value = false
      }
    }
  }

  // 对指定设备（重新）开流：用于按可见性/分页/聚焦精细控制。已在流中的设备会以新参数重发，
  // 因此也用于把聚焦设备从缩略图升到 HD、切显示器、或聚焦关闭后降回缩略图。
  async function streamSpecific(ids: string[], params: Partial<StartStreamRequest> = {}) {
    if (!ids.length) return
    const epoch = streamSessionEpoch
    const mySeqs = new Map<string, number>()
    for (const id of ids) {
      deviceOpCounter += 1
      deviceOpSeq.set(id, deviceOpCounter)
      mySeqs.set(id, deviceOpCounter)
    }
    await _waitPendingStop()
    if (epoch !== streamSessionEpoch) return

    void connectWebSocket()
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
      if (epoch !== streamSessionEpoch) return
      if (res.ok) {
        const set = new Set(streamingDeviceIds.value)
        for (const id of ids) {
          if (deviceOpSeq.get(id) === mySeqs.get(id)) {
            set.add(id)
          }
        }
        streamingDeviceIds.value = [...set]
        streaming.value = streamingDeviceIds.value.length > 0
        if (streaming.value) {
          void connectWebSocket()
        }
      }
    } catch {
      // 静默失败，不影响其它流
    }
  }

  // 停止指定设备的流并回收其帧资源（不关闭 WS，便于滚动/翻页/切机时其余或后续设备无缝继续）。
  async function stopSpecific(ids: string[]) {
    if (!ids.length) return
    const remove = new Set(ids)
    for (const id of ids) {
      deviceOpCounter += 1
      deviceOpSeq.set(id, deviceOpCounter)
    }
    streamingDeviceIds.value = streamingDeviceIds.value.filter(id => !remove.has(id))
    for (const id of ids) {
      revokeFrameUrl(id)
      delete frames.value[id]
    }
    streaming.value = streamingDeviceIds.value.length > 0
    try {
      await apiStopStream({ device_ids: ids })
    } catch {
      // 忽略停止错误
    }
  }

  async function stopStreaming() {
    cachedFramesGuard.invalidate()
    const stopEpoch = ++streamSessionEpoch
    const idsToStop = [...streamingDeviceIds.value]
    deviceOpSeq.clear()

    // 立即清理本地状态与 WS，避免切页时在途 stop 的 finally 误伤新页面已启动的流
    streaming.value = false
    streamingDeviceIds.value = []
    revokeAllFrameUrls()
    frames.value = {}
    disconnectWebSocket()

    if (!idsToStop.length) {
      return
    }

    loading.value = true
    const reqPromise = apiStopStream({ device_ids: idsToStop })
      .then(() => undefined)
      .catch(() => undefined)
      .finally(() => {
        if (pendingStopPromise === reqPromise) {
          pendingStopPromise = null
        }
        if (stopEpoch === streamSessionEpoch) {
          loading.value = false
        }
      })
    pendingStopPromise = reqPromise
    await reqPromise
  }

  async function loadCachedFrames(deviceIds?: string[]) {
    const token = cachedFramesGuard.next()
    const startedAt = Date.now()
    try {
      const res = await apiGetCachedFrames(deviceIds)
      if (!cachedFramesGuard.isCurrent(token)) return
      if (res.ok && res.frames) {
        for (const [deviceId, item] of Object.entries(res.frames)) {
          if (item.ok && item.thumbnail) {
            const existing = frames.value[deviceId]
            // 不覆盖在拉取缓存期间刚刚到达的更新实时帧
            if (existing?.received_at && existing.received_at >= startedAt) {
              continue
            }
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
              received_at: existing?.received_at,
            }
          }
        }
      }
    } catch {
      // 静默失败
    }
  }

  // ── 高清截图 ──

  async function fetchHires(deviceId: string, opts?: FetchHiresOptions): Promise<ScreenwatchFrame | null> {
    const token = hiresGuard.next()
    hiresLoading.value = true
    hiresFrame.value = null
    try {
      const res = await apiRequestHires({
        device_id: deviceId,
        max_width: opts?.max_width ?? 1920,
        max_height: opts?.max_height ?? 1080,
        quality: opts?.quality ?? 85,
        monitor_index: opts?.monitor_index ?? streamMonitorIndex.value,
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
          received_at: Date.now(),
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
    void stopStreaming()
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

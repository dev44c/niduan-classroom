import { defineStore } from 'pinia'
import { ref } from 'vue'
import { createWsTicket } from '@/api/auth'
import { useAuthStore } from './auth'
import { createWebSocketOpenGate } from '@/utils/webSocketOpenGate'

export type AdminWsMessage = Record<string, any> & { type?: string }
export type AdminWsHandler = (msg: AdminWsMessage) => void

/**
 * 全局 admin WebSocket 连接 —— 在 MainLayout 挂载时建立，应用整个生命周期保持活跃。
 * 所有依赖 admin 实时事件的功能（通知中心、聊天、举手、设备状态联动等）都应通过
 * subscribe(type, handler) 订阅，避免各页面重复建 WS 连接。
 *
 * 注意：screenwatch / fileTransfer 仍维持自己的 WS（二进制帧/下发进度，链路专用），
 *       本 store 只负责 text/JSON 控制事件。
 */
export const useAdminWebSocketStore = defineStore('adminWebSocket', () => {
  const connected = ref(false)
  const lastMessageAt = ref<number>(0)

  let ws: WebSocket | null = null
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null
  let heartbeatTimer: ReturnType<typeof setInterval> | null = null
  let shouldConnect = false
  let reconnectAttempts = 0
  const openGate = createWebSocketOpenGate()

  const handlers = new Map<string, Set<AdminWsHandler>>()
  const wildcardHandlers = new Set<AdminWsHandler>()

  function connect() {
    shouldConnect = true
    _open()
  }

  function disconnect() {
    shouldConnect = false
    openGate.invalidate()
    if (reconnectTimer) {
      clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
    if (heartbeatTimer) {
      clearInterval(heartbeatTimer)
      heartbeatTimer = null
    }
    if (ws) {
      const socket = ws
      ws = null
      if (socket.readyState === WebSocket.CONNECTING) {
        socket.onmessage = null
        socket.onerror = null
        socket.onclose = null
        socket.onopen = () => {
          try { socket.close() } catch { /* ignore */ }
        }
      } else {
        try { socket.close() } catch { /* ignore */ }
      }
    }
    connected.value = false
  }

  function subscribe(type: string, handler: AdminWsHandler): () => void {
    if (type === '*') {
      wildcardHandlers.add(handler)
      return () => wildcardHandlers.delete(handler)
    }
    let set = handlers.get(type)
    if (!set) {
      set = new Set()
      handlers.set(type, set)
    }
    set.add(handler)
    return () => {
      const s = handlers.get(type)
      if (s) {
        s.delete(handler)
        if (s.size === 0) handlers.delete(type)
      }
    }
  }

  function send(payload: any) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return false
    try {
      ws.send(typeof payload === 'string' ? payload : JSON.stringify(payload))
      return true
    } catch { return false }
  }

  async function _open() {
    if (!shouldConnect) return
    const auth = useAuthStore()
    if (!auth.token) {
      // 等登录后再连
      reconnectTimer = setTimeout(_open, 2000)
      return
    }
    if (ws && (ws.readyState === WebSocket.CONNECTING || ws.readyState === WebSocket.OPEN)) return
    const openToken = openGate.begin()
    if (openToken === null) return

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    let url = ''
    try {
      const ticket = await createWsTicket('admin_ws')
      if (!shouldConnect || !openGate.isCurrent(openToken)) return
      url = `${protocol}//${window.location.host}/ws/admin?ticket=${encodeURIComponent(ticket)}`
    } catch {
      if (openGate.isCurrent(openToken)) _scheduleReconnect()
      return
    } finally {
      openGate.finish(openToken)
    }

    if (!shouldConnect) return
    try {
      ws = new WebSocket(url)
    } catch {
      _scheduleReconnect()
      return
    }

    ws.onopen = () => {
      connected.value = true
      reconnectAttempts = 0
      // 心跳保活
      if (heartbeatTimer) clearInterval(heartbeatTimer)
      heartbeatTimer = setInterval(() => {
        if (ws && ws.readyState === WebSocket.OPEN) {
          try { ws.send(JSON.stringify({ type: 'ping', ts: Date.now() })) } catch { /* ignore */ }
        }
      }, 30_000)
    }

    ws.onmessage = (ev) => {
      lastMessageAt.value = Date.now()
      let msg: AdminWsMessage
      try {
        msg = JSON.parse(ev.data)
      } catch { return }
      const type = String(msg?.type || '')
      const bucket = handlers.get(type)
      if (bucket) {
        bucket.forEach(h => {
          try { h(msg) } catch (e) { console.warn('[adminWs] handler error', e) }
        })
      }
      if (wildcardHandlers.size) {
        wildcardHandlers.forEach(h => {
          try { h(msg) } catch { /* ignore */ }
        })
      }
    }

    ws.onclose = () => {
      connected.value = false
      if (heartbeatTimer) { clearInterval(heartbeatTimer); heartbeatTimer = null }
      ws = null
      _scheduleReconnect()
    }

    ws.onerror = () => { /* close 会紧跟触发 */ }
  }

  function _scheduleReconnect() {
    if (!shouldConnect) return
    reconnectAttempts++
    // 退避：1s, 2s, 4s, 最多 10s
    const delay = Math.min(10_000, 1000 * Math.pow(2, Math.min(reconnectAttempts - 1, 4)))
    if (reconnectTimer) clearTimeout(reconnectTimer)
    reconnectTimer = setTimeout(_open, delay)
  }

  return {
    connected,
    lastMessageAt,
    connect,
    disconnect,
    subscribe,
    send,
  }
})

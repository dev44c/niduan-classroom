import { ref, shallowRef } from 'vue'
import { parseDocument, type WhiteboardDocument } from '@/components/whiteboard/document'

// Deliberately isolated from the authenticated Axios client: no teacher token,
// login redirect, cookie credentials or persistent document cache.
export function useSharedWhiteboard(request: typeof fetch = fetch) {
  const document = shallowRef<WhiteboardDocument>()
  const status = ref('正在加载白板…')
  const mode = ref('snapshot')
  let timer: ReturnType<typeof setTimeout> | undefined
  let expiry: ReturnType<typeof setTimeout> | undefined
  let controller: AbortController | undefined
  let epoch = 0
  let revision = 0

  function stop() {
    epoch++; controller?.abort(); clearTimeout(timer); clearTimeout(expiry)
    document.value = undefined; revision = 0
  }
  function start(token: string) {
    stop()
    const current = epoch
    if (!/^[A-Za-z0-9_-]{43}$/.test(token)) { status.value = '链接无效，请向教师获取新的分享链接。'; return }
    status.value = '正在加载白板…'
    async function poll() {
      controller = new AbortController()
      const activeController = controller
      const timeout = setTimeout(() => activeController.abort(), 8000)
      try {
        const response = await request(`/api/whiteboards/shared/view?revision=${revision}`, {
          method: 'POST', headers: { 'X-Whiteboard-Share': token }, signal: activeController.signal,
          credentials: 'omit', cache: 'no-store', referrerPolicy: 'no-referrer',
        })
        if (current !== epoch) return
        if (response.status === 404) { stop(); status.value = '分享已到期、被撤销或不可用，请联系教师。'; return }
        if (!response.ok) throw new Error('unavailable')
        const data = await response.json()
        if (current !== epoch) return
        if (!Number.isSafeInteger(data.revision) || data.revision < 1 || !Number.isFinite(data.expires_at)
          || !Number.isFinite(data.server_time) || !['snapshot', 'live'].includes(data.mode)) throw new Error('invalid')
        const remaining = Math.min(86400000, (data.expires_at - data.server_time) * 1000)
        if (remaining <= 0) { stop(); status.value = '分享已到期，请联系教师。'; return }
        if (data.document) document.value = parseDocument(JSON.stringify(data.document))
        else if (!document.value || data.revision !== revision) throw new Error('missing document')
        revision = data.revision; mode.value = data.mode
        status.value = data.mode === 'live' ? '只读 · 跟随教师已保存的更新' : '只读 · 教师分享的固定版本'
        clearTimeout(expiry)
        expiry = setTimeout(() => { stop(); status.value = '分享已到期，请联系教师。' }, remaining)
      } catch {
        if (current !== epoch) return
        document.value = undefined; revision = 0
        status.value = '连接中断，已暂停显示。正在重新连接…'
      } finally { clearTimeout(timeout) }
      if (current === epoch) timer = setTimeout(() => void poll(), 3000)
    }
    void poll()
  }
  return { document, status, mode, start, stop }
}

import { computed, ref, shallowRef } from 'vue'
import { newId, parseDocument, type WhiteboardDocument } from '@/components/whiteboard/document'
import type { RoomOperation, RoomState, RoomTransport } from '@/api/whiteboardRooms'

export function useWhiteboardRoom(transport: RoomTransport) {
  const document = shallowRef<WhiteboardDocument>()
  const state = shallowRef<RoomState>()
  const error = ref('')
  const busy = ref(false)
  const pending = shallowRef<RoomOperation>()
  const connected = ref(false)
  const writable = computed(() => connected.value && !!state.value?.can_write && !busy.value && !pending.value)
  let generation = 0
  let lifecycle = 0
  let active = false
  let reading = false
  let revision = -1
  let controller: AbortController | undefined
  let timer: ReturnType<typeof setTimeout> | undefined
  let expiry: ReturnType<typeof setTimeout> | undefined

  function apply(next: RoomState) {
    if (!Number.isSafeInteger(next.revision) || next.revision < 0 || !Number.isFinite(next.expires_at) || !Number.isFinite(next.server_time)) throw new Error('invalid room')
    if (next.document) document.value = parseDocument(JSON.stringify(next.document))
    else if (next.status === 'pending') document.value = undefined
    else if (next.operations?.length) {
      if (!document.value) throw new Error('missing snapshot')
      let strokes = [...document.value.strokes]
      let seq = revision
      for (const op of next.operations) {
        if (op.seq !== ++seq) throw new Error('sequence gap')
        if (op.kind === 'add') strokes.push(op.stroke)
        else if (op.kind === 'remove') strokes = strokes.filter(stroke => stroke.id !== op.stroke_id)
        else if (op.kind === 'clear') strokes = []
        else throw new Error('unknown operation')
      }
      if (seq !== next.revision) throw new Error('sequence mismatch')
      document.value = parseDocument(JSON.stringify({ ...document.value, strokes }))
    } else if (next.status !== 'pending' && (!document.value || revision !== next.revision)) throw new Error('missing delta')
    revision = next.status === 'pending' ? -1 : next.revision
    state.value = next; connected.value = true
    clearTimeout(expiry)
    if (!next.closed) expiry = setTimeout(() => {
      connected.value = false
      state.value = { ...next, closed: true, can_write: false }
      if (next.status !== 'teacher') document.value = undefined
    }, Math.max(0, Math.min(86400000, (next.expires_at - next.server_time) * 1000)))
  }
  async function refresh() {
    if (!active || reading || busy.value) return
    const current = generation
    reading = true
    controller = new AbortController()
    const requestController = controller
    const timeout = setTimeout(() => requestController.abort(), 8000)
    try {
      const next = await transport.read(revision, requestController.signal)
      if (current === generation && !busy.value) { apply(next); if (!pending.value) error.value = '' }
    } catch (reason) {
      if (current !== generation) return
      connected.value = false; document.value = undefined; revision = -1
      if ((reason as { status?: number })?.status === 404) {
        active = false; clearTimeout(timer); error.value = '协作已结束、权限已收回或房间不可用。'
      } else error.value = '连接中断，已暂停书写。正在重新连接…'
    } finally { clearTimeout(timeout); if (current === generation) reading = false }
  }
  async function send(operation?: Omit<RoomOperation, 'op_id'>) {
    if (!active || busy.value || (operation && (!writable.value || pending.value))) return
    if (operation) pending.value = { ...operation, op_id: newId() }
    if (!pending.value) return
    busy.value = true
    const current = ++generation
    controller?.abort(); reading = false
    try {
      await transport.send(pending.value)
      if (current !== generation) return
      pending.value = undefined; error.value = ''
    } catch {
      if (current === generation) error.value = '操作尚未确认，已保留待重试。重试不会重复落笔；教师暂停时请等待重新开放。'
    } finally {
      if (current === generation) { busy.value = false; await refresh() }
    }
  }
  function start() {
    if (active) return
    active = true
    const current = ++lifecycle
    const tick = async () => { await refresh(); if (active && current === lifecycle) timer = setTimeout(() => void tick(), 1000) }
    void tick()
  }
  async function cancelPending() {
    if (busy.value) return
    generation++; controller?.abort(); reading = false
    pending.value = undefined; revision = -1; connected.value = false
    error.value = '已取消本地重试，正在重新同步。服务端已接收的操作不会因此撤销。'
    await refresh()
  }
  function stop() {
    active = false; generation++; lifecycle++; controller?.abort(); clearTimeout(timer); clearTimeout(expiry)
    reading = false; busy.value = false; connected.value = false; document.value = undefined; revision = -1
  }
  return { document, state, error, busy, pending, writable, start, stop, refresh, send, cancelPending }
}

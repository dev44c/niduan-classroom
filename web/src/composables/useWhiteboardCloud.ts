import { computed, ref, shallowRef } from 'vue'
import { createDocument, newId, parseDocument, type WhiteboardDocument } from '@/components/whiteboard/document'
import type { CloudBoard, SaveBoard } from '@/api/whiteboard'

type Transport = {
  get: (id: string) => Promise<{ item: CloudBoard }>
  save: (id: string, payload: SaveBoard) => Promise<{ item: CloudBoard }>
}
/** Cloud version state is separate from board content and the renderer. */
export function useWhiteboardCloud(transport: Transport) {
  const document = shallowRef(createDocument())
  const cloudId = ref('')
  const revision = ref(0)
  const saving = ref(false)
  const opening = ref(false)
  const error = ref('')
  const conflict = ref(false)
  const saved = ref('')
  const dirty = computed(() => JSON.stringify(document.value) !== saved.value)
  let generation = 0
  let pending: { id: string; fingerprint: string; copy: boolean; payload: SaveBoard } | undefined

  function reset(next: WhiteboardDocument = createDocument()) {
    generation++
    document.value = next
    cloudId.value = ''
    revision.value = 0
    saving.value = opening.value = conflict.value = false
    error.value = saved.value = ''
    pending = undefined
  }
  function change(next: WhiteboardDocument) {
    // Local file import starts a new cloud document, never a silent overwrite.
    if (next.id !== document.value.id) reset(next)
    else document.value = next
  }
  async function open(id: string) {
    if (saving.value || opening.value) return false
    const epoch = ++generation
    opening.value = true
    error.value = ''
    try {
      const { item } = await transport.get(id)
      if (epoch !== generation) return false
      const parsed = parseDocument(JSON.stringify(item.document))
      document.value = parsed
      cloudId.value = item.id
      revision.value = item.revision
      saved.value = JSON.stringify(parsed)
      conflict.value = false
      pending = undefined
      return true
    } catch {
      if (epoch === generation) error.value = '打开失败，当前白板已保留。请检查网络或访问权限。'
      return false
    } finally { if (epoch === generation) opening.value = false }
  }
  async function save(copy = false) {
    if (saving.value || opening.value || (conflict.value && !copy)) return false
    const epoch = generation
    const fingerprint = JSON.stringify(document.value)
    if (!pending || pending.fingerprint !== fingerprint || pending.copy !== copy) {
      pending = { id: copy || !cloudId.value ? newId() : cloudId.value, fingerprint, copy,
        payload: { request_id: newId(), expected_revision: copy ? 0 : revision.value,
          document: JSON.parse(fingerprint) } }
    }
    const operation = pending
    saving.value = true
    error.value = ''
    try {
      const { item } = await transport.save(operation.id, operation.payload)
      if (epoch !== generation) return false
      cloudId.value = item.id
      revision.value = item.revision
      saved.value = fingerprint
      pending = undefined
      conflict.value = false
      // Preserve strokes created while the older snapshot was being uploaded.
      return true
    } catch (reason) {
      if (epoch !== generation) return false
      const status = (reason as { status?: number }).status
      conflict.value = status === 409
      error.value = status === 409 ? '云端已有更新，当前笔迹已保留。请另存副本，或重新打开云端版本。'
        : status === 413 ? '白板或个人存储容量已达上限，请先保存本地文件。'
        : status === 403 ? '当前账号已无云端保存权限，请保留本地文件。'
        : '云端保存未确认，当前笔迹已保留。重试会复用同一保存请求。'
      return false
    } finally { if (epoch === generation) saving.value = false }
  }
  return { document, cloudId, revision, saving, opening, error, conflict, dirty, reset, change, open, save }
}

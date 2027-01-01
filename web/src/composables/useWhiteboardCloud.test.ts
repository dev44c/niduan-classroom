import { describe, it, expect, vi } from 'vitest'
import { useWhiteboardCloud } from './useWhiteboardCloud'
import { createDocument } from '@/components/whiteboard/document'
import type { CloudBoard, SaveBoard } from '@/api/whiteboard'

const item = (document = createDocument(), revision = 1): CloudBoard => ({ id: 'cloud-a', title: document.title,
  document, revision, created_by: 'teacher', created_at: '', updated_at: '' })

describe('whiteboard cloud persistence', () => {
  it('preserves edits made during save and marks only the uploaded snapshot saved', async () => {
    let resolve!: (value: { item: CloudBoard }) => void
    const transport = { get: vi.fn(), save: vi.fn(() => new Promise<{ item: CloudBoard }>(done => { resolve = done })) }
    const state = useWhiteboardCloud(transport)
    const original = state.document.value
    const pending = state.save()
    state.change({ ...original, title: 'new edits' })
    resolve({ item: item(original) })
    expect(await pending).toBe(true)
    expect(state.document.value.title).toBe('new edits')
    expect(state.dirty.value).toBe(true)
    expect(state.revision.value).toBe(1)
  })
  it('retries an uncertain write with the same id and request payload', async () => {
    const transport = { get: vi.fn(), save: vi.fn<(id: string, payload: SaveBoard) => Promise<{ item: CloudBoard }>>() }
    transport.save.mockRejectedValueOnce({ status: 0 }).mockResolvedValueOnce({ item: item() })
    const state = useWhiteboardCloud(transport)
    expect(await state.save()).toBe(false)
    expect(await state.save()).toBe(true)
    expect(transport.save.mock.calls[1]).toEqual(transport.save.mock.calls[0])
  })
  it('keeps local content on conflict and saves a copy with revision zero', async () => {
    const transport = { get: vi.fn().mockResolvedValue({ item: item() }), save: vi.fn().mockRejectedValue({ status: 409 }) }
    const state = useWhiteboardCloud(transport)
    await state.open('cloud-a')
    state.change({ ...state.document.value, title: 'my changes' })
    await state.save()
    expect(state.conflict.value).toBe(true)
    expect(state.document.value.title).toBe('my changes')
    expect(await state.save()).toBe(false)
    expect(transport.save).toHaveBeenCalledTimes(1)
    transport.save.mockResolvedValue({ item: item(state.document.value) })
    await state.save(true)
    expect(transport.save.mock.calls[1][0]).not.toBe('cloud-a')
    expect(transport.save.mock.calls[1][1].expected_revision).toBe(0)
  })
  it('ignores late cloud responses after identity reset', async () => {
    let resolve!: (value: { item: CloudBoard }) => void
    const transport = { get: vi.fn(), save: vi.fn(() => new Promise<{ item: CloudBoard }>(done => { resolve = done })) }
    const state = useWhiteboardCloud(transport)
    const pending = state.save()
    state.reset()
    const newDocument = state.document.value
    resolve({ item: item() })
    expect(await pending).toBe(false)
    expect(state.cloudId.value).toBe('')
    expect(state.document.value).toBe(newDocument)
  })
})

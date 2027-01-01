import { afterEach, describe, expect, it, vi } from 'vitest'
import { useWhiteboardRoom } from './useWhiteboardRoom'
import { createDocument, type Stroke } from '@/components/whiteboard/document'
import type { RoomState, RoomTransport } from '@/api/whiteboardRooms'

const stroke: Stroke = { id: 's1', tool: 'pen', color: '#ffffff', width: 4, points: [[1, 2]] }
const initial = (): RoomState => ({ id: 'room1', revision: 0, closed: false, enabled: true, can_write: true,
  actor: 'p:1', status: 'approved', expires_at: 4600, server_time: 1000, document: createDocument() })
const settle = async () => { for (let i = 0; i < 10; i++) await Promise.resolve() }
afterEach(() => vi.useRealTimers())

describe('collaborative whiteboard operations', () => {
  it('applies ordered deltas and stops writing immediately after teacher pause', async () => {
    vi.useFakeTimers()
    const next = { ...initial(), document: undefined, revision: 1, can_write: false, enabled: false,
      operations: [{ seq: 1, kind: 'add' as const, stroke }] }
    const read = vi.fn<RoomTransport['read']>().mockResolvedValueOnce(initial()).mockResolvedValueOnce(next)
    const room = useWhiteboardRoom({ read, send: vi.fn() })
    room.start(); await settle()
    expect(room.writable.value).toBe(true)
    await vi.advanceTimersByTimeAsync(1000)
    expect(room.document.value?.strokes).toEqual([stroke])
    expect(room.writable.value).toBe(false)
    expect(read.mock.calls[1][0]).toBe(0)
    room.stop()
  })
  it('keeps the exact pending operation for an uncertain retry and blocks new strokes', async () => {
    vi.useFakeTimers()
    const send = vi.fn<RoomTransport['send']>().mockRejectedValueOnce(new Error('network')).mockResolvedValueOnce({ seq: 1 })
    const room = useWhiteboardRoom({ read: vi.fn().mockResolvedValue(initial()), send })
    room.start(); await settle()
    await room.send({ kind: 'add', stroke })
    expect(room.pending.value?.stroke).toEqual(stroke)
    expect(room.writable.value).toBe(false)
    await room.send({ kind: 'clear' })
    expect(send).toHaveBeenCalledTimes(1)
    await room.send()
    expect(send.mock.calls[1]).toEqual(send.mock.calls[0])
    expect(room.pending.value).toBeUndefined()
    room.stop()
  })
  it('recovers sequence gaps through a full snapshot and clears revoked rooms', async () => {
    vi.useFakeTimers()
    const read = vi.fn<RoomTransport['read']>()
      .mockResolvedValueOnce(initial())
      .mockResolvedValueOnce({ ...initial(), document: undefined, revision: 2, operations: [{ seq: 2, kind: 'add', stroke }] })
      .mockResolvedValueOnce(initial())
      .mockRejectedValueOnce({ status: 404 })
    const room = useWhiteboardRoom({ read, send: vi.fn() })
    room.start(); await settle()
    await vi.advanceTimersByTimeAsync(1000)
    expect(room.document.value).toBeUndefined()
    expect(room.writable.value).toBe(false)
    await vi.advanceTimersByTimeAsync(1000)
    expect(read.mock.calls[2][0]).toBe(-1)
    await vi.advanceTimersByTimeAsync(1000)
    expect(room.document.value).toBeUndefined()
    await vi.advanceTimersByTimeAsync(5000)
    expect(read).toHaveBeenCalledTimes(4)
    room.stop()
  })
  it('requests a fresh snapshot after suspension and ignores old responses', async () => {
    vi.useFakeTimers()
    let resolve!: (state: RoomState) => void
    const read = vi.fn<RoomTransport['read']>().mockImplementationOnce(() => new Promise(done => { resolve = done })).mockResolvedValue(initial())
    const room = useWhiteboardRoom({ read, send: vi.fn() })
    room.start(); room.stop(); room.start(); await settle()
    resolve({ ...initial(), can_write: false }); await settle()
    expect(room.writable.value).toBe(true)
    await vi.advanceTimersByTimeAsync(1000)
    expect(read).toHaveBeenCalledTimes(3)
    room.stop()
  })
  it('does not show a document to a pending applicant', async () => {
    vi.useFakeTimers()
    const room = useWhiteboardRoom({ read: vi.fn().mockResolvedValue({ ...initial(), status: 'pending', can_write: false, document: undefined }), send: vi.fn() })
    room.start(); await settle()
    expect(room.document.value).toBeUndefined()
    expect(room.writable.value).toBe(false)
    room.stop()
  })
  it('can cancel a rejected operation and resync without sending an inverse operation', async () => {
    vi.useFakeTimers()
    const send = vi.fn<RoomTransport['send']>().mockRejectedValue({ status: 409 })
    const read = vi.fn<RoomTransport['read']>().mockResolvedValue(initial())
    const room = useWhiteboardRoom({ read, send })
    room.start(); await settle()
    await room.send({ kind: 'undo' })
    expect(room.pending.value).toBeDefined()
    await room.cancelPending()
    expect(room.pending.value).toBeUndefined()
    expect(read.mock.lastCall?.[0]).toBe(-1)
    expect(room.writable.value).toBe(true)
    expect(send).toHaveBeenCalledTimes(1)
    room.stop()
  })
})

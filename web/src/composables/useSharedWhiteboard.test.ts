import { afterEach, describe, expect, it, vi } from 'vitest'
import { useSharedWhiteboard } from './useSharedWhiteboard'
import { createDocument } from '@/components/whiteboard/document'

const token = 'a'.repeat(43)
const response = (data: unknown, status = 200) => ({ ok: status === 200, status, json: async () => data } as Response)
const data = () => ({ document: createDocument(), revision: 1, mode: 'live', server_time: 1000, expires_at: 4600 })
const settle = async () => { for (let i = 0; i < 6; i++) await Promise.resolve() }
afterEach(() => { vi.useRealTimers() })

describe('read-only share viewer', () => {
  it('omits teacher credentials and clears on revocation even for unchanged revisions', async () => {
    vi.useFakeTimers()
    const fetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(response(data())).mockResolvedValueOnce(response({}, 404))
    const viewer = useSharedWhiteboard(fetcher)
    viewer.start(token); await settle()
    expect(viewer.document.value).toBeDefined()
    const [url, options] = fetcher.mock.calls[0]
    expect(String(url)).not.toContain(token)
    expect(options?.credentials).toBe('omit')
    expect(options?.headers).toEqual({ 'X-Whiteboard-Share': token })
    await vi.advanceTimersByTimeAsync(3000)
    expect(fetcher.mock.calls[1][0]).toContain('revision=1')
    expect(viewer.document.value).toBeUndefined()
    await vi.advanceTimersByTimeAsync(10000)
    expect(fetcher).toHaveBeenCalledTimes(2)
    viewer.stop()
  })
  it('clears on network failure and requests the full document on reconnect', async () => {
    vi.useFakeTimers()
    const fetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(response(data())).mockRejectedValueOnce(new Error()).mockResolvedValueOnce(response(data()))
    const viewer = useSharedWhiteboard(fetcher)
    viewer.start(token); await settle()
    await vi.advanceTimersByTimeAsync(3000)
    expect(viewer.document.value).toBeUndefined()
    await vi.advanceTimersByTimeAsync(3000)
    expect(fetcher.mock.calls[2][0]).toContain('revision=0')
    expect(viewer.document.value).toBeDefined()
    viewer.stop()
  })
  it('ignores late replies after stop and rejects malformed links without a request', async () => {
    let resolve!: (response: Response) => void
    const fetcher = vi.fn<typeof fetch>().mockImplementation(() => new Promise(done => { resolve = done }))
    const viewer = useSharedWhiteboard(fetcher)
    viewer.start('bad')
    expect(fetcher).not.toHaveBeenCalled()
    viewer.start(token); viewer.stop()
    resolve(response(data())); await settle()
    expect(viewer.document.value).toBeUndefined()
    expect(fetcher.mock.calls[0][1]?.signal?.aborted).toBe(true)
  })
  it('clears at expiry without waiting for the next poll', async () => {
    vi.useFakeTimers()
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(response({ ...data(), expires_at: 1001 }))
    const viewer = useSharedWhiteboard(fetcher)
    viewer.start(token); await settle()
    await vi.advanceTimersByTimeAsync(1000)
    expect(viewer.document.value).toBeUndefined()
    expect(viewer.status.value).toContain('到期')
    viewer.stop()
  })
})

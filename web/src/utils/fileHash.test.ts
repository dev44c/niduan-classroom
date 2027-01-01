import { createHash } from 'node:crypto'
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as fileHashMod from './fileHash'

describe('fileHash (SHA-256 only)', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('computes standard lowercase SHA-256 and reports progress via main-thread hash-wasm', async () => {
    const content = 'classroom-control-sha256-test-payload'
    const expected = createHash('sha256').update(content).digest('hex')
    const file = new File([content], 'lesson.pptx', { type: 'application/vnd.ms-powerpoint' })

    const progressEvents: Array<{ loaded: number; total: number }> = []
    const digest = await fileHashMod.hashFile(file, (p) => progressEvents.push(p))

    expect(digest).toBe(expected)
    expect(digest).toMatch(/^[0-9a-f]{64}$/)
    expect(progressEvents.length).toBeGreaterThan(0)
    expect(progressEvents[progressEvents.length - 1]).toEqual({
      loaded: file.size,
      total: file.size,
    })
  })

  it('uses Web Worker message protocol when Worker is available', async () => {
    const expected = 'a'.repeat(64)
    const terminated = vi.fn()
    const posted: unknown[] = []

    class FakeWorker {
      onmessage: ((ev: MessageEvent) => void) | null = null
      onerror: ((ev: ErrorEvent) => void) | null = null
      terminate = terminated
      postMessage(msg: unknown) {
        posted.push(msg)
        queueMicrotask(() => {
          this.onmessage?.({ data: { type: 'progress', loaded: 5, total: 10 } } as MessageEvent)
          this.onmessage?.({ data: { type: 'done', sha256: expected, size: 10 } } as MessageEvent)
        })
      }
    }
    vi.stubGlobal('Worker', FakeWorker)

    const file = new File(['0123456789'], 'demo.pdf', { type: 'application/pdf' })
    const progressEvents: Array<{ loaded: number; total: number }> = []
    const digest = await fileHashMod.hashFile(file, (p) => progressEvents.push(p))

    expect(digest).toBe(expected)
    expect(posted).toEqual([{ file }])
    expect(progressEvents).toEqual([{ loaded: 5, total: 10 }])
    expect(terminated).toHaveBeenCalledTimes(1)
  })

  it('falls back to main-thread hash-wasm when Worker reports an error', async () => {
    const content = 'worker-error-fallback-bytes'
    const expected = createHash('sha256').update(content).digest('hex')

    class BrokenWorker {
      onmessage: ((ev: MessageEvent) => void) | null = null
      onerror: ((ev: ErrorEvent) => void) | null = null
      terminate = vi.fn()
      postMessage() {
        queueMicrotask(() => {
          this.onmessage?.({ data: { type: 'error', error: 'wasm init failed' } } as MessageEvent)
        })
      }
    }
    vi.stubGlobal('Worker', BrokenWorker)

    const file = new File([content], 'fallback.txt', { type: 'text/plain' })
    const digest = await fileHashMod.hashFile(file)
    expect(digest).toBe(expected)
  })

  it('computes SHA-256 for empty files without falling back to empty string', async () => {
    const expected = createHash('sha256').update('').digest('hex')
    const emptyFile = new File([], 'empty.txt', { type: 'text/plain' })

    const digest = await fileHashMod.hashFile(emptyFile)
    expect(digest).toBe(expected)
  })

  it('does not expose legacy MD5 courseware hash helper', () => {
    expect('hashFileForCourseware' in fileHashMod).toBe(false)
  })
})

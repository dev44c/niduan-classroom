// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  RemoteDesktopRecorder,
  buildRecordingFilename,
  computeRecordingVideoBitrateBps,
  formatRecordingBytes,
  formatRecordingDuration,
  sanitizeFilenamePart,
  selectMediaRecorderMime,
} from './remoteRecorder'
import { concatBytes } from './fmp4Muxer'

function makeFakeStream(withAudio = false): MediaStream {
  const listeners = new Map<string, Set<() => void>>()
  const makeTrack = (kind: 'video' | 'audio') => ({
    kind,
    readyState: 'live',
    addEventListener(ev: string, fn: () => void) {
      if (!listeners.has(ev)) listeners.set(ev, new Set())
      listeners.get(ev)!.add(fn)
    },
    removeEventListener(ev: string, fn: () => void) {
      listeners.get(ev)?.delete(fn)
    },
    triggerEnded() {
      this.readyState = 'ended'
      for (const fn of listeners.get('ended') ?? []) fn()
    },
  })
  const v = makeTrack('video')
  const a = withAudio ? [makeTrack('audio')] : []
  return {
    getVideoTracks: () => [v],
    getAudioTracks: () => a,
    getTracks: () => [v, ...a],
  } as unknown as MediaStream
}

// Valid minimal H.264 Baseline 640x480 SPS + PPS + IDR
const BASELINE_SPS = new Uint8Array([0x67, 0x42, 0x00, 0x1e, 0x95, 0xa8, 0x28, 0x0f, 0x64])
const BASELINE_PPS = new Uint8Array([0x68, 0xce, 0x3c, 0x80])
const SAMPLE_IDR = new Uint8Array([0x65, 0x88, 0x84, 0x21, 0xaa, 0xbb])
const SAMPLE_P = new Uint8Array([0x41, 0x9a, 0x22, 0x33])

function annexB(nalus: Uint8Array[]): Uint8Array {
  const sc = new Uint8Array([0, 0, 0, 1])
  return concatBytes(nalus.flatMap((n) => [sc, n]))
}

describe('remoteRecorder pure helpers', () => {
  it('sanitizes filenames and uses local timestamps', () => {
    expect(sanitizeFilenamePart('张/三:PC*01?')).toBe('张_三_PC_01')
    expect(sanitizeFilenamePart('   ...  ')).toBe('device')
    const dt = new Date(2026, 11, 22, 20, 47, 5)
    expect(buildRecordingFilename('陈思远', 'mp4', 1, dt)).toBe('远程桌面_陈思远_20261222_204705.mp4')
    expect(buildRecordingFilename('陈思远', 'mp4', 2, dt)).toBe('远程桌面_陈思远_20261222_204705_part2.mp4')
  })

  it('formats durations and byte sizes clearly', () => {
    expect(formatRecordingDuration(0)).toBe('00:00')
    expect(formatRecordingDuration(75_000)).toBe('01:15')
    expect(formatRecordingDuration(3_661_000)).toBe('1:01:01')
    expect(formatRecordingBytes(0)).toBe('0 B')
    expect(formatRecordingBytes(512 * 1024)).toBe('512 KB')
    expect(formatRecordingBytes(18.4 * 1024 * 1024)).toBe('18.4 MB')
  })

  it('negotiates MP4 H.264 first and always includes audio codec when audio is present', () => {
    const mp4NoAudio = selectMediaRecorderMime(false, (m) => m.startsWith('video/mp4'))
    expect(mp4NoAudio?.container).toBe('mp4')
    expect(mp4NoAudio?.mimeType).not.toContain('mp4a')

    const mp4WithAudio = selectMediaRecorderMime(true, (m) => m.includes('mp4a.40.2'))
    expect(mp4WithAudio?.container).toBe('mp4')
    expect(mp4WithAudio?.mimeType).toContain('mp4a.40.2')

    // When only WebM is supported and audio is enabled, MUST pick a codec with opus, never bare vp8
    const webmWithAudio = selectMediaRecorderMime(true, (m) => m.startsWith('video/webm'))
    expect(webmWithAudio?.container).toBe('webm')
    expect(webmWithAudio?.mimeType).toContain('opus')
  })

  it('computes high-clarity recording bitrates scaled by resolution, fps, and measured WebRTC bitrate', () => {
    const bps720 = computeRecordingVideoBitrateBps({ width: 1280, height: 720, fps: 15 })
    const bps1080 = computeRecordingVideoBitrateBps({ width: 1920, height: 1080, fps: 24 })
    const bps1440 = computeRecordingVideoBitrateBps({ width: 2560, height: 1440, fps: 30 })
    const bps4k = computeRecordingVideoBitrateBps({ width: 3840, height: 2160, fps: 30 })

    expect(bps720).toBeGreaterThanOrEqual(3_000_000)
    expect(bps1080).toBeGreaterThan(bps720)
    expect(bps1440).toBeGreaterThan(bps1080)
    expect(bps4k).toBeGreaterThanOrEqual(18_000_000)

    // Respects higher measured incoming stream bitrate (+25% headroom, capped at 24 Mbps)
    expect(computeRecordingVideoBitrateBps({ width: 1920, height: 1080, fps: 30, measuredBps: 14_000_000 })).toBe(
      17_500_000,
    )
    expect(computeRecordingVideoBitrateBps({ width: 3840, height: 2160, fps: 60, measuredBps: 40_000_000 })).toBe(
      24_000_000,
    )
  })
})

describe('RemoteDesktopRecorder integration', () => {
  const origMediaRecorder = (globalThis as any).MediaRecorder
  const origCreateObjectURL = URL.createObjectURL
  const origRevokeObjectURL = URL.revokeObjectURL
  let createdBlobs: Array<{ blob: Blob; filename: string }> = []

  beforeEach(() => {
    createdBlobs = []
    URL.createObjectURL = vi.fn((blob: Blob) => {
      createdBlobs.push({ blob, filename: '' })
      return `blob:test-${createdBlobs.length}`
    })
    URL.revokeObjectURL = vi.fn()
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      if (createdBlobs.length > 0) {
        createdBlobs[createdBlobs.length - 1].filename = this.download
      }
    })
  })

  afterEach(() => {
    ;(globalThis as any).MediaRecorder = origMediaRecorder
    URL.createObjectURL = origCreateObjectURL
    URL.revokeObjectURL = origRevokeObjectURL
    vi.restoreAllMocks()
  })

  it('records losslessly via encoded streams tap into MP4 and toggles cursor bake-in + keyframe request', async () => {
    const onCursorOverlayControl = vi.fn()
    const onRequestKeyframe = vi.fn()
    const onSaved = vi.fn()
    const onStarted = vi.fn()

    const recorder = new RemoteDesktopRecorder({
      onCursorOverlayControl,
      onRequestKeyframe,
      onSaved,
      onStarted,
    })

    // Simulate legacy createEncodedStreams receiver tap
    let enqueueEncoded!: (frame: any) => void
    const readable = new ReadableStream({
      start(ctrl) {
        enqueueEncoded = (f) => ctrl.enqueue(f)
      },
    })
    const forwarded: any[] = []
    const writable = new WritableStream({
      write(frame) {
        forwarded.push(frame)
      },
    })
    const fakeReceiver = {
      createEncodedStreams: () => ({ readable, writable }),
    } as unknown as RTCRtpReceiver

    recorder.attachReceiver(fakeReceiver, 'video')
    expect(recorder.isTapAvailable).toBe(true)

    const fakePc = {
      getStats: vi.fn().mockResolvedValue(
        new Map([
          ['c1', { id: 'c1', type: 'codec', mimeType: 'video/H264' }],
          ['r1', { type: 'inbound-rtp', kind: 'video', codecId: 'c1' }],
        ]),
      ),
    } as unknown as RTCPeerConnection

    const started = await recorder.start({
      stream: makeFakeStream(false),
      pc: fakePc,
      deviceName: '陈思远',
      width: 1920,
      height: 1080,
      fps: 30,
    })

    expect(started).toBe(true)
    expect(onCursorOverlayControl).toHaveBeenCalledWith(false)
    expect(onRequestKeyframe).toHaveBeenCalledTimes(1)
    expect(onStarted).toHaveBeenCalledWith(expect.objectContaining({ mode: 'lossless', container: 'mp4' }))

    // Feed real H.264 IDR + P frames through the tap
    const idrPayload = annexB([BASELINE_SPS, BASELINE_PPS, SAMPLE_IDR])
    const pPayload = annexB([SAMPLE_P])
    enqueueEncoded({ type: 'key', data: idrPayload.buffer.slice(0), timestamp: 9000 })
    enqueueEncoded({ type: 'delta', data: pPayload.buffer.slice(0), timestamp: 12000 })

    // Allow ReadableStream pipe to deliver frames
    await new Promise((r) => setTimeout(r, 30))
    // Playback forwarding was never blocked
    expect(forwarded).toHaveLength(2)

    await recorder.stop('user')
    expect(onCursorOverlayControl).toHaveBeenLastCalledWith(true)
    expect(onSaved).toHaveBeenCalledTimes(1)
    expect(onSaved).toHaveBeenCalledWith(
      expect.objectContaining({
        mode: 'lossless',
        container: 'mp4',
        reason: 'user',
      }),
    )
    expect(createdBlobs).toHaveLength(1)
    expect(createdBlobs[0].filename).toMatch(/^远程桌面_陈思远_\d{8}_\d{6}\.mp4$/)
    expect(createdBlobs[0].blob.size).toBeGreaterThan(200)
  })

  it('falls back to high-bitrate MediaRecorder when tap is unavailable and cleanly handles stop & errors', async () => {
    let lastMrOptions: MediaRecorderOptions | undefined
    class MockMediaRecorder {
      static isTypeSupported = vi.fn((m: string) => m.includes('video/mp4;codecs=avc1.640028'))
      state: 'inactive' | 'recording' = 'inactive'
      mimeType: string
      ondataavailable: ((e: any) => void) | null = null
      onstop: (() => void) | null = null
      onerror: ((e: any) => void) | null = null
      constructor(_stream: MediaStream, opts?: MediaRecorderOptions) {
        lastMrOptions = opts
        this.mimeType = opts?.mimeType || 'video/mp4'
      }
      start() {
        this.state = 'recording'
      }
      stop() {
        if (this.state === 'inactive') return
        this.state = 'inactive'
        this.ondataavailable?.({ data: new Blob([new Uint8Array(4096)], { type: this.mimeType }) })
        this.onstop?.()
      }
    }
    ;(globalThis as any).MediaRecorder = MockMediaRecorder

    const onSaved = vi.fn()
    const recorder = new RemoteDesktopRecorder({ onSaved })

    const ok = await recorder.start({
      stream: makeFakeStream(true),
      pc: null,
      deviceName: '机房:01',
      width: 2560,
      height: 1440,
      fps: 30,
      measuredBitrateBps: 12_000_000,
    })

    expect(ok).toBe(true)
    expect(lastMrOptions?.videoBitsPerSecond).toBe(15_000_000)
    expect(lastMrOptions?.audioBitsPerSecond).toBe(128_000)
    expect(lastMrOptions?.mimeType).toContain('mp4a.40.2')

    await recorder.stop('user')
    expect(onSaved).toHaveBeenCalledTimes(1)
    expect(createdBlobs[0].filename).toMatch(/^远程桌面_机房_01_\d{8}_\d{6}\.mp4$/)
    expect(createdBlobs[0].blob.size).toBe(4096)
  })

  it('prevents double-start and zombie MediaRecorder when stop() runs while start() is awaiting getStats()', async () => {
    let startCalls = 0
    class MockMediaRecorder {
      static isTypeSupported = vi.fn(() => true)
      state: 'inactive' | 'recording' = 'inactive'
      mimeType = 'video/mp4'
      ondataavailable: ((e: any) => void) | null = null
      onstop: (() => void) | null = null
      onerror: ((e: any) => void) | null = null
      start() {
        startCalls++
        this.state = 'recording'
      }
      stop() {
        this.state = 'inactive'
        this.onstop?.()
      }
    }
    ;(globalThis as any).MediaRecorder = MockMediaRecorder

    let resolveStats!: (v: Map<string, any>) => void
    const pc = {
      getStats: vi.fn(() => new Promise<Map<string, any>>((r) => { resolveStats = r })),
    } as unknown as RTCPeerConnection

    const onStarted = vi.fn()
    const recorder = new RemoteDesktopRecorder({ onStarted })
    const p1 = recorder.start({
      stream: makeFakeStream(false),
      pc,
      deviceName: 'S1',
      width: 1920,
      height: 1080,
      fps: 30,
    })
    // Concurrent second start() must be rejected immediately
    const p2 = await recorder.start({
      stream: makeFakeStream(false),
      pc,
      deviceName: 'S1',
      width: 1920,
      height: 1080,
      fps: 30,
    })
    expect(p2).toBe(false)

    // Cancel via stop('disconnect') before getStats resolves
    const stopP = recorder.stop('disconnect')
    resolveStats(new Map())
    expect(await p1).toBe(false)
    await stopP

    expect(recorder.isActive).toBe(false)
    expect(startCalls).toBe(0)
    expect(onStarted).not.toHaveBeenCalled()
  })

  it('does not retain rejected negotiated MP4 mimeType when MediaRecorder constructor falls back to WebM', async () => {
    let ctorCalls = 0
    class FallbackMockMediaRecorder {
      static isTypeSupported = vi.fn((m: string) => m.startsWith('video/mp4'))
      state: 'inactive' | 'recording' = 'inactive'
      mimeType = ''
      ondataavailable: ((e: any) => void) | null = null
      onstop: (() => void) | null = null
      onerror: ((e: any) => void) | null = null
      constructor(_stream: MediaStream, opts?: MediaRecorderOptions) {
        ctorCalls++
        if (opts?.mimeType?.includes('mp4')) {
          throw new DOMException('NotSupportedError')
        }
      }
      start() {
        this.state = 'recording'
        // Browser populates real mimeType only after start()
        this.mimeType = 'video/webm;codecs=vp8'
      }
      stop() {
        this.state = 'inactive'
        this.ondataavailable?.({ data: new Blob([new Uint8Array(1024)], { type: 'video/webm' }) })
        this.onstop?.()
      }
    }
    ;(globalThis as any).MediaRecorder = FallbackMockMediaRecorder

    const onSaved = vi.fn()
    const recorder = new RemoteDesktopRecorder({ onSaved })
    const ok = await recorder.start({
      stream: makeFakeStream(false),
      pc: null,
      deviceName: 'FallbackPC',
      width: 1280,
      height: 720,
      fps: 30,
    })
    expect(ok).toBe(true)
    expect(ctorCalls).toBe(2)

    await recorder.stop('user')
    expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({ container: 'webm' }))
    expect(createdBlobs[0].filename).toMatch(/\.webm$/)
  })
})

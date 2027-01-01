/**
 * Dual-mode WebRTC Remote Desktop Recorder.
 *
 * Mode 1 (Primary — Lossless Bitstream Tap):
 *   Uses WebRTC Encoded Transform (`RTCRtpScriptTransform` or legacy `createEncodedStreams`)
 *   to capture incoming raw H.264 Annex-B (+ Opus audio) packets directly into Fragmented MP4
 *   (fMP4) with zero re-encoding, zero CPU overhead, exact VFR timing, and automatic clean
 *   segment rotation on resolution/monitor changes.
 *
 * Mode 2 (Automatic Fallback — Enhanced MediaRecorder):
 *   Used when the browser lacks Encoded Transform or the negotiated codec is non-H.264 (e.g. VP8).
 *   Negotiates MP4/H.264 first (then WebM H.264/VP9/VP8) with matching audio codec, scales
 *   `videoBitsPerSecond` dynamically to match live resolution/fps/bitrate, and patches WebM
 *   EBML Duration headers so every recording shows accurate duration and seeks smoothly.
 *
 * Storage Sinks:
 *   - Secure contexts (HTTPS / localhost): OPFS disk-backed streaming sink (O(1) RAM, never exits
 *     fullscreen, no picker prompt, auto-cleans temp files after download).
 *   - Non-secure contexts (LAN HTTP): Bounded per-recording in-memory sink with soft warning and
 *     automatic segment download before OOM.
 */

import {
  Fmp4Muxer,
  type Fmp4OutputTarget,
  type ParsedH264Sps,
} from './fmp4Muxer'
import { fixWebmDuration } from './webmDurationFix'

export type RecordingMode = 'lossless' | 'mediarecorder'
export type RecordingContainer = 'mp4' | 'webm'
export type RecordingStorage = 'opfs' | 'memory'
export type RecordingStopReason = 'user' | 'disconnect' | 'unmount' | 'error'

export interface RecordingTelemetry {
  active: boolean
  mode: RecordingMode
  container: RecordingContainer
  storage: RecordingStorage
  modeLabel: string
  elapsedMs: number
  bytes: number
  segmentsSaved: number
}

export interface StartRecordingParams {
  stream: MediaStream
  pc: RTCPeerConnection | null
  deviceName: string
  width: number
  height: number
  fps: number
  measuredBitrateBps?: number
}

export interface RemoteRecorderCallbacks {
  onStateChange?: (telemetry: RecordingTelemetry) => void
  onStarted?: (info: { mode: RecordingMode; container: RecordingContainer; modeLabel: string }) => void
  onSaved?: (info: {
    filename: string
    bytes: number
    durationMs: number
    segmentIndex: number
    reason: RecordingStopReason | 'rotate'
    mode: RecordingMode
    container: RecordingContainer
  }) => void
  onNotice?: (level: 'info' | 'warning' | 'error', message: string) => void
  onCursorOverlayControl?: (enabled: boolean) => void
  onRequestKeyframe?: () => void
}

const OPFS_DIR_NAME = 'rd-recordings'
const OPFS_STALE_MS = 2 * 60 * 60 * 1000 // 2 hours
const OPFS_DELETE_DELAY_MS = 90_000
const BLOB_REVOKE_DELAY_MS = 60_000
const LOSSLESS_KEYFRAME_TIMEOUT_MS = 2500
const MEMORY_SOFT_WARN_BYTES = 200 * 1024 * 1024
const MEMORY_HARD_ROTATE_BYTES = 384 * 1024 * 1024

// ============================================================================
// Pure Formatting, Naming & Negotiation Helpers (exported for unit tests)
// ============================================================================

export function sanitizeFilenamePart(name: string): string {
  const cleaned = String(name || '')
    .replace(/[\\/:*?"<>|\u0000-\u001f]+/g, '_')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/^[._]+|[._]+$/g, '')
    .slice(0, 48)
  return cleaned || 'device'
}

export function formatLocalTimestamp(date: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return (
    `${date.getFullYear()}${pad(date.getMonth() + 1)}${pad(date.getDate())}_` +
    `${pad(date.getHours())}${pad(date.getMinutes())}${pad(date.getSeconds())}`
  )
}

export function buildRecordingFilename(
  deviceName: string,
  ext: RecordingContainer,
  segmentIndex = 1,
  date: Date = new Date(),
): string {
  const safeName = sanitizeFilenamePart(deviceName)
  const ts = formatLocalTimestamp(date)
  const partSuffix = segmentIndex > 1 ? `_part${segmentIndex}` : ''
  return `远程桌面_${safeName}_${ts}${partSuffix}.${ext}`
}

export function formatRecordingDuration(ms: number): string {
  const totalSec = Math.max(0, Math.floor(ms / 1000))
  const h = Math.floor(totalSec / 3600)
  const m = Math.floor((totalSec % 3600) / 60)
  const s = totalSec % 60
  const pad = (n: number) => String(n).padStart(2, '0')
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`
}

export function formatRecordingBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  if (bytes < 1024) return `${Math.round(bytes)} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`
}

export function selectMediaRecorderMime(
  hasAudio: boolean,
  isSupportedFn?: (mime: string) => boolean,
): { mimeType: string; container: RecordingContainer } | null {
  const check =
    isSupportedFn ??
    ((m: string) =>
      typeof MediaRecorder !== 'undefined' &&
      typeof MediaRecorder.isTypeSupported === 'function' &&
      MediaRecorder.isTypeSupported(m))

  const candidates: Array<{ mimeType: string; container: RecordingContainer }> = hasAudio
    ? [
        { mimeType: 'video/mp4;codecs=avc1.640028,mp4a.40.2', container: 'mp4' },
        { mimeType: 'video/mp4;codecs=avc1.42E01E,mp4a.40.2', container: 'mp4' },
        { mimeType: 'video/mp4;codecs=avc1,mp4a.40.2', container: 'mp4' },
        { mimeType: 'video/mp4', container: 'mp4' },
        { mimeType: 'video/webm;codecs=h264,opus', container: 'webm' },
        { mimeType: 'video/webm;codecs=vp9,opus', container: 'webm' },
        { mimeType: 'video/webm;codecs=vp8,opus', container: 'webm' },
        { mimeType: 'video/webm', container: 'webm' },
      ]
    : [
        { mimeType: 'video/mp4;codecs=avc1.640028', container: 'mp4' },
        { mimeType: 'video/mp4;codecs=avc1.42E01E', container: 'mp4' },
        { mimeType: 'video/mp4;codecs=avc1', container: 'mp4' },
        { mimeType: 'video/mp4', container: 'mp4' },
        { mimeType: 'video/webm;codecs=h264', container: 'webm' },
        { mimeType: 'video/webm;codecs=vp9', container: 'webm' },
        { mimeType: 'video/webm;codecs=vp8', container: 'webm' },
        { mimeType: 'video/webm', container: 'webm' },
      ]

  for (const c of candidates) {
    try {
      if (check(c.mimeType)) return c
    } catch {
      // ignore
    }
  }
  return null
}

export function computeRecordingVideoBitrateBps(opts: {
  width: number
  height: number
  fps: number
  measuredBps?: number
}): number {
  const w = Math.max(320, opts.width || 1920)
  const h = Math.max(240, opts.height || 1080)
  const fps = Math.max(1, Math.min(60, opts.fps || 30))
  const pixels = w * h

  let baseBps: number
  if (pixels >= 3840 * 2160 * 0.85) {
    baseBps = 20_000_000
  } else if (pixels >= 2560 * 1440 * 0.85) {
    baseBps = 13_500_000
  } else if (pixels >= 1920 * 1080 * 0.85) {
    baseBps = 9_000_000
  } else {
    baseBps = 4_800_000
  }

  const fpsScale = Math.max(0.65, Math.min(1.35, Math.pow(fps / 30, 0.45)))
  let target = Math.round(baseBps * fpsScale)

  if (opts.measuredBps && Number.isFinite(opts.measuredBps) && opts.measuredBps > 0) {
    target = Math.max(target, Math.round(opts.measuredBps * 1.25))
  }
  return Math.max(2_500_000, Math.min(24_000_000, target))
}

/**
 * Only enable legacy `encodedInsertableStreams: true` on RTCPeerConnection when the
 * standard `RTCRtpScriptTransform` API is unavailable (older Chromium 86-117).
 */
export function shouldUseEncodedInsertableStreamsConfig(): boolean {
  if (typeof RTCRtpScriptTransform !== 'undefined') return false
  if (typeof RTCRtpReceiver === 'undefined') return false
  return typeof (RTCRtpReceiver.prototype as any)?.createEncodedStreams === 'function'
}

export function modeLabelFor(mode: RecordingMode, container: RecordingContainer): string {
  if (mode === 'lossless') return '无损原画 MP4'
  return container === 'mp4' ? '高清 MP4' : '高清 WebM'
}

/** Epoch-based high-resolution timestamp shared consistently across Window and Worker realms. */
function nowEpochMs(): number {
  return typeof performance !== 'undefined' && Number.isFinite(performance.timeOrigin)
    ? performance.timeOrigin + performance.now()
    : Date.now()
}

// ============================================================================
// Streaming Output Sinks (OPFS disk-backed + bounded in-memory fallback)
// ============================================================================

interface RecordingSink extends Fmp4OutputTarget {
  readonly storage: RecordingStorage
  readonly bytesWritten: number
  finish(mimeType: string, durationMs?: number, isWebm?: boolean): Promise<Blob>
  abort(): Promise<void>
}

class MemoryRecordingSink implements RecordingSink {
  readonly storage: RecordingStorage = 'memory'
  private chunks: Uint8Array[] = []
  private _bytesWritten = 0

  get bytesWritten(): number {
    return this._bytesWritten
  }

  write(chunk: Uint8Array): void {
    if (chunk.byteLength === 0) return
    this.chunks.push(chunk)
    this._bytesWritten += chunk.byteLength
  }

  patch(offset: number, data: Uint8Array): void {
    if (offset < 0 || data.byteLength === 0) return
    let remaining = data.byteLength
    let srcOff = 0
    let cursor = 0
    for (let i = 0; i < this.chunks.length && remaining > 0; i++) {
      const c = this.chunks[i]
      const end = cursor + c.byteLength
      if (offset + srcOff < end) {
        const localStart = Math.max(0, offset + srcOff - cursor)
        const copyLen = Math.min(remaining, c.byteLength - localStart)
        c.set(data.subarray(srcOff, srcOff + copyLen), localStart)
        srcOff += copyLen
        remaining -= copyLen
      }
      cursor = end
    }
  }

  async finish(mimeType: string, durationMs?: number, isWebm?: boolean): Promise<Blob> {
    const parts = this.chunks as BlobPart[]
    let blob = new Blob(parts, { type: mimeType })
    // Release chunk references immediately after constructing Blob
    this.chunks = []
    if (isWebm && durationMs && durationMs > 0 && blob.size > 0) {
      blob = await fixWebmDuration(blob, durationMs)
    }
    return blob
  }

  async abort(): Promise<void> {
    this.chunks = []
    this._bytesWritten = 0
  }
}

class OpfsRecordingSink implements RecordingSink {
  readonly storage: RecordingStorage = 'opfs'
  private _bytesWritten = 0
  private closed = false
  private finishPromise: Promise<Blob> | null = null

  constructor(
    private readonly dirHandle: any,
    private readonly fileName: string,
    private readonly fileHandle: any,
    private readonly writable: any,
  ) {}

  get bytesWritten(): number {
    return this._bytesWritten
  }

  async write(chunk: Uint8Array): Promise<void> {
    if (this.closed || chunk.byteLength === 0) return
    await this.writable.write(chunk)
    this._bytesWritten += chunk.byteLength
  }

  async patch(offset: number, data: Uint8Array): Promise<void> {
    if (this.closed || offset < 0 || data.byteLength === 0) return
    await this.writable.write({ type: 'write', position: offset, data })
  }

  finish(mimeType: string, durationMs?: number, isWebm?: boolean): Promise<Blob> {
    if (this.finishPromise) return this.finishPromise
    this.finishPromise = (async () => {
      if (!this.closed) {
        this.closed = true
        await this.writable.close()
      }
      let file: Blob = await this.fileHandle.getFile()
      if (isWebm && durationMs && durationMs > 0 && file.size > 0) {
        file = await fixWebmDuration(file, durationMs)
      } else if (file.type !== mimeType && file.size > 0) {
        file = file.slice(0, file.size, mimeType)
      }
      // Schedule cleanup of OPFS temp file well after download initiates
      setTimeout(() => {
        this.dirHandle?.removeEntry?.(this.fileName).catch?.(() => {})
      }, OPFS_DELETE_DELAY_MS)
      return file
    })()
    return this.finishPromise
  }

  async abort(): Promise<void> {
    if (!this.closed) {
      this.closed = true
      try {
        await this.writable.abort?.()
      } catch {
        try {
          await this.writable.close?.()
        } catch {
          // ignore
        }
      }
    }
    try {
      await this.dirHandle?.removeEntry?.(this.fileName)
    } catch {
      // ignore
    }
  }
}

async function sweepStaleOpfsRecordings(dirHandle: any): Promise<void> {
  try {
    if (typeof dirHandle?.entries !== 'function') return
    const now = Date.now()
    for await (const [name, handle] of dirHandle.entries()) {
      if (handle?.kind !== 'file') continue
      try {
        const f = await handle.getFile()
        if (now - f.lastModified > OPFS_STALE_MS) {
          await dirHandle.removeEntry(name)
        }
      } catch {
        // ignore individual file errors
      }
    }
  } catch {
    // ignore
  }
}

let opfsSweptOnce = false

async function createRecordingSink(): Promise<RecordingSink> {
  try {
    const storageApi = (navigator as any)?.storage
    if (typeof storageApi?.getDirectory === 'function') {
      const root = await storageApi.getDirectory()
      const dir = await root.getDirectoryHandle(OPFS_DIR_NAME, { create: true })
      if (!opfsSweptOnce) {
        opfsSweptOnce = true
        void sweepStaleOpfsRecordings(dir)
      }
      const tempName = `rec_${Date.now()}_${Math.random().toString(36).slice(2, 8)}.tmp`
      const fileHandle = await dir.getFileHandle(tempName, { create: true })
      if (typeof fileHandle.createWritable === 'function') {
        const writable = await fileHandle.createWritable()
        return new OpfsRecordingSink(dir, tempName, fileHandle, writable)
      }
    }
  } catch {
    // Fall back to bounded in-memory sink (e.g. non-HTTPS LAN, private mode, or restricted quota)
  }
  return new MemoryRecordingSink()
}

export function triggerBlobDownload(blob: Blob, filename: string): boolean {
  if (!blob || blob.size <= 0) return false
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.style.display = 'none'
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  setTimeout(() => URL.revokeObjectURL(url), BLOB_REVOKE_DELAY_MS)
  return true
}

// ============================================================================
// Codec Inspection Helper
// ============================================================================

interface NegotiatedCodecs {
  videoMime: string
  audioMime: string
}

async function inspectPeerCodecs(pc: RTCPeerConnection | null): Promise<NegotiatedCodecs> {
  const out: NegotiatedCodecs = { videoMime: '', audioMime: '' }
  if (!pc || typeof pc.getStats !== 'function') return out
  try {
    const report = await pc.getStats()
    const codecsById = new Map<string, string>()
    report.forEach((stat: any) => {
      if (stat.type === 'codec' && stat.id && stat.mimeType) {
        codecsById.set(stat.id, String(stat.mimeType))
      }
    })
    report.forEach((stat: any) => {
      if (stat.type === 'inbound-rtp' && stat.codecId) {
        const mime = codecsById.get(stat.codecId) || ''
        if (stat.kind === 'video' && mime) out.videoMime = mime
        if (stat.kind === 'audio' && mime) out.audioMime = mime
      }
    })
  } catch {
    // ignore
  }
  return out
}

// ============================================================================
// RemoteDesktopRecorder Controller
// ============================================================================

interface IncomingEncodedFrame {
  kind: 'video' | 'audio'
  data: Uint8Array
  arrivalMs: number
  rtpTimestamp?: number
  isKey: boolean
}

export class RemoteDesktopRecorder {
  private readonly callbacks: RemoteRecorderCallbacks

  // Encoded tap state (attached per PeerConnection lifetime)
  private tapWorker: Worker | null = null
  private tapVideoAttached = false
  private tapAudioAttached = false
  private legacyTapEnabled = false
  private attachedReceivers = new WeakSet<object>()

  // Active recording state
  private active = false
  private starting = false
  private sessionGen = 0
  private mode: RecordingMode = 'lossless'
  private container: RecordingContainer = 'mp4'
  private startWallMs = 0
  private segmentIndex = 1
  private segmentsSaved = 0
  private deviceName = ''
  private lastParams: StartRecordingParams | null = null

  // Lossless fMP4 session state
  private muxer: Fmp4Muxer | null = null
  private sink: RecordingSink | null = null
  private rotating = false
  private rotateInFlight: Promise<void> | null = null
  private pendingFramesDuringRotate: IncomingEncodedFrame[] = []
  private keyframeWatchdog: ReturnType<typeof setTimeout> | null = null
  private losslessHasAudio = false
  private memoryWarned = false
  private waitingKeyframeForMemoryRotate = false

  // MediaRecorder fallback session state
  private mediaRecorder: MediaRecorder | null = null
  private mrSink: RecordingSink | null = null
  private mrMimeType = 'video/webm'
  private mrWriteChain: Promise<void> = Promise.resolve()
  private mrStopPromise: Promise<void> | null = null
  private mrTrackListeners: Array<{ track: MediaStreamTrack; fn: () => void }> = []
  private mrSegmentStartMs = 0

  private telemetryTimer: ReturnType<typeof setInterval> | null = null
  private stopInFlight: Promise<void> | null = null

  constructor(callbacks: RemoteRecorderCallbacks = {}) {
    this.callbacks = callbacks
  }

  get isActive(): boolean {
    return this.active
  }

  get isTapAvailable(): boolean {
    return this.tapVideoAttached
  }

  /**
   * Attach a non-intrusive encoded frame tap to an RTCRtpReceiver inside `pc.ontrack`.
   * Safe to call on every track; silently no-ops on unsupported browsers/tests.
   */
  attachReceiver(receiver: RTCRtpReceiver | null | undefined, kind: 'video' | 'audio'): void {
    if (!receiver || this.attachedReceivers.has(receiver)) return
    this.attachedReceivers.add(receiver)

    // Path A: Standard RTCRtpScriptTransform + dedicated Worker
    if (typeof RTCRtpScriptTransform !== 'undefined' && typeof Worker !== 'undefined') {
      try {
        if (!this.tapWorker) {
          this.tapWorker = new Worker(
            new URL('../workers/webrtcTap.worker.ts', import.meta.url),
            { type: 'module' },
          )
          this.tapWorker.onmessage = (ev: MessageEvent<any>) => {
            const msg = ev.data
            if (!msg) return
            if (msg.type === 'attached') {
              if (msg.kind === 'video') this.tapVideoAttached = true
              if (msg.kind === 'audio') this.tapAudioAttached = true
            } else if (msg.type === 'frame' && msg.data instanceof ArrayBuffer) {
              this.onEncodedFrame({
                kind: msg.kind === 'audio' ? 'audio' : 'video',
                data: new Uint8Array(msg.data),
                arrivalMs: typeof msg.arrivalMs === 'number' ? msg.arrivalMs : nowEpochMs(),
                rtpTimestamp: typeof msg.rtpTimestamp === 'number' ? msg.rtpTimestamp : undefined,
                isKey: !!msg.isKey,
              })
            }
          }
          this.tapWorker.onerror = () => {
            this.tapVideoAttached = false
            this.tapAudioAttached = false
          }
        }
        ;(receiver as any).transform = new RTCRtpScriptTransform(this.tapWorker, { kind })
        if (kind === 'video') this.tapVideoAttached = true
        if (kind === 'audio') this.tapAudioAttached = true
        return
      } catch {
        // Fall through to legacy createEncodedStreams or MediaRecorder
      }
    }

    // Path B: Legacy Chromium createEncodedStreams()
    if (typeof (receiver as any).createEncodedStreams === 'function') {
      try {
        const streams = (receiver as any).createEncodedStreams()
        if (!streams?.readable || !streams?.writable) return
        if (kind === 'video') this.tapVideoAttached = true
        if (kind === 'audio') this.tapAudioAttached = true
        const transform = new TransformStream({
          transform: (encodedFrame: any, controller: TransformStreamDefaultController<any>) => {
            if (this.legacyTapEnabled && encodedFrame?.data && encodedFrame.data.byteLength > 0) {
              try {
                const copy = new Uint8Array(encodedFrame.data.byteLength)
                copy.set(new Uint8Array(encodedFrame.data))
                const meta =
                  typeof encodedFrame.getMetadata === 'function'
                    ? encodedFrame.getMetadata()
                    : undefined
                const rtpTimestamp =
                  typeof meta?.rtpTimestamp === 'number'
                    ? meta.rtpTimestamp
                    : typeof encodedFrame.timestamp === 'number'
                      ? encodedFrame.timestamp
                      : undefined
                this.onEncodedFrame({
                  kind,
                  data: copy,
                  arrivalMs: nowEpochMs(),
                  rtpTimestamp,
                  isKey: encodedFrame.type === 'key',
                })
              } catch {
                // never stall forwarding
              }
            }
            controller.enqueue(encodedFrame)
          },
        })
        streams.readable.pipeThrough(transform).pipeTo(streams.writable).catch(() => {})
      } catch {
        // Not enabled on PC or unsupported -> MediaRecorder fallback will handle recording
      }
    }
  }

  /** Reset per-PeerConnection tap state on disconnect/reconnect. */
  resetPeerTap(): void {
    this.setTapEnabled(false)
    this.tapVideoAttached = false
    this.tapAudioAttached = false
    if (this.tapWorker) {
      try {
        this.tapWorker.terminate()
      } catch {
        // ignore
      }
      this.tapWorker = null
    }
  }

  private setTapEnabled(enabled: boolean): void {
    this.legacyTapEnabled = enabled
    if (this.tapWorker) {
      try {
        this.tapWorker.postMessage({ type: 'set-tapping', enabled })
      } catch {
        // ignore
      }
    }
  }

  async start(params: StartRecordingParams): Promise<boolean> {
    if (this.active || this.starting) return false
    const { stream, pc } = params
    const liveVideoTracks = stream?.getVideoTracks?.().filter((t) => t.readyState === 'live') ?? []
    if (!stream || liveVideoTracks.length === 0) {
      this.callbacks.onNotice?.('warning', '无可用画面轨道，无法开始录制')
      return false
    }

    this.starting = true
    const gen = ++this.sessionGen
    this.rotating = false

    try {
      if (this.stopInFlight) {
        await this.stopInFlight
        if (gen !== this.sessionGen) return false
      }

      this.lastParams = params
      this.deviceName = params.deviceName || 'device'
      this.segmentIndex = 1
      this.segmentsSaved = 0
      this.startWallMs = Date.now()
      this.memoryWarned = false
      this.waitingKeyframeForMemoryRotate = false

      const liveAudioTracks = stream.getAudioTracks?.().filter((t) => t.readyState === 'live') ?? []
      const hasAudio = liveAudioTracks.length > 0
      const codecs = await inspectPeerCodecs(pc)
      if (gen !== this.sessionGen) return false

      const videoIsH264 =
        !codecs.videoMime || codecs.videoMime.toLowerCase().includes('h264')
      const audioCompatibleForFmp4 =
        !hasAudio ||
        (this.tapAudioAttached &&
          (!codecs.audioMime || codecs.audioMime.toLowerCase().includes('opus')))

      const canTryLossless = this.tapVideoAttached && videoIsH264 && audioCompatibleForFmp4

      // Ask student client to bake cursor into video during recording & emit an immediate IDR keyframe
      this.callbacks.onCursorOverlayControl?.(false)
      this.callbacks.onRequestKeyframe?.()

      if (canTryLossless) {
        try {
          const ok = await this.startLosslessSession(hasAudio, gen)
          if (!ok || gen !== this.sessionGen) return false
          this.startTelemetryLoop()
          this.callbacks.onStarted?.({
            mode: 'lossless',
            container: 'mp4',
            modeLabel: modeLabelFor('lossless', 'mp4'),
          })
          return true
        } catch {
          if (gen !== this.sessionGen) return false
          // Fall through to MediaRecorder
        }
      }

      try {
        const ok = await this.startMediaRecorderSession(params, hasAudio, gen)
        if (!ok || gen !== this.sessionGen) return false
        this.startTelemetryLoop()
        this.callbacks.onStarted?.({
          mode: 'mediarecorder',
          container: this.container,
          modeLabel: modeLabelFor('mediarecorder', this.container),
        })
        return true
      } catch (err: any) {
        if (gen === this.sessionGen) {
          this.callbacks.onCursorOverlayControl?.(true)
          this.callbacks.onNotice?.('error', '录制启动失败：' + (err?.message || String(err)))
        }
        return false
      }
    } finally {
      if (this.sessionGen === gen) {
        this.starting = false
      }
    }
  }

  private async startLosslessSession(hasAudio: boolean, gen: number): Promise<boolean> {
    const sink = await createRecordingSink()
    if (gen !== this.sessionGen) {
      await sink.abort().catch(() => {})
      return false
    }
    this.mode = 'lossless'
    this.container = 'mp4'
    this.losslessHasAudio = hasAudio
    this.rotating = false
    this.pendingFramesDuringRotate = []
    this.sink = sink
    this.muxer = this.createMuxerForSink(sink, hasAudio)
    this.active = true
    this.setTapEnabled(true)
    this.bindTrackEndedListeners(this.lastParams!.stream)

    // Watchdog: if no valid H.264 IDR with SPS/PPS arrives within 2.5s (e.g. peer actually
    // negotiated VP8 or browser didn't deliver Annex-B), smoothly fall back to MediaRecorder.
    this.clearKeyframeWatchdog()
    this.keyframeWatchdog = setTimeout(() => {
      this.keyframeWatchdog = null
      if (!this.active || this.mode !== 'lossless' || gen !== this.sessionGen) return
      if (this.muxer && !this.muxer.isInitialized) {
        void this.fallbackFromLosslessToMediaRecorder(gen)
      }
    }, LOSSLESS_KEYFRAME_TIMEOUT_MS)
    return true
  }

  private createMuxerForSink(sink: RecordingSink, hasAudio: boolean): Fmp4Muxer {
    return new Fmp4Muxer({
      target: sink,
      hasAudio,
      fragmentDurationMs: 1000,
      onConfigChange: (nextSps, nextPps) => {
        void this.rotateLosslessSegment('resolution', nextSps, nextPps)
      },
      onWriteError: (err) => {
        this.callbacks.onNotice?.(
          'error',
          '录制写入失败（可能磁盘空间不足）：' + ((err as any)?.message || String(err)),
        )
        void this.stop('error')
      },
    })
  }

  private async fallbackFromLosslessToMediaRecorder(gen: number): Promise<void> {
    if (!this.active || this.mode !== 'lossless' || !this.lastParams || gen !== this.sessionGen) return
    this.setTapEnabled(false)
    const oldSink = this.sink
    this.muxer = null
    this.sink = null
    if (oldSink) {
      await oldSink.abort().catch(() => {})
    }
    if (!this.active || this.mode !== 'lossless' || !this.lastParams || gen !== this.sessionGen) return
    const stream = this.lastParams.stream
    const hasAudio = (stream.getAudioTracks?.().filter((t) => t.readyState === 'live').length ?? 0) > 0
    try {
      const ok = await this.startMediaRecorderSession(this.lastParams, hasAudio, gen)
      if (!ok || gen !== this.sessionGen) return
      this.emitTelemetry()
      this.callbacks.onNotice?.(
        'info',
        `当前流非 H.264，已自动切换为${modeLabelFor('mediarecorder', this.container)}录制`,
      )
    } catch (err: any) {
      if (gen !== this.sessionGen) return
      this.active = false
      this.stopTelemetryLoop()
      this.unbindTrackEndedListeners()
      this.callbacks.onCursorOverlayControl?.(true)
      this.emitTelemetry()
      this.callbacks.onNotice?.('error', '录制失败：' + (err?.message || String(err)))
    }
  }

  private onEncodedFrame(frame: IncomingEncodedFrame): void {
    if (!this.active || this.mode !== 'lossless') return

    if (this.rotating) {
      // Bound buffer during brief async rotation (~5-30ms)
      if (this.pendingFramesDuringRotate.length < 180) {
        this.pendingFramesDuringRotate.push(frame)
      }
      return
    }

    const muxer = this.muxer
    const sink = this.sink
    if (!muxer || !sink) return

    if (frame.kind === 'audio') {
      muxer.addAudioFrame({
        data: frame.data,
        arrivalMs: frame.arrivalMs,
        rtpTimestamp: frame.rtpTimestamp,
      })
      return
    }

    // Check in-memory hard limit rotation on clean keyframe boundary
    if (sink.storage === 'memory') {
      if (!this.memoryWarned && sink.bytesWritten >= MEMORY_SOFT_WARN_BYTES) {
        this.memoryWarned = true
        this.callbacks.onNotice?.(
          'info',
          '录制体积较大，达到阈值后将自动分段保存，避免浏览器内存溢出',
        )
      }
      if (sink.bytesWritten >= MEMORY_HARD_ROTATE_BYTES) {
        if (frame.isKey) {
          this.waitingKeyframeForMemoryRotate = false
          this.pendingFramesDuringRotate.push(frame)
          void this.rotateLosslessSegment('memory', muxer.currentSps, muxer.currentPps)
          return
        }
        if (!this.waitingKeyframeForMemoryRotate) {
          this.waitingKeyframeForMemoryRotate = true
          this.callbacks.onRequestKeyframe?.()
        }
      }
    }

    const accepted = muxer.addVideoFrame({
      data: frame.data,
      arrivalMs: frame.arrivalMs,
      rtpTimestamp: frame.rtpTimestamp,
      isKeyHint: frame.isKey,
    })

    if (accepted && muxer.isInitialized && this.keyframeWatchdog) {
      this.clearKeyframeWatchdog()
    }

    if (!accepted) {
      // SPS changed mid-stream: queue this frame for the rotated segment
      this.pendingFramesDuringRotate.push(frame)
    }
  }

  private rotateLosslessSegment(
    trigger: 'resolution' | 'memory',
    nextSps: ParsedH264Sps | null,
    nextPps: Uint8Array | null,
  ): Promise<void> {
    if (this.rotating || !this.active || this.mode !== 'lossless') return Promise.resolve()
    this.rotating = true
    const gen = this.sessionGen

    // Detach current muxer/sink synchronously BEFORE awaiting so concurrent stop() never races them
    const prevMuxer = this.muxer
    const prevSink = this.sink
    this.muxer = null
    this.sink = null
    const completedIdx = this.segmentIndex

    let task: Promise<void> | null = null
    task = (async () => {
      try {
        if (prevMuxer && prevSink && prevMuxer.isInitialized) {
          const res = await prevMuxer.finalize(nowEpochMs())
          const blob = await prevSink.finish('video/mp4')
          if (blob.size > 0) {
            const filename = buildRecordingFilename(this.deviceName, 'mp4', completedIdx)
            triggerBlobDownload(blob, filename)
            this.segmentsSaved++
            this.callbacks.onSaved?.({
              filename,
              bytes: blob.size,
              durationMs: res.durationMs,
              segmentIndex: completedIdx,
              reason: 'rotate',
              mode: 'lossless',
              container: 'mp4',
            })
            if (gen === this.sessionGen) {
              this.callbacks.onNotice?.(
                'info',
                trigger === 'resolution'
                  ? `画面分辨率已变更，已自动保存第 ${completedIdx} 段并无缝续录`
                  : `已自动分段保存第 ${completedIdx} 段并继续录制`,
              )
            }
          }
        } else if (prevSink) {
          await prevSink.abort()
        }

        if (!this.active || gen !== this.sessionGen) return

        this.segmentIndex++
        this.memoryWarned = false
        const newSink = await createRecordingSink()
        if (!this.active || gen !== this.sessionGen) {
          await newSink.abort().catch(() => {})
          return
        }
        const newMuxer = this.createMuxerForSink(newSink, this.losslessHasAudio)
        newMuxer.seedConfig(nextSps, nextPps)
        this.sink = newSink
        this.muxer = newMuxer

        const queued = this.pendingFramesDuringRotate.splice(0)
        this.rotating = false
        for (const f of queued) {
          this.onEncodedFrame(f)
        }
        this.emitTelemetry()
      } catch (err: any) {
        if (gen === this.sessionGen) {
          this.callbacks.onNotice?.('error', '分段保存失败：' + (err?.message || String(err)))
          void this.stop('error')
        }
      } finally {
        this.rotating = false
        if (this.rotateInFlight === task) {
          this.rotateInFlight = null
        }
      }
    })()

    this.rotateInFlight = task
    return task
  }

  // --------------------------------------------------------------------------
  // Stage 1 Fallback: Enhanced MediaRecorder
  // --------------------------------------------------------------------------

  private async startMediaRecorderSession(
    params: StartRecordingParams,
    hasAudio: boolean,
    gen: number,
  ): Promise<boolean> {
    if (typeof MediaRecorder === 'undefined') {
      throw new Error('当前浏览器不支持 MediaRecorder 录制')
    }

    const negotiated = selectMediaRecorderMime(hasAudio)
    const videoBitsPerSecond = computeRecordingVideoBitrateBps({
      width: params.width,
      height: params.height,
      fps: params.fps,
      measuredBps: params.measuredBitrateBps,
    })

    const mrOptions: MediaRecorderOptions = { videoBitsPerSecond }
    if (negotiated?.mimeType) mrOptions.mimeType = negotiated.mimeType
    if (hasAudio) mrOptions.audioBitsPerSecond = 128_000

    let recorder: MediaRecorder
    let usedNegotiatedMime = false
    try {
      recorder = new MediaRecorder(params.stream, mrOptions)
      usedNegotiatedMime = !!negotiated?.mimeType
    } catch {
      // Some browsers reject explicit bitrate + codec combo; retry without mimeType
      const fallbackOpts: MediaRecorderOptions = { videoBitsPerSecond }
      if (hasAudio) fallbackOpts.audioBitsPerSecond = 128_000
      recorder = new MediaRecorder(params.stream, fallbackOpts)
      usedNegotiatedMime = false
    }

    const sink = await createRecordingSink()
    if (gen !== this.sessionGen) {
      await sink.abort().catch(() => {})
      return false
    }

    this.mode = 'mediarecorder'
    this.mrSink = sink
    this.mrWriteChain = Promise.resolve()
    this.mrSegmentStartMs = Date.now()
    this.mediaRecorder = recorder
    this.active = true
    this.bindTrackEndedListeners(params.stream)

    let resolveStop: (() => void) | null = null
    this.mrStopPromise = new Promise<void>((resolve) => {
      resolveStop = resolve
    })

    let localWriteChain: Promise<void> = Promise.resolve()
    let writeFailed = false
    recorder.ondataavailable = (e: BlobEvent) => {
      if (!e.data || e.data.size === 0 || writeFailed) return
      const blobPart = e.data
      if (!recorder.mimeType && !usedNegotiatedMime && blobPart.type && this.mediaRecorder === recorder) {
        this.mrMimeType = blobPart.type
        this.container = blobPart.type.toLowerCase().includes('mp4') ? 'mp4' : 'webm'
      }
      localWriteChain = localWriteChain
        .then(async () => {
          if (writeFailed) return
          const buf = new Uint8Array(await blobPart.arrayBuffer())
          await sink.write(buf)

          if (sink.storage === 'memory') {
            if (!this.memoryWarned && sink.bytesWritten >= MEMORY_SOFT_WARN_BYTES) {
              this.memoryWarned = true
              this.callbacks.onNotice?.(
                'info',
                '录制体积较大，达到安全上限后将自动分段保存，避免内存溢出',
              )
            }
            if (sink.bytesWritten >= MEMORY_HARD_ROTATE_BYTES && this.active && this.mediaRecorder === recorder) {
              queueMicrotask(() => {
                void this.rotateMediaRecorderSegment()
              })
            }
          }
        })
        .catch((err) => {
          if (!writeFailed) {
            writeFailed = true
            this.callbacks.onNotice?.(
              'error',
              '录制写入失败（可能磁盘空间不足）：' + ((err as any)?.message || String(err)),
            )
            void this.stop('error')
          }
        })
      this.mrWriteChain = localWriteChain
    }

    recorder.onerror = () => {
      this.callbacks.onNotice?.('error', '录制编码异常，正在保存已录制内容')
      void this.stop('error')
    }

    recorder.onstop = () => {
      resolveStop?.()
      resolveStop = null
    }

    recorder.start(1000)

    const actualMime =
      recorder.mimeType ||
      (usedNegotiatedMime ? negotiated?.mimeType : '') ||
      'video/webm'
    this.mrMimeType = actualMime
    this.container = actualMime.toLowerCase().includes('mp4') ? 'mp4' : 'webm'
    return true
  }

  private rotateMediaRecorderSegment(): Promise<void> {
    if (this.rotating || !this.active || this.mode !== 'mediarecorder' || !this.lastParams) {
      return Promise.resolve()
    }
    this.rotating = true
    const gen = this.sessionGen

    // Detach current recorder/sink synchronously BEFORE awaiting so concurrent stop() never races them
    const prevRec = this.mediaRecorder
    const prevSink = this.mrSink
    const prevStop = this.mrStopPromise
    const prevMime = this.mrMimeType
    const prevContainer = this.container
    const segDurMs = Math.max(100, Date.now() - this.mrSegmentStartMs)
    const completedIdx = this.segmentIndex
    this.mediaRecorder = null
    this.mrSink = null
    this.mrStopPromise = null

    let task: Promise<void> | null = null
    task = (async () => {
      try {
        if (prevRec && prevRec.state !== 'inactive') {
          try {
            prevRec.stop()
          } catch {
            // ignore
          }
        }
        if (prevStop) {
          await Promise.race([
            prevStop,
            new Promise<void>((r) => setTimeout(r, 3000)),
          ])
        }
        await this.mrWriteChain

        if (prevSink) {
          const blob = await prevSink.finish(prevMime, segDurMs, prevContainer === 'webm')
          if (blob.size > 0) {
            const filename = buildRecordingFilename(this.deviceName, prevContainer, completedIdx)
            triggerBlobDownload(blob, filename)
            this.segmentsSaved++
            this.callbacks.onSaved?.({
              filename,
              bytes: blob.size,
              durationMs: segDurMs,
              segmentIndex: completedIdx,
              reason: 'rotate',
              mode: 'mediarecorder',
              container: prevContainer,
            })
            if (gen === this.sessionGen) {
              this.callbacks.onNotice?.('info', `已自动分段保存第 ${completedIdx} 段并继续录制`)
            }
          }
        }

        if (!this.active || gen !== this.sessionGen || !this.lastParams) return
        this.segmentIndex++
        this.memoryWarned = false
        const hasAudio =
          (this.lastParams.stream.getAudioTracks?.().filter((t) => t.readyState === 'live').length ??
            0) > 0
        await this.startMediaRecorderSession(this.lastParams, hasAudio, gen)
      } catch (err: any) {
        if (gen === this.sessionGen) {
          this.callbacks.onNotice?.('error', '分段保存失败：' + (err?.message || String(err)))
          void this.stop('error')
        }
      } finally {
        this.rotating = false
        if (this.rotateInFlight === task) {
          this.rotateInFlight = null
        }
      }
    })()

    this.rotateInFlight = task
    return task
  }

  // --------------------------------------------------------------------------
  // Stop & Cleanup
  // --------------------------------------------------------------------------

  stop(reason: RecordingStopReason = 'user'): Promise<void> {
    const wasStarting = this.starting
    if (!this.active && !wasStarting && !this.stopInFlight) return Promise.resolve()
    this.sessionGen++
    this.starting = false
    if (this.stopInFlight) return this.stopInFlight

    this.stopInFlight = this.doStop(reason, wasStarting).finally(() => {
      this.stopInFlight = null
    })
    return this.stopInFlight
  }

  private async doStop(reason: RecordingStopReason, wasStarting: boolean): Promise<void> {
    const wasActive = this.active
    const prevMode = this.mode
    const prevContainer = this.container
    const currentIdx = this.segmentIndex
    const elapsedMs = Math.max(0, Date.now() - this.startWallMs)

    this.active = false
    this.clearKeyframeWatchdog()
    this.stopTelemetryLoop()
    this.unbindTrackEndedListeners()
    this.setTapEnabled(false)

    // Restore browser cursor overlay if connection is still alive
    if ((wasActive || wasStarting) && (reason === 'user' || reason === 'error')) {
      this.callbacks.onCursorOverlayControl?.(true)
    }

    if (this.rotateInFlight) {
      await this.rotateInFlight.catch(() => {})
    }

    if (!wasActive) {
      this.emitTelemetry()
      return
    }

    let savedAny = false
    try {
      if (prevMode === 'lossless') {
        const muxer = this.muxer
        const sink = this.sink
        this.muxer = null
        this.sink = null
        this.pendingFramesDuringRotate = []

        if (muxer && sink) {
          if (muxer.isInitialized) {
            const res = await muxer.finalize(nowEpochMs())
            const blob = await sink.finish('video/mp4')
            if (blob.size > 0) {
              const filename = buildRecordingFilename(this.deviceName, 'mp4', currentIdx)
              triggerBlobDownload(blob, filename)
              this.segmentsSaved++
              savedAny = true
              this.callbacks.onSaved?.({
                filename,
                bytes: blob.size,
                durationMs: res.durationMs || elapsedMs,
                segmentIndex: currentIdx,
                reason,
                mode: 'lossless',
                container: 'mp4',
              })
            }
          } else {
            await sink.abort()
          }
        }
      } else {
        const rec = this.mediaRecorder
        const sink = this.mrSink
        const stopPromise = this.mrStopPromise
        const mime = this.mrMimeType
        const segDurMs = Math.max(100, Date.now() - this.mrSegmentStartMs)

        this.mediaRecorder = null
        this.mrSink = null
        this.mrStopPromise = null

        if (rec && rec.state !== 'inactive') {
          try {
            rec.stop()
          } catch {
            // ignore
          }
        }
        if (stopPromise) {
          await Promise.race([
            stopPromise,
            new Promise<void>((r) => setTimeout(r, 3000)),
          ])
        }
        await this.mrWriteChain

        if (sink) {
          const blob = await sink.finish(mime, segDurMs, prevContainer === 'webm')
          if (blob.size > 0) {
            const filename = buildRecordingFilename(this.deviceName, prevContainer, currentIdx)
            triggerBlobDownload(blob, filename)
            this.segmentsSaved++
            savedAny = true
            this.callbacks.onSaved?.({
              filename,
              bytes: blob.size,
              durationMs: segDurMs,
              segmentIndex: currentIdx,
              reason,
              mode: 'mediarecorder',
              container: prevContainer,
            })
          }
        }
      }
    } catch (err: any) {
      if (reason !== 'unmount') {
        this.callbacks.onNotice?.('error', '保存录制文件失败：' + (err?.message || String(err)))
      }
    } finally {
      this.emitTelemetry()
    }

    if (!savedAny && this.segmentsSaved === 0 && reason === 'user') {
      this.callbacks.onNotice?.('warning', '录制时长过短或尚未收到关键帧，未生成视频文件')
    }
  }

  private bindTrackEndedListeners(stream: MediaStream): void {
    this.unbindTrackEndedListeners()
    const videoTracks = stream.getVideoTracks?.() ?? []
    for (const track of videoTracks) {
      const fn = () => {
        if (this.active) {
          void this.stop('disconnect')
        }
      }
      track.addEventListener?.('ended', fn)
      this.mrTrackListeners.push({ track, fn })
    }
  }

  private unbindTrackEndedListeners(): void {
    for (const { track, fn } of this.mrTrackListeners) {
      try {
        track.removeEventListener?.('ended', fn)
      } catch {
        // ignore
      }
    }
    this.mrTrackListeners = []
  }

  private clearKeyframeWatchdog(): void {
    if (this.keyframeWatchdog) {
      clearTimeout(this.keyframeWatchdog)
      this.keyframeWatchdog = null
    }
  }

  private currentBytes(): number {
    if (this.mode === 'lossless') return this.sink?.bytesWritten ?? 0
    return this.mrSink?.bytesWritten ?? 0
  }

  private currentStorage(): RecordingStorage {
    if (this.mode === 'lossless') return this.sink?.storage ?? 'memory'
    return this.mrSink?.storage ?? 'memory'
  }

  private emitTelemetry(): void {
    this.callbacks.onStateChange?.({
      active: this.active,
      mode: this.mode,
      container: this.container,
      storage: this.currentStorage(),
      modeLabel: this.active ? modeLabelFor(this.mode, this.container) : '',
      elapsedMs: this.active ? Math.max(0, Date.now() - this.startWallMs) : 0,
      bytes: this.active ? this.currentBytes() : 0,
      segmentsSaved: this.segmentsSaved,
    })
  }

  private startTelemetryLoop(): void {
    this.stopTelemetryLoop()
    this.emitTelemetry()
    this.telemetryTimer = setInterval(() => {
      if (!this.active) {
        this.stopTelemetryLoop()
        return
      }
      this.emitTelemetry()
    }, 500)
  }

  private stopTelemetryLoop(): void {
    if (this.telemetryTimer) {
      clearInterval(this.telemetryTimer)
      this.telemetryTimer = null
    }
  }

  dispose(): void {
    void this.stop('unmount')
    this.resetPeerTap()
  }
}

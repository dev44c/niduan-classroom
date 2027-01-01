export type BroadcastEncoderMode = 'auto' | 'hardware' | 'software'

export interface CompatDemand {
  compat_required: boolean
  compat_fps: number
  compat_quality: number
}

export interface CompatDemandChange {
  requiredChanged: boolean
  profileChanged: boolean
}

export interface SourceStreamPlan {
  primary: boolean
  compat: boolean
}

export function acceptsCompatControlMessage(
  message: { session_id?: unknown } | null | undefined,
  activeSessionId: string,
  isCurrentSource: boolean,
): boolean {
  return !!isCurrentSource
    && !!activeSessionId
    && !!message
    && message.session_id === activeSessionId
}

export function routeBroadcastKeyframeRequest(
  message: { session_id?: unknown, reason?: unknown } | null | undefined,
  activeSessionId: string,
  isCurrentSource: boolean,
  requestKeyframeNow: (reason: string) => void,
): boolean {
  if (!acceptsCompatControlMessage(message, activeSessionId, isCurrentSource)) return false
  requestKeyframeNow(String(message?.reason || ''))
  return true
}

export function shouldCaptureAtFps(
  nowMs: number,
  lastCaptureMs: number,
  targetFps: number,
): boolean {
  const fps = Math.max(1, Number(targetFps) || 1)
  const interval = 1000 / fps
  // Allow minor OS/capture cadence jitter so a track running at the requested
  // fps (e.g. ~990ms intervals at 1fps) does not beat-alias down to half rate.
  const jitterAllowance = Math.min(50, interval * 0.15)
  return nowMs - lastCaptureMs >= Math.max(0, interval - jitterAllowance)
}

export function shouldEmitStaticRefresh(
  nowMs: number,
  lastFrameSentMs: number,
  targetFps: number,
  reason = '',
): boolean {
  const fps = Math.max(1, Number(targetFps) || 1)
  const interval = 1000 / fps
  const elapsed = nowMs - lastFrameSentMs
  if (reason === 'periodic_refresh') {
    return elapsed >= Math.max(1500, interval * 1.5)
  }
  return elapsed >= Math.max(300, interval * 0.75)
}

export interface ClonableVideoFrame {
  displayWidth?: number
  displayHeight?: number
  codedWidth?: number
  codedHeight?: number
  clone?: () => ClonableVideoFrame
  close: () => void
}

export interface SnapshotSurface {
  width: number
  height: number
  getContext: (contextId: '2d') => {
    drawImage: (source: any, dx: number, dy: number, dw: number, dh: number) => void
  } | null
}

export interface StaticFrameSnapshotDeps {
  createSurface?: () => SnapshotSurface | null
  idleMaterializeMs?: number
  setTimeout?: (callback: () => void, delayMs: number) => unknown
  clearTimeout?: (timer: unknown) => void
}

/**
 * Keeps the most recent live VideoFrame available for static-screen refresh
 * without pinning a capture-pool buffer indefinitely or depending on hidden
 * <video> playback in background tabs.
 */
export class StaticFrameSnapshot {
  private pending: ClonableVideoFrame | null = null
  private pendingMaxDims: { width: number, height: number } | null = null
  private idleTimer: unknown = null
  private surface: SnapshotSurface | null = null
  private hasMaterialized = false
  private readonly idleMaterializeMs: number
  private readonly createSurface: () => SnapshotSurface | null
  private readonly setTimer: (callback: () => void, delayMs: number) => unknown
  private readonly clearTimer: (timer: unknown) => void

  constructor(deps: StaticFrameSnapshotDeps = {}) {
    this.idleMaterializeMs = Math.max(0, deps.idleMaterializeMs ?? 300)
    this.createSurface = deps.createSurface ?? (() => {
      if (typeof document === 'undefined') return null
      return document.createElement('canvas') as unknown as SnapshotSurface
    })
    this.setTimer = deps.setTimeout
      ?? ((callback, delayMs) => globalThis.setTimeout(callback, delayMs))
    this.clearTimer = deps.clearTimeout
      ?? (timer => globalThis.clearTimeout(timer as ReturnType<typeof setTimeout>))
  }

  capture(frame: ClonableVideoFrame, maxDims: { width: number, height: number }): boolean {
    if (!frame || typeof frame.clone !== 'function') return false
    let cloned: ClonableVideoFrame
    try {
      cloned = frame.clone()
    } catch {
      return false
    }
    this.releasePending()
    this.pending = cloned
    this.pendingMaxDims = { width: maxDims.width, height: maxDims.height }
    this.cancelIdleTimer()
    this.idleTimer = this.setTimer(() => {
      this.idleTimer = null
      this.materialize()
    }, this.idleMaterializeMs)
    return true
  }

  getSource(): { source: SnapshotSurface, width: number, height: number } | null {
    if (this.pending) this.materialize()
    if (!this.hasMaterialized || !this.surface || !this.surface.width || !this.surface.height) {
      return null
    }
    return {
      source: this.surface,
      width: this.surface.width,
      height: this.surface.height,
    }
  }

  materialize(): boolean {
    this.cancelIdleTimer()
    const frame = this.pending
    const maxDims = this.pendingMaxDims
    this.pending = null
    this.pendingMaxDims = null
    if (!frame) return this.hasMaterialized
    try {
      const srcW = frame.displayWidth || frame.codedWidth || 0
      const srcH = frame.displayHeight || frame.codedHeight || 0
      if (!srcW || !srcH) return false
      const ratio = maxDims
        ? Math.min(maxDims.width / srcW, maxDims.height / srcH, 1)
        : 1
      const targetW = Math.max(2, Math.round(srcW * ratio))
      const targetH = Math.max(2, Math.round(srcH * ratio))
      if (!this.surface) this.surface = this.createSurface()
      if (!this.surface) return false
      if (this.surface.width !== targetW || this.surface.height !== targetH) {
        this.surface.width = targetW
        this.surface.height = targetH
      }
      const ctx = this.surface.getContext('2d')
      if (!ctx) return false
      ctx.drawImage(frame, 0, 0, targetW, targetH)
      this.hasMaterialized = true
      return true
    } catch {
      return false
    } finally {
      try { frame.close() } catch { /* ignore */ }
    }
  }

  clear(): void {
    this.cancelIdleTimer()
    this.releasePending()
    this.hasMaterialized = false
    this.surface = null
  }

  private releasePending(): void {
    const old = this.pending
    this.pending = null
    this.pendingMaxDims = null
    if (old) {
      try { old.close() } catch { /* ignore */ }
    }
  }

  private cancelIdleTimer(): void {
    if (this.idleTimer !== null) {
      this.clearTimer(this.idleTimer)
      this.idleTimer = null
    }
  }
}

export function requestSourceKeyframes(
  state: { hasPrimary: boolean, hasSoftwareCompat: boolean },
  actions: {
    requestPrimary: () => void
    resetSoftwareCompat: () => void
    resetDemandedCompat: () => void
  },
): void {
  if (state.hasPrimary) actions.requestPrimary()
  if (state.hasSoftwareCompat) actions.resetSoftwareCompat()
  actions.resetDemandedCompat()
}

export function decideCompatPayload(
  full: boolean,
  truncated: boolean,
): { emit: boolean, forceFull: boolean } {
  if (full && truncated) return { emit: false, forceFull: true }
  return { emit: true, forceFull: truncated }
}

export function consumeCompatBitmap<T>(
  bitmap: { close(): void },
  consume: () => T,
): T {
  try {
    return consume()
  } finally {
    try { bitmap.close() } catch { /* ignore */ }
  }
}

export const COMPAT_WORKER_STOP_DEBOUNCE_MS = 300

export const COMPAT_WORKER_CONFIG = Object.freeze({
  streamId: 'compat' as const,
  // 8x8 required up to 64 sequential OffscreenCanvas JPEG encodes for one
  // fully changing 1080p frame.  Complex scenes then spent seconds inside the
  // worker while simple scenes appeared smooth.  4x4 keeps differential
  // updates while bounding a worst-case frame to 16 encode jobs.
  gridX: 4,
  gridY: 4,
  hashStride: 16,
  keyframeEvery: 60,
})

export interface CompatWorkerContext {
  token: number
  sessionId: string
}

interface CompatWorkerPort {
  onmessage: ((event: MessageEvent) => void) | null
  postMessage(message: any, transfer?: Transferable[]): void
  terminate(): void
}

interface CompatWorkerLifecycleDeps {
  createWorker: () => CompatWorkerPort
  accepts: (token: number, sessionId: string) => boolean
  onMessage: (message: any, context: CompatWorkerContext) => void
  setTimeout?: (callback: () => void, delayMs: number) => unknown
  clearTimeout?: (timer: unknown) => void
}

export interface CompatWorkerPayload {
  type: 'payload'
  streamId: 'compat'
  full: boolean
  width: number
  height: number
  grid: [number, number]
  tiles: Array<{ i: number, buf: ArrayBuffer }>
}

export function buildCompatBcfrParts(
  message: CompatWorkerPayload,
  sessionId: string,
  timestamp: number,
): { header: Record<string, unknown>, payload: Uint8Array } {
  let total = 0
  for (const tile of message.tiles) total += tile.buf.byteLength
  const payload = new Uint8Array(total)
  const tiles: Array<{ i: number, len: number }> = []
  let offset = 0
  for (const tile of message.tiles) {
    payload.set(new Uint8Array(tile.buf), offset)
    tiles.push({ i: tile.i, len: tile.buf.byteLength })
    offset += tile.buf.byteLength
  }
  return {
    header: {
      type: 'broadcast_frame',
      stream_id: 'compat',
      codec: 'mjpeg_tiles',
      session_id: sessionId,
      key: !!message.full,
      full: !!message.full,
      w: message.width,
      h: message.height,
      grid: message.grid,
      tiles,
      ts: timestamp,
    },
    payload,
  }
}

export class LatestCompatFrameSlot<T extends { bitmap: { close(): void } }> {
  private pending: T | null = null

  offer(frame: T): void {
    const superseded = this.pending
    this.pending = frame
    if (superseded) {
      try { superseded.bitmap.close() } catch { /* ignore */ }
    }
  }

  take(): T | null {
    const frame = this.pending
    this.pending = null
    return frame
  }

  clear(): void {
    const frame = this.take()
    if (frame) {
      try { frame.bitmap.close() } catch { /* ignore */ }
    }
  }
}

export function sourceStreamsForEncoderMode(
  mode: BroadcastEncoderMode,
  compatRequired: boolean,
): SourceStreamPlan {
  if (mode === 'software') return { primary: false, compat: true }
  return { primary: true, compat: compatRequired }
}

export class CompatStreamController {
  private required = false
  private fps = 1
  private quality = 20
  private lastCaptureMs = Number.NEGATIVE_INFINITY
  private forceNextCapture = false

  updateDemand(demand: CompatDemand): CompatDemandChange {
    const required = !!demand.compat_required
    const fps = Math.max(1, Math.min(60, Number(demand.compat_fps) || 1))
    const quality = Math.max(20, Math.min(90, Number(demand.compat_quality) || 20))
    const requiredChanged = required !== this.required
    const profileChanged = fps !== this.fps || quality !== this.quality

    this.required = required
    this.fps = fps
    this.quality = quality
    if (required && requiredChanged) this.resetKeyframe()
    if (!required) this.forceNextCapture = false

    return { requiredChanged, profileChanged }
  }

  shouldCapture(now: number): boolean {
    if (!this.required) return false
    if (!this.forceNextCapture && !shouldCaptureAtFps(now, this.lastCaptureMs, this.fps)) {
      return false
    }
    this.forceNextCapture = false
    this.lastCaptureMs = now
    return true
  }

  resetKeyframe(): void {
    this.forceNextCapture = true
  }
}

export class CompatWorkerLifecycle {
  private worker: CompatWorkerPort | null = null
  private context: CompatWorkerContext | null = null
  private quality: number | null = null
  private enabled = false
  private stopTimer: unknown = null
  private readonly setTimer: (callback: () => void, delayMs: number) => unknown
  private readonly clearTimer: (timer: unknown) => void

  constructor(private readonly deps: CompatWorkerLifecycleDeps) {
    this.setTimer = deps.setTimeout
      ?? ((callback, delayMs) => globalThis.setTimeout(callback, delayMs))
    this.clearTimer = deps.clearTimeout
      ?? (timer => globalThis.clearTimeout(timer as ReturnType<typeof setTimeout>))
  }

  update(enabled: boolean, demand: CompatDemand, context: CompatWorkerContext): void {
    const wasEnabled = this.enabled
    this.enabled = enabled
    if (!enabled) {
      this.scheduleStop()
      return
    }

    this.cancelScheduledStop()
    const contextChanged = !this.sameContext(context)
    if (!this.worker || contextChanged) {
      this.stopNow()
      this.enabled = true
      this.createWorker(demand.compat_quality, context)
      return
    }

    if (!wasEnabled) this.worker.postMessage({ type: 'reset' })
    if (this.quality !== demand.compat_quality) {
      this.quality = demand.compat_quality
      this.worker.postMessage({ type: 'config', quality: demand.compat_quality })
    }
  }

  resetKeyframe(context: CompatWorkerContext): void {
    if (!this.enabled || !this.worker || !this.sameContext(context)) return
    this.worker.postMessage({ type: 'reset' })
  }

  postFrame(
    bitmap: ImageBitmap,
    width: number,
    height: number,
    ts: number,
    context: CompatWorkerContext,
  ): boolean {
    if (
      !this.enabled
      || !this.worker
      || !this.sameContext(context)
      || !this.deps.accepts(context.token, context.sessionId)
    ) return false
    this.worker.postMessage(
      { type: 'frame', bitmap, width, height, ts },
      [bitmap],
    )
    return true
  }

  close(): void {
    this.enabled = false
    this.stopNow()
  }

  private createWorker(quality: number, context: CompatWorkerContext): void {
    const worker = this.deps.createWorker()
    const captured = { ...context }
    this.worker = worker
    this.context = captured
    this.quality = quality
    worker.onmessage = event => {
      if (this.worker !== worker) return
      if (!this.enabled) return
      if (!this.deps.accepts(captured.token, captured.sessionId)) return
      this.deps.onMessage(event.data, captured)
    }
    worker.postMessage({
      type: 'init',
      config: { ...COMPAT_WORKER_CONFIG, quality },
    })
  }

  private scheduleStop(): void {
    if (!this.worker || this.stopTimer !== null) return
    this.stopTimer = this.setTimer(() => {
      this.stopTimer = null
      if (!this.enabled) this.stopNow()
    }, COMPAT_WORKER_STOP_DEBOUNCE_MS)
  }

  private cancelScheduledStop(): void {
    if (this.stopTimer === null) return
    this.clearTimer(this.stopTimer)
    this.stopTimer = null
  }

  private stopNow(): void {
    this.cancelScheduledStop()
    const worker = this.worker
    this.worker = null
    this.context = null
    this.quality = null
    if (worker) {
      worker.onmessage = null
      worker.terminate()
    }
  }

  private sameContext(context: CompatWorkerContext): boolean {
    return !!this.context
      && this.context.token === context.token
      && this.context.sessionId === context.sessionId
  }
}

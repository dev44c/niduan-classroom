/**
 * 屏幕广播采集 Worker
 * ===================
 * 主线程把每帧的 ImageBitmap (transferable) post 过来，Worker 在 OffscreenCanvas
 * 上完成 tile hash 计算 + 变化 tile 的 JPEG 编码，然后把最终 payload 回传给主线程。
 *
 * 主线程零编码 → 即使 1080p 高 FPS 也不会卡 UI。
 *
 * 协议：
 *   主 → Worker:
 *     { type: 'init', config: { streamId, gridX, gridY, hashStride, keyframeEvery, quality } }
 *     { type: 'frame', bitmap: ImageBitmap, width, height, ts } [transfer: bitmap]
 *     { type: 'config', quality?, keyframeEvery? }
 *   Worker → 主:
 *     { type: 'payload', frame_v2: true, full, seq, width, height, grid:[gx,gy], tiles:[{i,buf}], ts }
 *       (tiles[].buf 为 ArrayBuffer, 随 postMessage transfer 零拷贝转移给主线程)
 *     { type: 'skip', reason: 'no-change', ts }
 */

import {
  LatestCompatFrameSlot,
  consumeCompatBitmap,
  decideCompatPayload,
} from './screenbroadcast.compat'

interface InitConfig {
  streamId: 'compat'
  gridX: number
  gridY: number
  hashStride: number
  keyframeEvery: number
  quality: number
}

let cfg: InitConfig = {
  streamId: 'compat',
  gridX: 4,
  gridY: 4,
  hashStride: 16,
  keyframeEvery: 60,
  quality: 60,
}

let frameSeq = 0
let framesSinceKey = 0
let tileHashes: Uint32Array | null = null

let baseCanvas: OffscreenCanvas | null = null
let baseCtx: OffscreenCanvasRenderingContext2D | null = null
let tileCanvas: OffscreenCanvas | null = null
let tileCtx: OffscreenCanvasRenderingContext2D | null = null
let resetGeneration = 0
let processingFrame = false

interface PendingFrame {
  bitmap: ImageBitmap
  width: number
  height: number
  ts: number
}

const pendingFrames = new LatestCompatFrameSlot<PendingFrame>()

function _hashTile(imgData: ImageData): number {
  const data = imgData.data
  let h = 0x811c9dc5 >>> 0
  const stride = cfg.hashStride * 4
  for (let i = 0; i < data.length; i += stride) {
    h ^= data[i]
    h = Math.imul(h, 16777619) >>> 0
    h ^= data[i + 1]
    h = Math.imul(h, 16777619) >>> 0
    h ^= data[i + 2]
    h = Math.imul(h, 16777619) >>> 0
  }
  return h >>> 0
}

async function _processFrame(
  bitmap: ImageBitmap,
  width: number,
  height: number,
  ts: number,
  capturedResetGeneration: number,
) {
  const ready = consumeCompatBitmap(bitmap, () => {
    if (!baseCanvas || baseCanvas.width !== width || baseCanvas.height !== height) {
      baseCanvas = new OffscreenCanvas(width, height)
      baseCtx = baseCanvas.getContext('2d', { willReadFrequently: true })
      tileHashes = null
    }
    if (!tileCanvas) {
      tileCanvas = new OffscreenCanvas(64, 64)
      tileCtx = tileCanvas.getContext('2d', { willReadFrequently: true })
    }
    if (!baseCtx || !tileCtx) return false
    baseCtx.drawImage(bitmap, 0, 0)
    return true
  })
  if (!ready || !baseCtx || !tileCtx || !baseCanvas || !tileCanvas) return

  const tileW = Math.floor(width / cfg.gridX)
  const tileH = Math.floor(height / cfg.gridY)
  if (tileW <= 0 || tileH <= 0) return

  const total = cfg.gridX * cfg.gridY
  const isKeyframe = tileHashes === null || framesSinceKey >= cfg.keyframeEvery
  if (tileHashes === null || tileHashes.length !== total) {
    tileHashes = new Uint32Array(total)
  }

  const changed: number[] = []
  for (let row = 0; row < cfg.gridY; row++) {
    for (let col = 0; col < cfg.gridX; col++) {
      const idx = row * cfg.gridX + col
      const x = col * tileW
      const y = row * tileH
      const w = (col === cfg.gridX - 1) ? (width - x) : tileW
      const h = (row === cfg.gridY - 1) ? (height - y) : tileH
      const imgData = baseCtx.getImageData(x, y, w, h)
      const hash = _hashTile(imgData)
      if (isKeyframe || tileHashes[idx] !== hash) {
        tileHashes[idx] = hash
        changed.push(idx)
      }
    }
  }

  if (changed.length === 0 && !isKeyframe) {
    ;(self as any).postMessage({ type: 'skip', reason: 'no-change', ts })
    return
  }

  const tilesPayload: { i: number, buf: ArrayBuffer }[] = []
  let totalBytes = 0
  const q = cfg.quality / 100
  let truncated = false

  for (const idx of changed) {
    const col = idx % cfg.gridX
    const row = Math.floor(idx / cfg.gridX)
    const x = col * tileW
    const y = row * tileH
    const w = (col === cfg.gridX - 1) ? (width - x) : tileW
    const h = (row === cfg.gridY - 1) ? (height - y) : tileH

    if (tileCanvas.width !== w || tileCanvas.height !== h) {
      tileCanvas.width = w
      tileCanvas.height = h
    }
    tileCtx.drawImage(baseCanvas, x, y, w, h, 0, 0, w, h)

    const blob = await tileCanvas.convertToBlob({ type: 'image/jpeg', quality: q })
    const buf = await blob.arrayBuffer()
    if (capturedResetGeneration !== resetGeneration) {
      tileHashes = null
      framesSinceKey = 0
      return
    }
    totalBytes += buf.byteLength
    tilesPayload.push({ i: idx, buf })
    if (totalBytes > 1_000_000) {
      truncated = true
      break
    }
  }

  const payloadDecision = decideCompatPayload(isKeyframe, truncated)
  if (!payloadDecision.emit) {
    tileHashes = null
    framesSinceKey = 0
    return
  }

  frameSeq++
  if (isKeyframe) {
    framesSinceKey = 0
  } else if (payloadDecision.forceFull) {
    // 部分 tile 因 payload 上限被截掉, 下一帧立即发关键帧补全画面;
    // 不再"等下个周期 keyframe", 否则最坏 keyframeEvery 帧才修复
    framesSinceKey = cfg.keyframeEvery
  } else {
    framesSinceKey += 1
  }

  ;(self as any).postMessage({
    type: 'payload',
    streamId: cfg.streamId,
    frame_v2: true,
    full: isKeyframe,
    seq: frameSeq,
    width,
    height,
    grid: [cfg.gridX, cfg.gridY],
    tiles: tilesPayload,
    ts,
  }, tilesPayload.map(t => t.buf))
}

async function _drainFrames(first: PendingFrame) {
  if (processingFrame) {
    pendingFrames.offer(first)
    return
  }
  processingFrame = true
  let frame: PendingFrame | null = first
  try {
    while (frame) {
      try {
        await _processFrame(
          frame.bitmap, frame.width, frame.height, frame.ts, resetGeneration,
        )
      } catch (e) {
        ;(self as any).postMessage({ type: 'error', message: String(e) })
      }
      frame = pendingFrames.take()
    }
  } finally {
    processingFrame = false
  }
}

self.onmessage = async (ev: MessageEvent) => {
  const m = ev.data
  if (!m || !m.type) return
  if (m.type === 'init') {
    cfg = { ...cfg, ...(m.config || {}) }
    frameSeq = 0
    framesSinceKey = 0
    tileHashes = null
    resetGeneration++
    pendingFrames.clear()
  } else if (m.type === 'config') {
    if (typeof m.quality === 'number') cfg.quality = m.quality
    if (typeof m.keyframeEvery === 'number') cfg.keyframeEvery = m.keyframeEvery
    if (m.streamId === 'compat') cfg.streamId = m.streamId
  } else if (m.type === 'frame') {
    void _drainFrames({ bitmap: m.bitmap, width: m.width, height: m.height, ts: m.ts })
  } else if (m.type === 'reset') {
    frameSeq = 0
    framesSinceKey = 0
    tileHashes = null
    resetGeneration++
  }
}

export {} // module worker

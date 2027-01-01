/**
 * Offscreen whiteboard snapshot renderer for AI visual self-inspection.
 * Renders background, pattern, static images, active live streams, and Z-sorted ink,
 * framed over the standard [0, 1000] x [0, 600] viewport (expanded if content extends outside)
 * with subtle coordinate ruler ticks so vision-capable models can read exact coordinates.
 */
import type { BoardPage } from '../document'
import type { LiveStreamItem } from './liveStream'
import {
  imageBounds,
  renderBackground,
  renderShape,
  renderStroke,
  renderText,
  shapeBounds,
  sortInkItems,
  strokeBounds,
  textBounds,
  THEMES,
  type BBox,
  type Camera,
} from './render'

export interface AiSnapshotOptions {
  withRuler?: boolean
  maxWidth?: number
  maxHeight?: number
}

function canvasToBlob(canvas: HTMLCanvasElement, mime: string, quality: number): Promise<Blob | null> {
  return new Promise(resolve => {
    if (typeof canvas.toBlob !== 'function') {
      resolve(null)
      return
    }
    try {
      canvas.toBlob(blob => resolve(blob), mime, quality)
    } catch {
      resolve(null)
    }
  })
}

export async function renderAiBoardSnapshot(
  page: Required<BoardPage>,
  visibleLiveStreams: LiveStreamItem[],
  getImage: (src: string) => HTMLImageElement | null,
  options: AiSnapshotOptions = {},
): Promise<Blob | null> {
  const withRuler = options.withRuler !== false
  const maxW = options.maxWidth ?? 1200
  const maxH = options.maxHeight ?? 760

  // Start with standard [0, 1000] x [0, 600] viewport, expand if content extends beyond it
  let minX = 0
  let minY = 0
  let maxX = 1000
  let maxY = 600

  const grow = (b: BBox) => {
    if (b.x < minX) minX = b.x
    if (b.y < minY) minY = b.y
    if (b.x + b.w > maxX) maxX = b.x + b.w
    if (b.y + b.h > maxY) maxY = b.y + b.h
  }

  for (const im of page.images) grow(imageBounds(im))
  for (const ls of visibleLiveStreams) grow({ x: ls.x, y: ls.y, w: ls.w, h: ls.h })
  for (const sh of page.shapes) grow(shapeBounds(sh))
  for (const st of page.strokes) if (st.tool !== 'eraser') grow(strokeBounds(st))
  for (const tx of page.texts) grow(textBounds(tx, null))

  // Cap extreme off-canvas outliers so the main drawing stays crisp
  minX = Math.max(-400, Math.floor(minX / 20) * 20)
  minY = Math.max(-300, Math.floor(minY / 20) * 20)
  maxX = Math.min(1800, Math.ceil(maxX / 20) * 20)
  maxY = Math.min(1200, Math.ceil(maxY / 20) * 20)

  const worldW = Math.max(200, maxX - minX)
  const worldH = Math.max(150, maxY - minY)
  const rulerTop = withRuler ? 22 : 0
  const rulerLeft = withRuler ? 32 : 0

  const availW = maxW - rulerLeft
  const availH = maxH - rulerTop
  const zoom = Math.min(availW / worldW, availH / worldH, 1.2)
  const drawW = Math.max(160, Math.round(worldW * zoom))
  const drawH = Math.max(120, Math.round(worldH * zoom))

  const canvas = document.createElement('canvas')
  canvas.width = drawW + rulerLeft
  canvas.height = drawH + rulerTop
  const ctx = canvas.getContext('2d')
  if (!ctx) return null

  const theme = THEMES[page.theme] || THEMES.blackboard
  const cam: Camera = {
    x: minX + worldW / 2,
    y: minY + worldH / 2,
    zoom,
  }

  // Board region (shifted by rulerLeft, rulerTop)
  ctx.save()
  ctx.translate(rulerLeft, rulerTop)
  ctx.beginPath()
  ctx.rect(0, 0, drawW, drawH)
  ctx.clip()

  renderBackground(ctx, drawW, drawH, page.theme, page.pattern, cam)

  ctx.save()
  ctx.translate(drawW / 2, drawH / 2)
  ctx.scale(zoom, zoom)
  ctx.translate(-cam.x, -cam.y)

  for (const im of page.images) {
    const img = getImage(im.src)
    if (img && img.complete && img.naturalWidth) {
      ctx.save()
      if (typeof im.opacity === 'number' && im.opacity < 1) ctx.globalAlpha *= im.opacity
      ctx.drawImage(img, im.x, im.y, im.w, im.h)
      ctx.restore()
    }
  }

  for (const ls of visibleLiveStreams) {
    const src = ls.paused && ls.frozenCanvas ? ls.frozenCanvas : ls.videoEl
    const ready = src instanceof HTMLVideoElement ? src.readyState >= 2 && src.videoWidth > 0 : src.width > 0
    if (ready) {
      ctx.save()
      if (ls.opacity < 1) ctx.globalAlpha *= ls.opacity
      ctx.drawImage(src, ls.x, ls.y, ls.w, ls.h)
      ctx.restore()
    }
  }

  // Render ink layer onto a temporary canvas so pixel eraser strokes never punch through background/images
  const inkCanvas = document.createElement('canvas')
  inkCanvas.width = drawW
  inkCanvas.height = drawH
  const ictx = inkCanvas.getContext('2d')
  if (ictx) {
    ictx.save()
    ictx.translate(drawW / 2, drawH / 2)
    ictx.scale(zoom, zoom)
    ictx.translate(-cam.x, -cam.y)
    for (const entry of sortInkItems(page)) {
      if (entry.kind === 'shape') renderShape(ictx, entry.item, false)
      else if (entry.kind === 'stroke') renderStroke(ictx, entry.item, false)
      else if (entry.kind === 'text') renderText(ictx, entry.item, false)
    }
    ictx.restore()
    ctx.restore()
    ctx.drawImage(inkCanvas, 0, 0)
  } else {
    for (const entry of sortInkItems(page)) {
      if (entry.kind === 'shape') renderShape(ctx, entry.item, false)
      else if (entry.kind === 'stroke' && entry.item.tool !== 'eraser') renderStroke(ctx, entry.item, false)
      else if (entry.kind === 'text') renderText(ctx, entry.item, false)
    }
    ctx.restore()
  }
  ctx.restore()

  // Subtle coordinate ruler margins along top & left so vision models measure exact world coords
  if (withRuler) {
    const barBg = theme.dark ? '#11181c' : '#e2e8f0'
    const barFg = theme.dark ? '#cbd5e1' : '#334155'
    const tickColor = theme.dark ? 'rgba(203,213,225,0.45)' : 'rgba(51,65,85,0.45)'

    ctx.fillStyle = barBg
    ctx.fillRect(0, 0, canvas.width, rulerTop)
    ctx.fillRect(0, 0, rulerLeft, canvas.height)

    ctx.strokeStyle = tickColor
    ctx.fillStyle = barFg
    ctx.lineWidth = 1
    ctx.font = '10px monospace'

    const step = worldW > 1200 ? 200 : 100
    const startX = Math.ceil(minX / step) * step
    ctx.textAlign = 'center'
    ctx.textBaseline = 'top'
    for (let wx = startX; wx <= maxX; wx += step) {
      const sx = rulerLeft + (wx - minX) * zoom
      ctx.beginPath()
      ctx.moveTo(sx, rulerTop - 5)
      ctx.lineTo(sx, rulerTop)
      ctx.stroke()
      if (sx > rulerLeft + 14 && sx < canvas.width - 14) {
        ctx.fillText(String(wx), sx, 4)
      }
    }

    const startY = Math.ceil(minY / step) * step
    ctx.textAlign = 'right'
    ctx.textBaseline = 'middle'
    for (let wy = startY; wy <= maxY; wy += step) {
      const sy = rulerTop + (wy - minY) * zoom
      ctx.beginPath()
      ctx.moveTo(rulerLeft - 5, sy)
      ctx.lineTo(rulerLeft, sy)
      ctx.stroke()
      if (sy > rulerTop + 8 && sy < canvas.height - 8) {
        ctx.fillText(String(wy), rulerLeft - 6, sy)
      }
    }
  }

  let blob = await canvasToBlob(canvas, 'image/jpeg', 0.88)
  if (!blob) blob = await canvasToBlob(canvas, 'image/png', 0.92)
  return blob
}

import type {
  BoardPage,
  BoardPattern,
  BoardTheme,
  BrushKind,
  ImageItem,
  Point,
  ShapeItem,
  ShapeKind,
  Stroke,
  TextItem,
} from '../document'
import { computeSvgPathBounds, traceSvgPath } from './svgPath'

export type Camera = { x: number; y: number; zoom: number }
export type BBox = { x: number; y: number; w: number; h: number }
export type LaserPoint = { x: number; y: number; t: number; brk?: boolean }
export type InkLayerItem =
  | { kind: 'shape'; item: ShapeItem; z: number; seq: number }
  | { kind: 'stroke'; item: Stroke; z: number; seq: number }
  | { kind: 'text'; item: TextItem; z: number; seq: number }

export const THEMES: Record<
  BoardTheme,
  { name: string; bg: string; dark: boolean; line: string; accentLine: string; defaultInk: string }
> = {
  blackboard: {
    name: '经典绿板',
    bg: '#1a3a2e',
    dark: true,
    line: 'rgba(255,255,255,0.11)',
    accentLine: 'rgba(255,255,255,0.28)',
    defaultInk: '#f4f6ee',
  },
  slate: {
    name: '深灰哑光',
    bg: '#1e2228',
    dark: true,
    line: 'rgba(255,255,255,0.09)',
    accentLine: 'rgba(255,255,255,0.25)',
    defaultInk: '#eef2f6',
  },
  whiteboard: {
    name: '纯净白板',
    bg: '#f8f9fa',
    dark: false,
    line: 'rgba(30,41,59,0.10)',
    accentLine: 'rgba(30,41,59,0.32)',
    defaultInk: '#1e242b',
  },
  warm: {
    name: '暖米护眼',
    bg: '#f5f0e6',
    dark: false,
    line: 'rgba(92,70,40,0.12)',
    accentLine: 'rgba(92,70,40,0.34)',
    defaultInk: '#2c2520',
  },
}

export const PALETTE = [
  '#f4f6ee', '#fde047', '#fb7185', '#38bdf8', '#4ade80', '#c084fc',
  '#fb923c', '#f472b6', '#2dd4bf', '#1e242b', '#2563eb', '#dc2626', '#15803d',
] as const

export const BRUSH_META: Record<BrushKind | 'laser', { label: string; desc: string }> = {
  chalk: { label: '粉笔', desc: '真实颗粒粉笔 · 黑板首选' },
  pen: { label: '钢笔', desc: '压感与速度出锋 · 流畅板书' },
  pencil: { label: '铅笔', desc: '细密石墨颗粒 · 叠色加深' },
  marker: { label: '马克笔', desc: '均匀饱满高对比度' },
  highlighter: { label: '荧光笔', desc: '宽扁半透明 · 不遮原文字' },
  laser: { label: '激光笔', desc: '发光指示 · 1.2秒自动消散' },
}

export const SHAPE_LIST: Array<{ id: ShapeKind; label: string }> = [
  { id: 'line', label: '直线' },
  { id: 'dashed', label: '虚线' },
  { id: 'arrow', label: '单箭头' },
  { id: 'double-arrow', label: '双箭头' },
  { id: 'rect', label: '矩形' },
  { id: 'rounded-rect', label: '圆角矩形' },
  { id: 'ellipse', label: '圆 / 椭圆' },
  { id: 'triangle', label: '三角形' },
  { id: 'right-triangle', label: '直角三角形' },
  { id: 'diamond', label: '菱形' },
  { id: 'axes', label: '坐标轴' },
]

export const PATTERN_LIST: Array<{ id: BoardPattern; label: string }> = [
  { id: 'none', label: '无底纹' },
  { id: 'grid', label: '方格' },
  { id: 'axes', label: '坐标系' },
  { id: 'lined', label: '横线' },
  { id: 'english', label: '四线三格' },
  { id: 'tianzi', label: '田字格' },
  { id: 'staff', label: '五线谱' },
]

function mulberry32(seed: number) {
  let a = seed >>> 0
  return () => {
    a = (a + 0x6d2b79f5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

export function hexToRgba(hex: string, alpha: number): string {
  const m = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex)
  if (!m) return `rgba(255,255,255,${alpha})`
  return `rgba(${parseInt(m[1], 16)},${parseInt(m[2], 16)},${parseInt(m[3], 16)},${alpha})`
}

/** Evaluate cubic Bezier control points for Catmull-Rom segment p1 -> p2. */
function catmullControls(p0: Point, p1: Point, p2: Point, p3: Point): [number, number, number, number] {
  const segLen = Math.hypot(p2[0] - p1[0], p2[1] - p1[1])
  const maxHandle = segLen * 0.45
  let c1x = (p2[0] - p0[0]) / 6
  let c1y = (p2[1] - p0[1]) / 6
  const d1 = Math.hypot(c1x, c1y)
  if (d1 > maxHandle && d1 > 0) {
    c1x = (c1x / d1) * maxHandle
    c1y = (c1y / d1) * maxHandle
  }
  let c2x = (p3[0] - p1[0]) / 6
  let c2y = (p3[1] - p1[1]) / 6
  const d2 = Math.hypot(c2x, c2y)
  if (d2 > maxHandle && d2 > 0) {
    c2x = (c2x / d2) * maxHandle
    c2y = (c2y / d2) * maxHandle
  }
  return [p1[0] + c1x, p1[1] + c1y, p2[0] - c2x, p2[1] - c2y]
}

function evalCubic(p0: number, c1: number, c2: number, p3: number, t: number): number {
  const mt = 1 - t
  return mt * mt * mt * p0 + 3 * mt * mt * t * c1 + 3 * mt * t * t * c2 + t * t * t * p3
}

/** Sample smooth Catmull-Rom curve points spaced approximately by `step` px. */
function sampleCurvePoints(pts: Point[], step: number): Array<[number, number, number]> {
  if (pts.length === 0) return []
  if (pts.length === 1) return [[pts[0][0], pts[0][1], pts[0][2] ?? 0.5]]
  const out: Array<[number, number, number]> = [[pts[0][0], pts[0][1], pts[0][2] ?? 0.5]]
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[Math.max(0, i - 1)]
    const p1 = pts[i]
    const p2 = pts[i + 1]
    const p3 = pts[Math.min(pts.length - 1, i + 2)]
    const [c1x, c1y, c2x, c2y] = catmullControls(p0, p1, p2, p3)
    const chord = Math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    const steps = Math.max(1, Math.min(48, Math.ceil(chord / Math.max(1, step))))
    const pr1 = p1[2] ?? 0.5
    const pr2 = p2[2] ?? 0.5
    for (let s = 1; s <= steps; s++) {
      const t = s / steps
      out.push([
        evalCubic(p1[0], c1x, c2x, p2[0], t),
        evalCubic(p1[1], c1y, c2y, p2[1], t),
        pr1 + (pr2 - pr1) * t,
      ])
    }
  }
  return out
}

export function drawSmoothPath(c: CanvasRenderingContext2D, pts: Point[]) {
  c.beginPath()
  if (pts.length === 1) {
    c.arc(pts[0][0], pts[0][1], Math.max(0.8, c.lineWidth / 2), 0, Math.PI * 2)
    c.fill()
    return
  }
  c.moveTo(pts[0][0], pts[0][1])
  if (pts.length === 2) {
    c.lineTo(pts[1][0], pts[1][1])
  } else {
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[Math.max(0, i - 1)]
      const p1 = pts[i]
      const p2 = pts[i + 1]
      const p3 = pts[Math.min(pts.length - 1, i + 2)]
      const [c1x, c1y, c2x, c2y] = catmullControls(p0, p1, p2, p3)
      c.bezierCurveTo(c1x, c1y, c2x, c2y, p2[0], p2[1])
    }
  }
  c.stroke()
}

function drawVariableWidthStroke(c: CanvasRenderingContext2D, pts: Point[], color: string, baseWidth: number) {
  c.fillStyle = color
  c.strokeStyle = color
  c.lineCap = 'round'
  c.lineJoin = 'round'
  if (pts.length === 1) {
    c.beginPath()
    c.arc(pts[0][0], pts[0][1], baseWidth * 0.5, 0, Math.PI * 2)
    c.fill()
    return
  }
  const sampled = sampleCurvePoints(pts, Math.max(2.5, baseWidth * 0.45))
  let prevW = baseWidth * (0.5 + sampled[0][2] * 0.72)
  for (let i = 1; i < sampled.length; i++) {
    const p0 = sampled[i - 1]
    const p1 = sampled[i]
    const dist = Math.hypot(p1[0] - p0[0], p1[1] - p0[1])
    const pressure = p1[2]
    const speedFactor = Math.max(0.55, Math.min(1.18, 1.15 - dist * 0.015))
    const tailLen = Math.min(6, sampled.length)
    const endTaper = i > sampled.length - tailLen ? ((sampled.length - i) / tailLen) * 0.4 + 0.6 : 1
    const targetW = Math.max(1.2, baseWidth * (0.58 + pressure * 0.68) * speedFactor * endTaper)
    const w = prevW * 0.68 + targetW * 0.32
    c.lineWidth = w
    c.beginPath()
    c.moveTo(p0[0], p0[1])
    c.lineTo(p1[0], p1[1])
    c.stroke()
    prevW = w
  }
}

function drawChalkStroke(c: CanvasRenderingContext2D, pts: Point[], color: string, width: number, seed: number) {
  const rand = mulberry32(seed)
  c.globalAlpha = 0.76
  c.strokeStyle = color
  c.fillStyle = color
  c.lineCap = 'round'
  c.lineJoin = 'round'
  c.lineWidth = width * 0.88
  drawSmoothPath(c, pts)

  c.fillStyle = color
  const step = Math.max(3.2, width * 0.55)
  const grainsPerStamp = Math.min(6, Math.max(3, Math.round(width * 0.55)))
  const halfW = width * 0.58
  const sampled = sampleCurvePoints(pts, step)

  for (let i = 0; i < sampled.length; i++) {
    const [cx, cy] = sampled[i]
    for (let g = 0; g < grainsPerStamp; g++) {
      const ang = rand() * Math.PI * 2
      const rad = Math.pow(rand(), 0.72) * halfW
      const gx = cx + Math.cos(ang) * rad
      const gy = cy + Math.sin(ang) * rad
      const r = 0.85 + rand() * Math.min(2.4, width * 0.28)
      c.globalAlpha = 0.2 + rand() * 0.5
      c.fillRect(gx - r * 0.5, gy - r * 0.5, r, r)
    }
  }
}

function drawPencilStroke(c: CanvasRenderingContext2D, pts: Point[], color: string, width: number, seed: number) {
  const rand = mulberry32(seed + 997)
  c.strokeStyle = color
  c.fillStyle = color
  c.lineCap = 'round'
  c.lineJoin = 'round'
  c.globalAlpha = 0.55
  c.lineWidth = Math.max(1, width * 0.72)
  drawSmoothPath(c, pts)

  const step = Math.max(2.6, width * 0.5)
  const spread = Math.max(1.2, width * 0.42)
  const sampled = sampleCurvePoints(pts, step)
  for (let i = 0; i < sampled.length; i++) {
    const [x, y] = sampled[i]
    for (let k = 0; k < 3; k++) {
      c.globalAlpha = 0.16 + rand() * 0.34
      const ox = (rand() - 0.5) * spread * 2
      const oy = (rand() - 0.5) * spread * 2
      c.fillRect(x + ox, y + oy, 1.25, 1.25)
    }
  }
}

export function renderStroke(c: CanvasRenderingContext2D, stroke: Stroke, highlight = false) {
  const pts = stroke.points
  if (!pts.length) return
  c.save()
  if (stroke.tool === 'eraser') {
    c.globalCompositeOperation = 'destination-out'
    c.strokeStyle = '#000'
    c.fillStyle = '#000'
    c.lineCap = 'round'
    c.lineJoin = 'round'
    c.lineWidth = stroke.width
    drawSmoothPath(c, pts)
    c.restore()
    return
  }

  const brush: BrushKind = stroke.brush || 'marker'
  const color = highlight ? '#fb7185' : stroke.color
  if (brush === 'highlighter') {
    c.globalAlpha = highlight ? 0.65 : 0.36
    c.strokeStyle = color
    c.fillStyle = color
    c.lineWidth = stroke.width
    c.lineCap = 'square'
    c.lineJoin = 'round'
    drawSmoothPath(c, pts)
  } else if (brush === 'marker') {
    c.strokeStyle = color
    c.fillStyle = color
    c.lineWidth = stroke.width
    c.lineCap = 'round'
    c.lineJoin = 'round'
    drawSmoothPath(c, pts)
  } else if (brush === 'pen') {
    drawVariableWidthStroke(c, pts, color, stroke.width)
  } else if (brush === 'chalk') {
    drawChalkStroke(c, pts, color, stroke.width, stroke.seed ?? 1)
  } else if (brush === 'pencil') {
    drawPencilStroke(c, pts, color, stroke.width, stroke.seed ?? 1)
  }
  c.restore()
}

/**
 * Return shapes, strokes, and texts ordered for painter's-algorithm rendering.
 * Legacy pages (no explicit `z`) keep exact historical order: shapes -> strokes -> texts.
 * Pages with any `z` sort stably by `(effectiveZ, categoryTieBreak, index)`.
 */
export function sortInkItems(page: Pick<BoardPage, 'strokes' | 'shapes' | 'texts'>): InkLayerItem[] {
  const shapes = page.shapes || []
  const strokes = page.strokes || []
  const texts = page.texts || []
  const hasExplicitZ =
    shapes.some(s => typeof s.z === 'number') ||
    strokes.some(s => typeof s.z === 'number') ||
    texts.some(t => typeof t.z === 'number')

  const items: InkLayerItem[] = []
  if (!hasExplicitZ) {
    shapes.forEach((item, seq) => items.push({ kind: 'shape', item, z: 100, seq }))
    strokes.forEach((item, seq) => items.push({ kind: 'stroke', item, z: 200, seq }))
    texts.forEach((item, seq) => items.push({ kind: 'text', item, z: 600, seq }))
    return items
  }

  shapes.forEach((item, seq) => items.push({ kind: 'shape', item, z: typeof item.z === 'number' ? item.z : 100, seq }))
  strokes.forEach((item, seq) => items.push({ kind: 'stroke', item, z: typeof item.z === 'number' ? item.z : 200, seq }))
  texts.forEach((item, seq) => items.push({ kind: 'text', item, z: typeof item.z === 'number' ? item.z : 600, seq }))
  const catRank: Record<InkLayerItem['kind'], number> = { shape: 0, stroke: 1, text: 2 }
  items.sort((a, b) => a.z - b.z || catRank[a.kind] - catRank[b.kind] || a.seq - b.seq)
  return items
}

function drawRoundedRectPath(c: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, radius: number) {
  const r = Math.max(0, Math.min(radius, w / 2, h / 2))
  c.beginPath()
  c.moveTo(x + r, y)
  c.lineTo(x + w - r, y)
  c.quadraticCurveTo(x + w, y, x + w, y + r)
  c.lineTo(x + w, y + h - r)
  c.quadraticCurveTo(x + w, y + h, x + w - r, y + h)
  c.lineTo(x + r, y + h)
  c.quadraticCurveTo(x, y + h, x, y + h - r)
  c.lineTo(x, y + r)
  c.quadraticCurveTo(x, y, x + r, y)
  c.closePath()
}

export function renderShape(c: CanvasRenderingContext2D, el: ShapeItem, highlight = false) {
  const { x1, y1, x2, y2, shape, width } = el
  const color = highlight ? '#fb7185' : el.color
  const shouldStroke = !el.noStroke && width > 0
  c.save()
  if (typeof el.opacity === 'number' && el.opacity >= 0.02 && el.opacity < 1) {
    c.globalAlpha *= el.opacity
  }
  c.strokeStyle = color
  c.fillStyle = el.fill || 'transparent'
  c.lineWidth = Math.max(0.5, width)
  c.lineCap = 'round'
  c.lineJoin = 'round'
  if (el.dash?.length) {
    c.setLineDash(el.dash)
  }

  const minX = Math.min(x1, x2)
  const minY = Math.min(y1, y2)
  const w = Math.abs(x2 - x1)
  const h = Math.abs(y2 - y1)

  if (el.rotation && Number.isFinite(el.rotation) && shape !== 'polygon' && shape !== 'path') {
    const cx = minX + w / 2
    const cy = minY + h / 2
    c.translate(cx, cy)
    c.rotate((el.rotation * Math.PI) / 180)
    c.translate(-cx, -cy)
  }

  if (shape === 'line' || shape === 'dashed') {
    if (shape === 'dashed' && !el.dash?.length) c.setLineDash([Math.max(8, width * 3), Math.max(6, width * 2.2)])
    c.beginPath()
    c.moveTo(x1, y1)
    c.lineTo(x2, y2)
    if (shouldStroke) c.stroke()
  } else if (shape === 'arrow' || shape === 'double-arrow') {
    c.beginPath()
    c.moveTo(x1, y1)
    c.lineTo(x2, y2)
    if (shouldStroke) c.stroke()
    const drawHead = (fx: number, fy: number, tx: number, ty: number) => {
      const ang = Math.atan2(ty - fy, tx - fx)
      const len = Math.max(12, width * 4)
      c.setLineDash([])
      c.beginPath()
      c.moveTo(tx, ty)
      c.lineTo(tx - len * Math.cos(ang - 0.44), ty - len * Math.sin(ang - 0.44))
      c.moveTo(tx, ty)
      c.lineTo(tx - len * Math.cos(ang + 0.44), ty - len * Math.sin(ang + 0.44))
      c.stroke()
    }
    if (shouldStroke) {
      drawHead(x1, y1, x2, y2)
      if (shape === 'double-arrow') drawHead(x2, y2, x1, y1)
    }
  } else if (shape === 'rect') {
    c.beginPath()
    c.rect(minX, minY, w, h)
    if (el.fill) c.fill()
    if (shouldStroke) c.stroke()
  } else if (shape === 'rounded-rect') {
    const r = typeof el.radius === 'number' ? el.radius : Math.min(14, Math.min(w, h) * 0.25)
    drawRoundedRectPath(c, minX, minY, w, h, r)
    if (el.fill) c.fill()
    if (shouldStroke) c.stroke()
  } else if (shape === 'ellipse') {
    c.beginPath()
    c.ellipse(minX + w / 2, minY + h / 2, Math.max(1, w / 2), Math.max(1, h / 2), 0, 0, Math.PI * 2)
    if (el.fill) c.fill()
    if (shouldStroke) c.stroke()
  } else if (shape === 'triangle') {
    c.beginPath()
    c.moveTo(minX + w / 2, minY)
    c.lineTo(minX + w, minY + h)
    c.lineTo(minX, minY + h)
    c.closePath()
    if (el.fill) c.fill()
    if (shouldStroke) c.stroke()
  } else if (shape === 'right-triangle') {
    c.beginPath()
    c.moveTo(minX, minY)
    c.lineTo(minX, minY + h)
    c.lineTo(minX + w, minY + h)
    c.closePath()
    if (el.fill) c.fill()
    if (shouldStroke) {
      c.stroke()
      const r = Math.min(16, w * 0.25, h * 0.25)
      if (r > 4) {
        c.beginPath()
        c.moveTo(minX, minY + h - r)
        c.lineTo(minX + r, minY + h - r)
        c.lineTo(minX + r, minY + h)
        c.stroke()
      }
    }
  } else if (shape === 'diamond') {
    c.beginPath()
    c.moveTo(minX + w / 2, minY)
    c.lineTo(minX + w, minY + h / 2)
    c.lineTo(minX + w / 2, minY + h)
    c.lineTo(minX, minY + h / 2)
    c.closePath()
    if (el.fill) c.fill()
    if (shouldStroke) c.stroke()
  } else if (shape === 'polygon') {
    const pts = el.points || []
    if (pts.length >= 2) {
      c.beginPath()
      c.moveTo(pts[0][0], pts[0][1])
      for (let i = 1; i < pts.length; i++) c.lineTo(pts[i][0], pts[i][1])
      if (el.closed !== false && pts.length >= 3) c.closePath()
      if (el.fill) {
        if (el.fillRule === 'evenodd') c.fill('evenodd')
        else c.fill()
      }
      if (shouldStroke) c.stroke()
    }
  } else if (shape === 'path' && el.d) {
    const hasNativePath2D = typeof Path2D !== 'undefined'
    if (hasNativePath2D) {
      try {
        const p2d = new Path2D(el.d)
        if (el.fill) {
          if (el.fillRule === 'evenodd') c.fill(p2d, 'evenodd')
          else c.fill(p2d)
        }
        if (shouldStroke) c.stroke(p2d)
      } catch {
        if (traceSvgPath(c, el.d)) {
          if (el.fill) {
            if (el.fillRule === 'evenodd') c.fill('evenodd')
            else c.fill()
          }
          if (shouldStroke) c.stroke()
        }
      }
    } else if (traceSvgPath(c, el.d)) {
      if (el.fill) {
        if (el.fillRule === 'evenodd') c.fill('evenodd')
        else c.fill()
      }
      if (shouldStroke) c.stroke()
    }
  } else if (shape === 'axes') {
    const cx = minX + w / 2
    const cy = minY + h / 2
    const head = Math.max(8, width * 3.2)
    c.beginPath()
    c.moveTo(minX, cy)
    c.lineTo(minX + w, cy)
    c.lineTo(minX + w - head, cy - head * 0.55)
    c.moveTo(minX + w, cy)
    c.lineTo(minX + w - head, cy + head * 0.55)
    c.moveTo(cx, minY + h)
    c.lineTo(cx, minY)
    c.lineTo(cx - head * 0.55, minY + head)
    c.moveTo(cx, minY)
    c.lineTo(cx + head * 0.55, minY + head)
    c.stroke()
    const step = 32
    c.lineWidth = Math.max(1, width * 0.65)
    c.beginPath()
    for (let gx = cx + step; gx < minX + w - 12; gx += step) {
      c.moveTo(gx, cy - 4)
      c.lineTo(gx, cy + 4)
    }
    for (let gx = cx - step; gx > minX + 8; gx -= step) {
      c.moveTo(gx, cy - 4)
      c.lineTo(gx, cy + 4)
    }
    for (let gy = cy + step; gy < minY + h - 8; gy += step) {
      c.moveTo(cx - 4, gy)
      c.lineTo(cx + 4, gy)
    }
    for (let gy = cy - step; gy > minY + 12; gy -= step) {
      c.moveTo(cx - 4, gy)
      c.lineTo(cx + 4, gy)
    }
    c.stroke()
    c.fillStyle = color
    c.font = 'italic 600 14px Georgia, serif'
    c.fillText('x', minX + w - 10, cy + 18)
    c.fillText('y', cx + 10, minY + 14)
    c.fillText('O', cx - 16, cy + 16)
  }
  c.restore()
}

export function renderText(c: CanvasRenderingContext2D, el: TextItem, highlight = false) {
  c.save()
  if (typeof el.opacity === 'number' && el.opacity >= 0.02 && el.opacity < 1) {
    c.globalAlpha *= el.opacity
  }
  c.font = `${el.bold ? '700 ' : ''}${el.fontSize}px "Microsoft YaHei UI", "PingFang SC", sans-serif`
  c.textBaseline = 'top'
  const align = el.align || 'left'
  c.textAlign = align
  const lines = String(el.text || '').split('\n')
  const lh = el.fontSize * 1.38
  if (el.bg) {
    let maxW = 0
    for (const l of lines) maxW = Math.max(maxW, c.measureText(l).width)
    const padX = Math.max(6, Math.round(el.fontSize * 0.35))
    const padY = Math.max(4, Math.round(el.fontSize * 0.2))
    const bx = align === 'center' ? el.x - maxW / 2 - padX : align === 'right' ? el.x - maxW - padX : el.x - padX
    const by = el.y - padY
    const bw = maxW + padX * 2
    const bh = lines.length * lh - (lh - el.fontSize) + padY * 2
    c.fillStyle = el.bg
    drawRoundedRectPath(c, bx, by, bw, bh, Math.min(8, bh / 3))
    c.fill()
  }
  c.fillStyle = highlight ? '#fb7185' : el.color
  lines.forEach((line, idx) => c.fillText(line, el.x, el.y + idx * lh))
  c.restore()
}

export function renderBackground(
  c: CanvasRenderingContext2D,
  w: number,
  h: number,
  themeName: BoardTheme,
  pattern: BoardPattern,
  camera: Camera,
) {
  const theme = THEMES[themeName] || THEMES.blackboard
  c.fillStyle = theme.bg
  c.fillRect(0, 0, w, h)

  if (pattern === 'none') return

  const { x: camX, y: camY, zoom } = camera
  c.save()
  c.translate(w / 2, h / 2)
  c.scale(zoom, zoom)
  c.translate(-camX, -camY)

  const left = camX - w / 2 / zoom - 80
  const right = camX + w / 2 / zoom + 80
  const top = camY - h / 2 / zoom - 80
  const bottom = camY + h / 2 / zoom + 80
  c.lineWidth = 1 / zoom

  if (pattern === 'grid' || pattern === 'axes') {
    const step = 40
    const sx = Math.floor(left / step) * step
    const sy = Math.floor(top / step) * step
    c.strokeStyle = theme.line
    c.beginPath()
    for (let gx = sx; gx <= right; gx += step) {
      c.moveTo(gx, top)
      c.lineTo(gx, bottom)
    }
    for (let gy = sy; gy <= bottom; gy += step) {
      c.moveTo(left, gy)
      c.lineTo(right, gy)
    }
    c.stroke()
    if (pattern === 'axes') {
      c.strokeStyle = theme.accentLine
      c.lineWidth = 2 / zoom
      c.beginPath()
      c.moveTo(left, 300)
      c.lineTo(right, 300)
      c.moveTo(500, top)
      c.lineTo(500, bottom)
      c.stroke()
    }
  } else if (pattern === 'lined') {
    const step = 42
    const sy = Math.floor(top / step) * step
    c.strokeStyle = theme.line
    c.beginPath()
    for (let gy = sy; gy <= bottom; gy += step) {
      c.moveTo(left, gy)
      c.lineTo(right, gy)
    }
    c.stroke()
  } else if (pattern === 'english') {
    const groupH = 112
    const sy = Math.floor(top / groupH) * groupH
    for (let gy = sy; gy <= bottom; gy += groupH) {
      ;[0, 22, 44, 66].forEach((off, idx) => {
        c.strokeStyle = idx === 2 ? 'rgba(251, 113, 133, 0.45)' : 'rgba(56, 189, 248, 0.28)'
        c.beginPath()
        c.moveTo(left, gy + off)
        c.lineTo(right, gy + off)
        c.stroke()
      })
    }
  } else if (pattern === 'tianzi') {
    const size = 96
    const stride = 112
    const sx = Math.floor(left / stride) * stride
    const sy = Math.floor(top / stride) * stride
    for (let gx = sx; gx <= right; gx += stride) {
      for (let gy = sy; gy <= bottom; gy += stride) {
        c.strokeStyle = theme.accentLine
        c.setLineDash([])
        c.strokeRect(gx, gy, size, size)
        c.strokeStyle = theme.line
        c.setLineDash([4 / zoom, 4 / zoom])
        c.beginPath()
        c.moveTo(gx + size / 2, gy)
        c.lineTo(gx + size / 2, gy + size)
        c.moveTo(gx, gy + size / 2)
        c.lineTo(gx + size, gy + size / 2)
        c.stroke()
      }
    }
    c.setLineDash([])
  } else if (pattern === 'staff') {
    const groupH = 128
    const sy = Math.floor(top / groupH) * groupH
    c.strokeStyle = theme.accentLine
    for (let gy = sy; gy <= bottom; gy += groupH) {
      c.beginPath()
      for (let i = 0; i < 5; i++) {
        c.moveTo(left, gy + i * 14)
        c.lineTo(right, gy + i * 14)
      }
      c.stroke()
    }
  }
  c.restore()
}

export function strokeBounds(el: Stroke): BBox {
  let minX = Infinity
  let minY = Infinity
  let maxX = -Infinity
  let maxY = -Infinity
  for (const p of el.points) {
    if (p[0] < minX) minX = p[0]
    if (p[1] < minY) minY = p[1]
    if (p[0] > maxX) maxX = p[0]
    if (p[1] > maxY) maxY = p[1]
  }
  const pad = el.width / 2 + 4
  return { x: minX - pad, y: minY - pad, w: maxX - minX + pad * 2, h: maxY - minY + pad * 2 }
}

export function shapeBounds(el: ShapeItem): BBox {
  const pad = Math.max(0, el.width) / 2 + 6
  if (el.shape === 'polygon' && el.points?.length) {
    let minX = Infinity
    let minY = Infinity
    let maxX = -Infinity
    let maxY = -Infinity
    for (const p of el.points) {
      if (p[0] < minX) minX = p[0]
      if (p[1] < minY) minY = p[1]
      if (p[0] > maxX) maxX = p[0]
      if (p[1] > maxY) maxY = p[1]
    }
    if (Number.isFinite(minX)) {
      return { x: minX - pad, y: minY - pad, w: maxX - minX + pad * 2, h: maxY - minY + pad * 2 }
    }
  }
  if (el.shape === 'path' && el.d && el.x1 === el.x2 && el.y1 === el.y2) {
    const computed = computeSvgPathBounds(el.d)
    if (computed) {
      return { x: computed.x - pad, y: computed.y - pad, w: computed.w + pad * 2, h: computed.h + pad * 2 }
    }
  }
  const minX = Math.min(el.x1, el.x2)
  const minY = Math.min(el.y1, el.y2)
  return { x: minX - pad, y: minY - pad, w: Math.abs(el.x2 - el.x1) + pad * 2, h: Math.abs(el.y2 - el.y1) + pad * 2 }
}

export function textBounds(el: TextItem, measureCtx?: CanvasRenderingContext2D | null): BBox {
  const lines = String(el.text || '').split('\n')
  let maxW = 40
  if (measureCtx) {
    measureCtx.save()
    measureCtx.font = `${el.bold ? '700 ' : ''}${el.fontSize}px "Microsoft YaHei UI", "PingFang SC", sans-serif`
    for (const l of lines) maxW = Math.max(maxW, measureCtx.measureText(l).width)
    measureCtx.restore()
  } else {
    for (const l of lines) maxW = Math.max(maxW, l.length * el.fontSize * 0.7)
  }
  const align = el.align || 'left'
  const left = align === 'center' ? el.x - maxW / 2 - 4 : align === 'right' ? el.x - maxW - 4 : el.x - 4
  return { x: left, y: el.y - 4, w: maxW + 10, h: lines.length * el.fontSize * 1.38 + 8 }
}

export function imageBounds(el: ImageItem): BBox {
  return { x: el.x, y: el.y, w: el.w, h: el.h }
}

function pointToSegDist(px: number, py: number, x1: number, y1: number, x2: number, y2: number): number {
  const dx = x2 - x1
  const dy = y2 - y1
  const l2 = dx * dx + dy * dy
  if (l2 === 0) return Math.hypot(px - x1, py - y1)
  const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / l2))
  return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))
}

export function hitTestStroke(el: Stroke, wx: number, wy: number, tol: number): boolean {
  if (el.tool === 'eraser') return false
  const b = strokeBounds(el)
  if (wx < b.x - tol || wx > b.x + b.w + tol || wy < b.y - tol || wy > b.y + b.h + tol) return false
  const r = Math.max(tol, el.width / 2 + 5)
  const pts = el.points
  if (pts.length === 1) return Math.hypot(wx - pts[0][0], wy - pts[0][1]) <= r
  for (let i = 1; i < pts.length; i++) {
    if (pointToSegDist(wx, wy, pts[i - 1][0], pts[i - 1][1], pts[i][0], pts[i][1]) <= r) return true
  }
  return false
}

export function hitTestBox(b: BBox, wx: number, wy: number, tol: number): boolean {
  return wx >= b.x - tol && wx <= b.x + b.w + tol && wy >= b.y - tol && wy <= b.y + b.h + tol
}

export function pointInPolygon(px: number, py: number, poly: Array<[number, number]>): boolean {
  let inside = false
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const xi = poly[i][0]
    const yi = poly[i][1]
    const xj = poly[j][0]
    const yj = poly[j][1]
    const intersect = yi > py !== yj > py && px < ((xj - xi) * (py - yi)) / (yj - yi || 1e-9) + xi
    if (intersect) inside = !inside
  }
  return inside
}

export function strokeIntersectsLasso(el: Stroke, poly: Array<[number, number]>): boolean {
  if (el.tool === 'eraser' || poly.length < 3) return false
  const step = Math.max(1, Math.floor(el.points.length / 40))
  for (let i = 0; i < el.points.length; i += step) {
    if (pointInPolygon(el.points[i][0], el.points[i][1], poly)) return true
  }
  return false
}

export function boxIntersectsLasso(b: BBox, poly: Array<[number, number]>): boolean {
  if (poly.length < 3) return false
  const pts: Array<[number, number]> = [
    [b.x + b.w / 2, b.y + b.h / 2],
    [b.x, b.y],
    [b.x + b.w, b.y],
    [b.x, b.y + b.h],
    [b.x + b.w, b.y + b.h],
  ]
  return pts.some(([cx, cy]) => pointInPolygon(cx, cy, poly))
}

export function rectIntersects(a: BBox, b: BBox): boolean {
  return a.x <= b.x + b.w && a.x + a.w >= b.x && a.y <= b.y + b.h && a.y + a.h >= b.y
}

export function renderPageThumbnail(
  page: Required<BoardPage>,
  getImage: (src: string) => HTMLImageElement | null,
): string {
  const tc = document.createElement('canvas')
  tc.width = 240
  tc.height = 150
  const tctx = tc.getContext('2d')
  if (!tctx) return ''
  const cam: Camera = { x: 500, y: 300, zoom: 0.22 }
  renderBackground(tctx, 240, 150, page.theme, page.pattern, cam)
  tctx.save()
  tctx.translate(120, 75)
  tctx.scale(cam.zoom, cam.zoom)
  tctx.translate(-cam.x, -cam.y)
  for (const imgEl of page.images) {
    const img = getImage(imgEl.src)
    if (img && img.complete && img.naturalWidth) {
      tctx.save()
      if (typeof imgEl.opacity === 'number' && imgEl.opacity < 1) tctx.globalAlpha *= imgEl.opacity
      tctx.drawImage(img, imgEl.x, imgEl.y, imgEl.w, imgEl.h)
      tctx.restore()
    }
  }
  for (const entry of sortInkItems(page)) {
    if (entry.kind === 'shape') renderShape(tctx, entry.item)
    else if (entry.kind === 'stroke' && entry.item.tool !== 'eraser') renderStroke(tctx, entry.item)
    else if (entry.kind === 'text') renderText(tctx, entry.item)
  }
  tctx.restore()
  return tc.toDataURL('image/png')
}

/**
 * Pure TypeScript SVG path utilities for whiteboard vector shapes.
 * Supports M/m, L/l, H/h, V/v, C/c, S/s, Q/q, T/t, A/a, Z/z commands:
 * - Accurate bounding-box computation (including Bezier/arc sampling)
 * - Exact translation & scaling (so select/move/resize/duplicate work seamlessly)
 * - Pure Canvas2D fallback renderer when Path2D is unavailable (e.g. jsdom tests)
 */
import type { BBox } from './render'

export const SAFE_SVG_PATH_RE = /^[MmLlHhVvCcSsQqTtAaZz0-9.,eE+\-\s]+$/

type AbsCmd =
  | { type: 'M'; x: number; y: number }
  | { type: 'L'; x: number; y: number }
  | { type: 'C'; x1: number; y1: number; x2: number; y2: number; x: number; y: number }
  | { type: 'Q'; x1: number; y1: number; x: number; y: number }
  | { type: 'Z' }

const TOKEN_RE = /([MmLlHhVvCcSsQqTtAaZz])|([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)/g

function round2(n: number): number {
  return Math.round(n * 100) / 100
}

/**
 * Convert an SVG elliptical arc segment (x1, y1) -> (x2, y2) into cubic Bezier curves.
 * Implements W3C SVG 1.1 F.6.5 / F.6.6 endpoint-to-center parameterization.
 */
function arcToCubics(
  x1: number,
  y1: number,
  rxIn: number,
  ryIn: number,
  angleDeg: number,
  largeArcFlag: number,
  sweepFlag: number,
  x2: number,
  y2: number,
): Array<{ x1: number; y1: number; x2: number; y2: number; x: number; y: number }> {
  let rx = Math.abs(rxIn)
  let ry = Math.abs(ryIn)
  if ((x1 === x2 && y1 === y2) || rx < 1e-6 || ry < 1e-6) {
    return [{ x1, y1, x2, y2, x: x2, y: y2 }]
  }

  const phi = (angleDeg * Math.PI) / 180
  const cosPhi = Math.cos(phi)
  const sinPhi = Math.sin(phi)

  const dx2 = (x1 - x2) / 2
  const dy2 = (y1 - y2) / 2
  const x1p = cosPhi * dx2 + sinPhi * dy2
  const y1p = -sinPhi * dx2 + cosPhi * dy2

  let rxSq = rx * rx
  let rySq = ry * ry
  const x1pSq = x1p * x1p
  const y1pSq = y1p * y1p

  const lambda = x1pSq / rxSq + y1pSq / rySq
  if (lambda > 1) {
    const s = Math.sqrt(lambda)
    rx *= s
    ry *= s
    rxSq = rx * rx
    rySq = ry * ry
  }

  const num = Math.max(0, rxSq * rySq - rxSq * y1pSq - rySq * x1pSq)
  const den = rxSq * y1pSq + rySq * x1pSq
  const sign = largeArcFlag === sweepFlag ? -1 : 1
  const coef = den > 1e-9 ? sign * Math.sqrt(num / den) : 0
  const cxp = coef * ((rx * y1p) / ry)
  const cyp = coef * (-(ry * x1p) / rx)

  const cx = cosPhi * cxp - sinPhi * cyp + (x1 + x2) / 2
  const cy = sinPhi * cxp + cosPhi * cyp + (y1 + y2) / 2

  const vecAngle = (ux: number, uy: number, vx: number, vy: number) => {
    const dot = ux * vx + uy * vy
    const mag = Math.hypot(ux, uy) * Math.hypot(vx, vy)
    const cos = mag > 1e-9 ? Math.max(-1, Math.min(1, dot / mag)) : 1
    let ang = Math.acos(cos)
    if (ux * vy - uy * vx < 0) ang = -ang
    return ang
  }

  const ux = (x1p - cxp) / rx
  const uy = (y1p - cyp) / ry
  const vx = (-x1p - cxp) / rx
  const vy = (-y1p - cyp) / ry

  const theta1 = vecAngle(1, 0, ux, uy)
  let dTheta = vecAngle(ux, uy, vx, vy)
  if (!sweepFlag && dTheta > 0) dTheta -= Math.PI * 2
  else if (sweepFlag && dTheta < 0) dTheta += Math.PI * 2

  const segments = Math.max(1, Math.ceil(Math.abs(dTheta) / (Math.PI / 2)))
  const delta = dTheta / segments
  const alpha = (4 / 3) * Math.tan(delta / 4)

  const mapPt = (px: number, py: number): [number, number] => [
    cosPhi * rx * px - sinPhi * ry * py + cx,
    sinPhi * rx * px + cosPhi * ry * py + cy,
  ]

  const out: Array<{ x1: number; y1: number; x2: number; y2: number; x: number; y: number }> = []
  let t1 = theta1
  for (let i = 0; i < segments; i++) {
    const t2 = t1 + delta
    const cos1 = Math.cos(t1)
    const sin1 = Math.sin(t1)
    const cos2 = Math.cos(t2)
    const sin2 = Math.sin(t2)

    const [c1x, c1y] = mapPt(cos1 - alpha * sin1, sin1 + alpha * cos1)
    const [c2x, c2y] = mapPt(cos2 + alpha * sin2, sin2 - alpha * cos2)
    const [ex, ey] = mapPt(cos2, sin2)
    out.push({ x1: c1x, y1: c1y, x2: c2x, y2: c2y, x: ex, y: ey })
    t1 = t2
  }
  return out
}

/** Parse any SVG path `d` string into normalized absolute M/L/C/Q/Z commands. */
export function parseSvgPath(d: string): AbsCmd[] {
  if (!d || typeof d !== 'string' || !SAFE_SVG_PATH_RE.test(d)) return []
  const tokens: Array<string | number> = []
  TOKEN_RE.lastIndex = 0
  let m: RegExpExecArray | null
  while ((m = TOKEN_RE.exec(d)) !== null) {
    if (m[1]) tokens.push(m[1])
    else {
      const n = Number(m[2])
      if (Number.isFinite(n)) tokens.push(n)
    }
  }

  const cmds: AbsCmd[] = []
  let i = 0
  let cmd = ''
  let cx = 0
  let cy = 0
  let sx = 0
  let sy = 0
  let lastCtrlX = 0
  let lastCtrlY = 0
  let prevCmd = ''

  const hasNum = () => i < tokens.length && typeof tokens[i] === 'number'
  const nextNum = () => (hasNum() ? (tokens[i++] as number) : 0)

  while (i < tokens.length) {
    if (typeof tokens[i] === 'string') {
      cmd = tokens[i++] as string
    } else if (!cmd) {
      break
    }

    const rel = cmd === cmd.toLowerCase()
    const upper = cmd.toUpperCase()

    if (upper === 'Z') {
      cmds.push({ type: 'Z' })
      cx = sx
      cy = sy
      prevCmd = 'Z'
      cmd = ''
      continue
    }

    if (upper === 'M') {
      if (!hasNum()) break
      let x = nextNum()
      let y = nextNum()
      if (rel) {
        x += cx
        y += cy
      }
      cmds.push({ type: 'M', x, y })
      cx = sx = x
      cy = sy = y
      prevCmd = 'M'
      // Subsequent coordinate pairs after M/m are treated as implicit L/l
      cmd = rel ? 'l' : 'L'
    } else if (upper === 'L') {
      if (!hasNum()) break
      let x = nextNum()
      let y = nextNum()
      if (rel) {
        x += cx
        y += cy
      }
      cmds.push({ type: 'L', x, y })
      cx = x
      cy = y
      prevCmd = 'L'
    } else if (upper === 'H') {
      if (!hasNum()) break
      let x = nextNum()
      if (rel) x += cx
      cmds.push({ type: 'L', x, y: cy })
      cx = x
      prevCmd = 'L'
    } else if (upper === 'V') {
      if (!hasNum()) break
      let y = nextNum()
      if (rel) y += cy
      cmds.push({ type: 'L', x: cx, y })
      cy = y
      prevCmd = 'L'
    } else if (upper === 'C') {
      if (!hasNum()) break
      let x1 = nextNum()
      let y1 = nextNum()
      let x2 = nextNum()
      let y2 = nextNum()
      let x = nextNum()
      let y = nextNum()
      if (rel) {
        x1 += cx
        y1 += cy
        x2 += cx
        y2 += cy
        x += cx
        y += cy
      }
      cmds.push({ type: 'C', x1, y1, x2, y2, x, y })
      lastCtrlX = x2
      lastCtrlY = y2
      cx = x
      cy = y
      prevCmd = 'C'
    } else if (upper === 'S') {
      if (!hasNum()) break
      const x1 = prevCmd === 'C' || prevCmd === 'S' ? 2 * cx - lastCtrlX : cx
      const y1 = prevCmd === 'C' || prevCmd === 'S' ? 2 * cy - lastCtrlY : cy
      let x2 = nextNum()
      let y2 = nextNum()
      let x = nextNum()
      let y = nextNum()
      if (rel) {
        x2 += cx
        y2 += cy
        x += cx
        y += cy
      }
      cmds.push({ type: 'C', x1, y1, x2, y2, x, y })
      lastCtrlX = x2
      lastCtrlY = y2
      cx = x
      cy = y
      prevCmd = 'S'
    } else if (upper === 'Q') {
      if (!hasNum()) break
      let x1 = nextNum()
      let y1 = nextNum()
      let x = nextNum()
      let y = nextNum()
      if (rel) {
        x1 += cx
        y1 += cy
        x += cx
        y += cy
      }
      cmds.push({ type: 'Q', x1, y1, x, y })
      lastCtrlX = x1
      lastCtrlY = y1
      cx = x
      cy = y
      prevCmd = 'Q'
    } else if (upper === 'T') {
      if (!hasNum()) break
      const x1 = prevCmd === 'Q' || prevCmd === 'T' ? 2 * cx - lastCtrlX : cx
      const y1 = prevCmd === 'Q' || prevCmd === 'T' ? 2 * cy - lastCtrlY : cy
      let x = nextNum()
      let y = nextNum()
      if (rel) {
        x += cx
        y += cy
      }
      cmds.push({ type: 'Q', x1, y1, x, y })
      lastCtrlX = x1
      lastCtrlY = y1
      cx = x
      cy = y
      prevCmd = 'T'
    } else if (upper === 'A') {
      if (!hasNum()) break
      const rx = nextNum()
      const ry = nextNum()
      const rot = nextNum()
      const largeArc = nextNum() ? 1 : 0
      const sweep = nextNum() ? 1 : 0
      let x = nextNum()
      let y = nextNum()
      if (rel) {
        x += cx
        y += cy
      }
      const cubics = arcToCubics(cx, cy, rx, ry, rot, largeArc, sweep, x, y)
      for (const c of cubics) {
        cmds.push({ type: 'C', ...c })
      }
      cx = x
      cy = y
      prevCmd = 'A'
    } else {
      break
    }
  }
  return cmds
}

function serializeAbsCmds(cmds: AbsCmd[]): string {
  const parts: string[] = []
  for (const c of cmds) {
    if (c.type === 'M') parts.push(`M${round2(c.x)} ${round2(c.y)}`)
    else if (c.type === 'L') parts.push(`L${round2(c.x)} ${round2(c.y)}`)
    else if (c.type === 'C')
      parts.push(
        `C${round2(c.x1)} ${round2(c.y1)} ${round2(c.x2)} ${round2(c.y2)} ${round2(c.x)} ${round2(c.y)}`,
      )
    else if (c.type === 'Q') parts.push(`Q${round2(c.x1)} ${round2(c.y1)} ${round2(c.x)} ${round2(c.y)}`)
    else if (c.type === 'Z') parts.push('Z')
  }
  return parts.join(' ')
}

/** Transform every coordinate of an SVG path using an affine mapping function. */
export function transformSvgPath(d: string, mapPt: (x: number, y: number) => [number, number]): string {
  const cmds = parseSvgPath(d)
  if (!cmds.length) return d
  const mapped: AbsCmd[] = cmds.map(c => {
    if (c.type === 'M' || c.type === 'L') {
      const [x, y] = mapPt(c.x, c.y)
      return { type: c.type, x, y }
    }
    if (c.type === 'C') {
      const [x1, y1] = mapPt(c.x1, c.y1)
      const [x2, y2] = mapPt(c.x2, c.y2)
      const [x, y] = mapPt(c.x, c.y)
      return { type: 'C', x1, y1, x2, y2, x, y }
    }
    if (c.type === 'Q') {
      const [x1, y1] = mapPt(c.x1, c.y1)
      const [x, y] = mapPt(c.x, c.y)
      return { type: 'Q', x1, y1, x, y }
    }
    return c
  })
  return serializeAbsCmds(mapped)
}

export function translateSvgPath(d: string, dx: number, dy: number): string {
  return transformSvgPath(d, (x, y) => [x + dx, y + dy])
}

export function scaleSvgPath(d: string, ox: number, oy: number, sx: number, sy: number): string {
  return transformSvgPath(d, (x, y) => [ox + (x - ox) * sx, oy + (y - oy) * sy])
}

/** Compute tight bounding box of an SVG path (sampling Bezier segments). */
export function computeSvgPathBounds(d: string): BBox | null {
  const cmds = parseSvgPath(d)
  if (!cmds.length) return null
  let minX = Infinity
  let minY = Infinity
  let maxX = -Infinity
  let maxY = -Infinity
  let cx = 0
  let cy = 0

  const add = (x: number, y: number) => {
    if (x < minX) minX = x
    if (y < minY) minY = y
    if (x > maxX) maxX = x
    if (y > maxY) maxY = y
  }

  for (const c of cmds) {
    if (c.type === 'M' || c.type === 'L') {
      add(c.x, c.y)
      cx = c.x
      cy = c.y
    } else if (c.type === 'C') {
      for (let s = 1; s <= 12; s++) {
        const t = s / 12
        const mt = 1 - t
        const x = mt * mt * mt * cx + 3 * mt * mt * t * c.x1 + 3 * mt * t * t * c.x2 + t * t * t * c.x
        const y = mt * mt * mt * cy + 3 * mt * mt * t * c.y1 + 3 * mt * t * t * c.y2 + t * t * t * c.y
        add(x, y)
      }
      cx = c.x
      cy = c.y
    } else if (c.type === 'Q') {
      for (let s = 1; s <= 10; s++) {
        const t = s / 10
        const mt = 1 - t
        const x = mt * mt * cx + 2 * mt * t * c.x1 + t * t * c.x
        const y = mt * mt * cy + 2 * mt * t * c.y1 + t * t * c.y
        add(x, y)
      }
      cx = c.x
      cy = c.y
    }
  }
  if (!Number.isFinite(minX)) return null
  return { x: minX, y: minY, w: Math.max(1, maxX - minX), h: Math.max(1, maxY - minY) }
}

/** Trace parsed SVG path commands onto a CanvasRenderingContext2D (works in all browsers and jsdom). */
export function traceSvgPath(ctx: CanvasRenderingContext2D, d: string): boolean {
  const cmds = parseSvgPath(d)
  if (!cmds.length) return false
  ctx.beginPath()
  for (const c of cmds) {
    if (c.type === 'M') ctx.moveTo(c.x, c.y)
    else if (c.type === 'L') ctx.lineTo(c.x, c.y)
    else if (c.type === 'C') ctx.bezierCurveTo(c.x1, c.y1, c.x2, c.y2, c.x, c.y)
    else if (c.type === 'Q') ctx.quadraticCurveTo(c.x1, c.y1, c.x, c.y)
    else if (c.type === 'Z') ctx.closePath()
  }
  return true
}

/** Portable board data. Independent of Vue, login, storage and desktop hosts. */
export type BoardTheme = 'blackboard' | 'slate' | 'whiteboard' | 'warm'
export type BoardPattern = 'none' | 'grid' | 'axes' | 'lined' | 'english' | 'tianzi' | 'staff'
export type BrushKind = 'chalk' | 'pen' | 'pencil' | 'marker' | 'highlighter'
export type ShapeKind =
  | 'line'
  | 'dashed'
  | 'arrow'
  | 'double-arrow'
  | 'rect'
  | 'rounded-rect'
  | 'ellipse'
  | 'triangle'
  | 'right-triangle'
  | 'diamond'
  | 'axes'
  | 'polygon'
  | 'path'

export type Point = [number, number] | [number, number, number]

export type Stroke = {
  id: string
  tool: 'pen' | 'eraser'
  color: string
  width: number
  points: Point[]
  brush?: BrushKind
  seed?: number
  z?: number
}

export type ShapeItem = {
  id: string
  shape: ShapeKind
  color: string
  fill?: string
  width: number
  x1: number
  y1: number
  x2: number
  y2: number
  points?: Point[]
  closed?: boolean
  d?: string
  fillRule?: 'nonzero' | 'evenodd'
  opacity?: number
  dash?: number[]
  noStroke?: boolean
  radius?: number
  rotation?: number
  z?: number
}

export type TextItem = {
  id: string
  x: number
  y: number
  text: string
  color: string
  fontSize: number
  bold?: boolean
  align?: 'left' | 'center' | 'right'
  bg?: string
  opacity?: number
  z?: number
}

export type ImageItem = {
  id: string
  x: number
  y: number
  w: number
  h: number
  src: string
  opacity?: number
  z?: number
}

export type BoardPage = {
  id: string
  theme?: BoardTheme
  pattern?: BoardPattern
  strokes: Stroke[]
  shapes?: ShapeItem[]
  texts?: TextItem[]
  images?: ImageItem[]
}

export type WhiteboardDocument = {
  schemaVersion: 1
  id: string
  title: string
  width: 1000
  height: 600
  strokes: Stroke[]
  theme?: BoardTheme
  pattern?: BoardPattern
  shapes?: ShapeItem[]
  texts?: TextItem[]
  images?: ImageItem[]
  /** Additional pages beyond Page 0 (Page 0 mirrors top-level fields for v1/collab compat). */
  pages?: BoardPage[]
}

export const MAX_POINTS = 100000
export const MAX_STROKES = 2000
export const MAX_SHAPES = 500
export const MAX_TEXTS = 300
export const MAX_IMAGES = 20
export const MAX_EXTRA_PAGES = 29
export const MAX_COORD = 10000
export const MAX_IMAGE_SRC_CHARS = 600000
export const MAX_FILE_BYTES = 2 * 1024 * 1024
export const MAX_PATH_CHARS = 16000
export const MAX_POLYGON_POINTS = 500
export const MAX_Z = 100000

const VALID_THEMES: readonly BoardTheme[] = ['blackboard', 'slate', 'whiteboard', 'warm']
const VALID_PATTERNS: readonly BoardPattern[] = ['none', 'grid', 'axes', 'lined', 'english', 'tianzi', 'staff']
const VALID_BRUSHES: readonly BrushKind[] = ['chalk', 'pen', 'pencil', 'marker', 'highlighter']
const VALID_SHAPES: readonly ShapeKind[] = [
  'line', 'dashed', 'arrow', 'double-arrow', 'rect', 'rounded-rect', 'ellipse',
  'triangle', 'right-triangle', 'diamond', 'axes', 'polygon', 'path',
]
const VALID_TEXT_ALIGNS: readonly NonNullable<TextItem['align']>[] = ['left', 'center', 'right']
const SAFE_PATH_RE = /^[MmLlHhVvCcSsQqTtAaZz0-9.,eE+\-\s]+$/
const HEX_COLOR = /^#[0-9a-f]{6}$/i
const RGBA_COLOR = /^(?:#[0-9a-f]{6}|rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}(?:\s*,\s*(?:0(?:\.\d+)?|1(?:\.0+)?))?\s*\))$/i
const IMAGE_DATA_URL = /^data:image\/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+$/
const VALID_ID = /^[a-zA-Z0-9_-]{1,80}$/

export function createDocument(): WhiteboardDocument {
  return { schemaVersion: 1, id: newId(), title: '自由白板', width: 1000, height: 600, strokes: [] }
}

export function newId(): string {
  // The WebUI can be served over LAN HTTP where randomUUID is unavailable.
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  return Array.from(bytes, value => value.toString(16).padStart(2, '0')).join('')
}

export function countPoints(doc: WhiteboardDocument): number {
  let sum = doc.strokes.reduce((acc, stroke) => acc + stroke.points.length, 0)
  if (doc.pages) {
    for (const p of doc.pages) {
      sum += p.strokes.reduce((acc, stroke) => acc + stroke.points.length, 0)
    }
  }
  return sum
}

export function countStrokes(doc: WhiteboardDocument): number {
  let sum = doc.strokes.length
  if (doc.pages) {
    for (const p of doc.pages) sum += p.strokes.length
  }
  return sum
}

export function countElementsOnPage(page: Pick<BoardPage, 'strokes' | 'shapes' | 'texts' | 'images'>): number {
  return (
    page.strokes.length +
    (page.shapes?.length || 0) +
    (page.texts?.length || 0) +
    (page.images?.length || 0)
  )
}

/** Flatten document into an array of pages [Page0, ...extraPages] for editor state. */
export function extractPages(doc: WhiteboardDocument): Required<BoardPage>[] {
  const page0: Required<BoardPage> = {
    id: `${doc.id}_p0`,
    theme: doc.theme || 'blackboard',
    pattern: doc.pattern || 'none',
    strokes: doc.strokes,
    shapes: doc.shapes || [],
    texts: doc.texts || [],
    images: doc.images || [],
  }
  const extras: Required<BoardPage>[] = (doc.pages || []).map(p => ({
    id: p.id,
    theme: p.theme || 'blackboard',
    pattern: p.pattern || 'none',
    strokes: p.strokes,
    shapes: p.shapes || [],
    texts: p.texts || [],
    images: p.images || [],
  }))
  return [page0, ...extras]
}

/** Pack editor pages back into a wire-clean WhiteboardDocument (omitting empty optional fields). */
export function packPages(base: WhiteboardDocument, pages: Required<BoardPage>[]): WhiteboardDocument {
  const p0 = pages[0] || {
    id: `${base.id}_p0`,
    theme: 'blackboard' as BoardTheme,
    pattern: 'none' as BoardPattern,
    strokes: [],
    shapes: [],
    texts: [],
    images: [],
  }
  const out: WhiteboardDocument = {
    schemaVersion: 1,
    id: base.id,
    title: base.title,
    width: 1000,
    height: 600,
    strokes: p0.strokes,
  }
  if (p0.theme && p0.theme !== 'blackboard') out.theme = p0.theme
  else if (base.theme) out.theme = p0.theme
  if (p0.pattern && p0.pattern !== 'none') out.pattern = p0.pattern
  if (p0.shapes.length) out.shapes = p0.shapes
  if (p0.texts.length) out.texts = p0.texts
  if (p0.images.length) out.images = p0.images
  if (pages.length > 1) {
    out.pages = pages.slice(1).map(p => {
      const packed: BoardPage = { id: p.id, strokes: p.strokes }
      if (p.theme && p.theme !== 'blackboard') packed.theme = p.theme
      if (p.pattern && p.pattern !== 'none') packed.pattern = p.pattern
      if (p.shapes.length) packed.shapes = p.shapes
      if (p.texts.length) packed.texts = p.texts
      if (p.images.length) packed.images = p.images
      return packed
    })
  }
  return out
}

const isValidId = (id: unknown): id is string => typeof id === 'string' && VALID_ID.test(id)
const isCoord = (n: unknown): n is number => typeof n === 'number' && Number.isFinite(n) && n >= -MAX_COORD && n <= MAX_COORD
const isZ = (n: unknown): n is number => typeof n === 'number' && Number.isFinite(n) && n >= -MAX_Z && n <= MAX_Z
const isOpacity = (n: unknown): n is number => typeof n === 'number' && Number.isFinite(n) && n >= 0.02 && n <= 1

type Totals = { strokes: number; points: number; shapes: number; texts: number; images: number }

function parseStrokes(raw: unknown, ids: Set<string>, totals: Totals): Stroke[] {
  if (!Array.isArray(raw)) throw new Error('白板笔迹无效')
  return raw.map((stroke: any) => {
    totals.strokes++
    if (totals.strokes > MAX_STROKES) throw new Error('白板笔迹数量超出上限')
    if (!stroke || !isValidId(stroke.id) || ids.has(stroke.id) || !['pen', 'eraser'].includes(stroke.tool) ||
        typeof stroke.color !== 'string' || !HEX_COLOR.test(stroke.color) ||
        typeof stroke.width !== 'number' || !Number.isFinite(stroke.width) || stroke.width < 1 || stroke.width > 150 ||
        !Array.isArray(stroke.points) || !stroke.points.length) {
      throw new Error('白板笔迹无效')
    }
    ids.add(stroke.id)
    totals.points += stroke.points.length
    if (totals.points > MAX_POINTS) throw new Error('白板笔迹数量超出上限')
    const points: Point[] = stroke.points.map((point: any) => {
      if (!Array.isArray(point) || (point.length !== 2 && point.length !== 3) || !isCoord(point[0]) || !isCoord(point[1])) {
        throw new Error('白板坐标无效')
      }
      if (point.length === 3) {
        if (typeof point[2] !== 'number' || !Number.isFinite(point[2]) || point[2] < 0 || point[2] > 1) {
          throw new Error('白板坐标无效')
        }
        return [point[0], point[1], point[2]]
      }
      return [point[0], point[1]]
    })
    const result: Stroke = { id: stroke.id, tool: stroke.tool, color: stroke.color, width: stroke.width, points }
    if (stroke.brush !== undefined && stroke.brush !== null) {
      if (!VALID_BRUSHES.includes(stroke.brush)) throw new Error('白板笔迹无效')
      result.brush = stroke.brush
    }
    if (stroke.seed !== undefined && stroke.seed !== null) {
      if (!Number.isInteger(stroke.seed) || stroke.seed < 0 || stroke.seed > 2147483647) throw new Error('白板笔迹无效')
      result.seed = stroke.seed
    }
    if (stroke.z !== undefined && stroke.z !== null) {
      if (!isZ(stroke.z)) throw new Error('白板笔迹无效')
      result.z = stroke.z
    }
    return result
  })
}

function parseShapes(raw: unknown, ids: Set<string>, totals: Totals): ShapeItem[] {
  if (!Array.isArray(raw)) throw new Error('白板图形无效')
  return raw.map((shape: any) => {
    totals.shapes++
    if (totals.shapes > MAX_SHAPES) throw new Error('白板图形数量超出上限')
    const widthOk = typeof shape?.width === 'number' && Number.isFinite(shape.width) && shape.width >= 0 && shape.width <= 50
    if (!shape || !isValidId(shape.id) || ids.has(shape.id) || !VALID_SHAPES.includes(shape.shape) ||
        typeof shape.color !== 'string' || !HEX_COLOR.test(shape.color) ||
        !widthOk || (shape.width < 1 && !shape.noStroke && !shape.fill) ||
        !isCoord(shape.x1) || !isCoord(shape.y1) || !isCoord(shape.x2) || !isCoord(shape.y2)) {
      throw new Error('白板图形无效')
    }
    ids.add(shape.id)
    const item: ShapeItem = {
      id: shape.id, shape: shape.shape, color: shape.color, width: shape.width,
      x1: shape.x1, y1: shape.y1, x2: shape.x2, y2: shape.y2,
    }
    if (shape.fill) {
      if (typeof shape.fill !== 'string' || !RGBA_COLOR.test(shape.fill)) throw new Error('白板图形无效')
      item.fill = shape.fill
    }
    if (shape.shape === 'polygon') {
      if (!Array.isArray(shape.points) || shape.points.length < 2 || shape.points.length > MAX_POLYGON_POINTS) {
        throw new Error('白板图形无效')
      }
      totals.points += shape.points.length
      if (totals.points > MAX_POINTS) throw new Error('白板笔迹数量超出上限')
      item.points = shape.points.map((pt: any) => {
        if (!Array.isArray(pt) || (pt.length !== 2 && pt.length !== 3) || !isCoord(pt[0]) || !isCoord(pt[1])) {
          throw new Error('白板坐标无效')
        }
        return [pt[0], pt[1]] as Point
      })
      if (typeof shape.closed === 'boolean') item.closed = shape.closed
    }
    if (shape.shape === 'path') {
      if (typeof shape.d !== 'string' || shape.d.length < 2 || shape.d.length > MAX_PATH_CHARS || !SAFE_PATH_RE.test(shape.d)) {
        throw new Error('白板图形无效')
      }
      item.d = shape.d
    }
    if (shape.fillRule !== undefined && shape.fillRule !== null) {
      if (shape.fillRule !== 'nonzero' && shape.fillRule !== 'evenodd') throw new Error('白板图形无效')
      item.fillRule = shape.fillRule
    }
    if (shape.opacity !== undefined && shape.opacity !== null) {
      if (!isOpacity(shape.opacity)) throw new Error('白板图形无效')
      item.opacity = shape.opacity
    }
    if (shape.dash !== undefined && shape.dash !== null) {
      if (!Array.isArray(shape.dash) || shape.dash.length > 6 || !shape.dash.every((n: any) => typeof n === 'number' && Number.isFinite(n) && n >= 0 && n <= 200)) {
        throw new Error('白板图形无效')
      }
      item.dash = [...shape.dash]
    }
    if (shape.noStroke === true) item.noStroke = true
    if (shape.radius !== undefined && shape.radius !== null) {
      if (typeof shape.radius !== 'number' || !Number.isFinite(shape.radius) || shape.radius < 0 || shape.radius > 500) {
        throw new Error('白板图形无效')
      }
      item.radius = shape.radius
    }
    if (shape.rotation !== undefined && shape.rotation !== null) {
      if (typeof shape.rotation !== 'number' || !Number.isFinite(shape.rotation) || shape.rotation < -360 || shape.rotation > 360) {
        throw new Error('白板图形无效')
      }
      item.rotation = shape.rotation
    }
    if (shape.z !== undefined && shape.z !== null) {
      if (!isZ(shape.z)) throw new Error('白板图形无效')
      item.z = shape.z
    }
    return item
  })
}

function parseTexts(raw: unknown, ids: Set<string>, totals: Totals): TextItem[] {
  if (!Array.isArray(raw)) throw new Error('白板文本无效')
  return raw.map((entry: any) => {
    totals.texts++
    if (totals.texts > MAX_TEXTS) throw new Error('白板文本数量超出上限')
    if (!entry || !isValidId(entry.id) || ids.has(entry.id) ||
        !isCoord(entry.x) || !isCoord(entry.y) ||
        typeof entry.text !== 'string' || entry.text.length < 1 || entry.text.length > 2000 ||
        typeof entry.color !== 'string' || !HEX_COLOR.test(entry.color) ||
        typeof entry.fontSize !== 'number' || !Number.isFinite(entry.fontSize) || entry.fontSize < 10 || entry.fontSize > 160) {
      throw new Error('白板文本无效')
    }
    ids.add(entry.id)
    const item: TextItem = {
      id: entry.id, x: entry.x, y: entry.y, text: entry.text, color: entry.color, fontSize: entry.fontSize,
    }
    if (entry.bold === true) item.bold = true
    if (entry.align !== undefined && entry.align !== null) {
      if (!VALID_TEXT_ALIGNS.includes(entry.align)) throw new Error('白板文本无效')
      item.align = entry.align
    }
    if (entry.bg !== undefined && entry.bg !== null && entry.bg !== '') {
      if (typeof entry.bg !== 'string' || !RGBA_COLOR.test(entry.bg)) throw new Error('白板文本无效')
      item.bg = entry.bg
    }
    if (entry.opacity !== undefined && entry.opacity !== null) {
      if (!isOpacity(entry.opacity)) throw new Error('白板文本无效')
      item.opacity = entry.opacity
    }
    if (entry.z !== undefined && entry.z !== null) {
      if (!isZ(entry.z)) throw new Error('白板文本无效')
      item.z = entry.z
    }
    return item
  })
}

function parseImages(raw: unknown, ids: Set<string>, totals: Totals): ImageItem[] {
  if (!Array.isArray(raw)) throw new Error('白板图片无效')
  return raw.map((entry: any) => {
    totals.images++
    if (totals.images > MAX_IMAGES) throw new Error('白板图片数量超出上限')
    if (!entry || !isValidId(entry.id) || ids.has(entry.id) ||
        !isCoord(entry.x) || !isCoord(entry.y) ||
        typeof entry.w !== 'number' || !Number.isFinite(entry.w) || entry.w < 10 || entry.w > MAX_COORD ||
        typeof entry.h !== 'number' || !Number.isFinite(entry.h) || entry.h < 10 || entry.h > MAX_COORD ||
        typeof entry.src !== 'string' || entry.src.length > MAX_IMAGE_SRC_CHARS || !IMAGE_DATA_URL.test(entry.src)) {
      throw new Error('白板图片无效')
    }
    ids.add(entry.id)
    const item: ImageItem = { id: entry.id, x: entry.x, y: entry.y, w: entry.w, h: entry.h, src: entry.src }
    if (entry.opacity !== undefined && entry.opacity !== null) {
      if (!isOpacity(entry.opacity)) throw new Error('白板图片无效')
      item.opacity = entry.opacity
    }
    if (entry.z !== undefined && entry.z !== null) {
      if (!isZ(entry.z)) throw new Error('白板图片无效')
      item.z = entry.z
    }
    return item
  })
}

function applyOptionalPageFields(source: any, target: Partial<BoardPage>, ids: Set<string>, totals: Totals) {
  if (source.theme !== undefined && source.theme !== null) {
    if (!VALID_THEMES.includes(source.theme)) throw new Error('不支持的白板背景主题')
    target.theme = source.theme
  }
  if (source.pattern !== undefined && source.pattern !== null) {
    if (!VALID_PATTERNS.includes(source.pattern)) throw new Error('不支持的白板辅助底纹')
    target.pattern = source.pattern
  }
  if (source.shapes !== undefined && source.shapes !== null) {
    const shapes = parseShapes(source.shapes, ids, totals)
    if (shapes.length) target.shapes = shapes
  }
  if (source.texts !== undefined && source.texts !== null) {
    const texts = parseTexts(source.texts, ids, totals)
    if (texts.length) target.texts = texts
  }
  if (source.images !== undefined && source.images !== null) {
    const images = parseImages(source.images, ids, totals)
    if (images.length) target.images = images
  }
}

export function parseDocument(text: string): WhiteboardDocument {
  if (new TextEncoder().encode(text).length > MAX_FILE_BYTES) throw new Error('白板文件不能超过 2 MB')
  const value = JSON.parse(text)
  if (!value || value.schemaVersion !== 1 || !isValidId(value.id) || value.width !== 1000 || value.height !== 600 ||
      typeof value.title !== 'string' || value.title.length > 100 || !Array.isArray(value.strokes)) {
    throw new Error('不支持的白板文件格式')
  }
  const ids = new Set<string>()
  const totals: Totals = { strokes: 0, points: 0, shapes: 0, texts: 0, images: 0 }
  const strokes = parseStrokes(value.strokes, ids, totals)
  const doc: WhiteboardDocument = { schemaVersion: 1, id: value.id, title: value.title, width: 1000, height: 600, strokes }
  applyOptionalPageFields(value, doc, ids, totals)

  if (value.pages !== undefined && value.pages !== null) {
    if (!Array.isArray(value.pages) || value.pages.length > MAX_EXTRA_PAGES) throw new Error('白板页数超出上限')
    const pageIds = new Set<string>()
    const pages: BoardPage[] = value.pages.map((rawPage: any) => {
      if (!rawPage || !isValidId(rawPage.id) || pageIds.has(rawPage.id) || !Array.isArray(rawPage.strokes)) {
        throw new Error('白板页面数据无效')
      }
      pageIds.add(rawPage.id)
      const page: BoardPage = { id: rawPage.id, strokes: parseStrokes(rawPage.strokes, ids, totals) }
      applyOptionalPageFields(rawPage, page, ids, totals)
      return page
    })
    if (pages.length) doc.pages = pages
  }
  // Reconstruct rather than retaining arbitrary imported fields or prototypes.
  return doc
}

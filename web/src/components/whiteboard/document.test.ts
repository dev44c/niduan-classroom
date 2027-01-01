import { describe, it, expect } from 'vitest'
import { createDocument, parseDocument, countPoints, extractPages, packPages, MAX_POINTS } from './document'

function fixture() {
  return { ...createDocument(), strokes: [{ id: 'stroke-1', tool: 'pen' as const, color: '#ffffff', width: 4, points: [[1, 2], [3, 4]] as [number, number][] }] }
}
describe('portable whiteboard documents', () => {
  it('round trips legacy v1 documents without relying on a desktop bridge or session', () => {
    const value = fixture()
    expect(parseDocument(JSON.stringify(value))).toEqual(value)
    expect(countPoints(value)).toBe(2)
  })
  it('round trips rich v2 teaching features (brushes, shapes, texts, theme, pattern, multi-page)', () => {
    const base = createDocument()
    const pages = extractPages(base)
    pages[0].theme = 'slate'
    pages[0].pattern = 'grid'
    pages[0].strokes = [{ id: 's-chalk', tool: 'pen', brush: 'chalk', seed: 42, color: '#f4f6ee', width: 8, points: [[-120, 80, 0.7], [1400, 900, 0.5]] }]
    pages[0].shapes = [{ id: 'sh-1', shape: 'axes', color: '#fde047', width: 3, x1: 100, y1: 100, x2: 500, y2: 400 }]
    pages[0].texts = [{ id: 'tx-1', x: 200, y: 150, text: 'y = x^2', color: '#f4f6ee', fontSize: 28, bold: true }]
    pages.push({ id: 'page-2', theme: 'whiteboard', pattern: 'english', strokes: [], shapes: [], texts: [], images: [] })
    const packed = packPages(base, pages)
    const parsed = parseDocument(JSON.stringify(packed))
    expect(parsed).toEqual(packed)
    expect(extractPages(parsed)).toHaveLength(2)
    expect(countPoints(parsed)).toBe(2)
  })
  it('rejects future schemas, invalid coordinates and duplicate stroke identities', () => {
    expect(() => parseDocument(JSON.stringify({ ...fixture(), schemaVersion: 2 }))).toThrow()
    const value = fixture()
    value.strokes[0].points = [[10001, 0]]
    expect(() => parseDocument(JSON.stringify(value))).toThrow()
    const duplicate = fixture()
    duplicate.strokes.push(duplicate.strokes[0])
    expect(() => parseDocument(JSON.stringify(duplicate))).toThrow()
  })
  it('round trips polygons, SVG paths, z-order, text alignment, and rejects unsafe path syntax', () => {
    const base = createDocument()
    const pages = extractPages(base)
    pages[0].shapes = [
      {
        id: 'poly-1',
        shape: 'polygon',
        color: '#38bdf8',
        fill: 'rgba(56,189,248,0.25)',
        width: 3,
        x1: 100,
        y1: 100,
        x2: 200,
        y2: 200,
        points: [[100, 100], [200, 100], [150, 200]],
        closed: true,
        z: 150,
      },
      {
        id: 'path-1',
        shape: 'path',
        d: 'M10 10 C40 0 60 80 100 50 Z',
        color: '#fde047',
        fill: '#fde047',
        noStroke: true,
        width: 0,
        x1: 10,
        y1: 0,
        x2: 100,
        y2: 80,
        opacity: 0.85,
        z: 250,
      },
    ]
    pages[0].texts = [
      { id: 'tx-c', x: 500, y: 120, text: '标题', color: '#f4f6ee', fontSize: 28, align: 'center', bg: 'rgba(0,0,0,0.4)', z: 600 },
    ]
    const packed = packPages(base, pages)
    const parsed = parseDocument(JSON.stringify(packed))
    expect(parsed).toEqual(packed)

    const bad = JSON.parse(JSON.stringify(packed))
    bad.shapes[1].d = 'M0 0 <script>alert(1)</script>'
    expect(() => parseDocument(JSON.stringify(bad))).toThrow()
  })
  it('bounds imported resources and strips unrecognized fields', () => {
    const value = fixture()
    expect(parseDocument(JSON.stringify({ ...value, token: 'not-a-document-field' }))).not.toHaveProperty('token')
    value.strokes[0].points = Array.from({ length: MAX_POINTS + 1 }, () => [0, 0])
    expect(() => parseDocument(JSON.stringify(value))).toThrow()
    expect(() => parseDocument('{bad json')).toThrow()
  })
})

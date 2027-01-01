// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import WhiteboardEditor from './WhiteboardEditor.vue'
import { createDocument, type WhiteboardDocument } from './document'
import { sortInkItems } from './engine/render'
import { computeSvgPathBounds, scaleSvgPath, translateSvgPath } from './engine/svgPath'

function makeFakeStream(label = 'PPT 演示窗口') {
  const stop = vi.fn()
  const listeners = new Map<string, Set<() => void>>()
  const track = {
    label,
    stop,
    getSettings: () => ({ width: 1280, height: 720, displaySurface: 'window' }),
    addEventListener: (ev: string, fn: () => void) => {
      if (!listeners.has(ev)) listeners.set(ev, new Set())
      listeners.get(ev)!.add(fn)
    },
    removeEventListener: (ev: string, fn: () => void) => {
      listeners.get(ev)?.delete(fn)
    },
    emitEnded: () => {
      listeners.get('ended')?.forEach(fn => fn())
    },
  }
  const stream = {
    getVideoTracks: () => [track],
    getTracks: () => [track],
  } as unknown as MediaStream
  return { stream, track, stop }
}

const origPlay = HTMLMediaElement.prototype.play
const origPause = HTMLMediaElement.prototype.pause
const origToDataURL = HTMLCanvasElement.prototype.toDataURL
const origGetContext = HTMLCanvasElement.prototype.getContext

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  vi.stubGlobal('requestAnimationFrame', () => 1)
  vi.stubGlobal('cancelAnimationFrame', () => {})
  vi.stubGlobal('isSecureContext', true)
  HTMLCanvasElement.prototype.setPointerCapture = vi.fn()
  HTMLCanvasElement.prototype.hasPointerCapture = () => false
  HTMLCanvasElement.prototype.releasePointerCapture = vi.fn()
  HTMLMediaElement.prototype.play = vi.fn().mockResolvedValue(undefined)
  HTMLMediaElement.prototype.pause = vi.fn()
  HTMLCanvasElement.prototype.toDataURL = vi.fn(() => 'data:image/jpeg;base64,/9j/4AAQSkZJRg==')
  HTMLCanvasElement.prototype.getContext = vi.fn(() => ({
    save: vi.fn(),
    restore: vi.fn(),
    setTransform: vi.fn(),
    translate: vi.fn(),
    scale: vi.fn(),
    rotate: vi.fn(),
    clearRect: vi.fn(),
    fillRect: vi.fn(),
    strokeRect: vi.fn(),
    drawImage: vi.fn(),
    beginPath: vi.fn(),
    closePath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    bezierCurveTo: vi.fn(),
    quadraticCurveTo: vi.fn(),
    rect: vi.fn(),
    ellipse: vi.fn(),
    arc: vi.fn(),
    fill: vi.fn(),
    stroke: vi.fn(),
    clip: vi.fn(),
    setLineDash: vi.fn(),
    fillText: vi.fn(),
    measureText: vi.fn(() => ({ width: 40 })),
  })) as unknown as typeof HTMLCanvasElement.prototype.getContext

  Object.defineProperty(HTMLVideoElement.prototype, 'readyState', { configurable: true, get: () => 4 })
  Object.defineProperty(HTMLVideoElement.prototype, 'videoWidth', { configurable: true, get: () => 1280 })
  Object.defineProperty(HTMLVideoElement.prototype, 'videoHeight', { configurable: true, get: () => 720 })
})

afterEach(() => {
  HTMLMediaElement.prototype.play = origPlay
  HTMLMediaElement.prototype.pause = origPause
  HTMLCanvasElement.prototype.toDataURL = origToDataURL
  HTMLCanvasElement.prototype.getContext = origGetContext
  vi.unstubAllGlobals()
})

describe('whiteboard SVG path & Z-order engine', () => {
  it('computes bounds, translates, and scales SVG paths accurately', () => {
    const d = 'M100 100 L200 100 Q250 150 200 200 Z'
    const bounds = computeSvgPathBounds(d)!
    expect(bounds.x).toBeCloseTo(100, 1)
    expect(bounds.y).toBeCloseTo(100, 1)
    expect(bounds.w).toBeGreaterThan(100)
    expect(bounds.h).toBeCloseTo(100, 1)

    const moved = translateSvgPath(d, 50, -25)
    expect(moved).toContain('M150 75')

    const scaled = scaleSvgPath('M100 100 L200 200', 100, 100, 2, 0.5)
    expect(scaled).toBe('M100 100 L300 150')
  })

  it('sorts ink items by explicit Z while preserving legacy order when z is absent', () => {
    const legacy = sortInkItems({
      shapes: [{ id: 'sh1', shape: 'rect', color: '#fff', width: 2, x1: 0, y1: 0, x2: 10, y2: 10 }],
      strokes: [{ id: 'st1', tool: 'pen', color: '#fff', width: 2, points: [[0, 0]] }],
      texts: [{ id: 'tx1', x: 0, y: 0, text: 'hi', color: '#fff', fontSize: 20 }],
    })
    expect(legacy.map(i => i.item.id)).toEqual(['sh1', 'st1', 'tx1'])

    const layered = sortInkItems({
      shapes: [
        { id: 'bg', shape: 'rect', color: '#fff', width: 2, x1: 0, y1: 0, x2: 100, y2: 100, z: 100 },
        { id: 'badge', shape: 'ellipse', color: '#fff', width: 2, x1: 10, y1: 10, x2: 30, y2: 30, z: 450 },
      ],
      strokes: [{ id: 'curve', tool: 'pen', color: '#fff', width: 2, points: [[0, 0]], z: 300 }],
      texts: [{ id: 'lbl', x: 0, y: 0, text: 'A', color: '#fff', fontSize: 20, z: 600 }],
    })
    expect(layered.map(i => i.item.id)).toEqual(['bg', 'curve', 'badge', 'lbl'])
  })
})

describe('whiteboard screen capture import & real-time live stream', () => {
  it('starts a display live stream, pauses, freezes a permanent image onto the board, and cleans up tracks on unmount', async () => {
    const fake = makeFakeStream('物理仿真演示')
    vi.stubGlobal('navigator', {
      ...navigator,
      mediaDevices: {
        getDisplayMedia: vi.fn().mockResolvedValue(fake.stream),
        getUserMedia: vi.fn().mockResolvedValue(fake.stream),
        enumerateDevices: vi.fn().mockResolvedValue([]),
      },
    })

    const wrapper = mount(WhiteboardEditor, { props: { modelValue: createDocument() } })

    // Open live stream popover and start display live stream
    await wrapper.get('[data-test="wb-live-btn"]').trigger('click')
    await wrapper.get('[data-test="wb-live-display-btn"]').trigger('click')
    await nextTick()
    await nextTick()

    expect(wrapper.find('[data-test="wb-live-bar"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="wb-live-bar"]').text()).toContain('物理仿真演示')

    // Pause live stream
    const pauseBtn = wrapper.findAll('[data-test="wb-live-bar"] button').find(b => b.text() === '暂停')!
    await pauseBtn.trigger('click')
    await nextTick()
    expect(wrapper.find('[data-test="wb-live-bar"]').text()).toContain('已暂停')

    // Freeze current live frame into a permanent whiteboard ImageItem
    const freezeBtn = wrapper.findAll('[data-test="wb-live-bar"] button').find(b => b.text() === '定格入板')!
    await freezeBtn.trigger('click')
    await nextTick()

    const emitted = wrapper.emitted('update:modelValue')
    expect(emitted).toBeTruthy()
    const doc = emitted![emitted!.length - 1][0] as WhiteboardDocument
    expect(doc.images).toHaveLength(1)
    expect(doc.images![0].src).toContain('data:image/')

    // Unmounting stops all MediaStream tracks cleanly
    wrapper.unmount()
    expect(fake.stop).toHaveBeenCalledTimes(1)
  })

  it('captures screen frame via getDisplayMedia and opens interactive crop modal for whiteboard import', async () => {
    const fake = makeFakeStream('数学题页面')
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => window.setTimeout(() => cb(performance.now()), 0))
    vi.stubGlobal('cancelAnimationFrame', (id: number) => window.clearTimeout(id))
    vi.stubGlobal('navigator', {
      ...navigator,
      mediaDevices: {
        getDisplayMedia: vi.fn().mockResolvedValue(fake.stream),
      },
    })

    const wrapper = mount(WhiteboardEditor, {
      props: { modelValue: createDocument() },
      global: {
        stubs: {
          ScreenCaptureModal: {
            props: ['visible', 'frame', 'busy'],
            emits: ['confirm', 'close', 'recapture'],
            template: '<div data-test="stub-capture-modal" v-if="visible && frame">modal</div>',
          },
        },
      },
    })

    await wrapper.get('[data-test="wb-media-btn"]').trigger('click')
    await wrapper.get('[data-test="wb-capture-screen-btn"]').trigger('click')
    // Wait for async captureScreenFrame + track cleanup
    await new Promise(r => setTimeout(r, 220))
    await nextTick()

    expect(fake.stop).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-test="stub-capture-modal"]').exists()).toBe(true)

    wrapper.unmount()
  })

  it('auto-restores fullscreen after display stream picker when previously fullscreen, and stays windowed otherwise', async () => {
    const fake = makeFakeStream('屏幕演示')
    vi.stubGlobal('navigator', {
      ...navigator,
      mediaDevices: {
        getDisplayMedia: vi.fn().mockResolvedValue(fake.stream),
        getUserMedia: vi.fn().mockResolvedValue(fake.stream),
        enumerateDevices: vi.fn().mockResolvedValue([]),
      },
    })

    // Case 1: Was natively fullscreen -> browser exits fullscreen for picker -> auto-restores
    let fsEl: Element | null = null
    Object.defineProperty(document, 'fullscreenElement', { configurable: true, get: () => fsEl })
    const wrapper = mount(WhiteboardEditor, { props: { modelValue: createDocument() } })
    const containerEl = wrapper.find('.whiteboard-editor').element as HTMLElement & {
      requestFullscreen: ReturnType<typeof vi.fn>
    }
    containerEl.requestFullscreen = vi.fn().mockImplementation(async () => {
      fsEl = containerEl
      document.dispatchEvent(new Event('fullscreenchange'))
    })

    await wrapper.get('[data-test="wb-fullscreen-btn"]').trigger('click')
    expect(containerEl.requestFullscreen).toHaveBeenCalledTimes(1)
    expect(wrapper.get('[data-test="wb-fullscreen-btn"]').text()).toContain('退出全屏')

    // Simulate browser dropping fullscreen when picker opens
    ;(navigator.mediaDevices.getDisplayMedia as ReturnType<typeof vi.fn>).mockImplementationOnce(async () => {
      fsEl = null
      document.dispatchEvent(new Event('fullscreenchange'))
      return fake.stream
    })

    await wrapper.get('[data-test="wb-live-btn"]').trigger('click')
    await wrapper.get('[data-test="wb-live-display-btn"]').trigger('click')
    await nextTick()
    await nextTick()
    await nextTick()

    expect(containerEl.requestFullscreen).toHaveBeenCalledTimes(2)
    expect(fsEl).toBe(containerEl)
    expect(wrapper.get('[data-test="wb-fullscreen-btn"]').text()).toContain('退出全屏')
    wrapper.unmount()

    // Case 2: Was NOT fullscreen -> must NOT auto-enter fullscreen
    fsEl = null
    const fake2 = makeFakeStream('窗口共享')
    ;(navigator.mediaDevices.getDisplayMedia as ReturnType<typeof vi.fn>).mockResolvedValueOnce(fake2.stream)
    const wrapper2 = mount(WhiteboardEditor, { props: { modelValue: createDocument() } })
    const containerEl2 = wrapper2.find('.whiteboard-editor').element as HTMLElement & {
      requestFullscreen: ReturnType<typeof vi.fn>
    }
    containerEl2.requestFullscreen = vi.fn().mockResolvedValue(undefined)

    await wrapper2.get('[data-test="wb-live-btn"]').trigger('click')
    await wrapper2.get('[data-test="wb-live-display-btn"]').trigger('click')
    await nextTick()
    await nextTick()

    expect(containerEl2.requestFullscreen).not.toHaveBeenCalled()
    expect(wrapper2.find('.whiteboard-editor').classes()).not.toContain('pseudo-fullscreen')
    expect(wrapper2.get('[data-test="wb-fullscreen-btn"]').text()).toContain('全屏')
    expect(wrapper2.get('[data-test="wb-fullscreen-btn"]').text()).not.toContain('退出全屏')
    wrapper2.unmount()
  })

  it('restores fullscreen after screen capture, teleports modal inside fullscreen host, and handles pseudo-fullscreen exit', async () => {
    const fake = makeFakeStream('截图窗口')
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => window.setTimeout(() => cb(performance.now()), 0))
    vi.stubGlobal('cancelAnimationFrame', (id: number) => window.clearTimeout(id))
    vi.stubGlobal('navigator', {
      ...navigator,
      mediaDevices: {
        getDisplayMedia: vi.fn().mockResolvedValue(fake.stream),
      },
    })

    let fsEl: Element | null = null
    Object.defineProperty(document, 'fullscreenElement', { configurable: true, get: () => fsEl })
    const origExitFs = document.exitFullscreen
    ;(document as Document & { exitFullscreen?: () => Promise<void> }).exitFullscreen = vi.fn().mockImplementation(async () => {
      fsEl = null
      document.dispatchEvent(new Event('fullscreenchange'))
    })

    try {
      let lastTeleportTo: unknown = null
      const wrapper = mount(WhiteboardEditor, {
        props: { modelValue: createDocument() },
        global: {
          stubs: {
            ScreenCaptureModal: {
              props: ['visible', 'frame', 'busy', 'teleportTo'],
              emits: ['confirm', 'close', 'recapture'],
              setup(props) {
                lastTeleportTo = props.teleportTo
                return {}
              },
              template: '<div data-test="stub-capture-modal" v-if="visible && frame">modal</div>',
            },
          },
        },
      })
      const containerEl = wrapper.find('.whiteboard-editor').element as HTMLElement & {
        requestFullscreen: ReturnType<typeof vi.fn>
      }
      let rejectNextFs = false
      containerEl.requestFullscreen = vi.fn().mockImplementation(async () => {
        if (rejectNextFs) throw new Error('User activation required')
        fsEl = containerEl
        document.dispatchEvent(new Event('fullscreenchange'))
      })

      await wrapper.get('[data-test="wb-fullscreen-btn"]').trigger('click')
      expect(fsEl).toBe(containerEl)

      // Reject native fullscreen once after capture to verify pseudo-fullscreen fallback + exit button
      rejectNextFs = true
      await wrapper.get('[data-test="wb-media-btn"]').trigger('click')
      await wrapper.get('[data-test="wb-capture-screen-btn"]').trigger('click')
      await new Promise(r => setTimeout(r, 220))
      await nextTick()

      expect(document.exitFullscreen).toHaveBeenCalledTimes(1)
      expect(containerEl.requestFullscreen).toHaveBeenCalledTimes(2)
      expect(wrapper.find('[data-test="stub-capture-modal"]').exists()).toBe(true)
      expect(lastTeleportTo).toBe(containerEl)
      expect(wrapper.find('.whiteboard-editor').classes()).toContain('pseudo-fullscreen')
      expect(wrapper.get('[data-test="wb-fullscreen-btn"]').text()).toContain('退出全屏')

      // Clicking 退出全屏 while in pseudo-fullscreen must exit cleanly without re-entering native fullscreen
      await wrapper.get('[data-test="wb-fullscreen-btn"]').trigger('click')
      expect(containerEl.requestFullscreen).toHaveBeenCalledTimes(2)
      expect(wrapper.find('.whiteboard-editor').classes()).not.toContain('pseudo-fullscreen')
      expect(wrapper.get('[data-test="wb-fullscreen-btn"]').text()).toContain('全屏')
      wrapper.unmount()
    } finally {
      ;(document as Document & { exitFullscreen?: () => Promise<void> }).exitFullscreen = origExitFs
    }
  })
})

describe('whiteboard selection, image move/resize cache invalidation, live isolation, and recolor', () => {
  it('redraws bgCacheCanvas when dragging, duplicating, freezing, and 8-handle resizing images without anchor drift', async () => {
    const rafQueue: FrameRequestCallback[] = []
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
      rafQueue.push(cb)
      return rafQueue.length
    })
    vi.stubGlobal('cancelAnimationFrame', () => {})
    const flushRaf = () => {
      const batch = rafQueue.splice(0, rafQueue.length)
      for (const cb of batch) cb(performance.now())
    }

    class FakeImage {
      complete = true
      naturalWidth = 400
      naturalHeight = 200
      onload: (() => void) | null = null
      private _src = ''
      get src() { return this._src }
      set src(v: string) { this._src = v }
    }
    vi.stubGlobal('Image', FakeImage)

    const bgDrawCalls: Array<{ x: number; y: number; w: number; h: number }> = []
    const origMockGetCtx = HTMLCanvasElement.prototype.getContext
    HTMLCanvasElement.prototype.getContext = vi.fn(function (this: HTMLCanvasElement, type: string) {
      const base = (origMockGetCtx as unknown as (t: string) => Record<string, unknown>).call(this, type)
      return {
        ...base,
        drawImage: vi.fn((img: unknown, dx: number, dy: number, dw?: number, dh?: number) => {
          if (img instanceof FakeImage && typeof dw === 'number' && typeof dh === 'number') {
            bgDrawCalls.push({ x: dx, y: dy, w: dw, h: dh })
          }
        }),
      }
    }) as unknown as typeof HTMLCanvasElement.prototype.getContext

    const doc = createDocument()
    doc.images = [{ id: 'img1', x: 100, y: 100, w: 200, h: 100, src: 'data:image/png;base64,AAAA' }]
    const wrapper = mount(WhiteboardEditor, { props: { modelValue: doc } })
    const canvas = wrapper.get('canvas.wb-canvas').element as HTMLCanvasElement
    canvas.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, right: 1000, bottom: 600, width: 1000, height: 600, toJSON: () => ({}) })

    flushRaf()
    expect(bgDrawCalls.some(c => c.x === 100 && c.y === 100 && c.w === 200 && c.h === 100)).toBe(true)

    // Switch to select tool, click image and drag (+80, +60)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'v' }))
    bgDrawCalls.length = 0
    canvas.dispatchEvent(new MouseEvent('pointerdown', { button: 0, clientX: 180, clientY: 150 }))
    canvas.dispatchEvent(new MouseEvent('pointermove', { clientX: 260, clientY: 210 }))
    canvas.dispatchEvent(new MouseEvent('pointerup'))
    flushRaf()
    await nextTick()

    let emitted = wrapper.emitted('update:modelValue')!
    let latestDoc = emitted[emitted.length - 1][0] as WhiteboardDocument
    expect(latestDoc.images![0]).toMatchObject({ x: 180, y: 160, w: 200, h: 100 })
    expect(bgDrawCalls.some(c => c.x === 180 && c.y === 160 && c.w === 200 && c.h === 100)).toBe(true)

    // Duplicate image -> drag the duplicated copy (+50, +40) -> verify cache redraws moved copy
    await wrapper.get('[data-test="wb-sel-dup-btn"]').trigger('click')
    flushRaf()
    emitted = wrapper.emitted('update:modelValue')!
    latestDoc = emitted[emitted.length - 1][0] as WhiteboardDocument
    expect(latestDoc.images).toHaveLength(2)
    expect(latestDoc.images![1]).toMatchObject({ x: 206, y: 186, w: 200, h: 100 })

    bgDrawCalls.length = 0
    canvas.dispatchEvent(new MouseEvent('pointerdown', { button: 0, clientX: 280, clientY: 230 }))
    canvas.dispatchEvent(new MouseEvent('pointermove', { clientX: 330, clientY: 270 }))
    canvas.dispatchEvent(new MouseEvent('pointerup'))
    flushRaf()

    emitted = wrapper.emitted('update:modelValue')!
    latestDoc = emitted[emitted.length - 1][0] as WhiteboardDocument
    expect(latestDoc.images![1]).toMatchObject({ x: 256, y: 226, w: 200, h: 100 })
    expect(bgDrawCalls.some(c => c.x === 256 && c.y === 226 && c.w === 200 && c.h === 100)).toBe(true)

    // Resize via bottom-right corner handle (456, 326) -> (556, 376) (1.5x proportional)
    bgDrawCalls.length = 0
    canvas.dispatchEvent(new MouseEvent('pointerdown', { button: 0, clientX: 456, clientY: 326 }))
    canvas.dispatchEvent(new MouseEvent('pointermove', { clientX: 556, clientY: 376 }))
    canvas.dispatchEvent(new MouseEvent('pointerup'))
    flushRaf()

    emitted = wrapper.emitted('update:modelValue')!
    latestDoc = emitted[emitted.length - 1][0] as WhiteboardDocument
    expect(latestDoc.images![1]).toMatchObject({ x: 256, y: 226, w: 300, h: 150 })
    expect(bgDrawCalls.some(c => c.x === 256 && c.y === 226 && c.w === 300 && c.h === 150)).toBe(true)

    // Resize via east edge midpoint handle (556, 301) -> (616, 301) (width-only stretch)
    bgDrawCalls.length = 0
    canvas.dispatchEvent(new MouseEvent('pointerdown', { button: 0, clientX: 556, clientY: 301 }))
    canvas.dispatchEvent(new MouseEvent('pointermove', { clientX: 616, clientY: 301 }))
    canvas.dispatchEvent(new MouseEvent('pointerup'))
    flushRaf()

    emitted = wrapper.emitted('update:modelValue')!
    latestDoc = emitted[emitted.length - 1][0] as WhiteboardDocument
    expect(latestDoc.images![1]).toMatchObject({ x: 256, y: 226, w: 360, h: 150 })

    // Drag NW corner (256, 226) past minimum size -> opposite anchor (616, 376) must NOT drift
    canvas.dispatchEvent(new MouseEvent('pointerdown', { button: 0, clientX: 256, clientY: 226 }))
    canvas.dispatchEvent(new MouseEvent('pointermove', { clientX: 610, clientY: 370 }))
    canvas.dispatchEvent(new MouseEvent('pointerup'))
    emitted = wrapper.emitted('update:modelValue')!
    latestDoc = emitted[emitted.length - 1][0] as WhiteboardDocument
    const resized = latestDoc.images![1]
    expect(resized.w).toBeGreaterThanOrEqual(24)
    expect(resized.h).toBeGreaterThanOrEqual(24)
    expect(resized.x + resized.w).toBeCloseTo(616, 1)
    expect(resized.y + resized.h).toBeCloseTo(376, 1)

    // Freeze from live stream and drag immediately -> moves the frozen image, not blank/live
    const fake = makeFakeStream('展台画面')
    vi.stubGlobal('navigator', {
      ...navigator,
      mediaDevices: {
        getDisplayMedia: vi.fn().mockResolvedValue(fake.stream),
        getUserMedia: vi.fn().mockResolvedValue(fake.stream),
        enumerateDevices: vi.fn().mockResolvedValue([]),
      },
    })
    await wrapper.get('[data-test="wb-live-btn"]').trigger('click')
    await wrapper.get('[data-test="wb-live-display-btn"]').trigger('click')
    await nextTick()
    await nextTick()
    const freezeBtn = wrapper.findAll('[data-test="wb-live-bar"] button').find(b => b.text() === '定格入板')!
    await freezeBtn.trigger('click')
    await nextTick()

    emitted = wrapper.emitted('update:modelValue')!
    latestDoc = emitted[emitted.length - 1][0] as WhiteboardDocument
    expect(latestDoc.images).toHaveLength(3)
    const frozenBefore = { ...latestDoc.images![2] }
    const cx = frozenBefore.x + frozenBefore.w / 2
    const cy = frozenBefore.y + frozenBefore.h / 2

    bgDrawCalls.length = 0
    canvas.dispatchEvent(new MouseEvent('pointerdown', { button: 0, clientX: cx, clientY: cy }))
    canvas.dispatchEvent(new MouseEvent('pointermove', { clientX: cx + 90, clientY: cy + 50 }))
    canvas.dispatchEvent(new MouseEvent('pointerup'))
    flushRaf()

    emitted = wrapper.emitted('update:modelValue')!
    latestDoc = emitted[emitted.length - 1][0] as WhiteboardDocument
    expect(latestDoc.images![2].x).toBeCloseTo(frozenBefore.x + 90, 1)
    expect(latestDoc.images![2].y).toBeCloseTo(frozenBefore.y + 50, 1)
    expect(bgDrawCalls.some(c => Math.abs(c.x - (frozenBefore.x + 90)) < 1 && Math.abs(c.y - (frozenBefore.y + 50)) < 1)).toBe(true)

    wrapper.unmount()
  })

  it('hides standard selection bar when selecting a live stream and optimizes image vs ink actions + recolor popover', async () => {
    const fake = makeFakeStream('物理课件')
    vi.stubGlobal('navigator', {
      ...navigator,
      mediaDevices: {
        getDisplayMedia: vi.fn().mockResolvedValue(fake.stream),
        getUserMedia: vi.fn().mockResolvedValue(fake.stream),
        enumerateDevices: vi.fn().mockResolvedValue([]),
      },
    })

    // 1. Live stream selection never shows normal selection bar (置顶/置底/复制/改色/删除)
    const wrapper = mount(WhiteboardEditor, { props: { modelValue: createDocument() } })
    const canvas = wrapper.get('canvas.wb-canvas').element as HTMLCanvasElement
    canvas.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, right: 1000, bottom: 600, width: 1000, height: 600, toJSON: () => ({}) })

    await wrapper.get('[data-test="wb-live-btn"]').trigger('click')
    await wrapper.get('[data-test="wb-live-display-btn"]').trigger('click')
    await nextTick()
    await nextTick()

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'v' }))
    canvas.dispatchEvent(new MouseEvent('pointerdown', { button: 0, clientX: 500, clientY: 300 }))
    canvas.dispatchEvent(new MouseEvent('pointermove', { clientX: 540, clientY: 330 }))
    canvas.dispatchEvent(new MouseEvent('pointerup'))
    await nextTick()

    expect(wrapper.find('[data-test="wb-live-bar"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="wb-selection-bar"]').exists()).toBe(false)
    expect(wrapper.emitted('update:modelValue')).toBeUndefined()
    wrapper.unmount()

    // 2. Single image hides 改色 and 置顶/置底; duplicating to 2 images shows 置顶/置底 (not 改色) and reorders doc.images
    const doc2 = createDocument()
    doc2.images = [{ id: 'im1', x: 100, y: 100, w: 160, h: 120, src: 'data:image/png;base64,AAAA' }]
    doc2.strokes = [{ id: 'st1', tool: 'pen', color: '#f4f6ee', width: 4, points: [[400, 200], [460, 240]] }]
    doc2.shapes = [{ id: 'sh1', shape: 'rect', color: '#38bdf8', fill: 'rgba(56,189,248,0.16)', width: 3, x1: 400, y1: 260, x2: 520, y2: 340 }]
    doc2.texts = [{ id: 'tx1', x: 410, y: 370, text: '重点公式', color: '#fde047', fontSize: 24 }]

    const wrapper2 = mount(WhiteboardEditor, { props: { modelValue: doc2 } })
    const canvas2 = wrapper2.get('canvas.wb-canvas').element as HTMLCanvasElement
    canvas2.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, right: 1000, bottom: 600, width: 1000, height: 600, toJSON: () => ({}) })

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'v' }))
    canvas2.dispatchEvent(new MouseEvent('pointerdown', { button: 0, clientX: 150, clientY: 150 }))
    canvas2.dispatchEvent(new MouseEvent('pointerup'))
    await nextTick()

    expect(wrapper2.find('[data-test="wb-selection-bar"]').exists()).toBe(true)
    expect(wrapper2.find('[data-test="wb-sel-dup-btn"]').exists()).toBe(true)
    expect(wrapper2.find('[data-test="wb-sel-del-btn"]').exists()).toBe(true)
    expect(wrapper2.find('[data-test="wb-sel-recolor-btn"]').exists()).toBe(false)
    expect(wrapper2.find('[data-test="wb-sel-front-btn"]').exists()).toBe(false)
    expect(wrapper2.find('[data-test="wb-sel-back-btn"]').exists()).toBe(false)

    // Duplicate image -> 置顶/置底 appear, 改色 remains hidden, clicking 置底 moves copy to front of array
    await wrapper2.get('[data-test="wb-sel-dup-btn"]').trigger('click')
    await nextTick()
    expect(wrapper2.find('[data-test="wb-sel-front-btn"]').exists()).toBe(true)
    expect(wrapper2.find('[data-test="wb-sel-back-btn"]').exists()).toBe(true)
    expect(wrapper2.find('[data-test="wb-sel-recolor-btn"]').exists()).toBe(false)

    let emitted2 = wrapper2.emitted('update:modelValue')!
    const dupId = (emitted2[emitted2.length - 1][0] as WhiteboardDocument).images![1].id
    await wrapper2.get('[data-test="wb-sel-back-btn"]').trigger('click')
    emitted2 = wrapper2.emitted('update:modelValue')!
    const reorderedImages = (emitted2[emitted2.length - 1][0] as WhiteboardDocument).images!
    expect(reorderedImages[0].id).toBe(dupId)
    expect(reorderedImages[1].id).toBe('im1')

    // 3. Marquee-select ink items (stroke, filled shape, text) -> recolor via palette popover + Ctrl+Z undo
    canvas2.dispatchEvent(new MouseEvent('pointerdown', { button: 0, clientX: 380, clientY: 180 }))
    canvas2.dispatchEvent(new MouseEvent('pointermove', { clientX: 540, clientY: 420 }))
    canvas2.dispatchEvent(new MouseEvent('pointerup'))
    await nextTick()

    expect(wrapper2.find('[data-test="wb-sel-recolor-btn"]').exists()).toBe(true)
    expect(wrapper2.find('[data-test="wb-sel-color-popover"]').exists()).toBe(false)

    await wrapper2.get('[data-test="wb-sel-recolor-btn"]').trigger('click')
    expect(wrapper2.find('[data-test="wb-sel-color-popover"]').exists()).toBe(true)

    await wrapper2.get('[aria-label="修改颜色为 #fb7185"]').trigger('click')
    emitted2 = wrapper2.emitted('update:modelValue')!
    const recoloredDoc = emitted2[emitted2.length - 1][0] as WhiteboardDocument
    expect(recoloredDoc.strokes[0].color).toBe('#fb7185')
    expect(recoloredDoc.shapes![0].color).toBe('#fb7185')
    expect(recoloredDoc.shapes![0].fill).toBe('rgba(251,113,133,0.16)')
    expect(recoloredDoc.texts![0].color).toBe('#fb7185')

    // Undo restores previous colors cleanly
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'z', ctrlKey: true }))
    emitted2 = wrapper2.emitted('update:modelValue')!
    const undoneDoc = emitted2[emitted2.length - 1][0] as WhiteboardDocument
    expect(undoneDoc.strokes[0].color).toBe('#f4f6ee')
    expect(undoneDoc.shapes![0].color).toBe('#38bdf8')
    expect(undoneDoc.shapes![0].fill).toBe('rgba(56,189,248,0.16)')
    expect(undoneDoc.texts![0].color).toBe('#fde047')

    wrapper2.unmount()
  })
})

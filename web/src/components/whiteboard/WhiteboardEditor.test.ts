// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import WhiteboardEditor from './WhiteboardEditor.vue'
import { createDocument } from './document'

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  vi.stubGlobal('requestAnimationFrame', () => 1)
  vi.stubGlobal('cancelAnimationFrame', () => {})
  HTMLCanvasElement.prototype.setPointerCapture = vi.fn()
  HTMLCanvasElement.prototype.hasPointerCapture = () => false
  HTMLCanvasElement.prototype.releasePointerCapture = vi.fn()
})
afterEach(() => vi.unstubAllGlobals())

describe('shared whiteboard editor', () => {
  it('keeps an in-progress local stroke when remote strokes arrive and emits only the completed stroke', async () => {
    const value = createDocument()
    const wrapper = mount(WhiteboardEditor, { props: { modelValue: value, collaborative: true, allowEraser: false, allowFiles: false } })
    const canvas = wrapper.get('canvas').element
    canvas.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, right: 1000, bottom: 600, width: 1000, height: 600, toJSON: () => ({}) })
    canvas.dispatchEvent(new MouseEvent('pointerdown', { button: 0, clientX: 10, clientY: 20 }))
    const remote = { id: 'remote', tool: 'pen' as const, color: '#ffffff', width: 4, points: [[1, 2] as [number, number]] }
    await wrapper.setProps({ modelValue: { ...value, strokes: [remote] } })
    canvas.dispatchEvent(new MouseEvent('pointerup'))
    expect(wrapper.emitted('stroke')).toHaveLength(1)
    expect(wrapper.emitted('update:modelValue')?.[0][0]).toMatchObject({ strokes: [remote, expect.objectContaining({ points: [[10, 20]] })] })
    expect(wrapper.text()).not.toContain('橡皮')
    expect(wrapper.text()).not.toContain('清空')
    expect(wrapper.text()).not.toContain('重做')
    wrapper.unmount()
  })
  it('does not capture or mutate in readonly mode', async () => {
    const wrapper = mount(WhiteboardEditor, { props: { readonly: true } })
    wrapper.get('canvas').element.dispatchEvent(new MouseEvent('pointerdown', { button: 0 }))
    wrapper.get('canvas').element.dispatchEvent(new MouseEvent('pointerup'))
    expect(HTMLCanvasElement.prototype.setPointerCapture).not.toHaveBeenCalled()
    expect(wrapper.emitted('update:modelValue')).toBeUndefined()
    expect(wrapper.text()).not.toContain('清空')
    wrapper.unmount()
  })
  it('can undo a clear without altering the supplied document', async () => {
    const value = createDocument()
    value.strokes = [{ id: 'line', tool: 'pen', color: '#ffffff', width: 4, points: [[0, 0]] }]
    const wrapper = mount(WhiteboardEditor, { props: { modelValue: value } })
    const button = (text: string) => wrapper.findAll('button').find(item => item.text() === text)!
    await button('清空').trigger('click')
    expect(wrapper.text()).toContain('0 笔')
    expect(value.strokes).toHaveLength(1)
    await button('撤销').trigger('click')
    expect(wrapper.text()).toContain('1 笔')
    expect(wrapper.emitted('update:modelValue')).toHaveLength(2)
    wrapper.unmount()
  })
  it('disables browser file actions for the desktop host', () => {
    const wrapper = mount(WhiteboardEditor, { props: { allowFiles: false } })
    expect(wrapper.find('input[type=file]').exists()).toBe(false)
    expect(wrapper.findAll('button').some(button => button.text() === '保存文件')).toBe(false)
    expect(wrapper.text()).toContain('画笔')
    wrapper.unmount()
  })
  it('blocks native contextmenu and touch callout on canvas to prevent Save Image popups on touchscreens', () => {
    const wrapper = mount(WhiteboardEditor)
    const canvas = wrapper.get('canvas').element
    const ctxEvt = new MouseEvent('contextmenu', { bubbles: true, cancelable: true })
    canvas.dispatchEvent(ctxEvt)
    expect(ctxEvt.defaultPrevented).toBe(true)
    const touchEvt = new Event('touchstart', { bubbles: true, cancelable: true })
    canvas.dispatchEvent(touchEvt)
    expect(touchEvt.defaultPrevented).toBe(true)
    wrapper.unmount()
  })
  it('captures all coalesced high-frequency samples and pointerup endpoint for smooth fast curves', () => {
    const wrapper = mount(WhiteboardEditor, { props: { modelValue: createDocument() } })
    const canvas = wrapper.get('canvas').element
    canvas.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, right: 1000, bottom: 600, width: 1000, height: 600, toJSON: () => ({}) })
    canvas.dispatchEvent(new MouseEvent('pointerdown', { button: 0, clientX: 540, clientY: 100 }))
    const moveEvt = new MouseEvent('pointermove', { clientX: 530, clientY: 320 }) as MouseEvent & { getCoalescedEvents?: () => Array<{ clientX: number; clientY: number; pointerType: string; pressure: number }> }
    moveEvt.getCoalescedEvents = () => [
      { clientX: 470, clientY: 140, pointerType: 'touch', pressure: 0.5 },
      { clientX: 510, clientY: 210, pointerType: 'touch', pressure: 0.5 },
      { clientX: 550, clientY: 270, pointerType: 'touch', pressure: 0.5 },
      { clientX: 530, clientY: 320, pointerType: 'touch', pressure: 0.5 },
    ]
    canvas.dispatchEvent(moveEvt)
    canvas.dispatchEvent(new MouseEvent('pointerup', { clientX: 460, clientY: 350 }))
    const emitted = wrapper.emitted('update:modelValue')
    expect(emitted).toBeTruthy()
    const pts = (emitted![0][0] as any).strokes[0].points
    expect(pts).toEqual([[540, 100], [470, 140], [510, 210], [550, 270], [530, 320], [460, 350]])
    wrapper.unmount()
  })
})

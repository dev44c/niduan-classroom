// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest'
import { ref } from 'vue'

type Rect = Pick<DOMRect, 'left' | 'top' | 'right' | 'bottom'>

function mouse(type: string, x: number, y: number, init: MouseEventInit = {}) {
  return new MouseEvent(type, { bubbles: true, clientX: x, clientY: y, ...init })
}

function card(id: string, rect: Rect) {
  const el = document.createElement('div')
  el.className = 'device-card'
  el.dataset.deviceId = id
  el.getBoundingClientRect = () => ({ ...rect } as DOMRect)
  return el
}

afterEach(() => {
  document.body.replaceChildren()
  document.body.classList.remove('box-selecting-active')
})

describe('useDeviceBoxSelection', () => {
  it('replaces selection with the cards intersecting a plain drag', async () => {
    const modulePath = '../useDeviceBoxSelection'
    const module = await import(/* @vite-ignore */ modulePath).catch(() => null)
    expect(module?.useDeviceBoxSelection).toBeTypeOf('function')

    const grid = document.createElement('div')
    grid.append(card('a', { left: 20, top: 20, right: 60, bottom: 60 }))
    grid.append(card('b', { left: 100, top: 20, right: 140, bottom: 60 }))
    document.body.append(grid)
    const selected = ref(['existing'])
    const selection = module!.useDeviceBoxSelection({
      container: ref(grid),
      cardSelector: '.device-card[data-device-id]',
      enabled: () => true,
      selectedIds: () => selected.value,
      replaceSelectedIds: (ids: string[]) => { selected.value = ids },
    })

    grid.addEventListener('mousedown', selection.onMouseDown)
    grid.dispatchEvent(mouse('mousedown', 10, 10))
    window.dispatchEvent(mouse('mousemove', 80, 80))

    expect(selected.value).toEqual(['a'])
    expect(selection.active.value).toBe(true)
    selection.cleanup()
  })

  it('adds to Ctrl drag, ignores interactive targets, and cleans up on mouseup', async () => {
    const modulePath = '../useDeviceBoxSelection'
    const module = await import(/* @vite-ignore */ modulePath).catch(() => null)
    expect(module?.useDeviceBoxSelection).toBeTypeOf('function')

    const grid = document.createElement('div')
    const button = document.createElement('button')
    grid.append(button, card('b', { left: 20, top: 20, right: 60, bottom: 60 }))
    document.body.append(grid)
    const selected = ref(['existing'])
    const selection = module!.useDeviceBoxSelection({
      container: ref(grid),
      cardSelector: '.device-card[data-device-id]',
      enabled: () => true,
      selectedIds: () => selected.value,
      replaceSelectedIds: (ids: string[]) => { selected.value = ids },
      interactiveSelector: 'button',
    })

    grid.addEventListener('mousedown', selection.onMouseDown)
    grid.dispatchEvent(mouse('mousedown', 10, 10, { ctrlKey: true }))
    window.dispatchEvent(mouse('mousemove', 80, 80))
    expect(selected.value).toEqual(['existing', 'b'])
    window.dispatchEvent(mouse('mouseup', 80, 80))
    expect(selection.active.value).toBe(false)
    expect(document.body.classList.contains('box-selecting-active')).toBe(false)

    button.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 }))
    expect(selected.value).toEqual(['existing', 'b'])
    selection.cleanup()
  })
})

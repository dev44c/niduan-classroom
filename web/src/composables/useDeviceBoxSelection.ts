import { computed, onBeforeUnmount, ref, type ComputedRef, type Ref } from 'vue'

export interface DeviceBoxSelectionOptions {
  container: Ref<HTMLElement | null>
  cardSelector: string
  enabled: () => boolean
  selectedIds: () => string[]
  replaceSelectedIds: (ids: string[]) => void
  interactiveSelector?: string
}

const DRAG_THRESHOLD = 4

export function useDeviceBoxSelection(options: DeviceBoxSelectionOptions): {
  active: Ref<boolean>
  selectionStyle: ComputedRef<Record<string, string>>
  onMouseDown: (event: MouseEvent) => void
  cleanup: () => void
} {
  const active = ref(false)
  const startX = ref(0)
  const startY = ref(0)
  const currentX = ref(0)
  const currentY = ref(0)
  let selecting = false
  let preExisting: string[] = []

  const selectionStyle = computed(() => {
    const left = Math.min(startX.value, currentX.value)
    const top = Math.min(startY.value, currentY.value)
    return {
      left: `${left}px`,
      top: `${top}px`,
      width: `${Math.abs(currentX.value - startX.value)}px`,
      height: `${Math.abs(currentY.value - startY.value)}px`,
    }
  })

  function cleanup() {
    selecting = false
    active.value = false
    document.body.classList.remove('box-selecting-active')
    window.removeEventListener('mousemove', onWindowMouseMove)
    window.removeEventListener('mouseup', onWindowMouseUp)
  }

  function updateSelection() {
    const container = options.container.value
    if (!container) return
    const left = Math.min(startX.value, currentX.value)
    const top = Math.min(startY.value, currentY.value)
    const right = Math.max(startX.value, currentX.value)
    const bottom = Math.max(startY.value, currentY.value)
    const ids = new Set(preExisting)

    container.querySelectorAll<HTMLElement>(options.cardSelector).forEach((card) => {
      const rect = card.getBoundingClientRect()
      if (rect.right > left && rect.left < right && rect.bottom > top && rect.top < bottom) {
        const id = card.dataset.deviceId
        if (id) ids.add(id)
      }
    })
    options.replaceSelectedIds([...ids])
  }

  function onWindowMouseMove(event: MouseEvent) {
    if (!selecting) return
    currentX.value = event.clientX
    currentY.value = event.clientY
    if (!active.value) {
      const movedX = Math.abs(currentX.value - startX.value)
      const movedY = Math.abs(currentY.value - startY.value)
      if (movedX < DRAG_THRESHOLD && movedY < DRAG_THRESHOLD) return
      active.value = true
    }
    updateSelection()
  }

  function onWindowMouseUp() {
    cleanup()
  }

  function onMouseDown(event: MouseEvent) {
    if (event.button !== 0 || !options.enabled()) return
    const container = options.container.value
    const target = event.target as HTMLElement | null
    if (!container || !target || !container.contains(target)) return
    if (options.interactiveSelector && target.closest(options.interactiveSelector)) return

    event.preventDefault()
    selecting = true
    startX.value = event.clientX
    startY.value = event.clientY
    currentX.value = event.clientX
    currentY.value = event.clientY
    active.value = false
    preExisting = event.ctrlKey || event.metaKey ? [...options.selectedIds()] : []
    if (!preExisting.length) options.replaceSelectedIds([])

    document.body.classList.add('box-selecting-active')
    window.addEventListener('mousemove', onWindowMouseMove)
    window.addEventListener('mouseup', onWindowMouseUp)
  }

  onBeforeUnmount(cleanup)

  return { active, selectionStyle, onMouseDown, cleanup }
}

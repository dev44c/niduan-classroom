import { watch, onBeforeUnmount, type Ref } from 'vue'

/**
 * 把菜单坐标限定在视口内,确保菜单完整可见、不被屏幕边缘遮挡。
 *
 * 算法:
 *   - 若菜单右侧/底部溢出,先尝试向左/上平移,使菜单刚好贴边 (留 `margin` 像素)。
 *   - 若菜单本身比视口还宽/高 (极端长菜单 / 小窗口),把起点钉到 margin,
 *     再靠全局 .context-menu 的 max-height + overflow-y: auto 让菜单内部滚动。
 *
 * 使用前提:菜单 DOM 已渲染 (在 nextTick 内调用以获取 getBoundingClientRect)。
 */
export function clampMenuPosition(
  menuEl: HTMLElement,
  desiredX: number,
  desiredY: number,
  margin = 4,
): { x: number; y: number } {
  const rect = menuEl.getBoundingClientRect()
  const vw = window.innerWidth
  const vh = window.innerHeight
  let x = desiredX
  let y = desiredY
  if (x + rect.width + margin > vw) x = vw - rect.width - margin
  if (y + rect.height + margin > vh) y = vh - rect.height - margin
  if (x < margin) x = margin
  if (y < margin) y = margin
  return { x, y }
}


/**
 * 右键菜单统一关闭行为:
 * - 菜单外部任意 mousedown / contextmenu / wheel 立即关闭
 * - Esc 关闭
 * - 任意滚动事件关闭 (菜单与页面脱离,不会跟随)
 * - 用 mousedown (capture 模式) 而非 click,避免被父级 e.preventDefault() 阻断 click 事件链
 *   (Dashboard 框选实现里就有 `@mousedown` + preventDefault,导致 document.click 听不到点击)
 *
 * 用法:
 *   const ctx = reactive({ visible: false, x: 0, y: 0 })
 *   useContextMenuDismiss(toRef(ctx, 'visible'), () => { ctx.visible = false })
 *
 * 菜单 DOM 必须带 ``.context-menu`` class (或通过 menuSelector 传入自定义选择器),
 * 否则点击菜单本体也会触发关闭。
 */
export function useContextMenuDismiss(
  visible: Ref<boolean>,
  close: () => void,
  options: { menuSelector?: string } = {},
) {
  const sel = options.menuSelector || '.context-menu'

  function isInsideMenu(e: Event): boolean {
    const t = e.target as HTMLElement | null
    return !!(t && t.closest(sel))
  }

  function onDocPointerDown(e: MouseEvent) {
    if (isInsideMenu(e)) return
    close()
  }

  function onDocContextMenu(e: MouseEvent) {
    // 菜单外部再次右键:先关闭当前菜单,放行让目标元素的 @contextmenu 处理器开新菜单
    if (isInsideMenu(e)) return
    close()
  }

  function onKey(e: KeyboardEvent) {
    if (e.key === 'Escape') close()
  }

  function onScroll() {
    close()
  }

  function onWheel(e: WheelEvent) {
    if (isInsideMenu(e)) return
    close()
  }

  let attached = false
  function attach() {
    if (attached) return
    attached = true
    document.addEventListener('mousedown', onDocPointerDown, true)
    document.addEventListener('contextmenu', onDocContextMenu, true)
    document.addEventListener('wheel', onWheel, true)
    document.addEventListener('keydown', onKey)
    window.addEventListener('scroll', onScroll, true)
    window.addEventListener('blur', close)
  }

  function detach() {
    if (!attached) return
    attached = false
    document.removeEventListener('mousedown', onDocPointerDown, true)
    document.removeEventListener('contextmenu', onDocContextMenu, true)
    document.removeEventListener('wheel', onWheel, true)
    document.removeEventListener('keydown', onKey)
    window.removeEventListener('scroll', onScroll, true)
    window.removeEventListener('blur', close)
  }

  watch(
    visible,
    (v) => {
      if (v) {
        // 推到下一 tick 再挂载,跳过当前正在分发的 contextmenu / mousedown 事件,
        // 避免"刚打开就立刻被自己关掉"
        setTimeout(attach, 0)
      } else {
        detach()
      }
    },
    { immediate: true },
  )

  onBeforeUnmount(detach)
}

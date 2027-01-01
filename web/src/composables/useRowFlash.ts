// 表格行定位闪烁(复用考勤页 row-locate-flash 模式;动画类在 styles/index.scss 全局声明)。
import { ref, nextTick, type Ref } from 'vue'

export function useRowFlash(tableRef: Ref<any>) {
  const flashId = ref<number | string>(0)
  let timer: ReturnType<typeof setTimeout> | null = null

  function rowClassName({ row }: { row: any }): string {
    return row?.id === flashId.value ? 'row-locate-flash' : ''
  }

  /** 目标行加高亮类 + 平滑滚动到视口中央,3.2s 后自动清除。须在列表加载完成后调用。 */
  async function flash(id: number | string) {
    flashId.value = id
    if (timer) clearTimeout(timer)
    timer = setTimeout(() => { flashId.value = 0 }, 3200)
    await nextTick()
    const el = tableRef.value?.$el as HTMLElement | undefined
    el?.querySelector('.row-locate-flash')?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }

  return { flashId, rowClassName, flash }
}

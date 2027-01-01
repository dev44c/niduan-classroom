// 按 id 的"请求在途"状态集合:表格/标签列表里按行的开关、删除按钮共用。
// run(id, fn) 在该 id 已有请求在途时直接忽略(防重放),完成后自动清除;
// 模板用 isBusy(id) 绑定 :loading / :disabled / :closable。
// 注意:不同实体的数字 id 可能撞车,各建实例、不要跨表共用。
import { reactive } from 'vue'

type BusyKey = number | string

export function useBusyIds() {
  const busySet = reactive(new Set<BusyKey>())

  function isBusy(id: BusyKey): boolean {
    return busySet.has(id)
  }

  async function run(id: BusyKey, fn: () => Promise<unknown>): Promise<void> {
    if (busySet.has(id)) return
    busySet.add(id)
    try {
      await fn()
    } finally {
      busySet.delete(id)
    }
  }

  return { isBusy, run }
}

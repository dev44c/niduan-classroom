/**
 * 表单自动草稿（auto-save / 防丢失）。
 *
 * 场景：题库 / 试卷 / 课后作业等创建/编辑表单里，老师输入到一半切了浏览器标签页、
 * 切了导航标签页、或手滑刷新了页面 —— 现有实现会把已填内容丢光。本 composable 把
 * 正在编辑的表单内容（防抖后）写进 localStorage，按一个稳定的 form key 归档：
 *
 *   - 切标签页：localStorage 天然跨标签共享，回来内容还在（若组件被 keep-alive 缓存
 *     则内容本就保留；若被卸载重挂，靠下面的"还原提示"兜底）。
 *   - 意外刷新：组件重挂，检测到有与初始数据不同的草稿 → 弹框询问是否还原。
 *
 * 设计要点：
 *   - **3 天 TTL**：每条草稿带时间戳，加载时忽略并清理 > 3 天的草稿。
 *   - **每个 key 最多保留 3 条历史快照**（环形，超出淘汰最旧的）；还原时取最新一条。
 *   - **保存成功后清空**该 key 的全部草稿，避免下次再提示还原已落库的内容。
 *   - **全局清理**：`purgeExpiredDrafts()` 扫掉所有过期 / 超量的条目，防止 localStorage
 *     无限膨胀（可在应用启动时调用一次）。
 *
 * 用法：
 * ```ts
 * const form = reactive({ title: '', description: '' })
 * const autosave = useFormAutosave('exam.bank.new', form, {
 *   // 何时算"有内容"（空表单不存草稿、不提示还原）
 *   isEmpty: (d) => !d.title && !d.description,
 *   // 表单加载完初始数据后调用，建立"初始基线"。草稿与基线相同则不提示还原。
 * })
 * // 数据加载完毕（编辑模式 loadExisting / 新建模式 resetForm 之后）：
 * await autosave.maybeRestore(form)   // 弹框询问 + 还原；新建模式同样可调用
 * // 保存成功后：
 * autosave.clear()
 * ```
 */
import { watch, onBeforeUnmount, type WatchStopHandle } from 'vue'
import { ElMessageBox } from 'element-plus'

/** localStorage 键前缀，所有草稿条目共用，便于全局清理。 */
const STORAGE_PREFIX = 'form-draft:'
/** 草稿存活时长（毫秒）：3 天。 */
const DEFAULT_TTL_MS = 3 * 24 * 60 * 60 * 1000
/** 每个 form key 最多保留的历史快照数。 */
const DEFAULT_MAX_DRAFTS = 3
/** 默认防抖间隔（毫秒）。 */
const DEFAULT_DEBOUNCE_MS = 800

/** 单条草稿快照。 */
interface DraftSnapshot<T> {
  /** 写入时间戳（Date.now()）。 */
  ts: number
  /** 表单数据的深拷贝。 */
  data: T
}

/** 一个 form key 下的草稿集合（最新的排在末尾）。 */
interface DraftBucket<T> {
  /** 最近 N 条快照，时间升序（末尾最新）。 */
  snapshots: DraftSnapshot<T>[]
}

/** useFormAutosave 选项。 */
export interface FormAutosaveOptions<T> {
  /**
   * 仅持久化"用户可编辑字段"的投影函数。表单 reactive 常混入 `visible` / `saving` /
   * `id` 等 UI 状态，不该进草稿（也不该被还原覆盖）。返回的对象就是落盘 + 还原的范围；
   * 还原时按返回对象的 key 逐一 `Object.assign` 回表单。默认整对象原样持久化。
   */
  serialize?: (data: T) => Partial<T>
  /**
   * 自定义还原应用方式。默认 `maybeRestore` 直接对表单做 `Object.assign(target, draft)`，
   * 这对「顶层字段都是基本类型 / 数组」的表单没问题；但当表单里嵌了**已是响应式**的子对象
   * （如 `reactive({ form })`），`Object.assign` 会用普通对象替换掉那个响应式引用、断开
   * 模板绑定。这种情况下传入 `onRestore`，由调用方把草稿逐字段合并进既有响应式对象。
   */
  onRestore?: (draft: Partial<T>, target: T) => void
  /** 判断表单是否为"空"（空表单不写草稿、不提示还原）。默认：永不为空。 */
  isEmpty?: (data: T) => boolean
  /** 防抖间隔（毫秒），默认 800。 */
  debounceMs?: number
  /** 草稿 TTL（毫秒），默认 3 天。 */
  ttlMs?: number
  /** 每个 key 最多保留的历史快照数，默认 3。 */
  maxDrafts?: number
  /** 还原确认框文案，默认「检测到上次未保存的草稿，是否恢复？」。 */
  confirmMessage?: string
}

/** useFormAutosave 返回的 API。 */
export interface FormAutosave<T> {
  /**
   * 若存在「与当前表单内容不同」的有效草稿，弹框询问是否还原：
   *  - 确认 → 把最新草稿合并进 `target`（就地 Object.assign），并返回 true。
   *  - 取消 → 丢弃该 key 的全部草稿，返回 false。
   *  - 无可还原草稿 → 直接返回 false，不弹框。
   * 通常在表单数据加载完成（编辑模式拉到既有数据 / 新建模式重置）后调用一次。
   */
  maybeRestore: (target: T) => Promise<boolean>
  /** 立即把当前表单内容写入一条草稿（绕过防抖）。一般不用手动调。 */
  save: () => void
  /** 清空该 form key 的全部草稿（保存 / 提交成功后调用）。 */
  clear: () => void
  /** 暂停自动保存（如关闭对话框时）。 */
  pause: () => void
  /** 恢复自动保存。 */
  resume: () => void
}

/** 安全 JSON 解析，失败返回 null（坏数据当作不存在）。 */
function safeParse<T>(raw: string | null): DraftBucket<T> | null {
  if (!raw) return null
  try {
    const obj = JSON.parse(raw)
    if (obj && Array.isArray(obj.snapshots)) return obj as DraftBucket<T>
  } catch {
    /* 坏数据：当作没有草稿 */
  }
  return null
}

/** 深拷贝（结构化，剥离响应式 proxy / 函数 / undefined）。 */
function clone<T>(data: T): T {
  return JSON.parse(JSON.stringify(data)) as T
}

/** 稳定序列化比较：两份数据是否「内容相同」。 */
function sameContent(a: unknown, b: unknown): boolean {
  try {
    return JSON.stringify(a) === JSON.stringify(b)
  } catch {
    return false
  }
}

function storageKeyOf(formKey: string): string {
  return STORAGE_PREFIX + formKey
}

/**
 * 读取某 key 的草稿桶，并就地剔除过期快照。返回清理后的桶（可能为 null）。
 * 若清理后为空则顺手删除 localStorage 项。
 */
function readBucket<T>(formKey: string, ttlMs: number): DraftBucket<T> | null {
  const sk = storageKeyOf(formKey)
  const bucket = safeParse<T>(localStorage.getItem(sk))
  if (!bucket) return null
  const cutoff = Date.now() - ttlMs
  const live = bucket.snapshots.filter(s => s && typeof s.ts === 'number' && s.ts >= cutoff)
  if (!live.length) {
    localStorage.removeItem(sk)
    return null
  }
  if (live.length !== bucket.snapshots.length) {
    // 写回清理后的结果
    try {
      localStorage.setItem(sk, JSON.stringify({ snapshots: live }))
    } catch {
      /* 配额满等：忽略 */
    }
  }
  return { snapshots: live }
}

/**
 * 表单自动草稿。泛型 T 为表单数据形状。
 *
 * @param formKey 稳定的草稿键，如 `'exam.bank.new'` / `'exam.paper.12'`。可传函数
 *                （`() => string`）以支持运行时切换（新建 ↔ 编辑某个 id），每次读写
 *                草稿前会重新求值，让「新建」与「编辑 #N」各自独立归档、互不污染。
 * @param source  响应式表单模型（reactive 对象 / ref.value）。会被 deep watch。
 * @param options 行为选项，见 {@link FormAutosaveOptions}。
 */
export function useFormAutosave<T extends object>(
  formKey: string | (() => string),
  source: T,
  options: FormAutosaveOptions<T> = {},
): FormAutosave<T> {
  const {
    serialize,
    onRestore,
    isEmpty = () => false,
    debounceMs = DEFAULT_DEBOUNCE_MS,
    ttlMs = DEFAULT_TTL_MS,
    maxDrafts = DEFAULT_MAX_DRAFTS,
    confirmMessage = '检测到上次未保存的草稿，是否恢复？',
  } = options

  const resolveKey = (): string =>
    typeof formKey === 'function' ? formKey() : formKey

  /** 取要持久化的字段子集（深拷贝、剥离响应式）。 */
  const project = (data: T): Partial<T> =>
    clone(serialize ? serialize(data) : data)

  let debounceTimer: ReturnType<typeof setTimeout> | null = null
  let paused = false

  /** 把当前表单写入一条快照（环形保留最新 maxDrafts 条）。 */
  function persist(): void {
    const snapshot = project(source)
    if (isEmpty(source)) {
      // 空表单：不写草稿，并清掉历史，避免"空内容"被当作可还原草稿
      clear()
      return
    }
    const key = resolveKey()
    const existing = readBucket<Partial<T>>(key, ttlMs)
    const snapshots = existing ? existing.snapshots.slice() : []
    // 若与最近一条内容相同，仅刷新其时间戳，不新增条目，避免无意义膨胀
    const last = snapshots[snapshots.length - 1]
    if (last && sameContent(last.data, snapshot)) {
      last.ts = Date.now()
    } else {
      snapshots.push({ ts: Date.now(), data: snapshot })
    }
    // 环形裁剪：仅保留最新 maxDrafts 条
    while (snapshots.length > maxDrafts) snapshots.shift()
    try {
      localStorage.setItem(storageKeyOf(key), JSON.stringify({ snapshots }))
    } catch {
      /* 配额满：草稿是尽力而为，丢失不致命 */
    }
  }

  function scheduleSave(): void {
    if (paused) return
    if (debounceTimer) clearTimeout(debounceTimer)
    debounceTimer = setTimeout(() => {
      debounceTimer = null
      persist()
    }, debounceMs)
  }

  const stop: WatchStopHandle = watch(
    () => source,
    () => scheduleSave(),
    { deep: true },
  )

  function clear(): void {
    if (debounceTimer) {
      clearTimeout(debounceTimer)
      debounceTimer = null
    }
    localStorage.removeItem(storageKeyOf(resolveKey()))
  }

  async function maybeRestore(target: T): Promise<boolean> {
    const bucket = readBucket<Partial<T>>(resolveKey(), ttlMs)
    if (!bucket || !bucket.snapshots.length) return false
    const latest = bucket.snapshots[bucket.snapshots.length - 1]
    // 草稿与当前（初始）内容相同 → 没有需要还原的东西。比较时用同一投影范围。
    if (sameContent(latest.data, project(target))) {
      return false
    }
    try {
      await ElMessageBox.confirm(confirmMessage, '恢复草稿', {
        confirmButtonText: '恢复',
        cancelButtonText: '丢弃',
        type: 'info',
      })
    } catch {
      // 取消 / 关闭：丢弃草稿
      clear()
      return false
    }
    // 还原期间暂停自动保存，免得 assign 触发的 watch 立刻又写一条
    const wasPaused = paused
    paused = true
    if (onRestore) {
      onRestore(latest.data, target)
    } else {
      Object.assign(target as object, latest.data)
    }
    // 下一拍恢复（让 deep watch 的本次变更先静默掉）
    setTimeout(() => { paused = wasPaused }, 0)
    return true
  }

  onBeforeUnmount(() => {
    // 卸载前把待写入的内容落盘（防抖未触发就被卸载的情况）
    if (debounceTimer) {
      clearTimeout(debounceTimer)
      debounceTimer = null
      if (!paused) persist()
    }
    stop()
  })

  return {
    maybeRestore,
    save: persist,
    clear,
    pause() { paused = true },
    resume() { paused = false },
  }
}

/**
 * 全局清理：扫掉所有过期 / 超量的草稿条目，防止 localStorage 无限增长。
 * 建议在应用启动时调用一次（如 main.ts 或登录后）。
 *
 * @param ttlMs      过期阈值（毫秒），默认 3 天。
 * @param maxDrafts  每个 key 保留上限，默认 3。
 * @returns 被删除 / 收缩的 key 数。
 */
export function purgeExpiredDrafts(
  ttlMs: number = DEFAULT_TTL_MS,
  maxDrafts: number = DEFAULT_MAX_DRAFTS,
): number {
  let touched = 0
  const cutoff = Date.now() - ttlMs
  const keys: string[] = []
  for (let i = 0; i < localStorage.length; i++) {
    const k = localStorage.key(i)
    if (k && k.startsWith(STORAGE_PREFIX)) keys.push(k)
  }
  for (const k of keys) {
    const bucket = safeParse<unknown>(localStorage.getItem(k))
    if (!bucket) {
      localStorage.removeItem(k)
      touched++
      continue
    }
    let live = bucket.snapshots.filter(
      s => s && typeof s.ts === 'number' && s.ts >= cutoff,
    )
    if (live.length > maxDrafts) live = live.slice(live.length - maxDrafts)
    if (!live.length) {
      localStorage.removeItem(k)
      touched++
    } else if (live.length !== bucket.snapshots.length) {
      try {
        localStorage.setItem(k, JSON.stringify({ snapshots: live }))
        touched++
      } catch {
        /* 忽略 */
      }
    }
  }
  return touched
}

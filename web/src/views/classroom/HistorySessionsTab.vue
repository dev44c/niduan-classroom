<template>
  <div class="history-sessions-tab">
    <header class="history-heading">
      <div>
        <span class="history-eyebrow">课堂记录</span>
        <h2>回看每一节课</h2>
        <p>找到课堂，查看签到与考勤记录。</p>
      </div>
      <UiButton :loading="exporting" @click="handleExportCsv">
        <template #icon><el-icon><Download /></el-icon></template>
        导出记录
      </UiButton>
    </header>

    <section class="history-search" aria-label="查找课堂">
      <div class="search-row">
        <el-dropdown trigger="click" @command="handleLookup">
          <UiButton class="lookup-button" aria-label="选择课堂或签到查找方式">
            查课堂<el-icon><ArrowDown /></el-icon>
          </UiButton>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="course">查课堂</el-dropdown-item>
              <el-dropdown-item command="student">按学生查找签到</el-dropdown-item>
              <el-dropdown-item command="device">按设备查找签到</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <div class="keyword-input">
          <el-autocomplete
            v-model="filter.keyword"
            :fetch-suggestions="keywordSuggest"
            :debounce="250"
            placeholder="搜索课程名称或班级"
            aria-label="搜索课程名称或班级"
            clearable
            :prefix-icon="Search"
            @select="handleQuery"
            @keyup.enter="handleQuery"
          >
            <template #default="{ item }">
              <span class="kw-sug">
                <el-tag size="small" :type="item.kind === '班级' ? 'info' : 'primary'" effect="plain">{{ item.kind }}</el-tag>
                <span class="kw-sug__text">{{ item.value }}</span>
              </span>
            </template>
          </el-autocomplete>
        </div>
        <UiButton :aria-expanded="filtersVisible" @click="filtersVisible = !filtersVisible">
          <template #icon><el-icon><Filter /></el-icon></template>
          筛选<span v-if="activeFilterCount"> · {{ activeFilterCount }}</span>
        </UiButton>
      </div>
      <div class="quick-row">
        <div class="range-chips" aria-label="时间范围">
          <button v-for="item in quickRanges" :key="item.value" type="button"
            :aria-pressed="activeRange === item.value" @click="setQuickRange(item.value)">{{ item.label }}</button>
          <span v-if="activeRange === 'custom'" class="custom-range">自定义日期</span>
        </div>
        <span class="sort-hint">最近记录优先</span>
      </div>
      <el-form v-show="filtersVisible" class="advanced-filters" label-position="top" @submit.prevent="handleQuery">
        <el-form-item label="班级">
          <el-select v-model="filter.className" placeholder="全部班级" clearable filterable>
            <el-option v-for="c in classNames" :key="c" :label="c" :value="c" />
          </el-select>
        </el-form-item>
        <el-form-item label="课堂状态">
          <el-select v-model="filter.status" placeholder="全部状态" clearable>
            <el-option label="进行中" value="active" />
            <el-option label="已结束" value="closed" />
          </el-select>
        </el-form-item>
        <el-form-item label="开始日期">
          <el-date-picker v-model="filter.startDate" type="date" value-format="YYYY-MM-DD" placeholder="不限" :disabled-date="disableStartDate" />
        </el-form-item>
        <el-form-item label="结束日期">
          <el-date-picker v-model="filter.endDate" type="date" value-format="YYYY-MM-DD" placeholder="不限" :disabled-date="disableEndDate" />
        </el-form-item>
        <div class="filter-actions">
          <UiButton variant="primary" :loading="loading" @click="handleQuery">查询</UiButton>
          <UiButton @click="handleReset">重置筛选</UiButton>
        </div>
      </el-form>
      <div v-if="!filtersVisible && activeFilterCount" class="filter-summary">
        <span>{{ filterSummary }}</span><button type="button" @click="handleReset">清除筛选</button>
      </div>
    </section>

    <div class="list-toolbar">
      <span aria-live="polite">共 {{ total }} 节课堂<span v-if="total > PAGE_SIZE"> · 本页 {{ sessions.length }} 节</span></span>
      <div class="list-actions">
        <UiButton variant="text" :disabled="loading || deleting" @click="toggleBatchMode">{{ batchMode ? '完成管理' : '批量管理' }}</UiButton>
        <UiButton variant="text" :loading="loading" aria-label="刷新记录" @click="loadList">
          <template #icon><el-icon><Refresh /></el-icon></template>
        </UiButton>
      </div>
    </div>
    <div v-if="batchMode" class="batch-toolbar">
      <el-checkbox :model-value="allSelected" :indeterminate="selected.length > 0 && !allSelected"
        :disabled="loading || deleting || !sessions.length" @change="toggleSelectAll">选择本页</el-checkbox>
      <span>已选 {{ selected.length }} 节</span>
      <el-popconfirm :title="`确定删除选中的 ${selected.length} 个课堂记录？`" @confirm="handleDeleteSelected">
        <template #reference>
          <UiButton variant="danger" :disabled="!selected.length || loading" :loading="deleting">删除所选</UiButton>
        </template>
      </el-popconfirm>
    </div>

    <div v-loading="loading" class="session-list" :aria-busy="loading">
      <el-result v-if="loadError" icon="warning" title="加载课堂记录失败" sub-title="请检查网络连接后重试。">
        <template #extra><UiButton @click="loadList">重新加载</UiButton></template>
      </el-result>
      <el-empty v-else-if="!sessions.length && !loading" :description="hasFilters ? '没有找到符合条件的课堂' : '还没有课堂记录'" :image-size="88">
        <UiButton v-if="hasFilters" @click="handleReset">重置全部条件</UiButton>
        <p v-else class="empty-hint">开始上课后，即可在这里回看课堂考勤。</p>
      </el-empty>
      <section v-for="group in sessionGroups" v-else :key="group.date" class="session-group" :aria-label="group.label">
        <div class="date-heading"><h3>{{ group.label }}</h3><span>{{ group.year }}</span></div>
        <article v-for="row in group.sessions" :key="row.id" class="session-card" :class="{ 'is-selected': isSelected(row.id) }">
          <div class="session-info">
            <el-checkbox v-if="batchMode" class="session-checkbox" :model-value="isSelected(row.id)" :disabled="loading || deleting"
              :aria-label="`选择 ${row.title || '未命名课堂'}`" @change="toggleSelected(row)" />
            <div class="session-copy">
              <button type="button" class="session-title" @click="openEditor(row.id)">{{ row.title || '未命名课堂' }}</button>
              <div class="session-meta">
                <span>{{ row.class_name || '未指定班级' }}</span>
                <time :datetime="row.started_at || row.created_at">{{ sessionClock(row) }}</time>
                <el-tag :type="row.status === 'active' ? 'success' : 'info'" size="small" effect="light">{{ row.status === 'active' ? '进行中' : '已结束' }}</el-tag>
                <span class="session-id">#{{ row.id }}</span>
                <span v-if="auth.isAdmin && row.created_by">{{ row.created_by }}</span>
              </div>
            </div>
          </div>
          <div class="session-attendance">
            <template v-if="row.roster_total != null && row.roster_total > 0">
              <div class="attendance-values"><span>实到 <strong>{{ attendedCount(row) }}</strong> / {{ row.roster_total }} 人</span><span>{{ attendanceRate(row) }}%</span></div>
              <UiProgressBar :value="attendanceRate(row)" size="sm" class="session-progress" />
              <div class="attendance-notes" :class="{ 'attendance-notes--complete': attendanceRate(row) === 100 }">{{ attendanceSummary(row) }}</div>
            </template>
            <span v-else class="no-roster">{{ row.roster_total === 0 ? '暂无名册' : '暂无考勤统计' }}</span>
          </div>
          <div class="session-actions">
            <UiButton class="view-attendance" @click="openEditor(row.id)">查看考勤<el-icon><ArrowRight /></el-icon></UiButton>
            <el-popconfirm v-if="batchMode" title="确定删除这个课堂记录？" @confirm="handleDeleteOne(row.id)">
              <template #reference><UiButton variant="text" class="delete-one" :disabled="loading" :loading="deleting">删除</UiButton></template>
            </el-popconfirm>
          </div>
        </article>
      </section>
    </div>
    <footer v-if="total > PAGE_SIZE" class="history-footer">
      <span>每页 {{ PAGE_SIZE }} 节课堂</span>
      <el-pagination v-model:current-page="page" :page-size="PAGE_SIZE" :total="total" :pager-count="5"
        :disabled="loading || deleting" layout="prev, pager, next" @current-change="loadList" />
    </footer>

    <SessionDetailEditor v-model="editor.visible" :session-id="editor.sessionId" @changed="loadList" />
    <CheckinByStudentDialog v-model="byStudentVisible" />
    <CheckinByDeviceDialog v-model="byDeviceVisible" :device-id="pendingByDeviceId" />
  </div>
</template>
<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ArrowDown, ArrowRight, Download, Filter, Refresh, Search } from '@element-plus/icons-vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import {
  deleteSessions,
  listSessionClassNames,
  listSessions,
  type ClassSession,
} from '@/api/classSession'
import { useAuthStore } from '@/stores/auth'
import { downloadCsv, csvTimestamp } from '@/utils/csvExport'
import { createLatestRequest } from '@/utils/latestRequest'
import SessionDetailEditor from '@/components/common/SessionDetailEditor.vue'
import CheckinByStudentDialog from '@/components/common/CheckinByStudentDialog.vue'
import CheckinByDeviceDialog from '@/components/common/CheckinByDeviceDialog.vue'
import UiButton from '@/components/ui/UiButton.vue'
import { UiProgressBar } from '@/components/ui'

const PAGE_SIZE = 20

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const loading = ref(false)
const deleting = ref(false)
const sessions = ref<ClassSession[]>([])
const selected = ref<ClassSession[]>([])
const classNames = ref<string[]>([])
const page = ref(1)
const total = ref(0)

const filter = reactive({
  keyword: '',
  className: '',
  startDate: '',
  endDate: '',
  status: '' as 'active' | 'closed' | '',
})

const filtersVisible = ref(false)
const batchMode = ref(false)
const loadError = ref(false)

const editor = reactive({ visible: false, sessionId: 0 })

// 以学生 / 以设备查找签到（对话框逻辑在各自组件内，自 ClassSession.vue 迁入）
const byStudentVisible = ref(false)
const byDeviceVisible = ref(false)
const pendingByDeviceId = ref('')

function formatTime(val: string | undefined): string {
  if (!val) return '-'
  return val.replace('T', ' ').slice(0, 16)
}

function attendedCount(row: ClassSession): number {
  return (row.roster_present ?? 0) + (row.roster_late ?? 0)
    + (row.roster_early_leave ?? 0) + (row.roster_makeup ?? 0)
}

function attendanceRate(row: ClassSession): number {
  if (!row.roster_total) return 0
  return Math.min(100, Math.round(attendedCount(row) / row.roster_total * 100))
}

function attendanceSummary(row: ClassSession): string {
  const items: [string, number | undefined][] = [
    ['缺勤', row.roster_absent], ['请假', row.roster_leave], ['迟到', row.roster_late],
    ['早退', row.roster_early_leave], ['补课', row.roster_makeup], ['未签到', row.roster_pending],
  ]
  const summary = items.filter(([, count]) => count && count > 0).map(([label, count]) => `${label} ${count}`).join(' · ')
  return summary || (attendedCount(row) >= (row.roster_total || 0) ? '全员出勤' : '查看考勤明细')
}

function localDate(date: Date): string {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}

type QuickRange = 'all' | 'week' | 'month'
const quickRanges: { value: QuickRange; label: string }[] = [
  { value: 'all', label: '全部时间' }, { value: 'week', label: '最近 7 天' }, { value: 'month', label: '本月' },
]
function rangeDates(value: QuickRange): [string, string] {
  if (value === 'all') return ['', '']
  const end = new Date()
  const start = new Date(end)
  if (value === 'week') start.setDate(start.getDate() - 6)
  else start.setDate(1)
  return [localDate(start), localDate(end)]
}
function setQuickRange(value: QuickRange) {
  [filter.startDate, filter.endDate] = rangeDates(value)
}
const activeRange = computed(() => quickRanges.find(({ value }) => {
  const [start, end] = rangeDates(value)
  return (filter.startDate || '') === start && (filter.endDate || '') === end
})?.value || 'custom')
const activeFilterCount = computed(() => Number(!!filter.className) + Number(!!filter.status) + Number(!!(filter.startDate || filter.endDate)))
const hasFilters = computed(() => !!filter.keyword.trim() || activeFilterCount.value > 0)
const filterSummary = computed(() => [filter.className, filter.status === 'active' ? '进行中' : filter.status ? '已结束' : '',
  filter.startDate || filter.endDate ? `${filter.startDate || '不限'} 至 ${filter.endDate || '不限'}` : '',
].filter(Boolean).join(' · '))
const disableStartDate = (date: Date) => !!filter.endDate && localDate(date) > filter.endDate
const disableEndDate = (date: Date) => !!filter.startDate && localDate(date) < filter.startDate

const sessionGroups = computed(() => {
  const groups = new Map<string, { date: string; label: string; year: string; sessions: ClassSession[] }>()
  for (const session of sessions.value) {
    const date = (session.started_at || session.created_at || '').slice(0, 10)
    if (!groups.has(date)) {
      const valid = /^\d{4}-\d{2}-\d{2}$/.test(date)
      groups.set(date, { date, label: valid ? `${Number(date.slice(5, 7))}月${Number(date.slice(8, 10))}日` : '日期未知', year: valid ? date.slice(0, 4) : '', sessions: [] })
    }
    groups.get(date)!.sessions.push(session)
  }
  return [...groups.values()]
})
function sessionClock(row: ClassSession): string {
  return formatTime(row.started_at || row.created_at).slice(11, 16) || '时间未知'
}

const allSelected = computed(() => sessions.value.length > 0 && selected.value.length === sessions.value.length)
const isSelected = (id: number) => selected.value.some(row => row.id === id)
function toggleSelected(row: ClassSession) {
  selected.value = isSelected(row.id) ? selected.value.filter(item => item.id !== row.id) : [...selected.value, row]
}
function toggleSelectAll() {
  selected.value = allSelected.value ? [] : [...sessions.value]
}
function toggleBatchMode() {
  batchMode.value = !batchMode.value
  selected.value = []
}
function handleLookup(command: string) {
  if (command === 'student') byStudentVisible.value = true
  else if (command === 'device') openByDeviceDialog()
}

function queryFilters() {
  return {
    keyword: filter.keyword.trim() || undefined,
    class_name: filter.className || undefined,
    status: filter.status || undefined,
    start_date: filter.startDate ? `${filter.startDate}T00:00:00` : undefined,
    end_date: filter.endDate ? `${filter.endDate}T23:59:59` : undefined,
  }
}

let listRequest = 0
async function loadList() {
  const request = ++listRequest
  selected.value = []
  loading.value = true
  loadError.value = false
  try {
    const res = await listSessions({ limit: PAGE_SIZE, offset: (page.value - 1) * PAGE_SIZE, ...queryFilters() })
    if (request !== listRequest) return
    total.value = res.total ?? 0
    const lastPage = Math.max(1, Math.ceil(total.value / PAGE_SIZE))
    if (page.value > lastPage) {
      page.value = lastPage
      await loadList()
      return
    }
    sessions.value = res.sessions ?? []
  } catch {
    if (request !== listRequest) return
    sessions.value = []
    total.value = 0
    loadError.value = true
  } finally {
    if (request === listRequest) loading.value = false
  }
}

function handleQuery() {
  if (filterDebounce) clearTimeout(filterDebounce)
  page.value = 1
  loadList()
}

function handleReset() {
  suppressAutoQuery = true
  filter.keyword = ''
  filter.className = ''
  filter.startDate = ''
  filter.endDate = ''
  filter.status = ''
  handleQuery()
  nextTick(() => { suppressAutoQuery = false })
}

// 任一筛选变化自动查询；立即清空选择并让旧请求失效，避免误删其他查询的记录。
let filterDebounce: ReturnType<typeof setTimeout> | null = null
let suppressAutoQuery = false
watch(
  () => [filter.keyword, filter.className, filter.status, filter.startDate, filter.endDate],
  () => {
    if (suppressAutoQuery) return
    selected.value = []
    ++listRequest
    loading.value = true
    if (filterDebounce) clearTimeout(filterDebounce)
    filterDebounce = setTimeout(() => {
      page.value = 1
      loadList()
    }, 300)
  },
  { flush: 'sync' },
)

// ── 关键词下拉预知：输入时提示匹配的课程名 / 班级名（聚焦时给最近若干条）──
interface KwSuggestion { value: string; kind: '课程' | '班级' }
let kwSugCache: { key: string; items: KwSuggestion[] } | null = null
const suggestGuard = createLatestRequest()

async function keywordSuggest(query: string, cb: (items: KwSuggestion[]) => void) {
  const q = (query || '').trim()
  if (kwSugCache && kwSugCache.key === q) {
    suggestGuard.invalidate()
    cb(kwSugCache.items)
    return
  }
  const token = suggestGuard.next()
  try {
    // 服务端 keyword 本就按 标题/班级 LIKE 过滤；取最近 200 条去重出建议
    const res = await listSessions({ limit: 200, keyword: q || undefined })
    if (!suggestGuard.isCurrent(token)) return
    const seen = new Set<string>()
    const items: KwSuggestion[] = []
    for (const s of res.sessions ?? []) {
      for (const [kind, raw] of [['课程', s.title], ['班级', s.class_name]] as const) {
        const v = (raw || '').trim()
        if (!v || seen.has(kind + v)) continue
        if (q && !v.toLowerCase().includes(q.toLowerCase())) continue
        seen.add(kind + v)
        items.push({ value: v, kind })
        if (items.length >= 20) break
      }
      if (items.length >= 20) break
    }
    kwSugCache = { key: q, items }
    cb(items)
  } catch {
    if (!suggestGuard.isCurrent(token)) return
    cb([])
  }
}

function openEditor(sessionId: number) {
  editor.sessionId = sessionId
  editor.visible = true
}

function openByDeviceDialog() {
  // 手动打开：不预选设备，让用户自己挑
  pendingByDeviceId.value = ''
  byDeviceVisible.value = true
}

// ── 导出当前查询条件下的全部课堂（跨页拉全量，前端生成 CSV）──
const exporting = ref(false)
const EXPORT_PAGE = 200      // 服务端 list 单页上限
const EXPORT_MAX = 5000      // 导出行数上限（防误操作拉爆）

async function handleExportCsv() {
  exporting.value = true
  const query = queryFilters()
  try {
    const all: ClassSession[] = []
    let expected = Infinity
    for (let offset = 0; offset < Math.min(expected, EXPORT_MAX); offset += EXPORT_PAGE) {
      const res = await listSessions({
        limit: EXPORT_PAGE,
        offset,
        ...query,
      })
      const batch = res.sessions ?? []
      all.push(...batch)
      expected = res.total ?? all.length
      if (batch.length < EXPORT_PAGE) break
    }
    if (!all.length) {
      ElMessage.warning('当前条件下没有可导出的课堂记录')
      return
    }
    downloadCsv(
      `历史课堂_${csvTimestamp()}`,
      ['ID', '时间', '课程', '班级', '状态', '应到', '已签到', '缺勤', '请假', '迟到', '早退', '补课', '未签到', '出勤率(%)', '创建者'],
      all.map((r) => [
        r.id,
        formatTime(r.started_at || r.created_at),
        r.title || '',
        r.class_name || '',
        r.status === 'active' ? '进行中' : '已结束',
        r.roster_total ?? '',
        r.roster_present ?? '',
        r.roster_absent ?? '',
        r.roster_leave ?? '',
        r.roster_late ?? '',
        r.roster_early_leave ?? '',
        r.roster_makeup ?? '',
        r.roster_pending ?? '',
        attendanceRate(r),
        r.created_by || '',
      ]),
    )
    ElMessage.success(`已导出 ${all.length} 条${all.length >= EXPORT_MAX ? `（达到 ${EXPORT_MAX} 条上限，可缩小日期范围分批导出）` : ''}`)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '导出失败')
  } finally {
    exporting.value = false
  }
}

async function handleDeleteOne(sessionId: number) {
  if (deleting.value || loading.value) return
  deleting.value = true
  try {
    await deleteSessions([sessionId])
    ElMessage.success('已删除')
    await loadList()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '删除失败')
  } finally {
    deleting.value = false
  }
}

async function handleDeleteSelected() {
  if (selected.value.length === 0 || deleting.value || loading.value) return
  deleting.value = true
  try {
    const ids = selected.value.map((r) => r.id)
    await deleteSessions(ids)
    ElMessage.success(`已删除 ${ids.length} 条记录`)
    selected.value = []
    await loadList()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '删除失败')
  } finally {
    deleting.value = false
  }
}

async function loadClassNames() {
  try {
    const res = await listSessionClassNames()
    classNames.value = res.class_names ?? []
  } catch {
    // 班级下拉加载失败不阻塞列表
  }
}

onBeforeUnmount(() => {
  ++listRequest
  if (filterDebounce) clearTimeout(filterDebounce)
})

onMounted(() => {
  loadList()
  loadClassNames()
  // ?byDevice=xxx 直链：预选设备打开「以设备查找签到」（原 ClassSession.vue 迁入）
  const byDeviceId = String(route.query.byDevice || '').trim()
  if (byDeviceId) {
    pendingByDeviceId.value = byDeviceId
    byDeviceVisible.value = true
    // 清掉 query 避免刷新 / 切回标签时重复触发
    router.replace({ path: route.path, query: {} })
  }
})
</script>

<style scoped>
.history-sessions-tab { min-width: 0; color: var(--ink-900); }
.history-heading { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 24px; }
.history-eyebrow { display: block; margin-bottom: 5px; color: var(--brand-ink); font-size: 12px; }
.history-heading h2 { margin: 0; font-size: 24px; font-weight: 650; letter-spacing: -.5px; }
.history-heading p { margin: 6px 0 0; color: var(--ink-500); font-size: 13px; }
.history-search { padding: 16px; background: var(--surface); border: 1px solid var(--line); border-radius: 12px; }
.search-row { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: 10px; }
.lookup-button { justify-content: space-between; min-width: 100px; }
.keyword-input { width: 100%; min-width: 0; }
.keyword-input :deep(.el-autocomplete) { width: 100%; }
.keyword-input :deep(.el-input__wrapper) { min-height: 36px; }
.search-row > .ui-btn, .lookup-button { height: 38px; }
.quick-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-top: 12px; }
.range-chips { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; }
.range-chips button { border: 0; background: transparent; padding: 6px 12px; border-radius: 6px; font: inherit; font-size: 12px; color: var(--ink-500); cursor: pointer; }
.range-chips button:hover { background: var(--surface-2); }
.range-chips button[aria-pressed="true"] { background: var(--brand-soft); color: var(--brand-ink); font-weight: 600; }
.sort-hint, .custom-range { font-size: 12px; color: var(--ink-500); }
.advanced-filters { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; border-top: 1px solid var(--line); margin-top: 16px; padding-top: 16px; }
.advanced-filters :deep(.el-form-item) { margin: 0; min-width: 0; }
.advanced-filters :deep(.el-form-item__label) { font-size: 12px; color: var(--ink-500); }
.advanced-filters :deep(.el-select), .advanced-filters :deep(.el-date-editor.el-input) { width: 100%; }
.filter-actions { grid-column: 1 / -1; display: flex; justify-content: flex-end; gap: 8px; }
.filter-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 12px; color: var(--ink-500); font-size: 12px; overflow-wrap: anywhere; }
.filter-summary button { padding: 4px; border: 0; background: transparent; color: var(--brand-ink); font: inherit; cursor: pointer; }
.list-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin: 16px 0 4px; color: var(--ink-500); font-size: 12px; }
.list-actions { display: flex; align-items: center; gap: 4px; }
.batch-toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; padding: 10px 14px; margin: 8px 0 16px; background: var(--brand-soft); border-radius: 8px; font-size: 12px; }
.batch-toolbar > .ui-btn { margin-left: auto; }
.session-list { min-height: 160px; }
.date-heading { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin: 18px 0 10px; color: var(--ink-500); font-size: 12px; }
.date-heading h3 { margin: 0; font-size: inherit; font-weight: 500; }
.session-card { display: grid; grid-template-columns: minmax(0, 1.5fr) minmax(180px, 1fr) auto; gap: 22px; align-items: center; padding: 18px; margin-bottom: 10px; border: 1px solid var(--line); border-radius: 10px; background: var(--surface); transition: border-color .16s; }
.session-card:hover { border-color: var(--ink-300); }
.session-card.is-selected { border-color: var(--brand); background: var(--brand-soft); }
.session-info { display: flex; align-items: flex-start; gap: 10px; min-width: 0; }
.session-copy { min-width: 0; }
.session-checkbox { flex-shrink: 0; height: 24px; margin: 0; }
.session-title { padding: 0; border: 0; background: transparent; color: var(--ink-900); font: inherit; font-size: 14px; font-weight: 600; text-align: left; line-height: 1.6; overflow-wrap: anywhere; cursor: pointer; }
.session-title:hover { color: var(--brand-ink); }
.session-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px; margin-top: 6px; color: var(--ink-500); font-size: 12px; overflow-wrap: anywhere; }
.session-id { font-variant-numeric: tabular-nums; }
.session-attendance { min-width: 0; }
.attendance-values { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 4px 12px; font-size: 12px; color: var(--ink-600); font-variant-numeric: tabular-nums; }
.attendance-values strong { font-size: 14px; color: var(--ink-900); }
.session-attendance .session-progress { margin: 8px 0; }
.attendance-notes { color: var(--ink-600); font-size: 12px; line-height: 1.6; }
.attendance-notes--complete { color: var(--good); }
.no-roster { font-size: 12px; color: var(--ink-500); }
.session-actions { display: flex; align-items: center; gap: 6px; }
.view-attendance { color: var(--brand-ink); white-space: nowrap; }
.delete-one { color: var(--bad); }
.history-footer { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; margin-top: 22px; color: var(--ink-500); font-size: 12px; }
.empty-hint { font-size: 13px; color: var(--ink-500); }
.kw-sug { display: flex; align-items: center; gap: 8px; }
.kw-sug__text { overflow: hidden; text-overflow: ellipsis; }
@media (max-width: 1200px) {
  .advanced-filters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .session-card { gap: 16px; grid-template-columns: minmax(0, 1.3fr) minmax(160px, 1fr) auto; }
  .session-actions { flex-direction: column; }
}
@media (max-width: 700px) {
  .history-heading { margin-bottom: 18px; align-items: flex-start; }
  .history-heading h2 { font-size: 21px; }
  .history-heading p { font-size: 12px; }
  .history-eyebrow { display: none; }
  .history-heading > .ui-btn { flex-shrink: 0; padding: 0 10px; }
  .history-heading > .ui-btn .el-icon { display: none; }
  .history-search { padding: 12px; }
  .search-row { grid-template-columns: minmax(0, 1fr) auto; gap: 8px; }
  .search-row > .el-dropdown { min-width: 0; }
  .lookup-button { width: 100%; }
  .keyword-input { grid-column: 1 / -1; grid-row: 2; }
  .search-row > .ui-btn { grid-column: 2; grid-row: 1; }
  .sort-hint { display: none; }
  .range-chips button { padding: 7px 10px; min-height: 40px; }
  .session-card { grid-template-columns: minmax(0, 1fr) auto; padding: 15px; gap: 14px; }
  .session-info { grid-column: 1 / -1; }
  .session-title { font-size: 15px; }
  .session-actions { align-self: end; }
  .session-actions .el-icon { display: none; }
  .attendance-values { gap: 3px 8px; }
  .attendance-values > span:first-child { white-space: nowrap; }
  .list-toolbar { flex-wrap: wrap; }
  .history-footer { justify-content: center; }
  .history-footer > span { display: none; }
  .history-sessions-tab :deep(.ui-btn) { min-height: 44px; }
  .keyword-input :deep(.el-input__wrapper) { min-height: 42px; }
  .history-sessions-tab :deep(.el-pagination) { --el-pagination-button-width: 28px; --el-pagination-button-height: 36px; }
}
@media (max-width: 400px) {
  .advanced-filters { grid-template-columns: minmax(0, 1fr); }
  .session-card { padding: 12px; gap: 10px; }
  .view-attendance { padding: 0 9px; font-size: 12px; }
  .list-toolbar .ui-btn { padding: 0 8px; }
}
</style>

<template>
  <div class="student-attendance-tab">
    <!-- Filter bar -->
    <UiToolbar>
      <template #filters>
        <el-form
          :model="form"
          :inline="!isMobile"
          :label-position="isMobile ? 'top' : 'right'"
          class="stu-filter-form"
          @submit.prevent="handleQuery"
        >
          <el-form-item label="学生" class="stu-field-student">
            <el-select
              v-model="form.studentId"
              filterable
              clearable
              placeholder="输入姓名 / 学号搜索"
              :loading="studentsLoading"
              :style="isMobile ? 'width: 100%' : 'width: 240px'"
              @visible-change="(v: boolean) => v && refreshStudents()"
            >
              <el-option
                v-for="s in students"
                :key="s.student_id"
                :label="`${s.name}（${s.student_id}${s.class_name ? ' · ' + s.class_name : ''}）`"
                :value="s.student_id"
              />
            </el-select>
          </el-form-item>
          <template v-if="isMobile">
            <div class="date-pair">
              <el-form-item label="开始日期">
                <el-date-picker
                  v-model="form.startDate"
                  type="date"
                  value-format="YYYY-MM-DD"
                  placeholder="开始日期"
                  :disabled-date="disableStartDate"
                  style="width: 100%"
                />
              </el-form-item>
              <el-form-item label="结束日期">
                <el-date-picker
                  v-model="form.endDate"
                  type="date"
                  value-format="YYYY-MM-DD"
                  placeholder="结束日期"
                  :disabled-date="disableEndDate"
                  style="width: 100%"
                />
              </el-form-item>
            </div>
          </template>
          <el-form-item v-else label="日期范围">
            <el-date-picker
              v-model="dateRangeModel"
              type="daterange"
              value-format="YYYY-MM-DD"
              range-separator="至"
              start-placeholder="开始日期"
              end-placeholder="结束日期"
              :shortcuts="dateRangeShortcuts"
              style="width: 260px"
            />
          </el-form-item>
          <el-form-item label="状态" class="stu-field-status">
            <el-select v-model="form.status" placeholder="全部" clearable :style="isMobile ? 'width: 100%' : 'width: 130px'">
              <el-option label="全部" value="" />
              <el-option label="已签到" value="present" />
              <el-option label="未签到" value="pending" />
              <el-option label="缺勤" value="absent" />
              <el-option label="请假" value="leave" />
              <el-option label="迟到" value="late" />
              <el-option label="早退" value="early_leave" />
              <el-option label="补课" value="makeup" />
            </el-select>
          </el-form-item>
          <el-form-item class="stu-field-check">
            <el-checkbox v-model="form.unmadeOnly">仅看未补漏课</el-checkbox>
          </el-form-item>
        </el-form>
      </template>
      <template #right>
        <UiButton variant="primary" :loading="loading" @click="handleQuery">查询</UiButton>
        <UiButton variant="default" @click="handleReset">重置</UiButton>
        <UiButton :loading="exporting" :disabled="!queried" @click="handleExportCsv">导出表格</UiButton>
      </template>
    </UiToolbar>

    <!-- Summary row -->
    <div v-if="queried" class="summary-row">
      <el-tag
        v-for="item in summaryItems"
        :key="item.key"
        :type="item.type as any"
        class="summary-tag"
        size="large"
      >
        {{ item.label }}：{{ summary[item.key] ?? 0 }}
      </el-tag>
      <el-tag type="info" class="summary-tag" size="large">合计：{{ total }}</el-tag>
    </div>

    <!-- Result list: Mobile cards -->
    <div v-if="isMobile" ref="mobileListRef" v-loading="loading" class="mobile-history-list">
      <MobileListCard
        v-for="row in items"
        :key="row.session_id"
        class="stack-actions-card"
        :class="{ 'row-locate-flash': row.session_id === highlightSessionId }"
      >
        <template #title>{{ row.title || '未命名课堂' }}</template>
        <template #status>
          <el-tag v-if="row.made_up_by_session_id != null" type="primary" size="small">已补</el-tag>
          <el-tag
            v-else
            :type="statusMap[row.display_status as RosterDisplayStatus]?.type as any"
            size="small"
          >
            {{ statusMap[row.display_status as RosterDisplayStatus]?.label ?? row.display_status }}
          </el-tag>
        </template>
        <template #meta>
          <span>{{ formatDate(row.date) }}</span>
          <span v-if="row.class_name">{{ row.class_name }}</span>
          <span v-if="row.created_by">老师: {{ row.created_by }}</span>
        </template>
        <template #extra>
          <div class="mobile-card-extra-rows">
            <div v-if="row.made_up_by_session_id != null" class="mobile-locate-row">
              <el-link
                type="primary"
                :underline="false"
                class="locate-link"
                @click="locateSession(row.made_up_by_session_id!)"
              >
                <el-icon><Position /></el-icon>补于 #{{ row.made_up_by_session_id }}
              </el-link>
            </div>
            <div v-else-if="row.display_status === 'makeup' && row.makeup_of?.length" class="mobile-locate-row">
              <el-link
                v-for="m in row.makeup_of"
                :key="m.session_id"
                type="primary"
                :underline="false"
                class="locate-link"
                @click="locateSession(m.session_id)"
              >
                <el-icon><Position /></el-icon>补《{{ m.title || '未命名' }}》#{{ m.session_id }}
              </el-link>
            </div>
            <span
              class="note-cell"
              :class="{ 'note-cell--empty': !row.note }"
              title="点击编辑备注"
              @click="onEditNote(row)"
            >
              {{ row.note || '添加备注' }}
              <el-icon class="note-edit-ico"><EditPen /></el-icon>
            </span>
          </div>
        </template>
        <template #actions>
          <UiButton variant="text" size="sm" @click="openEditor(row.session_id)">查看/编辑</UiButton>
        </template>
      </MobileListCard>
      <el-empty v-if="!loading && items.length === 0" description="暂无数据" :image-size="60" />
    </div>

    <!-- Result table: Desktop -->
    <el-table
      v-else
      ref="tableRef"
      v-loading="loading"
      :data="items"
      stripe
      size="small"
      empty-text="暂无数据"
      style="margin-top: 12px"
      :row-class-name="rowClassName"
    >
      <el-table-column label="日期" min-width="140">
        <template #default="{ row }">
          {{ formatDate(row.date) }}
        </template>
      </el-table-column>
      <el-table-column prop="title" label="课程" min-width="140" show-overflow-tooltip />
      <el-table-column prop="class_name" label="班级" min-width="120" show-overflow-tooltip />
      <el-table-column label="状态" min-width="200">
        <template #default="{ row }: { row: StudentHistoryItem }">
          <!-- 已被补课覆盖：不再显示原状态（请假/缺勤…），只显示「已补」+ 定位符 -->
          <template v-if="row.made_up_by_session_id != null">
            <el-tag type="primary" size="small">已补</el-tag>
            <el-link
              type="primary"
              :underline="false"
              class="locate-link"
              title="定位到补课那节课"
              @click="locateSession(row.made_up_by_session_id!)"
            >
              <el-icon><Position /></el-icon>补于 #{{ row.made_up_by_session_id }}
            </el-link>
          </template>
          <template v-else>
            <el-tag
              :type="statusMap[row.display_status as RosterDisplayStatus]?.type as any"
              size="small"
            >
              {{ statusMap[row.display_status as RosterDisplayStatus]?.label ?? row.display_status }}
            </el-tag>
            <!-- 补课课次：标出补了哪节课，点击定位到原课行 -->
            <template v-if="row.display_status === 'makeup' && row.makeup_of?.length">
              <el-link
                v-for="m in row.makeup_of"
                :key="m.session_id"
                type="primary"
                :underline="false"
                class="locate-link"
                :title="`定位到被补的那节课（${formatDate(m.date)}）`"
                @click="locateSession(m.session_id)"
              >
                <el-icon><Position /></el-icon>补《{{ m.title || '未命名' }}》#{{ m.session_id }}
              </el-link>
            </template>
          </template>
        </template>
      </el-table-column>
      <el-table-column prop="created_by" label="创建老师" min-width="100" />
      <el-table-column prop="note" label="备注" min-width="130" show-overflow-tooltip>
        <template #default="{ row }: { row: StudentHistoryItem }">
          <span
            class="note-cell"
            :class="{ 'note-cell--empty': !row.note }"
            title="点击编辑备注"
            @click="onEditNote(row)"
          >
            {{ row.note || '添加备注' }}
            <el-icon class="note-edit-ico"><EditPen /></el-icon>
          </span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="110" fixed="right">
        <template #default="{ row }">
          <UiButton variant="text" size="sm" @click="openEditor(row.session_id)">查看/编辑</UiButton>
        </template>
      </el-table-column>
    </el-table>

    <el-pagination
      v-if="queried"
      v-model:current-page="page"
      :page-size="PAGE_SIZE"
      :total="total"
      layout="total, prev, pager, next"
      class="pager"
      @current-change="runQuery"
    />

    <SessionDetailEditor v-model="editor.visible" :session-id="editor.sessionId" @changed="runQuery" />
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, nextTick, onBeforeUnmount, onMounted, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Position, EditPen } from '@element-plus/icons-vue'
import {
  getStudentHistory,
  setAttendanceNote,
  type StudentHistoryItem,
  type RosterDisplayStatus,
} from '@/api/classSession'
import { listStudents, type Student } from '@/api/students'
import { createOnDemandRefresh } from '@/utils/onDemandRefresh'
import { createLatestRequest } from '@/utils/latestRequest'
import { dateRangeShortcuts } from '@/utils/dateShortcuts'
import { downloadCsv, csvTimestamp } from '@/utils/csvExport'
import { useIsMobile } from '@/utils/responsive'
import SessionDetailEditor from '@/components/common/SessionDetailEditor.vue'
import MobileListCard from '@/components/common/MobileListCard.vue'
import UiToolbar from '@/components/ui/UiToolbar.vue'
import UiButton from '@/components/ui/UiButton.vue'

// ── Status display map ──────────────────────────────────────────────────────
const statusMap: Record<RosterDisplayStatus, { label: string; type: string }> = {
  present:     { label: '已签到', type: 'success'  },
  pending:     { label: '未签到', type: 'info'     },
  absent:      { label: '缺勤',   type: 'danger'   },
  leave:       { label: '请假',   type: 'warning'  },
  late:        { label: '迟到',   type: 'warning'  },
  early_leave: { label: '早退',   type: 'warning'  },
  makeup:      { label: '补课',   type: 'primary'  },
}

const summaryItems: Array<{ key: string; label: string; type: string }> = [
  { key: 'present',     label: '已签到', type: 'success' },
  { key: 'absent',      label: '缺勤',   type: 'danger'  },
  { key: 'leave',       label: '请假',   type: 'warning' },
  { key: 'late',        label: '迟到',   type: 'warning' },
  { key: 'early_leave', label: '早退',   type: 'warning' },
  { key: 'makeup',      label: '补课',   type: 'primary' },
  { key: 'pending',     label: '未签到', type: 'info'    },
]

// ── Constants ────────────────────────────────────────────────────────────────
const PAGE_SIZE = 20

// ── State ────────────────────────────────────────────────────────────────────
const isMobile = useIsMobile(900)
const form = reactive({
  studentId: '',
  startDate: '',
  endDate:   '',
  status:    '',
  unmadeOnly: false,
})
const dateRangeModel = computed<[string, string] | null>({
  get: (): [string, string] | null =>
    (form.startDate && form.endDate ? [form.startDate, form.endDate] : null),
  set: (val: [string, string] | null) => {
    form.startDate = val?.[0] || ''
    form.endDate = val?.[1] || ''
  },
})
function parseLocalDay(iso: string): number {
  const [y, m, d] = iso.split('-').map(Number)
  return new Date(y, (m || 1) - 1, d || 1).getTime()
}
function disableStartDate(date: Date): boolean {
  return Boolean(form.endDate) && date.getTime() > parseLocalDay(form.endDate)
}
function disableEndDate(date: Date): boolean {
  return Boolean(form.startDate) && date.getTime() < parseLocalDay(form.startDate)
}

const studentsGuard = createLatestRequest()
const queryGuard = createLatestRequest()
const locateGuard = createLatestRequest()

const students        = ref<Student[]>([])
// 此处「学生」select 迭代的是学生名单（roster case），不是班级名字符串 —
// 守卫直接复用视图已有的 listStudents 调用参数（limit: 1000），写回 students。
const refreshStudents = createOnDemandRefresh(async () => {
  const token = studentsGuard.next()
  const res = await listStudents({ limit: 1000 })
  if (!studentsGuard.isCurrent(token)) return
  students.value = res.students ?? []
})
const studentsLoading = ref(false)
const loading         = ref(false)
const queried         = ref(false)
const items           = ref<StudentHistoryItem[]>([])
const summary         = ref<Record<string, number>>({})
const total           = ref(0)
const page            = ref(1)
const editor          = reactive({ visible: false, sessionId: 0 })

// ── Helpers ─────────────────────────────────────────────────────────────────
function formatDate(d: string): string {
  if (!d) return '-'
  return d.replace('T', ' ').slice(0, 16)
}

// ── Load students dropdown ───────────────────────────────────────────────────
async function loadStudents() {
  const token = studentsGuard.next()
  studentsLoading.value = true
  try {
    const res = await listStudents({ limit: 1000 })
    if (!studentsGuard.isCurrent(token)) return
    students.value = res.students ?? []
  } catch {
    // 下拉加载失败不阻塞；用户可刷新页面重试
  } finally {
    if (studentsGuard.isCurrent(token)) {
      studentsLoading.value = false
    }
  }
}

onMounted(loadStudents)

// ── Actions ──────────────────────────────────────────────────────────────────
function handleQuery() {
  if (!form.studentId) {
    ElMessage.warning('请先选择学生')
    return
  }
  if (filterDebounce) clearTimeout(filterDebounce)
  page.value = 1
  runQuery()
}

// ── 即时搜索：选好学生 / 改筛选后 300ms 自动查询，无需点「查询」──────────────
let filterDebounce: ReturnType<typeof setTimeout> | null = null
let suppressAutoQuery = false
watch(
  () => [form.studentId, form.status, form.unmadeOnly, form.startDate, form.endDate],
  () => {
    if (suppressAutoQuery) return
    if (filterDebounce) clearTimeout(filterDebounce)
    locateGuard.invalidate()
    if (!form.studentId) {
      queryGuard.invalidate()
      loading.value = false
      return
    }
    filterDebounce = setTimeout(() => {
      if (!form.studentId) {
        queryGuard.invalidate()
        loading.value = false
        return
      }
      page.value = 1
      runQuery()
    }, 300)
  },
  { deep: true },
)

async function runQuery() {
  if (!form.studentId) {
    queryGuard.invalidate()
    loading.value = false
    return
  }
  const token = queryGuard.next()
  loading.value = true
  try {
    const params: Parameters<typeof getStudentHistory>[0] = {
      student_id: form.studentId,
      limit: PAGE_SIZE,
      offset: (page.value - 1) * PAGE_SIZE,
    }
    if (form.startDate) params.start_date = `${form.startDate}T00:00:00`
    if (form.endDate) params.end_date = `${form.endDate}T23:59:59`
    if (form.status) params.status = form.status
    if (form.unmadeOnly) params.unmade_only = true
    const res = await getStudentHistory(params)
    if (!queryGuard.isCurrent(token)) return
    items.value   = res.items
    summary.value = res.summary
    total.value   = res.total
    queried.value = true
  } catch (e: unknown) {
    if (!queryGuard.isCurrent(token)) return
    const msg = e instanceof Error ? e.message : String(e)
    ElMessage.error(`查询失败：${msg}`)
  } finally {
    if (queryGuard.isCurrent(token)) {
      loading.value = false
    }
  }
}

function handleReset() {
  suppressAutoQuery = true
  if (filterDebounce) clearTimeout(filterDebounce)
  queryGuard.invalidate()
  locateGuard.invalidate()
  loading.value   = false
  form.studentId  = ''
  form.startDate  = ''
  form.endDate    = ''
  form.status     = ''
  form.unmadeOnly = false
  page.value      = 1
  items.value     = []
  summary.value   = {}
  total.value     = 0
  queried.value   = false
  nextTick(() => { suppressAutoQuery = false })
}

function openEditor(sessionId: number) {
  editor.sessionId = sessionId
  editor.visible   = true
}

/** 供父容器（考勤总览常缺勤名单点击）调用：填充学生并立即查询。 */
function openStudent(studentId: string) {
  const id = String(studentId || '').trim()
  if (!id) return
  suppressAutoQuery = true
  form.studentId = id
  handleQuery()
  nextTick(() => { suppressAutoQuery = false })
}

defineExpose({ openStudent })

// ── 拉取当前筛选条件下的全量条目（定位 / 导出共用；单个学生的历史量级很小）──
const FETCH_ALL_PAGE = 500
const FETCH_ALL_MAX = 5000

async function fetchAllItems(overrides: { status?: string; unmadeOnly?: boolean } = {}): Promise<StudentHistoryItem[]> {
  const all: StudentHistoryItem[] = []
  let expected = Infinity
  const status = overrides.status ?? form.status
  const unmadeOnly = overrides.unmadeOnly ?? form.unmadeOnly
  for (let offset = 0; offset < Math.min(expected, FETCH_ALL_MAX); offset += FETCH_ALL_PAGE) {
    const params: Parameters<typeof getStudentHistory>[0] = {
      student_id: form.studentId,
      limit: FETCH_ALL_PAGE,
      offset,
    }
    if (form.startDate) params.start_date = `${form.startDate}T00:00:00`
    if (form.endDate) params.end_date = `${form.endDate}T23:59:59`
    if (status) params.status = status
    if (unmadeOnly) params.unmade_only = true
    const res = await getStudentHistory(params)
    all.push(...res.items)
    expected = res.total
    if (res.items.length < FETCH_ALL_PAGE) break
  }
  return all
}

// ── 定位符：跳到补课/原课所在行（含跨分页翻页 + 高亮闪烁）─────────────────────
const tableRef = ref()
const mobileListRef = ref<HTMLElement | null>(null)
const highlightSessionId = ref(0)
let highlightTimer: ReturnType<typeof setTimeout> | null = null

function rowClassName({ row }: { row: StudentHistoryItem }): string {
  return row.session_id === highlightSessionId.value ? 'row-locate-flash' : ''
}

async function locateSession(targetSessionId: number) {
  if (!targetSessionId || !form.studentId) return
  const token = locateGuard.next()
  const studentId = form.studentId
  try {
    let all = await fetchAllItems()
    if (!locateGuard.isCurrent(token) || form.studentId !== studentId) return
    let idx = all.findIndex((it) => it.session_id === targetSessionId)
    // 目标行可能被状态筛选 / 仅看未补 过滤掉了 → 自动清掉这两个筛选再找一次
    if (idx < 0 && (form.status || form.unmadeOnly)) {
      all = await fetchAllItems({ status: '', unmadeOnly: false })
      if (!locateGuard.isCurrent(token) || form.studentId !== studentId) return
      idx = all.findIndex((it) => it.session_id === targetSessionId)
      if (idx >= 0) {
        suppressAutoQuery = true
        form.status = ''
        form.unmadeOnly = false
        nextTick(() => { suppressAutoQuery = false })
        ElMessage.info('目标课次不在当前筛选内，已清除状态筛选')
      }
    }
    if (idx < 0) {
      ElMessage.warning('未找到关联课次（可能不在当前日期范围内，或课堂已被删除）')
      return
    }
    page.value = Math.floor(idx / PAGE_SIZE) + 1
    await runQuery()
    if (!locateGuard.isCurrent(token) || form.studentId !== studentId) return
    highlightSessionId.value = targetSessionId
    if (highlightTimer) clearTimeout(highlightTimer)
    highlightTimer = setTimeout(() => { highlightSessionId.value = 0 }, 3200)
    await nextTick()
    if (!locateGuard.isCurrent(token)) return
    const el = (isMobile.value ? mobileListRef.value : tableRef.value?.$el) as HTMLElement | undefined
    el?.querySelector('.row-locate-flash')?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  } catch (e: any) {
    if (!locateGuard.isCurrent(token)) return
    ElMessage.error(e?.response?.data?.detail || '定位失败')
  }
}

onBeforeUnmount(() => {
  if (filterDebounce) clearTimeout(filterDebounce)
  if (highlightTimer) clearTimeout(highlightTimer)
})

// ── 备注编辑（不动考勤状态，空串 = 清除；与课堂详情弹窗同一端点）──────────────
async function onEditNote(row: StudentHistoryItem) {
  let value = ''
  try {
    const r = await ElMessageBox.prompt(
      `编辑该生在《${row.title || '未命名'}》的备注（清空保存即删除）：`,
      '编辑备注',
      {
        confirmButtonText: '保存',
        cancelButtonText: '取消',
        inputValue: row.note || '',
        inputPlaceholder: '如：病假、参加竞赛、家长已请假…',
        inputPattern: /^[\s\S]{0,200}$/,
        inputErrorMessage: '备注最长 200 字',
      },
    )
    value = (r.value || '').trim()
  } catch {
    return // 用户取消
  }
  if (value === (row.note || '')) return
  try {
    await setAttendanceNote(row.session_id, form.studentId, value)
    ElMessage.success(value ? '备注已保存' : '备注已清除')
    row.note = value // 就地更新，免整页刷新
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '保存备注失败')
  }
}

// ── 导出当前筛选条件下的全部考勤（前端生成 CSV，UTF-8 BOM）────────────────────
const exporting = ref(false)

function exportStatusText(it: StudentHistoryItem): string {
  if (it.made_up_by_session_id != null) return '已补'
  return statusMap[it.display_status]?.label ?? it.display_status
}

function exportMakeupText(it: StudentHistoryItem): string {
  if (it.made_up_by_session_id != null) return `已在课堂#${it.made_up_by_session_id}补课`
  if (it.display_status === 'makeup' && it.makeup_of?.length) {
    return it.makeup_of.map((m) => `补《${m.title || '未命名'}》#${m.session_id}`).join('；')
  }
  return ''
}

async function handleExportCsv() {
  if (!form.studentId) {
    ElMessage.warning('请先选择学生并查询')
    return
  }
  exporting.value = true
  try {
    const all = await fetchAllItems()
    if (!all.length) {
      ElMessage.warning('当前条件下没有可导出的考勤记录')
      return
    }
    const stu = students.value.find((s) => s.student_id === form.studentId)
    downloadCsv(
      `学生考勤_${stu?.name || form.studentId}_${csvTimestamp()}`,
      ['课堂ID', '日期', '课程', '班级', '状态', '补课关联', '创建老师', '备注'],
      all.map((it) => [
        it.session_id,
        formatDate(it.date),
        it.title || '',
        it.class_name || '',
        exportStatusText(it),
        exportMakeupText(it),
        it.created_by || '',
        it.note || '',
      ]),
    )
    if (all.length >= FETCH_ALL_MAX) {
      ElMessage.warning(`已导出 ${all.length} 条；达到 ${FETCH_ALL_MAX} 条上限，文件可能不完整，请缩小日期范围分批导出`)
    } else {
      ElMessage.success(`已导出 ${all.length} 条`)
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '导出失败')
  } finally {
    exporting.value = false
  }
}
</script>

<style scoped>
.student-attendance-tab {
  padding: 0;
}
.stu-filter-form {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  width: 100%;
}
.stu-filter-form :deep(.el-form-item) {
  margin-bottom: 0;
  margin-right: 0;
}
.date-pair {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  width: 100%;
}
@media (max-width: 480px) {
  .date-pair {
    grid-template-columns: 1fr;
  }
}
.mobile-history-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 12px;
}
.mobile-card-extra-rows {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.mobile-locate-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.mobile-locate-row .locate-link {
  margin-left: 0;
}
.stack-actions-card {
  flex-wrap: wrap;
}
.stack-actions-card :deep(.mobile-card-actions) {
  width: 100%;
  padding-top: 8px;
  margin-top: 4px;
  border-top: 1px solid var(--line-soft);
  justify-content: flex-end;
  gap: 8px;
}
.mobile-history-list :deep(.mobile-card.row-locate-flash) {
  animation: locate-flash 1.1s ease-in-out 3;
}
.locate-link {
  margin-left: 6px;
  font-size: 12px;
  vertical-align: baseline;
}
.locate-link :deep(.el-icon) {
  margin-right: 2px;
  font-size: 12px;
}
.note-cell {
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  max-width: 100%;
}
.note-cell:hover {
  color: var(--el-color-primary);
}
.note-cell--empty {
  opacity: 0.55;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.note-edit-ico {
  font-size: 12px;
  flex: none;
  opacity: 0;
  transition: opacity 0.15s;
}
.note-cell:hover .note-edit-ico {
  opacity: 1;
}
/* 定位命中的行：短暂高亮闪烁，让"补课 ↔ 原课"的关联一眼可见 */
:deep(.el-table .row-locate-flash) > td {
  animation: locate-flash 1.1s ease-in-out 3;
}
@keyframes locate-flash {
  0%, 100% { background-color: transparent; }
  50% { background-color: var(--el-color-primary-light-7); }
}
.summary-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 4px;
}
.summary-tag {
  font-size: 13px;
}
.pager {
  margin-top: 12px;
  justify-content: flex-end;
}
@media (max-width: 900px) {
  .stu-filter-form {
    flex-direction: column;
    align-items: stretch;
  }
  .stu-field-student,
  .stu-field-status,
  .stu-field-check {
    width: 100%;
  }
  .note-edit-ico {
    opacity: 1;
  }
  .pager {
    justify-content: center;
  }
}
@media (hover: none), (pointer: coarse) {
  .note-edit-ico {
    opacity: 1;
  }
}
</style>

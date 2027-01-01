<template>
  <div class="students-list">
    <UiCard>
      <!-- 顶部筛选 + 全局操作 -->
      <UiToolbar>
        <template #filters>
          <el-select
            v-model="filterClass"
            placeholder="全部班级"
            clearable
            filterable
            class="filter-class"
            @change="loadStudents"
            @visible-change="(v: boolean) => v && refreshClasses()"
          >
            <el-option v-for="c in classList" :key="c" :label="c" :value="c" />
          </el-select>
          <el-input
            v-model="searchText"
            placeholder="搜索学号 / 姓名 / 班级"
            clearable
            class="filter-search"
            :prefix-icon="Search"
            @keyup.enter="loadStudents"
          />
          <el-checkbox v-model="showInactive" class="filter-inactive" @change="loadStudents">
            显示停用
          </el-checkbox>
          <UiButton :loading="loading" title="刷新列表" @click="loadStudents">
            <template #icon><el-icon><Refresh /></el-icon></template>
          </UiButton>
        </template>

        <template #right>
          <UiButton variant="primary" @click="openAddStudent">
            <template #icon><el-icon><Plus /></el-icon></template>
            添加学生
          </UiButton>
          <el-dropdown trigger="click" @command="handleToolbarCommand">
            <UiButton>
              更多<el-icon class="el-icon--right"><ArrowDown /></el-icon>
            </UiButton>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="import">导入 CSV</el-dropdown-item>
                <el-dropdown-item command="export">导出学生名单</el-dropdown-item>
                <el-dropdown-item command="renameClass" divided>批量改班级名</el-dropdown-item>
                <el-dropdown-item command="grade">批量设置年级</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </template>
      </UiToolbar>

      <!-- 选中后浮起的批量操作栏 (桌面端; 移动端由底部 MobileActionBar 承接) -->
      <div v-if="!isMobile && selectedStudents.length > 0" class="batch-bar">
        <div class="batch-bar-left">
          <span class="batch-count">已选 {{ selectedStudents.length }} 名学生</span>
          <button type="button" class="batch-clear" @click="clearSelection">取消选择</button>
        </div>
        <div class="batch-bar-right">
          <UiButton variant="danger" size="sm" @click="handleBatchDelete">
            <template #icon><el-icon><Delete /></el-icon></template>
            批量删除
          </UiButton>
          <UiButton size="sm" @click="openGradeDialog(selectedStudents.map((s) => s.student_id))">
            设置年级
          </UiButton>
        </div>
      </div>

      <!-- Mobile: 选择模式提示 -->
      <div v-if="isMobile" class="mobile-select-bar">
        <span v-if="!mobileSelectMode" class="muted">共 {{ filteredStudents.length }} 名学生</span>
        <template v-else>
          <div class="mobile-select-btns">
            <el-button text size="small" @click="mobileSelectAll">全选本页</el-button>
            <el-button text size="small" @click="clearSelection">清空</el-button>
          </div>
        </template>
        <el-button text type="primary" size="small" @click="mobileSelectMode = !mobileSelectMode">
          {{ mobileSelectMode ? '退出选择' : '多选' }}
        </el-button>
      </div>

      <!-- Mobile: 学生卡片列表 -->
      <div v-if="isMobile" v-loading="loading" class="students-card-list">
        <MobileListCard
          v-for="row in paginatedStudents"
          :key="row.student_id"
          :selectable="mobileSelectMode"
          :selected="selectedIdSet.has(row.student_id)"
          @update:selected="(val: boolean) => toggleMobileSelect(row, val)"
        >
          <template #title>
            <div class="card-title-row" :class="{ 'is-inactive-text': row.status === 'inactive' }">
              <div class="student-avatar" :style="avatarStyle(row)">
                <span>{{ avatarInitial(row) }}</span>
              </div>
              <span class="card-name">{{ row.name }}</span>
              <el-tag v-if="row.status === 'inactive'" type="info" size="small" effect="plain">停用</el-tag>
            </div>
          </template>
          <template #status>
            <el-tag :type="row.status === 'active' ? 'success' : 'info'" size="small">
              {{ row.status === 'active' ? '启用' : '停用' }}
            </el-tag>
          </template>
          <template #meta>
            <span>{{ row.student_id }}</span>
            <span>{{ classDisplay(row) }}</span>
          </template>
          <template #actions>
            <el-dropdown trigger="click" @command="(cmd: string) => handleRowCommand(cmd, row)">
              <el-button text type="primary" size="small">
                <el-icon><MoreFilled /></el-icon>
              </el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="edit">编辑</el-dropdown-item>
                  <el-dropdown-item command="toggle">{{ row.status === 'active' ? '停用' : '启用' }}</el-dropdown-item>
                  <el-dropdown-item command="delete">删除</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </template>
        </MobileListCard>
        <el-empty v-if="!paginatedStudents.length && !loading" description="暂无匹配学生" />
      </div>

      <!-- Desktop: 表格 -->
      <el-table
        v-else
        ref="tableRef"
        v-loading="loading"
        :data="paginatedStudents"
        stripe
        empty-text="暂无匹配学生"
        :row-class-name="tableRowClassName"
        @selection-change="onSelectionChange"
        @row-contextmenu="onRowContextMenu"
      >
        <el-table-column type="selection" width="46" />
        <el-table-column label="学生" prop="name" min-width="180" sortable>
          <template #default="{ row }">
            <div class="stu-cell">
              <div
                class="student-avatar"
                :style="avatarStyle(row)"
                title="显示姓名首字"
              >
                <span>{{ avatarInitial(row) }}</span>
              </div>
              <div class="stu-info">
                <div class="stu-name-line">
                  <span class="stu-name">{{ row.name }}</span>
                  <el-tag v-if="row.status === 'inactive'" size="small" type="info" effect="plain">停用</el-tag>
                </div>
                <div class="stu-sid">{{ row.student_id }}</div>
              </div>
            </div>
          </template>
        </el-table-column>

        <el-table-column prop="class_name" label="班级" min-width="170" sortable>
          <template #default="{ row }">
            <span class="primary-class">{{ row.class_name || '—' }}</span>
            <el-tag
              v-for="c in (row.extra_classes || [])"
              :key="c"
              size="small"
              type="info"
              effect="plain"
              class="extra-class-tag"
              :title="`附加班：${c}`"
            >
              +{{ c }}
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column label="年级" width="110">
          <template #default="{ row }">
            <span v-if="Number(row.grade || 0) > 0">{{ gradeLabel(Number(row.grade)) }}</span>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>

        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="row.status === 'inactive' ? 'info' : 'success'" size="small" effect="light">
              {{ row.status === 'inactive' ? '停用' : '启用' }}
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column v-if="auth.isAdmin" prop="created_by" label="创建者" width="120">
          <template #default="{ row }">
            <span v-if="row.created_by">{{ row.created_by }}</span>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>

        <el-table-column label="操作" width="146" fixed="right">
          <template #default="{ row }">
            <div class="row-actions" @click.stop>
              <UiButton variant="text" size="sm" @click="openEditStudent(row)">编辑</UiButton>
              <el-dropdown trigger="click" @command="(cmd: string) => handleRowCommand(cmd, row)">
                <UiButton variant="text" size="sm">
                  更多<el-icon class="el-icon--right"><ArrowDown /></el-icon>
                </UiButton>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="toggle">{{ row.status === 'active' ? '停用学生' : '启用学生' }}</el-dropdown-item>
                    <el-dropdown-item command="delete">删除学生</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </template>
        </el-table-column>
      </el-table>

      <!-- 分页 -->
      <div v-if="filteredStudents.length > 0" class="table-footer">
        <span v-if="!isMobile" class="muted">
          右键表格行可快速操作
        </span>
        <el-pagination
          :size="isMobile ? 'small' : 'default'"
          :current-page="currentPage"
          :page-size="pageSize"
          :total="total"
          :page-sizes="[20, 50, 100, 200]"
          :layout="isMobile ? 'prev, pager, next' : 'total, sizes, prev, pager, next'"
          @current-change="handlePageChange"
          @size-change="handleSizeChange"
        />
      </div>
    </UiCard>

    <!-- Mobile: 浮动批量操作栏 -->
    <MobileActionBar
      v-if="isMobile"
      :show="mobileSelectMode && selectedStudents.length > 0"
      :count="selectedStudents.length"
    >
      <el-button type="danger" size="small" @click="handleBatchDelete">
        <el-icon><Delete /></el-icon><span>批量删除</span>
      </el-button>
    </MobileActionBar>

    <!-- 右键菜单 -->
    <ContextMenu
      v-model="ctx.visible"
      :x="ctx.x"
      :y="ctx.y"
      :header="ctx.row ? `${ctx.row.name}（${ctx.row.student_id}）` : undefined"
      :items="ctxMenuItems"
    />

    <!-- 子弹窗与详情抽屉 -->
    <StudentEditDialog
      v-model="showEditDialog"
      :student="editingStudent"
      :class-list="classList"
      :is-mobile="isMobile"
      @saved="reloadAll"
    />

    <StudentCsvDialogs
      v-model:show-import="showImportDialog"
      v-model:show-export="showExportDialog"
      v-model:show-rename-class="showRenameClassDialog"
      :class-list="classList"
      :students="students"
      :default-class="filterClass"
      :is-admin="auth.isAdmin"
      :is-mobile="isMobile"
      @refresh-classes="refreshClasses"
      @changed="onCsvOrClassChanged"
    />
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'StudentsList' })
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox, type TableInstance } from 'element-plus'
import {
  ArrowDown,
  Delete,
  Edit,
  MoreFilled,
  Plus,
  Refresh,
  Search,
  SwitchButton,
} from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'
import {
  listStudents,
  upsertStudent,
  listStudentClasses,
  deleteStudent,
  deleteStudentsBatch,
  setStudentsGrade,
  type Student,
} from '@/api/students'
import { useIsMobile } from '@/utils/responsive'
import { usePagination } from '@/composables/usePagination'
import { createOnDemandRefresh } from '@/utils/onDemandRefresh'
import { createLatestRequest } from '@/utils/latestRequest'
import MobileListCard from '@/components/common/MobileListCard.vue'
import MobileActionBar from '@/components/common/MobileActionBar.vue'
import ContextMenu, { type ContextMenuItem } from '@/components/common/ContextMenu.vue'
import { UiButton, UiCard, UiToolbar } from '@/components/ui'
import StudentEditDialog from './StudentEditDialog.vue'
import StudentCsvDialogs from './StudentCsvDialogs.vue'
import {
  avatarInitial,
  avatarStyle,
  classDisplay,
  filterStudents,
} from './studentHelpers'

const auth = useAuthStore()
const isMobile = useIsMobile(900)

// ── 数据状态 ──
const students = ref<Student[]>([])
const classList = ref<string[]>([])
const loading = ref(false)
const filterClass = ref('')
const searchText = ref('')
const showInactive = ref(false)

const studentsGuard = createLatestRequest()
const classesGuard = createLatestRequest()
const refreshClasses = createOnDemandRefresh(async () => {
  const token = classesGuard.next()
  const r = await listStudentClasses()
  if (!classesGuard.isCurrent(token)) return
  if (r && r.ok) classList.value = r.classes
})

const filteredStudents = computed(() => filterStudents(students.value, searchText.value))

const {
  currentPage,
  pageSize,
  total,
  paginatedData: paginatedStudents,
  handlePageChange,
  handleSizeChange,
  resetPage,
} = usePagination(filteredStudents, 50)

watch(searchText, () => resetPage())

// ── 弹窗控制 ──
const showEditDialog = ref(false)
const editingStudent = ref<Student | null>(null)
const showImportDialog = ref(false)
const showExportDialog = ref(false)
const showRenameClassDialog = ref(false)

// ── 勾选控制 ──
const tableRef = ref<TableInstance>()
const selectedStudents = ref<Student[]>([])
const selectedStudentIds = computed(() => selectedStudents.value.map((r) => r.student_id))
const selectedIdSet = computed(() => new Set(selectedStudentIds.value))
const mobileSelectMode = ref(false)

function clearSelection() {
  selectedStudents.value = []
  tableRef.value?.clearSelection()
}

function onSelectionChange(rows: Student[]) {
  selectedStudents.value = rows
}

function toggleMobileSelect(row: Student, checked: boolean) {
  if (checked) {
    if (!selectedIdSet.value.has(row.student_id)) {
      selectedStudents.value = [...selectedStudents.value, row]
    }
  } else {
    selectedStudents.value = selectedStudents.value.filter((r) => r.student_id !== row.student_id)
  }
}

function mobileSelectAll() {
  selectedStudents.value = [...paginatedStudents.value]
}

// ── 加载 ──
async function loadStudents() {
  const token = studentsGuard.next()
  loading.value = true
  try {
    const res = await listStudents({
      class_name: filterClass.value || undefined,
      status: showInactive.value ? undefined : 'active',
      limit: 5000,
    })
    if (!studentsGuard.isCurrent(token)) return
    if (res.ok) {
      students.value = res.students
      resetPage()
    }
  } catch {
    // ignore
  } finally {
    if (studentsGuard.isCurrent(token)) loading.value = false
  }
}

async function loadClasses() {
  const token = classesGuard.next()
  try {
    const res = await listStudentClasses()
    if (!classesGuard.isCurrent(token)) return
    if (res.ok) classList.value = res.classes
  } catch {
    // ignore
  }
}

async function reloadAll() {
  await Promise.all([loadStudents(), loadClasses()])
}

function onCsvOrClassChanged(payload?: { renamedFrom?: string; renamedTo?: string }) {
  if (payload?.renamedFrom && payload?.renamedTo && filterClass.value === payload.renamedFrom) {
    filterClass.value = payload.renamedTo
  }
  void reloadAll()
}

// ── 工具栏 / 行操作 / 右键菜单 ──
function openAddStudent() {
  editingStudent.value = null
  showEditDialog.value = true
}

function openEditStudent(s: Student) {
  editingStudent.value = s
  showEditDialog.value = true
}

function handleToolbarCommand(cmd: string) {
  if (cmd === 'import') showImportDialog.value = true
  else if (cmd === 'export') showExportDialog.value = true
  else if (cmd === 'renameClass') showRenameClassDialog.value = true
  else if (cmd === 'grade') openGradeDialog(null)
}

function gradeLabel(grade: number): string {
  if (grade >= 1 && grade <= 6) return `小学${['一', '二', '三', '四', '五', '六'][grade - 1]}年级`
  if (grade >= 7 && grade <= 9) return `初中${['一', '二', '三'][grade - 7]}年级`
  if (grade >= 10 && grade <= 12) return `高中${['一', '二', '三'][grade - 10]}年级`
  if (grade >= 13 && grade <= 16) return `大学${['一', '二', '三', '四'][grade - 13]}年级`
  return ''
}

async function openGradeDialog(studentIds: string[] | null) {
  try {
    const { value } = await ElMessageBox.prompt(
      '输入年级数字：1-6 小学，7-9 初中，10-12 高中，13-16 大学，0 清除。' +
        (studentIds ? `\n将应用到选中的 ${studentIds.length} 名学生。` : '\n在提示后选择班级：先输入年级号。'),
      '设置年级',
      {
        inputPattern: /^(?:0|[1-9]|1[0-6])$/,
        inputErrorMessage: '请输入 0-16 的数字',
      },
    )
    const grade = Number(value)
    if (studentIds && studentIds.length) {
      await setStudentsGrade({ student_ids: studentIds, grade })
      ElMessage.success('已更新年级')
      await loadStudents()
      return
    }
    // 按班级批量设置
    const { value: cls } = await ElMessageBox.prompt('输入班级名称（主班/附加班均可）', '批量设置年级', {
      inputPattern: /\S/,
      inputErrorMessage: '请输入班级名',
    })
    const res = await setStudentsGrade({ class_name: String(cls).trim(), grade })
    ElMessage.success(`已更新 ${res.updated || 0} 名学生的年级`)
    await loadStudents()
  } catch {
    /* 取消 */
  }
}

function tableRowClassName({ row }: { row: Student }): string {
  return row.status === 'inactive' ? 'inactive-row' : ''
}

const ctx = reactive<{ visible: boolean; x: number; y: number; row: Student | null }>({
  visible: false,
  x: 0,
  y: 0,
  row: null,
})

function onRowContextMenu(row: Student, _column: unknown, event: MouseEvent) {
  event.preventDefault()
  ctx.row = row
  ctx.x = event.clientX
  ctx.y = event.clientY
  ctx.visible = true
}

const ctxMenuItems = computed<ContextMenuItem[]>(() => {
  const row = ctx.row
  if (!row) return []
  return [
    { label: '编辑学生信息', icon: Edit, action: () => openEditStudent(row) },
    {
      label: row.status === 'active' ? '停用该学生' : '重新启用',
      icon: SwitchButton,
      action: () => toggleStatus(row),
    },
    { separator: true },
    { label: '删除学生', icon: Delete, danger: true, action: () => handleDeleteOne(row) },
  ]
})

function handleRowCommand(cmd: string, row: Student) {
  if (cmd === 'edit') openEditStudent(row)
  else if (cmd === 'toggle') toggleStatus(row)
  else if (cmd === 'delete') handleDeleteOne(row)
}

async function toggleStatus(s: Student) {
  const newStatus = s.status === 'active' ? 'inactive' : 'active'
  try {
    await upsertStudent({ student_id: s.student_id, name: s.name, class_name: s.class_name, status: newStatus })
    ElMessage.success(newStatus === 'active' ? '已启用' : '已停用')
    await loadStudents()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '操作失败')
  }
}

async function handleDeleteOne(s: Student) {
  try {
    await ElMessageBox.confirm(`确定要删除学生 ${s.name}（${s.student_id}）吗？`, '删除确认', { type: 'warning' })
    await deleteStudent(s.student_id)
    ElMessage.success('已删除')
    await reloadAll()
  } catch (e: any) {
    if (e !== 'cancel') ElMessage.error(e?.response?.data?.detail || '删除失败')
  }
}

async function handleBatchDelete() {
  const ids = selectedStudentIds.value
  if (!ids.length) return
  try {
    await ElMessageBox.confirm(`确定要删除选中的 ${ids.length} 名学生吗？此操作不可恢复。`, '批量删除确认', { type: 'warning' })
    const res = await deleteStudentsBatch(ids)
    ElMessage.success(`已删除 ${res.deleted_count} 名学生`)
    clearSelection()
    await reloadAll()
  } catch (e: any) {
    if (e !== 'cancel') ElMessage.error(e?.response?.data?.detail || '删除失败')
  }
}

onMounted(async () => {
  await loadClasses()
  await loadStudents()
})
</script>

<style scoped lang="scss">
.students-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.filter-class { width: 170px; }
.filter-search { width: 220px; }
.filter-currency { width: 136px; }
.filter-inactive { margin: 0 4px; }

.batch-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 14px;
  margin-bottom: 14px;
  background: var(--brand-soft);
  border: 1px solid color-mix(in srgb, var(--brand) 26%, transparent);
  border-radius: 10px;
}

.batch-bar-left {
  display: flex;
  align-items: center;
  gap: 12px;
}

.batch-count {
  font-size: 13px;
  font-weight: 600;
  color: var(--brand-ink);
}

.batch-clear {
  border: 0;
  background: none;
  color: var(--ink-500);
  font-size: 12px;
  cursor: pointer;
  padding: 0;

  &:hover { color: var(--ink-900); text-decoration: underline; }
}

.batch-bar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.stu-cell {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.stu-info {
  min-width: 0;
}

.stu-name-line {
  display: flex;
  align-items: center;
  gap: 6px;
}

.stu-name {
  font-weight: 600;
  color: var(--ink-900);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stu-sid {
  font-size: 12px;
  color: var(--ink-400);
  font-variant-numeric: tabular-nums;
}

.student-avatar {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  font-weight: 600;
  font-size: 14px;
  background-size: cover;
  background-position: center;
  background-repeat: no-repeat;
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.35);
  user-select: none;
}

.primary-class {
  color: var(--ink-700);
}

.extra-class-tag {
  margin-left: 4px;
  font-weight: 400;
}

.balance-pill {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 44px;
  padding: 2px 10px;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  background: var(--surface-2);
  color: var(--ink-500);

  &.positive {
    background: var(--good-soft);
    color: var(--good);
  }
  &.negative {
    background: var(--bad-soft);
    color: var(--bad);
  }
}

.row-actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.mini-op {
  height: 26px;
  min-width: 34px;
  padding: 0 8px;
  border-radius: 7px;
  border: 1px solid transparent;
  font: inherit;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  transition: background 0.15s, transform 0.12s;

  &:active { transform: scale(0.95); }

  &--plus {
    background: var(--good-soft);
    color: var(--good);
    border-color: color-mix(in srgb, var(--good) 24%, transparent);
    &:hover { background: color-mix(in srgb, var(--good) 20%, transparent); }
  }

  &--minus {
    background: var(--bad-soft);
    color: var(--bad);
    border-color: color-mix(in srgb, var(--bad) 24%, transparent);
    &:hover { background: color-mix(in srgb, var(--bad) 20%, transparent); }
  }
}

:deep(.clickable-row) {
  cursor: pointer;
}

:deep(.inactive-row) {
  opacity: 0.62;
}

.table-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 14px;
}

.muted {
  color: var(--ink-400);
  font-size: 12px;
}

.mobile-select-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 0 8px;
  gap: 8px;
}

.mobile-select-btns {
  display: flex;
  align-items: center;
  gap: 4px;
}

.students-card-list {
  display: flex;
  flex-direction: column;
  min-height: 120px;
}

.card-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.card-name {
  font-weight: 600;
}

.is-inactive-text {
  opacity: 0.68;
}

.num-tag {
  font-variant-numeric: tabular-nums;
}

@media (max-width: 900px) {
  .filter-class,
  .filter-search,
  .filter-currency {
    flex: 1 1 150px;
    min-width: 0;
    width: auto;
  }

  .table-footer {
    justify-content: center;
    padding-bottom: 64px;
  }
}
</style>

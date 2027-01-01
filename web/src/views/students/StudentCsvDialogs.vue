<template>
  <!-- 批量改班级 -->
  <el-dialog
    v-model="renameVisible"
    title="批量修改班级名"
    :width="isMobile ? '94%' : '460px'"
  >
    <el-form
      :label-width="isMobile ? 'auto' : '88px'"
      :label-position="isMobile ? 'top' : 'right'"
    >
      <el-form-item label="原班级">
        <el-select
          v-model="renameClassForm.old_class"
          placeholder="选择要修改的班级"
          filterable
          style="width: 100%"
          @visible-change="(v: boolean) => v && emit('refreshClasses')"
        >
          <el-option v-for="c in classList" :key="c" :label="c" :value="c" />
        </el-select>
      </el-form-item>
      <el-form-item label="新班级名">
        <el-autocomplete
          v-model="renameClassForm.new_class"
          :fetch-suggestions="classAutoComplete"
          placeholder="输入新班级名（若与已有班级同名则会合并）"
          clearable
          style="width: 100%"
        />
      </el-form-item>
    </el-form>
    <div class="dialog-tip">
      <el-icon><InfoFilled /></el-icon>
      <span>
        将会把 <b>{{ renameClassForm.old_class || '—' }}</b> 下的
        <b>{{ renameClassAffectedCount }}</b> 名学生全部改为新班级名。
        若新班级名已存在，相当于将两个班级合并。
      </span>
    </div>
    <template #footer>
      <UiButton @click="renameVisible = false">取消</UiButton>
      <UiButton variant="primary" :loading="renamingClass" @click="handleRenameClass">确定</UiButton>
    </template>
  </el-dialog>

  <!-- 导入 CSV -->
  <el-dialog
    v-model="importVisible"
    title="导入学生 CSV"
    :width="isMobile ? '94%' : '540px'"
  >
    <div class="import-hint">
      <div class="import-hint-title">CSV 文件格式（UTF-8 编码，支持中英文表头）</div>
      <code>student_id,name,class_name,status</code>
      <div class="import-hint-sub">示例（「导出学生名单」生成的文件可直接再导入）：</div>
      <code>20260001,张三,高一(1)班,active</code>
    </div>

    <el-upload
      action=""
      :auto-upload="false"
      :limit="1"
      accept=".csv"
      :on-change="handleFileChange"
      :on-remove="() => { importFile = null; importResult = null }"
    >
      <UiButton variant="primary">
        <template #icon><el-icon><Upload /></el-icon></template>
        选择 CSV 文件
      </UiButton>
    </el-upload>

    <el-form
      :label-width="isMobile ? 'auto' : '88px'"
      :label-position="isMobile ? 'top' : 'right'"
      class="import-options"
    >
      <el-form-item label="重复学号">
        <el-radio-group v-model="importForm.conflict">
          <el-radio value="skip">跳过已存在的学生</el-radio>
          <el-radio value="overwrite">覆盖更新已存在的</el-radio>
        </el-radio-group>
      </el-form-item>
      <el-form-item v-if="importForm.conflict === 'overwrite'" label="覆盖字段">
        <el-checkbox-group v-model="importForm.updateFields">
          <el-checkbox value="name">姓名</el-checkbox>
          <el-checkbox value="class_name">班级</el-checkbox>
          <el-checkbox value="status">状态</el-checkbox>
        </el-checkbox-group>
        <div class="hint-line">仅勾选的字段会被 CSV 覆盖，其余保持原值。</div>
      </el-form-item>
    </el-form>

    <div v-if="importResult" class="import-result">
      <el-alert :type="(importResult.failed_rows || 0) > 0 ? 'warning' : 'success'" :closable="false">
        <template #title>
          导入完成：新增 {{ importResult.created_rows || 0 }} 条，更新 {{ importResult.updated_rows || 0 }} 条，
          跳过 {{ importResult.skipped_rows || 0 }} 条，失败 {{ importResult.failed_rows || 0 }} 条
        </template>
      </el-alert>
      <div v-if="importErrors.length" class="import-error-list">
        <div v-for="e in importErrors" :key="`${e.row}-${e.student_id}`" class="import-error-row">
          第 {{ e.row }} 行 · {{ e.student_id || '(空学号)' }} {{ e.name }}：{{ e.error }}
        </div>
      </div>
    </div>

    <template #footer>
      <UiButton @click="importVisible = false">取消</UiButton>
      <UiButton variant="primary" :loading="importing" :disabled="!importFile" @click="handleImport">
        开始导入
      </UiButton>
    </template>
  </el-dialog>

  <!-- 导出学生名单 -->
  <el-dialog
    v-model="exportVisible"
    title="导出学生名单"
    :width="isMobile ? '94%' : '520px'"
  >
    <el-form
      :label-width="isMobile ? 'auto' : '88px'"
      :label-position="isMobile ? 'top' : 'right'"
    >
      <el-form-item label="班级范围">
        <el-select
          v-model="exportForm.classes"
          multiple
          filterable
          clearable
          collapse-tags
          collapse-tags-tooltip
          placeholder="全部班级"
          style="width: 100%"
          @visible-change="(v: boolean) => v && emit('refreshClasses')"
        >
          <el-option v-for="c in classList" :key="c" :label="c" :value="c" />
        </el-select>
        <div class="hint-line">不选 = 全部班级（按主班或附加班匹配），范围随账号权限自动裁剪。</div>
      </el-form-item>
      <el-form-item label="导出字段">
        <el-checkbox-group v-model="exportForm.fields" class="export-fields">
          <el-checkbox value="student_id" disabled>学号</el-checkbox>
          <el-checkbox value="name" disabled>姓名</el-checkbox>
          <el-checkbox value="class_name">班级</el-checkbox>
          <el-checkbox value="status">状态</el-checkbox>
          <el-checkbox value="extra_classes">附加班</el-checkbox>
          <el-checkbox v-if="isAdmin" value="created_by">创建者</el-checkbox>
          <el-checkbox value="created_at">创建时间</el-checkbox>
        </el-checkbox-group>
        <div class="hint-line">学号 / 姓名固定导出；导出文件（UTF-8）可直接再次导入。</div>
      </el-form-item>
    </el-form>
    <template #footer>
      <UiButton @click="exportVisible = false">取消</UiButton>
      <UiButton variant="primary" :loading="exporting" @click="handleExport">导出 CSV</UiButton>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { InfoFilled, Upload } from '@element-plus/icons-vue'
import { UiButton } from '@/components/ui'
import {
  listStudents,
  importStudentsCsv,
  renameStudentClass,
  type Student,
  type StudentImportResult,
} from '@/api/students'
import { downloadCsv, csvTimestamp } from '@/utils/csvExport'

const props = defineProps<{
  showImport: boolean
  showExport: boolean
  showRenameClass: boolean
  classList: string[]
  students: Student[]
  defaultClass: string
  isAdmin: boolean
  isMobile: boolean
}>()

const emit = defineEmits<{
  (e: 'update:showImport', v: boolean): void
  (e: 'update:showExport', v: boolean): void
  (e: 'update:showRenameClass', v: boolean): void
  (e: 'refreshClasses'): void
  (e: 'changed', payload?: { renamedFrom?: string; renamedTo?: string }): void
}>()

const importVisible = computed({
  get: () => props.showImport,
  set: (v) => emit('update:showImport', v),
})
const exportVisible = computed({
  get: () => props.showExport,
  set: (v) => emit('update:showExport', v),
})
const renameVisible = computed({
  get: () => props.showRenameClass,
  set: (v) => emit('update:showRenameClass', v),
})

// ── 批量改班级 ──
const renamingClass = ref(false)
const renameClassForm = ref({ old_class: '', new_class: '' })
const renameClassAffectedCount = computed(() => {
  const c = renameClassForm.value.old_class
  if (!c) return 0
  return props.students.filter((s) => s.class_name === c).length
})

watch(renameVisible, (open) => {
  if (open) {
    renameClassForm.value = { old_class: props.defaultClass || '', new_class: '' }
  }
})

function classAutoComplete(queryString: string, cb: (results: { value: string }[]) => void) {
  const results = props.classList
    .filter((c) => !queryString || c.toLowerCase().includes(queryString.toLowerCase()))
    .map((c) => ({ value: c }))
  cb(results)
}

async function handleRenameClass() {
  const oldCls = renameClassForm.value.old_class.trim()
  const newCls = renameClassForm.value.new_class.trim()
  if (!oldCls) { ElMessage.warning('请选择要修改的原班级'); return }
  if (!newCls) { ElMessage.warning('请输入新班级名'); return }
  if (oldCls === newCls) { ElMessage.info('新旧班级名相同，无需修改'); return }
  try {
    await ElMessageBox.confirm(
      `确定要把班级「${oldCls}」下的 ${renameClassAffectedCount.value} 名学生全部改为「${newCls}」吗？`,
      '批量改班级确认',
      { type: 'warning' },
    )
  } catch {
    return
  }
  renamingClass.value = true
  try {
    const res = await renameStudentClass(oldCls, newCls)
    ElMessage.success(`已更新 ${res.updated_count} 名学生的班级`)
    renameVisible.value = false
    emit('changed', { renamedFrom: oldCls, renamedTo: newCls })
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '修改失败')
  } finally {
    renamingClass.value = false
  }
}

// ── 导入 CSV ──
const importing = ref(false)
const importFile = ref<File | null>(null)
const importResult = ref<StudentImportResult | null>(null)
const importErrors = computed(() => importResult.value?.batch?.error_rows || [])
const importForm = ref<{ conflict: 'skip' | 'overwrite'; updateFields: string[] }>({
  conflict: 'skip',
  updateFields: ['name', 'class_name', 'status'],
})

function handleFileChange(file: any) {
  importFile.value = file?.raw || null
  importResult.value = null
}

async function handleImport() {
  if (!importFile.value) return
  importing.value = true
  try {
    const isOverwrite = importForm.value.conflict === 'overwrite'
    const res = await importStudentsCsv(importFile.value, {
      conflict: importForm.value.conflict,
      update_name: isOverwrite && importForm.value.updateFields.includes('name'),
      update_class: isOverwrite && importForm.value.updateFields.includes('class_name'),
      update_status: isOverwrite && importForm.value.updateFields.includes('status'),
    })
    importResult.value = res
    const parts = [
      `新增 ${res.created_rows || 0}`,
      `更新 ${res.updated_rows || 0}`,
      `跳过 ${res.skipped_rows || 0}`,
      `失败 ${res.failed_rows || 0}`,
    ]
    if ((res.failed_rows || 0) > 0) ElMessage.warning(`导入完成：${parts.join('，')}`)
    else ElMessage.success(`导入完成：${parts.join('，')}`)
    emit('changed')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '导入失败')
  } finally {
    importing.value = false
  }
}

// ── 导出 CSV ──
const exporting = ref(false)
const exportForm = ref<{ classes: string[]; fields: string[] }>({
  classes: [],
  fields: ['student_id', 'name', 'class_name', 'status'],
})

watch(exportVisible, (open) => {
  if (open) {
    exportForm.value.classes = props.defaultClass ? [props.defaultClass] : []
  }
})

const EXPORT_COLUMNS: Array<{ field: string; label: string; get: (s: Student) => string }> = [
  { field: 'student_id', label: '学号', get: (s) => s.student_id },
  { field: 'name', label: '姓名', get: (s) => s.name },
  { field: 'class_name', label: '班级', get: (s) => s.class_name || '' },
  { field: 'status', label: '状态', get: (s) => (s.status === 'inactive' ? 'inactive' : 'active') },
  { field: 'extra_classes', label: '附加班', get: (s) => (s.extra_classes || []).join(';') },
  { field: 'created_by', label: '创建者', get: (s) => s.created_by || '' },
  { field: 'created_at', label: '创建时间', get: (s) => s.created_at || '' },
]

async function handleExport() {
  exporting.value = true
  try {
    const res = await listStudents({ limit: 5000 })
    if (!res.ok) throw new Error('load failed')
    let rows = res.students
    if (exportForm.value.classes.length) {
      const cs = new Set(exportForm.value.classes)
      rows = rows.filter((s) => cs.has(s.class_name) || (s.extra_classes || []).some((c) => cs.has(c)))
    }
    const cols = EXPORT_COLUMNS.filter((c) =>
      c.field === 'student_id' || c.field === 'name' || exportForm.value.fields.includes(c.field),
    )
    downloadCsv(
      `学生名单_${csvTimestamp()}`,
      cols.map((c) => c.label),
      rows.map((r) => cols.map((c) => c.get(r))),
    )
    if (res.students.length >= 5000) {
      ElMessage.warning(`已导出 ${rows.length} 名学生；数据已达 5000 条上限，可能未含全部学生`)
    } else {
      ElMessage.success(`已导出 ${rows.length} 名学生`)
    }
    exportVisible.value = false
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '导出失败')
  } finally {
    exporting.value = false
  }
}
</script>

<style scoped lang="scss">
.dialog-tip {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  color: var(--ink-500);
  font-size: 12px;
  line-height: 1.5;
  margin-top: 6px;
  padding: 10px 12px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 8px;
}

.import-hint {
  margin-bottom: 14px;
  padding: 12px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  color: var(--ink-500);
  font-size: 12px;

  .import-hint-title {
    font-weight: 600;
    color: var(--ink-700);
    margin-bottom: 6px;
  }

  .import-hint-sub {
    margin: 8px 0 4px;
  }

  code {
    display: block;
    background: var(--surface);
    border: 1px solid var(--line-soft);
    color: var(--ink-900);
    padding: 5px 8px;
    border-radius: 6px;
    font-family: var(--font-mono, monospace);
    overflow-x: auto;
  }
}

.import-options {
  margin-top: 14px;
}

.hint-line {
  margin-top: 4px;
  font-size: 12px;
  line-height: 1.45;
  color: var(--ink-400);
}

.import-result {
  margin-top: 12px;
}

.import-error-list {
  margin-top: 8px;
  padding: 8px 10px;
  max-height: 160px;
  overflow-y: auto;
  font-size: 12px;
  color: var(--ink-500);
  background: var(--surface-2);
  border-radius: 8px;

  .import-error-row {
    padding: 2px 0;
    word-break: break-all;
  }
}

.export-fields {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 12px;
}
</style>

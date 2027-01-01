<template>
  <el-dialog
    :model-value="modelValue"
    :title="`为 ${studentName || studentId} 标记补课`"
    width="720px"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
    @open="reload"
  >
    <el-input
      v-model="keyword"
      placeholder="搜索课程名 / 班级"
      clearable
      style="margin-bottom: 12px"
      @input="onSearch"
    />
    <el-table :data="items" v-loading="loading" height="380" @selection-change="onSel">
      <el-table-column type="selection" width="44" />
      <el-table-column label="日期" width="160">
        <template #default="{ row }">{{ fmtDate(row.started_at || row.created_at) }}</template>
      </el-table-column>
      <el-table-column prop="title" label="课程" min-width="120" show-overflow-tooltip />
      <el-table-column prop="class_name" label="班级" width="120" show-overflow-tooltip />
      <el-table-column label="状态" width="90">
        <template #default="{ row }">
          <el-tag :type="tagType(row.status)" size="small">{{ label(row.status) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="created_by" label="创建老师" width="110" show-overflow-tooltip />
      <template #empty>
        <span>没有可补的漏课记录</span>
      </template>
    </el-table>
    <template #footer>
      <span style="float: left; color: #909399">已选 {{ selected.length }} 节</span>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :disabled="!selected.length" :loading="submitting" @click="submit">
        确认补课
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, watch, onBeforeUnmount } from 'vue'
import { ElMessage } from 'element-plus'
import { listMakeupCandidates, markMakeup, type MakeupCandidate } from '@/api/classSession'
import { createLatestRequest } from '@/utils/latestRequest'

const props = defineProps<{
  modelValue: boolean
  sessionId: number
  studentId: string
  studentName?: string
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'done'): void
}>()

const items = ref<MakeupCandidate[]>([])
const selected = ref<MakeupCandidate[]>([])
const keyword = ref('')
const loading = ref(false)
const submitting = ref(false)
let timer: ReturnType<typeof setTimeout> | undefined

const loadGuard = createLatestRequest()

async function reload() {
  const token = loadGuard.next()
  selected.value = []
  loading.value = true
  try {
    const r = await listMakeupCandidates({
      student_id: props.studentId,
      exclude_session_id: props.sessionId,
      keyword: keyword.value || undefined,
    })
    if (!loadGuard.isCurrent(token)) return
    items.value = r.items || []
  } catch (e: any) {
    if (!loadGuard.isCurrent(token)) return
    ElMessage.error(e?.response?.data?.detail || '加载候选失败')
  } finally {
    if (loadGuard.isCurrent(token)) loading.value = false
  }
}

function onSearch() {
  if (timer) clearTimeout(timer)
  timer = setTimeout(reload, 300)
}

watch(() => props.modelValue, (v) => {
  if (!v) {
    if (timer) { clearTimeout(timer); timer = undefined }
    loadGuard.invalidate()
    loading.value = false
  }
})

onBeforeUnmount(() => {
  if (timer) { clearTimeout(timer); timer = undefined }
})

function onSel(rows: MakeupCandidate[]) {
  selected.value = rows
}

async function submit() {
  submitting.value = true
  try {
    const ids = selected.value.map((r) => r.session_id)
    const res = await markMakeup(props.sessionId, props.studentId, ids)
    ElMessage.success(`已关联 ${res.created.length} 节，跳过 ${res.skipped.length} 节`)
    emit('done')
    emit('update:modelValue', false)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '标记失败')
  } finally {
    submitting.value = false
  }
}

const LABELS: Record<string, string> = { absent: '缺勤', leave: '请假', late: '迟到', early_leave: '早退', pending: '未签到' }
function label(s: string) {
  return LABELS[s] || s
}
function tagType(s: string): 'danger' | 'warning' | 'info' {
  if (s === 'absent') return 'danger'
  if (s === 'pending') return 'info'
  return 'warning'
}
function fmtDate(s: string) {
  return (s || '').replace('T', ' ').slice(0, 16)
}
</script>

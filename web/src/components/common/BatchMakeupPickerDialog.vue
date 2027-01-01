<template>
  <el-dialog
    :model-value="modelValue"
    :title="`为选中的 ${students.length} 名学生标记补课`"
    width="720px"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
    @open="onOpen"
  >
    <div class="hint">共同缺课记录（所有选中学生都缺的同一节课）：</div>
    <el-table ref="tableRef" :data="candidates" height="360" @selection-change="onSel">
      <el-table-column type="selection" width="44" />
      <el-table-column label="日期" width="160">
        <template #default="{ row }">{{ fmtDate(row.started_at || row.created_at) }}</template>
      </el-table-column>
      <el-table-column prop="title" label="课程" min-width="120" show-overflow-tooltip />
      <el-table-column prop="class_name" label="班级" width="120" show-overflow-tooltip />
      <el-table-column prop="created_by" label="创建老师" width="110" show-overflow-tooltip />
      <el-table-column label="缺课人数" width="90">
        <template #default="{ row }">{{ row.miss_count }}</template>
      </el-table-column>
      <template #empty><span>没有所有选中学生都缺的同一节课</span></template>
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
import { ref, nextTick } from 'vue'
import { ElMessage } from 'element-plus'
import { batchMarkMakeup, type CommonMakeupCandidate } from '@/api/classSession'

const props = defineProps<{
  modelValue: boolean
  sessionId: number
  students: { id: string; name: string }[]
  candidates: CommonMakeupCandidate[]
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'done'): void
}>()

const tableRef = ref()
const selected = ref<CommonMakeupCandidate[]>([])
const submitting = ref(false)

function onOpen() {
  selected.value = []
  nextTick(() => tableRef.value?.clearSelection?.())
}
function onSel(rows: CommonMakeupCandidate[]) {
  selected.value = rows
}
async function submit() {
  submitting.value = true
  try {
    const origIds = selected.value.map(r => r.session_id)
    const res = await batchMarkMakeup(props.sessionId, props.students.map(s => s.id), origIds)
    const okCount = res.results.filter(r => !r.error).length
    ElMessage.success(`已为 ${okCount} 名学生关联 ${origIds.length} 节补课`)
    emit('done')
    emit('update:modelValue', false)
  } catch (e: any) {
    ElMessage.error(e?.message || e?.response?.data?.detail || '标记失败')
  } finally {
    submitting.value = false
  }
}
function fmtDate(s: string) {
  return (s || '').replace('T', ' ').slice(0, 16)
}
</script>

<style scoped>
.hint { margin-bottom: 8px; color: var(--text-muted, #909399); font-size: 13px; }
</style>

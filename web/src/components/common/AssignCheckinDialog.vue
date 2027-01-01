<template>
  <el-dialog
    :model-value="modelValue"
    title="指定签到"
    width="440px"
    append-to-body
    :close-on-click-modal="false"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
    @open="onOpen"
  >
    <div style="margin-bottom: 12px; color: var(--el-text-color-secondary); font-size: 13px">
      将学生绑定到设备 <strong>{{ deviceName || deviceId }}</strong> 进行签到（无需学生输入密码）
    </div>
    <el-form label-width="60px" @submit.prevent>
      <el-form-item label="班级">
        <el-select v-model="filterClass" placeholder="全部班级" clearable style="width: 100%" @change="loadStudents">
          <el-option v-for="c in classes" :key="c" :label="c" :value="c" />
        </el-select>
      </el-form-item>
      <el-form-item label="学生">
        <el-select
          v-model="studentId"
          placeholder="搜索并选择学生"
          filterable
          style="width: 100%"
        >
          <el-option
            v-for="s in students"
            :key="s.student_id"
            :label="`${s.name} (${s.student_id})`"
            :value="s.student_id"
          />
        </el-select>
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="loading" :disabled="!studentId" @click="submit">确认签到</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { listStudents, listStudentClasses, type Student } from '@/api/students'
import { getActiveSession, assignCheckin } from '@/api/classSession'
import { createLatestRequest } from '@/utils/latestRequest'

const props = defineProps<{
  modelValue: boolean
  /** 要绑定的设备 ID（由右键的设备/座位决定）。 */
  deviceId: string
  /** 展示用设备名，缺省回退显示 deviceId。 */
  deviceName?: string
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'done'): void
}>()

const loading = ref(false)
const studentId = ref('')
const filterClass = ref('')
const classes = ref<string[]>([])
const students = ref<Student[]>([])

const openGuard = createLatestRequest()
const studentsGuard = createLatestRequest()

watch(() => props.modelValue, (v) => {
  if (!v) {
    openGuard.invalidate()
    studentsGuard.invalidate()
  }
})

async function onOpen() {
  const token = openGuard.next()
  studentsGuard.invalidate()
  studentId.value = ''
  filterClass.value = ''
  loading.value = false
  try {
    const res = await listStudentClasses()
    if (!openGuard.isCurrent(token)) return
    if (res.ok) classes.value = res.classes
  } catch { /* ignore */ }
  if (!openGuard.isCurrent(token)) return
  loadStudents()
}

async function loadStudents() {
  const token = studentsGuard.next()
  try {
    const res = await listStudents({
      class_name: filterClass.value || undefined,
      status: 'active',
      limit: 5000,
    })
    if (!studentsGuard.isCurrent(token)) return
    if (res.ok) students.value = res.students
  } catch { /* ignore */ }
}

async function submit() {
  if (!studentId.value) return
  loading.value = true
  try {
    const session = await getActiveSession()
    if (!session.active || !session.session) {
      ElMessage.warning('当前没有进行中的课堂，请先在「课堂考勤」页面开始上课')
      return
    }
    const res = await assignCheckin(session.session.id, props.deviceId, studentId.value)
    if (res.ok) {
      ElMessage.success(res.message || '指定签到成功')
      emit('done')
      emit('update:modelValue', false)
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '签到失败')
  } finally {
    loading.value = false
  }
}
</script>

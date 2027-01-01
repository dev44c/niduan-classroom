<template>
  <el-dialog
    :model-value="modelValue"
    title="添加学员"
    width="720px"
    append-to-body
    :close-on-click-modal="false"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
    @open="onOpen"
  >
    <!-- 添加方式 -->
    <el-radio-group v-model="mode" style="margin-bottom: 12px">
      <el-radio-button value="library">从学生库添加</el-radio-button>
      <el-radio-button value="temp">临时学员（不在学生库）</el-radio-button>
    </el-radio-group>

    <!-- 模式一：从学生库选人（跨班级；忘签到 / 在隔壁班上课等补录场景） -->
    <template v-if="mode === 'library'">
      <div class="filters">
        <el-select
          v-model="classFilter"
          clearable
          filterable
          placeholder="全部班级"
          style="width: 180px"
        >
          <el-option v-for="c in classes" :key="c" :label="c" :value="c" />
        </el-select>
        <el-input
          v-model="keyword"
          placeholder="搜索学号 / 姓名"
          clearable
          style="width: 220px"
        />
        <span class="muted picked-count">已选 {{ selected.length }} 人</span>
      </div>
      <el-table
        ref="tableRef"
        :data="displayedStudents"
        v-loading="loading"
        height="320"
        size="small"
        stripe
        @selection-change="onSel"
      >
        <el-table-column type="selection" width="44" :selectable="selectable" />
        <el-table-column prop="student_id" label="学号" width="130" />
        <el-table-column prop="name" label="姓名" width="110" show-overflow-tooltip />
        <el-table-column prop="class_name" label="班级" min-width="120" show-overflow-tooltip />
        <el-table-column label="" width="110">
          <template #default="{ row }: { row: Student }">
            <el-tag v-if="existingIdSet.has(row.student_id)" size="small" type="info">已在名册</el-tag>
          </template>
        </el-table-column>
        <template #empty>
          <span>{{ loading ? '' : '没有匹配的学生' }}</span>
        </template>
      </el-table>
    </template>

    <!-- 模式二：临时占位学员（只进本课名册留记录，不写学生库、不污染班级名单） -->
    <template v-else>
      <el-alert
        type="info"
        :closable="false"
        show-icon
        style="margin-bottom: 12px"
      >
        <template #title>
          临时学员只记入本课堂的出勤名册（学号由系统生成），不会加入学生管理名单，也不会出现在任何班级里。
        </template>
      </el-alert>
      <el-form label-width="80px" @submit.prevent>
        <el-form-item label="姓名" required>
          <el-input
            v-model="tempName"
            placeholder="临时学员姓名（必填）"
            maxlength="50"
            clearable
            style="width: 300px"
          />
        </el-form-item>
      </el-form>
    </template>

    <!-- 共用：初始考勤状态 + 备注 -->
    <div class="mark-row">
      <span class="mark-row__label">考勤状态：</span>
      <el-select v-model="status" style="width: 160px">
        <el-option label="补签（计出勤）" value="present" />
        <el-option label="仅加入名册" value="" />
        <el-option label="请假" value="leave" />
        <el-option label="迟到" value="late" />
        <el-option label="早退" value="early_leave" />
        <el-option label="缺勤" value="absent" />
      </el-select>
      <el-input
        v-model="note"
        placeholder="备注（可选，如：忘签到补签 / 在隔壁班上课）"
        maxlength="200"
        clearable
        style="flex: 1"
      />
    </div>

    <!-- 可选：绑定座位（写签到记录，仅单人可用） -->
    <div v-if="(deviceOptions?.length ?? 0) > 0" class="mark-row">
      <span class="mark-row__label">绑定座位：</span>
      <el-select
        v-model="seatDeviceId"
        clearable
        filterable
        :disabled="!seatSelectable"
        :placeholder="seatSelectable ? '（可选）选择空闲设备写入签到记录' : '仅选择 1 人时可绑定座位'"
        style="flex: 1"
      >
        <el-option v-for="d in deviceOptions" :key="d.id" :label="d.name" :value="d.id" />
      </el-select>
    </div>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button
        type="primary"
        :loading="submitting"
        :disabled="mode === 'library' ? !selected.length : !tempName.trim()"
        @click="submit"
      >
        {{ mode === 'library' ? `添加 ${selected.length} 人` : '添加临时学员' }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { listStudents, listStudentClasses, type Student } from '@/api/students'
import { batchMarkAttendance, addTempToRoster, assignSeat } from '@/api/classSession'
import { createLatestRequest } from '@/utils/latestRequest'

type InitStatus = '' | 'present' | 'absent' | 'leave' | 'late' | 'early_leave'

const props = defineProps<{
  modelValue: boolean
  sessionId: number
  /** 已在名册中的学号（表格里置灰不可再选）。 */
  existingIds: string[]
  /** 可选座位（本课目标设备中未被有效签到占用的），传空则不显示座位选择。 */
  deviceOptions?: { id: string; name: string }[]
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'done'): void
}>()

const mode = ref<'library' | 'temp'>('library')
const status = ref<InitStatus>('present')
const note = ref('')

// ── 学生库模式 ──
const students = ref<Student[]>([])
const classes = ref<string[]>([])
const classFilter = ref('')
const keyword = ref('')
const selected = ref<Student[]>([])
const loading = ref(false)

// ── 临时学员模式 ──
const tempName = ref('')

// ── 可选座位绑定（仅单人时可用：一台设备只能绑一名学生） ──
const seatDeviceId = ref('')
const seatSelectable = computed(() => mode.value === 'temp' || selected.value.length === 1)

const submitting = ref(false)

const existingIdSet = computed(() => new Set(props.existingIds))

const displayedStudents = computed<Student[]>(() => {
  const kw = keyword.value.trim().toLowerCase()
  return students.value.filter((s) => {
    if (classFilter.value && s.class_name !== classFilter.value) return false
    if (kw && !s.student_id.toLowerCase().includes(kw) && !s.name.toLowerCase().includes(kw)) return false
    return true
  })
})

function selectable(row: Student): boolean {
  return !existingIdSet.value.has(row.student_id)
}

function onSel(rows: Student[]) {
  selected.value = rows
}

const openGuard = createLatestRequest()

watch(() => props.modelValue, (v) => {
  if (!v) {
    openGuard.invalidate()
    loading.value = false
  }
})

async function onOpen() {
  const token = openGuard.next()
  mode.value = 'library'
  status.value = 'present'
  note.value = ''
  tempName.value = ''
  keyword.value = ''
  classFilter.value = ''
  selected.value = []
  seatDeviceId.value = ''
  loading.value = true
  try {
    const [stuRes, clsRes] = await Promise.all([
      listStudents({ status: 'active', limit: 2000 }),
      listStudentClasses().catch(() => ({ ok: false, classes: [] as string[] })),
    ])
    if (!openGuard.isCurrent(token)) return
    students.value = stuRes.students || []
    classes.value = clsRes.classes || []
  } catch (e: any) {
    if (!openGuard.isCurrent(token)) return
    ElMessage.error(e?.response?.data?.detail || '加载学生列表失败')
  } finally {
    if (openGuard.isCurrent(token)) loading.value = false
  }
}

async function submit() {
  submitting.value = true
  try {
    // 座位绑定的目标学生：入册成功后再绑（服务端要求学生已在名册）
    let seatStudentId = ''
    if (mode.value === 'library') {
      const ids = selected.value.map((s) => s.student_id)
      // batch-mark 端点会先把不在名册的学生入册再标记；status '' = 仅入册不标记
      const res = await batchMarkAttendance(
        props.sessionId,
        ids,
        status.value,
        note.value.trim() || undefined,
      )
      const skipped = res.skipped || []
      if (skipped.length) {
        ElMessage.warning(`已添加 ${res.marked.length} 人，${skipped.length} 人失败：${skipped[0].error}`)
      } else {
        ElMessage.success(status.value === 'present' ? `已为 ${res.marked.length} 人补签` : `已添加 ${res.marked.length} 人`)
      }
      if (ids.length === 1 && res.marked.includes(ids[0])) seatStudentId = ids[0]
    } else {
      const res = await addTempToRoster(props.sessionId, tempName.value.trim(), status.value, note.value.trim())
      ElMessage.success(`已添加临时学员「${res.student_name}」`)
      seatStudentId = res.student_id
    }
    // 可选座位绑定：失败不回滚已完成的入册/标记，仅提示
    if (seatDeviceId.value && seatStudentId) {
      try {
        await assignSeat(props.sessionId, seatStudentId, seatDeviceId.value)
      } catch (e: any) {
        ElMessage.warning(`座位绑定失败：${e?.response?.data?.detail || '未知错误'}`)
      }
    }
    emit('done')
    emit('update:modelValue', false)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '添加失败')
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped>
.filters {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.picked-count {
  margin-left: auto;
  font-size: 12px;
}

.mark-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
}

.mark-row__label {
  font-size: 13px;
  color: var(--el-text-color-secondary);
  flex: none;
}

.muted {
  color: var(--el-text-color-secondary);
}
</style>

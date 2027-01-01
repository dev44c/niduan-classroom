<template>
  <el-dialog
    v-model="visible"
    :title="student ? '编辑学生' : '添加学生'"
    :width="isMobile ? '94%' : '460px'"
    @closed="resetForm"
  >
    <div v-if="student" class="edit-avatar-row">
      <div class="student-avatar student-avatar-lg" :style="avatarStyle(student)">
        <span v-if="!student.equipped_avatar_file_id">{{ avatarInitial(student) }}</span>
      </div>
      <div class="edit-avatar-info">
        <div class="edit-avatar-name">{{ student.name }}</div>
        <span class="muted edit-avatar-hint">
          {{ student.equipped_avatar_file_id ? '已装备头像商品' : '未装备头像 · 显示姓名首字' }}
        </span>
      </div>
    </div>

    <el-form
      :model="form"
      :label-width="isMobile ? 'auto' : '78px'"
      :label-position="isMobile ? 'top' : 'right'"
    >
      <el-form-item label="学号" required>
        <el-input v-model="form.student_id" placeholder="输入学号" maxlength="64" />
        <div v-if="student && form.student_id.trim() !== student.student_id" class="rename-warn">
          学号将由 <b>{{ student.student_id }}</b> 改为 <b>{{ form.student_id.trim() || '—' }}</b>；
          所有积分、宠物、作业与商城记录会一并迁移。
        </div>
      </el-form-item>

      <el-form-item label="姓名" required>
        <el-input v-model="form.name" placeholder="输入姓名" maxlength="100" />
      </el-form-item>

      <el-form-item label="主班">
        <el-autocomplete
          v-model="form.class_name"
          :fetch-suggestions="classAutoComplete"
          placeholder="主班（签到 / 积分聚合归属）"
          clearable
          style="width: 100%"
        />
      </el-form-item>

      <el-form-item v-if="student" label="附加班">
        <el-select
          v-model="form.extra_classes"
          multiple
          filterable
          allow-create
          default-first-option
          placeholder="比赛班 / 兴趣小组等，输入新班名回车添加"
          style="width: 100%"
        >
          <el-option v-for="c in extraClassOptions" :key="c" :label="c" :value="c" />
        </el-select>
        <div class="muted hint-line">作业门户里学生可见的作业 = 主班 ∪ 附加班的所有发布作业。</div>
      </el-form-item>

      <el-form-item label="年级">
        <el-select v-model="form.grade" placeholder="未设置" style="width: 100%">
          <el-option :value="0" label="未设置" />
          <el-option v-for="g in GRADE_OPTIONS" :key="g.value" :value="g.value" :label="g.label" />
        </el-select>
        <div class="muted hint-line">用于 AI 陪伴对话的语气与内容适配；学生在对话中说的年级也会回填到这里。</div>
      </el-form-item>
    </el-form>

    <div class="password-hint">
      <el-icon><InfoFilled /></el-icon>
      <span>初始密码与学号相同，学生可在签到与作业门户中使用「学号 + 密码」登录。</span>
    </div>

    <template #footer>
      <UiButton @click="visible = false">取消</UiButton>
      <UiButton variant="primary" :loading="saving" @click="handleSave">保存</UiButton>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { InfoFilled } from '@element-plus/icons-vue'
import { UiButton } from '@/components/ui'
import {
  upsertStudent,
  renameStudentId,
  setStudentMemberships,
  type Student,
} from '@/api/students'
import { avatarInitial, avatarStyle } from './studentHelpers'

const props = defineProps<{
  modelValue: boolean
  student: Student | null
  classList: string[]
  isMobile: boolean
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'saved'): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})

const saving = ref(false)
const GRADE_OPTIONS: Array<{ value: number; label: string }> = (() => {
  const list: Array<{ value: number; label: string }> = []
  const cn = ['一', '二', '三', '四', '五', '六']
  for (let i = 1; i <= 6; i++) list.push({ value: i, label: `小学${cn[i - 1]}年级` })
  for (let i = 1; i <= 3; i++) list.push({ value: 6 + i, label: `初中${cn[i - 1]}年级` })
  for (let i = 1; i <= 3; i++) list.push({ value: 9 + i, label: `高中${cn[i - 1]}年级` })
  for (let i = 1; i <= 4; i++) list.push({ value: 12 + i, label: `大学${['一', '二', '三', '四'][i - 1]}年级` })
  return list
})()
const form = ref<{ student_id: string; name: string; class_name: string; extra_classes: string[]; grade: number }>({
  student_id: '',
  name: '',
  class_name: '',
  extra_classes: [],
  grade: 0,
})

const extraClassOptions = computed<string[]>(() => {
  const cur = form.value.class_name.trim()
  return props.classList.filter((c) => c && c !== cur)
})

function syncFromProps() {
  const s = props.student as any
  if (s) {
    form.value = {
      student_id: s.student_id,
      name: s.name,
      class_name: s.class_name,
      extra_classes: Array.isArray(s.extra_classes) ? [...s.extra_classes] : [],
      grade: Number(s.grade || 0),
    }
  } else {
    form.value = { student_id: '', name: '', class_name: '', extra_classes: [], grade: 0 }
  }
}

watch(() => [props.modelValue, props.student] as const, ([open]) => {
  if (open) syncFromProps()
}, { immediate: true })

function resetForm() {
  form.value = { student_id: '', name: '', class_name: '', extra_classes: [], grade: 0 }
}

function classAutoComplete(queryString: string, cb: (results: { value: string }[]) => void) {
  const results = props.classList
    .filter((c) => !queryString || c.toLowerCase().includes(queryString.toLowerCase()))
    .map((c) => ({ value: c }))
  cb(results)
}

async function handleSave() {
  if (!form.value.student_id.trim()) {
    ElMessage.warning('请输入学号')
    return
  }
  if (!form.value.name.trim()) {
    ElMessage.warning('请输入姓名')
    return
  }
  saving.value = true
  try {
    const sid = form.value.student_id.trim()
    const editing = props.student
    if (editing && sid !== editing.student_id) {
      try {
        await ElMessageBox.confirm(
          `把学号 ${editing.student_id} 改为 ${sid} 吗？\n所有积分、宠物、作业与商城记录会一起迁移。`,
          '修改学号确认',
          { type: 'warning' },
        )
      } catch {
        return
      }
      try {
        await renameStudentId(editing.student_id, sid)
      } catch (e: any) {
        ElMessage.error(`改学号失败：${e?.response?.data?.detail || ''}`)
        return
      }
    }

    const payload = {
      student_id: sid,
      name: form.value.name.trim(),
      class_name: form.value.class_name.trim(),
      status: editing?.status || 'active',
      grade: form.value.grade,
    }
    let res = await upsertStudent({ ...payload, on_conflict: editing ? 'overwrite' : 'skip' })
    if (res.created === false) {
      const cur = res.student
      try {
        await ElMessageBox.confirm(
          `学号 ${sid} 已存在：${cur.name}${cur.class_name ? `（${cur.class_name}）` : ''}。\n要用表单内容覆盖该学生吗？`,
          '学号已存在',
          { type: 'warning', confirmButtonText: '覆盖', cancelButtonText: '取消' },
        )
      } catch {
        return
      }
      res = await upsertStudent({ ...payload, on_conflict: 'overwrite' })
    }
    if (editing) {
      try {
        await setStudentMemberships(sid, form.value.extra_classes || [])
      } catch (e: any) {
        ElMessage.warning(`附加班保存失败：${e?.response?.data?.detail || ''}`)
      }
    }
    ElMessage.success(editing ? '已更新学生信息' : '已添加学生')
    visible.value = false
    emit('saved')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '保存失败')
  } finally {
    saving.value = false
  }
}
</script>

<style scoped lang="scss">
.edit-avatar-row {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 12px 14px;
  margin-bottom: 16px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
}

.student-avatar {
  width: 52px;
  height: 52px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  font-weight: 700;
  font-size: 22px;
  background-size: cover;
  background-position: center;
  background-repeat: no-repeat;
  flex-shrink: 0;
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.35);
  user-select: none;
}

.edit-avatar-info {
  min-width: 0;
}

.edit-avatar-name {
  font-size: 15px;
  font-weight: 600;
  color: var(--ink-900);
}

.edit-avatar-hint {
  font-size: 12px;
}

.muted {
  color: var(--ink-400);
}

.hint-line {
  margin-top: 4px;
  font-size: 12px;
  line-height: 1.45;
}

.rename-warn {
  margin-top: 6px;
  padding: 6px 10px;
  border-radius: 6px;
  background: var(--warn-soft);
  color: var(--warn);
  font-size: 12px;
  line-height: 1.45;
}

.password-hint {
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
</style>

<template>
  <el-dialog
    :model-value="modelValue"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
    title="以设备查找签到学生"
    width="900px"
    :close-on-click-modal="false"
    append-to-body
    destroy-on-close
  >
    <el-form :model="form" label-width="80px" inline>
      <el-form-item label="设备" required>
        <el-select
          v-model="form.device_id"
          placeholder="选择设备"
          filterable
          clearable
          style="width: 260px"
        >
          <DeviceOptions :devices="devicesStore.devices">
            <template #default="{ device }">
              <el-option :key="device.id" :label="deviceDisplayName(device)" :value="device.id">
                <span style="float: left">{{ deviceDisplayName(device) }}</span>
                <span style="float: right; font-size: 12px; color: var(--el-text-color-secondary)">
                  {{ device.online ? '在线' : '离线' }}
                </span>
              </el-option>
            </template>
          </DeviceOptions>
        </el-select>
      </el-form-item>
      <el-form-item label="班级">
        <el-autocomplete
          v-model="form.class_name"
          :fetch-suggestions="classAutoComplete"
          placeholder="按学生签到时班级过滤"
          clearable
          style="width: 200px"
        />
      </el-form-item>
      <el-form-item label="时间范围">
        <el-date-picker
          v-model="form.time_range"
          type="datetimerange"
          value-format="YYYY-MM-DD HH:mm:ss"
          range-separator="至"
          start-placeholder="起始时间"
          end-placeholder="截止时间"
          style="width: 360px"
        />
      </el-form-item>
      <el-form-item>
        <el-button type="primary" @click="search" :loading="loading">查询</el-button>
        <el-button @click="reset">重置</el-button>
      </el-form-item>
    </el-form>

    <div style="margin-bottom: 8px; color: var(--el-text-color-secondary); font-size: 12px">
      <span v-if="searched">共 {{ total }} 条签到记录</span>
      <span v-else>选择设备并点击「查询」</span>
    </div>

    <el-table
      :data="items"
      stripe
      size="small"
      empty-text="无签到记录"
      max-height="480"
      v-loading="loading"
    >
      <el-table-column label="课堂" min-width="160">
        <template #default="{ row }">
          <div>{{ row.session_title || '(无标题)' }}</div>
          <div class="muted" style="font-size: 12px">
            <span v-if="row.session_class_name">{{ row.session_class_name }}</span>
            <span style="margin-left: 8px">#{{ row.session_id }}</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="student_name" label="姓名" min-width="100" />
      <el-table-column prop="student_id" label="学号" min-width="120" />
      <el-table-column prop="student_class" label="班级" min-width="100">
        <template #default="{ row }">
          <span>{{ row.student_class || '-' }}</span>
        </template>
      </el-table-column>
      <el-table-column prop="bound_at" label="签到时间" min-width="160" />
      <el-table-column label="解绑" min-width="160">
        <template #default="{ row }">
          <span v-if="row.unbound_at">
            {{ row.unbound_at }}
            <span class="muted" style="font-size: 12px">
              ({{ row.unbound_by || '?' }}{{ row.unbound_reason ? ': ' + row.unbound_reason : '' }})
            </span>
          </span>
          <span v-else class="muted">—</span>
        </template>
      </el-table-column>
    </el-table>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">关闭</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'
import { listBindingsByDevice, type BindingByDevice } from '@/api/classSession'
import { listStudentClasses } from '@/api/students'
import { createLatestRequest } from '@/utils/latestRequest'
import DeviceOptions from '@/components/common/DeviceOptions.vue'

const props = defineProps<{
  modelValue: boolean
  /** 打开对话框时预选的设备 ID,会自动触发一次查询 */
  deviceId?: string
}>()
const emit = defineEmits<{
  'update:modelValue': [val: boolean]
}>()

const devicesStore = useDevicesStore()

const loading = ref(false)
const searched = ref(false)
const items = ref<BindingByDevice[]>([])
const total = ref(0)
const form = ref<{
  device_id: string
  class_name: string
  time_range: [string, string] | null
}>({
  device_id: '',
  class_name: '',
  time_range: null,
})

const classList = ref<string[]>([])
let classesLoaded = false

async function ensureClasses() {
  if (classesLoaded) return
  classesLoaded = true
  try {
    const res = await listStudentClasses()
    if (res.ok) classList.value = res.classes
  } catch {
    classesLoaded = false
  }
}

function classAutoComplete(q: string, cb: (results: { value: string }[]) => void) {
  const k = (q || '').toLowerCase()
  cb(classList.value.filter(c => !k || c.toLowerCase().includes(k)).map(c => ({ value: c })))
}

const searchGuard = createLatestRequest()

function reset() {
  searchGuard.invalidate()
  loading.value = false
  form.value = { device_id: '', class_name: '', time_range: null }
  items.value = []
  total.value = 0
  searched.value = false
}

async function search() {
  const did = (form.value.device_id || '').trim()
  if (!did) {
    ElMessage.warning('请选择设备')
    return
  }
  const token = searchGuard.next()
  loading.value = true
  try {
    const [start, end] = form.value.time_range || ['', '']
    const res = await listBindingsByDevice({
      device_id: did,
      start_time: start || undefined,
      end_time: end || undefined,
      class_name: form.value.class_name || undefined,
      limit: 500,
    })
    if (!searchGuard.isCurrent(token)) return
    items.value = res.items || []
    total.value = res.total || 0
    searched.value = true
  } catch (e: any) {
    if (!searchGuard.isCurrent(token)) return
    ElMessage.error(e?.response?.data?.detail || '查询失败')
    items.value = []
    total.value = 0
    searched.value = true
  } finally {
    if (searchGuard.isCurrent(token)) loading.value = false
  }
}

// 打开对话框时:加载班级补全数据;若传入了 deviceId 则预选并自动查询
watch(
  () => props.modelValue,
  async (visible) => {
    if (!visible) {
      searchGuard.invalidate()
      loading.value = false
      return
    }
    // 设备列表可能尚未加载 (Dashboard 已加载,其他入口可能没有)
    if (devicesStore.devices.length === 0) {
      devicesStore.fetchDevices()
    }
    ensureClasses()
    const preset = (props.deviceId || '').trim()
    if (preset) {
      form.value.device_id = preset
      search()
    }
  },
  { immediate: true },
)

// 已打开状态下 deviceId 变化也响应 (例如连续在不同设备右键)
watch(
  () => props.deviceId,
  (newId) => {
    if (!props.modelValue) return
    const v = (newId || '').trim()
    if (!v || v === form.value.device_id) return
    form.value.device_id = v
    search()
  },
)
</script>

<style scoped>
.muted {
  color: var(--el-text-color-secondary);
}
</style>

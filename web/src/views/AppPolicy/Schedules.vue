<template>
  <div class="schedules-page">
    <div class="flat-note">
      定时计划在生效时段内自动推送选定策略模板；<strong>计划到期或结束后，目标设备将自动恢复为「管控规则」中的正常三层规则</strong>。
    </div>

    <UiCard>
      <template #header>
        <div class="card-hd">
          <div class="card-hd-title">
            <h2>定时计划</h2>
            <span class="sub">按单次时段或每周周期自动切换课堂应用管控模板</span>
          </div>
          <UiButton variant="primary" size="sm" @click="showCreate">
            <template #icon><el-icon><Plus /></el-icon></template>
            <span v-if="!isMobile">新建计划</span>
          </UiButton>
        </div>
      </template>

      <UiToolbar>
        <template #filters>
          <el-input
            v-model="searchText"
            placeholder="搜索计划名称或模板名称"
            clearable
            size="small"
            style="width: 240px"
          />
        </template>
        <template #right>
          <span class="total-hint">共 {{ filteredSchedules.length }} 个计划</span>
        </template>
      </UiToolbar>

      <div v-if="isMobile" v-loading="loading" class="schedule-card-list">
        <MobileListCard v-for="row in filteredSchedules" :key="row.id">
          <template #title>{{ row.name || '(未命名计划)' }}</template>
          <template #status>
            <el-switch
              :model-value="row.enabled"
              size="small"
              :loading="rowBusy.isBusy(row.id)"
              @change="handleToggle(row.id)"
            />
          </template>
          <template #meta>
            <UiBadge :tone="row.schedule_type === 'once' ? 'brand' : 'ok'">
              {{ row.schedule_type === 'once' ? '单次' : '周期' }}
            </UiBadge>
            <span>模板：{{ row.template_name || '—' }}</span>
            <span>范围：{{ formatTargets(row) }}</span>
            <span v-if="row.schedule_type === 'once'">{{ row.activate_at }} ~ {{ row.deactivate_at || '不自动停止' }}</span>
            <span v-else>周{{ formatDays(row.days) }} {{ row.start_time }} - {{ row.end_time }}</span>
            <span v-if="row.last_activated_at">上次激活：{{ row.last_activated_at }}</span>
          </template>
          <template #actions>
            <UiButton variant="text" size="sm" @click="showEdit(row)">编辑</UiButton>
            <el-popconfirm
              title="确认删除该定时计划吗？"
              confirm-button-text="删除"
              cancel-button-text="取消"
              @confirm="handleDelete(row.id)"
            >
              <template #reference>
                <UiButton variant="text" size="sm" class="danger-text-btn" :loading="rowBusy.isBusy(row.id)">
                  删除
                </UiButton>
              </template>
            </el-popconfirm>
          </template>
        </MobileListCard>
        <UiEmpty v-if="!filteredSchedules.length && !loading" description="暂无定时计划" />
      </div>

      <el-table v-else :data="filteredSchedules" stripe v-loading="loading">
        <el-table-column prop="name" label="计划名称" min-width="130" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="sched-name">{{ row.name || '(未命名计划)' }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="template_name" label="策略模板" min-width="130" show-overflow-tooltip />
        <el-table-column prop="schedule_type" label="类型" width="84">
          <template #default="{ row }">
            <UiBadge :tone="row.schedule_type === 'once' ? 'brand' : 'ok'">
              {{ row.schedule_type === 'once' ? '单次' : '周期' }}
            </UiBadge>
          </template>
        </el-table-column>
        <el-table-column label="目标范围" min-width="170" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="target-summary">{{ formatTargets(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="执行时间" min-width="200">
          <template #default="{ row }">
            <template v-if="row.schedule_type === 'once'">
              {{ row.activate_at }} ~ {{ row.deactivate_at || '不自动停止' }}
            </template>
            <template v-else>
              周{{ formatDays(row.days) }} {{ row.start_time }} - {{ row.end_time }}
            </template>
          </template>
        </el-table-column>
        <el-table-column label="启用" width="80" align="center">
          <template #default="{ row }">
            <el-switch
              :model-value="row.enabled"
              size="small"
              :loading="rowBusy.isBusy(row.id)"
              @change="handleToggle(row.id)"
            />
          </template>
        </el-table-column>
        <el-table-column prop="last_activated_at" label="上次激活" width="168">
          <template #default="{ row }">
            <span v-if="row.last_activated_at">{{ row.last_activated_at }}</span>
            <span v-else class="muted-cell">—</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="128" align="right">
          <template #default="{ row }">
            <UiButton variant="text" size="sm" @click="showEdit(row)">编辑</UiButton>
            <el-popconfirm
              title="确认删除该定时计划吗？"
              confirm-button-text="删除"
              cancel-button-text="取消"
              @confirm="handleDelete(row.id)"
            >
              <template #reference>
                <UiButton variant="text" size="sm" class="danger-text-btn" :loading="rowBusy.isBusy(row.id)">
                  删除
                </UiButton>
              </template>
            </el-popconfirm>
          </template>
        </el-table-column>
        <template #empty>
          <UiEmpty description="暂无定时计划" />
        </template>
      </el-table>
    </UiCard>

    <!-- 新建 / 编辑计划弹窗 -->
    <el-dialog
      v-model="dialogVisible"
      :title="editingId ? '编辑定时计划' : '新建定时计划'"
      :width="isMobile ? '94%' : '580px'"
      destroy-on-close
    >
      <div class="dialog-hint">
        计划开始时自动应用所选策略模板；计划结束时，目标设备会自动恢复为「管控规则」中的正常三层规则。
      </div>

      <el-form :model="form" label-width="92px">
        <el-form-item label="计划名称">
          <el-input v-model="form.name" maxlength="60" placeholder="可选，如：高一信息课考试管控" />
        </el-form-item>
        <el-form-item label="策略模板">
          <el-select
            v-model="form.template_id"
            placeholder="请选择策略模板"
            style="width: 100%"
            @visible-change="(v: boolean) => v && refreshTemplates()"
          >
            <el-option v-for="t in templates" :key="t.id" :label="t.name" :value="t.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="计划类型">
          <el-radio-group v-model="form.schedule_type">
            <el-radio-button value="once">单次执行</el-radio-button>
            <el-radio-button value="recurring">每周周期</el-radio-button>
          </el-radio-group>
        </el-form-item>

        <template v-if="form.schedule_type === 'once'">
          <el-form-item label="激活时间">
            <el-date-picker
              v-model="form.activate_at"
              type="datetime"
              value-format="YYYY-MM-DDTHH:mm:ss"
              placeholder="选择开始时间"
              style="width: 100%"
            />
          </el-form-item>
          <el-form-item label="结束时间">
            <el-date-picker
              v-model="form.deactivate_at"
              type="datetime"
              value-format="YYYY-MM-DDTHH:mm:ss"
              placeholder="可选；到达后自动恢复正常三层规则"
              style="width: 100%"
            />
          </el-form-item>
        </template>

        <template v-else>
          <el-form-item label="重复星期">
            <el-checkbox-group v-model="selectedDays">
              <el-checkbox v-for="d in dayOptions" :key="d.value" :value="d.value">周{{ d.label }}</el-checkbox>
            </el-checkbox-group>
          </el-form-item>
          <el-form-item label="开始时间">
            <el-time-picker
              v-model="form.start_time"
              format="HH:mm"
              value-format="HH:mm"
              placeholder="选择开始时间"
              style="width: 100%"
            />
          </el-form-item>
          <el-form-item label="结束时间">
            <el-time-picker
              v-model="form.end_time"
              format="HH:mm"
              value-format="HH:mm"
              placeholder="选择结束时间（到达后自动恢复三层规则）"
              style="width: 100%"
            />
          </el-form-item>
        </template>

        <el-form-item label="目标分组">
          <el-select
            v-model="form.group_ids"
            multiple
            filterable
            clearable
            placeholder="选择目标分组（可多选，与下方设备可同时选择）"
            style="width: 100%"
          >
            <el-option
              v-for="g in groups"
              :key="g.id"
              :label="`${g.name} (${g.device_count} 台)`"
              :value="g.id"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="目标设备">
          <div class="device-pick-row">
            <DeviceSelector />
            <span class="field-hint">可与目标分组组合使用，至少选择一个分组或设备</span>
          </div>
        </el-form-item>
      </el-form>

      <template #footer>
        <UiButton @click="dialogVisible = false">取消</UiButton>
        <UiButton variant="primary" :loading="submitting" @click="handleSave">
          {{ editingId ? '保存修改' : '创建计划' }}
        </UiButton>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onActivated } from 'vue'
import { ElMessage } from 'element-plus'
import { Plus } from '@element-plus/icons-vue'
import { useIsMobile } from '@/utils/responsive'
import { createOnDemandRefresh } from '@/utils/onDemandRefresh'
import { createLatestRequest } from '@/utils/latestRequest'
import { useBusyIds } from '@/composables/useBusyIds'
import MobileListCard from '@/components/common/MobileListCard.vue'
import DeviceSelector from '@/components/common/DeviceSelector.vue'
import { UiBadge, UiButton, UiCard, UiEmpty, UiToolbar } from '@/components/ui'
import {
  listAppPolicySchedules,
  createAppPolicySchedule,
  updateAppPolicySchedule,
  deleteAppPolicySchedule,
  toggleAppPolicySchedule,
  listAppPolicyTemplates,
  type AppPolicySchedule,
  type AppPolicyTemplate,
} from '@/api/classroom'
import { getGroups, type GroupItem } from '@/api/groups'
import { useDevicesStore } from '@/stores/devices'

const devicesStore = useDevicesStore()
const isMobile = useIsMobile(900)

const loading = ref(false)
const schedules = ref<AppPolicySchedule[]>([])
const templates = ref<AppPolicyTemplate[]>([])
const groups = ref<GroupItem[]>([])
const searchText = ref('')

const dialogVisible = ref(false)
const editingId = ref(0)
const submitting = ref(false)
const selectedDays = ref<string[]>([])
const rowBusy = useBusyIds()

const dayOptions = [
  { value: '1', label: '一' },
  { value: '2', label: '二' },
  { value: '3', label: '三' },
  { value: '4', label: '四' },
  { value: '5', label: '五' },
  { value: '6', label: '六' },
  { value: '7', label: '日' },
]

const dayMap: Record<string, string> = {
  '1': '一',
  '2': '二',
  '3': '三',
  '4': '四',
  '5': '五',
  '6': '六',
  '7': '日',
}

const form = ref({
  name: '',
  template_id: null as number | null,
  schedule_type: 'once' as 'once' | 'recurring',
  activate_at: '',
  deactivate_at: '',
  start_time: '',
  end_time: '',
  group_ids: [] as number[],
})

const groupNameMap = computed(() => {
  const m = new Map<number, string>()
  for (const g of groups.value) m.set(g.id, g.name)
  return m
})

const filteredSchedules = computed(() => {
  const q = searchText.value.trim().toLowerCase()
  if (!q) return schedules.value
  return schedules.value.filter(
    (s) =>
      (s.name || '').toLowerCase().includes(q) ||
      (s.template_name || '').toLowerCase().includes(q),
  )
})

function formatDays(days: string) {
  return (days || '')
    .split(',')
    .filter(Boolean)
    .map((d) => dayMap[d.trim()] || d)
    .join('、')
}

function formatTargets(row: AppPolicySchedule): string {
  const parts: string[] = []
  const gids = row.group_ids || []
  const dids = row.device_ids || []
  if (gids.length) {
    const names = gids.map((id) => groupNameMap.value.get(id) || `分组#${id}`)
    parts.push(names.length <= 2 ? names.join('、') : `${names.slice(0, 2).join('、')} 等 ${names.length} 个分组`)
  }
  if (dids.length) {
    parts.push(`${dids.length} 台设备`)
  }
  return parts.join(' + ') || '未指定'
}

const dataGuard = createLatestRequest()

async function fetchData() {
  const token = dataGuard.next()
  loading.value = true
  try {
    const [sRes, tRes, gRes] = await Promise.all([
      listAppPolicySchedules(),
      listAppPolicyTemplates(),
      getGroups().catch(() => ({ groups: [] as GroupItem[] })),
    ])
    if (!dataGuard.isCurrent(token)) return
    schedules.value = sRes.schedules || []
    templates.value = tRes.templates || []
    groups.value = gRes.groups || []
  } catch {
    if (!dataGuard.isCurrent(token)) return
    ElMessage.error('加载定时计划失败')
  } finally {
    if (dataGuard.isCurrent(token)) loading.value = false
  }
}

const refreshTemplates = createOnDemandRefresh(() => fetchData())

function showCreate() {
  editingId.value = 0
  form.value = {
    name: '',
    template_id: null,
    schedule_type: 'once',
    activate_at: '',
    deactivate_at: '',
    start_time: '',
    end_time: '',
    group_ids: [],
  }
  selectedDays.value = []
  dialogVisible.value = true
}

function showEdit(row: AppPolicySchedule) {
  editingId.value = row.id
  form.value = {
    name: row.name || '',
    template_id: row.template_id,
    schedule_type: row.schedule_type,
    activate_at: row.activate_at || '',
    deactivate_at: row.deactivate_at || '',
    start_time: row.start_time || '',
    end_time: row.end_time || '',
    group_ids: [...(row.group_ids || [])],
  }
  selectedDays.value = (row.days || '')
    .split(',')
    .map((d) => d.trim())
    .filter(Boolean)
  devicesStore.selectedIds = [...(row.device_ids || [])]
  dialogVisible.value = true
}

async function handleSave() {
  if (!form.value.template_id) {
    ElMessage.warning('请选择策略模板')
    return
  }
  if (form.value.schedule_type === 'once' && !form.value.activate_at) {
    ElMessage.warning('请选择单次计划的激活时间')
    return
  }
  if (form.value.schedule_type === 'recurring') {
    if (!selectedDays.value.length || !form.value.start_time || !form.value.end_time) {
      ElMessage.warning('请完整设置周期计划的星期、开始时间与结束时间')
      return
    }
  }
  const deviceIds = devicesStore.selectedIds
  const groupIds = form.value.group_ids
  if (!deviceIds.length && !groupIds.length) {
    ElMessage.warning('请至少选择一个目标分组或目标设备')
    return
  }

  submitting.value = true
  try {
    const payload = {
      name: form.value.name.trim(),
      template_id: form.value.template_id,
      schedule_type: form.value.schedule_type,
      activate_at: form.value.schedule_type === 'once' ? form.value.activate_at : '',
      deactivate_at: form.value.schedule_type === 'once' ? form.value.deactivate_at : '',
      days: form.value.schedule_type === 'recurring' ? selectedDays.value.join(',') : '',
      start_time: form.value.schedule_type === 'recurring' ? form.value.start_time : '',
      end_time: form.value.schedule_type === 'recurring' ? form.value.end_time : '',
      device_ids: deviceIds,
      group_ids: groupIds,
    }
    if (editingId.value) {
      await updateAppPolicySchedule(editingId.value, payload)
      ElMessage.success('定时计划已更新')
    } else {
      await createAppPolicySchedule(payload)
      ElMessage.success('定时计划已创建')
    }
    dialogVisible.value = false
    fetchData()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || (editingId.value ? '更新失败' : '创建失败'))
  } finally {
    submitting.value = false
  }
}

async function handleToggle(id: number) {
  await rowBusy.run(id, async () => {
    try {
      await toggleAppPolicySchedule(id)
      await fetchData()
    } catch {
      ElMessage.error('切换状态失败')
    }
  })
}

async function handleDelete(id: number) {
  await rowBusy.run(id, async () => {
    try {
      await deleteAppPolicySchedule(id)
      ElMessage.success('定时计划已删除')
      await fetchData()
    } catch {
      ElMessage.error('删除失败')
    }
  })
}

let skipFirstActivate = true

onMounted(() => {
  devicesStore.refreshDevices()
  fetchData()
})

onActivated(() => {
  if (skipFirstActivate) {
    skipFirstActivate = false
    return
  }
  refreshTemplates()
})
</script>

<style scoped lang="scss">
.schedules-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.flat-note {
  padding: 11px 16px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 12px;
  font-size: 13px;
  color: var(--ink-600);
  line-height: 1.5;

  strong {
    color: var(--ink-900);
    font-weight: 600;
  }
}

.card-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
}

.card-hd-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;

  h2 {
    margin: 0;
    font-size: 15px;
    font-weight: 700;
    color: var(--ink-900);
  }

  .sub {
    font-size: 12px;
    color: var(--ink-400);
  }
}

.total-hint {
  font-size: 12px;
  color: var(--ink-400);
}

.sched-name {
  font-weight: 600;
  color: var(--ink-900);
}

.target-summary {
  font-size: 12.5px;
  color: var(--ink-600);
}

.muted-cell {
  color: var(--ink-400);
}

.danger-text-btn {
  color: var(--bad) !important;
}

.dialog-hint {
  margin-bottom: 14px;
  padding: 10px 12px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  font-size: 12.5px;
  color: var(--ink-600);
  line-height: 1.5;
}

.device-pick-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.field-hint {
  font-size: 12px;
  color: var(--ink-400);
}

.schedule-card-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
</style>

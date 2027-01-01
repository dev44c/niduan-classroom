<template>
  <div class="templates-page">
    <UiCard>
      <template #header>
        <div class="card-hd">
          <div class="card-hd-title">
            <h2>策略模板</h2>
            <span class="sub">预置常见课堂场景规则，可快速推送到指定分组或设备，也可供定时计划引用</span>
          </div>
          <UiButton variant="primary" size="sm" @click="showCreate">
            <template #icon><el-icon><Plus /></el-icon></template>
            <span v-if="!isMobile">新建模板</span>
          </UiButton>
        </div>
      </template>

      <UiToolbar>
        <template #filters>
          <el-input
            v-model="searchText"
            placeholder="搜索模板名称或描述"
            clearable
            size="small"
            style="width: 240px"
          />
        </template>
        <template #right>
          <span class="total-hint">共 {{ filteredTemplates.length }} 个模板</span>
        </template>
      </UiToolbar>

      <div v-if="isMobile" v-loading="loading" class="template-card-list">
        <MobileListCard v-for="row in filteredTemplates" :key="row.id">
          <template #title>{{ row.name }}</template>
          <template #status>
            <UiBadge :tone="row.category === 'builtin' ? 'muted' : 'brand'">
              {{ row.category === 'builtin' ? '内置' : '自定义' }}
            </UiBadge>
          </template>
          <template #meta>
            <span>{{ ruleSummary(row) }}</span>
            <UiBadge v-if="row.guardian_enabled" tone="ok">守护 {{ row.guardian_interval_sec }}s</UiBadge>
            <span v-if="row.description">{{ row.description }}</span>
          </template>
          <template #actions>
            <el-dropdown @command="(cmd: string) => handleCardCommand(cmd, row)">
              <el-button text type="primary" size="small"><el-icon><MoreFilled /></el-icon></el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="apply">快速应用</el-dropdown-item>
                  <el-dropdown-item command="edit" :disabled="row.category === 'builtin'">编辑</el-dropdown-item>
                  <el-dropdown-item command="delete" divided :disabled="row.category === 'builtin'">删除</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </template>
        </MobileListCard>
        <UiEmpty v-if="!filteredTemplates.length && !loading" description="暂无策略模板" />
      </div>

      <el-table v-else :data="filteredTemplates" stripe v-loading="loading">
        <el-table-column prop="name" label="模板名称" min-width="150">
          <template #default="{ row }">
            <span class="tpl-name">{{ row.name }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="category" label="来源" width="94">
          <template #default="{ row }">
            <UiBadge :tone="row.category === 'builtin' ? 'muted' : 'brand'">
              {{ row.category === 'builtin' ? '内置' : '自定义' }}
            </UiBadge>
          </template>
        </el-table-column>
        <el-table-column prop="description" label="描述" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.description">{{ row.description }}</span>
            <span v-else class="muted-cell">—</span>
          </template>
        </el-table-column>
        <el-table-column label="包含规则" min-width="150">
          <template #default="{ row }">
            <span class="rule-summary">{{ ruleSummary(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="进程守护" width="110">
          <template #default="{ row }">
            <UiBadge v-if="row.guardian_enabled" tone="ok">{{ row.guardian_interval_sec }}s / 次</UiBadge>
            <span v-else class="muted-cell">未开启</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="210" align="right">
          <template #default="{ row }">
            <UiButton variant="text" size="sm" @click="showApply(row)">快速应用</UiButton>
            <UiButton
              variant="text"
              size="sm"
              :disabled="row.category === 'builtin'"
              @click="showEdit(row)"
            >
              编辑
            </UiButton>
            <el-popconfirm
              title="确认删除该模板吗？"
              confirm-button-text="删除"
              cancel-button-text="取消"
              :disabled="row.category === 'builtin'"
              @confirm="handleDelete(row.id)"
            >
              <template #reference>
                <UiButton
                  variant="text"
                  size="sm"
                  class="danger-text-btn"
                  :disabled="row.category === 'builtin'"
                  :loading="rowBusy.isBusy(row.id)"
                >
                  删除
                </UiButton>
              </template>
            </el-popconfirm>
          </template>
        </el-table-column>
        <template #empty>
          <UiEmpty description="暂无策略模板" />
        </template>
      </el-table>
    </UiCard>

    <!-- 新建 / 编辑模板弹窗 -->
    <el-dialog
      v-model="dialogVisible"
      :title="editing ? '编辑策略模板' : '新建策略模板'"
      :width="isMobile ? '94%' : '640px'"
      destroy-on-close
    >
      <el-form :model="form" label-width="96px">
        <el-form-item label="模板名称">
          <el-input v-model="form.name" maxlength="60" placeholder="例如：编程课标准管控" />
        </el-form-item>
        <el-form-item label="模板描述">
          <el-input v-model="form.description" type="textarea" :rows="2" maxlength="200" placeholder="可选，简述适用课堂场景" />
        </el-form-item>
        <el-form-item label="守护模式">
          <div class="guardian-row">
            <el-switch v-model="form.guardian_enabled" />
            <template v-if="form.guardian_enabled">
              <el-input-number v-model="form.guardian_interval_sec" :min="1" :max="60" size="small" style="width: 120px" />
              <span class="unit-text">秒 / 次</span>
            </template>
          </div>
        </el-form-item>
        <el-form-item label="策略规则">
          <div class="rules-editor">
            <el-table :data="form.items" stripe size="small" max-height="260">
              <el-table-column prop="process_name" label="进程名" min-width="180">
                <template #default="{ row }">
                  <code class="mono-val">{{ row.process_name }}</code>
                </template>
              </el-table-column>
              <el-table-column label="规则类型" width="150">
                <template #default="{ row }">
                  <UiBadge :tone="row.policy_type === 'blacklist' ? 'bad' : 'ok'">
                    {{ row.policy_type === 'blacklist' ? '黑名单' : '白名单' }}
                  </UiBadge>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="70" align="right">
                <template #default="{ $index }">
                  <UiButton variant="text" size="sm" class="danger-text-btn" @click="form.items.splice($index, 1)">
                    移除
                  </UiButton>
                </template>
              </el-table-column>
              <template #empty>
                <div class="empty-inline">暂未添加进程规则（空规则模板可用于临时自由模式）</div>
              </template>
            </el-table>
            <div class="add-process-row">
              <el-input
                v-model="newProcess"
                placeholder="输入进程名（如 qq.exe）"
                size="small"
                :style="{ flex: 1, minWidth: isMobile ? '100%' : '180px' }"
                @keyup.enter="addProcess"
              />
              <el-select v-model="newType" size="small" :style="{ width: isMobile ? '100%' : '170px' }">
                <el-option label="黑名单（禁止运行）" value="blacklist" />
                <el-option label="白名单（允许/免拦截）" value="whitelist" />
              </el-select>
              <UiButton size="sm" :disabled="!newProcess.trim()" @click="addProcess">添加</UiButton>
            </div>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <UiButton @click="dialogVisible = false">取消</UiButton>
        <UiButton variant="primary" :loading="submitting" @click="handleSave">保存</UiButton>
      </template>
    </el-dialog>

    <!-- 快速应用模板弹窗 -->
    <el-dialog
      v-model="applyDialogVisible"
      title="快速应用策略模板"
      :width="isMobile ? '94%' : '520px'"
      destroy-on-close
    >
      <div class="apply-header">
        即将应用模板：<strong>{{ applyTemplate?.name }}</strong>
        <span v-if="applyTemplate" class="apply-sub">（{{ ruleSummary(applyTemplate) }}）</span>
      </div>

      <div class="apply-notice">
        <template v-if="isFreeModeTemplate">
          应用「{{ applyTemplate?.name }}」会立即将空预设推送到所选设备，临时暂停应用拦截（下次规则变更或同步后会恢复正常三层规则）。如需持久关闭某个分组或设备的拦截，建议前往「管控规则」切换对应开关。
        </template>
        <template v-else>
          应用模板会立即将该预设规则推送到所选设备并生效（下次编辑三层规则并同步后会恢复正常三层配置）。如需持久修改分组或单台设备的策略，建议直接在「管控规则」中调整。
        </template>
      </div>

      <el-form label-width="84px" class="apply-form">
        <el-form-item label="目标分组">
          <el-select
            v-model="applyGroupIds"
            multiple
            filterable
            clearable
            placeholder="选择要应用的分组（可选）"
            style="width: 100%"
          >
            <el-option v-for="g in groups" :key="g.id" :label="`${g.name} (${g.device_count} 台)`" :value="g.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="目标设备">
          <DeviceSelector />
        </el-form-item>
      </el-form>

      <template #footer>
        <UiButton @click="applyDialogVisible = false">取消</UiButton>
        <UiButton variant="primary" :loading="applyLoading" @click="handleApply">立即应用</UiButton>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onActivated } from 'vue'
import { ElMessage } from 'element-plus'
import { Plus, MoreFilled } from '@element-plus/icons-vue'
import { useIsMobile } from '@/utils/responsive'
import { createOnDemandRefresh } from '@/utils/onDemandRefresh'
import { createLatestRequest } from '@/utils/latestRequest'
import { useBusyIds } from '@/composables/useBusyIds'
import MobileListCard from '@/components/common/MobileListCard.vue'
import DeviceSelector from '@/components/common/DeviceSelector.vue'
import { UiBadge, UiButton, UiCard, UiEmpty, UiToolbar } from '@/components/ui'
import {
  listAppPolicyTemplates,
  createAppPolicyTemplate,
  updateAppPolicyTemplate,
  deleteAppPolicyTemplate,
  applyAppPolicyTemplate,
  type AppPolicyTemplate,
  type ClassroomPolicyItem,
} from '@/api/classroom'
import { getGroups, type GroupItem } from '@/api/groups'
import { useDevicesStore } from '@/stores/devices'

const devicesStore = useDevicesStore()
const isMobile = useIsMobile(900)

const loading = ref(false)
const templates = ref<AppPolicyTemplate[]>([])
const groups = ref<GroupItem[]>([])
const searchText = ref('')

const dialogVisible = ref(false)
const editing = ref(false)
const editingId = ref(0)
const submitting = ref(false)
const newProcess = ref('')
const newType = ref<'blacklist' | 'whitelist'>('blacklist')
const rowBusy = useBusyIds()

const form = ref({
  name: '',
  description: '',
  guardian_enabled: false,
  guardian_interval_sec: 5,
  items: [] as ClassroomPolicyItem[],
})

const applyDialogVisible = ref(false)
const applyTemplate = ref<AppPolicyTemplate | null>(null)
const applyGroupIds = ref<number[]>([])
const applyLoading = ref(false)

const filteredTemplates = computed(() => {
  const q = searchText.value.trim().toLowerCase()
  if (!q) return templates.value
  return templates.value.filter(
    (t) =>
      t.name.toLowerCase().includes(q) ||
      (t.description || '').toLowerCase().includes(q),
  )
})

const isFreeModeTemplate = computed(() => {
  const t = applyTemplate.value
  if (!t) return false
  return t.name.includes('自由') || (t.items || []).length === 0
})

function ruleSummary(t: AppPolicyTemplate): string {
  const items = t.items || []
  if (!items.length) return '0 条规则（不拦截）'
  const bl = items.filter((i) => i.policy_type === 'blacklist').length
  const wl = items.filter((i) => i.policy_type === 'whitelist').length
  const parts: string[] = []
  if (bl) parts.push(`黑名单 ${bl} 条`)
  if (wl) parts.push(`白名单 ${wl} 条`)
  return parts.join(' · ') || `${items.length} 条规则`
}

const templatesGuard = createLatestRequest()

async function fetchTemplates() {
  const token = templatesGuard.next()
  loading.value = true
  try {
    const [tRes, gRes] = await Promise.all([
      listAppPolicyTemplates(),
      getGroups().catch(() => ({ groups: [] as GroupItem[] })),
    ])
    if (!templatesGuard.isCurrent(token)) return
    templates.value = tRes.templates || []
    groups.value = gRes.groups || []
  } catch {
    if (!templatesGuard.isCurrent(token)) return
    ElMessage.error('加载策略模板失败')
  } finally {
    if (templatesGuard.isCurrent(token)) loading.value = false
  }
}

const refreshTemplates = createOnDemandRefresh(() => fetchTemplates())

function showCreate() {
  editing.value = false
  editingId.value = 0
  form.value = { name: '', description: '', guardian_enabled: false, guardian_interval_sec: 5, items: [] }
  newProcess.value = ''
  newType.value = 'blacklist'
  dialogVisible.value = true
}

function showEdit(t: AppPolicyTemplate) {
  editing.value = true
  editingId.value = t.id
  form.value = {
    name: t.name,
    description: t.description,
    guardian_enabled: t.guardian_enabled,
    guardian_interval_sec: t.guardian_interval_sec,
    items: (t.items || []).map((i) => ({ ...i })),
  }
  newProcess.value = ''
  newType.value = 'blacklist'
  dialogVisible.value = true
}

function addProcess() {
  const name = newProcess.value.trim()
  if (!name) return
  if (form.value.items.some((i) => i.process_name.toLowerCase() === name.toLowerCase())) {
    ElMessage.warning(`进程「${name}」已在当前模板中`)
    return
  }
  form.value.items.push({
    process_name: name,
    policy_type: newType.value,
    enabled: true,
    auto_start: false,
    start_command: '',
  })
  newProcess.value = ''
}

async function handleSave() {
  if (!form.value.name.trim()) {
    ElMessage.warning('请填写模板名称')
    return
  }
  submitting.value = true
  try {
    const payload = {
      name: form.value.name.trim(),
      description: form.value.description.trim(),
      items: form.value.items,
      guardian_enabled: form.value.guardian_enabled,
      guardian_interval_sec: form.value.guardian_interval_sec,
    }
    if (editing.value) {
      await updateAppPolicyTemplate(editingId.value, payload)
    } else {
      await createAppPolicyTemplate(payload)
    }
    ElMessage.success('模板已保存')
    dialogVisible.value = false
    fetchTemplates()
  } catch {
    ElMessage.error('保存模板失败')
  } finally {
    submitting.value = false
  }
}

async function handleDelete(id: number) {
  await rowBusy.run(id, async () => {
    try {
      await deleteAppPolicyTemplate(id)
      ElMessage.success('模板已删除')
      await fetchTemplates()
    } catch {
      ElMessage.error('删除模板失败')
    }
  })
}

function handleCardCommand(cmd: string, row: AppPolicyTemplate) {
  if (cmd === 'apply') showApply(row)
  else if (cmd === 'edit') showEdit(row)
  else if (cmd === 'delete') handleDelete(row.id)
}

function showApply(t: AppPolicyTemplate) {
  applyTemplate.value = t
  applyGroupIds.value = []
  applyDialogVisible.value = true
}

async function handleApply() {
  if (!applyTemplate.value) return
  const ids = devicesStore.selectedIds
  const gids = applyGroupIds.value
  if (!ids.length && !gids.length) {
    ElMessage.warning('请至少选择一个目标分组或设备')
    return
  }
  applyLoading.value = true
  try {
    await applyAppPolicyTemplate(applyTemplate.value.id, ids, gids)
    ElMessage.success(`已将模板「${applyTemplate.value.name}」推送到目标设备`)
    applyDialogVisible.value = false
  } catch {
    ElMessage.error('应用模板失败')
  } finally {
    applyLoading.value = false
  }
}

onMounted(() => {
  refreshTemplates()
})
onActivated(() => {
  refreshTemplates()
})
</script>

<style scoped lang="scss">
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

.tpl-name {
  font-weight: 600;
  color: var(--ink-900);
}

.rule-summary {
  font-size: 12.5px;
  color: var(--ink-600);
}

.muted-cell {
  color: var(--ink-400);
}

.danger-text-btn {
  color: var(--bad) !important;
}

.mono-val {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
  color: var(--ink-900);
}

.guardian-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.unit-text {
  font-size: 12px;
  color: var(--ink-400);
}

.rules-editor {
  width: 100%;
}

.add-process-row {
  margin-top: 10px;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.empty-inline {
  padding: 14px 8px;
  font-size: 12px;
  color: var(--ink-400);
}

.apply-header {
  font-size: 14px;
  color: var(--ink-900);
  margin-bottom: 10px;
}

.apply-sub {
  font-size: 12.5px;
  color: var(--ink-500);
}

.apply-notice {
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  padding: 10px 12px;
  font-size: 12.5px;
  color: var(--ink-600);
  line-height: 1.55;
  margin-bottom: 14px;
}

.apply-form {
  margin-top: 6px;
}

.template-card-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
</style>

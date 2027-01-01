<template>
  <div class="classroom-control-page">
    <!-- Page header -->
    <UiPageHeader title="课堂控制">
      <template #actions>
        <el-tag v-if="selectedIds.length > 0" type="primary" size="small">
          已选 {{ selectedIds.length }} 台
        </el-tag>
        <span v-else class="header-hint">
          在「仪表盘」里选中设备后，可在此按班级分组并批量同步网络规则
        </span>
        <UiButton :loading="loading" @click="reloadAll">
          <template #icon><UiIcon name="refresh" :size="14" /></template>
          刷新
        </UiButton>
      </template>
    </UiPageHeader>

    <!-- Tabs: Groups / Remote Command -->
    <el-tabs v-model="activeTab" class="control-tabs">
      <!-- 班级/分组 -->
      <el-tab-pane label="班级/分组" name="groups">
        <UiCard>
          <template #header>
            <div class="card-hd">
              <span>班级/分组管理</span>
              <el-tag v-if="selectedIds.length === 0" type="warning" size="small">请先选择设备</el-tag>
              <el-tag v-else type="success" size="small">已选 {{ selectedIds.length }} 台设备</el-tag>
            </div>
          </template>

          <div class="group-grid">
            <div class="group-row">
              <el-input
                v-model="newGroupName"
                placeholder="输入新班级名，例如：高一(1)班"
                maxlength="64"
                style="width: 280px"
              />
              <UiButton variant="primary" :loading="groupActionLoading" @click="createGroupAction">新建班级</UiButton>
            </div>

            <div class="group-row">
              <el-select
                v-model="selectedAssignGroupId"
                style="width: 220px"
                clearable
                placeholder="选择班级"
                @visible-change="(v: boolean) => v && groupsStore.refreshGroups()"
              >
                <el-option v-for="g in groups" :key="g.id" :label="`${g.name} (${g.device_count})`" :value="g.id" />
              </el-select>
              <UiButton
                variant="primary"
                :disabled="selectedIds.length === 0 || selectedAssignGroupId === null"
                :loading="groupActionLoading"
                @click="assignSelectedDevices"
              >
                分配已选设备到班级
              </UiButton>
              <UiButton :disabled="selectedIds.length === 0" :loading="groupActionLoading" @click="clearSelectedDevicesGroup">
                清空已选设备分组
              </UiButton>
              <UiButton
                variant="danger"
                :disabled="selectedAssignGroupId === null"
                :loading="groupActionLoading"
                @click="deleteSelectedGroup"
              >
                删除所选班级
              </UiButton>
            </div>

            <div class="group-row">
              <el-select
                v-model="selectedSyncGroupId"
                style="width: 220px"
                placeholder="选择要同步的班级"
                @visible-change="(v: boolean) => v && groupsStore.refreshGroups()"
              >
                <el-option v-for="g in groups" :key="g.id" :label="`${g.name} (${g.device_count})`" :value="g.id" />
              </el-select>
              <UiButton variant="primary" :disabled="selectedSyncGroupId === null" :loading="syncByGroupLoading" @click="syncSelectedGroup">
                同步网络管控规则
              </UiButton>
              <span class="muted">将网络管控规则立即通知该班级在线设备同步（离线设备上线后自动拉取）</span>
            </div>
          </div>
        </UiCard>
      </el-tab-pane>
    </el-tabs>

  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'ClassroomControl' })
import { ref, computed, onMounted } from 'vue'
import { useDevicesStore } from '@/stores/devices'
import { useGroupsStore } from '@/stores/groups'
import { syncToGroups } from '@/api/netguard'
import { createGroup, deleteGroup, assignDevicesToGroup } from '@/api/groups'
import { extractApiErrorMessage } from '@/api/error'
import { ElMessage, ElMessageBox } from 'element-plus'
import UiCard from '@/components/ui/UiCard.vue'
import UiButton from '@/components/ui/UiButton.vue'
import UiIcon from '@/components/ui/UiIcon.vue'
import UiPageHeader from '@/components/ui/UiPageHeader.vue'

const devicesStore = useDevicesStore()
const groupsStore = useGroupsStore()

const loading = computed(() => devicesStore.loading)
const selectedIds = computed(() => devicesStore.selectedIds)
const groups = computed(() => groupsStore.groups)

const activeTab = ref<'groups'>('groups')

async function reloadAll() {
  await Promise.all([devicesStore.fetchDevices(), groupsStore.refreshGroups(true)])
}

// ===== Groups tab =====
const newGroupName = ref('')
const selectedAssignGroupId = ref<number | null>(null)
const selectedSyncGroupId = ref<number | null>(null)
const groupActionLoading = ref(false)
const syncByGroupLoading = ref(false)

async function createGroupAction() {
  const name = newGroupName.value.trim()
  if (!name) { ElMessage.warning('请输入班级名称'); return }
  groupActionLoading.value = true
  try {
    await createGroup(name)
    ElMessage.success('班级创建成功')
    newGroupName.value = ''
    await groupsStore.refreshGroups(true)
  } catch { ElMessage.error('班级创建失败（可能重名）') }
  finally { groupActionLoading.value = false }
}

async function assignSelectedDevices() {
  if (selectedIds.value.length === 0 || selectedAssignGroupId.value === null) { ElMessage.warning('请先选择设备和班级'); return }
  groupActionLoading.value = true
  try {
    const res = await assignDevicesToGroup(selectedIds.value, selectedAssignGroupId.value)
    ElMessage.success(`分配完成，更新 ${res.updated} 台设备`)
    await reloadAll()
  } catch { ElMessage.error('分配失败') }
  finally { groupActionLoading.value = false }
}

async function clearSelectedDevicesGroup() {
  if (selectedIds.value.length === 0) { ElMessage.warning('请先选择设备'); return }
  groupActionLoading.value = true
  try {
    const res = await assignDevicesToGroup(selectedIds.value, null)
    ElMessage.success(`清空分组完成，更新 ${res.updated} 台设备`)
    await reloadAll()
  } catch { ElMessage.error('清空分组失败') }
  finally { groupActionLoading.value = false }
}

async function deleteSelectedGroup() {
  if (selectedAssignGroupId.value === null) { ElMessage.warning('请选择要删除的班级'); return }
  try {
    await ElMessageBox.confirm('删除班级会将该班级下设备置为未分组，是否继续？', '确认删除', { type: 'warning' })
  } catch { return }
  groupActionLoading.value = true
  try {
    await deleteGroup(selectedAssignGroupId.value)
    ElMessage.success('班级删除成功')
    if (selectedSyncGroupId.value === selectedAssignGroupId.value) selectedSyncGroupId.value = null
    selectedAssignGroupId.value = null
    await reloadAll()
  } catch { ElMessage.error('班级删除失败') }
  finally { groupActionLoading.value = false }
}

async function syncSelectedGroup() {
  if (selectedSyncGroupId.value === null) { ElMessage.warning('请选择班级'); return }
  syncByGroupLoading.value = true
  try {
    const res: any = await syncToGroups([selectedSyncGroupId.value])
    if (res && res.ok === false) {
      ElMessage.error(res.error || '同步网络管控规则失败')
      return
    }
    if (res?.note === 'no targets') {
      ElMessage.warning('该班级暂无在线可同步设备（离线设备上线后自动拉取）')
      return
    }
    ElMessage.success('已通知该班级在线设备同步网络规则')
  } catch (e: any) {
    ElMessage.error(extractApiErrorMessage(e, '同步网络管控规则失败'))
  } finally {
    syncByGroupLoading.value = false
  }
}


onMounted(async () => {
  await reloadAll()
})
</script>

<style scoped lang="scss">
.classroom-control-page {
  max-width: 1400px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.header-hint {
  display: inline-block;
  font-size: 12px;
  line-height: 1.45;
  color: var(--text-muted);
  background: var(--surface-2);
  border: 1px solid var(--border-color);
  border-radius: 6px;
  padding: 4px 10px;
  white-space: normal;
  word-break: break-word;
  max-width: 100%;
  box-sizing: border-box;
}

.card-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
}

.card-hd-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.rc-output-preview {
  font-family: Consolas, monospace;
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
}

.rc-history-pager {
  display: flex;
  justify-content: flex-end;
  margin-top: 12px;
}

.group-grid {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.group-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.muted {
  color: var(--text-muted);
  font-size: 12px;
}

.control-tabs {
  :deep(.el-tabs__nav-wrap) {
    overflow-x: auto;
    overflow-y: hidden;
  }
}

@media (max-width: 900px) {
  .group-row {
    flex-direction: column;
    align-items: stretch;

    .el-input,
    .el-select {
      width: 100% !important;
    }
  }
}
</style>

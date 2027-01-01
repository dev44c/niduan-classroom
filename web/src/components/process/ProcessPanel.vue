<template>
  <div class="process-panel" @click="closeCtx">
    <!-- 分类标签（默认前台） + 搜索（full） -->
    <div class="panel-bar">
      <UiSegmented v-model="activeCategory" size="sm" :options="categoryOptions" />
      <el-input
        v-if="variant === 'full'"
        v-model="searchFilter"
        placeholder="搜索进程名 / 标题 / 路径"
        clearable
        size="small"
        :style="{ width: isMobile ? '100%' : '240px' }"
        :prefix-icon="Search"
      />
      <div v-if="variant === 'full' && selectedRows.length" class="bulk-actions">
        <UiButton variant="danger" size="sm" @click="killSelected(false)">
          终止选中 ({{ selectedRows.length }})
        </UiButton>
        <UiButton variant="default" size="sm" @click="killSelected(true)">
          同步终止到选中设备
        </UiButton>
      </div>
    </div>

    <el-table
      v-if="!isMobile"
      ref="tableRef"
      :data="filteredProcesses"
      v-loading="loading"
      stripe
      :max-height="maxHeight"
      size="small"
      @selection-change="onSelectionChange"
      @row-contextmenu="onRowContextMenu"
      row-key="pid"
    >
      <el-table-column v-if="variant === 'full'" type="selection" width="40" />
      <el-table-column prop="name" label="进程名" :width="variant === 'full' ? 168 : 132" sortable show-overflow-tooltip>
        <template #default="{ row }">
          <code class="mono-val">{{ row.name }}</code>
        </template>
      </el-table-column>
      <el-table-column prop="pid" label="PID" width="76" sortable />
      <el-table-column label="分类" width="80">
        <template #default="{ row }">
          <UiBadge :tone="categoryBadgeTone(row.category)">{{ categoryLabel(row.category) }}</UiBadge>
        </template>
      </el-table-column>
      <el-table-column prop="window_title" label="窗口标题" min-width="160" show-overflow-tooltip />
      <el-table-column v-if="variant === 'full'" prop="exe_path" label="可执行文件路径" min-width="240" show-overflow-tooltip />
      <el-table-column prop="mem_usage" label="内存" width="96" sortable />
      <el-table-column v-if="variant === 'compact'" label="操作" width="64" align="right">
        <template #default="{ row }">
          <UiButton variant="text" size="sm" class="danger-text-btn" @click="killOne(row)">终止</UiButton>
        </template>
      </el-table-column>
      <template #empty>
        <UiEmpty :description="deviceId ? '无进程数据，点击刷新获取' : '请选择在线设备'" />
      </template>
    </el-table>

    <div v-else v-loading="loading" class="mobile-proc-list">
      <MobileListCard
        v-for="row in filteredProcesses"
        :key="row.pid"
        :selectable="variant === 'full'"
        :selected="isRowSelected(row)"
        @update:selected="(val: boolean) => toggleRowSelection(row, val)"
      >
        <template #title>
          <code class="mono-val">{{ row.name }}</code>
        </template>
        <template #status>
          <UiBadge :tone="categoryBadgeTone(row.category)">{{ categoryLabel(row.category) }}</UiBadge>
        </template>
        <template #meta>
          <span>PID {{ row.pid }}</span>
          <span v-if="row.mem_usage">{{ row.mem_usage }}</span>
          <span v-if="row.window_title" class="proc-meta-title">{{ row.window_title }}</span>
        </template>
        <template v-if="variant === 'full' && row.exe_path" #extra>
          <div class="proc-exe-path">{{ row.exe_path }}</div>
        </template>
        <template #actions>
          <el-dropdown trigger="click" @command="(cmd: string) => handleMobileAction(row, cmd)">
            <UiButton size="sm">操作</UiButton>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="kill_single">
                  <span class="danger-text-btn">终止进程</span>
                </el-dropdown-item>
                <el-dropdown-item command="kill_all">同步终止到选中设备</el-dropdown-item>
                <template v-if="auth.isAdmin">
                  <el-dropdown-item divided command="bl_global">加入全局黑名单</el-dropdown-item>
                  <el-dropdown-item :disabled="!deviceId" command="bl_device">仅本机加入黑名单</el-dropdown-item>
                  <el-dropdown-item command="wl_global">加入全局白名单</el-dropdown-item>
                  <el-dropdown-item :disabled="!deviceId" command="wl_device">仅本机加入白名单</el-dropdown-item>
                </template>
                <template v-else>
                  <el-dropdown-item divided :disabled="!deviceId" command="bl_device">仅本机加入黑名单</el-dropdown-item>
                  <el-dropdown-item :disabled="!deviceId" command="wl_device">仅本机加入白名单</el-dropdown-item>
                </template>
                <el-dropdown-item divided command="keyword">提取关键词</el-dropdown-item>
                <el-dropdown-item divided command="win_max">最大化窗口</el-dropdown-item>
                <el-dropdown-item command="win_min">最小化窗口</el-dropdown-item>
                <el-dropdown-item command="win_restore">还原窗口</el-dropdown-item>
                <el-dropdown-item divided command="protect_close">保护：阻止关闭</el-dropdown-item>
                <el-dropdown-item command="protect_close_max_top">保护：阻止关闭 + 最大化 + 置顶</el-dropdown-item>
                <el-dropdown-item command="protect_keep_min">保护：保持最小化</el-dropdown-item>
                <el-dropdown-item command="unprotect">取消所有保护</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </template>
      </MobileListCard>
      <UiEmpty
        v-if="filteredProcesses.length === 0 && !loading"
        :description="deviceId ? '无进程数据，点击刷新获取' : '请选择在线设备'"
      />
    </div>

    <div v-if="processes.length && variant === 'full'" class="proc-hint">
      共 {{ processes.length }} 个进程{{ displayFilterHint }}
    </div>

    <!-- 右键菜单（强制使用 ContextMenu.vue） -->
    <ContextMenu
      v-model="ctx.visible"
      :x="ctx.x"
      :y="ctx.y"
      :items="procMenuItems"
      :header="ctx.row ? `${ctx.row.name} (PID ${ctx.row.pid})` : undefined"
    />

    <!-- 提取关键词弹窗 -->
    <el-dialog v-model="kwDialogVisible" title="提取拦截关键词" :width="isMobile ? '94%' : '460px'" append-to-body destroy-on-close>
      <p class="kw-tip">匹配进程名或窗口标题包含该关键词的程序（受黑名单拦截开关控制，白名单软件不受影响）：</p>
      <el-input v-model="kwDialogText" placeholder="输入关键词" @keyup.enter="confirmAddKeyword" />
      <div v-if="auth.isAdmin" class="kw-scope-row">
        <span class="kw-scope-label">生效范围</span>
        <el-radio-group v-model="kwScope" size="small">
          <el-radio-button value="global">全局（全部设备）</el-radio-button>
          <el-radio-button value="device" :disabled="!deviceId">仅当前设备</el-radio-button>
        </el-radio-group>
      </div>
      <div v-else class="kw-scope-note">
        该关键词将添加到当前设备（本机作用域），保存后自动同步。
      </div>
      <template #footer>
        <UiButton @click="kwDialogVisible = false">取消</UiButton>
        <UiButton variant="primary" :disabled="!kwDialogText.trim()" @click="confirmAddKeyword">添加并同步</UiButton>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import ContextMenu, { type ContextMenuItem } from '@/components/common/ContextMenu.vue'
import MobileListCard from '@/components/common/MobileListCard.vue'
import { UiBadge, UiButton, UiEmpty, UiSegmented } from '@/components/ui'
import { Search } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { createLatestRequest } from '@/utils/latestRequest'
import { useIsMobile } from '@/utils/responsive'
import { useAuthStore } from '@/stores/auth'
import {
  listDeviceProcesses,
  killProcess,
  addProcessToPolicy,
  addAppPolicyKeyword,
  controlWindow,
  protectProcesses,
  unprotectProcesses,
  type ProcessInfo,
  type ProtectMode,
} from '@/api/classroom'

const props = withDefaults(defineProps<{
  deviceId: string
  syncDeviceIds?: string[] // 同步/保护类操作的目标设备集合（批量）
  variant?: 'full' | 'compact'
  maxHeight?: string
  autoLoad?: boolean
}>(), {
  syncDeviceIds: () => [],
  variant: 'full',
  maxHeight: '',
  autoLoad: true,
})

const auth = useAuthStore()
const isMobile = useIsMobile(900)

const processes = ref<ProcessInfo[]>([])
const loading = ref(false)
const searchFilter = ref('')
const selectedRows = ref<ProcessInfo[]>([])
const activeCategory = ref<'all' | 'foreground' | 'background' | 'system'>('foreground')
const tableRef = ref()

const supportsDvh = typeof CSS !== 'undefined' && typeof CSS.supports === 'function' && CSS.supports('height', '100dvh')
const maxHeight = computed(() =>
  props.maxHeight || (props.variant === 'compact' ? '320px' : (supportsDvh ? 'calc(100dvh - 340px)' : 'calc(100vh - 340px)')),
)
const syncIds = computed(() =>
  props.syncDeviceIds && props.syncDeviceIds.length
    ? props.syncDeviceIds
    : props.deviceId
      ? [props.deviceId]
      : [],
)

const categoryCounts = computed(() => {
  const c = { foreground: 0, background: 0, system: 0 }
  for (const p of processes.value) {
    if (p.category === 'foreground') c.foreground++
    else if (p.category === 'background') c.background++
    else c.system++
  }
  return c
})

const categoryOptions = computed(() => [
  { value: 'foreground', label: `前台 ${categoryCounts.value.foreground}` },
  { value: 'background', label: `后台 ${categoryCounts.value.background}` },
  { value: 'system', label: `系统 ${categoryCounts.value.system}` },
  { value: 'all', label: `全部 ${processes.value.length}` },
])

const filteredProcesses = computed(() => {
  let list = processes.value
  if (activeCategory.value !== 'all') list = list.filter((p) => p.category === activeCategory.value)
  if (searchFilter.value) {
    const q = searchFilter.value.toLowerCase()
    list = list.filter(
      (p) =>
        p.name.toLowerCase().includes(q) ||
        p.window_title.toLowerCase().includes(q) ||
        p.exe_path.toLowerCase().includes(q),
    )
  }
  return list
})

const displayFilterHint = computed(() => {
  const parts: string[] = []
  if (activeCategory.value !== 'all') parts.push(categoryLabel(activeCategory.value))
  if (searchFilter.value) parts.push(`搜索“${searchFilter.value}”`)
  return parts.length ? `，${parts.join(' + ')} 筛选出 ${filteredProcesses.value.length} 个` : ''
})

function categoryLabel(cat: string) {
  return cat === 'foreground' ? '前台' : cat === 'background' ? '后台' : '系统'
}

function categoryBadgeTone(cat: string): 'brand' | 'warn' | 'muted' {
  return cat === 'foreground' ? 'brand' : cat === 'background' ? 'warn' : 'muted'
}

const processesGuard = createLatestRequest()

async function fetchProcesses(opts?: { silent?: boolean }) {
  const silent = !!opts?.silent
  const deviceId = props.deviceId
  if (!deviceId) {
    processesGuard.invalidate()
    processes.value = []
    loading.value = false
    return
  }
  const token = processesGuard.next()
  loading.value = true
  try {
    const res = await listDeviceProcesses(deviceId)
    if (!processesGuard.isCurrent(token)) return
    processes.value = res.ok ? (res.processes || []) : []
    if (!res.ok && !silent) ElMessage.error(res.error || '获取进程列表失败')
  } catch {
    if (!processesGuard.isCurrent(token)) return
    if (!silent) ElMessage.error('获取进程列表失败')
    processes.value = []
  } finally {
    if (processesGuard.isCurrent(token)) {
      loading.value = false
    }
  }
}

function onSelectionChange(rows: ProcessInfo[]) {
  selectedRows.value = rows
}

function isRowSelected(row: ProcessInfo): boolean {
  return selectedRows.value.some((r) => r.pid === row.pid)
}

function toggleRowSelection(row: ProcessInfo, checked: boolean) {
  if (checked) {
    if (!isRowSelected(row)) selectedRows.value = [...selectedRows.value, row]
  } else {
    selectedRows.value = selectedRows.value.filter((r) => r.pid !== row.pid)
  }
}

function optimisticRemove(predicate: (p: ProcessInfo) => boolean) {
  processes.value = processes.value.filter((p) => !predicate(p))
}

async function killOne(row: ProcessInfo) {
  if (!row || !props.deviceId) return
  try {
    const res = await killProcess({ device_ids: [props.deviceId], pid: row.pid })
    if (res.ok) {
      ElMessage.success(`已终止 ${row.name} (PID ${row.pid})`)
      optimisticRemove((p) => p.pid === row.pid)
      scheduleRefresh()
    } else {
      ElMessage.error(res.error || '终止失败')
    }
  } catch {
    ElMessage.error('终止失败')
  }
}

async function killSelected(syncToAll: boolean) {
  if (!selectedRows.value.length) return
  const names = [...new Set(selectedRows.value.map((r) => r.name))]
  const label = names.slice(0, 5).join(', ') + (names.length > 5 ? ` 等 ${names.length} 个` : '')
  const ids = syncToAll ? syncIds.value : [props.deviceId]
  if (!ids.length) {
    ElMessage.warning('请先选择设备')
    return
  }
  try {
    await ElMessageBox.confirm(
      `确认终止 ${label}？\n范围：${syncToAll ? '所有选中设备' : '当前设备'}`,
      '终止进程',
      { type: 'warning' },
    )
  } catch {
    return
  }
  for (const name of names) {
    try {
      await killProcess({ device_ids: ids, process_name: name })
    } catch {
      /* continue */
    }
  }
  ElMessage.success('终止命令已发送')
  optimisticRemove((p) => names.includes(p.name))
  scheduleRefresh()
}

let _refreshTimer: ReturnType<typeof setTimeout> | null = null
function scheduleRefresh(delay = 600) {
  if (_refreshTimer) clearTimeout(_refreshTimer)
  _refreshTimer = setTimeout(() => {
    _refreshTimer = null
    fetchProcesses()
  }, delay)
}

// ===== 右键菜单 =====
const ctx = ref<{ visible: boolean; x: number; y: number; row: ProcessInfo | null }>({
  visible: false,
  x: 0,
  y: 0,
  row: null,
})

const procMenuItems = computed<ContextMenuItem[]>(() => {
  const policyItems: ContextMenuItem[] = auth.isAdmin
    ? [
        {
          label: '加入黑名单',
          children: [
            { label: '加入全局黑名单', action: () => ctxAddPolicy('blacklist', 'global') },
            { label: '仅本机加入黑名单', disabled: !props.deviceId, action: () => ctxAddPolicy('blacklist', 'device') },
          ],
        },
        {
          label: '加入白名单',
          children: [
            { label: '加入全局白名单', action: () => ctxAddPolicy('whitelist', 'global') },
            { label: '仅本机加入白名单', disabled: !props.deviceId, action: () => ctxAddPolicy('whitelist', 'device') },
          ],
        },
      ]
    : [
        { label: '仅本机加入黑名单', disabled: !props.deviceId, action: () => ctxAddPolicy('blacklist', 'device') },
        { label: '仅本机加入白名单', disabled: !props.deviceId, action: () => ctxAddPolicy('whitelist', 'device') },
      ]

  return [
    { label: '终止进程', action: ctxKillSingle },
    { label: '同步终止到选中设备', action: ctxKillAll },
    { separator: true },
    ...policyItems,
    { separator: true },
    { label: '提取关键词', action: ctxShowAddKeyword },
    { separator: true },
    { label: '最大化窗口', action: () => ctxWindowAction('maximize') },
    { label: '最小化窗口', action: () => ctxWindowAction('minimize') },
    { label: '还原窗口', action: () => ctxWindowAction('restore') },
    { separator: true },
    {
      label: '保护进程',
      children: [
        { label: '阻止关闭', action: () => ctxProtect('close') },
        { label: '阻止关闭 + 最大化 + 置顶', action: () => ctxProtect('close_max_top') },
        { label: '保持最小化', action: () => ctxProtect('keep_minimized') },
      ],
    },
    { label: '取消所有保护', action: ctxUnprotect },
  ]
})

function onRowContextMenu(row: ProcessInfo, _col: any, event: MouseEvent) {
  event.preventDefault()
  ctx.value = { visible: true, x: event.clientX, y: event.clientY, row }
}

function closeCtx() {
  ctx.value.visible = false
}

function handleMobileAction(row: ProcessInfo, cmd: string) {
  ctx.value.row = row
  switch (cmd) {
    case 'kill_single':
      void ctxKillSingle()
      break
    case 'kill_all':
      void ctxKillAll()
      break
    case 'bl_global':
      void ctxAddPolicy('blacklist', 'global')
      break
    case 'bl_device':
      void ctxAddPolicy('blacklist', 'device')
      break
    case 'wl_global':
      void ctxAddPolicy('whitelist', 'global')
      break
    case 'wl_device':
      void ctxAddPolicy('whitelist', 'device')
      break
    case 'keyword':
      ctxShowAddKeyword()
      break
    case 'win_max':
      void ctxWindowAction('maximize')
      break
    case 'win_min':
      void ctxWindowAction('minimize')
      break
    case 'win_restore':
      void ctxWindowAction('restore')
      break
    case 'protect_close':
      void ctxProtect('close')
      break
    case 'protect_close_max_top':
      void ctxProtect('close_max_top')
      break
    case 'protect_keep_min':
      void ctxProtect('keep_minimized')
      break
    case 'unprotect':
      void ctxUnprotect()
      break
  }
}

async function ctxKillSingle() {
  const row = ctx.value.row
  closeCtx()
  if (row) await killOne(row)
}

async function ctxKillAll() {
  const row = ctx.value.row
  closeCtx()
  if (!row) return
  const ids = syncIds.value
  if (!ids.length) {
    ElMessage.warning('请先选择目标设备')
    return
  }
  try {
    await ElMessageBox.confirm(`将在 ${ids.length} 台设备上终止 ${row.name}`, '同步终止', { type: 'warning' })
  } catch {
    return
  }
  try {
    const res = await killProcess({ device_ids: ids, process_name: row.name })
    if (res.ok) {
      ElMessage.success(`终止命令已发送到 ${ids.length} 台设备`)
      optimisticRemove((p) => p.name === row.name)
      scheduleRefresh()
    } else {
      ElMessage.error(res.error || '终止失败')
    }
  } catch {
    ElMessage.error('终止失败')
  }
}

async function ctxAddPolicy(policyType: 'blacklist' | 'whitelist', layer: 'global' | 'device') {
  const row = ctx.value.row
  closeCtx()
  if (!row) return
  if (layer === 'device' && !props.deviceId) {
    ElMessage.warning('当前未选中设备')
    return
  }
  const label = policyType === 'blacklist' ? '黑名单' : '白名单'
  const scopeText = layer === 'global' ? '全局' : '本机'
  try {
    const res = await addProcessToPolicy(row.name, policyType, {
      layer,
      target_id: layer === 'device' ? props.deviceId : '',
    })
    if (res.ok) {
      ElMessage.success(`${row.name}（${scopeText}${label}）已添加并自动同步`)
    } else {
      ElMessage.warning(res.error || '添加失败')
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '添加失败')
  }
}

const kwDialogVisible = ref(false)
const kwDialogText = ref('')
const kwScope = ref<'global' | 'device'>('device')

function ctxShowAddKeyword() {
  const row = ctx.value.row
  closeCtx()
  if (!row) return
  const title = row.window_title
  kwDialogText.value = title && !['N/A', '暂缺', '不可用'].includes(title) ? title : row.name
  kwScope.value = auth.isAdmin ? 'global' : 'device'
  kwDialogVisible.value = true
}

async function confirmAddKeyword() {
  const text = kwDialogText.value.trim()
  if (!text) return
  const layer = auth.isAdmin ? kwScope.value : 'device'
  const targetId = layer === 'device' ? props.deviceId : ''
  if (layer === 'device' && !targetId) {
    ElMessage.warning('当前未选中设备')
    return
  }
  kwDialogVisible.value = false
  try {
    const res = await addAppPolicyKeyword(text, { layer, target_id: targetId })
    if (res.ok) {
      ElMessage.success(`关键词「${text}」已添加并自动同步`)
    } else {
      ElMessage.warning('添加失败（可能已存在）')
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '添加关键词失败')
  }
}

async function ctxWindowAction(action: 'maximize' | 'minimize' | 'restore') {
  const row = ctx.value.row
  closeCtx()
  if (!row || !row.pid) return
  const labels = { maximize: '最大化', minimize: '最小化', restore: '还原' }
  try {
    const res = await controlWindow({
      device_ids: [props.deviceId],
      pid: row.pid,
      window_action: action,
      process_name: row.name,
    })
    if (res.ok) ElMessage.success(`${row.name} 已${labels[action]}`)
    else ElMessage.error(res.error || '操作失败')
  } catch {
    ElMessage.error('操作失败')
  }
}

const PROTECT_LABELS: Record<ProtectMode, string> = {
  close: '阻止关闭',
  close_max_top: '阻止关闭 + 最大化 + 置顶',
  keep_minimized: '保持最小化',
}

async function ctxProtect(mode: ProtectMode) {
  const row = ctx.value.row
  closeCtx()
  if (!row) return
  const ids = syncIds.value
  if (!ids.length) {
    ElMessage.warning('请先选择目标设备')
    return
  }
  const label = PROTECT_LABELS[mode]
  const autoRestart = mode !== 'keep_minimized'
  try {
    await ElMessageBox.confirm(`将在 ${ids.length} 台设备上对 ${row.name} 启用「${label}」`, '保护进程', {
      type: 'info',
    })
  } catch {
    return
  }
  try {
    const res = await protectProcesses({
      device_ids: ids,
      processes: [
        {
          process_name: row.name,
          start_command: row.exe_path || '',
          auto_restart: autoRestart,
          mode,
        },
      ],
    })
    if (res.ok) ElMessage.success(`${row.name}：${label} 已生效`)
    else ElMessage.error(res.error || '设置保护失败')
  } catch {
    ElMessage.error('设置保护失败')
  }
}

async function ctxUnprotect() {
  closeCtx()
  const ids = syncIds.value
  if (!ids.length) {
    ElMessage.warning('请先选择目标设备')
    return
  }
  try {
    await ElMessageBox.confirm(`将取消 ${ids.length} 台设备上的所有进程保护`, '取消保护', { type: 'warning' })
  } catch {
    return
  }
  try {
    const res = await unprotectProcesses({ device_ids: ids })
    if (res.ok) ElMessage.success('已取消所有进程保护')
    else ElMessage.error(res.error || '取消保护失败')
  } catch {
    ElMessage.error('取消保护失败')
  }
}

watch(
  () => props.deviceId,
  () => {
    if (_refreshTimer) {
      clearTimeout(_refreshTimer)
      _refreshTimer = null
    }
    if (props.autoLoad) {
      fetchProcesses({ silent: true })
    } else {
      processesGuard.invalidate()
      loading.value = false
    }
  },
)

onMounted(() => {
  if (props.autoLoad && props.deviceId) fetchProcesses({ silent: true })
})

onBeforeUnmount(() => {
  if (_refreshTimer) {
    clearTimeout(_refreshTimer)
    _refreshTimer = null
  }
})

defineExpose({ refresh: () => fetchProcesses() })
</script>

<style scoped lang="scss">
.panel-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.bulk-actions {
  display: flex;
  gap: 8px;
  margin-left: auto;
}

.mono-val {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  color: var(--ink-900);
}

.danger-text-btn {
  color: var(--bad) !important;
}

.proc-hint {
  margin-top: 10px;
  color: var(--ink-400);
  font-size: 12px;
}

.kw-tip {
  margin: 0 0 10px;
  color: var(--ink-600);
  font-size: 13px;
  line-height: 1.5;
}

.kw-scope-row {
  margin-top: 12px;
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.kw-scope-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink-700);
}

.kw-scope-note {
  margin-top: 10px;
  font-size: 12px;
  color: var(--ink-400);
}

@media (max-width: 900px) {
  .bulk-actions {
    margin-left: 0;
  }
}

.mobile-proc-list {
  min-height: 80px;
}

.proc-meta-title {
  color: var(--ink-600);
  word-break: break-word;
}

.proc-exe-path {
  font-size: 11.5px;
  color: var(--ink-400);
  word-break: break-all;
  line-height: 1.4;
}
</style>

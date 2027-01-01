<template>
  <el-dialog
    :model-value="modelValue"
    :title="dialogTitle"
    width="min(760px, 94vw)"
    top="6vh"
    append-to-body
    :close-on-click-modal="false"
    @update:model-value="emit('update:modelValue', $event)"
    @open="onDialogOpen"
  >
    <!-- 阶段 1：配置 + 预检确认 -->
    <template v-if="!resultResponse">
      <div class="op-banner" :class="{ 'is-danger': mode === 'delete' }">
        <div class="banner-title">{{ opHeadline }}</div>
        <div v-if="displayTargetsText" class="banner-paths">{{ displayTargetsText }}</div>
        <div v-if="portableSupported" class="banner-portable">
          <el-checkbox v-model="usePortablePath" size="small">
            按各机当前用户目录自动映射（<code>{{ previewMappedPath }}</code>）
          </el-checkbox>
        </div>
      </div>

      <el-form label-width="96px" size="default" class="op-form">
        <!-- 单文件重命名 -->
        <template v-if="mode === 'rename' && !isMultiRename">
          <el-form-item label="新名称">
            <el-input v-model="newName" placeholder="输入新的文件或文件夹名称" clearable />
          </el-form-item>
          <el-form-item label="同名冲突">
            <el-radio-group v-model="renameConflict">
              <el-radio value="skip">跳过（不覆盖已有文件，推荐）</el-radio>
              <el-radio value="overwrite">覆盖目标同名文件</el-radio>
            </el-radio-group>
          </el-form-item>
        </template>

        <!-- 多文件规则批量改名（Phase 2） -->
        <template v-if="mode === 'rename' && isMultiRename">
          <el-form-item label="改名规则">
            <el-radio-group v-model="renameRuleMode" size="small">
              <el-radio-button value="prefix">添加前缀</el-radio-button>
              <el-radio-button value="suffix">添加后缀</el-radio-button>
              <el-radio-button value="replace">查找替换</el-radio-button>
              <el-radio-button value="sequence">序号重命名</el-radio-button>
            </el-radio-group>
          </el-form-item>

          <el-form-item v-if="renameRuleMode === 'prefix'" label="前缀文本">
            <el-input v-model="rulePrefix" placeholder="例如：2026_ 或 第一组_" clearable />
          </el-form-item>

          <el-form-item v-else-if="renameRuleMode === 'suffix'" label="后缀文本">
            <div style="width: 100%">
              <el-input v-model="ruleSuffix" placeholder="例如：_终版（自动插入在文件扩展名之前）" clearable />
            </div>
          </el-form-item>

          <el-form-item v-else-if="renameRuleMode === 'replace'" label="替换规则">
            <div class="replace-grid">
              <el-input v-model="ruleFind" placeholder="查找内容" clearable />
              <el-input v-model="ruleReplace" placeholder="替换为（留空表示删除匹配文本）" clearable />
              <el-checkbox v-model="ruleCaseSensitive" size="small">区分大小写</el-checkbox>
            </div>
          </el-form-item>

          <el-form-item v-else label="序号模板">
            <div class="seq-grid">
              <el-input v-model="ruleSeqBase" placeholder="统一名称前缀，如 实验_" style="flex: 1; min-width: 160px" />
              <span class="seq-lbl">起始</span>
              <el-input-number v-model="ruleSeqStart" :min="0" :max="9999" size="small" controls-position="right" style="width: 84px" />
              <span class="seq-lbl">位数</span>
              <el-input-number v-model="ruleSeqPad" :min="1" :max="6" size="small" controls-position="right" style="width: 72px" />
              <el-checkbox v-model="ruleSeqKeepExt" size="small">保留原扩展名</el-checkbox>
            </div>
          </el-form-item>

          <el-form-item label="改名预览">
            <div class="rename-preview-box">
              <el-table :data="multiRenamePreview" size="small" max-height="170" stripe>
                <el-table-column prop="oldName" label="原名称" min-width="160" show-overflow-tooltip />
                <el-table-column prop="newName" label="新名称" min-width="170" show-overflow-tooltip>
                  <template #default="{ row }">
                    <span :class="{ 'preview-changed': row.status === 'changed', 'preview-err': row.status === 'duplicate' || row.status === 'invalid' }">
                      {{ row.newName }}
                    </span>
                  </template>
                </el-table-column>
                <el-table-column label="状态" width="96" align="center">
                  <template #default="{ row }">
                    <el-tag v-if="row.status === 'changed'" size="small" type="success" effect="plain">将改名</el-tag>
                    <el-tag v-else-if="row.status === 'unchanged'" size="small" type="info" effect="plain">未变化</el-tag>
                    <el-tag v-else-if="row.status === 'duplicate'" size="small" type="danger" effect="plain">重名冲突</el-tag>
                    <el-tag v-else size="small" type="danger" effect="plain">名称非法</el-tag>
                  </template>
                </el-table-column>
              </el-table>
              <div class="preview-foot">
                预计修改 <strong>{{ multiRenameChangedItems.length }}</strong> / {{ multiRenamePreview.length }} 项
                <span v-if="multiRenameHasError" class="preview-err-tip">（存在重名或非法名称，请先调整规则）</span>
              </div>
            </div>
          </el-form-item>

          <el-form-item label="同名冲突">
            <el-radio-group v-model="renameConflict">
              <el-radio value="skip">跳过（不覆盖已有文件，推荐）</el-radio>
              <el-radio value="overwrite">覆盖目标同名文件</el-radio>
            </el-radio-group>
          </el-form-item>
        </template>

        <!-- 新建文件夹字段 -->
        <template v-if="mode === 'mkdir'">
          <el-form-item label="文件夹名称">
            <el-input v-model="folderName" placeholder="输入要批量创建的文件夹名称" clearable />
          </el-form-item>
          <el-form-item label="选项">
            <div class="inline-checks">
              <el-checkbox v-model="mkdirExistOk">目标已存在时跳过（不报错）</el-checkbox>
              <el-checkbox v-model="mkdirQueueOffline">离线设备上线后自动创建</el-checkbox>
            </div>
          </el-form-item>
        </template>

        <!-- 锁定强度 -->
        <template v-if="mode === 'lock'">
          <el-form-item label="锁定强度">
            <el-radio-group v-model="lockLevel">
              <el-radio value="readonly">只读保护（可打开，不可修改/删除）</el-radio>
              <el-radio value="deny_all">完全禁止（无法打开/修改/删除）</el-radio>
            </el-radio-group>
          </el-form-item>
        </template>

        <!-- 删除选项 -->
        <template v-if="mode === 'delete'">
          <el-form-item label="删除策略">
            <div class="inline-checks">
              <el-checkbox v-model="skipMissing">某台设备不存在该文件时记为「已跳过」而非失败</el-checkbox>
              <span class="policy-note">安全规则：批量删除仅对在线设备立即执行，不自动排队离线设备。</span>
            </div>
          </el-form-item>
        </template>

        <!-- 目标设备选择器 -->
        <el-form-item label="目标设备">
          <div style="width: 100%">
            <TargetDevicesPicker
              v-model="targetIds"
              :devices="devices"
              max-height="180px"
            />
          </div>
        </el-form-item>
      </el-form>

      <!-- 执行前预检（删除 / 重命名） -->
      <div v-if="mode === 'delete' || mode === 'rename'" class="probe-section">
        <div class="probe-head">
          <el-button
            size="small"
            :loading="probing"
            :disabled="targetIds.length === 0 || (mode === 'rename' && !isMultiRename && !newName.trim())"
            @click="runProbe"
          >
            先检查各机文件状态（预检）
          </el-button>
          <span v-if="probeResult" class="probe-summary">
            <el-tag size="small" type="success" effect="plain">可执行 {{ probeResult.summary.ready }}</el-tag>
            <el-tag v-if="probeResult.summary.missing" size="small" type="info" effect="plain">
              不存在将跳过 {{ probeResult.summary.missing }}
            </el-tag>
            <el-tag v-if="probeResult.summary.locked" size="small" type="warning" effect="plain">
              已锁定 {{ probeResult.summary.locked }}
            </el-tag>
            <el-tag v-if="probeResult.summary.conflict" size="small" type="danger" effect="plain">
              同名冲突 {{ probeResult.summary.conflict }}
            </el-tag>
            <el-tag v-if="probeResult.summary.offline" size="small" type="info" effect="plain">
              离线 {{ probeResult.summary.offline }}
            </el-tag>
            <el-tag v-if="probeResult.summary.error" size="small" type="danger" effect="plain">
              异常 {{ probeResult.summary.error }}
            </el-tag>
          </span>
        </div>

        <div v-if="probeResult && probeIssueDevices.length > 0" class="probe-issues">
          <div v-for="d in probeIssueDevices.slice(0, 8)" :key="d.device_id" class="probe-issue-row">
            <span class="dev-col">{{ deviceName(d.device_id) }}</span>
            <el-tag size="small" :type="probeStatusTagType(d.status)" effect="plain">
              {{ probeStatusLabel(d.status) }}
            </el-tag>
            <span class="err-col">{{ d.error || probeItemHint(d) }}</span>
          </div>
          <div v-if="probeIssueDevices.length > 8" class="probe-more">
            还有 {{ probeIssueDevices.length - 8 }} 台设备状态异常/跳过
          </div>
        </div>
      </div>

      <!-- 高危删除二次确认 -->
      <div v-if="needsDangerAck" class="danger-ack">
        <el-checkbox v-model="dangerAck">
          我已确认：从所选 <strong>{{ selectedOnlineCount }}</strong> 台在线设备永久删除上述{{ hasFolderTarget ? '文件及文件夹' : '文件' }}（不可撤销）
        </el-checkbox>
      </div>
    </template>

    <!-- 阶段 2：执行结果汇总与明细 -->
    <template v-else>
      <el-alert
        v-if="resultNotice"
        type="success"
        :closable="false"
        show-icon
        :title="resultNotice"
        style="margin-bottom: 12px"
      />
      <div class="result-summary-bar">
        <el-radio-group v-model="resultFilter" size="small">
          <el-radio-button value="all">全部 ({{ resultResponse.summary.total }})</el-radio-button>
          <el-radio-button value="ok">成功 ({{ resultResponse.summary.ok }})</el-radio-button>
          <el-radio-button value="skipped">已跳过 ({{ resultResponse.summary.skipped }})</el-radio-button>
          <el-radio-button value="failed">失败/离线 ({{ failedOrOfflineCount }})</el-radio-button>
        </el-radio-group>
      </div>

      <el-table :data="filteredResults" size="small" max-height="340" stripe>
        <el-table-column label="设备" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">{{ deviceName(row.device_id) }}</template>
        </el-table-column>
        <el-table-column label="结果" width="104" align="center">
          <template #default="{ row }">
            <el-tag size="small" :type="resultTagType(row.status, row.code)" effect="plain">
              {{ resultStatusLabel(row.status, row.code) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="详情" min-width="220" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.status === 'ok'">
              {{ row.new_path || row.path || (row.success_count != null ? `已处理 ${row.success_count} 项` : '执行成功') }}
            </span>
            <span v-else-if="row.status === 'offline' && row.code === 'scheduled'">
              {{ row.error || '离线设备上线后自动生效' }}
            </span>
            <span v-else class="result-err-text">{{ row.error || '—' }}</span>
          </template>
        </el-table-column>
      </el-table>
    </template>

    <template #footer>
      <template v-if="!resultResponse">
        <el-button @click="emit('update:modelValue', false)">取消</el-button>
        <el-button
          :type="mode === 'delete' ? 'danger' : 'primary'"
          :loading="executing"
          :disabled="!canSubmit"
          @click="executeOp(targetIds)"
        >
          {{ submitButtonText }}
        </el-button>
      </template>
      <template v-else>
        <el-button
          v-if="lockedFailedDeviceIds.length > 0 && (mode === 'delete' || mode === 'rename')"
          type="danger"
          plain
          :loading="executing"
          @click="unlockAndRetry"
        >
          解锁并重试 ({{ lockedFailedDeviceIds.length }})
        </el-button>
        <el-button
          v-if="failedDeviceIds.length > 0 && mode !== 'lock' && mode !== 'unlock'"
          type="warning"
          plain
          :loading="executing"
          @click="retryFailed"
        >
          仅对失败设备重试 ({{ failedDeviceIds.length }})
        </el-button>
        <el-button type="primary" @click="emit('update:modelValue', false)">完成</el-button>
      </template>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { createLatestRequest } from '@/utils/latestRequest'
import { deviceDisplayName, type Device } from '@/api/devices'
import {
  batchProbePaths,
  batchDeleteFiles,
  batchRenameFiles,
  batchMkdirFolders,
  lockFiles,
  unlockFiles,
  type DirectoryEntry,
  type BatchProbeDevice,
  type BatchProbeResponse,
  type BatchOpResponse,
  type BatchRenameItem,
} from '@/api/filemanager'
import { extractApiErrorMessage } from '@/api/error'
import TargetDevicesPicker from './TargetDevicesPicker.vue'

export type BatchFileOpMode = 'delete' | 'rename' | 'mkdir' | 'lock' | 'unlock'
type RenameRuleMode = 'prefix' | 'suffix' | 'replace' | 'sequence'

const INVALID_NAME_RE = /[<>:"/\\|?*\x00]/

const props = defineProps<{
  modelValue: boolean
  mode: BatchFileOpMode
  devices: Device[]
  initialTargetIds: string[]
  sourceEntries: DirectoryEntry[]
  currentPath: string
  portableDir: string
  userProfile: string
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'completed'): void
}>()

const targetIds = ref<string[]>([])
const usePortablePath = ref(true)
const newName = ref('')
const renameConflict = ref<'skip' | 'overwrite'>('skip')
const renameRuleMode = ref<RenameRuleMode>('prefix')
const rulePrefix = ref('')
const ruleSuffix = ref('')
const ruleFind = ref('')
const ruleReplace = ref('')
const ruleCaseSensitive = ref(false)
const ruleSeqBase = ref('文件_')
const ruleSeqStart = ref(1)
const ruleSeqPad = ref(2)
const ruleSeqKeepExt = ref(true)

const folderName = ref('')
const mkdirExistOk = ref(true)
const mkdirQueueOffline = ref(false)
const lockLevel = ref<'readonly' | 'deny_all'>('readonly')
const skipMissing = ref(true)
const dangerAck = ref(false)

const probing = ref(false)
const probeResult = ref<BatchProbeResponse | null>(null)
const probeGuard = createLatestRequest()
const executing = ref(false)
const resultResponse = ref<BatchOpResponse | null>(null)
const resultNotice = ref('')
const resultFilter = ref<'all' | 'ok' | 'skipped' | 'failed'>('all')

const isMultiRename = computed(() => props.mode === 'rename' && props.sourceEntries.length > 1)

const deviceMap = computed(() => {
  const m = new Map<string, Device>()
  for (const d of props.devices) m.set(d.id, d)
  return m
})

function deviceName(id: string): string {
  const d = deviceMap.value.get(id)
  return d ? deviceDisplayName(d) : id
}

function toPortableEntryPath(entry: DirectoryEntry): string {
  if (props.portableDir) {
    return `${props.portableDir.replace(/[\\/]+$/, '')}/${entry.name}`
  }
  return entry.path
}

function splitNameExt(name: string, isDir: boolean): { stem: string; ext: string } {
  if (isDir) return { stem: name, ext: '' }
  const dot = name.lastIndexOf('.')
  if (dot <= 0) return { stem: name, ext: '' }
  return { stem: name.slice(0, dot), ext: name.slice(dot) }
}

function computeRuleNewName(entry: DirectoryEntry, idx: number): string {
  const orig = entry.name
  const { stem, ext } = splitNameExt(orig, entry.is_dir)
  if (renameRuleMode.value === 'prefix') {
    return `${rulePrefix.value}${orig}`
  }
  if (renameRuleMode.value === 'suffix') {
    return `${stem}${ruleSuffix.value}${ext}`
  }
  if (renameRuleMode.value === 'replace') {
    const find = ruleFind.value
    if (!find) return orig
    if (ruleCaseSensitive.value) {
      return orig.split(find).join(ruleReplace.value)
    }
    const escaped = find.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    return orig.replace(new RegExp(escaped, 'gi'), () => ruleReplace.value)
  }
  const num = String((ruleSeqStart.value ?? 1) + idx).padStart(Math.max(1, ruleSeqPad.value || 1), '0')
  const tailExt = !entry.is_dir && ruleSeqKeepExt.value ? ext : ''
  return `${ruleSeqBase.value}${num}${tailExt}`
}

const multiRenamePreview = computed(() => {
  if (!isMultiRename.value) return []
  const raw = props.sourceEntries.map((entry, idx) => ({
    entry,
    oldPath: usePortablePath.value && props.portableDir ? toPortableEntryPath(entry) : entry.path,
    oldName: entry.name,
    newName: computeRuleNewName(entry, idx).trim(),
  }))
  const counts = new Map<string, number>()
  for (const r of raw) {
    const key = r.newName.toLowerCase()
    counts.set(key, (counts.get(key) || 0) + 1)
  }
  return raw.map((r) => {
    let status: 'changed' | 'unchanged' | 'duplicate' | 'invalid' = 'changed'
    if (!r.newName || r.newName === '.' || r.newName === '..' || INVALID_NAME_RE.test(r.newName)) {
      status = 'invalid'
    } else if ((counts.get(r.newName.toLowerCase()) || 0) > 1) {
      status = 'duplicate'
    } else if (r.newName === r.oldName) {
      status = 'unchanged'
    }
    return { ...r, status }
  })
})

const multiRenameChangedItems = computed<BatchRenameItem[]>(() =>
  multiRenamePreview.value
    .filter(r => r.status === 'changed')
    .map(r => ({ old_path: r.oldPath, new_name: r.newName })),
)

const multiRenameHasError = computed(() =>
  multiRenamePreview.value.some(r => r.status === 'duplicate' || r.status === 'invalid'),
)

const portableSupported = computed(() => Boolean(props.portableDir))

const previewMappedPath = computed(() => {
  if (!props.portableDir) return props.currentPath
  if (props.mode === 'mkdir') return props.portableDir
  if (props.sourceEntries.length === 1) return toPortableEntryPath(props.sourceEntries[0])
  return `${props.portableDir}/...`
})

const effectivePaths = computed(() => {
  if (props.mode === 'mkdir') {
    return [usePortablePath.value && props.portableDir ? props.portableDir : props.currentPath]
  }
  return props.sourceEntries.map(e =>
    usePortablePath.value && props.portableDir ? toPortableEntryPath(e) : e.path,
  )
})

const hasFolderTarget = computed(() => props.sourceEntries.some(e => e.is_dir))

const selectedOnlineCount = computed(() =>
  targetIds.value.filter(id => deviceMap.value.get(id)?.online).length,
)

const needsDangerAck = computed(() =>
  props.mode === 'delete' && (hasFolderTarget.value || selectedOnlineCount.value > 10),
)

const dialogTitle = computed(() => {
  switch (props.mode) {
    case 'delete': return '多设备同步删除'
    case 'rename': return isMultiRename.value ? '规则批量重命名' : '多设备同步重命名'
    case 'mkdir': return '多设备同步新建文件夹'
    case 'lock': return '多设备同步锁定'
    case 'unlock': return '多设备同步解锁'
  }
})

const opHeadline = computed(() => {
  if (props.mode === 'mkdir') {
    return `将在所选设备的目录「${usePortablePath.value && props.portableDir ? props.portableDir : props.currentPath}」下创建新文件夹`
  }
  if (props.mode === 'rename') {
    if (isMultiRename.value) {
      return `按规则批量重命名所选 ${props.sourceEntries.length} 项`
    }
    if (props.sourceEntries[0]) return `同步重命名「${props.sourceEntries[0].name}」`
  }
  const verb = props.mode === 'delete' ? '永久删除' : props.mode === 'lock' ? '锁定' : '解锁'
  return `将同步${verb}以下 ${props.sourceEntries.length} 项`
})

const displayTargetsText = computed(() => {
  if (props.mode === 'mkdir' || isMultiRename.value) return ''
  const names = props.sourceEntries.map(e => (e.is_dir ? `[文件夹] ${e.name}` : e.name))
  if (names.length <= 5) return names.join('、')
  return `${names.slice(0, 5).join('、')} 等共 ${names.length} 项`
})

const canSubmit = computed(() => {
  if (targetIds.value.length === 0) return false
  if (props.mode === 'rename') {
    if (isMultiRename.value) {
      if (multiRenameHasError.value || multiRenameChangedItems.value.length === 0) return false
    } else if (!newName.value.trim()) {
      return false
    }
  }
  if (props.mode === 'mkdir' && !folderName.value.trim()) return false
  if (props.mode !== 'mkdir' && props.sourceEntries.length === 0) return false
  if (needsDangerAck.value && !dangerAck.value) return false
  return true
})

const submitButtonText = computed(() => {
  const n = targetIds.value.length
  switch (props.mode) {
    case 'delete': return `确认在 ${n} 台设备删除`
    case 'rename':
      return isMultiRename.value
        ? `在 ${n} 台设备批量改名 (${multiRenameChangedItems.value.length}项)`
        : `确认在 ${n} 台设备重命名`
    case 'mkdir': return `在 ${n} 台设备创建`
    case 'lock': return `在 ${n} 台设备锁定`
    case 'unlock': return `在 ${n} 台设备解锁`
  }
})

const probeIssueDevices = computed(() =>
  (probeResult.value?.devices || []).filter(d => d.status !== 'ready'),
)

const filteredResults = computed(() => {
  const rows = resultResponse.value?.results || []
  if (resultFilter.value === 'all') return rows
  if (resultFilter.value === 'failed') {
    return rows.filter(r => r.status === 'failed' || r.status === 'offline')
  }
  return rows.filter(r => r.status === resultFilter.value)
})

const failedOrOfflineCount = computed(() =>
  (resultResponse.value?.results || []).filter(r => r.status === 'failed' || r.status === 'offline').length,
)

const failedDeviceIds = computed(() =>
  (resultResponse.value?.results || [])
    .filter(r => r.status === 'failed' || r.status === 'offline')
    .map(r => r.device_id),
)

const lockedFailedDeviceIds = computed(() =>
  (resultResponse.value?.results || [])
    .filter(r =>
      r.status === 'failed' && (
        r.code === 'locked'
        || r.code === 'parent_locked'
        || /locked/i.test(r.error || '')
      ),
    )
    .map(r => r.device_id),
)

function onDialogOpen() {
  probeGuard.invalidate()
  probing.value = false
  resultResponse.value = null
  resultNotice.value = ''
  resultFilter.value = 'all'
  probeResult.value = null
  dangerAck.value = false
  usePortablePath.value = Boolean(props.portableDir)
  skipMissing.value = true
  renameConflict.value = 'skip'
  renameRuleMode.value = 'prefix'
  rulePrefix.value = ''
  ruleSuffix.value = ''
  ruleFind.value = ''
  ruleReplace.value = ''
  ruleCaseSensitive.value = false
  ruleSeqBase.value = '文件_'
  ruleSeqStart.value = 1
  ruleSeqPad.value = 2
  ruleSeqKeepExt.value = true
  mkdirExistOk.value = true
  mkdirQueueOffline.value = false
  lockLevel.value = 'readonly'
  folderName.value = ''
  newName.value = props.sourceEntries[0]?.name || ''

  if (props.initialTargetIds.length > 0) {
    targetIds.value = [...props.initialTargetIds]
  } else {
    targetIds.value = props.devices.filter(d => d.online).map(d => d.id)
  }
}

function probeStatusLabel(status: BatchProbeDevice['status']): string {
  const map: Record<BatchProbeDevice['status'], string> = {
    ready: '可执行',
    missing: '不存在(跳过)',
    locked: '已锁定',
    conflict: '同名冲突',
    offline: '离线',
    unsupported: '旧版客户端',
    error: '异常',
  }
  return map[status] || status
}

function probeStatusTagType(status: BatchProbeDevice['status']): 'success' | 'info' | 'warning' | 'danger' {
  if (status === 'ready') return 'success'
  if (status === 'missing' || status === 'offline') return 'info'
  if (status === 'locked' || status === 'unsupported') return 'warning'
  return 'danger'
}

function probeItemHint(d: BatchProbeDevice): string {
  const first = (d.items || []).find(it => it.code !== 'ok')
  if (!first) return ''
  if (first.code === 'not_found') return '目标路径不存在'
  if (first.code === 'locked' || first.code === 'parent_locked') return '文件或父目录已被锁定'
  if (first.code === 'conflict') return '新文件名已存在'
  return first.error || ''
}

function resultStatusLabel(status: string, code?: string): string {
  if (status === 'ok') return '成功'
  if (status === 'skipped') return '已跳过'
  if (status === 'offline') return code === 'scheduled' ? '待上线生效' : '离线'
  return '失败'
}

function resultTagType(status: string, code?: string): 'success' | 'info' | 'warning' | 'danger' {
  if (status === 'ok') return 'success'
  if (status === 'skipped') return 'info'
  if (status === 'offline') return code === 'scheduled' ? 'info' : 'warning'
  return 'danger'
}

watch(() => props.modelValue, (val) => {
  if (!val) {
    probeGuard.invalidate()
    probing.value = false
  }
})

watch([targetIds, usePortablePath, newName], () => {
  if (probing.value) {
    probeGuard.invalidate()
    probing.value = false
  }
})

async function runProbe() {
  if (targetIds.value.length === 0 || effectivePaths.value.length === 0) {
    probeGuard.invalidate()
    probing.value = false
    return
  }
  const token = probeGuard.next()
  probing.value = true
  try {
    const res = await batchProbePaths({
      device_ids: targetIds.value,
      paths: effectivePaths.value,
      check_new_name: props.mode === 'rename' && !isMultiRename.value ? newName.value.trim() : '',
    })
    if (!probeGuard.isCurrent(token)) return
    probeResult.value = res
  } catch (e: any) {
    if (!probeGuard.isCurrent(token)) return
    ElMessage.error(extractApiErrorMessage(e, '状态预检失败'))
  } finally {
    if (probeGuard.isCurrent(token)) {
      probing.value = false
    }
  }
}

function buildLockOpResponse(
  rawRes: Record<string, any> | null | undefined,
  ids: string[],
  verb: '锁定' | '解锁',
): { resp: BatchOpResponse; notice: string } {
  const ok = Boolean(rawRes?.ok)
  if (!ok) {
    const errMsg = String(rawRes?.error || rawRes?.detail || `${verb}失败`)
    return {
      notice: '',
      resp: {
        ok: false,
        summary: { total: ids.length, ok: 0, skipped: 0, failed: ids.length, offline: 0 },
        results: ids.map(did => ({
          device_id: did,
          online: Boolean(deviceMap.value.get(did)?.online),
          status: 'failed',
          code: 'error',
          error: errMsg,
        })),
      },
    }
  }

  const syncList: Array<{ device_id: string; ok?: boolean; online?: boolean; error?: string }> =
    Array.isArray(rawRes?.sync_results) ? rawRes.sync_results : []
  const syncMap = new Map(syncList.map(item => [item.device_id, item]))
  const hasSyncResults = syncList.length > 0
  const isScheduled = Boolean(rawRes?.scheduled)
  const onlineCount = typeof rawRes?.online_count === 'number' ? rawRes.online_count : null

  const resolveOnline = (did: string, entry?: { online?: boolean }): boolean => {
    if (entry && typeof entry.online === 'boolean') return entry.online
    if (onlineCount === 0) return false
    if (onlineCount !== null && onlineCount >= ids.length) return true
    return Boolean(deviceMap.value.get(did)?.online)
  }

  let okCnt = 0
  let failedCnt = 0
  let offlineCnt = 0

  if (isScheduled || !hasSyncResults) {
    const results = ids.map((did) => {
      const entry = syncMap.get(did)
      const online = resolveOnline(did, entry)
      if (entry && entry.ok === false && online) {
        failedCnt += 1
        return {
          device_id: did,
          online: true,
          status: 'failed' as const,
          code: 'sync_failed',
          error: entry.error || '同步下发失败（规则已保存）',
        }
      }
      if (online) {
        okCnt += 1
        return {
          device_id: did,
          online: true,
          status: 'ok' as const,
          code: 'scheduled',
          path: '已保存，在线设备自动同步',
        }
      }
      offlineCnt += 1
      return {
        device_id: did,
        online: false,
        status: 'offline' as const,
        code: 'scheduled',
        error: '已保存，离线设备上线后生效',
      }
    })
    const countSuffix = onlineCount !== null ? `（当前在线 ${onlineCount}/${ids.length} 台）` : ''
    return {
      notice: `已保存，在线设备自动同步，离线设备上线后生效${countSuffix}`,
      resp: {
        ok: failedCnt === 0,
        summary: { total: ids.length, ok: okCnt, skipped: 0, failed: failedCnt, offline: offlineCnt, queued: offlineCnt },
        results,
      },
    }
  }

  const results = ids.map((did) => {
    const entry = syncMap.get(did)
    const online = resolveOnline(did, entry)
    if (entry?.ok) {
      okCnt += 1
      return {
        device_id: did,
        online: true,
        status: 'ok' as const,
        code: 'ok',
        path: `${verb}已生效`,
      }
    }
    if (!online) {
      offlineCnt += 1
      return {
        device_id: did,
        online: false,
        status: 'offline' as const,
        code: 'scheduled',
        error: entry?.error || '已保存，离线设备上线后生效',
      }
    }
    failedCnt += 1
    return {
      device_id: did,
      online: true,
      status: 'failed' as const,
      code: 'sync_failed',
      error: entry?.error || '同步到设备失败（记录已保存）',
    }
  })
  return {
    notice: failedCnt === 0 && offlineCnt > 0 ? '已保存，在线设备自动同步，离线设备上线后生效' : '',
    resp: {
      ok: failedCnt === 0,
      summary: { total: ids.length, ok: okCnt, skipped: 0, failed: failedCnt, offline: offlineCnt, queued: offlineCnt },
      results,
    },
  }
}

async function executeOp(ids: string[]) {
  if (ids.length === 0) return
  executing.value = true
  resultNotice.value = ''
  try {
    let resp: BatchOpResponse
    if (props.mode === 'delete') {
      resp = await batchDeleteFiles({
        device_ids: ids,
        paths: effectivePaths.value,
        skip_missing: skipMissing.value,
      })
    } else if (props.mode === 'rename') {
      if (isMultiRename.value) {
        if (multiRenameChangedItems.value.length === 0) return
        resp = await batchRenameFiles({
          device_ids: ids,
          items: multiRenameChangedItems.value,
          on_conflict: renameConflict.value,
        })
      } else {
        const targetName = newName.value.trim()
        if (!targetName) return
        resp = await batchRenameFiles({
          device_ids: ids,
          old_path: effectivePaths.value[0],
          new_name: targetName,
          on_conflict: renameConflict.value,
        })
      }
    } else if (props.mode === 'mkdir') {
      const name = folderName.value.trim()
      if (!name) return
      resp = await batchMkdirFolders({
        device_ids: ids,
        path: effectivePaths.value[0],
        name,
        exist_ok: mkdirExistOk.value,
        queue_offline: mkdirQueueOffline.value,
      })
    } else if (props.mode === 'lock') {
      const r = await lockFiles({
        device_ids: ids,
        paths: effectivePaths.value,
        level: lockLevel.value,
      })
      const built = buildLockOpResponse(r as Record<string, any>, ids, '锁定')
      resp = built.resp
      resultNotice.value = built.notice
      if (built.notice) ElMessage.success('已保存，在线设备自动同步，离线设备上线后生效')
    } else {
      const r = await unlockFiles({
        device_ids: ids,
        paths: effectivePaths.value,
      })
      const built = buildLockOpResponse(r as Record<string, any>, ids, '解锁')
      resp = built.resp
      resultNotice.value = built.notice
      if (built.notice) ElMessage.success('已保存，在线设备自动同步，离线设备上线后生效')
    }

    resultResponse.value = resp
    resultFilter.value = resp.summary.failed > 0 ? 'failed' : 'all'
    emit('completed')
  } catch (e: any) {
    ElMessage.error(extractApiErrorMessage(e, '批量操作执行失败'))
  } finally {
    executing.value = false
  }
}

function retryFailed() {
  if (failedDeviceIds.value.length === 0) return
  executeOp(failedDeviceIds.value)
}

async function unlockAndRetry() {
  const lockedIds = [...lockedFailedDeviceIds.value]
  if (lockedIds.length === 0) return
  try {
    await ElMessageBox.confirm(
      `确定先解除这 ${lockedIds.length} 台设备上对应文件的锁定，再立即重试当前操作吗？`,
      '解锁并重试确认',
      { type: 'warning', confirmButtonText: '解锁并重试', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  executing.value = true
  try {
    // 同时尝试解锁目标路径与父目录，覆盖 file locked 与 parent locked 两种场景
    const unlockPaths = Array.from(new Set(
      effectivePaths.value.concat(props.portableDir ? [props.portableDir] : (props.currentPath ? [props.currentPath] : [])),
    ))
    await unlockFiles({ device_ids: lockedIds, paths: unlockPaths })
    await executeOp(lockedIds)
  } catch (e: any) {
    ElMessage.error(extractApiErrorMessage(e, '解锁并重试失败'))
    executing.value = false
  }
}
</script>

<style scoped lang="scss">
.op-banner {
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--bg-muted);
  border: 1px solid var(--border-color);
  margin-bottom: 14px;
  font-size: 13px;

  &.is-danger {
    border-color: rgba(245, 108, 108, 0.4);
    background: rgba(245, 108, 108, 0.08);
  }
}

.banner-title {
  font-weight: 600;
  color: var(--text-primary);
}

.banner-paths {
  margin-top: 4px;
  color: var(--text-secondary);
  font-size: 12px;
  word-break: break-all;
}

.banner-portable {
  margin-top: 6px;

  code {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
  }
}

.op-form {
  :deep(.el-form-item) {
    margin-bottom: 14px;
  }
}

.replace-grid {
  width: 100%;
  display: grid;
  grid-template-columns: 1fr 1fr auto;
  gap: 8px;
  align-items: center;
}

.seq-grid {
  width: 100%;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.seq-lbl {
  font-size: 12px;
  color: var(--text-secondary);
}

.rename-preview-box {
  width: 100%;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  overflow: hidden;
}

.preview-changed {
  color: var(--success);
  font-weight: 500;
}

.preview-err {
  color: var(--danger);
  font-weight: 500;
}

.preview-foot {
  padding: 6px 10px;
  font-size: 12px;
  color: var(--text-secondary);
  background: var(--bg-muted);
  border-top: 1px solid var(--border-color);
}

.preview-err-tip {
  color: var(--danger);
}

.inline-checks {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.policy-note {
  font-size: 12px;
  color: var(--text-muted);
}

.probe-section {
  margin-top: 8px;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--bg-muted);
  border: 1px solid var(--border-color);
}

.probe-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.probe-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.probe-issues {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--border-color);
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.probe-issue-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;

  .dev-col {
    min-width: 110px;
    font-weight: 500;
    color: var(--text-primary);
  }

  .err-col {
    color: var(--text-secondary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
}

.probe-more {
  font-size: 12px;
  color: var(--text-muted);
  margin-top: 2px;
}

.danger-ack {
  margin-top: 12px;
  padding: 8px 12px;
  border-radius: 6px;
  border: 1px solid rgba(245, 108, 108, 0.45);
  background: rgba(245, 108, 108, 0.08);
}

.result-summary-bar {
  margin-bottom: 10px;
}

.result-err-text {
  color: var(--text-secondary);
}
</style>

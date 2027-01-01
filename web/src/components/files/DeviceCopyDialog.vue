<template>
  <el-dialog
    :model-value="modelValue"
    title="复制到其他设备"
    width="min(680px, 94vw)"
    top="7vh"
    append-to-body
    :close-on-click-modal="false"
    @update:model-value="emit('update:modelValue', $event)"
    @open="onDialogOpen"
  >
    <div class="copy-summary">
      <div class="summary-row">
        <span class="summary-label">源设备：</span>
        <strong>{{ sourceDevice ? deviceDisplayName(sourceDevice) : '未选择' }}</strong>
        <span class="summary-sep">·</span>
        <span>{{ summaryCountsText }}</span>
      </div>
      <div class="summary-files" :title="entryNamesTooltip">
        {{
          selectedEntries
            .slice(0, 4)
            .map(e => (e.is_dir ? `[文件夹] ${e.name}` : e.name))
            .join('、')
        }}
        <span v-if="selectedEntries.length > 4">等共 {{ selectedEntries.length }} 项</span>
      </div>
      <div v-if="dirEntries.length > 0" class="summary-tip">
        文件夹将在源机自动打包压缩传输，到达目标设备后自动解压还原并清理临时压缩包。
      </div>
    </div>

    <el-form label-width="106px" size="default" class="copy-form">
      <el-form-item label="目标设备">
        <div style="width: 100%">
          <TargetDevicesPicker
            v-model="targetIds"
            :devices="devices"
            :exclude-device-id="sourceDevice?.id"
            max-height="200px"
          />
        </div>
      </el-form-item>

      <el-form-item label="目标保存位置">
        <div class="save-dir-block">
          <el-radio-group v-model="saveMode">
            <el-radio value="same">与源目录相同</el-radio>
            <el-radio value="preset">快捷目录</el-radio>
            <el-radio value="custom">自定义路径</el-radio>
          </el-radio-group>

          <div v-if="saveMode === 'same'" class="path-preview">
            <template v-if="portableDir">
              <div class="path-line">
                <el-tag size="small" type="success" effect="plain">跨机智能映射</el-tag>
                <code>{{ usePortableSame ? portableDir : currentPath }}</code>
              </div>
              <el-checkbox v-model="usePortableSame" size="small">
                按各目标机当前登录用户目录自动映射（不同 Windows 用户名也能落到同一位置）
              </el-checkbox>
            </template>
            <template v-else>
              <code>{{ currentPath }}</code>
            </template>
          </div>

          <div v-else-if="saveMode === 'preset'" class="path-preview">
            <el-radio-group v-model="presetDir" size="small">
              <el-radio-button value="~desktop">桌面</el-radio-button>
              <el-radio-button value="~documents">文档</el-radio-button>
              <el-radio-button value="~downloads">下载</el-radio-button>
            </el-radio-group>
          </div>

          <div v-else class="path-preview">
            <el-input
              v-model="customDir"
              placeholder="例如 D:\实训资料 或 ~desktop\课件"
              clearable
            />
          </div>
        </div>
      </el-form-item>

      <el-form-item label="传输选项">
        <div class="options-col">
          <el-checkbox v-model="overwrite">目标位置已有同名文件时直接覆盖</el-checkbox>
          <el-checkbox
            v-if="fileEntries.length > 0"
            v-model="preferP2p"
            :disabled="saveToLibrary"
          >
            同局域网优先源机直连 P2P 加速（不经过服务端带宽，不可用时自动回退中转）
          </el-checkbox>
          <el-checkbox v-if="fileEntries.length > 0" v-model="saveToLibrary">
            同时保存文件到文件库（勾选后可重复下发；文件夹仅临时中转，不入库）
          </el-checkbox>
        </div>
      </el-form-item>

      <el-form-item v-if="dirEntries.length === 0" label="完成后操作">
        <el-radio-group v-model="postAction" size="small">
          <el-radio-button value="none">无</el-radio-button>
          <el-radio-button value="open_dir">打开目录</el-radio-button>
          <el-radio-button value="run">运行</el-radio-button>
          <el-radio-button value="run_admin">管理员运行</el-radio-button>
          <el-radio-button value="extract" :disabled="fileEntries.length > 1 || !isSingleArchive">
            解压压缩包
          </el-radio-button>
        </el-radio-group>
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button
        type="primary"
        :loading="submitting"
        :disabled="selectedEntries.length === 0 || targetIds.length === 0 || !resolvedSaveDir"
        @click="handleSubmit"
      >
        开始复制到 {{ targetIds.length }} 台设备
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { deviceDisplayName, type Device } from '@/api/devices'
import { formatFileSize, type DirectoryEntry } from '@/api/filemanager'
import { extractApiErrorMessage } from '@/api/error'
import { useFileTransferStore } from '@/stores/fileTransfer'
import TargetDevicesPicker from './TargetDevicesPicker.vue'

const ARCHIVE_EXTS = ['.zip', '.rar', '.7z', '.tar', '.tar.gz', '.tgz']

const props = defineProps<{
  modelValue: boolean
  sourceDevice: Device | null
  files: DirectoryEntry[]
  currentPath: string
  portableDir: string
  devices: Device[]
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'started'): void
}>()

const fileTransferStore = useFileTransferStore()

const targetIds = ref<string[]>([])
const saveMode = ref<'same' | 'preset' | 'custom'>('same')
const usePortableSame = ref(true)
const presetDir = ref<'~desktop' | '~documents' | '~downloads'>('~desktop')
const customDir = ref('')
const overwrite = ref(true)
const preferP2p = ref(true)
const saveToLibrary = ref(false)
const postAction = ref<'none' | 'open_dir' | 'run' | 'run_admin' | 'extract'>('none')
const submitting = ref(false)

const selectedEntries = computed(() => props.files)
const fileEntries = computed(() => props.files.filter(f => !f.is_dir))
const dirEntries = computed(() => props.files.filter(f => f.is_dir))
const totalFileSize = computed(() => fileEntries.value.reduce((acc, f) => acc + (f.size || 0), 0))
const entryNamesTooltip = computed(() =>
  selectedEntries.value.map(e => (e.is_dir ? `[文件夹] ${e.name}` : e.name)).join('\n'),
)

const summaryCountsText = computed(() => {
  const parts: string[] = []
  if (fileEntries.value.length > 0) {
    parts.push(`${fileEntries.value.length} 个文件（${formatFileSize(totalFileSize.value)}）`)
  }
  if (dirEntries.value.length > 0) {
    parts.push(`${dirEntries.value.length} 个文件夹`)
  }
  return parts.join('、') || '未选择项目'
})

const isSingleArchive = computed(() => {
  if (fileEntries.value.length !== 1 || dirEntries.value.length > 0) return false
  const name = fileEntries.value[0].name.toLowerCase()
  return ARCHIVE_EXTS.some(ext => name.endsWith(ext))
})

const resolvedSaveDir = computed(() => {
  if (saveMode.value === 'same') {
    if (props.portableDir && usePortableSame.value) return props.portableDir
    return props.currentPath.trim()
  }
  if (saveMode.value === 'preset') return presetDir.value
  return customDir.value.trim()
})

function onDialogOpen() {
  saveMode.value = props.currentPath ? 'same' : 'preset'
  usePortableSame.value = Boolean(props.portableDir)
  customDir.value = props.portableDir || props.currentPath || ''
  overwrite.value = true
  preferP2p.value = true
  saveToLibrary.value = false
  postAction.value = 'none'
  targetIds.value = props.devices
    .filter(d => d.online && d.id !== props.sourceDevice?.id)
    .map(d => d.id)
}

async function handleSubmit() {
  if (!props.sourceDevice) return
  if (selectedEntries.value.length === 0) {
    ElMessage.warning('请选择至少一个文件或文件夹')
    return
  }
  if (targetIds.value.length === 0) {
    ElMessage.warning('请选择至少一台目标设备')
    return
  }
  if (!resolvedSaveDir.value) {
    ElMessage.warning('请指定目标保存路径')
    return
  }

  submitting.value = true
  try {
    const res = await fileTransferStore.startDeviceCopyTasks({
      source_device_id: props.sourceDevice.id,
      source_items: selectedEntries.value.map(e => ({ path: e.path, is_dir: Boolean(e.is_dir) })),
      target_device_ids: targetIds.value,
      save_dir: resolvedSaveDir.value,
      overwrite: overwrite.value,
      save_to_library: saveToLibrary.value,
      prefer_p2p: preferP2p.value,
      post_action: dirEntries.value.length > 0 ? 'none' : postAction.value,
    })
    const failedCount = (res.tasks || []).filter(t => t.stage === 'failed').length
    const okCount = (res.tasks || []).length - failedCount
    const p2pCount = (res.tasks || []).filter(t => t.transport === 'p2p_direct').length
    if (okCount > 0) {
      const hint = p2pCount > 0 ? '（已启用局域网 P2P 直连加速）' : ''
      ElMessage.success(`已发起 ${okCount} 项跨设备复制${hint}，进度见右侧任务面板`)
      emit('started')
      emit('update:modelValue', false)
    } else {
      ElMessage.error(res.tasks?.[0]?.error || '发起复制失败')
    }
  } catch (e: any) {
    ElMessage.error(extractApiErrorMessage(e, '发起跨设备复制失败'))
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped lang="scss">
.copy-summary {
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--bg-muted);
  border: 1px solid var(--border-color);
  margin-bottom: 14px;
  font-size: 13px;
}

.summary-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  color: var(--text-primary);
}

.summary-label {
  color: var(--text-secondary);
}

.summary-sep {
  margin: 0 4px;
  color: var(--text-muted);
}

.summary-files {
  margin-top: 4px;
  color: var(--text-secondary);
  font-size: 12px;
  word-break: break-all;
}

.summary-tip {
  margin-top: 6px;
  font-size: 12px;
  color: var(--text-secondary);
}

.copy-form {
  :deep(.el-form-item) {
    margin-bottom: 14px;
  }
}

.save-dir-block {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.path-preview {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  border-radius: 6px;
  background: var(--bg-muted);
  font-size: 12px;

  code {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    color: var(--text-primary);
    word-break: break-all;
  }
}

.path-line {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.options-col {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
</style>

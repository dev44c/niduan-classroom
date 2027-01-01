<template>
  <div
    class="file-uploader"
    :class="{ dragging, 'has-file': hasAny, uploading, disabled }"
    @dragover.prevent="handleDragOver"
    @dragleave="handleDragLeave"
    @drop.prevent="handleDrop"
    @click="triggerInput"
  >
    <input
      ref="inputRef"
      type="file"
      :accept="accept"
      :multiple="multiple"
      style="display: none"
      @change="handleSelect"
    />

    <template v-if="!hasAny">
      <el-icon :size="48" class="upload-icon"><Upload /></el-icon>
      <div class="upload-tip">
        {{ multiple ? '拖拽文件到此处，或点击选择（可多选）' : '拖拽文件到此处，或点击选择' }}
      </div>
      <div v-if="maxSize > 0" class="upload-hint">单文件最大支持 {{ maxSizeText }}</div>
      <div v-else class="upload-hint">无大小限制</div>
    </template>

    <template v-else>
      <!-- 多文件：列表 + 添加更多 -->
      <div v-if="multiple" class="file-list">
        <!-- 工具条：搜索定位（文件较多时）+ 一键清空 -->
        <div
          v-if="!uploading && !disabled"
          class="file-list-toolbar"
          @click.stop
        >
          <el-input
            v-if="searchable"
            v-model="fileQuery"
            size="small"
            placeholder="输入文件名快速定位"
            clearable
            class="file-search"
          >
            <template #prefix><el-icon><Search /></el-icon></template>
          </el-input>
          <span class="toolbar-spacer" />
          <el-button
            text
            type="danger"
            size="small"
            class="clear-all-btn"
            @click.stop="clearAll"
          >
            <el-icon><Delete /></el-icon>
            清空
          </el-button>
        </div>

        <div class="file-rows">
          <template v-for="row in visibleRows" :key="row.key">
            <div class="file-preview file-preview-row">
              <el-icon :size="24" class="file-icon"><Document /></el-icon>
              <div class="file-info">
                <div class="filename" :title="row.name">
                  {{ row.name }}
                  <el-tag v-if="row.kind === 'pick'" size="small" type="success" effect="plain" class="pick-tag">文件库</el-tag>
                </div>
                <div class="filesize">{{ prettyBytes(row.size) }}{{ row.kind === 'pick' ? ' · 无需上传' : '' }}</div>
              </div>
              <el-button
                v-if="!uploading && !disabled"
                text
                type="danger"
                class="clear-btn"
                @click.stop="removeRow(row)"
              >
                <el-icon><Close /></el-icon>
              </el-button>
            </div>
          </template>
          <div v-if="hasQuery && visibleRows.length === 0" class="file-rows-empty">
            没有匹配“{{ fileQuery }}”的文件
          </div>
        </div>
        <div
          v-if="!uploading && !disabled && !hasQuery"
          class="add-more"
          @click.stop="triggerInput"
        >
          <el-icon><Plus /></el-icon>
          <span>添加更多文件</span>
        </div>
        <div class="file-list-summary">
          <span v-if="hasQuery">匹配 {{ visibleRows.length }} / {{ allRows.length }} 个文件</span>
          <span v-else>
            共 {{ allRows.length }} 个文件 · {{ prettyBytes(totalSize) }}<template v-if="pickedItems.length > 0">（含文件库 {{ pickedItems.length }} 个，无需上传）</template>
          </span>
        </div>
      </div>

      <!-- 单文件：保持原样 -->
      <div v-else class="file-preview">
        <el-icon :size="32" class="file-icon"><Document /></el-icon>
        <div class="file-info">
          <div class="filename" :title="files[0].name">{{ files[0].name }}</div>
          <div class="filesize">{{ prettyBytes(files[0].size) }}</div>
        </div>
        <el-button
          v-if="!uploading && !disabled"
          text
          type="danger"
          class="clear-btn"
          @click.stop="clearAll"
        >
          <el-icon><Close /></el-icon>
        </el-button>
      </div>

      <UiProgressBar
        v-if="uploading"
        :value="progress"
        :indeterminate="progress <= 0"
        :tone="progress >= 100 ? 'good' : 'brand'"
        :stroke-width="6"
        show-text
        class="upload-progress"
      />
      <div v-if="uploading && uploadStatsText" class="upload-stats">
        {{ uploadStatsText }}
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import { ElMessage } from 'element-plus'
import { Upload, Document, Close, Plus, Search, Delete } from '@element-plus/icons-vue'
import { UiProgressBar } from '@/components/ui'

interface UploadStats {
  filename: string
  fileIndex: number
  fileTotal: number
  loaded: number
  total: number
  speedBps: number
  phase?: 'hashing' | 'uploading'
}

// 文件库填充的历史文件（服务器已有副本，随上传文件一起显示但无需上传）
interface PickedItem {
  id: string
  name: string
  size: number
}

interface Props {
  modelValue?: File | File[] | null
  accept?: string
  maxSize?: number // bytes, default 1GB; 0 or negative = unlimited
  uploading?: boolean
  progress?: number
  disabled?: boolean
  multiple?: boolean
  stats?: UploadStats | null
  picked?: PickedItem[]
}

const props = withDefaults(defineProps<Props>(), {
  modelValue: null,
  accept: '*/*',
  maxSize: 1024 * 1024 * 1024,
  uploading: false,
  progress: 0,
  disabled: false,
  multiple: false,
  stats: null,
  picked: () => [],
})

const emit = defineEmits<{
  (e: 'update:modelValue', value: File | File[] | null): void
  (e: 'remove-picked', id: string): void
  (e: 'clear-picked'): void
}>()

const inputRef = ref<HTMLInputElement | null>(null)
const dragging = ref(false)

// 多文件超过该数量时列表内滚动（不折叠），并提供搜索框快速定位
const searchThreshold = 6

const files = computed<File[]>(() => {
  const v = props.modelValue
  if (!v) return []
  if (Array.isArray(v)) return v
  return [v]
})

// 文件库填充项仅在多文件模式下并入列表显示
const pickedItems = computed<PickedItem[]>(() => (props.multiple ? props.picked : []))

// 上传文件 + 文件库填充统一成一份列表渲染；保留来源与原始下标供精确删除
interface ListRow {
  key: string
  name: string
  size: number
  kind: 'file' | 'pick'
  fileIdx: number
  pickId: string
}

const allRows = computed<ListRow[]>(() => [
  ...files.value.map((f, idx): ListRow => ({
    key: `f:${idx}`, name: f.name, size: f.size, kind: 'file', fileIdx: idx, pickId: '',
  })),
  ...pickedItems.value.map((p): ListRow => ({
    key: `p:${p.id}`, name: p.name, size: p.size, kind: 'pick', fileIdx: -1, pickId: p.id,
  })),
])

const hasAny = computed(() => allRows.value.length > 0)

// 文件列表搜索定位：文件较多（列表内滚动）时才提供搜索框
const fileQuery = ref('')
const searchable = computed(() => props.multiple && allRows.value.length > searchThreshold)
// 搜索框隐藏时忽略残留关键字，避免删到不可搜索数量后列表被旧关键字过滤且无从清空
const activeQuery = computed(() => (searchable.value ? fileQuery.value.trim() : ''))
const hasQuery = computed(() => activeQuery.value.length > 0)

const visibleRows = computed(() => {
  const q = activeQuery.value.toLowerCase()
  if (q) {
    return allRows.value.filter(r => r.name.toLowerCase().includes(q))
  }
  return allRows.value
})

const totalSize = computed(() => allRows.value.reduce((acc, r) => acc + r.size, 0))

const maxSizeText = computed(() => prettyBytes(props.maxSize))

const uploadStatsText = computed(() => {
  const s = props.stats
  if (!s) return ''
  const parts: string[] = []
  if (s.fileTotal > 1) parts.push(`第 ${s.fileIndex + 1}/${s.fileTotal} 个`)
  if (s.phase === 'hashing') {
    const pct = s.total > 0 ? Math.floor((s.loaded / s.total) * 100) : 0
    parts.push(`本地校验中 ${pct}%（命中可秒发）`)
    return parts.join(' · ')
  }
  if (s.total > 0) {
    parts.push(`${prettyBytes(s.loaded)} / ${prettyBytes(s.total)}`)
  } else if (s.loaded > 0) {
    parts.push(prettyBytes(s.loaded))
  }
  if (s.speedBps > 0) parts.push(`${prettyBytes(s.speedBps)}/s`)
  if (s.speedBps > 0 && s.total > s.loaded) {
    const eta = Math.round((s.total - s.loaded) / s.speedBps)
    if (eta < 600) parts.push(`剩余 ${formatEta(eta)}`)
  }
  return parts.join(' · ')
})

function formatEta(sec: number): string {
  if (sec < 60) return `${sec}s`
  const m = Math.floor(sec / 60)
  const s = sec % 60
  return s ? `${m}m${s}s` : `${m}m`
}

function prettyBytes(n: number): string {
  if (!Number.isFinite(n) || n < 0) return '-'
  const units = ['B', 'KB', 'MB', 'GB']
  let v = n
  let u = 0
  while (v >= 1024 && u < units.length - 1) {
    v = v / 1024
    u += 1
  }
  const digits = u === 0 ? 0 : 1
  return `${v.toFixed(digits)} ${units[u]}`
}

function triggerInput() {
  if (props.disabled || props.uploading) return
  inputRef.value?.click()
}

function handleDragOver() {
  if (props.disabled || props.uploading) return
  dragging.value = true
}

function handleDragLeave() {
  dragging.value = false
}

function handleDrop(e: DragEvent) {
  dragging.value = false
  if (props.disabled || props.uploading) return
  const dropped = Array.from(e.dataTransfer?.files || [])
  if (dropped.length === 0) return
  addFiles(dropped)
}

function handleSelect(e: Event) {
  const input = e.target as HTMLInputElement
  const picked = Array.from(input.files || [])
  if (picked.length > 0) addFiles(picked)
  input.value = '' // 允许再次选择同名文件
}

function addFiles(incoming: File[]) {
  const accepted: File[] = []
  for (const f of incoming) {
    if (props.maxSize > 0 && f.size > props.maxSize) {
      ElMessage.warning(`"${f.name}" 过大，单文件最大支持 ${maxSizeText.value}`)
      continue
    }
    accepted.push(f)
  }
  if (accepted.length === 0) return

  if (props.multiple) {
    // 追加到现有列表，按 name+size 去重
    const existing = files.value
    const seen = new Set(existing.map(f => `${f.name}:${f.size}`))
    const merged = [...existing]
    for (const f of accepted) {
      const key = `${f.name}:${f.size}`
      if (!seen.has(key)) {
        merged.push(f)
        seen.add(key)
      }
    }
    emit('update:modelValue', merged)
  } else {
    emit('update:modelValue', accepted[0])
  }
}

function removeAt(idx: number) {
  if (props.disabled || props.uploading) return
  if (props.multiple) {
    const next = files.value.slice()
    next.splice(idx, 1)
    emit('update:modelValue', next)
  } else {
    clearAll()
  }
}

function removeRow(row: ListRow) {
  if (props.disabled || props.uploading) return
  if (row.kind === 'file') {
    removeAt(row.fileIdx)
  } else {
    emit('remove-picked', row.pickId)
  }
}

function clearAll() {
  if (props.disabled || props.uploading) return
  fileQuery.value = ''
  emit('update:modelValue', props.multiple ? [] : null)
  if (props.multiple && pickedItems.value.length > 0) {
    emit('clear-picked')
  }
}
</script>

<style scoped lang="scss">
.file-uploader {
  border: 2px dashed var(--border-color);
  border-radius: 12px;
  padding: 32px 24px;
  text-align: center;
  cursor: pointer;
  transition: all 0.2s ease;
  background: var(--bg-panel);
  min-height: 160px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;

  &:hover:not(.disabled):not(.uploading) {
    border-color: var(--accent);
    background: rgba(var(--accent-rgb), 0.04);
  }

  &.dragging {
    border-color: var(--accent);
    background: rgba(var(--accent-rgb), 0.08);
    border-style: solid;
  }

  &.has-file {
    border-style: solid;
    border-color: var(--success);
    background: rgba(var(--success-rgb, 22, 163, 74), 0.04);
  }

  &.uploading {
    cursor: default;
    opacity: 0.8;
  }

  &.disabled {
    cursor: not-allowed;
    opacity: 0.5;
  }
}

.upload-icon {
  color: var(--text-muted);
}

.upload-tip {
  font-size: 15px;
  color: var(--text-primary);
  margin-top: 8px;
}

.upload-hint {
  font-size: 13px;
  color: var(--text-muted);
}

.file-preview {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  max-width: 400px;
  text-align: left;
}

.file-list {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 6px;
  align-items: stretch;
  text-align: left;

  .file-preview-row {
    max-width: 100%;
    padding: 6px 10px;
    background: var(--bg-muted, rgba(0, 0, 0, 0.02));
    border-radius: 6px;
  }
}

.file-list-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 2px;
}

.file-search {
  max-width: 260px;
}

.toolbar-spacer {
  flex: 1;
}

.clear-all-btn {
  flex-shrink: 0;
}

.file-rows {
  display: flex;
  flex-direction: column;
  gap: 6px;
  // 限制高度，文件很多时列表内滚动，避免把页面撑得过长
  max-height: 280px;
  overflow-y: auto;
  padding-right: 4px;
}

.file-rows-empty {
  padding: 16px 8px;
  text-align: center;
  color: var(--text-muted);
  font-size: 13px;
}

.file-list-summary {
  font-size: 12px;
  color: var(--text-muted);
  margin-top: 4px;
  text-align: right;
}

.add-more {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 8px;
  border: 1px dashed var(--border-color);
  border-radius: 6px;
  color: var(--text-secondary);
  font-size: 13px;
  cursor: pointer;

  &:hover {
    color: var(--accent);
    border-color: var(--accent);
  }
}

.file-icon {
  color: var(--accent);
  flex-shrink: 0;
}

.file-info {
  flex: 1;
  min-width: 0;
}

.filename {
  font-size: 15px;
  font-weight: 500;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.filesize {
  font-size: 13px;
  color: var(--text-muted);
  margin-top: 2px;
}

.pick-tag {
  margin-left: 6px;
  vertical-align: 1px;
}

.clear-btn {
  flex-shrink: 0;
}

.upload-progress {
  width: 100%;
  max-width: 400px;
  margin-top: 12px;
}

.upload-stats {
  width: 100%;
  max-width: 400px;
  margin-top: 4px;
  font-size: 12px;
  color: var(--text-muted);
  text-align: center;
}
</style>

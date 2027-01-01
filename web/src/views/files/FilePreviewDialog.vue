<template>
  <el-dialog
    v-model="visible"
    :title="filename"
    width="92%"
    top="3vh"
    destroy-on-close
    :close-on-click-modal="false"
    class="file-preview-dialog"
    :class="{ 'is-mobile': isMobile }"
    @opened="onOpened"
    @closed="onClosed"
  >
    <template #header>
      <div class="preview-header">
        <div class="preview-title">
          <span class="preview-filename">{{ filename }}</span>
          <el-tag size="small" :type="categoryTagType">{{ categoryLabel }}</el-tag>
          <span v-if="fileSize" class="preview-size">{{ formatFileSize(fileSize) }}</span>
        </div>
        <div class="preview-actions">
          <template v-if="category === 'text' && contentLoaded">
            <el-select v-model="encoding" size="small" style="width: 100px" @change="reDecodeContent">
              <el-option label="UTF-8" value="utf-8" />
              <el-option label="GBK" value="gbk" />
              <el-option label="GB2312" value="gb2312" />
              <el-option label="Big5" value="big5" />
              <el-option label="Shift-JIS" value="shift-jis" />
              <el-option label="ISO-8859-1" value="iso-8859-1" />
            </el-select>
            <el-button
              v-if="!isLocked && !isReadonly"
              size="small"
              type="primary"
              :loading="saving"
              :disabled="!dirty"
              @click="save"
            >
              保存
            </el-button>
            <el-button
              size="small"
              :type="editorReadonly ? 'warning' : 'default'"
              @click="toggleEditorReadonly"
              :disabled="isLocked || isReadonly"
            >
              {{ editorReadonly ? '编辑' : '只读' }}
            </el-button>
          </template>

          <!-- 缩放控制（图片/PDF） -->
          <template v-if="(category === 'image' || category === 'pdf') && contentLoaded">
            <el-button-group size="small">
              <el-button @click="zoomOut">-</el-button>
              <el-button @click="zoomReset">{{ Math.round(zoomLevel * 100) }}%</el-button>
              <el-button @click="zoomIn">+</el-button>
            </el-button-group>
          </template>

          <el-divider direction="vertical" v-if="contentLoaded" />

          <!-- 下载/删除快捷按钮 -->
          <el-button size="small" :icon="Download" @click="doDownload" :disabled="!contentLoaded">
            下载
          </el-button>
          <el-popconfirm title="确定删除此文件？" @confirm="doDelete">
            <template #reference>
              <el-button size="small" type="danger" :icon="Delete" :disabled="isLocked">
                删除
              </el-button>
            </template>
          </el-popconfirm>
        </div>
      </div>
    </template>

    <div v-loading="loadingContent" class="preview-body" element-loading-text="正在加载文件内容…">
      <div v-if="error" class="preview-error">
        <el-empty :description="error">
          <el-button @click="loadContent">重试</el-button>
        </el-empty>
      </div>

      <template v-else-if="contentLoaded">
        <!-- Text / Code -->
        <div v-if="category === 'text'" ref="editorContainerRef" class="editor-container" />

        <!-- Image -->
        <div v-else-if="category === 'image'" class="preview-media-wrap" @wheel.prevent="handleWheel">
          <img
            :src="dataUrl"
            :alt="filename"
            class="preview-image"
            :style="{ transform: `scale(${zoomLevel})` }"
          />
        </div>

        <!-- Video -->
        <div v-else-if="category === 'video'" class="preview-media-wrap">
          <video :src="dataUrl" controls autoplay class="preview-video">
            浏览器不支持播放此视频格式
          </video>
        </div>

        <!-- Audio -->
        <div v-else-if="category === 'audio'" class="preview-media-wrap preview-audio-wrap">
          <audio :src="dataUrl" controls autoplay class="preview-audio">
            浏览器不支持播放此音频格式
          </audio>
        </div>

        <!-- PDF -->
        <div v-else-if="category === 'pdf'" class="preview-pdf-wrap">
          <iframe :src="dataUrl" class="preview-pdf" :style="{ transform: `scale(${zoomLevel})`, transformOrigin: 'top left', width: `${100 / zoomLevel}%`, height: `${100 / zoomLevel}%` }" />
        </div>

        <!-- Unknown -->
        <div v-else class="preview-unsupported">
          <el-empty description="不支持预览此类型文件" />
        </div>
      </template>
    </div>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, computed, watch, nextTick, onBeforeUnmount } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Download, Delete } from '@element-plus/icons-vue'
import { useIsMobile } from '@/utils/responsive'
import { downloadRemoteFile, saveRemoteFile, deleteFiles, formatFileSize } from '@/api/filemanager'
import { getFileCategory, getMonacoLanguage, getMimeType, MAX_PREVIEW_SIZE } from '@/utils/fileTypes'
import { getMonaco } from '@/utils/monacoLoader'
import { createLatestRequest } from '@/utils/latestRequest'
import type { DirectoryEntry } from '@/api/filemanager'

const props = defineProps<{
  modelValue: boolean
  deviceId: string
  file: DirectoryEntry | null
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', val: boolean): void
  (e: 'saved'): void
  (e: 'deleted'): void
}>()

const isMobile = useIsMobile(900)

const visible = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})

const filename = computed(() => props.file?.name || '')
const fileSize = ref(0)
const category = computed(() => props.file ? getFileCategory(props.file.name) : 'unknown')
const isLocked = computed(() => props.file?.is_locked ?? false)
const isReadonly = computed(() => props.file?.is_readonly ?? false)

const categoryLabel = computed(() => {
  const map: Record<string, string> = {
    text: '文本', image: '图片', video: '视频', audio: '音频', pdf: 'PDF', unknown: '未知',
  }
  return map[category.value] || '未知'
})
const categoryTagType = computed(() => {
  const map: Record<string, string> = {
    text: '', image: 'success', video: 'warning', audio: 'info', pdf: 'danger', unknown: 'info',
  }
  return map[category.value] || 'info'
})

const loadingContent = ref(false)
const contentLoaded = ref(false)
const error = ref('')
const rawBytes = ref<Uint8Array | null>(null)
const rawBase64 = ref('')
const encoding = ref('utf-8')
const textContent = ref('')
const dataUrl = ref('')
const saving = ref(false)
const dirty = ref(false)
const editorReadonly = ref(true)
const zoomLevel = ref(1)
let editorCreating = false
let editorInstance: any = null
const editorContainerRef = ref<HTMLElement>()

// ===== Zoom =====
function zoomIn() { zoomLevel.value = Math.min(5, zoomLevel.value + 0.25) }
function zoomOut() { zoomLevel.value = Math.max(0.1, zoomLevel.value - 0.25) }
function zoomReset() { zoomLevel.value = 1 }
function handleWheel(e: WheelEvent) {
  if (e.deltaY < 0) zoomIn()
  else zoomOut()
}

// ===== Download / Delete =====
function doDownload() {
  if (!rawBase64.value || !props.file) return
  const bytes = base64ToBytes(rawBase64.value)
  const blob = new Blob([bytesToArrayBuffer(bytes)])
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = props.file.name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
  ElMessage.success('下载完成')
}

async function doDelete() {
  if (!props.file || !props.deviceId) return
  try {
    const res = await deleteFiles({ device_id: props.deviceId, paths: [props.file.path] })
    if (res.ok && res.success_count > 0) {
      ElMessage.success('删除成功')
      visible.value = false
      emit('deleted')
    } else {
      ElMessage.error(res.results?.[0]?.error || '删除失败')
    }
  } catch (e: any) {
    ElMessage.error(e.message || '删除失败')
  }
}

// ===== Content helpers =====
function base64ToBytes(b64: string): Uint8Array {
  const bin = atob(b64)
  const bytes = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
  return bytes
}

function bytesToArrayBuffer(bytes: Uint8Array): ArrayBuffer {
  const copy = new Uint8Array(bytes.byteLength)
  copy.set(bytes)
  return copy.buffer
}

function decodeText(bytes: Uint8Array, enc: string): string {
  try {
    const decoder = new TextDecoder(enc, { fatal: true })
    return decoder.decode(bytes)
  } catch {
    const decoder = new TextDecoder('utf-8', { fatal: false })
    return decoder.decode(bytes)
  }
}

function reDecodeContent() {
  if (!rawBytes.value) return
  textContent.value = decodeText(rawBytes.value, encoding.value)
  if (editorInstance) {
    editorInstance.setValue(textContent.value)
    dirty.value = false
  }
}

const contentGuard = createLatestRequest()

function revokeDataUrl() {
  if (dataUrl.value && dataUrl.value.startsWith('blob:')) {
    URL.revokeObjectURL(dataUrl.value)
  }
  dataUrl.value = ''
}

async function loadContent() {
  if (!props.file || !props.deviceId) {
    contentGuard.invalidate()
    loadingContent.value = false
    return
  }
  if (props.file.size > MAX_PREVIEW_SIZE) {
    contentGuard.invalidate()
    loadingContent.value = false
    error.value = `文件过大（${formatFileSize(props.file.size)}），暂不支持预览（最大 10MB）`
    return
  }

  const token = contentGuard.next()
  const targetFile = props.file
  const targetDeviceId = props.deviceId
  const targetCategory = category.value

  disposeEditor()
  revokeDataUrl()
  loadingContent.value = true
  error.value = ''
  contentLoaded.value = false

  // 文本预览：立刻在后台开始下载 Monaco chunk，与下面的网络请求并行，
  // 避免「先等文件下载完、再串行等编辑器 chunk」的双重等待。
  if (targetCategory === 'text') getMonaco().catch(() => {})

  try {
    const res = await downloadRemoteFile({ device_id: targetDeviceId, path: targetFile.path })
    if (!contentGuard.isCurrent(token)) return
    if (!res.ok || !res.content_base64) {
      error.value = res.error || '加载失败'
      return
    }

    fileSize.value = res.size || 0
    rawBase64.value = res.content_base64
    const bytes = base64ToBytes(res.content_base64)

    if (targetCategory === 'text') {
      rawBytes.value = bytes
      const tryUtf8 = (() => {
        try {
          new TextDecoder('utf-8', { fatal: true }).decode(bytes)
          return true
        } catch { return false }
      })()
      encoding.value = tryUtf8 ? 'utf-8' : 'gbk'
      textContent.value = decodeText(bytes, encoding.value)
      // 先渲染出编辑器容器，再创建 Monaco；加载遮罩保持到编辑器真正绘制完成，
      // 避免出现「转圈消失后编辑器区域仍空白一段时间」的假卡顿。
      contentLoaded.value = true
      await nextTick()
      if (!contentGuard.isCurrent(token)) return
      await initEditor(token)
    } else {
      const mime = getMimeType(targetFile.name)
      const blob = new Blob([bytesToArrayBuffer(bytes)], { type: mime })
      revokeDataUrl()
      dataUrl.value = URL.createObjectURL(blob)
      contentLoaded.value = true
    }
  } catch (e: any) {
    if (!contentGuard.isCurrent(token)) return
    error.value = e.message || '加载失败'
  } finally {
    if (contentGuard.isCurrent(token)) {
      loadingContent.value = false
    }
  }
}

function disposeEditor() {
  if (editorInstance) {
    editorInstance.dispose()
    editorInstance = null
  }
  editorCreating = false
}

async function initEditor(token: number) {
  if (!contentGuard.isCurrent(token) || editorCreating || editorInstance) return
  editorCreating = true

  try {
    const monaco = await getMonaco()
    if (!contentGuard.isCurrent(token) || !visible.value) return

    // 异步加载后容器可能还没就绪
    if (!editorContainerRef.value) {
      await nextTick()
      if (!contentGuard.isCurrent(token) || !visible.value || !editorContainerRef.value) return
    }

    const container = editorContainerRef.value

    editorInstance = monaco.editor.create(container, {
      value: textContent.value,
      language: getMonacoLanguage(filename.value),
      theme: 'vs-dark',
      readOnly: editorReadonly.value,
      // 预览器不需要缩略图：minimap 会在每次打开时对整篇内容额外渲染到 canvas，
      // 是打开变慢的主要来源之一，这里关闭。
      minimap: { enabled: false },
      fontSize: 14,
      wordWrap: 'on',
      automaticLayout: true,
      scrollBeyondLastLine: false,
      tabSize: 4,
      renderWhitespace: 'selection',
      bracketPairColorization: { enabled: true },
      smoothScrolling: true,
      cursorBlinking: 'smooth',
      cursorSmoothCaretAnimation: 'on',
      find: { addExtraSpaceOnTop: false },
      mouseWheelZoom: true,
    })

    editorInstance.onDidChangeModelContent(() => {
      dirty.value = true
    })
  } finally {
    if (contentGuard.isCurrent(token)) {
      editorCreating = false
    }
  }
}

function toggleEditorReadonly() {
  editorReadonly.value = !editorReadonly.value
  if (editorInstance) {
    editorInstance.updateOptions({ readOnly: editorReadonly.value })
  }
}

async function save() {
  if (!editorInstance || !props.file || !props.deviceId) return
  const content = editorInstance.getValue()
  const encoder = new TextEncoder()
  const bytes = encoder.encode(content)
  const b64 = bytesToBase64(bytes)

  saving.value = true
  try {
    const res = await saveRemoteFile({
      device_id: props.deviceId,
      path: props.file.path,
      content_base64: b64,
      expected_modified_at: props.file.modified_at,
    })
    if (res.ok) {
      ElMessage.success('保存成功')
      dirty.value = false
      emit('saved')
    } else if (res.error?.includes('modified externally')) {
      try {
        await ElMessageBox.confirm('文件已被外部修改，是否强制覆盖？', '冲突', { type: 'warning' })
        const res2 = await saveRemoteFile({
          device_id: props.deviceId,
          path: props.file.path,
          content_base64: b64,
        })
        if (res2.ok) {
          ElMessage.success('保存成功')
          dirty.value = false
          emit('saved')
        } else {
          ElMessage.error(res2.error || '保存失败')
        }
      } catch { /* cancelled */ }
    } else {
      ElMessage.error(res.error || '保存失败')
    }
  } catch (e: any) {
    ElMessage.error(e.message || '保存失败')
  } finally {
    saving.value = false
  }
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = ''
  for (let i = 0; i < bytes.length; i++) binary += String.fromCharCode(bytes[i])
  return btoa(binary)
}

function onOpened() {
  dirty.value = false
  editorReadonly.value = true
  zoomLevel.value = 1
  loadContent()
}

function onClosed() {
  contentGuard.invalidate()
  disposeEditor()
  revokeDataUrl()
  rawBytes.value = null
  rawBase64.value = ''
  textContent.value = ''
  error.value = ''
  contentLoaded.value = false
  loadingContent.value = false
  fileSize.value = 0
  zoomLevel.value = 1
}

onBeforeUnmount(() => {
  contentGuard.invalidate()
  disposeEditor()
  revokeDataUrl()
})

watch(visible, (val) => {
  if (!val) {
    contentGuard.invalidate()
    loadingContent.value = false
  }
})

watch(() => props.file, () => {
  dirty.value = false
})
</script>

<!-- 不能用 scoped：el-dialog teleport 到 body，scoped 选择器匹配不到 -->
<style lang="scss">
.file-preview-dialog {
  &.el-dialog {
    height: 94vh;
    display: flex;
    flex-direction: column;
    margin-top: 3vh !important;
  }

  .el-dialog__header {
    flex-shrink: 0;
  }

  .el-dialog__body {
    padding: 0;
    flex: 1;
    min-height: 0;
    overflow: hidden;
  }
}

@media (max-width: 900px) {
  .file-preview-dialog.el-dialog {
    height: 96vh;
    height: 96dvh;
    margin-top: 2vh !important;
    margin-top: 2dvh !important;
    margin-bottom: 0 !important;
  }
}
</style>

<style scoped lang="scss">
.preview-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  width: 100%;
  padding-right: 40px;
}

.preview-title {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;

  .preview-filename {
    font-weight: 600;
    font-size: 15px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    max-width: 400px;
  }

  .preview-size {
    color: var(--el-text-color-secondary);
    font-size: 13px;
  }
}

.preview-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.preview-body {
  height: 100%;
  display: flex;
  flex-direction: column;
}

.preview-error {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
}

.editor-container {
  flex: 1;
  min-height: 0;
  width: 100%;
}

.preview-media-wrap {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #1e1e1e;
  overflow: auto;
  padding: 20px;
}

.preview-image {
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
  border-radius: 4px;
  transition: transform 0.15s ease;
}

.preview-video {
  max-width: 100%;
  max-height: 100%;
  border-radius: 4px;
}

.preview-audio-wrap {
  background: var(--el-bg-color);
}

.preview-audio {
  width: 80%;
  max-width: 600px;
}

.preview-pdf-wrap {
  flex: 1;
  min-height: 0;
  overflow: auto;
  -webkit-overflow-scrolling: touch;
}

.preview-pdf {
  border: none;
  transition: transform 0.15s ease;
}

.preview-unsupported {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
}

@media (max-width: 900px) {
  .preview-header {
    flex-direction: column;
    align-items: stretch;
    gap: 8px;
    padding-right: 28px;
  }

  .preview-title {
    flex-wrap: wrap;
    gap: 6px;

    .preview-filename {
      max-width: 100%;
      flex: 1 1 auto;
      min-width: 0;
    }
  }

  .preview-actions {
    flex-wrap: wrap;
    gap: 6px;
  }

  .preview-media-wrap {
    padding: 10px;
  }

  .preview-image,
  .preview-video {
    max-width: 100%;
  }

  .preview-audio {
    width: 100%;
  }
}
</style>

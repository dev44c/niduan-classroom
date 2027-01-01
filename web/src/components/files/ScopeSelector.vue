<template>
  <el-collapse v-model="activeNames" class="scope-selector">
    <el-collapse-item name="scope">
      <template #title>
        <div class="collapse-title">
          <el-icon><Setting /></el-icon>
          <span>回收范围设置</span>
          <el-tag size="small" type="info" class="mode-tag">{{ modeLabel }}</el-tag>
        </div>
      </template>

      <div class="scope-content">
        <el-radio-group v-model="mode" class="mode-group" :disabled="disabled">
          <el-radio value="all">全量目录</el-radio>
          <el-radio value="extensions">按扩展名</el-radio>
          <el-radio value="single_file">单文件</el-radio>
          <el-radio value="glob">自定义规则</el-radio>
        </el-radio-group>

        <div v-if="mode === 'extensions'" class="scope-detail">
          <div class="detail-label">扩展名（点击选择或输入）</div>
          <el-select
            v-model="extensions"
            multiple
            filterable
            allow-create
            default-first-option
            placeholder="如 .docx, .pdf, .txt"
            :disabled="disabled"
            style="width: 100%"
          >
            <el-option-group label="常用">
              <el-option v-for="ext in commonExtensions" :key="ext" :value="ext" :label="ext" />
            </el-option-group>
          </el-select>
        </div>

        <div v-if="mode === 'single_file'" class="scope-detail">
          <div class="detail-label">文件相对路径</div>
          <el-input
            v-model="singlePath"
            placeholder="相对 homework_dir，如 answer.txt 或 sub/answer.txt"
            :disabled="disabled"
          />
        </div>

        <div v-if="mode === 'glob'" class="scope-detail">
          <div class="detail-label">包含规则（每行一个 glob 模式）</div>
          <el-input
            v-model="includeGlobs"
            type="textarea"
            :rows="2"
            placeholder="如 **/*.pdf&#10;**/*.docx"
            :disabled="disabled"
          />
          <div class="detail-label" style="margin-top: 12px">排除规则（每行一个 glob 模式）</div>
          <el-input
            v-model="excludeGlobs"
            type="textarea"
            :rows="2"
            placeholder="如 **/node_modules/**&#10;**/.git/**"
            :disabled="disabled"
          />
        </div>

        <div class="max-files-row">
          <span class="detail-label">最大文件数（可选）</span>
          <el-input-number
            v-model="maxFiles"
            :min="1"
            :max="5000"
            :disabled="disabled"
            controls-position="right"
            placeholder="不限"
          />
        </div>
      </div>
    </el-collapse-item>
  </el-collapse>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import { Setting } from '@element-plus/icons-vue'
import type { CollectScopeMode } from '@/api/files'

interface Props {
  mode: CollectScopeMode
  singlePath: string
  extensions: string
  includeGlobs: string
  excludeGlobs: string
  maxFiles: number | null
  disabled?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  disabled: false
})

const emit = defineEmits<{
  (e: 'update:mode', value: CollectScopeMode): void
  (e: 'update:singlePath', value: string): void
  (e: 'update:extensions', value: string): void
  (e: 'update:includeGlobs', value: string): void
  (e: 'update:excludeGlobs', value: string): void
  (e: 'update:maxFiles', value: number | null): void
}>()

const activeNames = ref<string[]>([])

const commonExtensions = ['.docx', '.doc', '.pdf', '.txt', '.xlsx', '.xls', '.pptx', '.ppt', '.zip', '.rar']

const mode = computed({
  get: () => props.mode,
  set: (val) => emit('update:mode', val)
})

const singlePath = computed({
  get: () => props.singlePath,
  set: (val) => emit('update:singlePath', val)
})

const extensions = computed({
  get: () => {
    const ext = props.extensions.trim()
    if (!ext) return []
    return ext.split(/[,;\s]+/).map(s => s.trim()).filter(Boolean).map(s => s.startsWith('.') ? s : `.${s}`)
  },
  set: (val: string[]) => emit('update:extensions', val.join(', '))
})

const includeGlobs = computed({
  get: () => props.includeGlobs,
  set: (val) => emit('update:includeGlobs', val)
})

const excludeGlobs = computed({
  get: () => props.excludeGlobs,
  set: (val) => emit('update:excludeGlobs', val)
})

const maxFiles = computed({
  get: () => props.maxFiles,
  set: (val) => emit('update:maxFiles', val)
})

const modeLabel = computed(() => {
  switch (props.mode) {
    case 'all': return '全量'
    case 'extensions': return '按扩展名'
    case 'single_file': return '单文件'
    case 'glob': return '自定义'
    default: return '全量'
  }
})
</script>

<style scoped lang="scss">
.scope-selector {
  border: none;

  :deep(.el-collapse-item__header) {
    background: transparent;
    border: 1px solid var(--border-color);
    border-radius: 8px;
    padding: 0 12px;
    height: 44px;
  }

  :deep(.el-collapse-item__wrap) {
    border: none;
  }

  :deep(.el-collapse-item__content) {
    padding: 16px 0 0;
  }
}

.collapse-title {
  display: flex;
  align-items: center;
  gap: 8px;

  .el-icon {
    color: var(--text-muted);
  }

  .mode-tag {
    margin-left: auto;
    margin-right: 8px;
  }
}

.scope-content {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.mode-group {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
}

.scope-detail {
  background: var(--bg-muted);
  border-radius: 8px;
  padding: 16px;
}

.detail-label {
  font-size: 13px;
  color: var(--text-muted);
  margin-bottom: 8px;
}

.max-files-row {
  display: flex;
  align-items: center;
  gap: 12px;

  .detail-label {
    margin-bottom: 0;
  }
}
</style>

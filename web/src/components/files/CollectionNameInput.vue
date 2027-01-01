<template>
  <div class="collection-name-input">
    <el-autocomplete
      v-model="inputValue"
      :fetch-suggestions="querySearch"
      :placeholder="placeholder"
      clearable
      :disabled="disabled"
      @select="handleSelect"
      @input="handleInput"
    >
      <template #prepend>
        <el-button :disabled="disabled" @click.stop="generateName" title="自动生成批次名">
          <el-icon><MagicStick /></el-icon>
        </el-button>
      </template>
      <template #default="{ item }">
        <div class="suggestion-item">
          <span class="name">{{ item.value }}</span>
          <el-tag v-if="item.existing" size="small" type="info" class="existing-tag">
            已有 {{ item.fileCount }} 份
          </el-tag>
          <el-tag v-else-if="item.recent" size="small" class="recent-tag">
            最近使用
          </el-tag>
        </div>
      </template>
    </el-autocomplete>
  </div>
</template>

<script setup lang="ts">
import { ref, watch, onMounted } from 'vue'
import { MagicStick } from '@element-plus/icons-vue'
import { useFileTransferStore } from '@/stores/fileTransfer'

interface Props {
  modelValue: string
  placeholder?: string
  disabled?: boolean
}

interface SuggestionItem {
  value: string
  existing?: boolean
  recent?: boolean
  fileCount?: number
}

const props = withDefaults(defineProps<Props>(), {
  placeholder: '输入批次名，如 2026-03-25-作业1',
  disabled: false
})

const emit = defineEmits<{
  (e: 'update:modelValue', value: string): void
}>()

const store = useFileTransferStore()
const inputValue = ref(props.modelValue)

watch(() => props.modelValue, (val) => {
  inputValue.value = val
})

function handleInput(val: string) {
  emit('update:modelValue', val)
}

function handleSelect(item: SuggestionItem) {
  emit('update:modelValue', item.value)
}

function generateName() {
  const name = store.generateCollectionName()
  inputValue.value = name
  emit('update:modelValue', name)
}

function querySearch(queryString: string, cb: (results: SuggestionItem[]) => void) {
  const results: SuggestionItem[] = []
  const query = queryString.toLowerCase().trim()

  // 添加已有批次（如果匹配）
  for (const col of store.collections) {
    if (!query || col.name.toLowerCase().includes(query)) {
      results.push({
        value: col.name,
        existing: true,
        fileCount: col.file_count
      })
    }
    if (results.length >= 5) break
  }

  // 添加最近使用（如果匹配且不重复）
  const existingNames = new Set(results.map(r => r.value))
  for (const name of store.recentCollectionNames) {
    if (existingNames.has(name)) continue
    if (!query || name.toLowerCase().includes(query)) {
      results.push({
        value: name,
        recent: true
      })
    }
    if (results.length >= 10) break
  }

  cb(results)
}

onMounted(() => {
  // 加载最近使用的批次名
  store.loadRecentCollections()
  // 加载已有批次列表（用于提示）
  if (store.collections.length === 0) {
    store.loadCollections().catch(() => {})
  }
})
</script>

<style scoped lang="scss">
.collection-name-input {
  :deep(.el-autocomplete) {
    width: 100%;
  }
}

.suggestion-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;

  .name {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .existing-tag,
  .recent-tag {
    flex-shrink: 0;
  }
}
</style>

<template>
  <el-popover v-model:visible="open" placement="bottom-start" :width="560" trigger="click">
    <template #reference>
      <el-input
        v-model="q" :placeholder="placeholder || '全局查找规则(所有作用域)'"
        clearable class="rgs-input"
      >
        <template #prefix><el-icon><Search /></el-icon></template>
      </el-input>
    </template>
    <div v-loading="loading" class="rgs-panel">
      <div class="rgs-count">{{ shown.length }} / {{ all.length }} 条规则</div>
      <el-scrollbar max-height="360px">
        <div
          v-for="e in shown" :key="e.kind + '-' + e.id"
          class="rgs-row" @click="onPick(e)"
        >
          <el-tag size="small">{{ e.kindLabel }}</el-tag>
          <code class="rgs-text">{{ e.text }}</code>
          <span class="rgs-scope">{{ e.scopeLabel }}</span>
          <el-tag size="small" :type="e.enabled ? 'success' : 'info'" effect="plain">
            {{ e.enabled ? '启用' : '禁用' }}
          </el-tag>
        </div>
        <el-empty v-if="!loading && !shown.length" description="没有匹配的规则" :image-size="50" />
      </el-scrollbar>
    </div>
  </el-popover>
</template>

<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { Search } from '@element-plus/icons-vue'
import { createLatestRequest } from '@/utils/latestRequest'

export interface RuleSearchEntry {
  id: number
  kind: string
  kindLabel: string
  layer: 'global' | 'group' | 'device'
  target_id: string
  text: string
  scopeLabel: string
  enabled: number
  note?: string
}

const props = defineProps<{
  fetchAll: () => Promise<RuleSearchEntry[]>
  placeholder?: string
}>()
const emit = defineEmits<{ (e: 'locate', entry: RuleSearchEntry): void }>()

const open = ref(false)
const q = ref('')
const all = ref<RuleSearchEntry[]>([])
const loading = ref(false)

const LAYER_ORDER: Record<string, number> = { global: 0, group: 1, device: 2 }

const fetchGuard = createLatestRequest()

watch(open, async (v) => {
  if (!v) {
    fetchGuard.invalidate()
    loading.value = false
    return
  }
  const token = fetchGuard.next()
  loading.value = true
  try {
    const rows = await props.fetchAll()
    if (!fetchGuard.isCurrent(token)) return
    all.value = rows.slice().sort((a, b) =>
      (LAYER_ORDER[a.layer] - LAYER_ORDER[b.layer])
      || a.kind.localeCompare(b.kind) || a.id - b.id)
  } catch {
    if (!fetchGuard.isCurrent(token)) return
    all.value = []
  } finally {
    if (fetchGuard.isCurrent(token)) loading.value = false
  }
})

const shown = computed(() => {
  const s = q.value.trim().toLowerCase()
  if (!s) return all.value
  return all.value.filter(e =>
    e.text.toLowerCase().includes(s)
    || (e.note || '').toLowerCase().includes(s)
    || e.scopeLabel.toLowerCase().includes(s))
})

function onPick(e: RuleSearchEntry) {
  open.value = false
  emit('locate', e)
}
</script>

<style scoped lang="scss">
.rgs-input { width: 240px; }
.rgs-count { font-size: 12px; color: var(--el-text-color-secondary); margin-bottom: 6px; }
.rgs-row {
  display: flex; align-items: center; gap: 8px;
  padding: 7px 8px; border-radius: 6px; cursor: pointer;
  &:hover { background: var(--el-fill-color-light); }
}
.rgs-text { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rgs-scope { font-size: 12px; color: var(--el-text-color-secondary); flex-shrink: 0; }
</style>

<template>
  <el-dialog
    :model-value="modelValue" :width="isMobile ? '92%' : '520px'"
    :title="isCross ? '其他层已有相同规则' : '已有相同规则'"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <el-alert
      :type="isCross ? 'warning' : 'error'" :closable="false" show-icon
      :title="isCross
        ? '同一继承链的其他作用域已有相同规则,再添加会形成冗余。点击卡片可跳转查看。'
        : '当前作用域已有完全相同的规则,无需重复添加。'"
      style="margin-bottom: 12px"
    />
    <div
      v-for="e in detail?.existing || []" :key="e.kind + '-' + e.id"
      class="dup-card" @click="emit('locate', e)"
    >
      <div class="dup-line1">
        <el-tag size="small">{{ kindLabel(e.kind) }}</el-tag>
        <code class="dup-text">{{ e.text }}</code>
        <el-tag size="small" :type="e.enabled ? 'success' : 'info'" effect="plain">
          {{ e.enabled ? '启用中' : '已禁用' }}
        </el-tag>
      </div>
      <div class="dup-line2">
        <span>{{ scopeLabel(e) }}</span>
        <span v-if="e.created_by">创建者: {{ e.created_by }}</span>
        <span v-if="e.note">备注: {{ e.note }}</span>
      </div>
    </div>
    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button
        v-if="!isCross && first && !first.enabled"
        type="warning" @click="emit('enable', first)"
      >直接启用它</el-button>
      <el-button
        v-if="!isCross && first" type="primary" @click="emit('locate', first)"
      >跳转到该规则</el-button>
      <el-button v-if="isCross" type="primary" @click="emit('force')">仍要添加</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useIsMobile } from '@/utils/responsive'
import type { DuplicateDetail, DuplicateEntry } from '@/utils/ruleDedup'

const props = defineProps<{
  modelValue: boolean
  detail: DuplicateDetail | null
  kindLabel: (kind: string) => string
  scopeLabel: (e: DuplicateEntry) => string
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'locate', entry: DuplicateEntry): void
  (e: 'force'): void
  (e: 'enable', entry: DuplicateEntry): void
}>()

const isMobile = useIsMobile(900)
const isCross = computed(() => props.detail?.code === 'cross_layer_duplicate')
const first = computed(() => props.detail?.existing?.[0] || null)
</script>

<style scoped lang="scss">
.dup-card {
  border: 1px solid var(--el-border-color);
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 8px;
  cursor: pointer;
  &:hover { border-color: var(--el-color-primary); background: var(--el-fill-color-light); }
}
.dup-line1 { display: flex; align-items: center; gap: 8px; }
.dup-text { font-weight: 600; word-break: break-all; }
.dup-line2 {
  margin-top: 4px; display: flex; gap: 14px; flex-wrap: wrap;
  font-size: 12px; color: var(--el-text-color-secondary);
}
</style>

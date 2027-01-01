<template>
  <el-dialog
    :model-value="modelValue"
    title="单独开关覆盖管理 · 一键恢复继承"
    width="660px"
    destroy-on-close
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <div class="ov-dialog-intro">
      以下分组或单台设备设置了独立的启停状态，当前<strong>不会随「全部设备」总开关变化</strong>。勾选条目可批量恢复为跟随上级，或一键全部恢复继承。
    </div>

    <div class="ov-dialog-toolbar">
      <UiSegmented v-model="layerFilter" size="sm" :options="filterOptions" />
      <span class="ov-count-hint">共 {{ filteredRows.length }} 项单独设置</span>
    </div>

    <el-table
      ref="tableRef"
      :data="filteredRows"
      size="small"
      max-height="360"
      empty-text="当前没有分组或设备设置单独开关，全部遵循继承规则"
      @selection-change="onSelectionChange"
    >
      <el-table-column type="selection" width="42" />
      <el-table-column label="层级" width="84">
        <template #default="{ row }">
          <span class="layer-chip" :class="`layer-${row.layer}`">
            {{ row.layer === 'group' ? '分组' : '单台设备' }}
          </span>
        </template>
      </el-table-column>
      <el-table-column label="名称" min-width="150" show-overflow-tooltip>
        <template #default="{ row }">
          <span class="target-name">{{ row.name }}</span>
          <span v-if="row.sub" class="target-sub">{{ row.sub }}</span>
        </template>
      </el-table-column>
      <el-table-column label="当前单独设置" min-width="160">
        <template #default="{ row }">
          <span class="state-chip" :class="`tone-${row.tone}`">{{ row.stateText }}</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="110" align="right">
        <template #default="{ row }">
          <el-button
            size="small"
            link
            type="primary"
            :disabled="busy"
            @click="resetSelected([row])"
          >
            恢复继承
          </el-button>
        </template>
      </el-table-column>
    </el-table>

    <template #footer>
      <div class="ov-footer">
        <el-button @click="emit('update:modelValue', false)">关闭</el-button>
        <div class="ov-footer-right">
          <UiButton
            :disabled="selected.length === 0 || busy"
            :loading="busy"
            @click="resetSelected(selected)"
          >
            恢复所选 ({{ selected.length }})
          </UiButton>
          <UiButton
            variant="primary"
            :disabled="rows.length === 0 || busy"
            :loading="busy"
            @click="resetAll"
          >
            全部一键恢复继承
          </UiButton>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessageBox } from 'element-plus'
import { UiButton, UiSegmented } from '@/components/ui'

export interface OverrideRow {
  layer: 'group' | 'device'
  target_id: string
  name: string
  sub?: string
  stateText: string
  tone: 'ok' | 'bad' | 'warn' | 'brand'
  updated_at?: string
}

const props = withDefaults(defineProps<{
  modelValue: boolean
  rows: OverrideRow[]
  busy?: boolean
}>(), {
  busy: false,
})

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'reset-targets', targets: Array<{ layer: 'group' | 'device'; target_id: string }>): void
  (e: 'reset-all', scope: 'all' | 'groups' | 'devices'): void
}>()

const layerFilter = ref<'all' | 'group' | 'device'>('all')
const selected = ref<OverrideRow[]>([])

const filterOptions = [
  { label: '全部', value: 'all' },
  { label: '仅分组', value: 'group' },
  { label: '仅设备', value: 'device' },
]

const filteredRows = computed(() => {
  if (layerFilter.value === 'all') return props.rows
  return props.rows.filter((r) => r.layer === layerFilter.value)
})

watch(() => props.modelValue, (open) => {
  if (open) {
    layerFilter.value = 'all'
    selected.value = []
  }
})

function onSelectionChange(list: OverrideRow[]) {
  selected.value = list
}

function resetSelected(items: OverrideRow[]) {
  if (!items.length) return
  emit(
    'reset-targets',
    items.map((i) => ({ layer: i.layer, target_id: i.target_id })),
  )
}

async function resetAll() {
  const scopeLabel =
    layerFilter.value === 'group' ? '所有分组' : layerFilter.value === 'device' ? '所有单台设备' : '全部分组与设备'
  try {
    await ElMessageBox.confirm(
      `确定将「${scopeLabel}」的单独开关全部清除，恢复为跟随上级继承吗？规则本身不会被删除。`,
      '全部恢复继承',
      { type: 'warning', confirmButtonText: '确认恢复', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  const scope = layerFilter.value === 'group' ? 'groups' : layerFilter.value === 'device' ? 'devices' : 'all'
  emit('reset-all', scope)
}
</script>

<style scoped lang="scss">
.ov-dialog-intro {
  font-size: 13px;
  color: var(--ink-600);
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  padding: 10px 12px;
  margin-bottom: 12px;
  line-height: 1.55;
}

.ov-dialog-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.ov-count-hint {
  font-size: 12px;
  color: var(--ink-400);
  font-variant-numeric: tabular-nums;
}

.layer-chip {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 6px;

  &.layer-group {
    color: var(--good);
    background: var(--good-soft);
  }
  &.layer-device {
    color: var(--warn);
    background: var(--warn-soft);
  }
}

.target-name {
  font-weight: 500;
  color: var(--ink-900);
}

.target-sub {
  margin-left: 6px;
  font-size: 11px;
  color: var(--ink-400);
}

.state-chip {
  font-size: 12px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;

  &.tone-ok {
    color: var(--good);
    background: var(--good-soft);
  }
  &.tone-bad {
    color: var(--bad);
    background: var(--bad-soft);
  }
  &.tone-warn {
    color: var(--warn);
    background: var(--warn-soft);
  }
  &.tone-brand {
    color: var(--brand);
    background: var(--brand-soft);
  }
}

.ov-footer {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.ov-footer-right {
  display: flex;
  align-items: center;
  gap: 8px;
}
</style>

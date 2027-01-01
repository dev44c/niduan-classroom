<template>
  <div class="override-bar" :class="{ 'is-bigscreen': isBigscreen }">
    <div class="override-bar-head">
      <div class="override-bar-identity">
        <div class="identity-row">
          <span class="scope-tag" :class="`layer-${layer}`">{{ layerLabel }}</span>
          <h2 class="scope-name">{{ scopeLabel }}</h2>
          <span v-if="inheritancePath" class="scope-chain">{{ inheritancePath }}</span>
        </div>
        <p v-if="summaryLine" class="scope-summary">{{ summaryLine }}</p>
      </div>

      <div class="override-bar-actions">
        <button
          v-if="layer === 'global' && overrideCount > 0"
          type="button"
          class="override-alert-pill"
          @click="emit('manage-overrides')"
        >
          <span class="dot" />
          另有 {{ overrideCount }} 项单独设置 · 恢复继承
        </button>

        <UiButton
          v-if="canPreview"
          size="sm"
          @click="emit('preview')"
        >
          {{ layer === 'device' ? '查看本机生效规则' : '查看设备生效规则' }}
        </UiButton>

        <UiButton
          v-if="showSync"
          size="sm"
          :loading="syncing"
          @click="emit('sync')"
        >
          通知同步
        </UiButton>
      </div>
    </div>

    <!-- 开关控制区 -->
    <div v-if="isBigscreen" class="bigscreen-notice">
      该设备已标记为教室大屏，自动豁免全部设备与分组级别的通用管控。
    </div>

    <div v-else class="switch-rows">
      <div v-for="sw in switches" :key="sw.key" class="switch-row">
        <div class="switch-info">
          <span class="switch-label">{{ sw.label }}</span>
          <span
            class="effective-pill"
            :class="sw.effectiveValue ? 'is-on' : 'is-off'"
          >
            {{ sw.effectiveValue ? '当前生效：已开启' : '当前生效：已停用' }}
            <template v-if="layer !== 'global'">
              · {{ sourceText(sw.effectiveSource, sw.overrideValue !== null) }}
            </template>
          </span>
          <span v-if="sw.hint" class="switch-hint">{{ sw.hint }}</span>
        </div>

        <div class="switch-control">
          <!-- 全局层：标准开关，不覆盖分组/设备的单独设置 -->
          <template v-if="layer === 'global'">
            <UiSwitch
              :model-value="Boolean(sw.effectiveValue)"
              :disabled="!canEdit || sw.disabled"
              @update:model-value="(val) => emit('change-switch', { key: sw.key, value: val })"
            />
          </template>

          <!-- 分组/设备层：清晰三态分段选择器（跟随上级 / 单独开启 / 单独停用） -->
          <template v-else>
            <UiSegmented
              size="sm"
              :model-value="triValue(sw.overrideValue)"
              :options="triOptions"
              @update:model-value="(v) => onTriChange(sw, String(v))"
            />
          </template>
        </div>
      </div>
    </div>

    <div v-if="ruleExplain" class="rule-explain">
      {{ ruleExplain }}
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { UiButton, UiSegmented, UiSwitch } from '@/components/ui'
import type { ControlLayer } from './ControlScopeSidebar.vue'

export interface ControlSwitchItem {
  key: string
  label: string
  hint?: string
  effectiveValue: boolean
  effectiveSource: 'global' | 'group' | 'device' | 'bigscreen'
  /** null means inherit from parent; boolean means explicit override on current layer */
  overrideValue: boolean | null
  disabled?: boolean
}

const props = withDefaults(defineProps<{
  layer: ControlLayer
  scopeLabel: string
  parentLabel?: string
  inheritancePath?: string
  summaryLine?: string
  ruleExplain?: string
  switches: ControlSwitchItem[]
  overrideCount?: number
  canEdit?: boolean
  canPreview?: boolean
  showSync?: boolean
  syncing?: boolean
  isBigscreen?: boolean
}>(), {
  parentLabel: '上级',
  inheritancePath: '',
  summaryLine: '',
  ruleExplain: '',
  overrideCount: 0,
  canEdit: true,
  canPreview: true,
  showSync: true,
  syncing: false,
  isBigscreen: false,
})

const emit = defineEmits<{
  (e: 'change-switch', payload: { key: string; value: boolean | null }): void
  (e: 'manage-overrides'): void
  (e: 'preview'): void
  (e: 'sync'): void
}>()

const layerLabel = computed(() => {
  if (props.layer === 'global') return '全部设备'
  if (props.layer === 'group') return '分组'
  return '单台设备'
})

const triOptions = computed(() => [
  { label: `跟随${props.parentLabel}`, value: 'inherit' },
  { label: '单独开启', value: 'on' },
  { label: '单独停用', value: 'off' },
])

function triValue(v: boolean | null): string {
  if (v === null || v === undefined) return 'inherit'
  return v ? 'on' : 'off'
}

function onTriChange(sw: ControlSwitchItem, next: string) {
  if (!props.canEdit || sw.disabled) return
  const mapped: boolean | null = next === 'inherit' ? null : next === 'on'
  if (mapped === sw.overrideValue) return
  emit('change-switch', { key: sw.key, value: mapped })
}

function sourceText(src: ControlSwitchItem['effectiveSource'], isOwn: boolean): string {
  if (isOwn) return props.layer === 'group' ? '本分组单独设置' : '本设备单独设置'
  if (src === 'group') return '跟随所属分组'
  if (src === 'global') return '跟随全部设备'
  if (src === 'bigscreen') return '大屏默认关闭'
  return '本机单独设置'
}
</script>

<style scoped lang="scss">
.override-bar {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 14px;
  box-shadow: var(--e1);
  padding: 14px 18px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.override-bar-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.override-bar-identity {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.identity-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.scope-tag {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 6px;

  &.layer-global {
    color: var(--brand);
    background: var(--brand-soft);
  }
  &.layer-group {
    color: var(--good);
    background: var(--good-soft);
  }
  &.layer-device {
    color: var(--warn);
    background: var(--warn-soft);
  }
}

.scope-name {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: var(--ink-900);
}

.scope-chain {
  font-size: 12px;
  color: var(--ink-400);
}

.scope-summary {
  margin: 0;
  font-size: 12px;
  color: var(--ink-500);
}

.override-bar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.override-alert-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 28px;
  padding: 0 11px;
  border-radius: 8px;
  border: 1px solid color-mix(in srgb, var(--warn) 40%, transparent);
  background: var(--warn-soft);
  color: var(--ink-900);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;

  .dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--warn);
  }

  &:hover {
    border-color: var(--warn);
  }
}

.switch-rows {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.switch-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 10px 12px;
  background: var(--surface-2);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
}

.switch-info {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
}

.switch-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-900);
}

.effective-pill {
  font-size: 12px;
  font-weight: 600;
  padding: 2px 9px;
  border-radius: 999px;

  &.is-on {
    color: var(--good);
    background: var(--good-soft);
  }

  &.is-off {
    color: var(--ink-500);
    background: var(--surface);
    border: 1px solid var(--line);
  }
}

.switch-hint {
  font-size: 12px;
  color: var(--ink-400);
}

.switch-control {
  flex-shrink: 0;
}

.bigscreen-notice {
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--surface-2);
  border: 1px dashed var(--line);
  font-size: 12.5px;
  color: var(--ink-500);
}

.rule-explain {
  font-size: 12px;
  color: var(--ink-400);
  line-height: 1.5;
  padding-top: 2px;
}
</style>

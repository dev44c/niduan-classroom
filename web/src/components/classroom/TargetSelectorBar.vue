<template>
  <div class="tsb-bar">
    <div class="tsb-left">
      <el-popover
        v-model:visible="popoverVisible"
        placement="bottom-start"
        :width="popoverWidth"
        trigger="click"
        popper-class="tsb-popover"
      >
        <template #reference>
          <button
            type="button"
            class="tsb-trigger"
            :class="{ 'is-manual': mode === 'manual' }"
            :aria-label="mode === 'auto' ? '更改目标（当前自动模式）' : '更改目标（当前手动模式）'"
          >
            <el-icon class="tsb-icon" :size="15"><Aim /></el-icon>
            <span class="tsb-prefix">目标</span>
            <span class="tsb-sep">·</span>
            <template v-if="mode === 'auto'">
              <span class="tsb-val">{{ autoLabel }}</span>
              <span class="tsb-count">{{ autoCount }}</span>
            </template>
            <template v-else>
              <span class="tsb-val is-warn">手动指定</span>
            </template>
            <el-icon class="tsb-caret" :size="13"><ArrowDown /></el-icon>
          </button>
        </template>
        <el-form label-position="top" size="small">
          <div v-if="mode === 'auto'" class="tsb-popover-hint">
            <el-icon :size="14"><InfoFilled /></el-icon>
            <span>当前为<b>自动</b>模式；任意改动后将切换为<b>手动</b>。</span>
          </div>
          <el-form-item label="班级">
            <el-select
              :model-value="modelGroupIds"
              multiple
              filterable
              placeholder="按班级下发"
              style="width: 100%"
              @update:model-value="(v: number[]) => emit('update:groupIds', v)"
              @visible-change="(v: boolean) => v && groupsStore.refreshGroups()"
            >
              <el-option
                v-for="g in groupsStore.groupOptions"
                :key="g.value"
                :label="g.label"
                :value="g.value"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="设备（仅在线）">
            <el-select
              :model-value="modelDeviceIds"
              multiple
              filterable
              placeholder="按设备下发"
              style="width: 100%"
              @update:model-value="(v: string[]) => emit('update:deviceIds', v)"
            >
              <DeviceOptions :devices="onlineDevices">
                <template #default="{ device }">
                  <el-option
                    :label="deviceDisplayName(device)"
                    :value="device.id"
                  />
                </template>
              </DeviceOptions>
            </el-select>
          </el-form-item>
          <div class="tsb-quick">
            <el-button size="small" @click="selectAllOnline">全选在线</el-button>
            <el-tooltip
              :content="devicesStore.checkinSessionActive ? '只选择已签到的学生' : '尚未发起签到'"
              placement="top"
            >
              <span>
                <el-button
                  size="small"
                  :disabled="!devicesStore.checkinSessionActive"
                  @click="selectCheckedIn"
                >仅签到</el-button>
              </span>
            </el-tooltip>
            <el-button size="small" @click="clearAll">清空</el-button>
            <el-button
              v-if="mode === 'manual'"
              size="small"
              type="primary"
              :icon="RefreshLeft"
              @click="emit('reset-auto')"
            >重置自动</el-button>
            <el-button size="small" :icon="Refresh" :loading="loading" @click="emit('refresh')">刷新</el-button>
          </div>
        </el-form>
      </el-popover>

      <span v-if="mode === 'auto'" class="tsb-hint">{{ autoHint }}</span>

      <!-- 手动模式：显示具体班级/设备 tag + 重置按钮 -->
      <template v-else>
        <el-tag
          v-for="g in selectedGroups"
          :key="`g-${g.value}`"
          type="info"
          effect="plain"
          closable
          @close="removeGroup(g.value as number)"
        >{{ g.label }}</el-tag>
        <el-tag
          v-if="modelDeviceIds.length > 0"
          type="info"
          effect="plain"
          closable
          @close="emit('update:deviceIds', [])"
        >设备 × {{ modelDeviceIds.length }}</el-tag>
        <el-tag
          v-if="totalCount === 0"
          type="warning"
          size="small"
          effect="plain"
        >无目标 → 发起时下发给全部设备</el-tag>
        <el-button
          size="small"
          link
          type="primary"
          :icon="RefreshLeft"
          @click="emit('reset-auto')"
        >重置自动</el-button>
      </template>
    </div>

    <div class="tsb-right">
      <el-button
        v-if="showNewActivity"
        size="default"
        :icon="Plus"
        @click="emit('new-activity')"
      >
        新建 / 切换活动
      </el-button>
      <el-button size="default" :icon="Clock" @click="emit('show-history')">
        历史会话<span v-if="(historyCount || 0) > 0" class="tsb-hist-count">{{ historyCount }}</span>
      </el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  Aim, ArrowDown, Refresh, RefreshLeft, Clock, InfoFilled, Plus,
} from '@element-plus/icons-vue'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'
import { useGroupsStore } from '@/stores/groups'
import { useIsMobile } from '@/utils/responsive'
import DeviceOptions from '@/components/common/DeviceOptions.vue'

const props = defineProps<{
  modelGroupIds: number[]
  modelDeviceIds: string[]
  mode: 'auto' | 'manual'
  autoKind: 'checkin' | 'online' | 'empty'
  checkinCount: number
  onlineCount: number
  loading?: boolean
  historyCount?: number
  showNewActivity?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:groupIds', v: number[]): void
  (e: 'update:deviceIds', v: string[]): void
  (e: 'refresh'): void
  (e: 'show-history'): void
  (e: 'new-activity'): void
  (e: 'reset-auto'): void
}>()

const devicesStore = useDevicesStore()
const groupsStore = useGroupsStore()
const isMobile = useIsMobile(768)

const popoverVisible = ref(false)
const popoverWidth = computed(() => (isMobile.value ? Math.min(window.innerWidth - 32, 360) : 440))

const onlineDevices = computed(() => devicesStore.devices.filter(d => d.online))

const selectedGroups = computed(() => {
  const set = new Set(props.modelGroupIds)
  return groupsStore.groupOptions.filter(g => set.has(g.value as number))
})

const totalCount = computed(() => props.modelGroupIds.length + props.modelDeviceIds.length)

const autoLabel = computed(() => {
  if (props.autoKind === 'checkin') return '自动·已签到'
  if (props.autoKind === 'online') return '自动·在线设备'
  return '自动·待签到'
})

const autoCount = computed(() => {
  if (props.autoKind === 'checkin') return `${props.checkinCount} 人`
  if (props.autoKind === 'online') return `${props.onlineCount} 台`
  return '0'
})

const autoHint = computed(() => {
  if (props.autoKind === 'checkin') return '随课堂签到实时同步'
  if (props.autoKind === 'online') return '尚未签到，默认下发至在线设备'
  return '暂无在线设备，发起时将下发全部设备'
})

function removeGroup(id: number) {
  emit('update:groupIds', props.modelGroupIds.filter(x => x !== id))
}

function selectAllOnline() {
  emit('update:deviceIds', devicesStore.commandTargetIds(onlineDevices.value))
}

function selectCheckedIn() {
  const idSet = devicesStore.checkedInDeviceIdSet
  const ids = devicesStore.commandTargetIds(devicesStore.devices.filter(d => idSet.has(d.id)))
  emit('update:deviceIds', ids)
}

function clearAll() {
  emit('update:groupIds', [])
  emit('update:deviceIds', [])
}
</script>

<style scoped>
.tsb-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  margin-bottom: 14px;
  flex-wrap: wrap;
}

.tsb-left {
  flex: 1;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
}

.tsb-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  padding: 0 11px;
  border: 1px solid var(--line);
  background: var(--surface-2);
  color: var(--ink-700);
  border-radius: 8px;
  cursor: pointer;
  font: inherit;
  font-size: 13px;
  transition: border-color 0.15s, background-color 0.15s;
  touch-action: manipulation;
}

.tsb-trigger:hover {
  border-color: var(--brand);
  color: var(--ink-900);
}

.tsb-trigger.is-manual {
  border-color: color-mix(in srgb, var(--warn) 45%, var(--line));
}

.tsb-trigger:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 1px;
}

.tsb-icon {
  color: var(--brand);
  flex-shrink: 0;
}

.tsb-prefix {
  color: var(--ink-500);
}

.tsb-sep {
  color: var(--ink-300);
}

.tsb-val {
  font-weight: 600;
  color: var(--ink-900);
}

.tsb-val.is-warn {
  color: var(--warn);
}

.tsb-count {
  padding: 1px 7px;
  border-radius: 6px;
  background: var(--brand-soft);
  color: var(--brand-ink);
  font-size: 12px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.tsb-caret {
  color: var(--ink-400);
  margin-left: 2px;
}

.tsb-hint {
  font-size: 12px;
  color: var(--ink-400);
}

.tsb-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
  flex-wrap: wrap;
}

.tsb-hist-count {
  margin-left: 6px;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--surface-2);
  border: 1px solid var(--line);
  color: var(--ink-500);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  line-height: 18px;
}

.tsb-quick {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.tsb-popover-hint {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  margin-bottom: 10px;
  background: var(--surface-2);
  border-radius: 6px;
  font-size: 12px;
  color: var(--ink-600);
}

.tsb-popover-hint :deep(.el-icon) {
  color: var(--brand);
}

@media (pointer: coarse) {
  .tsb-trigger {
    min-height: 40px;
    padding: 0 12px;
  }
}
</style>

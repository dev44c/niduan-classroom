<template>
  <div class="target-picker">
    <div class="picker-toolbar">
      <el-input
        v-model="keyword"
        size="small"
        clearable
        placeholder="搜索设备名或 IP…"
        style="width: 190px"
      />
      <div class="picker-actions">
        <el-button size="small" @click="selectOnline">仅在线</el-button>
        <el-button size="small" @click="selectAll">全选</el-button>
        <el-button size="small" @click="selectNone">清空</el-button>
      </div>
      <span class="picker-summary">
        已选 <strong>{{ modelValue.length }}</strong> 台（在线 {{ selectedOnlineCount }} 台）
      </span>
    </div>

    <div class="picker-list" :style="{ maxHeight: maxHeight || '220px' }">
      <template v-if="filteredDevices.length === 0">
        <div class="picker-empty">没有符合条件的设备</div>
      </template>
      <template v-else>
        <div
          v-for="dev in filteredDevices"
          :key="dev.id"
          class="picker-item"
          :class="{ selected: isSelected(dev.id), offline: !dev.online }"
          @click="toggle(dev.id)"
        >
          <el-checkbox :model-value="isSelected(dev.id)" @click.stop @change="toggle(dev.id)" />
          <span class="dev-name" :title="deviceDisplayName(dev)">{{ deviceDisplayName(dev) }}</span>
          <span v-if="dev.ip" class="dev-ip">{{ dev.ip }}</span>
          <span v-if="excludeDeviceId && dev.id === excludeDeviceId" class="dev-tag is-source">当前源机</span>
          <span class="dev-status" :class="dev.online ? 'online' : 'offline'">
            {{ dev.online ? '在线' : '离线' }}
          </span>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { deviceDisplayName, type Device } from '@/api/devices'

const props = defineProps<{
  modelValue: string[]
  devices: Device[]
  excludeDeviceId?: string
  hideExcluded?: boolean
  maxHeight?: string
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: string[]): void
}>()

const keyword = ref('')

const candidateDevices = computed(() => {
  const list = props.hideExcluded && props.excludeDeviceId
    ? props.devices.filter(d => d.id !== props.excludeDeviceId)
    : props.devices
  // 在线排前面，再按名称排序
  return [...list].sort((a, b) => {
    if (Boolean(a.online) !== Boolean(b.online)) return a.online ? -1 : 1
    return deviceDisplayName(a).localeCompare(deviceDisplayName(b), 'zh-CN')
  })
})

const filteredDevices = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  if (!q) return candidateDevices.value
  return candidateDevices.value.filter(d => {
    const name = deviceDisplayName(d).toLowerCase()
    const ip = String(d.ip || '').toLowerCase()
    return name.includes(q) || ip.includes(q) || d.id.toLowerCase().includes(q)
  })
})

const selectedSet = computed(() => new Set(props.modelValue))

const selectedOnlineCount = computed(() => {
  const onlineSet = new Set(props.devices.filter(d => d.online).map(d => d.id))
  return props.modelValue.filter(id => onlineSet.has(id)).length
})

function isSelected(id: string): boolean {
  return selectedSet.value.has(id)
}

function toggle(id: string) {
  const next = new Set(props.modelValue)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  emit('update:modelValue', Array.from(next))
}

function selectOnline() {
  const ids = candidateDevices.value
    .filter(d => d.online && (!props.excludeDeviceId || d.id !== props.excludeDeviceId))
    .map(d => d.id)
  emit('update:modelValue', ids)
}

function selectAll() {
  const ids = candidateDevices.value
    .filter(d => !props.excludeDeviceId || d.id !== props.excludeDeviceId)
    .map(d => d.id)
  emit('update:modelValue', ids)
}

function selectNone() {
  emit('update:modelValue', [])
}
</script>

<style scoped lang="scss">
.target-picker {
  border: 1px solid var(--border-color);
  border-radius: 8px;
  background: var(--bg-panel);
  overflow: hidden;
}

.picker-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 8px 10px;
  border-bottom: 1px solid var(--border-color);
  background: var(--bg-muted);
}

.picker-actions {
  display: flex;
  gap: 4px;
}

.picker-summary {
  margin-left: auto;
  font-size: 12px;
  color: var(--text-secondary);

  strong {
    color: var(--text-primary);
  }
}

.picker-list {
  overflow-y: auto;
  padding: 6px;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
  gap: 4px;
}

.picker-empty {
  grid-column: 1 / -1;
  padding: 20px 0;
  text-align: center;
  font-size: 13px;
  color: var(--text-muted);
}

.picker-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 6px;
  cursor: pointer;
  border: 1px solid transparent;
  transition: background-color 0.12s ease;

  &:hover {
    background: var(--bg-muted);
  }

  &.selected {
    background: rgba(64, 158, 255, 0.12);
    border-color: rgba(64, 158, 255, 0.35);
  }

  &.offline {
    opacity: 0.72;
  }
}

.dev-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  color: var(--text-primary);
}

.dev-ip {
  font-size: 11px;
  color: var(--text-muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

.dev-tag.is-source {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
  background: rgba(230, 162, 60, 0.18);
  color: var(--warning);
}

.dev-status {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 10px;
  flex-shrink: 0;

  &.online {
    background: rgba(103, 194, 58, 0.16);
    color: var(--success);
  }

  &.offline {
    background: rgba(245, 108, 108, 0.16);
    color: var(--danger);
  }
}
</style>

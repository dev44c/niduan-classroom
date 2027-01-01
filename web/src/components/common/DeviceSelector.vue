<template>
  <el-popover
    placement="bottom-start"
    :width="popoverWidth"
    trigger="click"
  >
    <template #reference>
      <el-button type="primary" plain :size="compact ? 'small' : 'default'">
        <el-icon><Monitor /></el-icon>
        <span v-if="compact">已选 {{ selectedCount }}</span>
        <span v-else>已选 {{ selectedCount }} 台设备</span>
        <el-icon><ArrowDown /></el-icon>
      </el-button>
    </template>

    <div class="device-selector">
      <div class="selector-header">
        <el-button size="small" @click="devicesStore.selectAll">全选</el-button>
        <el-button size="small" @click="devicesStore.selectNone">取消</el-button>
        <el-button size="small" @click="devicesStore.selectOnline">仅在线</el-button>
        <el-tooltip
          :content="devicesStore.checkinSessionActive ? '只选择已签到的学生' : '尚未发起签到'"
          placement="top"
        >
          <span>
            <el-button
              size="small"
              :disabled="!devicesStore.checkinSessionActive"
              @click="devicesStore.selectCheckedIn"
            >
              仅签到
            </el-button>
          </span>
        </el-tooltip>
      </div>

      <el-divider style="margin: 10px 0" />

      <div class="device-list">
        <template v-if="grouped.bigscreens.length">
          <div class="group-hd">大屏</div>
          <div
            v-for="device in grouped.bigscreens"
            :key="device.id"
            class="device-item"
            :class="{ selected: isSelected(device.id) }"
            @click="devicesStore.toggleSelect(device.id)"
          >
            <el-checkbox :model-value="isSelected(device.id)" />
            <span class="device-name">{{ deviceDisplayName(device) }}</span>
            <span class="device-status" :class="device.online ? 'online' : 'offline'">
              {{ device.online ? '在线' : '离线' }}
            </span>
          </div>
          <el-divider style="margin: 6px 0" />
        </template>

        <div
          v-for="device in grouped.others"
          :key="device.id"
          class="device-item"
          :class="{ selected: isSelected(device.id) }"
          @click="devicesStore.toggleSelect(device.id)"
        >
          <el-checkbox :model-value="isSelected(device.id)" />
          <span class="device-name">{{ deviceDisplayName(device) }}</span>
          <span class="device-status" :class="device.online ? 'online' : 'offline'">
            {{ device.online ? '在线' : '离线' }}
          </span>
        </div>

        <el-empty v-if="devices.length === 0" description="暂无设备" />
      </div>
    </div>
  </el-popover>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'
import { partitionBigscreen } from '@/stores/deviceLayout'
import { Monitor, ArrowDown } from '@element-plus/icons-vue'

const props = defineProps<{ compact?: boolean }>()
const devicesStore = useDevicesStore()

const devices = computed(() => devicesStore.devices)
const grouped = computed(() => partitionBigscreen(devices.value))
const selectedCount = computed(() => devicesStore.selectedIds.length)
const compact = computed(() => Boolean(props.compact))
const popoverWidth = computed(() => (compact.value ? 280 : 320))

function isSelected(id: string) {
  return devicesStore.selectedIds.includes(id)
}
</script>

<style scoped lang="scss">
.device-selector {
  max-height: 400px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.selector-header {
  display: flex;
  gap: 8px;
}

.device-list {
  flex: 1;
  overflow-y: auto;
  max-height: 300px;
}

.group-hd {
  font-size: 12px;
  color: var(--text-muted);
  padding: 4px 10px 2px;
}

.device-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border-radius: 6px;
  cursor: pointer;

  &:hover {
    background: rgba(255, 255, 255, 0.05);
  }

  &.selected {
    background: rgba(76, 201, 240, 0.1);
  }
}

.device-name {
  flex: 1;
  color: var(--text-primary);
  font-size: 14px;
}

.device-status {
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 10px;

  &.online {
    background: #163b2c;
    color: var(--success);
  }

  &.offline {
    background: #3a1e1e;
    color: var(--danger);
  }
}
</style>

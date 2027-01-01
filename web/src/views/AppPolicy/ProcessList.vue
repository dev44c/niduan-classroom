<template>
  <div class="process-list-page">
    <UiCard>
      <UiToolbar class="proc-top-bar">
        <template #filters>
          <el-select
            v-model="selectedDeviceId"
            placeholder="选择在线设备查看实时进程"
            style="width: 260px"
            size="small"
            filterable
            clearable
          >
            <DeviceOptions :devices="onlineDevices">
              <template #default="{ device }">
                <el-option :label="deviceDisplayName(device)" :value="device.id">
                  <span>{{ deviceDisplayName(device) }}</span>
                  <span class="opt-ip">{{ device.ip }}</span>
                </el-option>
              </template>
            </DeviceOptions>
          </el-select>
          <UiButton variant="primary" size="sm" :disabled="!selectedDeviceId" @click="panelRef?.refresh()">
            刷新进程
          </UiButton>
        </template>
        <template #right>
          <DeviceSelector compact />
          <span class="hint">
            {{ isMobile ? '点击卡片「操作」可终止、加入黑/白名单或启用保护' : '右键进程可终止、加入黑/白名单或启用保护；同步操作作用于右侧已选设备' }}
          </span>
        </template>
      </UiToolbar>

      <!-- 进程表 + 右键菜单复用共享组件 ProcessPanel -->
      <ProcessPanel
        ref="panelRef"
        :device-id="selectedDeviceId"
        :sync-device-ids="devicesStore.selectedIds"
        variant="full"
      />
    </UiCard>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onActivated, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'
import DeviceSelector from '@/components/common/DeviceSelector.vue'
import DeviceOptions from '@/components/common/DeviceOptions.vue'
import ProcessPanel from '@/components/process/ProcessPanel.vue'
import { useIsMobile } from '@/utils/responsive'
import { UiButton, UiCard, UiToolbar } from '@/components/ui'

const route = useRoute()
const devicesStore = useDevicesStore()
const isMobile = useIsMobile(900)
const selectedDeviceId = ref('')
const panelRef = ref<InstanceType<typeof ProcessPanel> | null>(null)

const onlineDevices = computed(() => devicesStore.devices.filter((d) => d.online))

function applyDeviceQuery() {
  const deviceId = route.query.device as string
  if (deviceId && deviceId !== selectedDeviceId.value) {
    selectedDeviceId.value = deviceId
  }
}

let skipFirstActivate = true

onMounted(() => {
  devicesStore.fetchDevices().then(() => applyDeviceQuery())
})

onActivated(() => {
  if (skipFirstActivate) {
    skipFirstActivate = false
    return
  }
  devicesStore.refreshDevices()
  applyDeviceQuery()
})

watch(() => route.query.device, () => applyDeviceQuery())
</script>

<style scoped lang="scss">
.proc-top-bar {
  padding-bottom: 12px;
  border-bottom: 1px solid var(--line-soft);
}

.opt-ip {
  float: right;
  color: var(--ink-400);
  font-size: 12px;
}

.hint {
  color: var(--ink-400);
  font-size: 12px;
}

@media (max-width: 900px) {
  .process-list-page :deep(.el-select) {
    width: 100% !important;
    flex: 1;
    min-width: 0;
  }
}
</style>

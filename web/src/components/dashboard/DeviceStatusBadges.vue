<template>
  <div class="device-badges">
    <span v-if="device.lock_screen" class="device-badge lock" title="屏幕已锁定">&#x1F512;</span>
    <span v-if="device.input_lock" class="device-badge inputlock" title="键鼠已锁定">&#x2328;</span>
    <span v-if="device.desktop_lock" class="device-badge desktoplock" title="已锁定到桌面">&#x1F5A5;</span>
    <span v-if="device.hotkey_block" class="device-badge hotkeyblock" title="系统热键已屏蔽">&#x29B8;</span>
  </div>
</template>

<script setup lang="ts">
import type { Device } from '@/stores/devices'

defineProps<{ device: Pick<Device, 'id' | 'lock_screen' | 'input_lock' | 'desktop_lock' | 'hotkey_block'> }>()
</script>

<style scoped lang="scss">
.device-badges {
  position: absolute;
  top: 4px;
  right: 4px;
  display: flex;
  gap: 4px;
  z-index: 2;
  pointer-events: none;
}

.device-badge {
  pointer-events: auto;
  min-width: 20px;
  height: 20px;
  padding: 0 5px;
  border-radius: 10px;
  font-size: 11px;
  font-weight: 700;
  line-height: 20px;
  text-align: center;
  color: #fff;
  box-shadow: 0 2px 6px rgba(0, 0, 0, 0.35);
  transition: transform 0.15s, filter 0.15s;

  &:hover {
    transform: scale(1.12);
    filter: brightness(1.1);
  }

  &.lock { background: #6b7280; }
  &.inputlock { background: #8b5cf6; }
  &.desktoplock { background: #0ea5e9; }
  &.hotkeyblock { background: #f97316; }
}
</style>

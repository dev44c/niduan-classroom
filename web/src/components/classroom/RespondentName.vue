<template>
  <div class="resp-name" :class="{ 'is-muted': !checkedIn }">
    <div class="resp-line-1">
      <span class="resp-student">{{ displayPrimary }}</span>
      <el-tag
        v-if="showCheckinTag && !checkedIn"
        size="small"
        type="info"
        effect="plain"
        class="resp-tag"
      >未签到</el-tag>
    </div>
    <div v-if="showSecondary" class="resp-line-2">
      <span class="resp-device">{{ deviceName }}</span>
      <span v-if="deviceId && deviceId !== deviceName" class="resp-id">({{ deviceId }})</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    name?: string
    deviceName?: string
    deviceId?: string
    checkedIn?: boolean
    showCheckinTag?: boolean
  }>(),
  {
    name: '',
    deviceName: '',
    deviceId: '',
    checkedIn: false,
    showCheckinTag: true,
  },
)

const displayPrimary = computed(() =>
  props.name?.trim() ? props.name : props.deviceName || props.deviceId || '-',
)

const showSecondary = computed(() => {
  if (!props.name?.trim()) return false
  return !!(props.deviceName || props.deviceId)
})
</script>

<style scoped>
.resp-name {
  display: inline-flex;
  flex-direction: column;
  line-height: 1.25;
  min-width: 0;
}
.resp-line-1 {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: nowrap;
}
.resp-student {
  font-weight: 600;
  font-size: 13px;
  color: var(--el-text-color-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 12em;
}
.resp-line-2 {
  font-size: 11px;
  color: var(--el-text-color-secondary);
  margin-top: 1px;
  display: inline-flex;
  gap: 4px;
}
.resp-tag {
  margin-left: 2px;
}
.is-muted {
  opacity: 0.55;
}
.is-muted .resp-student {
  font-weight: 500;
}
</style>

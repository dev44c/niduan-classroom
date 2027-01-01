<template>
  <div class="broadcast-profile-controls">
    <span class="control-label">编码</span>
    <el-select
      data-test="profile-encoder"
      :model-value="modelValue.encoderMode"
      style="width: 130px"
      :disabled="running"
      @update:model-value="update('encoderMode', $event)"
    >
      <el-option label="自动" value="auto" />
      <el-option label="硬件 H.264" value="hardware" />
      <el-option label="兼容 (MJPEG)" value="software" />
    </el-select>

    <span class="control-label">分辨率</span>
    <el-select
      data-test="profile-resolution"
      :model-value="modelValue.resolution"
      style="width: 160px"
      :disabled="running"
      @update:model-value="update('resolution', $event)"
    >
      <el-option label="720p (1280x720)" value="720p" />
      <el-option label="1080p (1920x1080)" value="1080p" />
    </el-select>

    <span class="control-label">FPS</span>
    <el-input-number
      data-test="profile-fps"
      :model-value="modelValue.fps"
      :min="1"
      :max="60"
      :step="1"
      controls-position="right"
      style="width: 90px"
      @update:model-value="update('fps', $event)"
    />

    <span class="control-label">画质</span>
    <el-input-number
      data-test="profile-quality"
      :model-value="modelValue.quality"
      :min="20"
      :max="90"
      :step="5"
      controls-position="right"
      style="width: 90px"
      @update:model-value="update('quality', $event)"
    />

    <span class="control-label">学生端显示</span>
    <el-select
      data-test="profile-mode"
      :model-value="modelValue.mode"
      style="width: 110px"
      @update:model-value="updateMode"
    >
      <el-option label="全屏" value="fullscreen" />
      <el-option label="窗口" value="windowed" />
    </el-select>

    <el-checkbox
      v-if="modelValue.mode === 'fullscreen'"
      :model-value="modelValue.lockInput"
      :disabled="running"
      title="全屏投屏时锁定学生键鼠并隐藏指针；窗口模式维持学生可操作体验"
      @update:model-value="update('lockInput', $event)"
    >
      锁定输入
    </el-checkbox>
  </div>
</template>

<script setup lang="ts">
import { normalizeBroadcastProfile, type BroadcastDisplayMode, type BroadcastProfile } from '@/views/screenbroadcast.profile'

const props = defineProps<{
  modelValue: BroadcastProfile
  running: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: BroadcastProfile]
  'params-change': [value: BroadcastProfile]
  'mode-change': [value: BroadcastDisplayMode]
}>()

function update(key: keyof BroadcastProfile, value: unknown) {
  const next = normalizeBroadcastProfile({ ...props.modelValue, [key]: value })
  emit('update:modelValue', next)
  if (key === 'fps' || key === 'quality') emit('params-change', next)
}

function updateMode(value: unknown) {
  const next = normalizeBroadcastProfile({ ...props.modelValue, mode: value })
  emit('mode-change', next.mode)
  emit('update:modelValue', next)
}
</script>

<style scoped>
.broadcast-profile-controls { display: contents; }
</style>

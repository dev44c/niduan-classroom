<template>
  <el-checkbox-group
    class="dcl"
    :model-value="modelValue"
    @update:model-value="(v: any) => emit('update:modelValue', v as string[])"
  >
    <template v-if="parts.bigscreens.length">
      <div class="dcl-hd">大屏</div>
      <el-checkbox v-for="d in parts.bigscreens" :key="d.id" :value="d.id">
        {{ deviceDisplayName(d) }}
        <el-tag size="small" type="warning" style="margin-left: 4px">大屏</el-tag>
        <!-- online 为可选字段:undefined(调用方列表本就只含在线)不显示,仅显式 false 标离线 -->
        <el-tag v-if="d.online === false" size="small" type="info" style="margin-left: 4px">离线</el-tag>
      </el-checkbox>
      <el-divider class="dcl-sep" />
    </template>
    <el-checkbox v-for="d in parts.others" :key="d.id" :value="d.id">
      {{ deviceDisplayName(d) }}
      <el-tag size="small" :type="d.online ? 'success' : 'info'" style="margin-left: 4px">
        {{ d.online ? '在线' : '离线' }}
      </el-tag>
    </el-checkbox>
  </el-checkbox-group>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { partitionBigscreen } from '@/stores/deviceLayout'
import { deviceDisplayName } from '@/api/devices'

/**
 * 结构类型（非具名 Device）：`@/stores/devices` 与 `@/api/devices` 各自的 `Device`
 * 字段可选性不同（如 group_id: number|null vs number|undefined），实际调用方
 * 传入两者皆有；此组件只用到以下字段，用最小结构类型兼容两种形状。
 */
interface DeviceLike {
  id: string
  name?: string
  online?: boolean
  bound_student_name?: string
  is_bigscreen?: boolean
}

const props = defineProps<{ modelValue: string[]; devices: DeviceLike[] }>()
const emit = defineEmits<{ (e: 'update:modelValue', v: string[]): void }>()

const parts = computed(() => partitionBigscreen(props.devices))
</script>

<style scoped>
.dcl { display: flex; flex-wrap: wrap; align-items: center; }
/* 表头与分隔线占满整行,强制换行,让大屏组独立成块 */
.dcl-hd {
  flex: 0 0 100%;
  font-size: 12px;
  color: var(--text-secondary, var(--ink-400));
  margin: 2px 0;
}
.dcl-sep { flex: 0 0 100%; margin: 6px 0; }
.dcl :deep(.el-checkbox) { margin-right: 16px; margin-bottom: 4px; }
</style>

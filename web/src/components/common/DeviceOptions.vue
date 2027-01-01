<template>
  <!-- 有大屏:大屏组置顶 + 常规组(el-option-group 原生带表头+分隔线) -->
  <template v-if="parts.bigscreens.length">
    <el-option-group label="大屏">
      <template v-for="d in parts.bigscreens" :key="d?.id ?? d?.value ?? d?.device_id ?? ''"><slot :device="d" /></template>
    </el-option-group>
    <el-option-group label="设备">
      <template v-for="d in parts.others" :key="d?.id ?? d?.value ?? d?.device_id ?? ''"><slot :device="d" /></template>
    </el-option-group>
  </template>
  <!-- 无大屏:保持原样,裸 option 无分组 -->
  <template v-else>
    <template v-for="d in parts.others" :key="d?.id ?? d?.value ?? d?.device_id ?? ''"><slot :device="d" /></template>
  </template>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { partitionBigscreen } from '@/stores/deviceLayout'

// 已知局限:Element Plus 的 ElOptions vnode 收集器不递归自定义组件,包在本组件里的
// el-option 不进 states.optionValues,键盘 ↑/↓ 遍历顺序退化为注册顺序——设备列表
// 中途变化(新设备上线)后可能与视觉顺序不一致(高亮与回车选中始终一致,仅顺序错位)。
// 唯一修法需 import EP 内部 selectKey token,版本脆弱,故接受此限。
// 调用方注意::is-bigscreen 谓词请在 <script setup> 里定义为常量再传入,
// 内联箭头函数每次父渲染都换新身份,会击穿下面 parts 的 computed 缓存。

const props = defineProps<{
  devices: any[]
  isBigscreen?: (d: any) => boolean
}>()

const parts = computed(() =>
  partitionBigscreen(props.devices, props.isBigscreen ?? ((d: any) => !!d?.is_bigscreen)),
)
</script>

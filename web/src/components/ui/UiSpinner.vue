<template>
  <span class="ui-spinner" :style="spinnerStyle" aria-hidden="true" />
</template>

<script setup lang="ts">
import { computed, type CSSProperties } from 'vue'

const props = withDefaults(defineProps<{
  /** 直径：数字按 px，字符串原样透传（默认跟随字号 1em） */
  size?: number | string
  /** 圆环描边宽度（px），默认按直径自适应 */
  stroke?: number
  /** 自定义颜色，默认继承 currentColor */
  color?: string
}>(), {
  size: '1em',
})

const spinnerStyle = computed<CSSProperties>(() => {
  const style: CSSProperties = {}
  if (typeof props.size === 'number') {
    style.width = `${props.size}px`
    style.height = `${props.size}px`
    const borderW = props.stroke ?? Math.min(4, Math.max(2, Number((props.size * 0.11).toFixed(1))))
    style.borderWidth = `${borderW}px`
  } else {
    style.width = props.size
    style.height = props.size
    if (props.stroke) {
      style.borderWidth = `${props.stroke}px`
    }
  }
  if (props.color) {
    style.color = props.color
  }
  return style
})
</script>

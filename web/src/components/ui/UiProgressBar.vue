<template>
  <div
    class="ui-prog"
    :class="{ 'is-indeterminate': indeterminate, 'has-text-inside': textInside }"
    :style="rootStyle"
    role="progressbar"
    :aria-label="ariaLabel"
    :aria-valuemin="0"
    :aria-valuemax="100"
    :aria-valuenow="indeterminate ? undefined : roundedPercent"
  >
    <div class="ui-prog__track">
      <Transition name="ui-prog-fade" mode="out-in">
        <div v-if="indeterminate" key="sweep" class="ui-prog__sweep" />
        <div
          v-else
          key="bar"
          class="ui-prog__fill"
          :style="{ width: clampedPercent + '%' }"
        >
          <span
            v-if="showInsideText && clampedPercent >= 24"
            class="ui-prog__inside-text"
          >{{ displayText }}</span>
        </div>
      </Transition>
      <span
        v-if="!indeterminate && showInsideText && clampedPercent < 24"
        class="ui-prog__inside-text ui-prog__inside-text--outside"
      >{{ displayText }}</span>
    </div>
    <span v-if="showOutsideText" class="ui-prog__text">{{ displayText }}</span>
  </div>
</template>

<script setup lang="ts">
import { computed, type CSSProperties } from 'vue'
import { useSmoothValue } from '@/composables/useSmoothValue'

export type UiProgressTone = 'brand' | 'good' | 'warn' | 'bad' | 'muted'
export type UiProgressSize = 'xs' | 'sm' | 'md' | 'lg'

const TONE_COLOR_MAP: Record<UiProgressTone, string> = {
  brand: 'var(--brand)',
  good: 'var(--good)',
  warn: 'var(--warn)',
  bad: 'var(--bad)',
  muted: 'var(--ink-400)',
}

const SIZE_HEIGHT_MAP: Record<UiProgressSize, number> = {
  xs: 4,
  sm: 5,
  md: 6,
  lg: 8,
}

const props = withDefaults(defineProps<{
  /** 当前进度 0-100 */
  value?: number
  /** 语义色调（默认 brand 蓝色；可按场景切换 good/warn/bad/muted） */
  tone?: UiProgressTone
  /** 自定义颜色（CSS 颜色值或变量，优先级高于 tone；同时作用于确定态与流动光带） */
  color?: string
  /** 不定态 / 处理中：以柔和渐变光带循环扫过代替进度填充 */
  indeterminate?: boolean
  /** 预设高度：xs(4px) / sm(5px) / md(6px) / lg(8px) */
  size?: UiProgressSize
  /** 精确高度（px），优先级高于 size */
  strokeWidth?: number
  /** 是否显示进度文案（默认 false） */
  showText?: boolean
  /** 文案嵌入进度条内部（需足够高度，自动保底 14px） */
  textInside?: boolean
  /** 自定义文案格式化函数 */
  format?: (value: number) => string
  /** 是否启用 60fps rAF 指数平滑缓动（默认 true） */
  smooth?: boolean
  /** 无障碍标签 */
  ariaLabel?: string
}>(), {
  value: 0,
  tone: 'brand',
  indeterminate: false,
  size: 'md',
  showText: false,
  textInside: false,
  smooth: true,
})

const smoothed = useSmoothValue(() => props.value, {
  smooth: () => props.smooth && !props.indeterminate,
})

const clampedPercent = computed(() => Math.max(0, Math.min(100, smoothed.value)))
const roundedPercent = computed(() => Math.round(clampedPercent.value))

const resolvedHeight = computed(() => {
  const base = props.strokeWidth ?? SIZE_HEIGHT_MAP[props.size] ?? 6
  return props.textInside ? Math.max(14, base) : base
})

const resolvedColor = computed(() => props.color || TONE_COLOR_MAP[props.tone] || 'var(--brand)')

const rootStyle = computed<CSSProperties>(() => ({
  '--ui-prog-height': `${resolvedHeight.value}px`,
  '--ui-prog-color': resolvedColor.value,
} as CSSProperties))

const showInsideText = computed(() => props.textInside && (props.showText || Boolean(props.format) || props.textInside))
const showOutsideText = computed(() => !props.textInside && (props.showText || Boolean(props.format)) && !props.indeterminate)

const displayText = computed(() => {
  const pct = roundedPercent.value
  return props.format ? props.format(pct) : `${pct}%`
})
</script>

<style scoped lang="scss">
.ui-prog {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
}

.ui-prog__track {
  position: relative;
  flex: 1;
  min-width: 0;
  height: var(--ui-prog-height, 6px);
  border-radius: 999px;
  background: var(--ui-prog-track, color-mix(in srgb, var(--ink-400) 16%, transparent));
  overflow: hidden;
}

.ui-prog__fill {
  position: relative;
  height: 100%;
  border-radius: inherit;
  background: var(--ui-prog-color, var(--brand));
  display: flex;
  align-items: center;
  justify-content: flex-end;
  // 宽度由 rAF 平滑驱动，避免与 CSS width transition 双重缓动叠加；
  // 仅对颜色变化保留柔和过渡（例如传输中蓝 → 完成绿）。
  transition: background-color 0.25s ease;
  will-change: width;
}

.ui-prog__sweep {
  position: absolute;
  inset: 0;
  border-radius: inherit;
  overflow: hidden;

  &::after {
    content: '';
    position: absolute;
    top: 0;
    bottom: 0;
    left: 0;
    width: 42%;
    border-radius: inherit;
    background: linear-gradient(
      90deg,
      transparent 0%,
      var(--ui-prog-color, var(--brand)) 50%,
      transparent 100%
    );
    // 光带宽度 42%：从完全离开左边界（-100%）扫到完全离开右边界（240%）
    animation: ui-prog-sweep 1.6s ease-in-out infinite;
  }
}

.ui-prog__inside-text {
  padding: 0 6px;
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
  color: #fff;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
  user-select: none;

  &--outside {
    position: absolute;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--ink-700);
    pointer-events: none;
  }
}

.ui-prog__text {
  flex-shrink: 0;
  font-size: 12px;
  line-height: 1;
  color: var(--ink-500);
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.ui-prog-fade-enter-active,
.ui-prog-fade-leave-active {
  transition: opacity 0.25s ease;
}

.ui-prog-fade-enter-from,
.ui-prog-fade-leave-to {
  opacity: 0;
}

@keyframes ui-prog-sweep {
  from {
    transform: translateX(-100%);
  }
  to {
    transform: translateX(240%);
  }
}

@media (prefers-reduced-motion: reduce) {
  .ui-prog__sweep::after {
    animation-duration: 3.2s;
  }
}
</style>

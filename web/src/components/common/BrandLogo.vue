<script lang="ts">
let brandLogoSeq = 0
</script>

<script setup lang="ts">
withDefaults(
  defineProps<{
    size?: number
  }>(),
  {
    size: 32,
  },
)

const id = `ndsv-${++brandLogoSeq}`
</script>

<template>
  <svg
    :width="size"
    :height="size"
    viewBox="0 0 64 64"
    fill="none"
    xmlns="http://www.w3.org/2000/svg"
    aria-hidden="true"
  >
    <defs>
      <linearGradient :id="`${id}-back`" x1="20" y1="4" x2="60" y2="42" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stop-color="#C7D7FF" />
        <stop offset="100%" stop-color="#6B89EC" />
      </linearGradient>
      <linearGradient :id="`${id}-back-rim`" x1="20" y1="4" x2="20" y2="38" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.72" />
        <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0.08" />
      </linearGradient>
      <linearGradient :id="`${id}-depth`" x1="4" y1="16" x2="52" y2="56" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stop-color="#3E94EC" />
        <stop offset="100%" stop-color="#134BA0" />
      </linearGradient>
      <linearGradient :id="`${id}-frame`" x1="4" y1="12" x2="50" y2="52" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stop-color="#87DAFF" />
        <stop offset="52%" stop-color="#3696EE" />
        <stop offset="100%" stop-color="#1A69CE" />
      </linearGradient>
      <linearGradient :id="`${id}-screen`" x1="8.5" y1="16.5" x2="46.5" y2="48.5" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stop-color="#2D93E8" />
        <stop offset="100%" stop-color="#114DA8" />
      </linearGradient>
      <linearGradient :id="`${id}-gloss`" x1="28" y1="12" x2="28" y2="34" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.58" />
        <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0" />
      </linearGradient>
      <linearGradient :id="`${id}-glyph`" x1="16" y1="20" x2="39" y2="45" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stop-color="#FFFFFF" />
        <stop offset="100%" stop-color="#DAF3FF" />
      </linearGradient>
      <linearGradient :id="`${id}-mint`" x1="40" y1="36" x2="60" y2="59" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stop-color="#9BF5E5" />
        <stop offset="55%" stop-color="#32C7B6" />
        <stop offset="100%" stop-color="#138E85" />
      </linearGradient>
      <filter
        :id="`${id}-sh-main`"
        x="0"
        y="9"
        width="60"
        height="53"
        filterUnits="userSpaceOnUse"
        color-interpolation-filters="sRGB"
      >
        <feDropShadow dx="0" dy="2.5" stdDeviation="2.2" flood-color="#0A1930" flood-opacity="0.28" />
      </filter>
      <filter
        :id="`${id}-sh-badge`"
        x="35"
        y="34"
        width="29"
        height="29"
        filterUnits="userSpaceOnUse"
        color-interpolation-filters="sRGB"
      >
        <feDropShadow dx="0" dy="2" stdDeviation="1.8" flood-color="#05080D" flood-opacity="0.34" />
      </filter>
    </defs>

    <rect x="21" y="5" width="38" height="32" rx="9.5" :fill="`url(#${id}-back)`" />
    <rect x="21.75" y="5.75" width="36.5" height="30.5" rx="8.75" :stroke="`url(#${id}-back-rim)`" stroke-width="1.5" />

    <g :filter="`url(#${id}-sh-main)`">
      <rect x="4" y="17" width="48" height="38" rx="11" :fill="`url(#${id}-depth)`" />
      <rect x="4" y="13.5" width="48" height="38" rx="11" :fill="`url(#${id}-frame)`" />
    </g>
    <rect x="4.75" y="14.25" width="46.5" height="36.5" rx="10.25" :stroke="`url(#${id}-gloss)`" stroke-width="1.5" />
    <rect x="8.5" y="18" width="39" height="29" rx="7" :fill="`url(#${id}-screen)`" />

    <path
      d="M16.5 40.5V24.5C16.5 23.25 17.5 22.25 18.75 22.25H20.4C21.2 22.25 21.95 22.65 22.4 23.3L32.8 35.8V24.5C32.8 23.25 33.8 22.25 35.05 22.25H36.75C38 22.25 39 23.25 39 24.5V40.5C39 41.75 38 42.75 36.75 42.75H35.1C34.3 42.75 33.55 42.35 33.1 41.7L22.7 29.2V40.5C22.7 41.75 21.7 42.75 20.45 42.75H18.75C17.5 42.75 16.5 41.75 16.5 40.5Z"
      :fill="`url(#${id}-glyph)`"
    />

    <g :filter="`url(#${id}-sh-badge)`">
      <circle cx="50" cy="48.5" r="10.5" :fill="`url(#${id}-mint)`" />
      <circle cx="50" cy="48.5" r="9.75" stroke="#FFFFFF" stroke-opacity="0.52" stroke-width="1.5" />
    </g>
    <path
      v-if="size >= 20"
      d="M50 42.5L51.5 47L56 48.5L51.5 50L50 54.5L48.5 50L44 48.5L48.5 47L50 42.5Z"
      fill="#FFFFFF"
    />
  </svg>
</template>

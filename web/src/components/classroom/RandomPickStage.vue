<script setup lang="ts">
defineProps<{ activity: { title?: string; round_no?: number; phase: string; total: number; picked: { id: string; name: string }[] } | null }>()
</script>
<template>
  <section class="random-pick-stage" aria-live="polite">
    <template v-if="activity">
      <h2>{{ activity.title || '随机选人' }}</h2>
      <p v-if="activity.round_no">第 {{ activity.round_no }} 轮 · 已揭晓 {{ activity.picked.length }} / {{ activity.total }} 人</p>
      <div class="pick-public-names"><strong v-for="person in activity.picked" :key="person.id">{{ person.name }}</strong></div>
      <p v-if="activity.phase !== 'revealed'" class="pick-public-wait">等待教师揭晓…</p>
    </template>
    <template v-else><h2>课堂选人</h2><p>当前课堂暂无抽取结果。</p></template>
  </section>
</template>
<style scoped>
.random-pick-stage{padding:32px;background:#1a2234;border-radius:18px;color:#e7ecf6;text-align:center}.random-pick-stage h2{margin:0 0 14px;font-size:28px}.random-pick-stage p{color:#9aa6be}.pick-public-names{display:flex;justify-content:center;flex-wrap:wrap;gap:18px;margin:24px 0}.pick-public-names strong{font-size:clamp(24px,4vw,54px);padding:20px 28px;background:#283357;border-radius:16px}.pick-public-wait{font-size:24px}
</style>

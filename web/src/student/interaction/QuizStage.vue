<template>
  <section class="quiz-stage" :data-testid="isResults ? 'quick-quiz-results-stage' : 'quick-quiz-stage'">
    <div class="stem-card">
      <div class="stem-header">
        <span class="type-badge" data-testid="quiz-type-badge">{{ typeLabel }}</span>
        <span v-if="isResults" class="result-badge" :class="resultBadgeClass" data-testid="quiz-my-badge">
          {{ resultBadgeText }}
        </span>
      </div>
      <div class="stem-text" data-testid="quiz-stem">{{ session.stem || '请作答' }}</div>

      <div v-if="stemImageUrls.length > 0" class="stem-images" data-testid="quiz-stem-images">
        <button
          v-for="(item, idx) in stemImageUrls"
          :key="item.rid"
          type="button"
          class="img-thumb-btn"
          :data-testid="`stem-img-btn-${idx}`"
          title="点击放大查看原图"
          @click="openLightbox(item.url)"
        >
          <img :src="item.url" alt="题干图片" class="stem-img" :data-testid="`stem-img-${idx}`" />
          <span class="zoom-hint">放大</span>
        </button>
      </div>
    </div>

    <div v-if="isResults" class="stats-card" data-testid="quiz-stats-bar">
      <div class="stats-row">
        <span class="stats-summary" data-testid="quiz-my-summary">{{ mySummaryText }}</span>
        <span class="stats-acc" data-testid="quiz-accuracy">
          班级准确率 {{ accuracyText }}% ({{ session.correct_count ?? 0 }}/{{ session.response_count ?? 0 }}<template v-if="session.target_count"> · 共 {{ session.target_count }} 人</template>)
        </span>
      </div>
      <div class="acc-track">
        <div class="acc-fill" :style="{ width: `${clampedAccuracy}%` }" />
      </div>
    </div>

    <div class="options-list" role="listbox" :aria-multiselectable="isMultiple">
      <div
        v-for="(opt, idx) in quizOptions"
        :key="idx"
        class="option-item"
        :class="optionClasses(idx)"
        :data-testid="`quiz-option-${idx}`"
        @click="toggleOption(idx)"
      >
        <div class="option-main">
          <span class="option-letter" :class="{ selected: isSelected(idx) }">
            {{ letterOf(idx) }}
          </span>
          <div class="option-content">
            <template v-if="opt.content && opt.content.length > 0">
              <span class="inline-flow">
                <template v-for="(seg, sIdx) in opt.content" :key="sIdx">
                  <span v-if="seg.t === 'text'" class="inline-text">{{ seg.v }}</span>
                  <img
                    v-else-if="seg.t === 'img' && seg.resource_id"
                    :src="hostBridge.resourceUrl(seg.resource_id)"
                    alt="选项图片"
                    class="inline-img"
                    @click.stop="openLightbox(hostBridge.resourceUrl(seg.resource_id))"
                  />
                </template>
              </span>
            </template>
            <template v-else>
              <span class="option-text">{{ opt.text || '（见图片）' }}</span>
            </template>
            <span v-if="isResults && resultHint(idx)" class="option-hint" :class="resultHintTone(idx)">
              {{ resultHint(idx) }}
            </span>
          </div>
        </div>

        <div v-if="opt.images && opt.images.length > 0" class="option-images">
          <button
            v-for="(rid, imgIdx) in opt.images"
            :key="rid"
            type="button"
            class="opt-img-btn"
            :data-testid="`opt-img-btn-${idx}-${imgIdx}`"
            title="点击放大查看"
            @click.stop="openLightbox(hostBridge.resourceUrl(rid))"
          >
            <img :src="hostBridge.resourceUrl(rid)" alt="选项图片" class="opt-img" />
          </button>
        </div>
      </div>
    </div>

    <div v-if="isResults && session.analysis" class="analysis-card" data-testid="quiz-analysis">
      <div class="analysis-title">题目解析</div>
      <p class="analysis-body">{{ session.analysis }}</p>
    </div>

    <button
      v-if="!isResults"
      type="button"
      class="submit-quiz-btn"
      data-testid="quiz-submit-btn"
      :disabled="disabled || submitting || selectedList.length === 0"
      @click="onSubmit"
    >
      {{ submitting ? '提交中…' : '提交答案' }}
    </button>

    <Teleport to="body">
      <div
        v-if="lightboxUrl"
        class="lightbox-backdrop"
        data-testid="quiz-lightbox"
        @click.self="closeLightbox"
        @wheel.prevent="onLightboxWheel"
      >
        <div class="lightbox-toolbar">
          <button type="button" class="lb-btn" data-testid="lb-zoom-out" @click="adjustZoom(-0.25)">－</button>
          <span class="lb-zoom" data-testid="lb-zoom-label">{{ Math.round(lightboxScale * 100) }}%</span>
          <button type="button" class="lb-btn" data-testid="lb-zoom-in" @click="adjustZoom(0.25)">＋</button>
          <button type="button" class="lb-btn" data-testid="lb-zoom-reset" @click="lightboxScale = 1">重置</button>
          <button type="button" class="lb-btn lb-close" data-testid="lb-close" @click="closeLightbox">关闭</button>
        </div>
        <div class="lightbox-stage" @click.self="closeLightbox">
          <img
            :src="lightboxUrl"
            alt="放大图片"
            class="lightbox-img"
            data-testid="quiz-lightbox-img"
            :style="{ transform: `scale(${lightboxScale})` }"
          />
        </div>
      </div>
    </Teleport>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { hostBridge } from '../bridge'
import type { InteractionSessionPayload, QuizOption } from './types'

const props = defineProps<{
  session: InteractionSessionPayload
  disabled: boolean
  submitting: boolean
}>()

const emit = defineEmits<{
  (e: 'submit', selected: number[]): void
}>()

const LETTERS = 'ABCDEFGH'
const selectedSet = ref<number[]>([])
const lightboxUrl = ref('')
const lightboxScale = ref(1)

const isResults = computed(() => props.session.session_type === 'quick_quiz_results')
const isMultiple = computed(() => props.session.question_type === 'multiple')

const typeLabel = computed(() => {
  if (props.session.question_type === 'multiple') return '多选题'
  if (props.session.question_type === 'judge') return '判断题'
  return '单选题'
})

const quizOptions = computed<QuizOption[]>(() => props.session.quiz_options ?? [])

const stemImageUrls = computed(() =>
  (props.session.stem_images ?? [])
    .filter((rid) => Boolean(rid))
    .map((rid) => ({ rid, url: hostBridge.resourceUrl(rid) }))
)

const correctSet = computed(() => new Set((props.session.correct_answer ?? []).map((n) => Number(n))))
const mySelectedSet = computed(() => new Set((props.session.my_selected ?? []).map((n) => Number(n))))
const selectedList = computed(() => [...selectedSet.value].sort((a, b) => a - b))

const clampedAccuracy = computed(() => {
  const val = Number(props.session.accuracy ?? 0)
  return Math.max(0, Math.min(100, Number.isFinite(val) ? val : 0))
})

const accuracyText = computed(() => clampedAccuracy.value.toFixed(1))

const resultBadgeText = computed(() => {
  if (mySelectedSet.value.size === 0) return '未作答'
  return props.session.my_correct ? '✓ 回答正确' : '✗ 回答错误'
})

const resultBadgeClass = computed(() => {
  if (mySelectedSet.value.size === 0) return 'neutral'
  return props.session.my_correct ? 'correct' : 'wrong'
})

const mySummaryText = computed(() => {
  const mine = props.session.my_selected ?? []
  if (!mine.length) return '你未作答'
  return `你的选择：${mine.map((i) => letterOf(i)).join('、')}`
})

function letterOf(idx: number): string {
  return idx >= 0 && idx < LETTERS.length ? LETTERS[idx] : String(idx + 1)
}

function isSelected(idx: number): boolean {
  return selectedSet.value.includes(idx)
}

function toggleOption(idx: number) {
  if (isResults.value || props.disabled || props.submitting) return
  if (isMultiple.value) {
    if (selectedSet.value.includes(idx)) {
      selectedSet.value = selectedSet.value.filter((i) => i !== idx)
    } else {
      selectedSet.value = [...selectedSet.value, idx].sort((a, b) => a - b)
    }
  } else {
    selectedSet.value = [idx]
  }
}

function optionClasses(idx: number) {
  if (!isResults.value) {
    return {
      interactive: !props.disabled && !props.submitting,
      selected: isSelected(idx),
      disabled: props.disabled || props.submitting,
    }
  }
  const isCorrect = correctSet.value.has(idx)
  const isMine = mySelectedSet.value.has(idx)
  return {
    readonly: true,
    correct: isCorrect,
    wrong: !isCorrect && isMine,
  }
}

function resultHint(idx: number): string {
  const isCorrect = correctSet.value.has(idx)
  const isMine = mySelectedSet.value.has(idx)
  if (isCorrect && isMine) return '✓ 正确答案（你选的）'
  if (isCorrect) return '✓ 正确答案'
  if (isMine) return '✗ 你的选择'
  return ''
}

function resultHintTone(idx: number): string {
  return correctSet.value.has(idx) ? 'ok' : 'err'
}

function onSubmit() {
  if (isResults.value || props.disabled || props.submitting || selectedList.value.length === 0) return
  emit('submit', selectedList.value)
}

function openLightbox(url: string) {
  if (!url) return
  lightboxUrl.value = url
  lightboxScale.value = 1
}

function closeLightbox() {
  lightboxUrl.value = ''
  lightboxScale.value = 1
}

function adjustZoom(delta: number) {
  lightboxScale.value = Math.max(0.5, Math.min(3.0, Number((lightboxScale.value + delta).toFixed(2))))
}

function onLightboxWheel(e: WheelEvent) {
  adjustZoom(e.deltaY < 0 ? 0.15 : -0.15)
}

function onKeyDown(e: KeyboardEvent) {
  if (e.key === 'Escape' && lightboxUrl.value) {
    closeLightbox()
  }
}

watch(
  () => `${props.session.generation}:${props.session.session_id}:${props.session.session_type}`,
  () => {
    selectedSet.value = []
    closeLightbox()
  }
)

onMounted(() => {
  window.addEventListener('keydown', onKeyDown)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeyDown)
})
</script>

<style scoped>
.quiz-stage {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.stem-card {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.stem-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.type-badge {
  display: inline-flex;
  align-items: center;
  padding: 2px 10px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent-ink);
  font-size: 12px;
  font-weight: 700;
}

.result-badge {
  display: inline-flex;
  align-items: center;
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 700;
}

.result-badge.correct {
  background: var(--ok-soft);
  color: var(--ok-ink);
}

.result-badge.wrong {
  background: var(--danger-soft);
  color: var(--danger-ink);
}

.result-badge.neutral {
  background: var(--bg-subtle);
  color: var(--fg-dim);
}

.stem-text {
  font-size: 15px;
  line-height: 1.6;
  color: var(--fg);
  white-space: pre-wrap;
  word-break: break-word;
}

.stem-images {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

.img-thumb-btn {
  position: relative;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-surface);
  overflow: hidden;
  cursor: zoom-in;
  transition: border-color 0.16s ease;
}

.img-thumb-btn:hover {
  border-color: var(--accent);
}

.stem-img {
  display: block;
  max-width: 100%;
  max-height: 220px;
  object-fit: contain;
}

.zoom-hint {
  position: absolute;
  right: 6px;
  bottom: 6px;
  padding: 2px 7px;
  border-radius: 6px;
  background: var(--backdrop);
  color: #fff;
  font-size: 11px;
}

.stats-card {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.stats-row {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
}

.stats-summary {
  color: var(--fg);
  font-weight: 600;
}

.stats-acc {
  color: var(--fg-dim);
}

.acc-track {
  width: 100%;
  height: 8px;
  border-radius: 999px;
  background: var(--bg-subtle-hover);
  overflow: hidden;
}

.acc-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--ok);
  transition: width 0.45s var(--ease-out);
}

.options-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.option-item {
  border-radius: var(--radius-md);
  background: var(--bg-card);
  border: 1px solid var(--border);
  padding: 11px 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}

.option-item.interactive {
  cursor: pointer;
}

.option-item.interactive:hover {
  background: var(--bg-card-hover);
  border-color: var(--accent);
}

.option-item.selected {
  background: var(--accent-soft);
  border-color: var(--accent);
}

.option-item.disabled {
  opacity: 0.72;
  cursor: default;
}

.option-item.correct {
  background: var(--ok-soft);
  border-color: var(--ok-border);
}

.option-item.wrong {
  background: var(--danger-soft);
  border-color: var(--danger-border);
}

.option-main {
  display: flex;
  align-items: flex-start;
  gap: 10px;
}

.option-letter {
  flex: none;
  width: 26px;
  height: 26px;
  border-radius: var(--radius-xs);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--bg-subtle-hover);
  color: var(--fg-secondary);
  font-size: 13px;
  font-weight: 700;
}

.option-letter.selected {
  background: var(--accent);
  color: var(--on-accent);
}

.option-content {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-top: 2px;
}

.option-text,
.inline-text {
  font-size: 14px;
  line-height: 1.5;
  color: var(--fg);
  word-break: break-word;
}

.inline-flow {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.inline-img {
  max-width: 180px;
  max-height: 120px;
  border-radius: 6px;
  cursor: zoom-in;
}

.option-hint {
  font-size: 12px;
  font-weight: 700;
}

.option-hint.ok {
  color: var(--ok-ink);
}

.option-hint.err {
  color: var(--danger-ink);
}

.option-images {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding-left: 36px;
}

.opt-img-btn {
  padding: 0;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-surface);
  overflow: hidden;
  cursor: zoom-in;
}

.opt-img {
  display: block;
  max-width: 280px;
  max-height: 140px;
  object-fit: contain;
}

.analysis-card {
  background: var(--accent-soft);
  border: 1px solid var(--accent-border);
  border-radius: var(--radius-md);
  padding: 12px 14px;
}

.analysis-title {
  font-size: 12px;
  font-weight: 700;
  color: var(--accent-ink);
  margin-bottom: 6px;
}

.analysis-body {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--fg);
  white-space: pre-wrap;
  word-break: break-word;
}

.submit-quiz-btn {
  width: 100%;
  height: 44px;
  border: none;
  border-radius: var(--radius-sm);
  background: var(--accent);
  color: var(--on-accent);
  font-size: 15px;
  font-weight: 700;
  cursor: pointer;
  transition: background-color 0.14s ease, opacity 0.14s ease;
}

.submit-quiz-btn:hover:not(:disabled) {
  background: var(--accent-hover);
}

.submit-quiz-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.lightbox-backdrop {
  position: fixed;
  inset: 0;
  z-index: 9999;
  background: var(--backdrop);
  display: flex;
  flex-direction: column;
}

.lightbox-toolbar {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 12px 16px;
  background: var(--bg-header);
  border-bottom: 1px solid var(--border);
}

.lb-btn {
  padding: 5px 12px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-card);
  color: var(--fg);
  font-size: 13px;
  cursor: pointer;
}

.lb-btn:hover {
  background: var(--bg-subtle-hover);
  border-color: var(--border-strong);
}

.lb-close {
  margin-left: 12px;
}

.lb-zoom {
  min-width: 52px;
  text-align: center;
  font-size: 13px;
  font-weight: 700;
  color: var(--fg);
}

.lightbox-stage {
  flex: 1;
  overflow: auto;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
}

.lightbox-img {
  max-width: 92%;
  max-height: 92%;
  object-fit: contain;
  border-radius: 8px;
  box-shadow: var(--shadow-modal);
  transition: transform 0.15s var(--ease-out);
  will-change: transform;
}
</style>

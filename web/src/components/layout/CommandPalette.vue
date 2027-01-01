<template>
  <Teleport to="body">
    <Transition name="cmdk-fade">
      <div v-if="ui.commandPaletteOpen" class="cmdk-mask" @click="close">
        <div class="cmdk-panel" @click.stop>
          <div class="cmdk-search">
            <el-icon class="cmdk-search-icon"><Search /></el-icon>
            <input
              ref="inputRef"
              v-model="query"
              class="cmdk-input"
              type="text"
              placeholder="搜索功能 / 页面…  输入关键词，回车直达"
              @keydown.down.prevent="move(1)"
              @keydown.up.prevent="move(-1)"
              @keydown.enter.prevent="choose()"
              @keydown.esc.prevent="close"
            />
            <span class="cmdk-esc">Esc</span>
          </div>

          <div ref="listRef" class="cmdk-list">
            <template v-if="results.length">
              <button
                v-for="(r, idx) in results"
                :key="r.path"
                class="cmdk-item"
                :class="{ active: idx === activeIndex }"
                :data-idx="idx"
                @click="go(r)"
                @mousemove="activeIndex = idx"
              >
                <el-icon class="cmdk-item-icon"><component :is="r.icon" /></el-icon>
                <span class="cmdk-item-label" v-html="highlight(r.label)" />
                <span class="cmdk-item-group">{{ r.group }}</span>
              </button>
            </template>
            <div v-else class="cmdk-empty">
              没有匹配的功能，换个关键词试试
            </div>
          </div>

          <div class="cmdk-footer">
            <span><kbd>↑</kbd><kbd>↓</kbd> 选择</span>
            <span><kbd>↵</kbd> 打开</span>
            <span><kbd>Esc</kbd> 关闭</span>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
import { ref, computed, watch, nextTick } from 'vue'
import { useRouter } from 'vue-router'
import { Search } from '@element-plus/icons-vue'
import { useNav, type NavFlatItem } from '@/composables/useNav'
import { useUiPrefsStore } from '@/stores/uiPrefs'

const router = useRouter()
const ui = useUiPrefsStore()
const { flatItems } = useNav()

const query = ref('')
const activeIndex = ref(0)
const inputRef = ref<HTMLInputElement>()
const listRef = ref<HTMLElement>()

const results = computed<NavFlatItem[]>(() => {
  const q = query.value.trim().toLowerCase()
  if (!q) return flatItems.value
  return flatItems.value.filter(
    i => i.label.toLowerCase().includes(q) || i.group.toLowerCase().includes(q),
  )
})

function highlight(label: string): string {
  const q = query.value.trim()
  if (!q) return escapeHtml(label)
  const safe = escapeHtml(label)
  const idx = safe.toLowerCase().indexOf(q.toLowerCase())
  if (idx < 0) return safe
  return (
    safe.slice(0, idx) +
    '<mark>' + safe.slice(idx, idx + q.length) + '</mark>' +
    safe.slice(idx + q.length)
  )
}

function escapeHtml(s: string): string {
  return s.replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string
  ))
}

function move(delta: number) {
  const n = results.value.length
  if (!n) return
  activeIndex.value = (activeIndex.value + delta + n) % n
  scrollActiveIntoView()
}

function scrollActiveIntoView() {
  nextTick(() => {
    const el = listRef.value?.querySelector<HTMLElement>(`[data-idx="${activeIndex.value}"]`)
    el?.scrollIntoView({ block: 'nearest' })
  })
}

function choose() {
  const r = results.value[activeIndex.value]
  if (r) go(r)
}

function go(r: NavFlatItem) {
  close()
  if (router.currentRoute.value.path !== r.path) {
    router.push(r.path)
  }
}

function close() {
  ui.closeCommandPalette()
}

// 每次打开：清空查询、复位选择、聚焦输入框
watch(() => ui.commandPaletteOpen, (open) => {
  if (open) {
    query.value = ''
    activeIndex.value = 0
    nextTick(() => inputRef.value?.focus())
  }
})

// 查询变化时复位高亮到第一项
watch(query, () => { activeIndex.value = 0 })
</script>

<style scoped lang="scss">
.cmdk-mask {
  position: fixed;
  inset: 0;
  z-index: 3000;
  background: rgba(0, 0, 0, 0.45);
  backdrop-filter: blur(2px);
  display: flex;
  justify-content: center;
  align-items: flex-start;
  padding-top: 12vh;
}

.cmdk-panel {
  width: min(640px, calc(100vw - 32px));
  max-height: 70vh;
  display: flex;
  flex-direction: column;
  background: var(--bg-panel);
  border: 1px solid var(--border-color);
  border-radius: 14px;
  box-shadow: var(--shadow-lg);
  overflow: hidden;
}

.cmdk-search {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border-color);
}

.cmdk-search-icon {
  color: var(--text-muted);
  font-size: 18px;
}

.cmdk-input {
  flex: 1;
  min-width: 0;
  border: none;
  outline: none;
  background: transparent;
  color: var(--text-primary);
  font-size: 16px;

  &::placeholder {
    color: var(--text-muted);
  }
}

.cmdk-esc {
  flex-shrink: 0;
  font-size: 11px;
  color: var(--text-muted);
  border: 1px solid var(--border-color);
  border-radius: 5px;
  padding: 1px 6px;
}

.cmdk-list {
  flex: 1;
  overflow-y: auto;
  padding: 6px;
}

.cmdk-item {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border: none;
  background: transparent;
  border-radius: 8px;
  cursor: pointer;
  text-align: left;
  color: var(--text-primary);
  font-size: 14px;

  &.active {
    background: var(--accent-soft);
  }

  .cmdk-item-icon {
    flex-shrink: 0;
    color: var(--accent);
    font-size: 16px;
  }

  .cmdk-item-label {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;

    :deep(mark) {
      background: transparent;
      color: var(--accent);
      font-weight: 600;
    }
  }

  .cmdk-item-group {
    flex-shrink: 0;
    font-size: 12px;
    color: var(--text-muted);
  }
}

.cmdk-empty {
  padding: 28px 16px;
  text-align: center;
  color: var(--text-muted);
  font-size: 13px;
}

.cmdk-footer {
  display: flex;
  gap: 16px;
  padding: 8px 16px;
  border-top: 1px solid var(--border-color);
  font-size: 12px;
  color: var(--text-muted);

  kbd {
    display: inline-block;
    min-width: 16px;
    text-align: center;
    border: 1px solid var(--border-color);
    border-radius: 4px;
    padding: 0 4px;
    margin-right: 2px;
    font-family: inherit;
  }
}

.cmdk-fade-enter-active,
.cmdk-fade-leave-active {
  transition: opacity 0.15s ease;

  .cmdk-panel {
    transition: transform 0.15s ease;
  }
}

.cmdk-fade-enter-from,
.cmdk-fade-leave-to {
  opacity: 0;

  .cmdk-panel {
    transform: translateY(-8px);
  }
}
</style>

<template>
  <div class="live-screen-frame" :class="`fit-${fit}`">
    <img
      ref="img0Ref"
      v-show="slotReady[0]"
      class="lsf-layer"
      :class="{ active: activeSlot === 0 }"
      :alt="alt"
      decoding="sync"
      draggable="false"
    />
    <img
      ref="img1Ref"
      v-show="slotReady[1]"
      class="lsf-layer"
      :class="{ active: activeSlot === 1 }"
      :alt="alt"
      decoding="sync"
      draggable="false"
    />
  </div>
</template>

<script setup lang="ts">
import { ref, watch, onMounted, onBeforeUnmount } from 'vue'

/**
 * 零闪烁双缓冲实时屏幕画面组件：
 * - 两层全幅不透明背景 <img> 交替充当前/后缓冲（z-index 2 / 1）。
 * - 每一帧新 URL 均先在隐藏的后缓冲层完成加载与 decode() 解码，完全就绪后再原子切到前景，
 *   彻底避免单 <img> 更换大尺寸 Blob JPEG + 异步解码期间露出黑底导致的循环闪黑。
 */
const props = withDefaults(
  defineProps<{
    src: string
    alt?: string
    fit?: 'contain' | 'cover'
  }>(),
  {
    alt: 'screen',
    fit: 'contain',
  },
)

const img0Ref = ref<HTMLImageElement | null>(null)
const img1Ref = ref<HTMLImageElement | null>(null)
const activeSlot = ref<0 | 1>(0)
const slotReady = ref<[boolean, boolean]>([false, false])

let loadSeq = 0
let unmounted = false
let cancelPendingWait: (() => void) | null = null

function clearBothSlots() {
  loadSeq += 1
  if (cancelPendingWait) {
    cancelPendingWait()
    cancelPendingWait = null
  }
  slotReady.value = [false, false]
  activeSlot.value = 0
  img0Ref.value?.removeAttribute('src')
  img1Ref.value?.removeAttribute('src')
}

function getSlotEl(idx: 0 | 1): HTMLImageElement | null {
  return idx === 0 ? img0Ref.value : img1Ref.value
}

async function loadAndDecode(el: HTMLImageElement, url: string, token: number): Promise<boolean> {
  if (cancelPendingWait) {
    cancelPendingWait()
    cancelPendingWait = null
  }

  // 若后缓冲槽恰好仍持有同一 URL 且已就绪（如 A→B→A 快速切换），直接 decode 返回，
  // 避免重复赋相同 src 导致浏览器不再次派发 load 事件。
  if (el.getAttribute('src') === url && el.complete && el.naturalWidth > 0) {
    if (typeof el.decode === 'function') {
      try {
        await el.decode()
      } catch {
        if (el.naturalWidth === 0) return false
      }
    }
    return !unmounted && token === loadSeq && el.naturalWidth > 0
  }

  return new Promise<boolean>((resolve) => {
    let settled = false
    let timer: ReturnType<typeof setTimeout> | null = null

    const cleanup = () => {
      el.removeEventListener('load', onLoad)
      el.removeEventListener('error', onError)
      if (timer !== null) {
        clearTimeout(timer)
        timer = null
      }
      if (cancelPendingWait === cancel) {
        cancelPendingWait = null
      }
    }

    const finish = (ok: boolean) => {
      if (settled) return
      settled = true
      cleanup()
      resolve(ok)
    }

    const cancel = () => finish(false)
    cancelPendingWait = cancel

    const onLoad = async () => {
      if (settled || unmounted || token !== loadSeq) {
        finish(false)
        return
      }
      if (el.naturalWidth === 0) {
        finish(false)
        return
      }
      if (typeof el.decode === 'function') {
        try {
          await el.decode()
        } catch {
          if (el.naturalWidth === 0) {
            finish(false)
            return
          }
        }
      }
      finish(!unmounted && token === loadSeq)
    }

    const onError = () => finish(false)

    // 先挂监听再改 src，杜绝同步缓存命中漏事件或读到旧 complete 状态
    el.addEventListener('load', onLoad, { once: true })
    el.addEventListener('error', onError, { once: true })
    timer = setTimeout(() => {
      if (el.complete && el.naturalWidth > 0 && el.getAttribute('src') === url) {
        void onLoad()
      } else {
        finish(false)
      }
    }, 4000)

    el.src = url
  })
}

async function applySrc(nextSrc: string) {
  if (unmounted) return
  if (!nextSrc) {
    clearBothSlots()
    return
  }

  const frontEl = getSlotEl(activeSlot.value)
  if (!frontEl) return

  // 当前前景已显示该 URL，无需重复加载
  if (slotReady.value[activeSlot.value] && frontEl.getAttribute('src') === nextSrc) {
    return
  }

  // 首帧：无历史画面可遮盖，直接加载到槽 0 立即呈现
  if (!slotReady.value[0] && !slotReady.value[1]) {
    loadSeq += 1
    frontEl.src = nextSrc
    slotReady.value = [true, false]
    activeSlot.value = 0
    return
  }

  // 后续帧：写入隐藏的后缓冲槽，等待完整加载 + 解码后再原子切前景
  const backIdx: 0 | 1 = activeSlot.value === 0 ? 1 : 0
  const backEl = getSlotEl(backIdx)
  if (!backEl) return

  const token = ++loadSeq
  // 确保后缓冲在切换前保持参与布局与解码（被 z-index:2 的不透明前景完全遮住）
  if (!slotReady.value[backIdx]) {
    const nextReady: [boolean, boolean] = [...slotReady.value] as [boolean, boolean]
    nextReady[backIdx] = true
    slotReady.value = nextReady
  }

  const ok = await loadAndDecode(backEl, nextSrc, token)
  if (!ok || unmounted || token !== loadSeq) return

  activeSlot.value = backIdx
}

watch(
  () => props.src,
  (val) => {
    void applySrc(val)
  },
)

onMounted(() => {
  if (props.src) {
    void applySrc(props.src)
  }
})

onBeforeUnmount(() => {
  unmounted = true
  clearBothSlots()
})
</script>

<style scoped lang="scss">
.live-screen-frame {
  position: relative;
  width: 100%;
  height: 100%;
  overflow: hidden;
  background: #0f141e;
}

.lsf-layer {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: contain;
  background: #0f141e;
  display: block;
  user-select: none;
  pointer-events: none;
  z-index: 1;

  &.active {
    z-index: 2;
  }
}

.live-screen-frame.fit-cover .lsf-layer {
  object-fit: cover;
}
</style>

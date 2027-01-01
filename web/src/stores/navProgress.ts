import { ref } from 'vue'
import { defineStore } from 'pinia'

/**
 * 导航加载状态单一事实源。
 * - 顶部进度条读 percent / visible。
 * - 内容区遮罩读 overlayVisible(仅当加载超过 OVERLAY_DELAY_MS 才亮)。
 * router 守卫在导航开始/结束/出错时驱动 start()/finish()/fail()。
 */

const OVERLAY_DELAY_MS = 400
const TRICKLE_MS = 250
const FINISH_FADE_MS = 200

export const useNavProgressStore = defineStore('navProgress', () => {
  const percent = ref(0)
  const visible = ref(false)
  const overlayVisible = ref(false)

  // 非响应式定时器句柄 + 活动标志(闭包变量,不入 state)
  let active = false          // 一次导航是否正在进行中(仅 start 置真,finish/fail 立即置假)
  let trickleTimer: number | null = null
  let overlayTimer: number | null = null
  let finishTimer: number | null = null

  function clearTimers() {
    if (trickleTimer !== null) { window.clearInterval(trickleTimer); trickleTimer = null }
    if (overlayTimer !== null) { window.clearTimeout(overlayTimer); overlayTimer = null }
    if (finishTimer !== null) { window.clearTimeout(finishTimer); finishTimer = null }
  }

  function start() {
    // 幂等:已在加载中的导航(守卫重定向再次触发 beforeEach)不重启计时。
    // 用 active 而非 visible:visible 在 finish() 后还会 true 约 200ms 做淡出,
    // 那段窗口里开始的"新"导航必须能正常启动,而不是被吞掉。
    if (active) return
    active = true
    clearTimers()   // 清掉上一次导航可能仍挂着的收尾淡出计时,避免其误复位本次
    visible.value = true
    overlayVisible.value = false
    percent.value = 8
    trickleTimer = window.setInterval(() => {
      // 缓动逼近 90%,步长随接近而变小,永不自行到 100%
      if (percent.value >= 90) return
      percent.value += Math.max(0.5, (90 - percent.value) * 0.1)
    }, TRICKLE_MS)
    overlayTimer = window.setTimeout(() => {
      // 到点若仍在加载 → 亮遮罩
      if (visible.value) overlayVisible.value = true
    }, OVERLAY_DELAY_MS)
  }

  function finish() {
    active = false
    clearTimers()
    if (!visible.value) return
    overlayVisible.value = false
    percent.value = 100
    // 让 100% 收尾扫过可见,再淡出复位
    finishTimer = window.setTimeout(() => {
      finishTimer = null
      visible.value = false
      percent.value = 0
    }, FINISH_FADE_MS)
  }

  function fail() {
    active = false
    clearTimers()
    visible.value = false
    overlayVisible.value = false
    percent.value = 0
  }

  return { percent, visible, overlayVisible, start, finish, fail }
})

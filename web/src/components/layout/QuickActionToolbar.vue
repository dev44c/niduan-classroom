<template>
  <div class="quick-toolbar" :class="{ embedded }">
    <el-icon v-if="!atStart" class="scroll-arrow left" @click="scrollByDelta(-200)"><ArrowLeft /></el-icon>
    <div
      ref="actionsRef"
      class="toolbar-actions"
      :class="{ 'fade-left': !atStart, 'fade-right': !atEnd }"
      @scroll="updateArrows"
    >
      <el-tooltip
        v-for="action in toolbarStore.pinnedActions"
        :key="action.id"
        :content="action.label"
        placement="bottom"
        :show-after="400"
      >
        <el-button
          :type="action.type === 'default' ? undefined : action.type"
          size="small"
          @click="handleAction(action.id)"
          class="toolbar-btn"
        >
          <el-icon :size="16"><component :is="iconMap[action.icon]" /></el-icon>
          <span class="btn-label">{{ action.label }}</span>
        </el-button>
      </el-tooltip>
    </div>
    <el-icon v-if="!atEnd" class="scroll-arrow right" @click="scrollByDelta(200)"><ArrowRight /></el-icon>

    <div class="toolbar-meta">
      <el-tooltip v-if="!isMobile" content="手机扫码访问当前页面" placement="bottom">
        <el-button text size="small" @click="openQrDialog" class="customize-btn">
          <el-icon :size="16"><Iphone /></el-icon>
        </el-button>
      </el-tooltip>
      <el-tooltip content="自定义工具栏" placement="bottom">
        <el-button text size="small" @click="showCustomize = true" class="customize-btn">
          <el-icon :size="16"><Setting /></el-icon>
        </el-button>
      </el-tooltip>
    </div>

    <!-- Mobile QR dialog -->
    <el-dialog v-model="qrDialogVisible" title="手机扫码访问" width="400px" append-to-body :destroy-on-close="true">
      <div v-loading="qrLoading" class="qr-content">
        <div class="qr-canvas-wrap">
          <canvas ref="qrCanvas" />
          <div v-if="!qrLoading && !qrUrl" class="qr-error">无法生成二维码</div>
        </div>
        <div class="qr-url-row">
          <el-input :model-value="qrUrl" readonly size="small">
            <template #append>
              <el-button @click="copyQrUrl">复制</el-button>
            </template>
          </el-input>
        </div>
        <div class="qr-hint">
          <p>用手机相机或浏览器扫一扫,自动登录并打开当前页面</p>
          <p v-if="qrTtl > 0" class="qr-muted">
            <el-icon><WarningFilled /></el-icon>
            凭证 {{ Math.round(qrTtl / 60) }} 分钟内有效,单次扫描后立即作废 · 请勿外传截图
          </p>
          <p v-if="qrKind === 'lan'" class="qr-warn">
            <el-icon><WarningFilled /></el-icon>
            服务器跑在本机 → 已使用局域网 IP,请确保手机连接到同一 WiFi
          </p>
          <p v-else-if="qrKind === 'connection'" class="qr-muted">
            已使用浏览器连接来源地址 ({{ qrHostUsed || '...' }})
          </p>
          <p v-else-if="qrKind === 'fallback'" class="qr-warn">
            <el-icon><WarningFilled /></el-icon>
            未检测到合适的局域网 IP,扫码可能无法访问;请检查网络
          </p>
        </div>
      </div>
    </el-dialog>

    <!-- Customize dialog -->
    <el-dialog v-model="showCustomize" title="自定义快捷工具栏" width="520px" append-to-body>
      <p class="customize-hint">勾选要在工具栏显示的操作，拖动调整顺序。</p>
      <div class="action-list">
        <div
          v-for="action in allActions"
          :key="action.id"
          class="action-item"
          :class="{ active: tempPinned.includes(action.id) }"
        >
          <el-checkbox
            :model-value="tempPinned.includes(action.id)"
            @change="(val: boolean) => toggleAction(action.id, val)"
          />
          <el-icon :size="16"><component :is="iconMap[action.icon]" /></el-icon>
          <span>{{ action.label }}</span>
          <el-tag size="small" type="info" class="category-tag">{{ categoryLabels[action.category] }}</el-tag>
          <div class="action-order" v-if="tempPinned.includes(action.id)">
            <el-button text size="small" @click="moveUp(action.id)" :disabled="tempPinned.indexOf(action.id) === 0">
              <el-icon><ArrowUp /></el-icon>
            </el-button>
            <el-button text size="small" @click="moveDown(action.id)" :disabled="tempPinned.indexOf(action.id) === tempPinned.length - 1">
              <el-icon><ArrowDown /></el-icon>
            </el-button>
          </div>
        </div>
      </div>
      <template #footer>
        <el-button @click="resetActions">恢复默认</el-button>
        <el-button @click="showCustomize = false">取消</el-button>
        <el-button type="primary" @click="saveCustomize">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, nextTick, onMounted, onBeforeUnmount, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import QRCode from 'qrcode'
import { useToolbarStore, ACTION_REGISTRY, executeAction } from '@/stores/toolbar'
import { getQrHost, type QrHostKind } from '@/api/system'
import { issueMobileTicket } from '@/api/auth'
import {
  Lock, Unlock, Connection, View, Upload, Download, Folder,
  ChatDotRound, ChatLineSquare, FullScreen, Document, Files, User, UserFilled, Setting,
  ArrowUp, ArrowDown, ArrowLeft, ArrowRight, Monitor, Cpu, CircleCheck as Checked,
  Bell, DataAnalysis, MagicStick, EditPen, Iphone, WarningFilled,
  Operation, Promotion, Headset, ShoppingCart, Tickets, Notebook,
} from '@element-plus/icons-vue'
import { useIsMobile } from '@/utils/responsive'
import { createLatestRequest } from '@/utils/latestRequest'

const props = defineProps<{ isMobile?: boolean; embedded?: boolean }>()

const router = useRouter()
const toolbarStore = useToolbarStore()
const mediaIsMobile = useIsMobile(900)
const isMobile = computed(() => Boolean(props.isMobile) || mediaIsMobile.value)

const iconMap: Record<string, any> = {
  Lock, Unlock, Connection, View, Upload, Download, Folder,
  ChatDotRound, ChatLineSquare, FullScreen, Document, Files, User, UserFilled, Setting,
  Monitor, Cpu, Checked, Bell, DataAnalysis, MagicStick, EditPen,
  Operation, Promotion, Headset, ShoppingCart, Tickets, Notebook,
}

const categoryLabels: Record<string, string> = {
  control: '控制',
  navigate: '导航',
  network: '网络'
}

const allActions = ACTION_REGISTRY
const showCustomize = ref(false)
const tempPinned = ref<string[]>([])

function handleAction(actionId: string) {
  executeAction(actionId, router)
}

// ============ Horizontal scroll (arrows + wheel) ============
const actionsRef = ref<HTMLElement>()
const atStart = ref(true)
const atEnd = ref(true)

function updateArrows() {
  const el = actionsRef.value
  if (!el) return
  const overflow = el.scrollWidth - el.clientWidth
  if (overflow <= 0) {
    atStart.value = true
    atEnd.value = true
    return
  }
  atStart.value = el.scrollLeft <= 1
  atEnd.value = el.scrollLeft >= overflow - 1
}

function scrollByDelta(delta: number) {
  actionsRef.value?.scrollBy({ left: delta, behavior: 'smooth' })
}

function onWheel(e: WheelEvent) {
  const el = actionsRef.value
  if (!el) return
  if (el.scrollWidth <= el.clientWidth) return
  if (e.deltaY !== 0 && Math.abs(e.deltaY) >= Math.abs(e.deltaX)) {
    e.preventDefault()
    el.scrollLeft += e.deltaY
  }
}

let actionsRo: ResizeObserver | null = null

onMounted(() => {
  if (actionsRef.value) {
    actionsRo = new ResizeObserver(updateArrows)
    actionsRo.observe(actionsRef.value)
    actionsRef.value.addEventListener('wheel', onWheel, { passive: false })
  }
  updateArrows()
})

onBeforeUnmount(() => {
  actionsRo?.disconnect()
  actionsRef.value?.removeEventListener('wheel', onWheel)
})

watch(() => toolbarStore.pinnedActions.length, () => nextTick(updateArrows))

// Customize dialog logic
function toggleAction(id: string, checked: boolean) {
  if (checked) {
    tempPinned.value.push(id)
  } else {
    tempPinned.value = tempPinned.value.filter(a => a !== id)
  }
}

function moveUp(id: string) {
  const idx = tempPinned.value.indexOf(id)
  if (idx > 0) {
    const arr = [...tempPinned.value]
    ;[arr[idx - 1], arr[idx]] = [arr[idx], arr[idx - 1]]
    tempPinned.value = arr
  }
}

function moveDown(id: string) {
  const idx = tempPinned.value.indexOf(id)
  if (idx < tempPinned.value.length - 1) {
    const arr = [...tempPinned.value]
    ;[arr[idx], arr[idx + 1]] = [arr[idx + 1], arr[idx]]
    tempPinned.value = arr
  }
}

function resetActions() {
  toolbarStore.resetToDefault()
  tempPinned.value = [...toolbarStore.pinnedIds]
}

function saveCustomize() {
  toolbarStore.setPinned(tempPinned.value)
  showCustomize.value = false
}

// Init temp state when dialog opens
watch(showCustomize, (val) => {
  if (val) {
    tempPinned.value = [...toolbarStore.pinnedIds]
  }
})

// ============ Mobile QR Dialog ============
const qrDialogVisible = ref(false)
const qrLoading = ref(false)
const qrUrl = ref('')
const qrKind = ref<QrHostKind | ''>('')
const qrHostUsed = ref('')
const qrTtl = ref(0)
const qrCanvas = ref<HTMLCanvasElement | null>(null)

const LOOPBACK_HOSTS = new Set(['localhost', '127.0.0.1', '::1', '0.0.0.0'])
const qrGuard = createLatestRequest()

watch(qrDialogVisible, (visible) => {
  if (!visible) {
    qrGuard.invalidate()
    qrLoading.value = false
  }
})

async function openQrDialog() {
  const token = qrGuard.next()
  qrDialogVisible.value = true
  qrLoading.value = true
  qrUrl.value = ''
  qrKind.value = ''
  qrHostUsed.value = ''
  qrTtl.value = 0
  try {
    const loc = window.location
    let host = loc.hostname
    if (LOOPBACK_HOSTS.has(host)) {
      try {
        const info = await getQrHost()
        if (!qrGuard.isCurrent(token)) return
        if (info.host) {
          host = info.host
          qrKind.value = info.kind
        }
      } catch {
        if (!qrGuard.isCurrent(token)) return
        qrKind.value = 'fallback'
      }
    } else {
      qrKind.value = 'connection'
    }
    qrHostUsed.value = host

    // 申请一次性 ticket: 手机扫码后自动登录,无需输密码
    let ticket = ''
    try {
      const tk = await issueMobileTicket()
      if (!qrGuard.isCurrent(token)) return
      ticket = tk.ticket
      qrTtl.value = tk.expires_in
    } catch {
      if (!qrGuard.isCurrent(token)) return
      ElMessage.error('获取扫码凭证失败,二维码仅用于打开页面,手机端仍需登录')
    }

    const port = loc.port ? `:${loc.port}` : ''
    const origin = `${loc.protocol}//${host}${port}`
    const nextPath = `${loc.pathname}${loc.search}${loc.hash}` || '/dashboard'
    qrUrl.value = ticket
      ? `${origin}/m/login?t=${encodeURIComponent(ticket)}&next=${encodeURIComponent(nextPath)}`
      : `${origin}${nextPath}`

    await nextTick()
    if (!qrGuard.isCurrent(token)) return
    if (qrCanvas.value) {
      await QRCode.toCanvas(qrCanvas.value, qrUrl.value, {
        width: 240,
        margin: 1,
        errorCorrectionLevel: 'M',
      })
    }
  } finally {
    if (qrGuard.isCurrent(token)) {
      qrLoading.value = false
    }
  }
}

async function copyQrUrl() {
  if (!qrUrl.value) return
  try {
    await navigator.clipboard.writeText(qrUrl.value)
    ElMessage.success('链接已复制')
  } catch {
    ElMessage.error('复制失败,请手动选择文本')
  }
}
</script>

<style scoped lang="scss">
.quick-toolbar {
  height: 48px;
  padding: 0 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: var(--bg-panel);
  border-bottom: 1px solid var(--border-color);
  gap: 12px;

  // 嵌入顶栏：去掉独立横栏的高度/边框/背景，作为一行内的弹性区域
  &.embedded {
    height: auto;
    padding: 0;
    background: transparent;
    border-bottom: none;
    flex: 1;
    min-width: 0;
  }
}

.toolbar-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  overflow-x: auto;
  flex: 1;
  scrollbar-width: none;
  -ms-overflow-style: none;

  &::-webkit-scrollbar { display: none; }

  &.fade-left.fade-right {
    -webkit-mask-image: linear-gradient(to right, transparent 0, #000 24px, #000 calc(100% - 24px), transparent 100%);
    mask-image: linear-gradient(to right, transparent 0, #000 24px, #000 calc(100% - 24px), transparent 100%);
  }
  &.fade-left:not(.fade-right) {
    -webkit-mask-image: linear-gradient(to right, transparent 0, #000 24px);
    mask-image: linear-gradient(to right, transparent 0, #000 24px);
  }
  &:not(.fade-left).fade-right {
    -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 24px), transparent 100%);
    mask-image: linear-gradient(to right, #000 calc(100% - 24px), transparent 100%);
  }
}

.scroll-arrow {
  flex-shrink: 0;
  width: 22px;
  align-self: stretch;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  color: var(--text-muted);
  font-size: 12px;
  opacity: 0.55;
  border-radius: 4px;
  transition: opacity 0.15s, color 0.15s, background 0.15s;

  &:hover {
    opacity: 1;
    color: var(--text-primary);
    background: var(--bg-hover);
  }
}

.toolbar-btn {
  white-space: nowrap;
  flex-shrink: 0;

  .btn-label {
    margin-left: 4px;
  }
}

.toolbar-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.customize-btn {
  color: var(--text-muted);

  &:hover {
    color: var(--accent);
  }
}

.customize-hint {
  color: var(--text-muted);
  font-size: 13px;
  margin-bottom: 16px;
}

.qr-content {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 14px;
}

.qr-canvas-wrap {
  position: relative;
  min-height: 240px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #fff; /* intentional light: QR codes require white background for scanner readability */
  padding: 10px;
  border-radius: 8px;
}

.qr-error {
  color: var(--danger);
  font-size: 13px;
}

.qr-url-row {
  width: 100%;
}

.qr-hint {
  width: 100%;
  font-size: 12px;
  color: var(--text-muted);
  line-height: 1.6;

  p {
    margin: 4px 0;
    display: flex;
    align-items: center;
    gap: 4px;
  }

  .qr-warn {
    color: var(--warning);
  }

  .qr-muted {
    color: var(--text-muted);
  }
}

.action-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 400px;
  overflow-y: auto;
}

.action-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  border-radius: 6px;
  background: var(--bg-hover);
  transition: background 0.2s;

  &.active {
    background: rgba(76, 201, 240, 0.08);
  }

  .category-tag {
    margin-left: auto;
  }

  .action-order {
    display: flex;
    gap: 2px;
    margin-left: 4px;
  }
}

@media (max-width: 900px) {
  .quick-toolbar {
    height: 44px;
    padding: 0 8px;
    gap: 6px;
  }

  .toolbar-actions {
    gap: 6px;
    // Enable smooth momentum scrolling on mobile
    -webkit-overflow-scrolling: touch;
    scroll-snap-type: x proximity;
  }

  .toolbar-btn {
    padding: 5px 10px;
    border-radius: 16px;
    font-size: 12px;
    scroll-snap-align: start;
    min-height: 34px;
    white-space: nowrap;
  }

  .toolbar-meta {
    gap: 4px;
  }

  .customize-btn {
    padding: 4px;
  }
}
</style>

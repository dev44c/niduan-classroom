<!--
  「发送按键」共享组件，被仪表盘快捷弹窗(variant=full)与单设备指挥台(variant=compact)复用。

  走原生输入注入（client/_input_injector，user32.SendInput），不再用 PowerShell SendKeys。
  能力：
    · 常用快捷键：一键发送（刷新/全屏/关闭窗口/复制粘贴/任务管理器…），按场景分组。
    · 自定义组合键：修饰键(Ctrl/Alt/Shift/Win)开关 + 主键选择 + 实时预览；
      或「捕获键盘」——直接在键盘上按下要发的组合键，自动识别。
    · 键入文字：把一段文本输入到学生端当前焦点窗口（如填网址、答案）。

  下发目标由父组件通过 :targets (()=>string[]) 解析；:target-count 仅用于文案/禁用。
  combo 键名与客户端 _input_injector._SC 词表对齐（pyautogui 风格小写名）。
-->
<template>
  <div class="sk" :class="{ 'sk-compact': variant === 'compact' }">
    <div class="sk-top">
      <el-segmented v-model="tab" :options="tabOptions" size="small" />
      <span class="sk-target">
        <el-icon><Monitor /></el-icon>
        {{ targetCount > 0 ? `${targetCount} 台` : '无目标设备' }}
      </span>
    </div>

    <!-- 快捷键 -->
    <template v-if="tab === 'combo'">
      <div v-for="grp in PRESETS" :key="grp.title" class="sk-group">
        <div class="sk-group-title">{{ grp.title }}</div>
        <div class="sk-chips">
          <el-button
            v-for="p in grp.items"
            :key="p.label"
            size="small"
            class="sk-chip"
            :disabled="targetCount === 0"
            @click="send(p.combo)"
          >
            <span class="sk-chip-label">{{ p.label }}</span>
            <span class="sk-chip-keys">{{ comboText(p.combo) }}</span>
          </el-button>
        </div>
      </div>

      <!-- 自定义组合键 -->
      <div class="sk-group">
        <div class="sk-group-title">自定义组合键</div>
        <div class="sk-builder">
          <div class="sk-mods">
            <el-check-tag
              v-for="m in MODIFIERS"
              :key="m.key"
              :checked="mods[m.key]"
              class="sk-mod"
              @change="mods[m.key] = !mods[m.key]"
            >{{ m.label }}</el-check-tag>
          </div>
          <el-select v-model="mainKey" filterable placeholder="主键" class="sk-keysel" size="small">
            <el-option-group v-for="g in KEY_OPTIONS" :key="g.label" :label="g.label">
              <el-option v-for="k in g.keys" :key="k.value" :label="k.label" :value="k.value" />
            </el-option-group>
          </el-select>
          <el-button
            size="small"
            :type="capturing ? 'warning' : 'default'"
            @click="toggleCapture"
          >
            <el-icon><VideoCamera /></el-icon>{{ capturing ? '按下按键…' : '捕获' }}
          </el-button>
        </div>
        <div class="sk-preview-row">
          <span class="sk-preview" :class="{ empty: !customCombo.length }">
            {{ customCombo.length ? comboText(customCombo) : '选择修饰键 + 主键，或点「捕获」' }}
          </span>
          <el-button
            type="primary" size="small"
            :disabled="targetCount === 0 || !customCombo.length"
            @click="send(customCombo)"
          >
            <el-icon><Promotion /></el-icon>发送
          </el-button>
        </div>
      </div>
    </template>

    <!-- 键入文字 -->
    <template v-else>
      <div class="sk-group">
        <el-input
          v-model="typeText"
          type="textarea"
          :rows="variant === 'compact' ? 2 : 3"
          resize="none"
          maxlength="2000"
          show-word-limit
          placeholder="输入要键入到学生端当前焦点窗口的文本，例如网址、答案、命令…&#10;回车换行；Ctrl+Enter 发送"
          @keydown.enter.ctrl.exact.prevent="sendText"
          @keydown.enter.meta.exact.prevent="sendText"
        />
        <div class="sk-type-hint">
          <el-icon><InfoFilled /></el-icon>
          文字会按原样键入到学生端「当前获得焦点」的窗口（如地址栏、输入框）。回车只换行、不发送，换行按普通换行符键入（不当作回车键）；点「键入」或 Ctrl+Enter 发送。
        </div>
        <div class="sk-preview-row">
          <span class="sk-spacer" />
          <el-button
            type="primary" size="small"
            :disabled="targetCount === 0 || !typeText.trim()"
            @click="sendText"
          >
            <el-icon><Promotion /></el-icon>键入
          </el-button>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onBeforeUnmount } from 'vue'
import { ElMessage } from 'element-plus'
import { Monitor, Promotion, VideoCamera, InfoFilled } from '@element-plus/icons-vue'
import { sendKeys } from '@/api/sysctl'

const props = withDefaults(defineProps<{
  targets: () => string[]
  targetCount: number
  variant?: 'full' | 'compact'
}>(), { variant: 'full' })

const tab = ref<'combo' | 'text'>('combo')
const tabOptions = [
  { label: '快捷键', value: 'combo' },
  { label: '键入文字', value: 'text' },
]

// 常用预设（combo 键名对齐客户端 _input_injector 词表）
const PRESETS: { title: string; items: { label: string; combo: string[] }[] }[] = [
  {
    title: '浏览 / 窗口',
    items: [
      { label: '刷新', combo: ['f5'] },
      { label: '全屏', combo: ['f11'] },
      { label: '退出/取消', combo: ['escape'] },
      { label: '关闭窗口', combo: ['alt', 'f4'] },
      { label: '切换窗口', combo: ['alt', 'tab'] },
      { label: '显示桌面', combo: ['win', 'd'] },
      { label: '任务管理器', combo: ['ctrl', 'shift', 'escape'] },
      { label: '后退', combo: ['alt', 'left'] },
      { label: '前进', combo: ['alt', 'right'] },
    ],
  },
  {
    title: '编辑',
    items: [
      { label: '全选', combo: ['ctrl', 'a'] },
      { label: '复制', combo: ['ctrl', 'c'] },
      { label: '粘贴', combo: ['ctrl', 'v'] },
      { label: '剪切', combo: ['ctrl', 'x'] },
      { label: '撤销', combo: ['ctrl', 'z'] },
      { label: '重做', combo: ['ctrl', 'y'] },
      { label: '保存', combo: ['ctrl', 's'] },
      { label: '打印', combo: ['ctrl', 'p'] },
    ],
  },
]

const MODIFIERS = [
  { key: 'ctrl', label: 'Ctrl' },
  { key: 'alt', label: 'Alt' },
  { key: 'shift', label: 'Shift' },
  { key: 'win', label: 'Win' },
] as const
const mods = reactive<Record<string, boolean>>({ ctrl: false, alt: false, shift: false, win: false })
const mainKey = ref('')

const KEY_OPTIONS: { label: string; keys: { label: string; value: string }[] }[] = [
  {
    label: '常用',
    keys: [
      { label: 'Enter', value: 'enter' }, { label: 'Esc', value: 'escape' },
      { label: 'Tab', value: 'tab' }, { label: 'Space 空格', value: 'space' },
      { label: 'Backspace 退格', value: 'backspace' }, { label: 'Delete 删除', value: 'delete' },
    ],
  },
  {
    label: '功能键',
    keys: Array.from({ length: 12 }, (_, i) => ({ label: `F${i + 1}`, value: `f${i + 1}` })),
  },
  {
    label: '方向 / 导航',
    keys: [
      { label: '↑ Up', value: 'up' }, { label: '↓ Down', value: 'down' },
      { label: '← Left', value: 'left' }, { label: '→ Right', value: 'right' },
      { label: 'Home', value: 'home' }, { label: 'End', value: 'end' },
      { label: 'PageUp', value: 'pageup' }, { label: 'PageDown', value: 'pagedown' },
    ],
  },
  {
    label: '字母',
    keys: 'abcdefghijklmnopqrstuvwxyz'.split('').map(c => ({ label: c.toUpperCase(), value: c })),
  },
  {
    label: '数字',
    keys: '0123456789'.split('').map(c => ({ label: c, value: c })),
  },
]

const customCombo = computed<string[]>(() => {
  const out: string[] = []
  for (const m of MODIFIERS) if (mods[m.key]) out.push(m.key)
  if (mainKey.value) out.push(mainKey.value)
  return out
})

const KEY_DISPLAY: Record<string, string> = {
  ctrl: 'Ctrl', alt: 'Alt', shift: 'Shift', win: 'Win',
  escape: 'Esc', enter: 'Enter', tab: 'Tab', space: 'Space', backspace: 'Backspace',
  delete: 'Delete', up: '↑', down: '↓', left: '←', right: '→',
  home: 'Home', end: 'End', pageup: 'PgUp', pagedown: 'PgDn',
}
function keyDisplay(k: string): string {
  if (KEY_DISPLAY[k]) return KEY_DISPLAY[k]
  if (/^f\d{1,2}$/.test(k)) return k.toUpperCase()
  return k.length === 1 ? k.toUpperCase() : k
}
function comboText(combo: string[]): string {
  return combo.map(keyDisplay).join(' + ')
}

// ---- 键盘捕获 ----
const capturing = ref(false)
function toggleCapture() {
  capturing.value ? stopCapture() : startCapture()
}
function startCapture() {
  capturing.value = true
  window.addEventListener('keydown', onCaptureKey, true)
}
function stopCapture() {
  capturing.value = false
  window.removeEventListener('keydown', onCaptureKey, true)
}
// 浏览器 KeyboardEvent → 内部键名
function mapEventKey(e: KeyboardEvent): string {
  const code = e.code
  if (/^Key([A-Z])$/.test(code)) return code.slice(3).toLowerCase()
  if (/^Digit(\d)$/.test(code)) return code.slice(5)
  if (/^Numpad(\d)$/.test(code)) return code.slice(6)
  if (/^F\d{1,2}$/.test(code)) return code.toLowerCase()
  const map: Record<string, string> = {
    Escape: 'escape', Enter: 'enter', Tab: 'tab', Space: 'space',
    Backspace: 'backspace', Delete: 'delete', Insert: 'insert',
    ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right',
    Home: 'home', End: 'end', PageUp: 'pageup', PageDown: 'pagedown',
    Minus: '-', Equal: '=', Slash: '/', Backslash: '\\', Period: '.', Comma: ',',
    Semicolon: ';', Quote: "'", BracketLeft: '[', BracketRight: ']', Backquote: '`',
  }
  return map[code] || ''
}
function onCaptureKey(e: KeyboardEvent) {
  e.preventDefault()
  e.stopPropagation()
  // 仅按下修饰键时不结束，等主键
  const key = mapEventKey(e)
  mods.ctrl = e.ctrlKey
  mods.alt = e.altKey
  mods.shift = e.shiftKey
  mods.win = e.metaKey
  if (key && !['ctrl', 'alt', 'shift', 'win'].includes(key)) {
    mainKey.value = key
    stopCapture()
  }
}
onBeforeUnmount(stopCapture)

// ---- 发送 ----
async function send(combo: string[]) {
  const ids = props.targets()
  if (!ids.length) { ElMessage.warning('没有可下发的设备'); return }
  if (!combo.length) return
  try {
    await sendKeys(ids, { combo })
    ElMessage.success(`已向 ${ids.length} 台发送 ${comboText(combo)}`)
  } catch {
    ElMessage.error('发送失败')
  }
}

const typeText = ref('')
async function sendText() {
  const ids = props.targets()
  if (!ids.length) { ElMessage.warning('没有可下发的设备'); return }
  const text = typeText.value
  if (!text.trim()) return
  try {
    await sendKeys(ids, { text })
    ElMessage.success(`已向 ${ids.length} 台键入文本`)
  } catch {
    ElMessage.error('发送失败')
  }
}
</script>

<style scoped>
.sk { display: flex; flex-direction: column; gap: 12px; }
.sk-top { display: flex; align-items: center; gap: 10px; }
.sk-target {
  display: inline-flex; align-items: center; gap: 4px;
  font-size: 12px; color: var(--el-text-color-secondary);
}

.sk-group { display: flex; flex-direction: column; gap: 8px; }
.sk-group-title { font-size: 12px; font-weight: 600; color: var(--el-text-color-secondary); }

.sk-chips { display: flex; flex-wrap: wrap; gap: 8px; }
.sk-chip {
  display: inline-flex; align-items: center; gap: 6px;
  height: auto; padding: 6px 10px;
}
.sk-chip-label { font-size: 13px; }
.sk-chip-keys {
  font-size: 11px; color: var(--el-text-color-secondary);
  background: var(--el-fill-color); border-radius: 4px; padding: 1px 5px;
}

.sk-builder { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.sk-mods { display: inline-flex; gap: 6px; }
.sk-mod { cursor: pointer; }
.sk-keysel { width: 160px; }

.sk-preview-row { display: flex; align-items: center; gap: 10px; }
.sk-preview {
  flex: 1 1 auto;
  font-size: 14px; font-weight: 600; color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
  border-radius: 8px; padding: 6px 12px;
  min-height: 20px;
}
.sk-preview.empty { color: var(--el-text-color-placeholder); font-weight: 400; background: var(--el-fill-color-lighter); }
.sk-spacer { flex: 1 1 auto; }

.sk-type-hint {
  display: flex; align-items: center; gap: 6px;
  font-size: 12px; color: var(--el-text-color-secondary);
}
</style>

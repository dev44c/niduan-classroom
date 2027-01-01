<!--
  「打开网页」共享组件，被仪表盘快捷弹窗(variant=full)与单设备指挥台(variant=compact)复用。

  能力：
    · 网址库（收藏夹）：服务端按老师账号存储，分组+图标，一键推送；常用靠前。
    · 模式：普通(默认浏览器多标签) / 锁定全屏(Chrome/Edge --kiosk)。
    · 自定义网址：多行=批量多标签；可「加入网址库」。
    · 最近：localStorage 记录最近推送过的自定义网址（快速复用）。
    · 收回：一键关闭学生端浏览器。

  下发目标由父组件通过 :targets (()=>string[]) 解析；:target-count 仅用于文案/禁用。
-->
<template>
  <div class="ow" :class="{ 'ow-compact': variant === 'compact' }">
    <!-- 顶部：模式 + 目标数 + 管理 -->
    <div class="ow-top">
      <el-segmented v-model="mode" :options="modeOptions" size="small" />
      <span class="ow-target">
        <el-icon><Monitor /></el-icon>
        {{ targetCount > 0 ? `${targetCount} 台` : '无目标设备' }}
      </span>
      <span class="ow-spacer" />
      <el-button
        v-if="variant === 'full'"
        text size="small" type="primary"
        @click="manageMode = !manageMode"
      >
        <el-icon><Setting /></el-icon>{{ manageMode ? '完成' : '管理网址库' }}
      </el-button>
    </div>
    <div v-if="mode === 'kiosk'" class="ow-kiosk-hint">
      <el-icon><Lock /></el-icon>
      全屏锁定模式：学生端以 Edge/Chrome 全屏打开，无法切换/关闭（未装 Chromium 浏览器时自动降级为普通打开）。
    </div>

    <!-- 网址库 -->
    <div class="ow-lib">
      <el-skeleton v-if="store.loading && !store.loaded" :rows="2" animated />
      <template v-else-if="store.items.length">
        <div v-for="grp in store.grouped" :key="grp.category" class="ow-group">
          <div class="ow-group-title">{{ grp.category }}</div>
          <div class="ow-grid">
            <div
              v-for="b in grp.items"
              :key="b.id"
              class="ow-card"
              :class="{ disabled: targetCount === 0 }"
              :title="b.url"
              @click="!manageMode && pushBookmark(b)"
            >
              <img
                v-if="iconOf(b) && !brokenIcons.has(b.id)"
                :src="iconOf(b)"
                class="ow-fav"
                alt=""
                loading="lazy"
                @error="brokenIcons.add(b.id)"
              />
              <span v-else class="ow-fav ow-fav-fallback">{{ letterOf(b) }}</span>
              <span class="ow-card-title">{{ b.title || b.url }}</span>
              <span v-if="manageMode" class="ow-card-ops" @click.stop>
                <el-icon class="op" title="编辑" @click="openEdit(b)"><Edit /></el-icon>
                <el-icon class="op danger" title="删除" @click="removeBookmark(b)"><Delete /></el-icon>
              </span>
            </div>
            <div v-if="manageMode" class="ow-card ow-card-add" @click="openAdd(grp.category)">
              <el-icon><Plus /></el-icon><span class="ow-card-title">添加</span>
            </div>
          </div>
        </div>
      </template>
      <div v-else class="ow-empty">
        <el-icon :size="22"><Collection /></el-icon>
        <span>网址库为空，下方输入网址后可「加入网址库」</span>
      </div>
      <div v-if="manageMode && !store.items.length" class="ow-lib-add-row">
        <el-button size="small" @click="openAdd()"><el-icon><Plus /></el-icon>添加网址</el-button>
      </div>
    </div>

    <!-- 自定义网址 -->
    <div class="ow-custom">
      <el-input
        v-model="customText"
        type="textarea"
        :rows="variant === 'compact' ? 2 : 3"
        resize="none"
        placeholder="输入网址，每行一个可批量打开多标签，例如：&#10;https://www.example.com&#10;jx.qooco.cn"
      />
      <div v-if="recent.length" class="ow-recent">
        <span class="ow-recent-label">最近</span>
        <el-tag
          v-for="r in recent" :key="r"
          size="small" class="ow-recent-tag" type="info"
          @click="customText = customText ? customText + '\n' + r : r"
        >{{ r }}</el-tag>
      </div>
      <div class="ow-custom-actions">
        <el-button
          type="primary" size="small"
          :disabled="targetCount === 0 || !parsedCustom.length"
          @click="pushCustom"
        >
          <el-icon><Promotion /></el-icon>推送{{ parsedCustom.length > 1 ? `（${parsedCustom.length}个）` : '' }}
        </el-button>
        <el-button
          size="small"
          :disabled="!parsedCustom.length"
          @click="openAddFromCustom"
        >
          <el-icon><Star /></el-icon>加入网址库
        </el-button>
        <span class="ow-spacer" />
        <el-button
          size="small" type="danger" plain
          :disabled="targetCount === 0"
          @click="doCloseBrowsers"
        >
          <el-icon><CircleClose /></el-icon>关闭浏览器
        </el-button>
      </div>
    </div>

    <!-- 新增/编辑对话框 -->
    <el-dialog
      v-model="editDialog"
      :title="editing ? '编辑网址' : '加入网址库'"
      width="420px"
      append-to-body
      @closed="resetForm"
    >
      <el-form :model="form" label-width="64px">
        <el-form-item label="名称">
          <el-input v-model="form.title" placeholder="可留空，默认用网址" maxlength="100" />
        </el-form-item>
        <el-form-item label="网址">
          <el-input v-model="form.url" placeholder="https://…" />
        </el-form-item>
        <el-form-item label="分组">
          <el-select
            v-model="form.category" filterable allow-create default-first-option
            placeholder="选择或新建分组" style="width: 100%"
          >
            <el-option v-for="c in store.categories" :key="c" :label="c" :value="c" />
            <el-option v-if="!store.categories.includes('常用')" label="常用" value="常用" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editDialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" :disabled="!form.url.trim()" @click="saveForm">
          保存
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Monitor, Setting, Lock, Edit, Delete, Plus, Collection,
  Promotion, Star, CircleClose,
} from '@element-plus/icons-vue'
import { useBookmarksStore } from '@/stores/bookmarks'
import { faviconFor, type Bookmark } from '@/api/bookmarks'
import { openUrlOnDevices, closeBrowsersOnDevices, type OpenUrlMode } from '@/api/sysctl'

const props = withDefaults(defineProps<{
  targets: () => string[]
  targetCount: number
  variant?: 'full' | 'compact'
}>(), { variant: 'full' })

const store = useBookmarksStore()

const mode = ref<OpenUrlMode>('normal')
const modeOptions = [
  { label: '普通', value: 'normal' },
  { label: '锁定全屏', value: 'kiosk' },
]
const manageMode = ref(false)
const brokenIcons = reactive(new Set<number>())

const customText = ref('')
const parsedCustom = computed(() =>
  customText.value.split('\n').map(s => s.trim()).filter(Boolean),
)

// ---- 最近（localStorage） ----
const RECENT_KEY = 'dashboard:openUrlHistory'
const RECENT_MAX = 8
const recent = ref<string[]>([])
function loadRecent() {
  try {
    const raw = localStorage.getItem(RECENT_KEY)
    const arr = raw ? JSON.parse(raw) : []
    if (Array.isArray(arr)) recent.value = arr.filter((x: unknown) => typeof x === 'string').slice(0, RECENT_MAX)
  } catch { /* ignore */ }
}
function pushRecent(urls: string[]) {
  const merged = [...urls, ...recent.value]
  recent.value = Array.from(new Set(merged)).slice(0, RECENT_MAX)
  try { localStorage.setItem(RECENT_KEY, JSON.stringify(recent.value)) } catch { /* ignore */ }
}

function iconOf(b: Bookmark): string {
  return (b.icon_url && b.icon_url.trim()) || faviconFor(b.url)
}
function letterOf(b: Bookmark): string {
  const s = (b.title || b.url || '?').replace(/^https?:\/\//, '')
  return s.trim().charAt(0).toUpperCase() || '?'
}

// ---- 推送 ----
async function push(urls: string[], bookmarkId?: number) {
  const ids = props.targets()
  if (!ids.length) { ElMessage.warning('没有可下发的设备'); return }
  if (!urls.length) return
  try {
    await openUrlOnDevices(ids, urls, mode.value)
    ElMessage.success(`已向 ${ids.length} 台推送${mode.value === 'kiosk' ? '（全屏锁定）' : ''}`)
    if (bookmarkId) store.touch(bookmarkId)
  } catch {
    ElMessage.error('推送失败')
  }
}
function pushBookmark(b: Bookmark) {
  if (props.targetCount === 0) return
  push([b.url], b.id)
}
function pushCustom() {
  const urls = parsedCustom.value
  push(urls)
  pushRecent(urls)
}

async function doCloseBrowsers() {
  const ids = props.targets()
  if (!ids.length) return
  try {
    await ElMessageBox.confirm(`关闭 ${ids.length} 台设备上的浏览器？`, '收回引导上网', { type: 'warning' })
  } catch { return }
  try {
    await closeBrowsersOnDevices(ids)
    ElMessage.success('关闭浏览器命令已发送')
  } catch {
    ElMessage.error('发送失败')
  }
}

// ---- 网址库增删改 ----
const editDialog = ref(false)
const editing = ref<Bookmark | null>(null)
const saving = ref(false)
const form = reactive({ title: '', url: '', category: '常用' })

function resetForm() {
  editing.value = null
  form.title = ''
  form.url = ''
  form.category = '常用'
}
function openAdd(category = '常用') {
  resetForm()
  form.category = category || '常用'
  editDialog.value = true
}
function openAddFromCustom() {
  resetForm()
  form.url = parsedCustom.value[0] || ''
  editDialog.value = true
}
function openEdit(b: Bookmark) {
  editing.value = b
  form.title = b.title
  form.url = b.url
  form.category = b.category || '常用'
  editDialog.value = true
}
async function saveForm() {
  const url = form.url.trim()
  if (!url) return
  saving.value = true
  try {
    const payload = { title: form.title.trim(), url, category: form.category.trim() || '常用' }
    if (editing.value) await store.update(editing.value.id, payload)
    else await store.add(payload)
    ElMessage.success(editing.value ? '已更新' : '已加入网址库')
    editDialog.value = false
  } catch {
    ElMessage.error('保存失败')
  } finally {
    saving.value = false
  }
}
async function removeBookmark(b: Bookmark) {
  try {
    await ElMessageBox.confirm(`删除「${b.title || b.url}」？`, '删除网址', { type: 'warning' })
  } catch { return }
  try {
    await store.remove(b.id)
    ElMessage.success('已删除')
  } catch {
    ElMessage.error('删除失败')
  }
}

onMounted(() => {
  store.load()
  loadRecent()
})
</script>

<style scoped>
.ow { display: flex; flex-direction: column; gap: 12px; }

.ow-top { display: flex; align-items: center; gap: 10px; }
.ow-target {
  display: inline-flex; align-items: center; gap: 4px;
  font-size: 12px; color: var(--el-text-color-secondary);
}
.ow-spacer { flex: 1 1 auto; }
.ow-kiosk-hint {
  display: flex; align-items: center; gap: 6px;
  font-size: 12px; color: var(--el-color-warning);
  background: var(--el-color-warning-light-9);
  border-radius: 8px; padding: 6px 10px;
}

/* 网址库 */
.ow-lib { display: flex; flex-direction: column; gap: 10px; }
.ow-group { display: flex; flex-direction: column; gap: 6px; }
.ow-group-title { font-size: 12px; font-weight: 600; color: var(--el-text-color-secondary); }
.ow-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(140px, 1fr));
  gap: 8px;
}
.ow-card {
  position: relative;
  display: flex; align-items: center; gap: 8px;
  padding: 8px 10px;
  border-radius: 10px;
  border: 1px solid var(--el-border-color-lighter);
  background: var(--el-fill-color-lighter);
  cursor: pointer;
  transition: all .15s;
  min-width: 0;
}
.ow-card:hover { border-color: var(--el-color-primary); background: var(--el-color-primary-light-9); }
.ow-card.disabled { opacity: .5; cursor: not-allowed; }
.ow-card.disabled:hover { border-color: var(--el-border-color-lighter); background: var(--el-fill-color-lighter); }
.ow-fav { width: 20px; height: 20px; flex: 0 0 auto; border-radius: 4px; object-fit: contain; }
.ow-fav-fallback {
  display: inline-flex; align-items: center; justify-content: center;
  font-size: 12px; font-weight: 700; color: #fff;
  background: linear-gradient(135deg, #5865f2, #4752c4);
}
.ow-card-title {
  flex: 1 1 auto; min-width: 0;
  font-size: 13px; color: var(--el-text-color-primary);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.ow-card-ops { display: inline-flex; gap: 6px; flex: 0 0 auto; }
.ow-card-ops .op { cursor: pointer; color: var(--el-text-color-secondary); }
.ow-card-ops .op:hover { color: var(--el-color-primary); }
.ow-card-ops .op.danger:hover { color: var(--el-color-danger); }
.ow-card-add { justify-content: center; color: var(--el-text-color-secondary); border-style: dashed; }

.ow-empty {
  display: flex; align-items: center; gap: 8px;
  font-size: 13px; color: var(--el-text-color-placeholder);
  padding: 10px; justify-content: center;
}
.ow-lib-add-row { display: flex; }

/* 自定义网址 */
.ow-custom { display: flex; flex-direction: column; gap: 8px; }
.ow-recent { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.ow-recent-label { font-size: 12px; color: var(--el-text-color-placeholder); }
.ow-recent-tag { cursor: pointer; max-width: 220px; overflow: hidden; text-overflow: ellipsis; }
.ow-custom-actions { display: flex; align-items: center; gap: 8px; }

/* 紧凑变体（单设备指挥台） */
.ow-compact .ow-grid { grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); }
</style>

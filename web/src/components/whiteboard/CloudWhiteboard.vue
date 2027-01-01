<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount, onMounted, onDeactivated, onActivated } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { whiteboardApi, type BoardSummary } from '@/api/whiteboard'
import { useWhiteboardCloud } from '@/composables/useWhiteboardCloud'
import WhiteboardEditor from './WhiteboardEditor.vue'
import WhiteboardShares from './WhiteboardShares.vue'
import WhiteboardRoomLobby from './WhiteboardRoomLobby.vue'
import { useIsMobile } from '@/utils/responsive'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const isMobile = useIsMobile(900)
const editorRef = ref<InstanceType<typeof WhiteboardEditor>>()
const initialRoomId = ref('')

function onMobileAction(cmd: string) {
  if (cmd === 'library') showLibrary()
  else if (cmd === 'share') sharing.value = true
  else if (cmd === 'collab') collaboration.value = true
}
const cloud = useWhiteboardCloud(whiteboardApi)
const { document: boardDocument, cloudId, revision, saving, opening, error, conflict, dirty } = cloud
const library = ref(false)
const sharing = ref(false)
const collaboration = ref(false)
const roomLobby = ref<InstanceType<typeof WhiteboardRoomLobby>>()
function closeCollaboration(done: () => void) { if (roomLobby.value?.mayClose() !== false) done() }
const items = ref<BoardSummary[]>([])
const total = ref(0)
const offset = ref(0)
const listing = ref(false)
const deleting = ref(false)
const listError = ref('')
const autoSave = ref(true)
const online = ref(navigator.onLine)
const active = ref(true)
let debounce: ReturnType<typeof setTimeout> | undefined
let alive = true
let listSerial = 0
const status = computed(() =>
  saving.value
    ? '保存中…'
    : !online.value
      ? '离线'
      : conflict.value
        ? '版本冲突'
        : !cloudId.value
          ? '未存云端'
          : dirty.value
            ? '待保存'
            : `已保存 v${revision.value}`,
)
const dotClass = computed(() =>
  saving.value || dirty.value ? 'warn' : !online.value || conflict.value ? 'err' : cloudId.value ? 'ok' : 'idle',
)

async function refreshList() {
  const serial = ++listSerial
  listing.value = true
  listError.value = ''
  try {
    const result = await whiteboardApi.list(offset.value)
    if (alive && serial === listSerial) { items.value = result.items; total.value = result.total }
  } catch { if (alive && serial === listSerial) listError.value = '白板库加载失败，请重试。' }
  finally { if (alive && serial === listSerial) listing.value = false }
}
function mayDiscard() {
  return !dirty.value || (!cloudId.value && !boardDocument.value.strokes.length) || window.confirm('当前修改尚未保存到云端。是否离开当前白板？请确认已保存本地文件。')
}
async function openBoard(id: string) {
  if (deleting.value || saving.value || opening.value || !mayDiscard()) return
  clearTimeout(debounce)
  if (await cloud.open(id)) library.value = false
}
function newBoard() {
  if (!mayDiscard()) return
  clearTimeout(debounce)
  cloud.reset()
}
async function save(copy = false) {
  if (!alive || !online.value || deleting.value) return
  clearTimeout(debounce)
  if (await cloud.save(copy)) { if (library.value) void refreshList() }
}
function showLibrary() { library.value = true; offset.value = 0; void refreshList() }
function paginate(step: number) { offset.value += step; void refreshList() }
function rename(value: string) { cloud.change({ ...boardDocument.value, title: value }) }
async function deleteBoard(item: BoardSummary) {
  if (deleting.value || saving.value || opening.value || !window.confirm(`删除云端白板“${item.title}”？云端笔迹将被移除。`)) return
  deleting.value = true
  clearTimeout(debounce)
  try {
    await whiteboardApi.delete(item.id, item.revision)
    if (!alive) return
    if (cloudId.value === item.id) cloud.reset(boardDocument.value)
    await refreshList()
  } catch { if (alive) listError.value = '删除未确认。可能已有新版本，请刷新白板库后重试。' }
  finally { deleting.value = false }
}
watch([boardDocument, saving, deleting, autoSave, online, active, cloudId, opening], () => {
  clearTimeout(debounce)
  if (active.value && autoSave.value && online.value && cloudId.value && dirty.value && !saving.value && !deleting.value && !opening.value && !error.value && !conflict.value) {
    debounce = setTimeout(() => void save(), 1500)
  }
})
async function handleRouteQuery() {
  if (!active.value) return
  const qBoardId = String(route.query.board_id || '').trim()
  const qRoomId = String(route.query.room_id || '').trim()
  if (!qBoardId && !qRoomId) {
    return
  }
  // 先清掉已消费的 query，避免切回标签页时重复触发
  const nextQuery = { ...route.query }
  delete nextQuery.board_id
  delete nextQuery.room_id
  void router.replace({ path: route.path, query: nextQuery })
  if (qBoardId && cloudId.value !== qBoardId) {
    await openBoard(qBoardId)
  }
  if (qRoomId) {
    initialRoomId.value = qRoomId
    collaboration.value = true
  }
}

watch(() => [route.query.board_id, route.query.room_id], ([bid, rid]) => {
  if (active.value && (bid || rid)) void handleRouteQuery()
})

function beforeUnload(event: BeforeUnloadEvent) {
  if (dirty.value && (cloudId.value || boardDocument.value.strokes.length)) { event.preventDefault(); event.returnValue = '' }
}
function networkChanged() { online.value = navigator.onLine }
onMounted(() => {
  window.addEventListener('beforeunload', beforeUnload)
  window.addEventListener('online', networkChanged)
  window.addEventListener('offline', networkChanged)
  void handleRouteQuery()
})
onBeforeRouteLeave(() => (!collaboration.value || roomLobby.value?.mayClose() !== false) && mayDiscard())
onActivated(() => { active.value = true; void handleRouteQuery() })
onDeactivated(() => { active.value = false; sharing.value = false; collaboration.value = false; clearTimeout(debounce) })
onBeforeUnmount(() => {
  alive = false
  clearTimeout(debounce)
  cloud.reset()
  window.removeEventListener('beforeunload', beforeUnload)
  window.removeEventListener('online', networkChanged)
  window.removeEventListener('offline', networkChanged)
})
</script>

<template>
  <div class="cloud-whiteboard">
    <div v-if="error" class="cloud-alert">
      <el-alert :title="error" type="warning" :closable="false" show-icon />
    </div>

    <div class="editor-space">
      <WhiteboardEditor
        ref="editorRef"
        :model-value="boardDocument"
        :readonly="opening"
        notice="云端保存在当前课堂服务器。支持多页黑板、双指缩放、分享只读链接与师生协作。"
        @update:model-value="cloud.change"
        @import-document="cloud.reset"
      >
        <template #top-left>
          <input
            class="cloud-title-input"
            :value="boardDocument.title"
            maxlength="100"
            aria-label="白板标题"
            :disabled="opening"
            @input="rename(($event.target as HTMLInputElement).value)"
          />
          <span class="cloud-badge" role="status" :title="status">
            <i class="dot" :class="dotClass" />
            <span class="badge-txt">{{ status }}</span>
          </span>
        </template>

        <template #menu-actions>
          <button type="button" class="cloud-menu-item" :disabled="saving || opening" @click="newBoard">
            <span>新建空白白板</span>
          </button>
          <button type="button" class="cloud-menu-item" :disabled="saving || opening" @click="showLibrary">
            <span>打开云端白板库</span>
          </button>
          <button type="button" class="cloud-menu-item" :disabled="!online || opening || conflict || saving" @click="save(false)">
            <span>{{ saving ? '正在保存到云端…' : '保存到云端' }}</span>
          </button>
          <button type="button" class="cloud-menu-item" :disabled="!online || saving || opening" @click="save(true)">
            <span>另存为云端副本</span>
          </button>
          <div class="cloud-menu-toggle">
            <span>云端自动保存</span>
            <button type="button" class="cloud-switch" :class="{ on: autoSave }" @click="autoSave = !autoSave" />
          </div>
          <div class="cloud-menu-sep" />
        </template>

        <template #top-right>
          <template v-if="!isMobile">
            <button type="button" class="pill-action" :disabled="saving || opening" title="云端白板库" @click="showLibrary">
              白板库
            </button>
            <button
              type="button"
              class="pill-action primary"
              :disabled="!online || opening || conflict || saving"
              title="保存到云端"
              @click="save(false)"
            >
              {{ saving ? '保存中…' : '保存' }}
            </button>
            <button
              type="button"
              class="pill-action"
              :disabled="!cloudId || !online || opening || deleting"
              title="先保存至云端后可分享只读链接给学生"
              @click="sharing = true"
            >
              分享
            </button>
            <button type="button" class="pill-action" :disabled="!online" title="协作课堂" @click="collaboration = true">
              协作
            </button>
          </template>
          <template v-else>
            <button
              type="button"
              class="pill-action primary"
              :disabled="!online || opening || conflict || saving"
              title="保存到云端"
              @click="save(false)"
            >
              {{ saving ? '保存中…' : '保存' }}
            </button>
            <el-dropdown trigger="click" @command="onMobileAction">
              <button type="button" class="pill-action" title="更多操作">更多 ▾</button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="library" :disabled="saving || opening">云端白板库</el-dropdown-item>
                  <el-dropdown-item command="share" :disabled="!cloudId || !online || opening || deleting">分享只读链接</el-dropdown-item>
                  <el-dropdown-item command="collab" :disabled="!online">协作课堂</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </template>
          <div class="pill-sep" />
        </template>
      </WhiteboardEditor>
    </div>

    <el-drawer v-model="sharing" title="分享给学生看" size="min(520px, 100vw)" destroy-on-close>
      <WhiteboardShares
        v-if="sharing && cloudId"
        :key="cloudId"
        :board-id="cloudId"
        :revision="revision"
        :can-create="!dirty && !saving && !opening && online && !conflict"
      />
    </el-drawer>

    <el-dialog v-model="collaboration" title="协作课堂" fullscreen destroy-on-close :before-close="closeCollaboration" @closed="initialRoomId = ''">
      <WhiteboardRoomLobby
        v-if="collaboration"
        ref="roomLobby"
        :board-id="cloudId"
        :revision="revision"
        :initial-room-id="initialRoomId"
        :can-create="!!cloudId && !dirty && !saving && !opening && online && !conflict"
      />
    </el-dialog>

    <el-drawer v-model="library" :title="auth.isAdmin ? '云端白板库（全部教师）' : '我的云端白板库'" size="min(520px, 100vw)">
      <div class="library-head">
        <el-button :loading="listing" @click="refreshList">刷新</el-button>
        <el-button type="primary" :disabled="saving || opening" @click="newBoard(); library = false">新建空白白板</el-button>
      </div>
      <el-alert v-if="listError" :title="listError" type="error" :closable="false" style="margin-top: 10px" />
      <el-empty v-if="!items.length && !listing && !listError" description="暂无已保存的白板" />
      <div v-for="item in items" :key="item.id" class="library-item">
        <div>
          <strong>{{ item.title }}</strong>
          <p>版本 {{ item.revision }} · {{ new Date(item.updated_at).toLocaleString() }}</p>
          <small v-if="auth.isAdmin">创建者：{{ item.created_by }}</small>
        </div>
        <div>
          <el-button :disabled="saving || opening || deleting" @click="openBoard(item.id)">打开</el-button>
          <el-button type="danger" text :disabled="saving || opening || deleting" @click="deleteBoard(item)">删除</el-button>
        </div>
      </div>
      <div v-if="total > 20" class="library-pages">
        <el-button :disabled="offset === 0 || listing" @click="paginate(-20)">上一页</el-button>
        <span>{{ offset + 1 }}–{{ Math.min(offset + 20, total) }} / {{ total }}</span>
        <el-button :disabled="offset + 20 >= total || listing" @click="paginate(20)">下一页</el-button>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.cloud-whiteboard {
  position: relative;
  width: 100%;
  height: 100%;
  min-height: 440px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.cloud-alert {
  position: absolute;
  top: 66px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 55;
  width: min(560px, calc(100% - 32px));
}
.editor-space {
  flex: 1;
  min-height: 0;
  width: 100%;
  height: 100%;
}

/* 融入悬浮玻璃胶囊的云端控件 */
.cloud-title-input {
  width: 168px;
  border: 0;
  background: transparent;
  color: #f1f5f2;
  font: inherit;
  font-size: 13.5px;
  font-weight: 600;
  padding: 4px 8px;
  border-radius: 8px;
  outline: none;
}
.cloud-title-input:hover,
.cloud-title-input:focus {
  background: rgba(255, 255, 255, 0.1);
}
.cloud-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  color: #9fb0a8;
  padding: 0 6px 0 2px;
  white-space: nowrap;
}
.cloud-badge .dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #64748b;
}
.cloud-badge .dot.ok { background: #34d399; box-shadow: 0 0 8px rgba(52, 211, 153, 0.7); }
.cloud-badge .dot.warn { background: #fbbf24; box-shadow: 0 0 8px rgba(251, 191, 36, 0.7); }
.cloud-badge .dot.err { background: #fb7185; box-shadow: 0 0 8px rgba(251, 113, 133, 0.7); }

.pill-action {
  height: 34px;
  padding: 0 11px;
  border: 0;
  border-radius: 9px;
  background: transparent;
  color: #f1f5f2;
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.14s ease;
}
.pill-action:hover { background: rgba(255, 255, 255, 0.12); }
.pill-action:disabled { opacity: 0.36; cursor: default; pointer-events: none; }
.pill-action.primary {
  background: rgba(56, 189, 248, 0.22);
  color: #bae6fd;
  font-weight: 600;
  box-shadow: inset 0 0 0 1px rgba(56, 189, 248, 0.45);
}
.pill-action.primary:hover { background: rgba(56, 189, 248, 0.34); }
.pill-sep {
  width: 1px;
  height: 22px;
  background: rgba(255, 255, 255, 0.14);
  margin: 0 2px;
}

.cloud-menu-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 10px;
  border: 0;
  border-radius: 9px;
  background: transparent;
  color: #f1f5f2;
  font: inherit;
  font-size: 13px;
  cursor: pointer;
  text-align: left;
  width: 100%;
}
.cloud-menu-item:hover { background: rgba(255, 255, 255, 0.1); }
.cloud-menu-item:disabled { opacity: 0.4; cursor: default; }
.cloud-menu-toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 10px;
  font-size: 12.5px;
  color: #f1f5f2;
}
.cloud-switch {
  position: relative;
  width: 36px;
  height: 20px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.2); /* intentional light: translucent track on dark glass dock */
  border: 0;
  cursor: pointer;
  padding: 0;
}
.cloud-switch::after {
  content: '';
  position: absolute;
  left: 2px;
  top: 2px;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: #fff; /* intentional light: switch thumb on dark glass dock */
  transition: transform 0.15s;
}
.cloud-switch.on { background: #0ea5e9; }
.cloud-switch.on::after { transform: translateX(16px); }
.cloud-menu-sep { height: 1px; background: rgba(255, 255, 255, 0.1); margin: 4px 0; }

.library-head { display: flex; gap: 8px; }
.library-item { display: flex; align-items: center; justify-content: space-between; gap: 14px; padding: 16px 0; border-bottom: 1px solid var(--el-border-color-light); }
.library-item strong { overflow-wrap: anywhere; }
.library-item p, .library-item small { font-size: 12px; color: var(--el-text-color-secondary); margin: 4px 0 0; }
.library-pages { display: flex; align-items: center; justify-content: space-between; margin-top: 16px; font-size: 12px; }

@media (max-width: 900px) {
  .cloud-title-input { width: 92px; min-width: 60px; max-width: 100%; }
  .badge-txt { display: none; }
  .pill-action { padding: 0 8px; font-size: 12px; }
}
</style>

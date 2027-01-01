<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { whiteboardSharesApi, type BoardShare } from '@/api/whiteboard'
const props = defineProps<{ boardId: string; revision: number; canCreate: boolean }>()
const localOnly = ['localhost', '127.0.0.1', '[::1]'].includes(window.location.hostname)
const items = ref<BoardShare[]>([])
const mode = ref('snapshot')
const duration = ref(3600)
const busy = ref(false)
const error = ref('')
const link = ref('')
const linkId = ref('')
let alive = true
let serial = 0
async function refresh() {
  const request = ++serial
  try {
    const data = await whiteboardSharesApi.list(props.boardId)
    if (alive && request === serial) items.value = data.items
  } catch { if (alive && request === serial) error.value = '分享列表加载失败，请刷新。' }
}
async function create() {
  if (busy.value || !props.canCreate || localOnly) return
  busy.value = true; error.value = ''; link.value = ''
  try {
    const { item } = await whiteboardSharesApi.create(props.boardId, props.revision, mode.value, duration.value)
    if (!alive) return
    const url = new URL('/whiteboard/share', window.location.origin)
    url.hash = item.token
    link.value = url.href; linkId.value = item.id
    await refresh()
  } catch { if (alive) error.value = '生成未确认。请刷新分享列表，撤销多余链接后重试；也请确认白板已保存且未超出分享数量限制。' }
  finally { if (alive) busy.value = false }
}
async function revoke(id: string) {
  if (busy.value) return
  busy.value = true; error.value = ''
  try {
    await whiteboardSharesApi.revoke(props.boardId, id)
    if (!alive) return
    if (linkId.value === id) link.value = ''
    await refresh()
  } catch { if (alive) error.value = '撤销未确认，请重试。' }
  finally { if (alive) busy.value = false }
}
async function copy() {
  try { await navigator.clipboard.writeText(link.value) }
  catch { error.value = '浏览器不支持自动复制，请选中链接手动复制。' }
}
onMounted(refresh)
onBeforeUnmount(() => { alive = false; link.value = '' })
</script>
<template>
  <div class="sharing">
    <p>持有链接的人均可查看，也可转发给其他人。链接不提供编辑权限。</p>
    <p>学生需能访问当前课堂服务器。链接只在生成时显示，请复制后自行分发。</p>
    <el-alert v-if="localOnly" title="当前使用本机地址。请改用学生能够访问的服务器 IP 或域名打开 WebUI，再生成分享链接。" type="warning" :closable="false" />
    <el-select v-model="mode" aria-label="分享内容"><el-option label="当前版本（后续修改不影响此分享）" value="snapshot" /><el-option label="跟随更新（跟随云端已保存内容）" value="live" /></el-select>
    <el-select v-model="duration" aria-label="链接有效期"><el-option label="15 分钟" :value="900" /><el-option label="1 小时" :value="3600" /><el-option label="24 小时" :value="86400" /></el-select>
    <p v-if="!canCreate">请先保存当前修改，再生成分享链接。</p>
    <el-button type="primary" :loading="busy" :disabled="!canCreate || localOnly" @click="create">生成只读链接</el-button>
    <el-alert v-if="error" :title="error" type="warning" :closable="false" />
    <div v-if="link"><el-input :model-value="link" readonly aria-label="只读分享链接" /><el-button @click="copy">复制链接</el-button></div>
    <div><strong>有效分享</strong><el-button text :disabled="busy" @click="refresh">刷新</el-button></div>
    <p v-if="!items.length">暂无有效分享。</p>
    <div v-for="item in items" :key="item.id" class="share-item">
      <span>{{ item.mode === 'snapshot' ? `当前版本 · ${item.revision}` : '跟随更新' }}<small>{{ new Date(item.expires_at * 1000).toLocaleString() }} 到期</small></span>
      <el-button type="danger" text :disabled="busy" @click="revoke(item.id)">撤销</el-button>
    </div>
    <small>撤销后，在线查看页会在下次检查时清空内容；已经拍照或另行保存的内容无法收回。</small>
  </div>
</template>
<style scoped>
.sharing { display: flex; flex-direction: column; gap: 12px; }.sharing p { margin: 0; line-height: 1.7; }
.share-item { display: flex; justify-content: space-between; align-items: center; padding: 12px 0; border-bottom: 1px solid var(--el-border-color-light); }
small { display: block; color: var(--el-text-color-secondary); line-height: 1.6; }
</style>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { roomsApi, type RoomSummary, type RoomClassChoice } from '@/api/whiteboardRooms'
import { createLatestRequest } from '@/utils/latestRequest'
import WhiteboardRoom from './WhiteboardRoom.vue'
const props = defineProps<{ boardId: string; revision: number; canCreate: boolean; initialRoomId?: string }>()
const rooms = ref<RoomSummary[]>([])
const classes = ref<RoomClassChoice[]>([])
const classSession = ref<number>()
const classesLoading = ref(false)
const classError = ref('')
let classRequest = 0
const roomsGuard = createLatestRequest()
const selected = ref(props.initialRoomId || '')
watch(() => props.initialRoomId, (val) => {
  if (val) selected.value = val
})
const busy = ref(false)
const error = ref('')
const child = ref<InstanceType<typeof WhiteboardRoom>>()
const transport = computed(() => roomsApi.teacher(selected.value))
let alive = true
async function refreshClasses() {
  const current = ++classRequest
  classesLoading.value = true; classError.value = ''
  try {
    const result = await roomsApi.classes()
    if (!alive || current !== classRequest) return
    classes.value = result
    if (classSession.value && !result.some(item => item.id === classSession.value)) {
      classSession.value = undefined
      classError.value = '此前选择的课堂已结束或不可访问，请重新选择。'
    }
  } catch { if (alive && current === classRequest) classError.value = '课堂列表加载失败，请刷新后再选择。' }
  finally { if (alive && current === classRequest) classesLoading.value = false }
}
async function refresh() {
  const token = roomsGuard.next()
  try {
    const result = await roomsApi.list()
    if (!alive || !roomsGuard.isCurrent(token)) return
    rooms.value = result
  } catch {
    if (alive && roomsGuard.isCurrent(token)) error.value = '协作列表加载失败。'
  }
}
async function create() {
  if (busy.value || !props.canCreate || classesLoading.value || classSession.value === undefined || classError.value) return
  busy.value = true; error.value = ''
  try { const result = await roomsApi.create(props.boardId, props.revision, classSession.value || undefined); if (alive) selected.value = result.id }
  catch { if (alive) { error.value = '创建未确认，请先刷新列表，避免重复创建。课堂可能已结束，或已达到 10 个临时房间上限。'; await Promise.all([refresh(), refreshClasses()]) } }
  finally { if (alive) busy.value = false }
}
function mayClose() { return !child.value?.pending || window.confirm('有未确认的协作操作，离开将丢失本地重试记录。仍要离开？') }
function back() { if (mayClose()) { selected.value = ''; void refresh(); void refreshClasses() } }
async function remove(id: string) {
  if (busy.value || !window.confirm('永久删除此临时协作副本？请确认已将成果保存到白板库。')) return
  busy.value = true
  try { await roomsApi.manage(id, 'delete'); if (alive) await refresh() }
  catch { if (alive) error.value = '删除未确认，请刷新列表后重试。' }
  finally { if (alive) busy.value = false }
}
onMounted(() => { void refresh(); void refreshClasses() })
onBeforeUnmount(() => { alive = false })
defineExpose({ mayClose })
</script>
<template>
  <div v-if="!selected">
    <p>从当前已保存白板创建独立协作副本，邀请临时参与者申请加入。</p>
    <el-select v-model="classSession" :loading="classesLoading" placeholder="选择绑定课堂或不绑定" aria-label="协作绑定课堂" style="width: min(440px, 100%); margin: 0 12px 12px 0" @change="classError = ''">
      <el-option label="不绑定课堂（需要手动结束）" :value="0" />
      <el-option v-for="item in classes" :key="item.id" :value="item.id" :label="`${item.title || item.class_name || '课堂'} · ${item.created_by} · #${item.id}`" />
    </el-select>
    <el-button :disabled="classesLoading || busy" @click="refreshClasses">刷新课堂</el-button>
    <p v-if="classSession">绑定后，下课或课堂删除会结束协作。参与者仍需教师核实审核，不会自动验证班级成员身份。教师仍可保存成果；延期上课不会自动延长创建时的协作截止时间。</p>
    <p v-else-if="classSession === 0">此房间不随下课结束，请主动结束协作；最长开放 24 小时。</p>
    <el-alert v-if="classError" :title="classError" type="warning" :closable="false" />
    <el-button type="primary" :disabled="!canCreate || !boardId || classesLoading || classSession === undefined || !!classError" :loading="busy" @click="create">新建协作课堂</el-button>
    <el-button @click="refresh">刷新列表</el-button>
    <el-alert v-if="error" :title="error" type="warning" :closable="false" />
    <p v-if="!canCreate">请先保存白板；已有协作仍可从下面继续。</p>
    <div v-for="item in rooms" :key="item.id" class="room-item">
      <span>{{ new Date(item.created_at * 1000).toLocaleString() }} · {{ item.owner_name }} · {{ item.closed || item.expires_at * 1000 <= Date.now() ? '已结束' : '进行中' }}<small>{{ item.class_session_id ? `绑定课堂：${item.class_title} #${item.class_session_id}` : '未绑定课堂 · 手动结束' }}</small></span>
      <el-button @click="selected = item.id">打开</el-button>
      <el-button v-if="item.closed || item.expires_at * 1000 <= Date.now()" type="danger" text :disabled="busy" @click="remove(item.id)">删除临时副本</el-button>
    </div>
  </div>
  <template v-else><el-button @click="back">返回协作列表</el-button><WhiteboardRoom ref="child" :key="selected" :room-id="selected" teacher :transport="transport" /></template>
</template>
<style scoped>.room-item { display: flex; align-items: center; justify-content: space-between; padding: 14px 0; border-bottom: 1px solid var(--el-border-color-light); }small { display: block; color: var(--el-text-color-secondary); margin-top: 6px; }</style>

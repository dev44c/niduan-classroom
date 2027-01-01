<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { roomsApi, type RoomTransport } from '@/api/whiteboardRooms'
import { useWhiteboardRoom } from '@/composables/useWhiteboardRoom'
import WhiteboardEditor from './WhiteboardEditor.vue'

const props = defineProps<{ roomId: string; teacher: boolean; transport: RoomTransport }>()
const room = useWhiteboardRoom(props.transport)
const { document, state, error, busy, pending, writable } = room
const actionBusy = ref(false)
const actionError = ref('')
const invitation = ref('')
const exported = ref(false)
let alive = true
const localOnly = ['localhost', '127.0.0.1', '[::1]'].includes(window.location.hostname)
const description = computed(() => state.value?.closed ? (state.value.close_reason?.startsWith('class_') ? '绑定课堂已结束，协作已停止。教师可保存成果。' : '协作已结束，请保存成果。') : state.value?.status === 'pending'
  ? '申请已提交，等待教师核实并允许加入。' : writable.value ? '可以书写 · 完成一笔后同步给其他人'
  : '只读 · 等待教师开放书写或操作确认')
async function manage(action: string, participant = '') {
  if (actionBusy.value) return
  if (action === 'close' && !window.confirm('结束协作？所有参与者将停止访问，随后可保存协作成果。')) return
  actionBusy.value = true; actionError.value = ''
  try {
    const result = await roomsApi.manage(props.roomId, action, participant)
    if (!alive) return
    if (result.token) invitation.value = `${window.location.origin}/whiteboard/join#${props.roomId}.${result.token}`
    if (action === 'close') invitation.value = ''
    await room.refresh()
  } catch { if (alive) actionError.value = '操作未确认，请刷新状态后重试。' }
  finally { if (alive) actionBusy.value = false }
}
async function saveResult() {
  if (actionBusy.value) return
  actionBusy.value = true; actionError.value = ''
  try { await roomsApi.export(props.roomId); if (alive) exported.value = true }
  catch { if (alive) actionError.value = '保存未确认，请重试。也可保存本地文件保留成果。' }
  finally { if (alive) actionBusy.value = false }
}
function clearAll() {
  if (window.confirm('清空所有人的笔迹？此操作不可撤销。')) void room.send({ kind: 'clear' })
}
function unload(event: BeforeUnloadEvent) {
  if (pending.value) { event.preventDefault(); event.returnValue = '' }
}
function visibility() { if (window.document.hidden) room.stop(); else room.start() }
onMounted(() => { visibility(); window.addEventListener('beforeunload', unload); window.document.addEventListener('visibilitychange', visibility) })
onBeforeUnmount(() => { alive = false; room.stop(); invitation.value = ''; window.removeEventListener('beforeunload', unload); window.document.removeEventListener('visibilitychange', visibility) })
defineExpose({ pending })
</script>
<template>
  <div class="room">
    <p v-if="state?.class_session_id">绑定课堂：{{ state.class_title }} · #{{ state.class_session_id }} · 下课后自动结束协作</p>
    <p role="status">{{ description }}</p>
    <el-alert v-if="error || actionError" :title="error || actionError" type="warning" :closable="false" />
    <div class="controls">
      <el-button v-if="pending" :loading="busy" @click="room.send()">重试未确认操作</el-button>
      <el-button v-if="pending" :disabled="busy" @click="room.cancelPending()">取消重试并重新同步</el-button>
      <el-button :disabled="!writable || actionBusy" @click="room.send({ kind: 'undo' })">撤销我的上一笔</el-button>
      <template v-if="teacher">
        <el-button :disabled="!writable || actionBusy" @click="clearAll">清空全板</el-button>
        <el-button :disabled="state?.closed || actionBusy || localOnly" @click="manage('invite')">生成新邀请链接</el-button>
        <el-button :disabled="state?.closed || actionBusy" @click="manage(state?.enabled ? 'pause' : 'enable')">{{ state?.enabled ? '暂停学生书写' : '开放学生书写' }}</el-button>
        <el-button type="danger" :disabled="state?.closed || actionBusy || busy || !!pending" @click="manage('close')">结束协作</el-button>
        <el-button type="primary" :disabled="!state?.closed || actionBusy || exported" @click="saveResult">{{ exported ? '已保存到白板库' : '保存协作成果' }}</el-button>
      </template>
    </div>
    <p v-if="teacher && localOnly">请用学生可访问的服务器 IP 或域名打开 WebUI，再生成邀请链接。</p>
    <div v-if="teacher && invitation"><p>复制后自行分发。新链接会使旧邀请失效，已加入的参与者不受影响。</p><el-input :model-value="invitation" readonly aria-label="协作邀请链接" /></div>
    <div class="workspace">
      <section v-if="document"><WhiteboardEditor :model-value="document" :readonly="!writable || actionBusy" collaborative :allow-eraser="teacher" :allow-files="teacher && !!state?.closed" :notice="description"
        @stroke="stroke => room.send({ kind: 'add', stroke })" /></section>
      <div v-else class="empty">{{ error || description }}</div>
      <aside v-if="teacher">
        <strong>加入申请与参与者</strong><p>姓名由参与者填写，未经学生账号验证。请核实本人后允许加入。</p>
        <div v-for="person in state?.participants" :key="person.id" class="person">
          <span>{{ person.name }} · {{ person.id.slice(0, 6) }}<small>{{ person.status === 'pending' ? '等待审核' : person.status === 'approved' ? '已允许加入' : '已移除' }}</small></span>
          <el-button v-if="person.status === 'pending'" :disabled="actionBusy || state?.closed" @click="manage('approve', person.id)">允许</el-button>
          <el-button v-if="person.status !== 'removed'" text type="danger" :disabled="actionBusy || state?.closed" @click="manage('remove', person.id)">移除</el-button>
        </div>
      </aside>
    </div>
    <small v-if="teacher">这是原白板的独立协作副本。关闭窗口不会结束协作。{{ state?.class_session_id ? '下课时自动结束，且不晚于创建时的截止时间。' : '未绑定课堂，需手动结束；最长开放 24 小时。' }}到期 7 天后临时成果可能被清理，请及时保存到白板库。</small>
  </div>
</template>
<style scoped>
.room { display: flex; flex-direction: column; gap: 12px; }.room p { margin: 0; line-height: 1.6; }.controls { display: flex; flex-wrap: wrap; gap: 8px; }
.workspace { display: flex; flex-wrap: wrap; gap: 16px; }section { flex: 1; min-width: min(100%, 500px); height: 65dvh; min-height: 340px; }
aside { width: 260px; max-height: 65dvh; overflow-y: auto; }.person { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; padding: 12px 0; border-bottom: 1px solid var(--el-border-color-light); }.person span { overflow-wrap: anywhere; }
small, aside p { display: block; font-size: 12px; color: var(--el-text-color-secondary); }.empty { min-height: 240px; margin: auto; }
</style>

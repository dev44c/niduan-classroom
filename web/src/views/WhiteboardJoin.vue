<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { participantRoomsApi, participantToken } from '@/api/whiteboardRooms'
import WhiteboardRoom from '@/components/whiteboard/WhiteboardRoom.vue'
const parts = window.location.hash.slice(1).split('.')
const valid = parts.length === 2 && /^[a-f0-9]{32}$/.test(parts[0]) && /^[A-Za-z0-9_-]{43}$/.test(parts[1])
const token = participantToken()
const name = ref('')
const busy = ref(false)
const joined = ref(false)
const error = ref('')
const transport = computed(() => participantRoomsApi.transport(parts[0], token))
let alive = true
async function join() {
  if (!valid || busy.value || !name.value.trim()) return
  busy.value = true; error.value = ''
  try { await participantRoomsApi.join(parts[0], parts[1], token, name.value.trim()); if (alive) joined.value = true }
  catch { if (alive) error.value = '申请未确认。请重试；若链接已失效或名额已满，请联系教师。' }
  finally { if (alive) busy.value = false }
}
onBeforeUnmount(() => { alive = false })
</script>
<template>
  <main class="join-room" :class="{ 'is-joined': joined }">
    <h2 class="join-title">白板协作课堂</h2>
    <p v-if="!valid">邀请链接无效，请向教师获取新的链接。</p>
    <template v-else-if="!joined">
      <p>填写姓名后等待教师审核。此为临时参与身份，不会切换或使用教师登录账号。</p>
      <div class="join-form">
        <el-input v-model="name" maxlength="32" placeholder="你的姓名" aria-label="参与者姓名" @keyup.enter="join" />
        <el-button type="primary" :loading="busy" :disabled="!name.trim()" @click="join">申请加入</el-button>
      </div>
      <el-alert v-if="error" :title="error" type="warning" :closable="false" />
    </template>
    <div v-else class="join-board-wrap">
      <WhiteboardRoom :room-id="parts[0]" :teacher="false" :transport="transport" />
    </div>
    <p class="join-footnote">临时身份只保留在当前页面；刷新或关闭后需要重新申请加入。</p>
  </main>
</template>
<style scoped>
.join-room {
  padding: 20px;
  min-height: 100vh;
  min-height: 100dvh;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.join-room.is-joined {
  height: 100vh;
  height: 100dvh;
  overflow: hidden;
}

.join-title {
  margin: 0;
}

.join-form {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
}

.join-form .el-input {
  flex: 1 1 220px;
  max-width: 320px;
}

.join-board-wrap {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.join-board-wrap > :deep(*) {
  flex: 1;
  min-height: 0;
}

.join-footnote {
  margin: 0;
  font-size: 12px;
  color: var(--text-muted);
}

@media (max-width: 640px) {
  .join-room {
    padding: 10px;
  }

  .join-form .el-input {
    max-width: 100%;
    flex-basis: 100%;
  }
}
</style>

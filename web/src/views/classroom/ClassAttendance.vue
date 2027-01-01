<template>
  <div class="class-attendance">
    <el-tabs v-model="activeTab" type="border-card">
      <el-tab-pane label="当前课堂" name="current">
        <ClassSession />
      </el-tab-pane>
      <el-tab-pane label="历史课堂" name="history">
        <HistorySessionsTab />
      </el-tab-pane>
      <el-tab-pane label="学生考勤" name="student">
        <StudentAttendanceTab ref="studentTabRef" />
      </el-tab-pane>
      <el-tab-pane label="考勤总览" name="overview">
        <AttendanceOverviewTab @open-student="onOpenStudent" />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup lang="ts">
import { nextTick, onMounted, ref, watch } from 'vue'
import ClassSession from '@/views/ClassSession.vue'
import HistorySessionsTab from '@/views/classroom/HistorySessionsTab.vue'
import StudentAttendanceTab from '@/views/classroom/StudentAttendanceTab.vue'
import AttendanceOverviewTab from '@/views/classroom/AttendanceOverviewTab.vue'
import { getActiveSession } from '@/api/classSession'
import { createLatestRequest } from '@/utils/latestRequest'

// 标签页 keep-alive 依赖显式组件名，勿删
defineOptions({ name: 'ClassAttendance' })

// 智能默认标签：有进行中的课堂落在「当前课堂」（上课时打开无闪烁），
// 否则落到「历史课堂」（无课时多在回看记录）。
const activeTab = ref('current')
const initialTabGuard = createLatestRequest()

// 考勤总览「常缺勤名单」点击学生 → 切到学生考勤标签并填充查询
const studentTabRef = ref<InstanceType<typeof StudentAttendanceTab> | null>(null)
async function onOpenStudent(studentId: string) {
  initialTabGuard.invalidate()
  activeTab.value = 'student'
  await nextTick()
  studentTabRef.value?.openStudent(studentId)
}

watch(activeTab, () => {
  initialTabGuard.invalidate()
})

onMounted(async () => {
  const token = initialTabGuard.next()
  try {
    const res = (await getActiveSession()) as any
    if (!initialTabGuard.isCurrent(token)) return
    if (!res?.active) activeTab.value = 'history'
  } catch {
    if (!initialTabGuard.isCurrent(token)) return
    activeTab.value = 'history'
  }
})
</script>

<style scoped>
.class-attendance {
  padding: 16px;
}

@media (max-width: 700px) {
  .class-attendance { padding: 8px; }
  .class-attendance :deep(.el-tabs__content) { padding: 12px; }
  .class-attendance :deep(.el-tabs__item) { padding: 0 12px; }
}
</style>

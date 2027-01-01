<template>
  <el-dialog
    :model-value="modelValue"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
    title="课堂详情 / 考勤编辑"
    width="1120px"
    :close-on-click-modal="false"
    append-to-body
    destroy-on-close
  >
    <!-- Loading skeleton -->
    <div v-if="loading" v-loading="true" style="min-height: 200px" />

    <!-- 加载失败（含课堂已被删除）：给出明确提示而不是空白弹窗 -->
    <el-result
      v-else-if="!detail"
      icon="warning"
      :title="loadError || '加载课堂详情失败'"
      :sub-text="loadErrorIs404 ? '该课堂记录可能已被删除，相关入口（排课表课次 / 补课关联）仍保留引用。' : ''"
    >
      <template #extra>
        <el-button v-if="navStack.length" @click="goBack">返回上一课堂</el-button>
        <el-button type="primary" @click="loadDetail">重新加载</el-button>
      </template>
    </el-result>

    <template v-else>
      <!-- Header: title + class + status -->
      <div class="session-header">
        <div class="session-header__info">
          <el-button
            v-if="navStack.length"
            size="small"
            text
            class="nav-back-btn"
            @click="goBack"
          >
            <el-icon style="margin-right: 2px"><ArrowLeft /></el-icon>返回
          </el-button>
          <span class="session-header__title">{{ detail.session.title || '(无标题)' }}</span>
          <span class="session-header__class" v-if="detail.session.class_name">
            · {{ detail.session.class_name }}
          </span>
          <el-tag
            :type="detail.session.status === 'active' ? 'success' : 'info'"
            size="small"
            style="margin-left: 10px"
          >
            {{ detail.session.status === 'active' ? '进行中' : '已结束' }}
          </el-tag>
        </div>
        <el-button size="small" @click="openEditInfo">编辑课堂信息</el-button>
      </div>

      <!-- Closed-session warning banner -->
      <el-alert
        v-if="detail.session.status === 'closed'"
        type="warning"
        :closable="false"
        show-icon
        style="margin-bottom: 12px"
      >
        <template #title>
          正在查看已结束课堂，修改将写入审计
        </template>
      </el-alert>

      <!-- Stats summary -->
      <div class="stats-row">
        <el-tooltip
          v-for="s in statItems"
          :key="s.label"
          :content="s.tip || ''"
          :disabled="!s.tip"
          placement="top"
        >
          <span class="stats-item">
            <span class="stats-item__label">{{ s.label }}：</span>
            <span :style="{ color: s.color, fontWeight: s.strong ? 600 : 400 }">{{ s.value }}</span>
          </span>
        </el-tooltip>
      </div>

      <!-- Status filter -->
      <div class="roster-toolbar">
        <span class="roster-toolbar__label">状态筛选：</span>
        <el-select
          v-model="statusFilter"
          multiple
          collapse-tags
          collapse-tags-tooltip
          clearable
          size="small"
          placeholder="全部状态"
          style="width: 300px"
        >
          <el-option
            v-for="opt in statusFilterOptions"
            :key="opt.value"
            :label="opt.label"
            :value="opt.value"
          />
        </el-select>
        <span class="roster-toolbar__count muted">
          显示 {{ displayedRoster.length }} / 共 {{ (detail.roster || []).length }}
        </span>
        <el-button
          size="small"
          type="primary"
          plain
          :loading="tableLoading"
          @click="addStudentVisible = true"
        >
          添加学员
        </el-button>
      </div>

      <!-- Roster table (默认已签到置顶，其余在后；可按状态多选筛选) -->
      <el-table
        :data="displayedRoster"
        height="420"
        size="small"
        stripe
        v-loading="tableLoading"
        :empty-text="rosterEmptyText"
      >
        <el-table-column prop="student_id" label="学号" width="110" />
        <el-table-column label="姓名" width="110" show-overflow-tooltip>
          <template #default="{ row }: { row: RosterEntry }">
            {{ row.student_name }}
            <el-tag v-if="row.is_temp" size="small" type="warning">临时</el-tag>
          </template>
        </el-table-column>

        <!-- 绑定设备 / 签到时间 / 解绑时间（含教师手动解绑） -->
        <el-table-column label="绑定设备" min-width="140" show-overflow-tooltip>
          <template #default="{ row }: { row: RosterEntry }">
            <span :class="{ muted: !row.device_id }">{{ deviceNameById(row.device_id) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="签到时间" width="140">
          <template #default="{ row }: { row: RosterEntry }">
            <span :class="{ muted: !row.bound_at }">{{ fmtTime(row.bound_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="签退" width="130">
          <template #default="{ row }: { row: RosterEntry }">
            <template v-if="row.checked_out_at">
              <span>{{ fmtTime(row.checked_out_at) }}</span>
            </template>
            <el-tag
              v-else-if="detail.session.checkout_status && detail.session.checkout_status !== 'none' && row.has_checkin"
              type="warning"
              size="small"
            >未签退</el-tag>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
        <el-table-column label="解绑时间" width="160">
          <template #default="{ row }: { row: RosterEntry }">
            <template v-if="row.unbound_at">
              <div>{{ fmtTime(row.unbound_at) }}</div>
              <div class="muted unbind-note">{{ unbindNote(row) }}</div>
            </template>
            <el-tag v-else-if="row.has_checkin" type="success" size="small">绑定中</el-tag>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>

        <!-- Status: tag + select -->
        <el-table-column label="状态" width="200">
          <template #default="{ row }: { row: RosterEntry }">
            <div class="status-cell">
              <el-tag
                :type="displayStatusTagType(row.display_status)"
                size="small"
                style="min-width: 58px; text-align: center"
              >
                {{ displayStatusLabel(row.display_status) }}
              </el-tag>
              <el-select
                :model-value="row.status || 'auto'"
                size="small"
                style="width: 108px"
                :disabled="tableLoading"
                @change="(v: RosterManualStatus) => onStatusChange(row, v)"
              >
                <el-option label="自动" value="auto" />
                <el-option label="补签" value="present" />
                <el-option label="缺勤" value="absent" />
                <el-option label="请假" value="leave" />
                <el-option label="迟到" value="late" />
                <el-option label="早退" value="early_leave" />
              </el-select>
            </div>
          </template>
        </el-table-column>

        <!-- Makeup column -->
        <el-table-column label="补课" min-width="180">
          <template #default="{ row }: { row: RosterEntry }">
            <div class="makeup-cell">
              <template v-if="row.display_status === 'makeup'">
                <el-button
                  size="small"
                  type="danger"
                  plain
                  :loading="tableLoading"
                  @click="onUnmarkMakeup(row)"
                >
                  取消补课
                </el-button>
                <span v-if="row.makeup_of?.length" class="muted makeup-refs">
                  补:<el-link
                    v-for="m in row.makeup_of"
                    :key="m.session_id"
                    type="primary"
                    :underline="false"
                    class="makeup-jump"
                    title="查看该节课详情"
                    @click="openLinkedSession(m.session_id)"
                  >《{{ m.title || '未命名' }}》</el-link>
                </span>
                <div v-if="row.made_up_by" class="muted makeup-refs">
                  已补·<el-link
                    type="primary"
                    :underline="false"
                    class="makeup-jump"
                    title="查看该节课详情"
                    @click="openLinkedSession(row.made_up_by!.makeup_session_id)"
                  >《{{ row.made_up_by.title || '未命名' }}》</el-link>
                </div>
              </template>
              <template v-else-if="row.made_up_by">
                <div class="makeup-done">
                  <el-tag type="primary" size="small">已补课</el-tag>
                  <span class="muted makeup-refs">
                    在<el-link
                      type="primary"
                      :underline="false"
                      class="makeup-jump"
                      title="查看补课那节课的详情"
                      @click="openLinkedSession(row.made_up_by!.makeup_session_id)"
                    >《{{ row.made_up_by.title || '未命名' }}》</el-link>补课
                  </span>
                </div>
                <el-button
                  size="small"
                  type="danger"
                  plain
                  :loading="tableLoading"
                  @click="onUnmarkMakeupOrigin(row)"
                >
                  取消补课
                </el-button>
              </template>
              <template v-else>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :loading="tableLoading"
                  @click="openMakeupPicker(row)"
                >
                  标记补课
                </el-button>
              </template>
            </div>
          </template>
        </el-table-column>

        <!-- Note column（点击即可添加 / 修改，空串保存 = 清除） -->
        <el-table-column prop="note" label="备注" min-width="120" show-overflow-tooltip>
          <template #default="{ row }: { row: RosterEntry }">
            <span
              class="note-cell"
              :class="{ muted: true, 'note-cell--empty': !row.note }"
              title="点击编辑备注"
              @click="onEditNote(row)"
            >
              {{ row.note || '添加备注' }}
              <el-icon class="note-edit-ico"><EditPen /></el-icon>
            </span>
          </template>
        </el-table-column>

        <!-- 移除：硬删该生在本课的签到 + 名册行（误签纠错） -->
        <el-table-column label="操作" width="84" fixed="right">
          <template #default="{ row }: { row: RosterEntry }">
            <el-button
              size="small"
              text
              type="danger"
              :loading="tableLoading"
              @click="onRemoveMember(row.student_id, row.student_name)"
            >
              移除
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <!-- 历史兼容：新签到会自动进入临时名册；这里只显示旧的未入名册签到记录。 -->
      <template v-if="extras.length > 0">
        <div class="extras-header">
          <span class="extras-title">历史临时签到（未入名册） {{ extras.length }} 人</span>
        </div>
        <el-table :data="extras" size="small" stripe max-height="220">
          <el-table-column prop="student_id" label="学号" width="120" />
          <el-table-column prop="student_name" label="姓名" width="110" show-overflow-tooltip />
          <el-table-column prop="student_class" label="原班级" width="110" show-overflow-tooltip />
          <el-table-column label="绑定设备" min-width="140" show-overflow-tooltip>
            <template #default="{ row }: { row: SessionBinding }">{{ deviceNameById(row.device_id) }}</template>
          </el-table-column>
          <el-table-column label="签到时间" min-width="150">
            <template #default="{ row }: { row: SessionBinding }">{{ fmtTime(row.bound_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="80" fixed="right">
            <template #default="{ row }: { row: SessionBinding }">
              <el-button
                size="small"
                text
                type="danger"
                :loading="tableLoading"
                @click="onRemoveMember(row.student_id, row.student_name)"
              >
                移除
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </template>
    </template>

    <template #footer>
      <el-button v-if="detail" @click="onExportCsv">导出 CSV</el-button>
      <el-button @click="emit('update:modelValue', false)">关闭</el-button>
    </template>
  </el-dialog>

  <!-- Edit basic info sub-dialog -->
  <el-dialog
    v-model="editInfoVisible"
    title="编辑课堂信息"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
    destroy-on-close
  >
    <el-form :model="editForm" label-width="90px">
      <el-form-item label="课堂标题">
        <el-input v-model="editForm.title" placeholder="(可选)" clearable />
      </el-form-item>
      <el-form-item label="班级名称">
        <el-select
          v-model="editForm.class_names"
          multiple
          filterable
          allow-create
          default-first-option
          clearable
          placeholder="(可选，可多选并班)"
          style="width: 100%"
        >
          <el-option v-for="c in editClassList" :key="c" :label="c" :value="c" />
        </el-select>
        <div class="muted" style="font-size: 12px">
          切换班级会重建应到名册（多班取并集去重）；已签到/已标记的学生保留。
        </div>
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="editInfoVisible = false">取消</el-button>
      <el-button type="primary" :loading="editInfoLoading" @click="submitEditInfo">保存</el-button>
    </template>
  </el-dialog>

  <!-- MakeupPickerDialog -->
  <MakeupPickerDialog
    v-model="picker.visible"
    :session-id="activeSessionId"
    :student-id="picker.studentId"
    :student-name="picker.studentName"
    @done="onMakeupDone"
  />

  <!-- 添加学员（学生库补录 / 临时占位学员，可选绑定空闲座位） -->
  <RosterAddStudentDialog
    v-model="addStudentVisible"
    :session-id="activeSessionId"
    :existing-ids="rosterStudentIds"
    :device-options="freeSeatOptions"
    @done="onRosterAddDone"
  />
</template>

<script setup lang="ts">
import { ref, reactive, computed, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ArrowLeft, EditPen } from '@element-plus/icons-vue'
import {
  getSessionDetail,
  markAttendance,
  setAttendanceNote,
  editSession,
  unmarkMakeup,
  unmarkMakeupOrigin,
  downloadSessionCsv,
  removeSessionMember,
  type SessionDetailResponse,
  type SessionBinding,
  type RosterEntry,
  type RosterManualStatus,
  type RosterDisplayStatus,
} from '@/api/classSession'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'
import { listStudentClasses } from '@/api/students'
import { createLatestRequest } from '@/utils/latestRequest'
import MakeupPickerDialog from '@/components/common/MakeupPickerDialog.vue'
import RosterAddStudentDialog from '@/components/common/RosterAddStudentDialog.vue'

// ── Props / Emits ──────────────────────────────────────────────────────────
const props = defineProps<{
  modelValue: boolean
  sessionId: number
}>()

const emit = defineEmits<{
  'update:modelValue': [val: boolean]
  'changed': []
}>()

// ── State ──────────────────────────────────────────────────────────────────
const loading = ref(false)
const tableLoading = ref(false)
const detail = ref<SessionDetailResponse | null>(null)
const loadError = ref('')
const loadErrorIs404 = ref(false)
const devicesStore = useDevicesStore()

// ── 弹窗内课堂跳转（补课关联 ↔ 原课）────────────────────────────────────────
// 点击「补:《…》/ 在《…》补课」时在当前弹窗内切换到目标课堂，navStack 支持返回。
const navSessionId = ref(0)
const navStack = ref<number[]>([])
const activeSessionId = computed(() => navSessionId.value || props.sessionId)

function openLinkedSession(sessionId: number) {
  const target = Number(sessionId || 0)
  if (!target || target === activeSessionId.value) return
  navStack.value.push(activeSessionId.value)
  navSessionId.value = target
  statusFilter.value = []
  loadDetail()
}

function goBack() {
  const prev = navStack.value.pop()
  if (!prev) return
  navSessionId.value = prev === props.sessionId ? 0 : prev
  statusFilter.value = []
  loadDetail()
}

// Edit info sub-dialog
const editInfoVisible = ref(false)
const editInfoLoading = ref(false)
const editForm = reactive({ title: '', class_names: [] as string[] })
const editClassList = ref<string[]>([])

/** 从 session 行取有效班级列表：class_names JSON 优先，空则回退单值 class_name。 */
function classNamesOf(s: { class_name?: string; class_names?: string } | null | undefined): string[] {
  if (!s) return []
  try {
    const v = JSON.parse(s.class_names || '[]')
    if (Array.isArray(v) && v.length) return v.map(String)
  } catch { /* 旧行/无列 → 回退单值 */ }
  return s.class_name ? [s.class_name] : []
}

// Makeup picker
const picker = reactive({
  visible: false,
  studentId: '',
  studentName: '',
})

// ── Helpers ────────────────────────────────────────────────────────────────
const DISPLAY_STATUS_LABELS: Record<RosterDisplayStatus, string> = {
  present: '已签到',
  pending: '未签到',
  absent: '缺勤',
  leave: '请假',
  late: '迟到',
  early_leave: '早退',
  makeup: '补课',
}

type ElTagType = 'success' | 'info' | 'warning' | 'danger' | 'primary' | ''

const DISPLAY_STATUS_TAG_TYPES: Record<RosterDisplayStatus, ElTagType> = {
  present: 'success',
  pending: 'info',
  absent: 'danger',
  leave: 'warning',
  late: 'warning',
  early_leave: 'warning',
  makeup: 'primary',
}

function displayStatusLabel(s: RosterDisplayStatus): string {
  return DISPLAY_STATUS_LABELS[s] || s
}

function displayStatusTagType(s: RosterDisplayStatus): ElTagType {
  return DISPLAY_STATUS_TAG_TYPES[s] || ''
}

// ── Roster status filter + 默认排序 ─────────────────────────────────────────
// 下拉项顺序（已签到/未签到 在前，异常状态在后），既给筛选用也固定展示顺序。
const ROSTER_STATUS_ORDER: RosterDisplayStatus[] = [
  'present', 'pending', 'late', 'early_leave', 'leave', 'absent', 'makeup',
]
const statusFilterOptions = ROSTER_STATUS_ORDER.map((value) => ({
  value,
  label: DISPLAY_STATUS_LABELS[value],
}))
const statusFilter = ref<RosterDisplayStatus[]>([])

// 先按状态多选筛选（空 = 全部），再把「已签到」(present) 稳定置顶、其余保持原序排在后。
// 注意：对 filter()/slice() 出的新数组排序，不会改动 detail.roster 源数据。
const displayedRoster = computed<RosterEntry[]>(() => {
  const rows = detail.value?.roster ?? []
  const picked = statusFilter.value
  const filtered = picked.length
    ? rows.filter((r) => picked.includes(r.display_status))
    : rows.slice()
  return filtered.sort(
    (a, b) =>
      (a.display_status === 'present' ? 0 : 1) - (b.display_status === 'present' ? 0 : 1),
  )
})

// 名册非空但筛选无命中时给出更贴切的空态文案。
const rosterEmptyText = computed(() =>
  statusFilter.value.length && (detail.value?.roster?.length ?? 0) > 0
    ? '无匹配筛选条件的学生'
    : '暂无花名册数据',
)

// ── Extras (unrostered check-ins) ─────────────────────────────────────────
const extras = computed(() => detail.value?.extras ?? [])

// ── 添加学员（学生库补录 / 临时占位学员）───────────────────────────────────
const addStudentVisible = ref(false)
const rosterStudentIds = computed(() => (detail.value?.roster ?? []).map((r) => r.student_id))

// 可选座位 = 本课目标设备中未被有效签到占用的（服务端 unbound_device_ids 即此口径）
const freeSeatOptions = computed(() =>
  (detail.value?.unbound_device_ids ?? []).map((id) => ({ id, name: deviceNameById(id) })),
)

async function onRosterAddDone() {
  await reloadDetail()
  emit('changed')
}

// 绑定设备名解析 + 签到/解绑时间展示（名册行与临时签到行共用）。
function deviceNameById(id: string): string {
  if (!id) return '-'
  const d = devicesStore.devices.find((dev) => dev.id === id)
  return d ? deviceDisplayName(d) : id
}

// ISO 时间裁成「YYYY-MM-DD HH:mm」，空值显示占位符。
function fmtTime(v?: string): string {
  if (!v) return '—'
  return v.replace('T', ' ').slice(0, 16)
}

function unbindNote(b: { unbound_by?: string; unbound_reason?: string }): string {
  const by = (b.unbound_by || '').trim()
  const reason = (b.unbound_reason || '').trim()
  if (by === 'system') return reason ? `系统(${reason})` : '系统自动'
  const parts: string[] = []
  if (by) parts.push(by)
  if (reason) parts.push(reason)
  return parts.join(' · ') || '-'
}

// ── Stats summary ──────────────────────────────────────────────────────────
interface StatItem {
  label: string
  value: number | string
  color: string
  strong?: boolean
  tip?: string
}
const statItems = computed<StatItem[]>(() => {
  const st = detail.value?.stats
  if (!st) return []
  // 有效人数 = 实际到场 = 已签到 + 迟到 + 早退 + 补课 + 临时签到（不计缺勤/请假/未签到）。
  // 临时签到取 extras 列表长度（与下方临时签到表同源），比可能未填充的 stats.extras_count 可靠。
  const effective =
    (st.roster_present ?? 0) +
    (st.roster_late ?? 0) +
    (st.roster_early_leave ?? 0) +
    (st.roster_makeup ?? 0) +
    extras.value.length
  return [
    { label: '总人数', value: st.roster_total ?? '-', color: '' },
    {
      label: '有效人数',
      value: effective,
      color: 'var(--el-color-success)',
      strong: true,
      tip: '实际到场人数 = 已签到 + 迟到 + 早退 + 补课 + 临时签到（不含缺勤/请假/未签到）',
    },
    { label: '已签到', value: st.roster_present ?? '-', color: 'var(--el-color-success)' },
    { label: '缺勤', value: st.roster_absent ?? '-', color: 'var(--el-color-danger)' },
    { label: '请假', value: st.roster_leave ?? '-', color: 'var(--el-color-warning)' },
    { label: '迟到', value: st.roster_late ?? '-', color: 'var(--el-color-warning)' },
    { label: '早退', value: st.roster_early_leave ?? '-', color: 'var(--el-color-warning)' },
    { label: '补课', value: st.roster_makeup ?? '-', color: 'var(--el-color-primary)' },
    { label: '待确认', value: st.roster_pending ?? '-', color: 'var(--el-text-color-secondary)' },
  ]
})

// ── Load detail ────────────────────────────────────────────────────────────
const detailGuard = createLatestRequest()

async function loadDetail() {
  if (!activeSessionId.value) {
    detailGuard.invalidate()
    loading.value = false
    tableLoading.value = false
    return
  }
  const token = detailGuard.next()
  loading.value = true
  tableLoading.value = false
  detail.value = null
  loadError.value = ''
  loadErrorIs404.value = false
  // 设备名解析需要设备列表；若尚未加载则补拉一次（不阻塞详情渲染，到货后自动刷新）。
  if (devicesStore.devices.length === 0) {
    devicesStore.fetchDevices().catch(() => {})
  }
  try {
    const res = await getSessionDetail(activeSessionId.value)
    if (!detailGuard.isCurrent(token)) return
    detail.value = res
  } catch (e: any) {
    if (!detailGuard.isCurrent(token)) return
    loadErrorIs404.value = e?.response?.status === 404
    loadError.value = loadErrorIs404.value
      ? '课堂不存在或已被删除'
      : (e?.response?.data?.detail || '加载课堂详情失败')
    ElMessage.error(loadError.value)
  } finally {
    if (detailGuard.isCurrent(token)) loading.value = false
  }
}

async function reloadDetail() {
  if (!activeSessionId.value) {
    detailGuard.invalidate()
    tableLoading.value = false
    return
  }
  const token = detailGuard.next()
  tableLoading.value = true
  try {
    const res = await getSessionDetail(activeSessionId.value)
    if (!detailGuard.isCurrent(token)) return
    detail.value = res
  } catch (e: any) {
    if (!detailGuard.isCurrent(token)) return
    ElMessage.error(e?.response?.data?.detail || '刷新详情失败')
  } finally {
    if (detailGuard.isCurrent(token)) tableLoading.value = false
  }
}

// 打开弹窗时加载。immediate 处理「组件被 v-if 惰性创建、挂载时 modelValue 已为 true」
// 的场景 —— 此时 el-dialog 不会触发 @open 事件（排课表「查看课堂名册」首开空白即此因）。
watch(
  () => props.modelValue,
  (visible) => {
    if (!visible) {
      detailGuard.invalidate()
      loading.value = false
      tableLoading.value = false
      return
    }
    navSessionId.value = 0
    navStack.value = []
    statusFilter.value = []
    loadDetail()
  },
  { immediate: true },
)

// Re-load when sessionId changes while dialog is open
watch(
  () => props.sessionId,
  (newId) => {
    if (props.modelValue && newId) {
      navSessionId.value = 0
      navStack.value = []
      loadDetail()
    }
  },
)

// ── Attendance status change ───────────────────────────────────────────────
async function onStatusChange(row: RosterEntry, value: RosterManualStatus) {
  tableLoading.value = true
  try {
    // 'auto' maps to '' on the API (clear manual override)
    const apiStatus: RosterManualStatus = value === 'auto' ? '' : value
    await markAttendance(activeSessionId.value, row.student_id, apiStatus)
    ElMessage.success('考勤状态已更新')
    await reloadDetail()
    emit('changed')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '操作失败')
    tableLoading.value = false
  }
}

// ── 备注编辑（不动考勤状态，空串 = 清除）────────────────────────────────────
async function onEditNote(row: RosterEntry) {
  let value = ''
  try {
    const r = await ElMessageBox.prompt(
      `编辑「${row.student_name || row.student_id}」在本课堂的备注（清空保存即删除）：`,
      '编辑备注',
      {
        confirmButtonText: '保存',
        cancelButtonText: '取消',
        inputValue: row.note || '',
        inputPlaceholder: '如：病假、参加竞赛、家长已请假…',
        inputPattern: /^[\s\S]{0,200}$/,
        inputErrorMessage: '备注最长 200 字',
      },
    )
    value = (r.value || '').trim()
  } catch {
    return // 用户取消
  }
  if (value === (row.note || '')) return
  tableLoading.value = true
  try {
    await setAttendanceNote(activeSessionId.value, row.student_id, value)
    ElMessage.success(value ? '备注已保存' : '备注已清除')
    await reloadDetail()
    emit('changed')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '保存备注失败')
    tableLoading.value = false
  }
}

// ── Makeup ─────────────────────────────────────────────────────────────────
function openMakeupPicker(row: RosterEntry) {
  picker.studentId = row.student_id
  picker.studentName = row.student_name
  picker.visible = true
}

async function onMakeupDone() {
  await reloadDetail()
  emit('changed')
}

async function onUnmarkMakeup(row: RosterEntry) {
  tableLoading.value = true
  try {
    await unmarkMakeup(activeSessionId.value, row.student_id)
    ElMessage.success('已取消补课标记')
    await reloadDetail()
    emit('changed')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '操作失败')
    tableLoading.value = false
  }
}

async function onUnmarkMakeupOrigin(row: RosterEntry) {
  tableLoading.value = true
  try {
    await unmarkMakeupOrigin(activeSessionId.value, row.student_id)
    ElMessage.success('已取消补课')
    await reloadDetail()
    emit('changed')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '操作失败')
    tableLoading.value = false
  }
}

// ── 硬移除学生（误签纠错）：删该生在本课的签到 + 名册行 ──────────────────────
async function onRemoveMember(studentId: string, studentName?: string) {
  let reason = ''
  try {
    const r = await ElMessageBox.prompt(
      `将永久删除「${studentName || studentId}」在本课堂的签到与名册记录，不可撤销，并写入审计。可填写原因（可选）：`,
      '确认移除学生',
      {
        confirmButtonText: '移除',
        cancelButtonText: '取消',
        type: 'warning',
        inputPlaceholder: '移除原因（可选）',
        inputValue: '',
      },
    )
    reason = (r.value || '').trim()
  } catch {
    return // 用户取消
  }
  tableLoading.value = true
  try {
    await removeSessionMember(activeSessionId.value, studentId, reason)
    ElMessage.success('已移除该学生')
    await reloadDetail()
    emit('changed')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '移除失败')
    tableLoading.value = false
  }
}

async function onExportCsv() {
  if (!detail.value) return
  const s = detail.value.session
  try {
    await downloadSessionCsv(activeSessionId.value, `${s.title || 'class_session'}_${activeSessionId.value}.csv`)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '导出失败')
  }
}

// ── Edit basic info ────────────────────────────────────────────────────────
function openEditInfo() {
  if (!detail.value) return
  editForm.title = detail.value.session.title || ''
  editForm.class_names = classNamesOf(detail.value.session)
  editInfoVisible.value = true
  if (!editClassList.value.length) {
    listStudentClasses().then(res => { if (res.ok) editClassList.value = res.classes }).catch(() => { /* ignore */ })
  }
}

async function submitEditInfo() {
  if (!detail.value) return

  if (detail.value.session.status === 'closed') {
    try {
      await ElMessageBox.confirm(
        '正在修改已结束课堂，将写入审计，确定？',
        '确认修改',
        { confirmButtonText: '确定', cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return
    }
  }

  editInfoLoading.value = true
  try {
    await editSession(activeSessionId.value, {
      title: editForm.title || undefined,
      class_names: editForm.class_names,
    })
    ElMessage.success('课堂信息已更新')
    editInfoVisible.value = false
    await reloadDetail()
    emit('changed')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '保存失败')
  } finally {
    editInfoLoading.value = false
  }
}
</script>

<style scoped>
.session-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
}

.session-header__info {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}

.session-header__title {
  font-size: 16px;
  font-weight: 600;
}

.session-header__class {
  font-size: 14px;
  color: var(--el-text-color-secondary);
}

.stats-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 20px;
  margin-bottom: 12px;
  font-size: 13px;
}

.stats-item__label {
  color: var(--el-text-color-secondary);
}

.roster-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.roster-toolbar__label {
  font-size: 13px;
  color: var(--el-text-color-secondary);
}

.roster-toolbar__count {
  font-size: 12px;
  margin-left: auto;
}

.status-cell {
  display: flex;
  align-items: center;
  gap: 6px;
}

.makeup-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.makeup-done {
  display: flex;
  align-items: center;
  gap: 4px;
}

.makeup-refs {
  font-size: 12px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 160px;
}

.muted {
  color: var(--el-text-color-secondary);
}

.unbind-note {
  font-size: 12px;
  line-height: 1.3;
}

.extras-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin: 14px 0 8px;
}

.extras-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--el-text-color-secondary);
}

.nav-back-btn {
  margin-right: 4px;
}

.note-cell {
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  max-width: 100%;
}
.note-cell:hover {
  color: var(--el-color-primary);
}
.note-cell--empty {
  opacity: 0.55;
  font-size: 12px;
}
.note-edit-ico {
  font-size: 12px;
  flex: none;
  opacity: 0;
  transition: opacity 0.15s;
}
.note-cell:hover .note-edit-ico {
  opacity: 1;
}

.makeup-jump {
  font-size: 12px;
  vertical-align: baseline;
}

@media (max-width: 700px) {
  .session-header { align-items: flex-start; flex-wrap: wrap; gap: 10px; }
  .session-header__info { min-width: 0; overflow-wrap: anywhere; }
  .roster-toolbar { flex-wrap: wrap; }
  .roster-toolbar :deep(.el-select) { max-width: 100%; }
  .roster-toolbar__count { margin-left: 0; }
}
</style>

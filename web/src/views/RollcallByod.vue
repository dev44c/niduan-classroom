<template>
  <div class="byod">
  <el-alert
  title="此页面已废弃，请使用新版点名功能"
  type="warning"
  description="该页面将不再维护，建议切换到新版点名模块以获得更好的体验。"
  show-icon
  :closable="false"
  style="margin-bottom: 20px"
/>
    <el-row :gutter="20">
      <el-col :xs="24" :md="8">
        <UiCard>
          <template #header>
            <div class="card-hd">
              <span>学生名册</span>
              <div class="row">
                <UiButton size="sm" :loading="studentsLoading" @click="loadStudents">刷新</UiButton>
                <UiButton size="sm" @click="openImport">导入 CSV</UiButton>
                <UiButton size="sm" variant="primary" @click="showAddStudent = true">新增学生</UiButton>
              </div>
            </div>
          </template>

          <input
            ref="importInput"
            type="file"
            accept=".csv,text/csv"
            style="display: none"
            @change="onImportFile"
          />

          <el-form label-position="top">
            <el-form-item label="班级筛选">
              <el-select
                v-model="classFilter" filterable clearable placeholder="全部班级"
                @visible-change="(v: boolean) => v && refreshClasses()"
              >
                <el-option v-for="c in classOptions" :key="c" :label="c" :value="c" />
              </el-select>
            </el-form-item>
            <el-form-item label="关键字">
              <el-input v-model="keyword" placeholder="按学号/姓名过滤" clearable />
            </el-form-item>
          </el-form>

          <template v-if="isMobile">
            <div class="mobile-roster-bar">
              <el-button size="small" text type="primary" @click="selectAllFilteredStudents">全选当前</el-button>
              <el-button size="small" text @click="clearSelectedStudents">清空</el-button>
            </div>
            <div class="mobile-cards-list mobile-roster-scroll">
              <MobileListCard
                v-for="row in filteredStudents"
                :key="row.student_id"
                selectable
                :selected="selectedStudentIds.includes(row.student_id)"
                clickable
                @click="toggleMobileStudent(row.student_id, !selectedStudentIds.includes(row.student_id))"
                @update:selected="(val: boolean) => toggleMobileStudent(row.student_id, val)"
              >
                <template #title>{{ row.name }}</template>
                <template #meta>
                  <span>学号：{{ row.student_id }}</span>
                  <span v-if="row.class_name">班级：{{ row.class_name }}</span>
                </template>
              </MobileListCard>
              <div v-if="!filteredStudents.length" class="empty">暂无匹配学生</div>
            </div>
          </template>
          <el-table
            v-else
            :data="filteredStudents"
            size="small"
            style="width: 100%"
            height="420"
            @selection-change="onSelectionChange"
          >
            <el-table-column type="selection" width="44" />
            <el-table-column prop="student_id" label="学号" width="110" />
            <el-table-column prop="name" label="姓名" width="110" />
            <el-table-column prop="class_name" label="班级" />
          </el-table>

          <div class="hint">已选：{{ selectedStudentIds.length }} 人</div>
        </UiCard>

        <UiCard style="margin-top: 20px">
          <template #header>
            <div class="card-hd">
              <span>发起点名</span>
            </div>
          </template>

          <el-form label-position="top">
            <el-form-item label="标题（可选）">
              <el-input v-model="startTitle" maxlength="100" show-word-limit placeholder="例如：第1节课点名" />
            </el-form-item>
            <el-form-item label="班级快照（可选）">
              <el-input v-model="startClassName" maxlength="100" placeholder="例如：高一(1)班" />
            </el-form-item>
            <el-form-item label="有效期（秒）">
              <el-input-number v-model="expiresInSec" :min="10" :max="86400" />
            </el-form-item>

            <el-form-item label="联动顶栏已选设备（弹出签到界面，可选）">
              <div class="notify-block">
                <el-radio-group v-model="notifyMode" size="small">
                  <el-radio-button value="auto">自动</el-radio-button>
                  <el-radio-button value="targets">仅已选</el-radio-button>
                  <el-radio-button value="all">全体在线</el-radio-button>
                  <el-radio-button value="none">不通知</el-radio-button>
                </el-radio-group>

                <div class="notify-meta muted">
                  顶栏已选：{{ selectedDeviceIds.length }} 台（在线 {{ selectedSelectedOnlineCount }}，离线
                  {{ selectedDeviceIds.length - selectedSelectedOnlineCount }}）
                </div>

                <div v-if="selectedDevices.length" class="notify-tags">
                  <el-tag v-for="d in selectedDevices" :key="d.id" size="small" :type="d.online ? 'success' : 'info'">
                    {{ deviceDisplayName(d) }}
                  </el-tag>
                </div>

                <el-alert
                  v-if="lastNotify && lastNotify.mode !== 'none'"
                  :type="lastNotify.failed_count ? 'warning' : 'success'"
                  show-icon
                  :closable="true"
                  class="notify-alert"
                  :title="`已通知 ${lastNotify.notified_count}/${lastNotify.target_device_ids.length} 台设备（失败 ${lastNotify.failed_count}）`"
                />
              </div>
            </el-form-item>
            <el-button type="primary" :loading="starting" @click="doStart">发起 BYOD 点名</el-button>
          </el-form>
        </UiCard>
      </el-col>

      <el-col :xs="24" :md="16">
        <UiCard>
          <template #header>
            <div class="card-hd">
              <span>当前会话</span>
              <div class="row">
                <UiButton size="sm" :disabled="!currentSessionId" :loading="refreshing" @click="refreshCurrent">
                  刷新
                </UiButton>
                <el-button size="small" type="warning" :disabled="!canClose" @click="openCloseDialog">
                  关闭
                </el-button>
                <el-button size="small" type="success" :disabled="!currentSessionId" @click="doExport">
                  导出 CSV
                </el-button>
              </div>
            </div>
          </template>

          <div v-if="currentDetail" class="session-box">
            <div class="code-row">
              <div class="code">
                <div class="label">短码</div>
                <div class="value">{{ currentDetail.session.session_code }}</div>
              </div>
              <div class="qr">
                <img v-if="qrDataUrl" :src="qrDataUrl" alt="join qr" />
              </div>
            </div>

            <el-descriptions :column="isMobile ? 1 : 2" border size="small" style="margin-top: 12px">
              <el-descriptions-item label="状态">{{ currentDetail.session.status }}</el-descriptions-item>
              <el-descriptions-item label="应到">{{ currentDetail.stats.target_count }}</el-descriptions-item>
              <el-descriptions-item label="已到">{{ currentDetail.stats.present_count }}</el-descriptions-item>
              <el-descriptions-item label="未到">{{ currentDetail.stats.absent_count }}</el-descriptions-item>
              <el-descriptions-item label="代签">{{ currentDetail.stats.proxy_count }}</el-descriptions-item>
              <el-descriptions-item label="临时">{{ currentDetail.stats.guest_count }}</el-descriptions-item>
              <el-descriptions-item label="撤销">{{ currentDetail.stats.revoked_count }}</el-descriptions-item>
              <el-descriptions-item label="风险">{{ currentDetail.stats.risk_count }}</el-descriptions-item>
              <el-descriptions-item label="截止">{{ currentDetail.session.expires_at || '-' }}</el-descriptions-item>
              <el-descriptions-item label="关闭">{{ currentDetail.session.closed_at || '-' }}</el-descriptions-item>
            </el-descriptions>

            <div class="row" style="margin-top: 12px">
              <el-input v-model="joinUrlAbs" readonly>
                <template #append>
                  <el-button @click="copyJoinUrl">复制</el-button>
                </template>
              </el-input>
            </div>
          </div>

          <div v-else class="empty">尚未发起 BYOD 点名。</div>
        </UiCard>

        <UiCard v-if="currentDetail" style="margin-top: 20px">
          <template #header>
            <div class="card-hd">
              <span>应到名单（快照）</span>
            </div>
          </template>

          <div v-if="isMobile" class="mobile-cards-list">
            <MobileListCard v-for="row in currentDetail.targets" :key="row.student_id">
              <template #title>{{ row.student_name_snapshot }}</template>
              <template #status>
                <el-tag v-if="row.revoked" type="danger" size="small">已撤销</el-tag>
                <el-tag v-else-if="row.responded && row.checkin_type === 'teacher_proxy'" type="warning" size="small">代签</el-tag>
                <el-tag v-else-if="row.responded" type="success" size="small">已到</el-tag>
                <el-tag v-else type="info" size="small">未到</el-tag>
              </template>
              <template #meta>
                <span>学号：{{ row.student_id }}</span>
                <span v-if="row.class_name_snapshot">班级：{{ row.class_name_snapshot }}</span>
                <span v-if="row.checkin_at">签到：{{ row.checkin_at }}</span>
                <el-tag v-if="row.risk_level && row.risk_level !== 'none'" type="danger" size="small">
                  风险：{{ row.risk_level }}
                </el-tag>
              </template>
              <template #extra>
                <div class="row">
                  <el-button
                    size="small"
                    type="primary"
                    :disabled="row.responded"
                    @click="openProxyDialog(row.student_id, row.student_name_snapshot)"
                  >
                    代签
                  </el-button>
                  <el-button
                    size="small"
                    type="danger"
                    :disabled="!row.checkin_at || row.revoked"
                    @click="openRevokeDialog('student', row.student_id, row.student_name_snapshot)"
                  >
                    撤销
                  </el-button>
                </div>
              </template>
            </MobileListCard>
            <div v-if="!currentDetail.targets.length" class="empty">暂无应到名单</div>
          </div>
          <el-table v-else :data="currentDetail.targets" size="small" style="width: 100%" max-height="420">
            <el-table-column prop="student_id" label="学号" width="120" />
            <el-table-column prop="student_name_snapshot" label="姓名" width="110" />
            <el-table-column prop="class_name_snapshot" label="班级" width="150" />
            <el-table-column label="状态" width="110">
              <template #default="{ row }">
                <el-tag v-if="row.revoked" type="danger" size="small">已撤销</el-tag>
                <el-tag v-else-if="row.responded && row.checkin_type === 'teacher_proxy'" type="warning" size="small">代签</el-tag>
                <el-tag v-else-if="row.responded" type="success" size="small">已到</el-tag>
                <el-tag v-else type="info" size="small">未到</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="风险" width="90">
              <template #default="{ row }">
                <el-tag v-if="row.risk_level && row.risk_level !== 'none'" type="danger" size="small">
                  {{ row.risk_level }}
                </el-tag>
                <span v-else class="muted">-</span>
              </template>
            </el-table-column>
            <el-table-column prop="checkin_at" label="签到时间" width="170" />
            <el-table-column label="操作" width="170">
              <template #default="{ row }">
                <div class="row">
                  <el-button
                    size="small"
                    type="primary"
                    :disabled="row.responded"
                    @click="openProxyDialog(row.student_id, row.student_name_snapshot)"
                  >
                    代签
                  </el-button>
                  <el-button
                    size="small"
                    type="danger"
                    :disabled="!row.checkin_at || row.revoked"
                    @click="openRevokeDialog('student', row.student_id, row.student_name_snapshot)"
                  >
                    撤销
                  </el-button>
                </div>
              </template>
            </el-table-column>
          </el-table>
        </UiCard>

        <UiCard v-if="guestRows.length" style="margin-top: 20px">
          <template #header>
            <div class="card-hd">
              <span>临时学生</span>
            </div>
          </template>

          <div v-if="isMobile" class="mobile-cards-list">
            <MobileListCard v-for="row in guestRows" :key="row.identity_id">
              <template #title>{{ row.display_name_snapshot }}</template>
              <template #status>
                <el-tag v-if="row.revoked_at" type="danger" size="small">已撤销</el-tag>
                <el-tag v-else type="success" size="small">已到</el-tag>
              </template>
              <template #meta>
                <span>ID：{{ row.identity_id }}</span>
                <span v-if="row.checkin_at">签到：{{ row.checkin_at }}</span>
              </template>
              <template #actions>
                <el-button
                  size="small"
                  type="danger"
                  :disabled="!!row.revoked_at"
                  @click="openRevokeDialog('guest', row.identity_id, row.display_name_snapshot)"
                >
                  撤销
                </el-button>
              </template>
            </MobileListCard>
          </div>
          <el-table v-else :data="guestRows" size="small" style="width: 100%" max-height="300">
            <el-table-column prop="display_name_snapshot" label="姓名" width="140" />
            <el-table-column prop="identity_id" label="guest_id" width="210" />
            <el-table-column prop="checkin_at" label="签到时间" width="170" />
            <el-table-column label="状态" width="90">
              <template #default="{ row }">
                <el-tag v-if="row.revoked_at" type="danger" size="small">已撤销</el-tag>
                <el-tag v-else type="success" size="small">已到</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="120">
              <template #default="{ row }">
                <el-button
                  size="small"
                  type="danger"
                  :disabled="!!row.revoked_at"
                  @click="openRevokeDialog('guest', row.identity_id, row.display_name_snapshot)"
                >
                  撤销
                </el-button>
              </template>
            </el-table-column>
          </el-table>
        </UiCard>

        <UiCard v-if="currentDetail" style="margin-top: 20px">
          <template #header>
            <div class="card-hd">
              <span>审计事件流</span>
            </div>
          </template>

          <div v-if="isMobile" class="mobile-cards-list">
            <MobileListCard v-for="(row, idx) in auditRows" :key="`${row.created_at}-${row.event_type}-${idx}`">
              <template #title>{{ row.event_type }}</template>
              <template #meta>
                <span>{{ row.created_at }}</span>
                <span>actor: {{ row.actor_type }}:{{ row.actor_id }}</span>
                <span v-if="row.target_identity_type">target: {{ row.target_identity_type }}:{{ row.target_identity_id }}</span>
              </template>
              <template v-if="row.detail_json" #extra>
                <div class="audit-detail">{{ row.detail_json }}</div>
              </template>
            </MobileListCard>
            <div v-if="!auditRows.length" class="empty">暂无审计记录</div>
          </div>
          <el-table v-else :data="auditRows" size="small" style="width: 100%" max-height="320">
            <el-table-column prop="created_at" label="时间" width="170" />
            <el-table-column prop="event_type" label="事件" width="160" />
            <el-table-column label="actor" width="170">
              <template #default="{ row }">{{ row.actor_type }}:{{ row.actor_id }}</template>
            </el-table-column>
            <el-table-column label="target" width="200">
              <template #default="{ row }">
                <span v-if="row.target_identity_type">{{ row.target_identity_type }}:{{ row.target_identity_id }}</span>
                <span v-else class="muted">-</span>
              </template>
            </el-table-column>
            <el-table-column prop="detail_json" label="detail" />
          </el-table>
        </UiCard>
      </el-col>
    </el-row>

    <el-dialog v-model="showProxyDialog" title="教师代签（固定学生）" width="520">
      <div class="muted">学生：{{ proxyStudentName }} ({{ proxyStudentId }})</div>
      <el-input v-model="proxyReason" type="textarea" :rows="3" placeholder="必须填写原因" maxlength="200" show-word-limit />
      <template #footer>
        <el-button @click="showProxyDialog = false">取消</el-button>
        <el-button type="primary" :loading="proxying" @click="doProxy">确认代签</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="showRevokeDialog" title="撤销到场记录" width="520">
      <div class="muted">目标：{{ revokeIdentityType }}:{{ revokeIdentityId }} ({{ revokeDisplayName }})</div>
      <el-input v-model="revokeReason" type="textarea" :rows="3" placeholder="必须填写原因" maxlength="200" show-word-limit />
      <template #footer>
        <el-button @click="showRevokeDialog = false">取消</el-button>
        <el-button type="danger" :loading="revoking" @click="doRevoke">确认撤销</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="showCloseDialog" title="关闭点名" width="520">
      <el-input v-model="closeReason" type="textarea" :rows="3" placeholder="必须填写原因" maxlength="200" show-word-limit />
      <template #footer>
        <el-button @click="showCloseDialog = false">取消</el-button>
        <el-button type="warning" :loading="closing" @click="doClose">确认关闭</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="showAddStudent" title="新增/更新学生" width="520">
      <el-form label-position="top">
        <el-form-item label="学号">
          <el-input v-model="newStudentId" placeholder="例如：20260001" maxlength="64" />
        </el-form-item>
        <el-form-item label="姓名">
          <el-input v-model="newStudentName" placeholder="例如：张三" maxlength="100" />
        </el-form-item>
        <el-form-item label="班级（可选）">
          <el-input v-model="newStudentClass" placeholder="例如：高一(1)班" maxlength="100" />
        </el-form-item>
      </el-form>
      <div class="hint">P0：学生默认密码为学号（用于 /api/student/auth/login）。</div>
      <template #footer>
        <el-button @click="showAddStudent = false">取消</el-button>
        <el-button type="primary" :loading="addingStudent" @click="doAddStudent">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'RollcallByod' })
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  getRollcallDetail,
  startByodRollcall,
  proxyCheckin,
  revokeAttendance,
  closeRollcall,
  downloadRollcallCsv,
  type RollcallDetailResponse,
  type RollcallStartResponse
} from '@/api/rollcall'
import { importStudentsCsv, listStudentClasses, listStudents, upsertStudent, type Student } from '@/api/students'
import { createOnDemandRefresh } from '@/utils/onDemandRefresh'
import { createLatestRequest } from '@/utils/latestRequest'
import { qrSvgDataUrl } from '@/utils/qrcode'
import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName } from '@/api/devices'
import { useIsMobile } from '@/utils/responsive'
import UiCard from '@/components/ui/UiCard.vue'
import UiButton from '@/components/ui/UiButton.vue'
import MobileListCard from '@/components/common/MobileListCard.vue'

type NotifySummary = NonNullable<RollcallStartResponse['notify']>

const studentsLoading = ref(false)
const students = ref<Student[]>([])
const extraClassOptions = ref<string[]>([])
// classOptions（下方 computed）是只读派生自 extraClassOptions + students —
// 守卫刷新其可写的底层来源 extraClassOptions，而不是 classOptions 本身。
const refreshClasses = createOnDemandRefresh(async () => {
  const r = await listStudentClasses()
  if (r && r.ok) extraClassOptions.value = r.classes || []
})
const classFilter = ref('')
const keyword = ref('')
const selectedStudentIds = ref<string[]>([])

function toggleMobileStudent(studentId: string, checked: boolean) {
  if (checked) {
    if (!selectedStudentIds.value.includes(studentId)) {
      selectedStudentIds.value = [...selectedStudentIds.value, studentId]
    }
  } else {
    selectedStudentIds.value = selectedStudentIds.value.filter(id => id !== studentId)
  }
}

function selectAllFilteredStudents() {
  selectedStudentIds.value = filteredStudents.value.map(s => s.student_id)
}

function clearSelectedStudents() {
  selectedStudentIds.value = []
}

const startTitle = ref('')
const startClassName = ref('')
const expiresInSec = ref(120)
const starting = ref(false)

const isMobile = useIsMobile(900)
const qrSize = computed(() => (isMobile.value ? 160 : 220))

const devicesStore = useDevicesStore()
const selectedDeviceIds = computed(() => devicesStore.selectedIds)
const selectedDevices = computed(() => devicesStore.selectedDevices)
const selectedSelectedOnlineCount = computed(() => selectedDevices.value.filter(d => d.online).length)

const notifyMode = ref<'auto' | 'targets' | 'all' | 'none'>('auto')
const lastNotify = ref<NotifySummary | null>(null)

const currentSessionId = ref<number>(0)
const currentDetail = ref<RollcallDetailResponse | null>(null)
const refreshing = ref(false)
let refreshTimer: number | undefined

const joinUrlAbs = ref('')

const guestRows = computed(() => {
  const d = currentDetail.value
  if (!d) return []
  return (d.attendance || []).filter(r => r.identity_type === 'guest')
})

const auditRows = computed(() => {
  const d = currentDetail.value
  if (!d) return []
  return d.audit_events || []
})

const canClose = computed(() => {
  const d = currentDetail.value
  return !!d?.session?.id && d.session.status === 'active'
})

const classOptions = computed(() => {
  const set = new Set<string>()
  for (const c of extraClassOptions.value) {
    const v = String(c || '').trim()
    if (v) set.add(v)
  }
  for (const s of students.value) {
    const c = String(s.class_name || '').trim()
    if (c) set.add(c)
  }
  return Array.from(set).sort()
})

const filteredStudents = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return students.value.filter(s => {
    if (classFilter.value && s.class_name !== classFilter.value) return false
    if (!kw) return true
    return String(s.student_id).toLowerCase().includes(kw) || String(s.name).toLowerCase().includes(kw)
  })
})

const qrDataUrl = computed(() => {
  const url = joinUrlAbs.value
  if (!url) return ''
  return qrSvgDataUrl(url, { size: qrSize.value, margin: 2, ecLevel: 'M' })
})

function onSelectionChange(rows: Student[]) {
  selectedStudentIds.value = rows.map(r => r.student_id)
  if (!startClassName.value && classFilter.value) {
    startClassName.value = classFilter.value
  }
}

const studentsGuard = createLatestRequest()

async function loadStudents() {
  const token = studentsGuard.next()
  studentsLoading.value = true
  try {
    const res = await listStudents({ status: 'active', limit: 5000 })
    if (!studentsGuard.isCurrent(token)) return
    if (res.ok) students.value = res.students || []
    try {
      const cls = await listStudentClasses()
      if (!studentsGuard.isCurrent(token)) return
      if (cls.ok) extraClassOptions.value = cls.classes || []
    } catch {
      // 忽略（不影响学生列表主功能）
    }
  } finally {
    if (studentsGuard.isCurrent(token)) studentsLoading.value = false
  }
}

// ===== Import CSV =====
const importInput = ref<HTMLInputElement | null>(null)

function openImport() {
  importInput.value?.click()
}

async function onImportFile(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  try {
    const res = await importStudentsCsv(file)
    if (res.ok) {
      ElMessage.success(
        `导入完成：新增=${res.created_rows || 0} 更新=${res.updated_rows || 0} 跳过=${res.skipped_rows || 0} 失败=${res.failed_rows || 0}`,
      )
      await loadStudents()
    }
  } catch {
    // 已由统一 API 拦截器提示错误
  }
}

function startAutoRefresh() {
  stopAutoRefresh()
  refreshTimer = window.setInterval(() => {
    if (currentSessionId.value > 0) refreshCurrent()
  }, 2000)
}

function stopAutoRefresh() {
  if (refreshTimer) {
    window.clearInterval(refreshTimer)
    refreshTimer = undefined
  }
}

async function doStart() {
  if (selectedStudentIds.value.length === 0) {
    ElMessage.warning('请先选择至少一个固定学生')
    return
  }
  if (notifyMode.value === 'targets' && selectedDeviceIds.value.length === 0) {
    ElMessage.warning('当前选择"仅已选"，但顶栏未选择任何设备')
    return
  }
  starting.value = true
  try {
    const res = await startByodRollcall({
      title: startTitle.value,
      class_name: startClassName.value,
      expires_in_sec: expiresInSec.value,
      target_student_ids: selectedStudentIds.value,
      notify_mode: notifyMode.value,
      // notify_mode=auto/targets 时携带顶栏已选设备；后端会在 auto 下"无 targets 则回退全体在线"。
      notify_device_ids: selectedDeviceIds.value
    })
    if (res.ok) {
      lastNotify.value = res.notify || null
      currentSessionId.value = res.session.id
      joinUrlAbs.value = `${window.location.origin}${res.join_url}`
      await refreshCurrent()
      startAutoRefresh()
      const n = res.notify
      if (n && n.mode !== 'none') {
        ElMessage.success(`点名已发起：已通知 ${n.notified_count}/${n.target_device_ids.length} 台设备`)
      } else {
        ElMessage.success('点名已发起')
      }
    }
  } finally {
    starting.value = false
  }
}

const detailGuard = createLatestRequest()

async function refreshCurrent() {
  if (!currentSessionId.value) {
    detailGuard.invalidate()
    refreshing.value = false
    return
  }
  const token = detailGuard.next()
  refreshing.value = true
  try {
    const res = await getRollcallDetail(currentSessionId.value)
    if (!detailGuard.isCurrent(token)) return
    if (res.ok) {
      currentDetail.value = res
      if (res.session.status !== 'active') stopAutoRefresh()
    }
  } finally {
    if (detailGuard.isCurrent(token)) refreshing.value = false
  }
}

function openCloseDialog() {
  closeReason.value = ''
  showCloseDialog.value = true
}

async function doExport() {
  if (!currentSessionId.value) return
  try {
    await downloadRollcallCsv(currentSessionId.value)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '导出失败')
  }
}

async function copyJoinUrl() {
  if (!joinUrlAbs.value) return
  try {
    await navigator.clipboard.writeText(joinUrlAbs.value)
    ElMessage.success('已复制')
  } catch {
    ElMessage.warning('复制失败，请手动复制')
  }
}

// ===== Proxy dialog =====
const showProxyDialog = ref(false)
const proxyStudentId = ref('')
const proxyStudentName = ref('')
const proxyReason = ref('')
const proxying = ref(false)

function openProxyDialog(studentId: string, name: string) {
  proxyStudentId.value = studentId
  proxyStudentName.value = name
  proxyReason.value = ''
  showProxyDialog.value = true
}

async function doProxy() {
  if (!currentSessionId.value) return
  if (!proxyStudentId.value || !proxyReason.value.trim()) {
    ElMessage.warning('请填写代签原因')
    return
  }
  proxying.value = true
  try {
    const res = await proxyCheckin(currentSessionId.value, proxyStudentId.value, proxyReason.value.trim())
    if (res.ok) {
      showProxyDialog.value = false
      await refreshCurrent()
      ElMessage.success('代签成功')
    }
  } finally {
    proxying.value = false
  }
}

// ===== Revoke dialog =====
const showRevokeDialog = ref(false)
const revokeIdentityType = ref<'student' | 'guest'>('student')
const revokeIdentityId = ref('')
const revokeDisplayName = ref('')
const revokeReason = ref('')
const revoking = ref(false)

function openRevokeDialog(type: 'student' | 'guest', identityId: string, name: string) {
  revokeIdentityType.value = type
  revokeIdentityId.value = identityId
  revokeDisplayName.value = name
  revokeReason.value = ''
  showRevokeDialog.value = true
}

async function doRevoke() {
  if (!currentSessionId.value) return
  if (!revokeIdentityId.value || !revokeReason.value.trim()) {
    ElMessage.warning('请填写撤销原因')
    return
  }
  revoking.value = true
  try {
    const res = await revokeAttendance(
      currentSessionId.value,
      revokeIdentityType.value,
      revokeIdentityId.value,
      revokeReason.value.trim()
    )
    if (res.ok) {
      showRevokeDialog.value = false
      await refreshCurrent()
      ElMessage.success('已撤销')
    }
  } finally {
    revoking.value = false
  }
}

// ===== Close dialog =====
const showCloseDialog = ref(false)
const closeReason = ref('')
const closing = ref(false)

async function doClose() {
  if (!currentSessionId.value) return
  if (!closeReason.value.trim()) {
    ElMessage.warning('请填写关闭原因')
    return
  }
  closing.value = true
  try {
    const res = await closeRollcall(currentSessionId.value, closeReason.value.trim())
    if (res.ok) {
      showCloseDialog.value = false
      await refreshCurrent()
      ElMessage.success('已关闭')
    }
  } finally {
    closing.value = false
  }
}

// ===== Add student dialog =====
const showAddStudent = ref(false)
const newStudentId = ref('')
const newStudentName = ref('')
const newStudentClass = ref('')
const addingStudent = ref(false)

async function doAddStudent() {
  const sid = newStudentId.value.trim()
  const name = newStudentName.value.trim()
  if (!sid || !name) {
    ElMessage.warning('请填写学号与姓名')
    return
  }
  addingStudent.value = true
  try {
    const res = await upsertStudent({ student_id: sid, name, class_name: newStudentClass.value.trim(), status: 'active' })
    if (res.ok) {
      showAddStudent.value = false
      newStudentId.value = ''
      newStudentName.value = ''
      newStudentClass.value = ''
      await loadStudents()
      ElMessage.success('已保存')
    }
  } finally {
    addingStudent.value = false
  }
}

onMounted(async () => {
  await loadStudents()
})

onBeforeUnmount(() => {
  stopAutoRefresh()
})
</script>

<style scoped lang="scss">
.card-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
}

.row {
  display: flex;
  gap: 10px;
  align-items: center;
  flex-wrap: wrap;
}

.hint {
  margin-top: 10px;
  color: var(--text-muted);
  font-size: 12px;
}

.muted {
  color: var(--text-muted);
  font-size: 12px;
}

.empty {
  color: var(--text-muted);
  padding: 20px 0;
}

.session-box {
  .code-row {
    display: flex;
    justify-content: space-between;
    gap: 16px;
    align-items: center;
    flex-wrap: wrap;
  }

  .code {
    .label {
      color: var(--text-muted);
      font-size: 12px;
    }
    .value {
      font-size: 34px;
      font-weight: 800;
      letter-spacing: 3px;
      color: var(--accent);
      margin-top: 2px;
    }
  }

  .qr {
    width: 220px;
    height: 220px;
    border: 1px solid var(--border-color);
    border-radius: 10px;
    background: #fff; /* intentional light: QR code canvas */
    display: flex;
    align-items: center;
    justify-content: center;
    overflow: hidden;

    img {
      width: 220px;
      height: 220px;
      display: block;
    }
  }
}

.notify-block {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.notify-meta {
  line-height: 1.4;
}

.notify-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.notify-alert {
  margin-top: 6px;
}

.mobile-roster-bar {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-bottom: 6px;
}

.mobile-cards-list {
  display: flex;
  flex-direction: column;
}

.mobile-roster-scroll {
  max-height: 360px;
  overflow-y: auto;
}

.audit-detail {
  font-family: Consolas, monospace;
  font-size: 11px;
  color: var(--text-muted);
  word-break: break-all;
}

@media (max-width: 900px) {
  .session-box .qr {
    width: 160px;
    height: 160px;
  }

  .session-box .qr img {
    width: 160px;
    height: 160px;
  }
}
</style>

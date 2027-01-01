import api from './index'

export type CheckinMode = 'none' | 'password' | 'passcode' | 'gesture'
export type CheckoutMode = 'button' | 'password' | 'passcode' | 'gesture'
export type CheckoutTrigger = 'manual' | 'auto'

export interface ClassSession {
  id: number
  title: string
  class_name: string
  /** 并班：JSON 字符串 ["一班","二班"]（服务端原样列值）；空/缺失 = 单班 class_name。 */
  class_names?: string
  status: 'active' | 'closed'
  created_by: string
  created_at: string
  started_at?: string
  closed_at: string
  close_reason: string
  expires_at: string
  target_device_ids_json: string
  target_group_ids_json: string
  require_password?: number | boolean
  checkin_mode?: CheckinMode | ''
  checkin_secret?: string
  late_after_min?: number
  force_checkin?: number | boolean
  force_topmost_interval_sec?: number
  force_exempt_device_ids_json?: string
  force_emergency_code?: string
  checkout_enabled?: number | boolean
  checkout_trigger?: CheckoutTrigger
  checkout_before_end_min?: number
  checkout_mode?: CheckoutMode
  checkout_secret?: string
  checkout_force?: number | boolean
  checkout_status?: 'none' | 'open' | 'closed'
  checkout_started_at?: string
  checkout_closed_at?: string
  // list 附加
  bound_count?: number
  target_count?: number
  roster_total?: number
  roster_present?: number
  roster_absent?: number
  roster_leave?: number
  roster_late?: number
  roster_early_leave?: number
  roster_makeup?: number
  roster_pending?: number
}

export interface SessionBinding {
  id: number
  session_id: number
  student_id: string
  student_name: string
  student_class: string
  device_id: string
  bound_at: string
  unbound_at: string
  unbound_by: string
  unbound_reason: string
  checked_out_at?: string
  checkout_by?: string
  checkout_method?: string
}

export interface SessionStats {
  target_count: number
  bound_count: number
  unbound_count: number
  total_bindings?: number
  roster_total?: number
  roster_present?: number
  roster_absent?: number
  roster_leave?: number
  roster_late?: number
  roster_early_leave?: number
  roster_pending?: number
  roster_makeup?: number
  extras_count?: number
  checkout_done_count?: number
  checkout_pending_count?: number
}

export type RosterDisplayStatus = 'present' | 'pending' | 'absent' | 'leave' | 'late' | 'early_leave' | 'makeup'
/** 手动状态：'present' = 教师补签（无设备绑定也计入出勤）。 */
export type RosterManualStatus = '' | 'auto' | 'present' | 'absent' | 'leave' | 'late' | 'early_leave' | 'makeup'

export interface MakeupRef {
  session_id: number
  title: string
  class_name: string
  date: string
}
export interface MadeUpByRef {
  makeup_session_id: number
  title: string
  class_name: string
  date: string
  created_by: string
}

export interface RosterEntry {
  session_id: number
  student_id: string
  student_name: string
  student_class: string
  status: RosterManualStatus
  note: string
  marked_by: string
  marked_at: string
  created_at: string
  has_checkin: boolean
  bound_at: string
  device_id: string
  unbound_at: string
  unbound_by: string
  unbound_reason: string
  checked_out_at?: string
  checkout_by?: string
  checkout_method?: string
  has_checkout?: boolean
  display_status: RosterDisplayStatus
  makeup_of?: MakeupRef[]
  made_up_by?: MadeUpByRef | null
  /** 1 = 非预置名册行（临时占位 tmp_xxx，或真实学生签到后自动补入本课）。 */
  is_temp?: number
}

export interface SessionAuditEvent {
  id: number
  session_id: number
  event_type: string
  actor_type: string
  actor_id: string
  detail_json: string
  created_at: string
}

export interface SessionDetailResponse {
  ok: boolean
  session: ClassSession
  bindings: SessionBinding[]
  active_bindings: SessionBinding[]
  unbound_device_ids: string[]
  force_exempt_device_ids?: string[]
  audit_events: SessionAuditEvent[]
  stats: SessionStats
  roster?: RosterEntry[]
  extras?: SessionBinding[]
}

/** 并班容量警告：合班（去重后）人数超过目标设备数。 */
export interface CapacityWarning {
  student_count: number
  device_count: number
  overflow: number
}

export interface StartSessionRequest {
  title?: string
  class_name?: string
  /** 并班：多班级；非空时优先于 class_name。 */
  class_names?: string[]
  expires_in_sec?: number
  device_ids?: string[]
  group_ids?: number[]
  require_password?: boolean
  checkin_mode?: CheckinMode | ''
  checkin_secret?: string
  late_after_min?: number
  force_checkin?: boolean
  force_topmost_interval_sec?: number
  force_emergency_code?: string
  checkout_enabled?: boolean
  checkout_trigger?: CheckoutTrigger
  checkout_before_end_min?: number
  checkout_mode?: CheckoutMode
  checkout_secret?: string
  checkout_force?: boolean
  /** 容量警告后执意开课时传 true。 */
  force?: boolean
}

export async function startClassSession(
  req: StartSessionRequest,
): Promise<{ ok: boolean; capacity?: CapacityWarning | null } & Record<string, any>> {
  return api.post('/class-session/start', req)
}

export async function getActiveSession() {
  return api.get('/class-session/active')
}

export async function getSessionDetail(sessionId: number): Promise<SessionDetailResponse> {
  return api.get(`/class-session/${sessionId}`)
}

export async function closeSession(sessionId: number, reason: string) {
  return api.post(`/class-session/${sessionId}/close`, { reason })
}

export async function unbindStudent(sessionId: number, studentId: string, reason: string = '') {
  return api.post(`/class-session/${sessionId}/unbind`, { student_id: studentId, reason })
}

export async function resendCheckin(sessionId: number, deviceIds: string[] = []) {
  return api.post(`/class-session/${sessionId}/resend`, { device_ids: deviceIds })
}

export async function cancelForceCheckin(
  sessionId: number,
  opts: { device_ids?: string[]; cancel_all?: boolean },
): Promise<{ ok: boolean; cancel_all: boolean; device_ids: string[]; session?: ClassSession }> {
  return api.post(`/class-session/${sessionId}/force-checkin/cancel`, {
    device_ids: opts.device_ids || [],
    cancel_all: Boolean(opts.cancel_all),
  })
}

export async function updateCheckinSecret(
  sessionId: number,
  req: { checkin_mode?: CheckinMode; checkin_secret?: string },
): Promise<{ ok: boolean; session: ClassSession }> {
  return api.post(`/class-session/${sessionId}/checkin-secret`, req)
}

export async function startCheckout(
  sessionId: number,
  req: { checkout_mode?: CheckoutMode; checkout_secret?: string; checkout_force?: boolean } = {},
): Promise<{ ok: boolean; target_count: number; session: ClassSession }> {
  return api.post(`/class-session/${sessionId}/checkout/start`, req)
}

export async function closeCheckout(
  sessionId: number,
): Promise<{ ok: boolean; session: ClassSession }> {
  return api.post(`/class-session/${sessionId}/checkout/close`)
}

export async function resendCheckout(
  sessionId: number,
  deviceIds: string[] = [],
): Promise<{ ok: boolean; target_count: number }> {
  return api.post(`/class-session/${sessionId}/checkout/resend`, { device_ids: deviceIds })
}

export async function proxyCheckout(
  sessionId: number,
  studentIds: string[],
): Promise<{ ok: boolean; checked_out: { student_id: string; student_name: string; device_id: string }[]; skipped: { student_id: string; error: string }[] }> {
  return api.post(`/class-session/${sessionId}/checkout/proxy`, { student_ids: studentIds })
}

export interface EditSessionRequest {
  title?: string
  class_name?: string
  /** 并班：多班级；非空时优先于 class_name。 */
  class_names?: string[]
  started_at?: string
  expires_at?: string
}

export async function editSession(sessionId: number, req: EditSessionRequest) {
  return api.post(`/class-session/${sessionId}/edit`, req)
}

export async function assignCheckin(sessionId: number, deviceId: string, studentId: string) {
  return api.post(`/class-session/${sessionId}/assign`, { device_id: deviceId, student_id: studentId })
}

export interface ListSessionsQuery {
  limit?: number
  offset?: number
  keyword?: string
  start_date?: string
  end_date?: string
  status?: 'active' | 'closed' | ''
  /** 班级名精确过滤（区别于 keyword 的模糊匹配）。 */
  class_name?: string
}

export interface ListSessionsResponse {
  ok: boolean
  sessions: ClassSession[]
  /** 同条件总数（分页用）。 */
  total: number
}

export async function listSessions(query: ListSessionsQuery = {}): Promise<ListSessionsResponse> {
  const { limit = 20, offset = 0, keyword, start_date, end_date, status, class_name } = query
  return api.get('/class-session/list', {
    params: {
      limit,
      offset,
      keyword: keyword || undefined,
      start_date: start_date || undefined,
      end_date: end_date || undefined,
      status: status || undefined,
      class_name: class_name || undefined,
    },
  })
}

/** 历史课堂里出现过的班级名（去重），班级下拉用。 */
export async function listSessionClassNames(): Promise<{ ok: boolean; class_names: string[] }> {
  return api.get('/class-session/class-names')
}

/**
 * 下载课堂签到 CSV。
 * 必须走 axios（自动带 JWT），不能用 window.open —— 后者发起的浏览器原生请求
 * 不经过 axios 拦截器，无 Authorization 头会被后端判为「未登录」(401)。
 */
export async function downloadSessionCsv(sessionId: number, filename?: string): Promise<void> {
  const resp = await api.get(`/class-session/${sessionId}/export.csv`, { responseType: 'blob' })
  const blob = resp as unknown as Blob
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename || `class_session_${sessionId}.csv`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  setTimeout(() => URL.revokeObjectURL(url), 500)
}

export async function deleteSessions(sessionIds: number[]) {
  return api.post('/class-session/delete', { session_ids: sessionIds })
}

export async function markAttendance(
  sessionId: number,
  studentId: string,
  status: RosterManualStatus,
  note?: string,
): Promise<{ ok: boolean; session_id: number; student_id: string; status: string }> {
  // note 省略 = 服务端保留原备注；传字符串（含 ''）才覆盖写。
  return api.post(`/class-session/${sessionId}/attendance/mark`, {
    student_id: studentId,
    status,
    ...(note !== undefined ? { note } : {}),
  })
}

/** 单独编辑某名册学生的备注（不动考勤状态），空字符串即清除。 */
export async function setAttendanceNote(
  sessionId: number,
  studentId: string,
  note: string,
): Promise<{ ok: boolean; session_id: number; student_id: string; note: string }> {
  return api.post(`/class-session/${sessionId}/attendance/note`, {
    student_id: studentId,
    note,
  })
}

export async function addToRoster(
  sessionId: number,
  studentIds: string[],
): Promise<{ ok: boolean; inserted_count: number }> {
  return api.post(`/class-session/${sessionId}/roster/add`, { student_ids: studentIds })
}

export async function removeFromRoster(
  sessionId: number,
  studentId: string,
): Promise<{ ok: boolean }> {
  return api.delete(`/class-session/${sessionId}/roster/${encodeURIComponent(studentId)}`)
}

/**
 * 座位补签：把名册内学生（含临时学员）绑定到指定设备，纯记录修正。
 * 进行中/已结束课堂都可用；不触发积分/聊天等签到副作用（区别于 assignCheckin）。
 */
export async function assignSeat(
  sessionId: number,
  studentId: string,
  deviceId: string,
): Promise<{ ok: boolean; student_id: string; student_name: string; device_id: string; session_active: boolean }> {
  return api.post(`/class-session/${sessionId}/assign-seat`, { student_id: studentId, device_id: deviceId })
}

/**
 * 添加临时占位学员：不在学生库中的学生（外班/校外临时来上课），只进本课堂名册
 * 留出勤记录（伪学号服务端生成），不写 students 表、不污染任何班级的学生名单。
 */
export async function addTempToRoster(
  sessionId: number,
  name: string,
  status: '' | 'auto' | 'present' | 'absent' | 'leave' | 'late' | 'early_leave' = 'present',
  note = '',
): Promise<{ ok: boolean; student_id: string; student_name: string; status: string }> {
  return api.post(`/class-session/${sessionId}/roster/add-temp`, { name, status, note })
}

/**
 * 硬移除某学生在本课堂的签到 + 名册记录（修正误签数据，后端写审计）。
 * 区别于 unbindStudent（软解绑、保留记录）与 removeFromRoster（仅删名册）。
 */
export async function removeSessionMember(
  sessionId: number,
  studentId: string,
  reason = '',
): Promise<{ ok: boolean; removed_binding: number; removed_roster: number; student_id: string }> {
  return api.post(`/class-session/${sessionId}/remove-member`, { student_id: studentId, reason })
}

export interface BindingByDevice {
  id: number
  session_id: number
  student_id: string
  student_name: string
  student_class: string
  device_id: string
  bound_at: string
  unbound_at: string
  unbound_by: string
  unbound_reason: string
  session_title: string
  session_class_name: string
  session_status: 'active' | 'closed'
}

export interface BindingsByDeviceQuery {
  device_id: string
  start_time?: string
  end_time?: string
  class_name?: string
  limit?: number
  offset?: number
}

export interface BindingsByDeviceResponse {
  ok: boolean
  items: BindingByDevice[]
  total: number
}

export async function listBindingsByDevice(
  query: BindingsByDeviceQuery,
): Promise<BindingsByDeviceResponse> {
  return api.get('/class-session/bindings/by-device', { params: query })
}

export interface BindingsByStudentQuery {
  keyword: string
  start_time?: string
  end_time?: string
  class_name?: string
  limit?: number
  offset?: number
}

export async function listBindingsByStudent(
  query: BindingsByStudentQuery,
): Promise<BindingsByDeviceResponse> {
  return api.get('/class-session/bindings/by-student', { params: query })
}

// ===== 预约上课 (Scheduled Class Start) =====

export interface ScheduleSessionRequest {
  scheduled_at: string // YYYY-MM-DDTHH:mm:ss 本地
  title?: string
  class_name?: string
  /** 并班：多班级；非空时优先于 class_name。 */
  class_names?: string[]
  expires_in_sec?: number
  device_ids?: string[]
  group_ids?: number[]
  require_password?: boolean
  checkin_mode?: CheckinMode | ''
  checkin_secret?: string
  late_after_min?: number
  force_checkin?: boolean
  force_topmost_interval_sec?: number
  force_emergency_code?: string
  checkout_enabled?: boolean
  checkout_trigger?: CheckoutTrigger
  checkout_before_end_min?: number
  checkout_mode?: CheckoutMode
  checkout_secret?: string
  checkout_force?: boolean
  force?: boolean
}

export interface ClassSessionSchedule {
  id: number
  created_by: string
  scheduled_at: string
  title: string
  class_name: string
  expires_in_sec: number
  target_device_ids: string[]
  target_group_ids: number[]
  status: 'pending' | 'fired' | 'cancelled' | 'skipped'
  created_at: string
  fired_at: string
  cancelled_at: string
  fired_session_id: number
  skip_reason: string
  /** 0=到点提醒手动开始，1=到点自动开课（排课表课次与预约共表，行内含此列）。 */
  auto_fire?: number
}

export async function scheduleClassSession(
  req: ScheduleSessionRequest,
): Promise<{ ok: boolean; schedule: ClassSessionSchedule; capacity?: CapacityWarning | null }> {
  return api.post('/class-session/schedule', req)
}

export async function getPendingSchedule(): Promise<{
  ok: boolean
  schedule: ClassSessionSchedule | null
}> {
  return api.get('/class-session/schedule/pending')
}

export async function listSchedules(params: {
  limit?: number
  offset?: number
  status?: 'pending' | 'fired' | 'cancelled' | 'skipped' | ''
} = {}): Promise<{ ok: boolean; schedules: ClassSessionSchedule[] }> {
  return api.get('/class-session/schedule/list', { params })
}

export async function cancelSchedule(scheduleId: number): Promise<{ ok: boolean }> {
  return api.post(`/class-session/schedule/${scheduleId}/cancel`)
}

// ===== 补课 (Makeup) =====
export interface MakeupCandidate {
  session_id: number
  title: string
  class_name: string
  created_by: string
  started_at: string
  created_at: string
  status: 'absent' | 'leave' | 'late' | 'early_leave' | 'pending'
  note: string
}

export async function listMakeupCandidates(params: {
  student_id: string
  exclude_session_id?: number
  keyword?: string
  limit?: number
  offset?: number
}): Promise<{ ok: boolean; items: MakeupCandidate[]; total: number }> {
  return api.get('/class-session/makeup/candidates', { params })
}

export async function markMakeup(
  sessionId: number,
  studentId: string,
  originalSessionIds: number[],
  note = '',
): Promise<{ ok: boolean; created: number[]; skipped: number[] }> {
  return api.post(`/class-session/${sessionId}/makeup/mark`, {
    student_id: studentId, original_session_ids: originalSessionIds, note,
  })
}

export async function unmarkMakeup(
  sessionId: number,
  studentId: string,
): Promise<{ ok: boolean }> {
  return api.post(`/class-session/${sessionId}/makeup/unmark`, { student_id: studentId })
}

/** 从原课(漏课)一侧取消该生补课：sessionId = 原课。 */
export function unmarkMakeupOrigin(sessionId: number, studentId: string): Promise<{ ok: boolean; removed: boolean }> {
  return api.post(`/class-session/${sessionId}/makeup/unmark-origin`, { student_id: studentId })
}

// ===== 批量补课 / 解绑 / 考勤 =====
export interface CommonMakeupCandidate {
  session_id: number
  title: string
  class_name: string
  created_by: string
  started_at: string
  created_at: string
  miss_count: number
}

export async function listCommonMakeupCandidates(params: {
  session_id: number
  student_ids: string[]
  keyword?: string
}): Promise<{ ok: boolean; items: CommonMakeupCandidate[]; total: number }> {
  return api.post('/class-session/makeup/common-candidates', params)
}

export async function batchMarkMakeup(
  sessionId: number,
  studentIds: string[],
  originalSessionIds: number[],
  note = '',
): Promise<{ ok: boolean; results: { student_id: string; created?: number[]; skipped?: number[]; error?: string }[] }> {
  return api.post(`/class-session/${sessionId}/makeup/batch-mark`, {
    student_ids: studentIds, original_session_ids: originalSessionIds, note,
  })
}

export async function batchUnbind(
  sessionId: number,
  studentIds: string[],
  reason = '',
): Promise<{ ok: boolean; unbound: { student_id: string; device_id: string }[]; skipped: { student_id: string; error: string }[] }> {
  return api.post(`/class-session/${sessionId}/unbind/batch`, { student_ids: studentIds, reason })
}

export async function batchMarkAttendance(
  sessionId: number,
  studentIds: string[],
  status: '' | 'auto' | 'present' | 'absent' | 'leave' | 'late' | 'early_leave',
  note?: string,
): Promise<{ ok: boolean; marked: string[]; skipped: { student_id: string; error: string }[] }> {
  // note 省略 = 保留各学生原备注
  return api.post(`/class-session/${sessionId}/attendance/batch-mark`, {
    student_ids: studentIds, status,
    ...(note !== undefined ? { note } : {}),
  })
}

// ===== 学生考勤历史 / 总览 =====
export interface StudentHistoryItem {
  session_id: number
  title: string
  class_name: string
  created_by: string
  date: string
  session_status: 'active' | 'closed'
  display_status: RosterDisplayStatus
  note: string
  marked_by: string
  marked_at: string
  made_up_by_session_id: number | null
  /** 本行是补课课次时：它补了哪些原课（带标题/日期，供列表内定位）。 */
  makeup_of?: { session_id: number; title: string; date: string }[]
}

export async function getStudentHistory(params: {
  student_id: string
  start_date?: string
  end_date?: string
  status?: string
  /** true=只看「缺勤/请假/迟到/早退且未被补课覆盖」。 */
  unmade_only?: boolean
  limit?: number
  offset?: number
}): Promise<{
  ok: boolean
  items: StudentHistoryItem[]
  summary: Record<string, number>
  total: number
}> {
  return api.get('/class-session/student-history', { params })
}

export interface OverviewGroup {
  key: string
  session_count: number
  roster_total: number
  present: number; absent: number; leave: number; late: number
  early_leave: number; pending: number; makeup: number
  attendance_rate: number
}
export async function getAttendanceOverview(params: {
  group_by?: string
  start_date?: string
  end_date?: string
} = {}): Promise<{
  ok: boolean
  groups: OverviewGroup[]
  chronic_absentees: { student_id: string; student_name: string; absent_count: number; non_present_count: number }[]
  makeup: { missed_total: number; made_up: number }
}> {
  return api.get('/class-session/attendance-overview', { params })
}

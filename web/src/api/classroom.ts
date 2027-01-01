import api from './index'

export function getTeachingPick(classId: number) {
  return api.get('/classroom/random-pick/public', { params: { class_id:classId }, skipErrorToast:true })
}

export type ClassroomAction = 'lock' | 'unlock' | 'lock_screen' | 'unlock_screen'

export interface ClassroomCommandRequest {
  device_ids: string[]
  action: ClassroomAction
  message?: string
  bg_color?: string
  text_color?: string
  title?: string
  lock_input?: boolean
  lock_keyboard?: boolean
  lock_mouse?: boolean
  lock_sound?: boolean
}

export interface ClassroomCommandResult {
  ok: boolean
  error?: string
}

export interface ClassroomCommandResponse {
  ok: boolean
  results?: Record<string, ClassroomCommandResult>
  error?: string
}

export type PolicyType = 'blacklist' | 'whitelist'

export interface ClassroomPolicyItem {
  process_name: string
  policy_type: PolicyType
  enabled: boolean
  auto_start: boolean
  start_command: string
}

export interface ClassroomPolicyPayload {
  version: string
  items: ClassroomPolicyItem[]
}

export interface ClassroomPolicyResponse {
  ok: boolean
  policy: ClassroomPolicyPayload
}

export interface ClassroomPolicyUpdateResponse {
  ok: boolean
  count: number
  policy: ClassroomPolicyPayload
}

export interface ClassroomPolicyDispatchResponse {
  ok: boolean
  results: Record<string, ClassroomCommandResult>
  target_device_ids: string[]
  policy_version: string
}

export interface ClassroomReceipt {
  id: number
  device_id: string
  module: string
  action: string
  status: string
  message: string
  created_at: string
}

export interface ClassroomReceiptResponse {
  ok: boolean
  receipts: ClassroomReceipt[]
}

export async function sendClassroomCommand(req: ClassroomCommandRequest): Promise<ClassroomCommandResponse> {
  return api.post('/classroom/command', req)
}

export interface LockScreenOptions {
  message?: string
  bg_color?: string
  text_color?: string
  title?: string
  lock_input?: boolean
  lock_keyboard?: boolean
  lock_mouse?: boolean
  lock_sound?: boolean
}

export async function lockScreens(deviceIds: string[], options?: LockScreenOptions): Promise<ClassroomCommandResponse> {
  return sendClassroomCommand({ device_ids: deviceIds, action: 'lock', ...options })
}

export async function getLockSettings(): Promise<{ ok: boolean; settings: LockScreenOptions }> {
  return api.get('/classroom/lock-settings')
}

export async function saveLockSettings(settings: LockScreenOptions): Promise<{ ok: boolean; settings: LockScreenOptions }> {
  return api.put('/classroom/lock-settings', settings)
}

export async function unlockScreens(deviceIds: string[]): Promise<ClassroomCommandResponse> {
  return sendClassroomCommand({ device_ids: deviceIds, action: 'unlock' })
}

export async function lockInput(deviceIds: string[], lockKeyboard = true, lockMouse = true): Promise<ClassroomCommandResponse> {
  return api.post('/classroom/input-lock', { device_ids: deviceIds, action: 'lock', lock_keyboard: lockKeyboard, lock_mouse: lockMouse })
}

export async function unlockInput(deviceIds: string[]): Promise<ClassroomCommandResponse> {
  return api.post('/classroom/input-lock', { device_ids: deviceIds, action: 'unlock' })
}

export async function lockDesktop(deviceIds: string[]): Promise<ClassroomCommandResponse> {
  return api.post('/classroom/desktop-lock', { device_ids: deviceIds, action: 'lock' })
}

export async function unlockDesktop(deviceIds: string[]): Promise<ClassroomCommandResponse> {
  return api.post('/classroom/desktop-lock', { device_ids: deviceIds, action: 'unlock' })
}

export async function blockHotkeys(deviceIds: string[]): Promise<ClassroomCommandResponse> {
  return api.post('/classroom/hotkey-block', { device_ids: deviceIds, action: 'block' })
}

export async function unblockHotkeys(deviceIds: string[]): Promise<ClassroomCommandResponse> {
  return api.post('/classroom/hotkey-block', { device_ids: deviceIds, action: 'unblock' })
}

export async function getClassroomAppPolicy(): Promise<ClassroomPolicyResponse> {
  return api.get('/classroom/app-policy')
}

export async function updateClassroomAppPolicy(items: ClassroomPolicyItem[]): Promise<ClassroomPolicyUpdateResponse> {
  return api.put('/classroom/app-policy', { items })
}

export async function pushClassroomAppPolicy(
  deviceIds: string[],
  guardianEnabled?: boolean,
  guardianIntervalSec?: number
): Promise<ClassroomPolicyDispatchResponse> {
  const body: Record<string, unknown> = { device_ids: deviceIds }
  if (guardianEnabled !== undefined) body.guardian_enabled = guardianEnabled
  if (guardianIntervalSec !== undefined) body.guardian_interval_sec = guardianIntervalSec
  return api.post('/classroom/app-policy/push', body)
}

export async function applyClassroomAppPolicy(
  deviceIds: string[],
  dryRun: boolean,
  guardianEnabled?: boolean,
  guardianIntervalSec?: number
): Promise<ClassroomPolicyDispatchResponse> {
  const body: Record<string, unknown> = { device_ids: deviceIds, dry_run: dryRun }
  if (guardianEnabled !== undefined) body.guardian_enabled = guardianEnabled
  if (guardianIntervalSec !== undefined) body.guardian_interval_sec = guardianIntervalSec
  return api.post('/classroom/app-policy/apply', body)
}

export async function getClassroomAppPolicyReceipts(limit = 100): Promise<ClassroomReceiptResponse> {
  return api.get(`/classroom/app-policy/receipts?limit=${Math.max(1, Math.min(limit, 500))}`)
}

// ===== 策略模板 =====

export interface AppPolicyTemplate {
  id: number
  name: string
  description: string
  category: 'builtin' | 'custom'
  items: ClassroomPolicyItem[]
  guardian_enabled: boolean
  guardian_interval_sec: number
  created_by: string
  created_at: string
  updated_at: string
}

export async function listAppPolicyTemplates(): Promise<{ ok: boolean; templates: AppPolicyTemplate[] }> {
  return api.get('/classroom/app-policy/templates')
}

export async function createAppPolicyTemplate(data: {
  name: string
  description?: string
  items: ClassroomPolicyItem[]
  guardian_enabled?: boolean
  guardian_interval_sec?: number
}): Promise<{ ok: boolean; template: AppPolicyTemplate }> {
  return api.post('/classroom/app-policy/templates', data)
}

export async function updateAppPolicyTemplate(id: number, data: {
  name?: string
  description?: string
  items?: ClassroomPolicyItem[]
  guardian_enabled?: boolean
  guardian_interval_sec?: number
}): Promise<{ ok: boolean; template: AppPolicyTemplate }> {
  return api.put(`/classroom/app-policy/templates/${id}`, data)
}

export async function deleteAppPolicyTemplate(id: number): Promise<{ ok: boolean }> {
  return api.delete(`/classroom/app-policy/templates/${id}`)
}

export async function applyAppPolicyTemplate(
  templateId: number,
  deviceIds: string[],
  groupIds: number[] = []
): Promise<{ ok: boolean; sync_results: Record<string, unknown>; apply_results: Record<string, unknown> }> {
  return api.post(`/classroom/app-policy/templates/${templateId}/apply`, { device_ids: deviceIds, group_ids: groupIds })
}

// ===== 定时策略 =====

export interface AppPolicySchedule {
  id: number
  name: string
  template_id: number
  template_name: string
  schedule_type: 'once' | 'recurring'
  activate_at: string
  deactivate_at: string
  days: string
  start_time: string
  end_time: string
  device_ids: string[]
  group_ids: number[]
  enabled: boolean
  last_activated_at: string
  last_deactivated_at: string
  created_by: string
  created_at: string
}

export async function listAppPolicySchedules(): Promise<{ ok: boolean; schedules: AppPolicySchedule[] }> {
  return api.get('/classroom/app-policy/schedules')
}

export async function createAppPolicySchedule(data: {
  name?: string
  template_id: number
  schedule_type: 'once' | 'recurring'
  activate_at?: string
  deactivate_at?: string
  days?: string
  start_time?: string
  end_time?: string
  device_ids?: string[]
  group_ids?: number[]
}): Promise<{ ok: boolean; schedule: { id: number; name: string } }> {
  return api.post('/classroom/app-policy/schedules', data)
}

export async function updateAppPolicySchedule(id: number, data: Record<string, unknown>): Promise<{ ok: boolean }> {
  return api.put(`/classroom/app-policy/schedules/${id}`, data)
}

export async function deleteAppPolicySchedule(id: number): Promise<{ ok: boolean }> {
  return api.delete(`/classroom/app-policy/schedules/${id}`)
}

export async function toggleAppPolicySchedule(id: number): Promise<{ ok: boolean; enabled: boolean }> {
  return api.post(`/classroom/app-policy/schedules/${id}/toggle`)
}

// ===== 拦截审计日志 =====

export interface EnforcementLog {
  id: number
  device_id: string
  process_name: string
  action: string
  policy_type: string
  policy_version: string
  success: boolean
  message: string
  client_ts: string
  received_at: string
}

export async function queryEnforcementLogs(params: {
  device_id?: string
  process_name?: string
  action?: string
  start_time?: string
  end_time?: string
  limit?: number
} = {}): Promise<{ ok: boolean; logs: EnforcementLog[] }> {
  const query = new URLSearchParams()
  if (params.device_id) query.set('device_id', params.device_id)
  if (params.process_name) query.set('process_name', params.process_name)
  if (params.action) query.set('action', params.action)
  if (params.start_time) query.set('start_time', params.start_time)
  if (params.end_time) query.set('end_time', params.end_time)
  if (params.limit) query.set('limit', String(params.limit))
  const qs = query.toString()
  return api.get(`/classroom/app-policy/enforcement-logs${qs ? '?' + qs : ''}`)
}

// ===== 进程管理 =====

export interface ProcessInfo {
  name: string
  pid: number
  window_title: string
  exe_path: string
  mem_usage: string
  status: string
  category: 'foreground' | 'background' | 'system'
}

export async function listDeviceProcesses(deviceId: string): Promise<{ ok: boolean; processes: ProcessInfo[]; error?: string }> {
  return api.post('/classroom/processes/list', { device_id: deviceId })
}

export async function killProcess(params: {
  device_ids: string[]
  group_ids?: number[]
  pid?: number
  process_name?: string
}): Promise<{ ok: boolean; results: Record<string, { ok: boolean; message?: string }>; error?: string }> {
  return api.post('/classroom/processes/kill', params)
}

export async function addProcessToPolicy(
  processName: string,
  policyType: 'blacklist' | 'whitelist',
  opts?: { layer?: AppPolicyLayer; target_id?: string },
): Promise<{ ok: boolean; id?: number; count?: number; error?: string }> {
  return api.post('/classroom/processes/add-to-policy', {
    process_name: processName,
    policy_type: policyType,
    ...(opts?.layer ? { layer: opts.layer } : {}),
    ...(opts?.target_id !== undefined ? { target_id: opts.target_id } : {}),
  })
}

// ===== 窗口控制 =====

export async function controlWindow(params: {
  device_ids: string[]
  pid: number
  window_action: 'maximize' | 'minimize' | 'restore'
  process_name?: string
}): Promise<{ ok: boolean; results?: Record<string, { ok: boolean; message?: string }>; error?: string }> {
  return api.post('/classroom/processes/control-window', params)
}

// ===== 进程保护 =====

export type ProtectMode = 'close' | 'close_max_top' | 'keep_minimized'

export interface ProtectProcessItem {
  process_name: string
  start_command?: string
  auto_restart?: boolean
  mode?: ProtectMode
}

export async function protectProcesses(params: {
  device_ids: string[]
  group_ids?: number[]
  processes: ProtectProcessItem[]
}): Promise<{ ok: boolean; results?: Record<string, { ok: boolean }>; error?: string }> {
  return api.post('/classroom/processes/protect', params)
}

export async function unprotectProcesses(params: {
  device_ids: string[]
  group_ids?: number[]
}): Promise<{ ok: boolean; error?: string }> {
  return api.post('/classroom/processes/unprotect', params)
}

// ===== 关键词拦截 =====

export interface KeywordItem {
  id?: number
  keyword: string
  enabled: boolean
  layer?: AppPolicyLayer
  target_id?: string
}

export async function getAppPolicyKeywords(params?: {
  layer?: AppPolicyLayer
  target_id?: string
}): Promise<{ ok: boolean; keywords: KeywordItem[] }> {
  return api.get('/classroom/app-policy/keywords', { params })
}

export async function updateAppPolicyKeywords(keywords: KeywordItem[]): Promise<{ ok: boolean; keywords: KeywordItem[] }> {
  return api.put('/classroom/app-policy/keywords', { keywords })
}

export async function addAppPolicyKeyword(
  keyword: string,
  opts?: { layer?: AppPolicyLayer; target_id?: string },
): Promise<{ ok: boolean; keywords: KeywordItem[] }> {
  return api.post('/classroom/app-policy/keywords/add', {
    keyword,
    ...(opts?.layer ? { layer: opts.layer } : {}),
    ...(opts?.target_id !== undefined ? { target_id: opts.target_id } : {}),
  })
}

export async function deleteAppPolicyKeyword(id: number): Promise<{ ok: boolean }> {
  return api.delete(`/classroom/app-policy/keywords/${id}`)
}

export async function getWhitelistMode(): Promise<{ ok: boolean; enabled: boolean }> {
  return api.get('/classroom/app-policy/whitelist-mode')
}

export async function setWhitelistMode(enabled: boolean): Promise<{ ok: boolean; enabled: boolean }> {
  return api.put('/classroom/app-policy/whitelist-mode', { enabled })
}

export async function getPolicyMode(): Promise<{ ok: boolean; blacklist_enabled: boolean; whitelist_enabled: boolean }> {
  return api.get('/classroom/app-policy/mode')
}

export async function setPolicyMode(mode: { blacklist_enabled?: boolean; whitelist_enabled?: boolean }): Promise<{ ok: boolean; blacklist_enabled: boolean; whitelist_enabled: boolean }> {
  return api.put('/classroom/app-policy/mode', mode)
}

// ===== 开机自启推送 =====

export interface AutoSyncSettings {
  ok: boolean
  enabled: boolean            // 声明式始终启用
  guardian_enabled: boolean   // 守护常驻
  guardian_interval_sec: number
}

// 自动同步（连接时下发）——对齐 NetGuard 的"自动同步规则"。
// 声明式模型：保存即下发到在线设备、离线设备重连自动补发，始终启用；仅守护间隔可配置。
export async function getAutoSync(): Promise<AutoSyncSettings> {
  return api.get('/classroom/app-policy/auto-sync')
}

export async function setAutoSync(data: {
  guardian_interval_sec?: number
}): Promise<AutoSyncSettings> {
  return api.put('/classroom/app-policy/auto-sync', data)
}

// ===== 三层分层规则 (v68)：global / group / device =====

export type AppPolicyLayer = 'global' | 'group' | 'device'
export type AppPolicyMatchType = 'name' | 'path' | 'publisher' | 'sha256' | 'title'

export interface AppPolicyRule {
  id: number
  match_type: AppPolicyMatchType
  match_value: string
  process_name: string
  policy_type: 'blacklist' | 'whitelist'
  layer: AppPolicyLayer
  target_id: string
  enabled: number
  auto_start: number
  start_command: string
  note: string
  created_by: string
  created_at: string
  updated_at: string
}

export interface EffectiveAppPolicyItem {
  match_type: AppPolicyMatchType
  match_value: string
  process_name: string
  policy_type: 'blacklist' | 'whitelist'
  auto_start: boolean
  start_command: string
  source: AppPolicyLayer
}

export interface EffectiveAppPolicyConfig {
  policy_version: string
  is_bigscreen?: boolean
  items: EffectiveAppPolicyItem[]
  keywords: { keyword: string; match_type: string; source: AppPolicyLayer }[]
  blacklist_enabled: boolean
  blacklist_source?: 'global' | 'group' | 'device' | 'bigscreen'
  whitelist_enabled: boolean
  whitelist_source?: 'global' | 'group' | 'device' | 'bigscreen'
  protection: any[]
}

export interface AppPolicyEnableOverrideRow {
  layer: 'group' | 'device'
  target_id: string
  blacklist_enabled: boolean | null
  whitelist_enabled: boolean | null
  updated_at: string
  updated_by: string
}

export interface AppPolicyEnableOverridesResponse {
  ok: boolean
  global: { blacklist_enabled: boolean; whitelist_enabled: boolean }
  overrides: AppPolicyEnableOverrideRow[]
  effective_by_device: Record<string, {
    blacklist_enabled: boolean
    blacklist_source: 'global' | 'group' | 'device'
    whitelist_enabled: boolean
    whitelist_source: 'global' | 'group' | 'device'
  }>
}

export async function getAppPolicyEnableOverrides(): Promise<AppPolicyEnableOverridesResponse> {
  return api.get('/classroom/app-policies/enable-overrides')
}

export async function resetAppPolicyEnableOverrides(payload: {
  scope?: 'all' | 'groups' | 'devices'
  targets?: Array<{ layer: 'group' | 'device'; target_id: string }>
} = {}): Promise<{ ok: boolean; cleared: number }> {
  return api.post('/classroom/app-policies/enable-overrides/reset', payload)
}

export async function listAppPolicies(layer?: AppPolicyLayer, targetId?: string): Promise<{ ok: boolean; rules: AppPolicyRule[] }> {
  return api.get('/classroom/app-policies', { params: { layer, target_id: targetId } })
}

export async function createAppPolicy(data: {
  match_type: AppPolicyMatchType
  match_value: string
  policy_type: 'blacklist' | 'whitelist'
  layer: AppPolicyLayer
  target_id?: string
  enabled?: boolean
  auto_start?: boolean
  start_command?: string
  note?: string
  force?: boolean
}): Promise<{ ok: boolean; id: number }> {
  return api.post('/classroom/app-policies', data)
}

export async function updateAppPolicy(ruleId: number, data: Partial<{
  match_type: AppPolicyMatchType
  match_value: string
  policy_type: 'blacklist' | 'whitelist'
  enabled: boolean
  auto_start: boolean
  start_command: string
  note: string
  force: boolean
}>): Promise<{ ok: boolean }> {
  return api.put(`/classroom/app-policies/${ruleId}`, data)
}

export async function deleteAppPolicy(ruleId: number): Promise<{ ok: boolean }> {
  return api.delete(`/classroom/app-policies/${ruleId}`)
}

export async function setAppPolicyEnable(data: {
  layer: AppPolicyLayer
  target_id?: string
  blacklist_enabled?: boolean | null
  whitelist_enabled?: boolean | null
}): Promise<{ ok: boolean; scheduled?: boolean; online_count?: number }> {
  return api.post('/classroom/app-policies/enable', data)
}

// 预演/有效规则视图：返回某设备三层合并后的最终生效策略（不执行）
export async function getEffectiveAppPolicy(deviceId: string): Promise<{ ok: boolean; config: EffectiveAppPolicyConfig }> {
  return api.get('/classroom/app-policies/effective', { params: { device_id: deviceId } })
}

// ===== 课堂互动：点名 / 抢答 / 投票 =====

export type InteractionType = 'rollcall' | 'quick_answer' | 'poll' | 'random_pick' | 'quick_quiz' | 'number_bomb'
export type InteractionAction = 'rollcall_checkin' | 'quick_answer_buzz' | 'poll_vote' | 'quiz_submit' | 'number_bomb_pick'

export interface InteractionTarget {
  id: string
  name: string
  bound_student_name?: string
  status: string
  ip: string
  group_id: number | null
  group_name: string
  responded: boolean
  /** random_pick 专用：绑定学生装备的商城头像 id（名册模式为名册头像） */
  avatar_file_id?: string
}

export interface InteractionSession {
  id: number
  type: InteractionType
  status: string
  title: string
  question: string
  options: string[]
  created_at: string
  created_by: string
  started_at: string
  expires_at: string
  closed_at: string
  target_device_ids: string[]
  target_group_ids: number[]
  winner_device_id: string
  winner_at: string
  extras?: QuizSessionExtras | NumberBombExtras | Record<string, unknown>
}

export interface InteractionResponseItem {
  id: number
  device_id: string
  device_name: string
  student_name?: string
  group_id: number | null
  group_name: string
  action: InteractionAction
  option_index: number
  payload: Record<string, unknown>
  created_at: string
  selected?: number[]
  is_correct?: boolean
}

export interface QuizSessionExtras {
  question_type: 'single' | 'multiple' | 'judge'
  stem: string
  stem_images: string[]
  options: { text: string; images: string[] }[]
  correct_answer: number[]
  analysis: string
  source_question_id?: number | null
  source_bank_id?: number | null
  results_revealed: boolean
}

export interface QuizStats {
  question_type: 'single' | 'multiple' | 'judge'
  option_count: number
  correct_count: number
  per_option_counts: number[]
  accuracy: number
  results_revealed: boolean
}

export interface InteractionStats {
  target_count: number
  response_count: number
  absent_count: number
  poll_counts: number[]
  quiz?: QuizStats
}

export interface InteractionDetailResponse {
  ok: boolean
  /** 服务器当前时钟(naive ISO)。倒计时用它锚定服务器时间,不受浏览器时钟偏差影响 */
  server_now?: string
  session: InteractionSession
  targets: InteractionTarget[]
  responses: InteractionResponseItem[]
  stats: InteractionStats
  picked?: RandomPickCandidate[]
  round?: RandomPickRoundInfo
  results?: Record<string, ClassroomCommandResult>
  closed?: boolean
  error?: string
}

export interface InteractionListItem {
  id: number
  type: InteractionType
  status: string
  title: string
  question: string
  created_at: string
  created_by: string
  started_at: string
  expires_at: string
  closed_at: string
  target_count: number
  group_ids?: number[]
  group_names?: string[]
  class_names?: string[]
  students?: string[]
  winner_device_id: string
  winner_at: string
}

export interface InteractionSessionsResponse {
  ok: boolean
  sessions: InteractionListItem[]
  error?: string
}

export interface RollcallStartRequest {
  device_ids: string[]
  group_ids: number[]
  title: string
  duration_sec: number
}

export interface QuickAnswerStartRequest {
  device_ids: string[]
  group_ids: number[]
  question: string
  duration_sec: number
}

export interface PollStartRequest {
  device_ids: string[]
  group_ids: number[]
  question: string
  options: string[]
  duration_sec: number
}

export async function startRollcall(req: Partial<RollcallStartRequest>): Promise<InteractionDetailResponse> {
  return api.post('/classroom/rollcall/start', {
    device_ids: req.device_ids || [],
    group_ids: req.group_ids || [],
    title: req.title || '',
    duration_sec: req.duration_sec ?? 60
  })
}

export async function startQuickAnswer(req: Partial<QuickAnswerStartRequest>): Promise<InteractionDetailResponse> {
  return api.post('/classroom/quick-answer/start', {
    device_ids: req.device_ids || [],
    group_ids: req.group_ids || [],
    question: req.question || '',
    duration_sec: req.duration_sec ?? 30
  })
}

export async function startPoll(req: Partial<PollStartRequest>): Promise<InteractionDetailResponse> {
  return api.post('/classroom/poll/start', {
    device_ids: req.device_ids || [],
    group_ids: req.group_ids || [],
    question: req.question || '',
    options: req.options || [],
    duration_sec: req.duration_sec ?? 120
  })
}

export interface RandomPickCandidate {
  id: string
  name: string
  /** 学生已装备的商城头像资产 id；空串 = 未装备（前端画首字+渐变兜底） */
  avatar_file_id?: string
}

/** 一轮制进度（/random-pick/start 响应） */
export interface RandomPickRoundInfo {
  round_no: number
  pool_count: number
  picked_count: number
  /** 本次触发自动开新一轮（上轮抽完） */
  reset: boolean
  reset_reason: '' | 'exhausted' | 'waiting_offline'
}

export interface RandomPickStartRequest {
  teaching_class_id?: number
  sync_reveal?: boolean
  new_round?: boolean
  device_ids: string[]
  group_ids: number[]
  title: string
  pick_count: number
  designated_device_ids: string[]
  skip_animation?: boolean
  /** 非空 → 名册抽选（无需设备）：按班级学生名单随机抽取 */
  class_names?: string[]
}

export interface RandomPickResponse extends InteractionDetailResponse {
  draw_id?: string
  draw_no?: number
  round_picked?: RandomPickCandidate[]
  picked: RandomPickCandidate[]
  candidates: RandomPickCandidate[]
  round?: RandomPickRoundInfo
  /** 'devices' = 设备抽选 | 'roster' = 班级名册抽选 */
  pool_kind?: 'devices' | 'roster'
}

export async function startRandomPick(req: Partial<RandomPickStartRequest>): Promise<RandomPickResponse> {
  return api.post('/classroom/random-pick/start', {
    teaching_class_id: req.teaching_class_id || 0,
    sync_reveal: !!req.sync_reveal,
    new_round: !!req.new_round,
    device_ids: req.device_ids || [],
    group_ids: req.group_ids || [],
    title: req.title || '随机选人',
    pick_count: req.pick_count ?? 1,
    designated_device_ids: req.designated_device_ids || [],
    skip_animation: !!req.skip_animation,
    class_names: req.class_names || []
  })
}

/** 教师端跳过抽选动画时调用：通知在线学生端立即中断动画、直接揭晓。 */
export async function revealRandomPick(sessionId: number, drawNo = 0, revealedCount = 0, drawId = ''): Promise<{ ok: boolean; notified?: number }> {
  return api.post('/classroom/random-pick/reveal', { session_id: Math.max(1, sessionId), draw_no: drawNo, revealed_count: revealedCount, draw_id: drawId })
}

export async function listInteractionSessions(limit = 1000): Promise<InteractionSessionsResponse> {
  const n = Math.max(1, Math.min(limit, 2000))
  return api.get(`/classroom/interaction/sessions?limit=${n}`)
}

export async function getInteractionDetail(sessionId: number): Promise<InteractionDetailResponse> {
  return api.get(`/classroom/interaction/${Math.max(1, sessionId)}`)
}

export async function closeInteractionSession(sessionId: number, notifyClients = true): Promise<InteractionDetailResponse> {
  return api.post('/classroom/interaction/close', { session_id: Math.max(1, sessionId), notify_clients: !!notifyClients })
}

export async function showPollResultsToStudents(sessionId: number): Promise<InteractionDetailResponse> {
  return api.post('/classroom/interaction/poll/show-results', { session_id: Math.max(1, sessionId) })
}

// ── 课堂互动快捷加分 ──────────────────────────────────────────────────
// 给抢答/随机选人/小测等互动中表现好的学生加积分。前提：学生须已在课堂签到。

export interface InteractionAwardRequest {
  session_id: number
  device_ids: string[]
  delta: number
  reason_text?: string
  currency?: string
}

export interface InteractionAwardResultItem {
  device_id: string
  student_id?: string
  student_name?: string
  ok: boolean
  delta?: number
  new_total?: number
  reason?: string          // 跳过原因，如 'not_checked_in'
  error?: string
}

export interface InteractionAwardResponse {
  ok: boolean
  results: InteractionAwardResultItem[]
  ok_count: number          // 成功加分人数
  fail_count: number        // 加分失败人数
  skipped_count: number     // 因未签到被跳过的人数
}

export async function awardInteractionPoints(
  req: InteractionAwardRequest,
): Promise<InteractionAwardResponse> {
  return api.post('/classroom/interaction/award-points', {
    session_id: Math.max(1, req.session_id),
    device_ids: req.device_ids || [],
    delta: req.delta,
    reason_text: req.reason_text || '',
    currency: req.currency || '',
  })
}

export interface QuizOptionInput {
  text: string
  images: string[]
}

export interface QuickQuizStartRequest {
  device_ids: string[]
  group_ids: number[]
  title: string
  question_type: 'single' | 'multiple' | 'judge'
  stem: string
  stem_images: string[]
  options: QuizOptionInput[]
  correct_answer: number[]
  analysis?: string
  source_question_id?: number | null
  source_bank_id?: number | null
  duration_sec: number
}

export async function startQuickQuiz(req: Partial<QuickQuizStartRequest>): Promise<InteractionDetailResponse> {
  return api.post('/classroom/quiz/start', {
    device_ids: req.device_ids || [],
    group_ids: req.group_ids || [],
    title: req.title || '',
    question_type: req.question_type || 'single',
    stem: req.stem || '',
    stem_images: req.stem_images || [],
    options: req.options || [],
    correct_answer: req.correct_answer || [],
    analysis: req.analysis || '',
    source_question_id: req.source_question_id ?? null,
    source_bank_id: req.source_bank_id ?? null,
    duration_sec: req.duration_sec ?? 120,
  })
}

export async function showQuickQuizResults(sessionId: number): Promise<InteractionDetailResponse> {
  return api.post('/classroom/interaction/quiz/show-results', { session_id: Math.max(1, sessionId) })
}

export interface QuizHistoryItem {
  id: number
  title: string
  question: string
  status: string
  created_at: string
  created_by: string
  started_at: string
  expires_at: string
  closed_at: string
  target_count: number
  target_group_ids: number[]
  response_count: number
  correct_count: number
  accuracy: number
  question_type: 'single' | 'multiple' | 'judge' | string
  stem: string
  stem_images: string[]
  options: QuizOptionInput[]
  correct_answer: number[]
  analysis: string
  source_question_id: number | null
  source_bank_id: number | null
  duration_sec: number
}

export interface QuizHistoryResponse {
  ok: boolean
  items: QuizHistoryItem[]
  total: number
  error?: string
}

export async function listQuizHistory(
  params: { limit?: number; offset?: number; keyword?: string } = {},
): Promise<QuizHistoryResponse> {
  const limit = Math.max(1, Math.min(params.limit ?? 20, 100))
  const offset = Math.max(0, params.offset ?? 0)
  const kw = (params.keyword || '').trim()
  const qs = new URLSearchParams({ limit: String(limit), offset: String(offset) })
  if (kw) qs.set('keyword', kw)
  return api.get(`/classroom/quiz/history?${qs.toString()}`)
}

export interface QuizSaveToBankRequest {
  session_id: number
  bank_id: number
  tags?: string[]
  difficulty?: number
  score_default?: number
}

export interface QuizSaveToBankResponse {
  ok: boolean
  question_id?: number
  bank_id?: number
  error?: string
}

export async function saveQuizToBank(req: QuizSaveToBankRequest): Promise<QuizSaveToBankResponse> {
  return api.post('/classroom/quiz/save-to-bank', {
    session_id: Math.max(1, req.session_id),
    bank_id: Math.max(1, req.bank_id),
    tags: req.tags || [],
    difficulty: req.difficulty ?? 0,
    score_default: req.score_default ?? 1,
  })
}

export interface NumberBombPlayer {
  id: string
  name: string
  avatar_file_id?: string
  picked_in_round?: boolean
}

export interface NumberBombMove {
  turn_no: number
  round_no: number
  device_id: string
  name: string
  number: number
  result: 'safe' | 'boom'
  low_before: number
  high_before: number
  low_after: number
  high_after: number
  auto?: boolean
  auto_reason?: string
  created_at?: string
}

export interface NumberBombExtras {
  min_val: number
  max_val: number
  bomb: number | null
  bomb_manual?: boolean
  bomb_revealed?: boolean
  current_low: number
  current_high: number
  choices_count: number
  turn_timeout_sec: number
  enable_effects: boolean
  round_no: number
  turn_no: number
  turn_index: number
  player_ids: string[]
  turn_order: string[]
  current_device_id: string
  current_choices: number[]
  turn_started_at?: string
  turn_expires_at?: string
  current_player_offline?: boolean
  players: Record<string, NumberBombPlayer>
  moves: NumberBombMove[]
  last_move?: NumberBombMove | null
  danger_level?: 'normal' | 'warning' | 'critical' | 'final'
  is_final_trap?: boolean
  exploded?: boolean
  exploded_device_id?: string
  exploded_name?: string
  exploded_number?: number | null
}

export interface NumberBombStartRequest {
  device_ids: string[]
  group_ids: number[]
  title?: string
  min_val: number
  max_val: number
  bomb?: number | null
  choices_count?: number
  turn_timeout_sec?: number
  enable_effects?: boolean
}

export interface NumberBombPeekResponse {
  ok: boolean
  session_id: number
  bomb: number | null
}

export async function startNumberBomb(req: NumberBombStartRequest): Promise<InteractionDetailResponse> {
  return api.post('/classroom/number-bomb/start', {
    device_ids: req.device_ids || [],
    group_ids: req.group_ids || [],
    title: req.title || '',
    min_val: req.min_val,
    max_val: req.max_val,
    bomb: req.bomb ?? null,
    choices_count: req.choices_count ?? 6,
    turn_timeout_sec: req.turn_timeout_sec ?? 12,
    enable_effects: req.enable_effects !== false,
  })
}

export async function peekNumberBomb(sessionId: number): Promise<NumberBombPeekResponse> {
  return api.post('/classroom/number-bomb/peek', { session_id: Math.max(1, sessionId) })
}

export async function forcePickNumberBomb(sessionId: number): Promise<InteractionDetailResponse> {
  return api.post('/classroom/number-bomb/force-pick', { session_id: Math.max(1, sessionId) })
}

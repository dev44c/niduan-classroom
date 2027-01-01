/**
 * NetGuard v2 服务端 API 封装。
 */
import api from './index'

export type Layer = 'global' | 'group' | 'device'
export type MatchType = 'url' | 'title' | 'body' | 'any'
export type KeywordSeverity = 'auto' | 'strict' | 'scored' | 'audit'
export type BlockAction = 'close_tab' | 'close_browser' | 'show_page' | 'redirect'

export interface RuleRow {
  id: number
  pattern: string
  path_prefix?: string
  layer: Layer
  target_id: string
  enabled: number
  note: string
  created_by: string
  created_at: string
}

export interface KeywordRow {
  id: number
  keyword: string
  match_type: MatchType
  severity?: KeywordSeverity
  exclude_words?: string
  threshold?: number
  layer: Layer
  target_id: string
  enabled: number
  note: string
  created_by: string
  created_at: string
}

export interface SettingsData {
  block_action: BlockAction
  block_redirect_url: string
  block_custom_html: string
  wfp_enabled: boolean
  /** 实验:全量扫描 —— MITM 所有站(除内置 bypass + 白名单)。默认关。 */
  scan_all: boolean
  rules_version: string
}

export interface DispatchResult {
  ok: boolean
  error?: string
  results?: Record<string, { ok: boolean; queued?: boolean; error?: string }>
}

export type DeviceResultsMap = Record<string, { ok: boolean; queued?: boolean; error?: string }>

// ===== 黑名单 =====
export function listBlockRules(params?: { layer?: Layer; target_id?: string }) {
  return api.get<{ ok: boolean; rules: RuleRow[] }>('/netguard/rules', { params })
}
export function addBlockRule(payload: { pattern: string; layer?: Layer; target_id?: string; note?: string; force?: boolean }) {
  return api.post<{ ok: boolean; id: number }>('/netguard/rules', payload)
}
export function removeBlockRule(id: number) {
  return api.delete<{ ok: boolean }>(`/netguard/rules/${id}`)
}
export function toggleBlockRule(id: number, enabled: boolean) {
  return api.post<{ ok: boolean }>(`/netguard/rules/${id}/toggle`, null, { params: { enabled } })
}
export function updateBlockRule(id: number, payload: { pattern: string; layer?: Layer; target_id?: string; note?: string; force?: boolean }) {
  return api.put<{ ok: boolean }>(`/netguard/rules/${id}`, payload)
}

// ===== 白名单 =====
export function listAllowRules(params?: { layer?: Layer; target_id?: string }) {
  return api.get<{ ok: boolean; rules: RuleRow[] }>('/netguard/allow', { params })
}
export function addAllowRule(payload: { pattern: string; layer?: Layer; target_id?: string; note?: string; force?: boolean }) {
  return api.post<{ ok: boolean; id: number }>('/netguard/allow', payload)
}
export function removeAllowRule(id: number) {
  return api.delete<{ ok: boolean }>(`/netguard/allow/${id}`)
}
export function toggleAllowRule(id: number, enabled: boolean) {
  return api.post<{ ok: boolean }>(`/netguard/allow/${id}/toggle`, null, { params: { enabled } })
}
export function updateAllowRule(id: number, payload: { pattern: string; layer?: Layer; target_id?: string; note?: string; force?: boolean }) {
  return api.put<{ ok: boolean }>(`/netguard/allow/${id}`, payload)
}

// ===== 扫描域名(选择性 MITM) =====
export function listScanRules(params?: { layer?: Layer; target_id?: string }) {
  return api.get<{ ok: boolean; rules: RuleRow[] }>('/netguard/scan', { params })
}
export function addScanRule(payload: { pattern: string; layer?: Layer; target_id?: string; note?: string; force?: boolean }) {
  return api.post<{ ok: boolean; id: number }>('/netguard/scan', payload)
}
export function removeScanRule(id: number) {
  return api.delete<{ ok: boolean }>(`/netguard/scan/${id}`)
}
export function toggleScanRule(id: number, enabled: boolean) {
  return api.post<{ ok: boolean }>(`/netguard/scan/${id}/toggle`, null, { params: { enabled } })
}
export function updateScanRule(id: number, payload: { pattern: string; layer?: Layer; target_id?: string; note?: string; force?: boolean }) {
  return api.put<{ ok: boolean }>(`/netguard/scan/${id}`, payload)
}

// ===== 关键词 =====
export function listKeywords(params?: { layer?: Layer; target_id?: string }) {
  return api.get<{ ok: boolean; rules: KeywordRow[] }>('/netguard/keywords', { params })
}
export function addKeyword(payload: {
  keyword: string; match_type?: MatchType; severity?: KeywordSeverity; exclude_words?: string; threshold?: number;
  layer?: Layer; target_id?: string; note?: string; force?: boolean
}) {
  return api.post<{ ok: boolean; id: number }>('/netguard/keywords', payload)
}
export function removeKeyword(id: number) {
  return api.delete<{ ok: boolean }>(`/netguard/keywords/${id}`)
}
export function toggleKeyword(id: number, enabled: boolean) {
  return api.post<{ ok: boolean }>(`/netguard/keywords/${id}/toggle`, null, { params: { enabled } })
}
export function updateKeyword(id: number, payload: {
  keyword: string; match_type?: MatchType; severity?: KeywordSeverity; exclude_words?: string; threshold?: number;
  layer?: Layer; target_id?: string; note?: string; force?: boolean
}) {
  return api.put<{ ok: boolean }>(`/netguard/keywords/${id}`, payload)
}

// ===== 设置 =====
export function getSettings() {
  return api.get<{ ok: boolean } & SettingsData>('/netguard/settings')
}
export function setSettings(payload: Partial<SettingsData>) {
  return api.post<{ ok: boolean } & SettingsData>('/netguard/settings', payload)
}
/** 全量扫描时始终直连的内置 bypass 名单(只读展示) */
export function getScanBypass() {
  return api.get<{ ok: boolean; domains: string[] }>('/netguard/scan-bypass')
}

// ===== 下发 / 启停 =====
export interface PushSummary {
  block: number; allow: number; scan: number; keyword: number
  rules_version: string; apply_immediately: boolean | null
}
export function pushRules(payload: {
  device_ids?: string[]; group_ids?: number[]; apply_immediately?: boolean
}) {
  return api.post<DispatchResult & { pushed?: PushSummary }>('/netguard/push', payload)
}
export function enableOnDevices(payload: { device_ids?: string[]; group_ids?: number[] }) {
  return api.post<DispatchResult>('/netguard/enable', payload)
}
export function disableOnDevices(payload: { device_ids?: string[]; group_ids?: number[] }) {
  return api.post<DispatchResult>('/netguard/disable', payload)
}

// ===== 浏览器内置小游戏禁用 =====
export interface BrowserGamesPolicy {
  edge_surf: boolean    // 禁用 edge://surf 冲浪
  chrome_dino: boolean  // 禁用 chrome://dino 恐龙
}
export function getBrowserGames() {
  return api.get<{ ok: boolean; policy: BrowserGamesPolicy }>('/netguard/browser-games')
}
export function setBrowserGames(payload: BrowserGamesPolicy) {
  return api.post<{ ok: boolean; policy: BrowserGamesPolicy; results: DeviceResultsMap }>(
    '/netguard/browser-games', payload,
  )
}

// ===== 启用意图(三层总开关) =====
export interface EnableOverrideRow {
  layer: Layer
  target_id: string
  enabled: boolean
  updated_at: string
  updated_by: string
}
export function getEnableOverrides() {
  return api.get<{ ok: boolean; global_enabled: boolean; overrides: EnableOverrideRow[] }>(
    '/netguard/enable-overrides',
  )
}
export function setEnableOverride(payload: {
  layer: Layer; target_id?: string; enabled: boolean | null
}) {
  return api.post<{ ok: boolean; scheduled?: boolean; online_count?: number }>('/netguard/enable-overrides', payload)
}
export function resetEnableOverrides(payload: {
  scope?: 'all' | 'groups' | 'devices'
  targets?: Array<{ layer: 'group' | 'device'; target_id: string }>
} = {}) {
  return api.post<{ ok: boolean; cleared: number }>('/netguard/enable-overrides/reset', payload)
}
export interface NetguardEffectiveConfig {
  device_id: string
  group_id: number | null
  is_bigscreen: boolean
  enabled: boolean
  enable_source: 'global' | 'group' | 'device' | 'bigscreen'
  rules_version: string
  block_rules: Array<{ id?: number; pattern: string; path_prefix?: string; layer: Layer; target_id: string; note?: string }>
  allow_rules: Array<{ id?: number; pattern: string; layer: Layer; target_id: string; note?: string }>
  scan_rules: Array<{ id?: number; pattern: string; path_prefix?: string; layer: Layer; target_id: string; note?: string }>
  keyword_rules: Array<{
    id?: number; keyword: string; match_type: string;
    severity?: KeywordSeverity; exclude_words?: string; threshold?: number;
    layer: Layer; target_id: string; note?: string
  }>
  temp_allow: Array<{ domain: string; expires_at?: string; reason?: string }>
  settings: Record<string, any>
}
export function getNetguardEffective(deviceId: string) {
  return api.get<{ ok: boolean; config: NetguardEffectiveConfig }>('/netguard/effective', {
    params: { device_id: deviceId },
  })
}
export function getDeviceEffectiveEnabled(deviceId: string) {
  return api.get<{
    ok: boolean; device_id: string; group_id: number | null;
    effective: boolean;
    chain: Array<{ layer: Layer; target_id: string; set: boolean; value: boolean | null }>
  }>(`/netguard/device/${encodeURIComponent(deviceId)}/effective-enabled`)
}
export function getDeviceDiagnostics(deviceId: string) {
  return api.get<{ ok: boolean; diagnostics: any }>(
    `/netguard/device/${encodeURIComponent(deviceId)}/diagnostics`,
  )
}

// ===== 设备状态/统计/日志 =====
export function getDeviceStatus(deviceId: string) {
  return api.get<{ ok: boolean; status: any }>(`/netguard/device/${encodeURIComponent(deviceId)}/status`)
}
export function runDeviceSelfTest(deviceId: string) {
  // 自检最坏约 60s(DNS 异常时各探测跑满超时);给 100s axios 超时,别让前端先断
  return api.post<{ ok: boolean; report: any }>(
    `/netguard/device/${encodeURIComponent(deviceId)}/self-test`,
    null,
    { timeout: 100000 },
  )
}
export function getDeviceStatsSummary(deviceId: string, since_hours = 24) {
  return api.get<{ ok: boolean; result: any }>(
    `/netguard/device/${encodeURIComponent(deviceId)}/stats/summary`,
    { params: { since_hours } },
  )
}
export function getDeviceTopDomains(deviceId: string, opts: {
  since_hours?: number; limit?: number; blocked_only?: boolean
} = {}) {
  return api.get<{ ok: boolean; result: any }>(
    `/netguard/device/${encodeURIComponent(deviceId)}/stats/top-domains`,
    { params: opts },
  )
}
export function getDeviceAuditLog(deviceId: string, opts: {
  limit?: number; kind?: string; blocked_only?: boolean
} = {}) {
  return api.get<{ ok: boolean; result: any }>(
    `/netguard/device/${encodeURIComponent(deviceId)}/audit-log`,
    { params: opts },
  )
}

// ===== 服务端缓存的审计日志 + 统计(客户端自动上报,离线可查) =====
export interface CachedAuditRow {
  id: number; device_id: string; log_type: string; ts: string
  domain: string; url: string; title: string; qtype: string
  matched_rule: string; blocked: number; rcode: string; received_at: string
}
export function getCachedAuditLogs(opts: {
  device_id?: string; log_type?: string; blocked_only?: boolean
  domain?: string; since_hours?: number; limit?: number; offset?: number
} = {}) {
  return api.get<{ ok: boolean; logs: CachedAuditRow[]; count: number }>(
    '/netguard/audit/logs', { params: opts },
  )
}
export function getNetguardOverview(opts: { device_id?: string; since_hours?: number } = {}) {
  return api.get<{
    ok: boolean; total: number; blocked: number; passed: number
    block_rate: number; active_devices: number; unique_domains: number; online_devices: number
  }>('/netguard/stats/overview', { params: opts })
}
export function getNetguardTopDomains(opts: {
  device_id?: string; since_hours?: number; limit?: number; blocked_only?: boolean
} = {}) {
  return api.get<{ ok: boolean; domains: { domain: string; queries: number; blocked: number }[] }>(
    '/netguard/stats/top-domains', { params: opts },
  )
}
export function getNetguardTimeseries(opts: {
  device_id?: string; since_hours?: number; bucket?: 'hour' | 'day'
} = {}) {
  return api.get<{ ok: boolean; series: { bucket: string; queries: number; blocked: number }[] }>(
    '/netguard/stats/timeseries', { params: opts },
  )
}
export function getNetguardByDevice(opts: { since_hours?: number; limit?: number } = {}) {
  return api.get<{
    ok: boolean
    devices: { device_id: string; device_name: string; queries: number; blocked: number; last_ts: string }[]
  }>('/netguard/stats/by-device', { params: opts })
}

// ===== 考试模式 =====
export function startExam(payload: {
  title?: string; device_ids?: string[]; group_ids?: number[]
  allowed_domains?: string[]; duration_minutes?: number; wfp?: boolean
}) {
  return api.post<{ ok: boolean; session_id: number; results: DeviceResultsMap }>(
    '/netguard/exam/start', payload,
  )
}
export function endExam(sessionId: number) {
  return api.post<{ ok: boolean; results: DeviceResultsMap }>(`/netguard/exam/${sessionId}/end`)
}
export function listActiveExams() {
  return api.get<{ ok: boolean; sessions: any[] }>('/netguard/exam/active')
}

// ===== 临时放行 =====
export function createTempAllow(payload: {
  domain: string; reason?: string
  device_ids?: string[]; group_ids?: number[]; duration_minutes?: number
}) {
  return api.post<{ ok: boolean; id: number }>('/netguard/temp-allow', payload)
}
export function listTempAllow() {
  return api.get<{ ok: boolean; rules: any[] }>('/netguard/temp-allow')
}
export function revokeTempAllow(id: number) {
  return api.delete<{ ok: boolean }>(`/netguard/temp-allow/${id}`)
}

// ===== 兼容旧代码(迁移期间)的函数 =====
/** 兼容旧调用: 推送规则到指定设备（保持三层解析出的启停意图，绝不强行停用）。 */
export async function syncToDevices(deviceIds: string[], _tables?: string[]) {
  return pushRules({ device_ids: deviceIds })
}
export async function syncToGroups(groupIds: number[], _tables?: string[]) {
  return pushRules({ group_ids: groupIds })
}
export async function sendCommand(deviceIds: string[], action: string, _data?: any) {
  if (action === 'enable_dns' || action === 'enable') {
    return enableOnDevices({ device_ids: deviceIds })
  }
  if (action === 'disable_dns' || action === 'disable') {
    return disableOnDevices({ device_ids: deviceIds })
  }
  return { ok: false, error: `unsupported command: ${action}` } as any
}
export async function getDeviceConfig(deviceId: string) {
  const res = await getDeviceStatus(deviceId)
  return { ok: res.ok, config: res.status || {} }
}

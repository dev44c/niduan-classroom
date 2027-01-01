import api from './index'

export interface Student {
  student_id: string
  name: string
  class_name: string
  status: 'active' | 'inactive' | string
  created_at: string
  updated_at: string
  created_by?: string
  /** 学生已装备的"头像"商品 payload.avatar_file_id；未装备则空串。 */
  equipped_avatar_file_id?: string
  /** 仅当 listStudents({ with_balance: true }) 时返回:指定币种当前余额。*/
  balance?: number
  /** 仅当 with_balance 时返回:余额最近变更时间。*/
  balance_updated_at?: string
  /** 附加班(student_class_memberships)。主班在 class_name，这里只列额外加入的班。 */
  extra_classes?: string[]
  /** 学生最近一次成功登录门户(/hw)的时间；从未登录则空串。 */
  last_login_at?: string
  /** 年级编码：0=未设置；1-6 小学，7-9 初中，10-12 高中，13-16 大学 */
  grade?: number
}

/** 学生门户登录记录。 */
export interface StudentLoginLog {
  id: number
  student_id: string
  student_name: string
  class_name: string
  login_at: string
  /** 1 = 登录时校验了密码；0 = 仅凭学号登录。 */
  pwd_verified: number
  /** 'success' | 'fail' */
  result: string
  client_ip: string
  user_agent: string
  created_by: string
}

export interface StudentsListResponse {
  ok: boolean
  students: Student[]
}

export interface StudentUpsertResponse {
  ok: boolean
  student: Student
  /** on_conflict='skip' 时返回：false = 学号已存在未写入（前端据此询问是否覆盖）。 */
  created?: boolean
}

export async function listStudents(params?: {
  class_name?: string
  status?: string
  limit?: number
  /** 让接口顺带 JOIN 指定币种的余额 (Student.balance / .balance_updated_at)。 */
  with_balance?: boolean
  /** 配合 with_balance 使用; 默认 'default'。 */
  currency?: string
}): Promise<StudentsListResponse> {
  const q = new URLSearchParams()
  if (params?.class_name) q.set('class_name', params.class_name)
  if (params?.status) q.set('status', params.status)
  if (params?.limit) q.set('limit', String(params.limit))
  if (params?.with_balance) {
    q.set('with_balance', 'true')
    if (params.currency) q.set('currency', params.currency)
  }
  const suffix = q.toString() ? `?${q.toString()}` : ''
  return api.get(`/students${suffix}`)
}

export async function upsertStudent(req: {
  student_id: string
  name: string
  class_name?: string
  status?: string
  /** 'skip' = 学号已存在时不修改，响应 created:false + 已有学生；默认 'overwrite'。 */
  on_conflict?: 'overwrite' | 'skip'
  grade?: number
}): Promise<StudentUpsertResponse> {
  return api.post('/students', {
    student_id: req.student_id,
    name: req.name,
    class_name: req.class_name || '',
    status: req.status || 'active',
    on_conflict: req.on_conflict || 'overwrite',
    ...(req.grade !== undefined ? { grade: req.grade } : {}),
  })
}

/** 批量设置学生年级（按选中学生或按班级）。 */
export async function setStudentsGrade(req: {
  student_ids?: string[]
  class_name?: string
  grade: number
}): Promise<{ ok: boolean; updated: number }> {
  return api.post('/students/grade/batch', req)
}

export async function listStudentClasses(): Promise<{ ok: boolean; classes: string[] }> {
  return api.get('/students/classes')
}

export async function deleteStudent(studentId: string): Promise<{ ok: boolean }> {
  return api.delete(`/students/${encodeURIComponent(studentId)}`)
}

export async function deleteStudentsBatch(studentIds: string[]): Promise<{ ok: boolean; deleted_count: number }> {
  return api.post('/students/delete', { student_ids: studentIds })
}

export async function renameStudentClass(oldClass: string, newClass: string): Promise<{ ok: boolean; updated_count: number }> {
  return api.post('/students/rename-class', { old_class: oldClass, new_class: newClass })
}

/** 改学号：把学生 PK 迁移到新字面，所有引用同事务迁过去。 */
export async function renameStudentId(oldStudentId: string, newStudentId: string): Promise<{ ok: boolean; student_id: string }> {
  return api.post(`/students/${encodeURIComponent(oldStudentId)}/rename`, { new_student_id: newStudentId })
}

/** 整体替换学生的"附加班"列表（去重、忽略主班同名项、忽略空串）。 */
export async function setStudentMemberships(studentId: string, extraClasses: string[]): Promise<{ ok: boolean; extra_classes: string[] }> {
  return api.put(`/students/${encodeURIComponent(studentId)}/memberships`, { extra_classes: extraClasses })
}

export async function getStudentMemberships(studentId: string): Promise<{ ok: boolean; extra_classes: string[] }> {
  return api.get(`/students/${encodeURIComponent(studentId)}/memberships`)
}

/** 学生门户登录记录（教师只看自己学生，admin 看全部）。 */
export async function listStudentLoginLogs(params?: {
  student_id?: string
  class_name?: string
  limit?: number
}): Promise<{ ok: boolean; logs: StudentLoginLog[] }> {
  const q = new URLSearchParams()
  if (params?.student_id) q.set('student_id', params.student_id)
  if (params?.class_name) q.set('class_name', params.class_name)
  if (params?.limit) q.set('limit', String(params.limit))
  const suffix = q.toString() ? `?${q.toString()}` : ''
  return api.get(`/students/login-logs${suffix}`)
}

export interface StudentImportErrorRow {
  row: number
  student_id: string
  name: string
  class_name: string
  error: string
}

export interface StudentImportResult {
  ok: boolean
  created_rows?: number
  updated_rows?: number
  skipped_rows?: number
  failed_rows?: number
  batch?: {
    id: number
    total_rows: number
    ok_rows: number
    failed_rows: number
    error_rows: StudentImportErrorRow[]
  }
}

export async function importStudentsCsv(
  file: File,
  opts?: {
    /** 重复学号策略：skip = 跳过不动；overwrite = 覆盖更新勾选字段。 */
    conflict?: 'skip' | 'overwrite'
    /** conflict='overwrite' 时生效：覆盖哪些字段。 */
    update_name?: boolean
    update_class?: boolean
    update_status?: boolean
  },
): Promise<StudentImportResult> {
  const form = new FormData()
  form.append('file', file)
  form.append('conflict', opts?.conflict || 'skip')
  form.append('update_name', String(opts?.update_name !== false))
  form.append('update_class', String(opts?.update_class !== false))
  form.append('update_status', String(opts?.update_status !== false))
  return api.post('/students/import', form)
}

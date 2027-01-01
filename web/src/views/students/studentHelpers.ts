import type { Student } from '@/api/students'

const AVATAR_PALETTE = [
  '#4f6ef7',
  '#0f9f8a',
  '#d97706',
  '#8b5cf6',
  '#e11d48',
  '#0284c7',
  '#16a34a',
  '#ea580c',
  '#6366f1',
]

export function avatarColor(s: Pick<Student, 'student_id' | 'name'>): string {
  const key = s.student_id || s.name || 'x'
  let h = 0
  for (let i = 0; i < key.length; i++) h = (h * 31 + key.charCodeAt(i)) >>> 0
  return AVATAR_PALETTE[h % AVATAR_PALETTE.length]
}

export function avatarInitial(s: Pick<Student, 'student_id' | 'name'>): string {
  return (s.name || s.student_id || '?').trim().slice(0, 1) || '?'
}

export function avatarStyle(
  s: Pick<Student, 'student_id' | 'name'>,
): Record<string, string> {
  return { background: avatarColor(s) }
}

export function formatDateTime(raw?: string | null): string {
  if (!raw) return '—'
  const s = String(raw).trim()
  if (!s) return '—'
  const cleaned = s.replace('T', ' ').replace(/\.\d+/, '').replace(/Z$/i, '')
  return cleaned.length > 16 ? cleaned.slice(0, 16) : cleaned
}

export function classDisplay(s: Pick<Student, 'class_name' | 'extra_classes'>): string {
  const primary = s.class_name || '—'
  const extras = (s.extra_classes || []).map((c) => `+${c}`).join(' ')
  return extras ? `${primary}  ${extras}` : primary
}

export function filterStudents(students: Student[], keyword: string): Student[] {
  const q = keyword.trim().toLowerCase()
  if (!q) return students
  return students.filter((s) => {
    if ((s.student_id || '').toLowerCase().includes(q)) return true
    if ((s.name || '').toLowerCase().includes(q)) return true
    if ((s.class_name || '').toLowerCase().includes(q)) return true
    if ((s.extra_classes || []).some((c) => c.toLowerCase().includes(q))) return true
    return false
  })
}

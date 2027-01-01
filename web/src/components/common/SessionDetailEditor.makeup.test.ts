// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { useDevicesStore } from '@/stores/devices'
import SessionDetailEditor from '@/components/common/SessionDetailEditor.vue'

vi.mock('@/api/classSession', () => ({
  getSessionDetail: vi.fn(async () => ({
    ok: true,
    session: { id: 1, title: '数学', class_name: '一班', status: 'active' },
    bindings: [],
    active_bindings: [],
    unbound_device_ids: [],
    audit_events: [],
    stats: { roster_total: 1 },
    roster: [{
      session_id: 1,
      student_id: 'S1',
      student_name: '张三',
      student_class: '一班',
      status: 'absent',
      note: '',
      marked_by: 'teacher',
      marked_at: '2026-08-01T09:00:00',
      created_at: '2026-08-01T08:00:00',
      has_checkin: false,
      bound_at: '',
      device_id: '',
      unbound_at: '',
      unbound_by: '',
      unbound_reason: '',
      display_status: 'absent',
      is_temp: 1,
    }],
    extras: [],
  })),
  markAttendance: vi.fn(),
  setAttendanceNote: vi.fn(),
  editSession: vi.fn(),
  unmarkMakeup: vi.fn(),
  unmarkMakeupOrigin: vi.fn(),
  downloadSessionCsv: vi.fn(),
  removeSessionMember: vi.fn(),
}))

vi.mock('@/api/students', () => ({
  listStudentClasses: vi.fn(async () => []),
}))

describe('SessionDetailEditor makeup action', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    const devices = useDevicesStore()
    devices.devices = [{ id: 'dev-1', name: 'A1' } as any]
  })

  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('临时名册学生也允许打开补课选择器（候选由后端按真实缺课记录判断）', async () => {
    mount(SessionDetailEditor, {
      props: { modelValue: true, sessionId: 1 },
      global: { plugins: [ElementPlus] },
    })
    await flushPromises()

    const button = [...document.body.querySelectorAll('button')]
      .find((el) => el.textContent?.trim() === '标记补课') as HTMLButtonElement | undefined

    expect(button).toBeTruthy()
    expect(button!.disabled).toBe(false)
  })
})

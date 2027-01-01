import api from './index'

export interface StudentLoginResponse {
  ok: boolean
  token: string
  student_id: string
  name: string
  class_name: string
}

export async function studentLogin(student_id: string, password: string): Promise<StudentLoginResponse> {
  return api.post('/student/auth/login', { student_id, password }, { skipErrorToast: true })
}

export async function studentCheckin(session_code: string, studentToken: string): Promise<any> {
  return api.post(
    '/rollcall/checkin',
    { session_code },
    {
      headers: { Authorization: `Bearer ${studentToken}` }
    }
  )
}

export async function guestCheckin(session_code: string, name: string): Promise<any> {
  return api.post('/rollcall/guest/checkin', { session_code, name })
}


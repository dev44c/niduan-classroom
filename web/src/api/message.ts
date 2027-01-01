import api from './index'

export type MessageContentType = 'text' | 'code'

/** 图文混排的行内图片：n 对应正文里的【图N】标记，b64 为不带 data: 前缀的 base64。 */
export interface MessageImage {
  n: number
  b64: string
  mime: string
}

export interface SendMessageRequest {
  device_ids?: string[]
  to_all_online?: boolean
  title?: string
  content: string
  content_type?: MessageContentType
  images?: MessageImage[]
  /** 学生能否自行关闭消息窗口（false = 仅教师可远程关闭） */
  allow_close?: boolean
  /** 学生能否复制消息内容 */
  allow_copy?: boolean
}

export interface SendMessageResponse {
  ok: boolean
  message_id?: string
  results?: Record<string, { ok: boolean; error?: string }>
  target_count?: number
  error?: string
}

/** 向指定 / 全部在线设备发送一条临时消息（教师"发消息"）。 */
export async function sendMessage(req: SendMessageRequest): Promise<SendMessageResponse> {
  return api.post('/message/send', req)
}

/** 远程关闭学生端仍打开的消息窗口（含禁止关闭的窗口）。 */
export async function closeMessageWindows(deviceIds: string[]): Promise<SendMessageResponse> {
  return api.post('/message/close', { device_ids: deviceIds })
}

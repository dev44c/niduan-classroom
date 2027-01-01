import api from './index'

export interface ServerNotificationRoute {
  path: string
  query?: Record<string, string>
}

export interface ServerNotificationItem {
  id: number
  kind: string
  severity: 'info' | 'warning' | 'critical' | 'success'
  title: string
  body: string
  device_id: string
  device_name: string
  event_id: number | null
  resource: string
  route: ServerNotificationRoute | null
  meta: Record<string, any> | null
  created_at_ms: number
  read: boolean
}

export interface NotificationHistoryResponse {
  ok: boolean
  items: ServerNotificationItem[]
  retention_days: number
  cleared_before_ms: number
}

export function listNotifications(params?: { days?: number; limit?: number }): Promise<NotificationHistoryResponse> {
  return api.get('/notifications', {
    params,
    skipErrorToast: true,
  } as any) as any
}

export function markNotificationReadApi(notificationId: number): Promise<{ ok: boolean }> {
  return api.post(
    '/notifications/read',
    { notification_id: notificationId },
    { skipErrorToast: true } as any,
  ) as any
}

export function markNotificationsReadBatchApi(notificationIds: number[]): Promise<{ ok: boolean }> {
  return api.post(
    '/notifications/read',
    { notification_ids: notificationIds },
    { skipErrorToast: true } as any,
  ) as any
}

export function markAllNotificationsReadApi(): Promise<{ ok: boolean; read_all_before_ms: number }> {
  return api.post(
    '/notifications/read',
    { all: true },
    { skipErrorToast: true } as any,
  ) as any
}

export function clearNotificationsApi(): Promise<{ ok: boolean; cleared_before_ms: number }> {
  return api.post('/notifications/clear', {}, { skipErrorToast: true } as any) as any
}

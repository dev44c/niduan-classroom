import api from './index'

export function getMyPrefs(): Promise<{ ok: boolean; prefs: Record<string, string> }> {
  return api.get('/me/prefs') as any
}

export function setMyPref(key: string, value: string) {
  return api.put('/me/prefs', { key, value })
}

import api from './index'

export interface SyncProvider {
  name: string
  priority: number
  dedup_keys: string[][]
  enabled: boolean
}

export async function getSyncProviders(): Promise<{ ok: boolean; providers: SyncProvider[] }> {
  return api.get('/sync-providers')
}

export async function toggleSyncProvider(name: string, enabled: boolean): Promise<{ ok: boolean; name: string; enabled: boolean }> {
  return api.post(`/sync-providers/${name}/toggle`, { enabled })
}

import api from './index'

export interface GroupItem {
  id: number
  name: string
  created_at: string
  updated_at: string
  device_count: number
}

export interface GroupListResponse {
  ok: boolean
  groups: GroupItem[]
  total: number
}

export interface GroupSingleResponse {
  ok: boolean
  group: GroupItem
}

export interface GroupAssignResponse {
  ok: boolean
  updated: number
}

export async function getGroups() {
  return api.get<GroupListResponse>('/groups')
}

export async function createGroup(name: string) {
  return api.post<GroupSingleResponse>('/groups', { name })
}

export async function updateGroup(groupId: number, name: string) {
  return api.put<GroupSingleResponse>(`/groups/${groupId}`, { name })
}

export async function deleteGroup(groupId: number) {
  return api.delete<{ ok: boolean }>(`/groups/${groupId}`)
}

export async function assignDevicesToGroup(deviceIds: string[], groupId: number | null) {
  return api.post<GroupAssignResponse>('/groups/assign', {
    device_ids: deviceIds,
    group_id: groupId
  })
}

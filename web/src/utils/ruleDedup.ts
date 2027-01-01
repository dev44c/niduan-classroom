// 三大管控规则查重 409 载荷的共享类型与提取器(契约对应 server/rule_dedup.py)。
export type DupLayer = 'global' | 'group' | 'device'

export interface DuplicateEntry {
  id: number
  kind: string
  layer: DupLayer
  target_id: string
  text: string
  enabled: number
  note: string
  created_by: string
  created_at: string
}

export interface DuplicateDetail {
  code: 'duplicate' | 'cross_layer_duplicate'
  message: string
  existing: DuplicateEntry[]
}

/** 从请求错误里提取查重 409 载荷;不是查重错误返回 null(调用方走原有错误处理)。 */
export function extractDupDetail(e: any): DuplicateDetail | null {
  const status = e?.status ?? e?.response?.status
  const d = e?.payload?.detail ?? e?.response?.data?.detail
  if (status === 409 && d && (d.code === 'duplicate' || d.code === 'cross_layer_duplicate')) {
    return d as DuplicateDetail
  }
  return null
}

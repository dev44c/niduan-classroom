import api from './index'

// 教师网址库（收藏夹）。按老师账号隔离，供仪表盘「打开网页」一键推送。
export interface Bookmark {
  id: number
  title: string
  url: string
  category: string
  icon_url: string
  sort_order: number
  use_count: number
  last_used_at: string
  created_by?: string
  created_at: string
  updated_at: string
}

export interface CreateBookmarkPayload {
  title?: string
  url: string
  category?: string
  icon_url?: string
  sort_order?: number
}

export type UpdateBookmarkPayload = Partial<CreateBookmarkPayload>

export async function listBookmarks(): Promise<{ ok: boolean; items: Bookmark[] }> {
  return api.get('/bookmarks')
}

export async function createBookmark(
  payload: CreateBookmarkPayload,
): Promise<{ ok: boolean; item: Bookmark }> {
  return api.post('/bookmarks', payload)
}

export async function updateBookmark(
  id: number,
  payload: UpdateBookmarkPayload,
): Promise<{ ok: boolean; item: Bookmark }> {
  return api.put(`/bookmarks/${id}`, payload)
}

export async function deleteBookmark(id: number): Promise<{ ok: boolean }> {
  return api.delete(`/bookmarks/${id}`)
}

export async function touchBookmark(id: number): Promise<{ ok: boolean }> {
  return api.post(`/bookmarks/${id}/touch`)
}

/**
 * 站点图标：用 favicon.im 服务（https://favicon.im），无需服务端抓取。
 *
 * API：`https://a.favicon.im/{域名}`，参数：
 *  - larger=true             → 更大图标（最高 256px）
 *  - default-avatar=<URL>    → 未找到 favicon 时 302 重定向到该图（需 URL 编码，此处自动处理）
 *  - throw-error-on-404=true → 未找到 favicon 时返回 HTTP 404，配合 <img> @error 做前端兜底
 *
 * 默认带 throw-error-on-404=true：未找到时 404 触发组件 @error，兜底首字母占位；
 * 若传 opts.defaultUrl 则改为服务端 302 兜底图（此时不再返回 404）。
 */
export function faviconFor(
  url: string,
  opts: { larger?: boolean; defaultUrl?: string } = {},
): string {
  try {
    const u = url.startsWith('http') ? url : 'https://' + url
    const host = new URL(u).hostname
    if (!host) return ''
    const params = new URLSearchParams()
    if (opts.larger) params.set('larger', 'true')
    if (opts.defaultUrl) {
      params.set('default-avatar', opts.defaultUrl)
    } else {
      params.set('throw-error-on-404', 'true')
    }
    const qs = params.toString()
    return `https://a.favicon.im/${host}${qs ? `?${qs}` : ''}`
  } catch {
    return ''
  }
}

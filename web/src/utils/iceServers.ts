let iceServersCacheVersion = 0

export function invalidateIceServersCache(): void {
  iceServersCacheVersion++
}

export function getIceServersCacheVersion(): number {
  return iceServersCacheVersion
}

export function normalizeIceServers(list?: RTCIceServer[] | null): RTCIceServer[] {
  if (!Array.isArray(list)) return []
  const out: RTCIceServer[] = []
  for (const raw of list) {
    if (!raw || typeof raw !== 'object') continue
    const rawUrls = (raw as RTCIceServer).urls
    let urls: string | string[]
    if (typeof rawUrls === 'string') {
      const trimmed = rawUrls.trim()
      if (!trimmed) continue
      urls = trimmed
    } else if (Array.isArray(rawUrls)) {
      const cleaned = rawUrls.map((u) => String(u || '').trim()).filter(Boolean)
      if (!cleaned.length) continue
      urls = cleaned
    } else {
      continue
    }
    const item: RTCIceServer = { urls }
    const username = typeof raw.username === 'string' ? raw.username.trim() : ''
    const credential = typeof raw.credential === 'string' ? raw.credential.trim() : ''
    if (username) item.username = username
    if (credential) item.credential = credential
    out.push(item)
  }
  return out
}

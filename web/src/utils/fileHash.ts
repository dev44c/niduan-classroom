/**
 * 浏览器端文件 SHA-256 计算（用于上传前去重预检）。
 *
 * 优先用 Web Worker + hash-wasm 流式计算（不卡主线程、内存恒定、WASM 加速，
 * 大文件约 0.5–1.5 GB/s）。Worker / WASM 不可用时降级到 crypto.subtle，
 * 但后者要把整文件读进内存，仅对较小文件启用，过大则放弃秒检（照常走上传）。
 */

export interface HashProgress {
  loaded: number
  total: number
}

// crypto.subtle 降级路径的体积上限（整文件进内存），超过则不算、直接走普通上传
const SUBTLE_MAX_BYTES = 256 * 1024 * 1024

function hashWithWorker(file: File, onProgress?: (p: HashProgress) => void): Promise<string> {
  return new Promise<string>((resolve, reject) => {
    let worker: Worker
    try {
      worker = new Worker(new URL('../workers/hash.worker.ts', import.meta.url), { type: 'module' })
    } catch (e) {
      reject(e)
      return
    }
    worker.onmessage = (ev: MessageEvent) => {
      const m = ev.data
      if (!m) return
      if (m.type === 'progress') {
        onProgress?.({ loaded: Number(m.loaded) || 0, total: Number(m.total) || file.size })
      } else if (m.type === 'done') {
        worker.terminate()
        resolve(String(m.sha256 || ''))
      } else if (m.type === 'error') {
        worker.terminate()
        reject(new Error(String(m.error || 'hash worker error')))
      }
    }
    worker.onerror = (ev) => {
      worker.terminate()
      reject(new Error(ev.message || 'hash worker error'))
    }
    worker.postMessage({ file })
  })
}

async function hashWithSubtle(file: File, onProgress?: (p: HashProgress) => void): Promise<string> {
  onProgress?.({ loaded: 0, total: file.size })
  const buf = await file.arrayBuffer()
  const digest = await crypto.subtle.digest('SHA-256', buf)
  onProgress?.({ loaded: file.size, total: file.size })
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('')
}

async function hashWithMainThreadWasm(file: File, onProgress?: (p: HashProgress) => void): Promise<string> {
  const { createSHA256 } = await import('hash-wasm')
  const shaH = await createSHA256()
  shaH.init()
  const chunk = 4 * 1024 * 1024
  let pos = 0
  while (pos < file.size) {
    const end = Math.min(pos + chunk, file.size)
    const u8 = new Uint8Array(await file.slice(pos, end).arrayBuffer())
    shaH.update(u8)
    pos = end
    onProgress?.({ loaded: pos, total: file.size })
  }
  return shaH.digest('hex')
}

/**
 * 计算文件 SHA-256（小写 hex）。无法计算时返回空字符串（调用方据此跳过秒检、照常上传）。
 */
export async function hashFile(file: File, onProgress?: (p: HashProgress) => void): Promise<string> {
  if (typeof Worker !== 'undefined') {
    try {
      const h = await hashWithWorker(file, onProgress)
      if (h) return h
    } catch {
      // 落到降级路径
    }
  }
  try {
    const h = await hashWithMainThreadWasm(file, onProgress)
    if (h) return h
  } catch {
    // 落到 crypto.subtle 降级
  }
  if (file.size <= SUBTLE_MAX_BYTES && typeof crypto !== 'undefined' && crypto.subtle) {
    try {
      return await hashWithSubtle(file, onProgress)
    } catch {
      return ''
    }
  }
  return ''
}

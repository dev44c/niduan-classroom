/**
 * 文件哈希计算 Web Worker（单趟流式计算 SHA-256）。
 *
 * 用 hash-wasm 的增量哈希 + File.slice 分块读取，在 worker 线程里流式计算，
 * 不占主线程、内存恒定（不把整个大文件读进内存），兼容明文 HTTP 局域网。
 *
 * 消息协议：
 *   in : { file: File }
 *   out: { type: 'progress', loaded, total } | { type: 'done', sha256, size } | { type: 'error', error }
 */
import { createSHA256 } from 'hash-wasm'

const CHUNK = 8 * 1024 * 1024 // 8MB

self.onmessage = async (e: MessageEvent) => {
  const file: File | undefined = e.data?.file
  if (!file) {
    ;(self as unknown as Worker).postMessage({ type: 'error', error: 'no file' })
    return
  }
  try {
    const shaHasher = await createSHA256()
    shaHasher.init()

    let pos = 0
    const total = file.size
    while (pos < total) {
      const end = Math.min(pos + CHUNK, total)
      const buf = await file.slice(pos, end).arrayBuffer()
      shaHasher.update(new Uint8Array(buf))
      pos = end
      ;(self as unknown as Worker).postMessage({ type: 'progress', loaded: pos, total })
    }
    const sha256 = shaHasher.digest('hex')
    ;(self as unknown as Worker).postMessage({ type: 'done', sha256, size: total })
  } catch (err) {
    ;(self as unknown as Worker).postMessage({
      type: 'error',
      error: String((err as Error)?.message || err),
    })
  }
}

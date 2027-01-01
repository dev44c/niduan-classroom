/**
 * 图片上传辅助：自动压缩 + 剪贴板粘贴。
 *
 * - compressImageIfNeeded()  超过阈值时用 Canvas 等比缩放 + 质量循环压到目标大小；
 *   GIF / APNG 跳过（保留动画）。
 * - readImageFromClipboard()  优先用 navigator.clipboard.read（按钮触发），
 *   失败回落到提示用户在输入框里 Ctrl+V。
 * - pickImageFromPaste(e)     从 ClipboardEvent 里取第一张图（@paste 用）。
 */
import { ElMessage } from 'element-plus'

// 触发压缩的阈值(也是 JPEG 的目标大小)。原 500KB 太激进:截图 / 图表普遍 >500KB,
// 会被重新编码出肉眼可见的色带(用户反馈"上传后变成 16 位颜色")。抬到 2MB,常见图基本原样上传。
const DEFAULT_TARGET_BYTES = 2 * 1024 * 1024
// 长边像素上限。原 1920 偏小,抬到 2560 以保留图表 / 文字清晰度。
const DEFAULT_MAX_DIM = 2560
// JPEG 质量下限。原来会一路降到 0.45(明显掉色 / 色带),抬到 0.85 保真。
const MIN_JPEG_QUALITY = 0.85
// 仅当 PNG 重编码后仍逼近服务端单文件上限(10MB)时,才退回高质量 JPEG,避免上传 413;
// 其余情况 PNG 一律保持无损 + 透明,不再转 JPEG。
const PNG_JPEG_FALLBACK_BYTES = 9 * 1024 * 1024

export interface CompressOptions {
  /** 目标字节数，超过则压缩 */
  targetBytes?: number
  /** 压缩时长/宽边的最大像素 */
  maxDim?: number
  /** 触发压缩前的最小字节数；默认与 targetBytes 一致 */
  threshold?: number
  /** 静默模式：不发 ElMessage（默认 false，会提示压缩前后大小） */
  silent?: boolean
}

function humanSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return (bytes / 1024 / 1024).toFixed(1) + 'MB'
  if (bytes >= 1024) return Math.round(bytes / 1024) + 'KB'
  return bytes + 'B'
}

function loadImage(blob: Blob): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob)
    const img = new Image()
    img.onload = () => {
      URL.revokeObjectURL(url)
      resolve(img)
    }
    img.onerror = (err) => {
      URL.revokeObjectURL(url)
      reject(err)
    }
    img.src = url
  })
}

function canvasToBlob(canvas: HTMLCanvasElement, type: string, quality: number): Promise<Blob> {
  return new Promise((resolve, reject) => {
    canvas.toBlob(
      (b) => (b ? resolve(b) : reject(new Error('canvas.toBlob returned null'))),
      type,
      quality,
    )
  })
}

/**
 * 判断 File 是否动图（GIF / APNG / 动态 WebP）。
 * 不能只看 file.type：浏览器通常把 APNG 标成 image/png、动态 WebP 标成 image/webp，
 * 仅靠 MIME 会把动图当静态图，经 Canvas 裁剪/压缩后只剩首帧、动画丢失。改按文件头字节判断。
 */
export async function isAnimatedImage(file: File): Promise<boolean> {
  const t = (file.type || '').toLowerCase()
  if (t === 'image/gif' || t === 'image/apng') return true
  if (!t.startsWith('image/')) return false
  let bytes: Uint8Array
  try {
    // 前 64KB 足以覆盖 PNG 的 acTL chunk 与 WebP 的 VP8X 标志位
    bytes = new Uint8Array(await file.slice(0, 65536).arrayBuffer())
  } catch {
    return false
  }
  return isApngBytes(bytes) || isAnimatedWebpBytes(bytes)
}

/** APNG = 在第一个 IDAT 之前出现 acTL chunk 的 PNG。 */
function isApngBytes(b: Uint8Array): boolean {
  if (b.length < 8) return false
  const sig = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]
  for (let i = 0; i < 8; i++) if (b[i] !== sig[i]) return false
  let off = 8
  while (off + 8 <= b.length) {
    // chunk 长度是 4 字节大端无符号；用乘法避免 <<24 的符号问题
    const len = b[off] * 0x1000000 + (b[off + 1] << 16) + (b[off + 2] << 8) + b[off + 3]
    const type = String.fromCharCode(b[off + 4], b[off + 5], b[off + 6], b[off + 7])
    if (type === 'acTL') return true
    if (type === 'IDAT') return false // acTL 必须在首个 IDAT 之前
    if (!Number.isFinite(len) || len < 0) break
    off += 12 + len // 4(len) + 4(type) + len(data) + 4(crc)
  }
  return false
}

/** 动态 WebP = RIFF/WEBP 且含 VP8X 扩展块、其 flags 的 ANIM 位(0x02)置位。 */
function isAnimatedWebpBytes(b: Uint8Array): boolean {
  if (b.length < 21) return false
  const tag = (o: number) => String.fromCharCode(b[o], b[o + 1], b[o + 2], b[o + 3])
  if (tag(0) !== 'RIFF' || tag(8) !== 'WEBP' || tag(12) !== 'VP8X') return false
  return (b[20] & 0x02) !== 0
}

/**
 * 如果文件大于阈值，等比压缩到目标字节数附近；否则原样返回。
 * 始终输出 jpg / png / webp 之一；保留透明的 PNG 不会被转 JPEG。
 */
export async function compressImageIfNeeded(
  file: File,
  opts: CompressOptions = {},
): Promise<File> {
  const target = opts.targetBytes ?? DEFAULT_TARGET_BYTES
  const threshold = opts.threshold ?? target
  const maxDim = opts.maxDim ?? DEFAULT_MAX_DIM
  const silent = opts.silent ?? false

  if (!file.type.startsWith('image/')) return file
  if (file.size <= threshold) return file
  // 动图不压缩，保持动画（按文件头识别，兼顾标成 image/png 的 APNG / image/webp 的动态 WebP）
  if (await isAnimatedImage(file)) return file

  let img: HTMLImageElement
  try {
    img = await loadImage(file)
  } catch {
    return file
  }

  const ratio = Math.min(1, maxDim / Math.max(img.naturalWidth, img.naturalHeight))
  const w = Math.max(1, Math.round(img.naturalWidth * ratio))
  const h = Math.max(1, Math.round(img.naturalHeight * ratio))

  const canvas = document.createElement('canvas')
  canvas.width = w
  canvas.height = h
  const ctx = canvas.getContext('2d')
  if (!ctx) return file
  ctx.drawImage(img, 0, 0, w, h)

  // PNG 保持 PNG（透明），其它一律 JPEG
  const outType = file.type === 'image/png' ? 'image/png' : 'image/jpeg'

  let blob: Blob
  try {
    if (outType === 'image/png') {
      // PNG 保持无损 + 透明;仅在仍逼近服务端上限时才退回高质量 JPEG,避免上传 413。
      blob = await canvasToBlob(canvas, 'image/png', 1)
      if (blob.size > PNG_JPEG_FALLBACK_BYTES) {
        blob = await canvasToBlob(canvas, 'image/jpeg', 0.92)
      }
    } else {
      // JPEG 从 0.95 起步，每次降 0.05，质量下限 MIN_JPEG_QUALITY，避免掉色 / 色带
      let q = 0.95
      blob = await canvasToBlob(canvas, 'image/jpeg', q)
      while (blob.size > target && q > MIN_JPEG_QUALITY) {
        q = Math.max(MIN_JPEG_QUALITY, q - 0.05)
        blob = await canvasToBlob(canvas, 'image/jpeg', q)
      }
    }
  } catch {
    return file
  }

  // 若压缩后反而更大（罕见），保留原图
  if (blob.size >= file.size) return file

  const ext = blob.type === 'image/png' ? '.png' : '.jpg'
  const base = file.name.replace(/\.[^./\\]+$/, '') || 'image'
  const out = new File([blob], `${base}${ext}`, { type: blob.type })

  if (!silent) {
    ElMessage.info(`已压缩图片 ${humanSize(file.size)} → ${humanSize(out.size)}`)
  }
  return out
}

/**
 * 从 ClipboardEvent (input/textarea @paste) 中取第一张图片。
 * 调用方应在拿到 File 后 e.preventDefault()。
 */
export function pickImageFromPaste(e: ClipboardEvent): File | null {
  const files = e.clipboardData?.files
  if (!files || files.length === 0) return null
  for (let i = 0; i < files.length; i++) {
    const f = files.item(i)
    if (f && f.type.startsWith('image/')) return f
  }
  return null
}

/**
 * 按钮触发：用 navigator.clipboard.read 主动从系统剪贴板读图。
 * 浏览器不支持 / 拒绝权限时回 null，并通过 ElMessage 提示用户改用 Ctrl+V。
 */
export async function readImageFromClipboard(): Promise<File | null> {
  const clip: any = (navigator as any).clipboard
  if (!clip || typeof clip.read !== 'function') {
    ElMessage.warning('当前浏览器不支持读取剪贴板，请在输入框内按 Ctrl+V 粘贴')
    return null
  }
  try {
    const items = await clip.read()
    for (const it of items) {
      const types: string[] = it.types || []
      const imgType = types.find((t: string) => t.startsWith('image/'))
      if (imgType) {
        const blob = await it.getType(imgType)
        const ext = imgType.split('/')[1] || 'png'
        return new File([blob], `clipboard-${Date.now()}.${ext}`, { type: imgType })
      }
    }
    ElMessage.info('剪贴板中没有图片')
    return null
  } catch (err: any) {
    ElMessage.warning('读取剪贴板失败：' + (err?.message || '权限被拒绝'))
    return null
  }
}

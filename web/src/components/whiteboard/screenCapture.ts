// One-shot screen / window / tab capture via browser Screen Capture API (getDisplayMedia).
// Stops all media tracks immediately after grabbing one crisp frame — never records continuously.

export interface ScreenCaptureCapability {
  supported: boolean
  reason?: string
}

export interface CropRect {
  x: number
  y: number
  width: number
  height: number
}

export interface CapturedFrame {
  canvas: HTMLCanvasElement
  dataUrl: string
  width: number
  height: number
  displaySurface?: string
}

export interface CaptureScreenOptions {
  /** CSS selector temporarily hidden when capturing the current browser tab (e.g. '.ai-float'). */
  hideSelector?: string
  /** Maximum length of the longer edge in pixels (default 1920). */
  maxSide?: number
  /** Delay (ms) after hiding hideSelector so the compositor repaints before grabbing. */
  hideWaitMs?: number
}

export interface ExportCropOptions {
  maxSide?: number
  quality?: number
  filenamePrefix?: string
}

export function canCaptureScreen(): ScreenCaptureCapability {
  if (typeof window === 'undefined' || typeof navigator === 'undefined') {
    return { supported: false, reason: '当前环境不支持截屏' }
  }
  if (!window.isSecureContext) {
    return {
      supported: false,
      reason: '当前为非 HTTPS 地址，浏览器限制无法调用截屏；可直接按 Win+Shift+S 截图后 Ctrl+V 粘贴到输入框，或改用 HTTPS / 本机地址访问',
    }
  }
  if (!navigator.mediaDevices || typeof navigator.mediaDevices.getDisplayMedia !== 'function') {
    return {
      supported: false,
      reason: '当前浏览器不支持屏幕捕获；可直接截图后 Ctrl+V 粘贴到输入框',
    }
  }
  return { supported: true }
}

export function normalizeCropRect(
  startX: number,
  startY: number,
  endX: number,
  endY: number,
  maxWidth: number,
  maxHeight: number,
): CropRect {
  const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v))
  const x1 = clamp(Math.min(startX, endX), 0, maxWidth)
  const y1 = clamp(Math.min(startY, endY), 0, maxHeight)
  const x2 = clamp(Math.max(startX, endX), 0, maxWidth)
  const y2 = clamp(Math.max(startY, endY), 0, maxHeight)
  return {
    x: Math.round(x1),
    y: Math.round(y1),
    width: Math.round(x2 - x1),
    height: Math.round(y2 - y1),
  }
}

function isUserCancelError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false
  const name = (err as { name?: string }).name || ''
  return name === 'NotAllowedError' || name === 'AbortError'
}

function nextFrames(count = 2): Promise<void> {
  if (typeof requestAnimationFrame !== 'function') return Promise.resolve()
  return new Promise(resolve => {
    let left = Math.max(1, count)
    const step = () => {
      left -= 1
      if (left <= 0) resolve()
      else requestAnimationFrame(step)
    }
    requestAnimationFrame(step)
  })
}

function delay(ms: number): Promise<void> {
  return new Promise(resolve => window.setTimeout(resolve, ms))
}

async function waitForVideoFrame(video: HTMLVideoElement): Promise<void> {
  if (video.readyState < 1) {
    await new Promise<void>((resolve, reject) => {
      const onMeta = () => { cleanup(); resolve() }
      const onErr = () => { cleanup(); reject(new Error('无法读取截屏画面')) }
      const timer = window.setTimeout(() => { cleanup(); resolve() }, 3000)
      const cleanup = () => {
        window.clearTimeout(timer)
        video.removeEventListener('loadedmetadata', onMeta)
        video.removeEventListener('error', onErr)
      }
      video.addEventListener('loadedmetadata', onMeta, { once: true })
      video.addEventListener('error', onErr, { once: true })
    })
  }
  try {
    await video.play()
  } catch {
    // Some headless/mocked video elements don't require play()
  }
  const vfc = (video as HTMLVideoElement & {
    requestVideoFrameCallback?: (cb: () => void) => number
  }).requestVideoFrameCallback
  if (typeof vfc === 'function') {
    await new Promise<void>(resolve => {
      const timer = window.setTimeout(resolve, 500)
      vfc.call(video, () => {
        window.clearTimeout(timer)
        resolve()
      })
    })
  } else {
    await nextFrames(2)
    await delay(60)
  }
}

export async function captureScreenFrame(options: CaptureScreenOptions = {}): Promise<CapturedFrame | null> {
  const cap = canCaptureScreen()
  if (!cap.supported) {
    throw new Error(cap.reason || '当前浏览器不支持截屏')
  }
  const maxSide = Math.max(320, options.maxSide ?? 1920)
  const displayOpts = {
    video: { cursor: 'always' },
    audio: false,
    preferCurrentTab: false,
    selfBrowserSurface: 'include',
  } as DisplayMediaStreamOptions

  let stream: MediaStream
  try {
    stream = await navigator.mediaDevices.getDisplayMedia(displayOpts)
  } catch (err) {
    if (isUserCancelError(err)) return null
    throw new Error('未能获取屏幕画面，请重试')
  }

  const savedStyles: { el: HTMLElement; opacity: string; pointerEvents: string; transition: string }[] = []
  const video = document.createElement('video')
  video.muted = true
  video.playsInline = true

  try {
    const track = stream.getVideoTracks()[0]
    const settings = typeof track?.getSettings === 'function' ? track.getSettings() : undefined
    const displaySurface = (settings as { displaySurface?: string } | undefined)?.displaySurface

    // When capturing the current browser tab (or surface unknown), briefly hide the floating assistant
    // so it doesn't obscure the page behind it.
    if (options.hideSelector && (!displaySurface || displaySurface === 'browser')) {
      for (const el of Array.from(document.querySelectorAll<HTMLElement>(options.hideSelector))) {
        savedStyles.push({
          el,
          opacity: el.style.opacity,
          pointerEvents: el.style.pointerEvents,
          transition: el.style.transition,
        })
        el.style.transition = 'none'
        el.style.opacity = '0'
        el.style.pointerEvents = 'none'
      }
      if (savedStyles.length) {
        await nextFrames(2)
        await delay(options.hideWaitMs ?? 120)
      }
    }

    video.srcObject = stream
    await waitForVideoFrame(video)

    const srcW = video.videoWidth || Number(settings?.width || 0)
    const srcH = video.videoHeight || Number(settings?.height || 0)
    if (!srcW || !srcH) {
      throw new Error('截屏画面为空，请确认目标窗口未最小化后重试')
    }

    const scale = Math.min(1, maxSide / Math.max(srcW, srcH))
    const outW = Math.max(1, Math.round(srcW * scale))
    const outH = Math.max(1, Math.round(srcH * scale))

    const canvas = document.createElement('canvas')
    canvas.width = outW
    canvas.height = outH
    const ctx = canvas.getContext('2d')
    if (!ctx) throw new Error('浏览器画布不可用，无法生成截图')
    ctx.drawImage(video, 0, 0, outW, outH)

    let dataUrl = ''
    try {
      dataUrl = canvas.toDataURL('image/jpeg', 0.92)
    } catch {
      dataUrl = canvas.toDataURL('image/png')
    }
    return { canvas, dataUrl, width: outW, height: outH, displaySurface }
  } finally {
    for (const s of savedStyles) {
      s.el.style.opacity = s.opacity
      s.el.style.pointerEvents = s.pointerEvents
      s.el.style.transition = s.transition
    }
    video.srcObject = null
    for (const track of stream.getTracks()) {
      try {
        track.stop()
      } catch {
        // ignore track cleanup error
      }
    }
  }
}

function canvasToBlob(canvas: HTMLCanvasElement, mime: string, quality: number): Promise<Blob | null> {
  return new Promise(resolve => {
    if (typeof canvas.toBlob !== 'function') {
      resolve(null)
      return
    }
    try {
      canvas.toBlob(blob => resolve(blob), mime, quality)
    } catch {
      resolve(null)
    }
  })
}

function timestampSuffix(): string {
  const now = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(now.getHours())}${p(now.getMinutes())}${p(now.getSeconds())}`
}

export async function exportCroppedFile(
  source: HTMLCanvasElement,
  crop?: CropRect | null,
  options: ExportCropOptions = {},
): Promise<File> {
  const maxSide = Math.max(320, options.maxSide ?? 1920)
  const quality = options.quality ?? 0.9
  const prefix = options.filenamePrefix || 'screen-capture'

  let sx = 0
  let sy = 0
  let sw = source.width
  let sh = source.height
  if (crop && crop.width >= 8 && crop.height >= 8) {
    const norm = normalizeCropRect(crop.x, crop.y, crop.x + crop.width, crop.y + crop.height, source.width, source.height)
    if (norm.width >= 8 && norm.height >= 8) {
      sx = norm.x
      sy = norm.y
      sw = norm.width
      sh = norm.height
    }
  }

  const scale = Math.min(1, maxSide / Math.max(sw, sh))
  const outW = Math.max(1, Math.round(sw * scale))
  const outH = Math.max(1, Math.round(sh * scale))

  let target = source
  if (sx !== 0 || sy !== 0 || sw !== source.width || sh !== source.height || outW !== source.width || outH !== source.height) {
    target = document.createElement('canvas')
    target.width = outW
    target.height = outH
    const ctx = target.getContext('2d')
    if (!ctx) throw new Error('浏览器画布不可用，无法导出截图')
    ctx.drawImage(source, sx, sy, sw, sh, 0, 0, outW, outH)
  }

  const tries = ['image/webp', 'image/jpeg', 'image/png']
  for (const mime of tries) {
    const blob = await canvasToBlob(target, mime, quality)
    if (blob && blob.size > 0) {
      const actualMime = blob.type || mime
      const actualExt = actualMime.includes('webp') ? 'webp' : actualMime.includes('jpeg') ? 'jpg' : 'png'
      return new File([blob], `${prefix}-${timestampSuffix()}.${actualExt}`, { type: actualMime })
    }
  }
  // Fallback via dataURL if toBlob returned null in constrained environments
  const url = target.toDataURL('image/png')
  const comma = url.indexOf(',')
  const bin = atob(url.slice(comma + 1))
  const bytes = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
  return new File([bytes], `${prefix}-${timestampSuffix()}.png`, { type: 'image/png' })
}

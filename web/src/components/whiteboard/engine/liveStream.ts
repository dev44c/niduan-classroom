/**
 * Real-time live stream helpers for WhiteboardEditor (display/window/tab & camera/doc-cam).
 * Streams remain strictly ephemeral (never serialized into WhiteboardDocument JSON).
 */
import { canCaptureScreen } from '../screenCapture'

export type LiveStreamKind = 'display' | 'camera'

export interface LiveStreamRect {
  x: number
  y: number
  w: number
  h: number
}

export interface LiveStreamItem {
  id: string
  label: string
  kind: LiveStreamKind
  pageId: string
  pinnedAllPages: boolean
  x: number
  y: number
  w: number
  h: number
  aspect: number
  opacity: number
  locked: boolean
  paused: boolean
  stream: MediaStream
  videoEl: HTMLVideoElement
  frozenCanvas: HTMLCanvasElement | null
  savedRect: LiveStreamRect | null
  vfcHandle?: number | null
  onEndedCleanup?: () => void
}

export interface MediaCapability {
  supported: boolean
  reason?: string
}

export function canLiveStreamDisplay(): MediaCapability {
  return canCaptureScreen()
}

export function canLiveStreamCamera(): MediaCapability {
  if (typeof window === 'undefined' || typeof navigator === 'undefined') {
    return { supported: false, reason: '当前环境不支持摄像头直播' }
  }
  if (!window.isSecureContext) {
    return {
      supported: false,
      reason: '当前为非 HTTPS 地址，浏览器限制无法调用摄像头/实物展台；请使用 HTTPS 或本机地址访问',
    }
  }
  if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== 'function') {
    return { supported: false, reason: '当前浏览器不支持调用摄像头/实物展台' }
  }
  return { supported: true }
}

export async function listCameraDevices(): Promise<Array<{ deviceId: string; label: string }>> {
  if (typeof navigator === 'undefined' || !navigator.mediaDevices?.enumerateDevices) return []
  try {
    const list = await navigator.mediaDevices.enumerateDevices()
    return list
      .filter(d => d.kind === 'videoinput')
      .map((d, idx) => ({
        deviceId: d.deviceId,
        label: d.label || `摄像头 / 展台 ${idx + 1}`,
      }))
  } catch {
    return []
  }
}

function isUserCancelError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false
  const name = (err as { name?: string }).name || ''
  return name === 'NotAllowedError' || name === 'AbortError'
}

async function attachAndPlayVideo(stream: MediaStream): Promise<{ videoEl: HTMLVideoElement; width: number; height: number }> {
  const video = document.createElement('video')
  video.muted = true
  video.playsInline = true
  video.autoplay = true
  video.srcObject = stream

  if (video.readyState < 1) {
    await new Promise<void>((resolve, reject) => {
      const timer = window.setTimeout(() => { cleanup(); resolve() }, 3500)
      const onMeta = () => { cleanup(); resolve() }
      const onErr = () => { cleanup(); reject(new Error('无法读取视频流画面')) }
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
    // Headless/jsdom environments may reject play()
  }
  const track = stream.getVideoTracks()[0]
  const settings = typeof track?.getSettings === 'function' ? track.getSettings() : undefined
  const width = video.videoWidth || Number(settings?.width || 1280)
  const height = video.videoHeight || Number(settings?.height || 720)
  return { videoEl: video, width: Math.max(16, width), height: Math.max(16, height) }
}

export async function openDisplayLiveStream(): Promise<{
  stream: MediaStream
  videoEl: HTMLVideoElement
  width: number
  height: number
  label: string
} | null> {
  const cap = canLiveStreamDisplay()
  if (!cap.supported) throw new Error(cap.reason || '当前浏览器不支持屏幕直播')

  const displayOpts = {
    video: {
      frameRate: { ideal: 24, max: 30 },
    },
    audio: false,
    selfBrowserSurface: 'exclude',
  } as DisplayMediaStreamOptions

  let stream: MediaStream
  try {
    stream = await navigator.mediaDevices.getDisplayMedia(displayOpts)
  } catch (err) {
    if (isUserCancelError(err)) return null
    throw new Error('未能开启屏幕/窗口直播，请重试')
  }

  try {
    const { videoEl, width, height } = await attachAndPlayVideo(stream)
    const track = stream.getVideoTracks()[0]
    const rawLabel = (track?.label || '').trim()
    const label = rawLabel ? `屏幕 · ${rawLabel.slice(0, 24)}` : '屏幕实时直播'
    return { stream, videoEl, width, height, label }
  } catch (err) {
    stream.getTracks().forEach(t => { try { t.stop() } catch { /* ignore */ } })
    throw err
  }
}

export async function openCameraLiveStream(deviceId?: string): Promise<{
  stream: MediaStream
  videoEl: HTMLVideoElement
  width: number
  height: number
  label: string
} | null> {
  const cap = canLiveStreamCamera()
  if (!cap.supported) throw new Error(cap.reason || '当前浏览器不支持摄像头直播')

  const videoConstraints: MediaTrackConstraints = {
    width: { ideal: 1280 },
    height: { ideal: 720 },
    frameRate: { ideal: 24, max: 30 },
    ...(deviceId ? { deviceId: { exact: deviceId } } : {}),
  }

  let stream: MediaStream
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video: videoConstraints, audio: false })
  } catch (err) {
    if (isUserCancelError(err)) return null
    const name = (err as { name?: string } | null)?.name || ''
    if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
      throw new Error('未检测到可用的摄像头或实物展台设备')
    }
    throw new Error('无法打开摄像头/实物展台，请检查设备占用与权限')
  }

  try {
    const { videoEl, width, height } = await attachAndPlayVideo(stream)
    const track = stream.getVideoTracks()[0]
    const rawLabel = (track?.label || '').trim()
    const label = rawLabel ? `展台 · ${rawLabel.slice(0, 24)}` : '摄像头 / 展台直播'
    return { stream, videoEl, width, height, label }
  } catch (err) {
    stream.getTracks().forEach(t => { try { t.stop() } catch { /* ignore */ } })
    throw err
  }
}

export function captureLiveStreamToCanvas(item: LiveStreamItem, maxSide = 1280): HTMLCanvasElement | null {
  const source = item.paused && item.frozenCanvas ? item.frozenCanvas : item.videoEl
  const srcW = source instanceof HTMLVideoElement ? source.videoWidth : source.width
  const srcH = source instanceof HTMLVideoElement ? source.videoHeight : source.height
  if (!srcW || !srcH) return null
  const scale = Math.min(1, maxSide / Math.max(srcW, srcH))
  const cw = Math.max(16, Math.round(srcW * scale))
  const ch = Math.max(16, Math.round(srcH * scale))
  const canvas = document.createElement('canvas')
  canvas.width = cw
  canvas.height = ch
  const ctx = canvas.getContext('2d')
  if (!ctx) return null
  ctx.drawImage(source, 0, 0, cw, ch)
  return canvas
}

export function stopLiveStreamItem(item: LiveStreamItem): void {
  const v = item.videoEl as HTMLVideoElement & { cancelVideoFrameCallback?: (id: number) => void }
  if (typeof item.vfcHandle === 'number' && typeof v.cancelVideoFrameCallback === 'function') {
    try {
      v.cancelVideoFrameCallback(item.vfcHandle)
    } catch {
      // ignore
    }
  }
  item.vfcHandle = null
  item.onEndedCleanup?.()
  item.onEndedCleanup = undefined
  try {
    item.videoEl.pause()
  } catch {
    // ignore
  }
  item.videoEl.srcObject = null
  item.frozenCanvas = null
  for (const track of item.stream.getTracks()) {
    try {
      track.stop()
    } catch {
      // ignore
    }
  }
}

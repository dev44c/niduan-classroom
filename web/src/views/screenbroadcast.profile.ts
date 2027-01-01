export type BroadcastResolution = '720p' | '1080p'
export type BroadcastDisplayMode = 'fullscreen' | 'windowed'
export type BroadcastEncoderMode = 'auto' | 'hardware' | 'software'
export type SourceStreamMode = 'primary_preferred' | 'compat_only'

export interface BroadcastProfile {
  resolution: BroadcastResolution
  fps: number
  quality: number
  encoderMode: BroadcastEncoderMode
  mode: BroadcastDisplayMode
  lockInput: boolean
}

export function normalizeBroadcastProfile(raw: Partial<BroadcastProfile> | Record<string, unknown>): BroadcastProfile {
  const fps = Number(raw.fps)
  const quality = Number(raw.quality)
  return {
    resolution: raw.resolution === '1080p' ? '1080p' : '720p',
    fps: Math.max(1, Math.min(60, Number.isFinite(fps) ? fps : 15)),
    quality: Math.max(20, Math.min(90, Number.isFinite(quality) ? quality : 60)),
    encoderMode: raw.encoderMode === 'hardware' || raw.encoderMode === 'software' ? raw.encoderMode : 'auto',
    mode: raw.mode === 'windowed' ? 'windowed' : 'fullscreen',
    lockInput: raw.lockInput === undefined ? true : Boolean(raw.lockInput),
  }
}

export function profileDimensions(p: BroadcastProfile) {
  return p.resolution === '1080p'
    ? { width: 1920, height: 1080 }
    : { width: 1280, height: 720 }
}

export function qualityToBitrateKbps(p: BroadcastProfile): number {
  const { width, height } = profileDimensions(p)
  const estimate = (width * height) / (1920 * 1080) * 5000 * (p.fps / 30) * (p.quality / 60)
  return Math.max(300, Math.min(20000, Math.round(estimate)))
}

export function sourceStreamMode(p: BroadcastProfile): SourceStreamMode {
  return p.encoderMode === 'software' ? 'compat_only' : 'primary_preferred'
}

/**
 * Zero-dependency Web Audio synthesizer for Number Bomb effects.
 * Safely no-ops in headless/test environments or when AudioContext is blocked.
 */

export type BombSoundKind = 'turn' | 'tick' | 'safe' | 'danger' | 'boom'

let sharedCtx: AudioContext | null = null

function getAudioContext(): AudioContext | null {
  if (typeof window === 'undefined') return null
  try {
    const Ctor =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
    if (!Ctor) return null
    if (!sharedCtx) {
      sharedCtx = new Ctor()
    }
    if (sharedCtx.state === 'suspended') {
      void sharedCtx.resume().catch(() => {})
    }
    return sharedCtx
  } catch {
    return null
  }
}

function playTone(
  ctx: AudioContext,
  freq: number,
  startOffset: number,
  duration: number,
  type: OscillatorType = 'sine',
  gainPeak = 0.14,
  endFreq?: number,
) {
  const now = ctx.currentTime + startOffset
  const osc = ctx.createOscillator()
  const gain = ctx.createGain()
  osc.type = type
  osc.frequency.setValueAtTime(freq, now)
  if (endFreq && endFreq > 0) {
    osc.frequency.exponentialRampToValueAtTime(endFreq, now + duration)
  }
  gain.gain.setValueAtTime(0.0001, now)
  gain.gain.exponentialRampToValueAtTime(gainPeak, now + 0.012)
  gain.gain.exponentialRampToValueAtTime(0.0001, now + duration)
  osc.connect(gain)
  gain.connect(ctx.destination)
  osc.start(now)
  osc.stop(now + duration + 0.02)
}

function playNoiseBurst(ctx: AudioContext, duration = 0.35, gainPeak = 0.18) {
  if (typeof ctx.createBuffer !== 'function' || typeof ctx.createBufferSource !== 'function') return
  const len = Math.max(1, Math.floor(ctx.sampleRate * duration))
  const buf = ctx.createBuffer(1, len, ctx.sampleRate)
  const data = buf.getChannelData(0)
  for (let i = 0; i < len; i += 1) {
    data[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / len, 2.2)
  }
  const src = ctx.createBufferSource()
  src.buffer = buf

  const now = ctx.currentTime
  const gain = ctx.createGain()
  gain.gain.setValueAtTime(gainPeak, now)
  gain.gain.exponentialRampToValueAtTime(0.0001, now + duration)

  if (typeof ctx.createBiquadFilter === 'function') {
    const filter = ctx.createBiquadFilter()
    filter.type = 'lowpass'
    filter.frequency.setValueAtTime(1100, now)
    filter.frequency.exponentialRampToValueAtTime(140, now + duration)
    src.connect(filter)
    filter.connect(gain)
  } else {
    src.connect(gain)
  }
  gain.connect(ctx.destination)
  src.start(now)
}

export function playBombSound(kind: BombSoundKind): void {
  const ctx = getAudioContext()
  if (!ctx) return
  try {
    if (kind === 'turn') {
      playTone(ctx, 659.25, 0, 0.09, 'triangle', 0.11)
      playTone(ctx, 987.77, 0.08, 0.14, 'triangle', 0.13)
    } else if (kind === 'tick') {
      playTone(ctx, 1080, 0, 0.045, 'sine', 0.075)
    } else if (kind === 'safe') {
      playTone(ctx, 587.33, 0, 0.085, 'triangle', 0.11)
      playTone(ctx, 880, 0.06, 0.12, 'sine', 0.115)
    } else if (kind === 'danger') {
      playTone(ctx, 185, 0, 0.1, 'triangle', 0.14, 130)
      playTone(ctx, 185, 0.14, 0.12, 'triangle', 0.14, 110)
    } else if (kind === 'boom') {
      playTone(ctx, 180, 0, 0.55, 'sawtooth', 0.22, 30)
      playTone(ctx, 88, 0.01, 0.62, 'triangle', 0.24, 24)
      playNoiseBurst(ctx, 0.35, 0.18)
    }
  } catch {
    // Ignore audio errors
  }
}

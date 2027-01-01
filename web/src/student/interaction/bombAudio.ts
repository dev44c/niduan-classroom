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
  gain.gain.exponentialRampToValueAtTime(gainPeak, now + 0.015)
  gain.gain.exponentialRampToValueAtTime(0.0001, now + duration)
  osc.connect(gain)
  gain.connect(ctx.destination)
  osc.start(now)
  osc.stop(now + duration + 0.02)
}

export function playBombSound(kind: BombSoundKind): void {
  const ctx = getAudioContext()
  if (!ctx) return
  try {
    if (kind === 'turn') {
      playTone(ctx, 784, 0, 0.11, 'triangle', 0.12)
      playTone(ctx, 1046.5, 0.09, 0.16, 'triangle', 0.14)
    } else if (kind === 'tick') {
      playTone(ctx, 920, 0, 0.055, 'sine', 0.08)
    } else if (kind === 'safe') {
      playTone(ctx, 523.25, 0, 0.09, 'sine', 0.1)
      playTone(ctx, 659.25, 0.07, 0.12, 'sine', 0.11)
    } else if (kind === 'danger') {
      playTone(ctx, 150, 0, 0.12, 'triangle', 0.16, 110)
      playTone(ctx, 150, 0.16, 0.14, 'triangle', 0.16, 95)
    } else if (kind === 'boom') {
      playTone(ctx, 190, 0, 0.55, 'sawtooth', 0.24, 34)
      playTone(ctx, 92, 0.02, 0.62, 'triangle', 0.26, 28)
    }
  } catch {
    // Ignore audio errors
  }
}

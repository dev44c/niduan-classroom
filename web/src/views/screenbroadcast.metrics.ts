export const SOURCE_STATS_INTERVAL_MS = 1000

export class SlidingRate {
  private readonly samples: { at: number; count: number }[] = []

  constructor(private readonly windowMilliseconds = 2000) {}

  mark(count = 1, now = performance.now()): void {
    this.samples.push({ at: now, count })
    this.trim(now)
  }

  snapshot(now = performance.now()): number {
    this.trim(now)
    return this.samples.reduce((total, sample) => total + sample.count, 0)
      / (this.windowMilliseconds / 1000)
  }

  reset(): void { this.samples.length = 0 }

  private trim(now: number): void {
    const cutoff = now - this.windowMilliseconds
    while (this.samples.length && this.samples[0].at < cutoff) this.samples.shift()
  }
}

export class StaticFrameMode {
  private suppressedAt = Number.NEGATIVE_INFINITY

  constructor(private readonly ttlMilliseconds = 2500) {}

  get active(): boolean { return this.isActive() }

  isActive(now = performance.now()): boolean {
    return now - this.suppressedAt <= this.ttlMilliseconds
  }

  recordWorkerMessage(type: string, reason = '', now = performance.now()): void {
    this.suppressedAt = type === 'skip' && reason === 'no-change'
      ? now
      : Number.NEGATIVE_INFINITY
  }

  reset(): void { this.suppressedAt = Number.NEGATIVE_INFINITY }
}

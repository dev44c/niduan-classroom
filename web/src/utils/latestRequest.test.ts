import { effectScope } from 'vue'
import { describe, expect, it } from 'vitest'
import { createKeyedLatestRequest, createLatestRequest } from './latestRequest'

describe('createLatestRequest', () => {
  it('invalidates older tokens when a newer request starts', () => {
    const guard = createLatestRequest()
    const first = guard.next()
    expect(guard.isCurrent(first)).toBe(true)

    const second = guard.next()
    expect(guard.isCurrent(first)).toBe(false)
    expect(guard.isCurrent(second)).toBe(true)
  })

  it('invalidates in-flight requests on explicit invalidate()', () => {
    const guard = createLatestRequest()
    const token = guard.next()
    expect(guard.isCurrent(token)).toBe(true)

    guard.invalidate()
    expect(guard.isCurrent(token)).toBe(false)

    const nextToken = guard.next()
    expect(guard.isCurrent(token)).toBe(false)
    expect(guard.isCurrent(nextToken)).toBe(true)
  })

  it('auto-invalidates when created inside an effectScope that gets disposed', () => {
    const scope = effectScope()
    let guard!: ReturnType<typeof createLatestRequest>
    scope.run(() => {
      guard = createLatestRequest()
    })
    const token = guard.next()
    expect(guard.isCurrent(token)).toBe(true)

    scope.stop()
    expect(guard.isCurrent(token)).toBe(false)
  })

  it('prevents an earlier slower response from overwriting a newer faster response', async () => {
    const guard = createLatestRequest()
    let rows: string[] = []
    let loading = false

    let resolveSlow!: (v: string[]) => void
    let resolveFast!: (v: string[]) => void
    const slowPromise = new Promise<string[]>(r => { resolveSlow = r })
    const fastPromise = new Promise<string[]>(r => { resolveFast = r })

    const runLoad = async (p: Promise<string[]>) => {
      const token = guard.next()
      loading = true
      try {
        const res = await p
        if (!guard.isCurrent(token)) return
        rows = res
      } finally {
        if (guard.isCurrent(token)) loading = false
      }
    }

    const reqAll = runLoad(slowPromise)
    const reqBankA = runLoad(fastPromise)

    resolveFast(['bank-a-1', 'bank-a-2'])
    await reqBankA
    expect(rows).toEqual(['bank-a-1', 'bank-a-2'])
    expect(loading).toBe(false)

    resolveSlow(['all-1', 'all-2', 'all-3'])
    await reqAll
    expect(rows).toEqual(['bank-a-1', 'bank-a-2'])
    expect(loading).toBe(false)
  })

  it('keeps loading=true if a stale request finishes while a newer request is still pending', async () => {
    const guard = createLatestRequest()
    let loading = false

    let resolveFirst!: () => void
    let resolveSecond!: () => void
    const p1 = new Promise<void>(r => { resolveFirst = r })
    const p2 = new Promise<void>(r => { resolveSecond = r })

    const runLoad = async (p: Promise<void>) => {
      const token = guard.next()
      loading = true
      try {
        await p
      } finally {
        if (guard.isCurrent(token)) loading = false
      }
    }

    const r1 = runLoad(p1)
    const r2 = runLoad(p2)

    resolveFirst()
    await r1
    expect(loading).toBe(true)

    resolveSecond()
    await r2
    expect(loading).toBe(false)
  })
})

describe('createKeyedLatestRequest', () => {
  it('tracks independent sequences per key and invalidates safely without token reuse', () => {
    const guard = createKeyedLatestRequest<string>()
    const a1 = guard.next('a')
    const b1 = guard.next('b')

    expect(guard.isCurrent('a', a1)).toBe(true)
    expect(guard.isCurrent('b', b1)).toBe(true)

    const a2 = guard.next('a')
    expect(guard.isCurrent('a', a1)).toBe(false)
    expect(guard.isCurrent('a', a2)).toBe(true)
    expect(guard.isCurrent('b', b1)).toBe(true)

    guard.invalidate('a')
    expect(guard.isCurrent('a', a2)).toBe(false)
    expect(guard.isCurrent('b', b1)).toBe(true)

    const a3 = guard.next('a')
    expect(guard.isCurrent('a', a2)).toBe(false)
    expect(guard.isCurrent('a', a3)).toBe(true)

    guard.invalidateAll()
    expect(guard.isCurrent('a', a3)).toBe(false)
    expect(guard.isCurrent('b', b1)).toBe(false)
  })
})

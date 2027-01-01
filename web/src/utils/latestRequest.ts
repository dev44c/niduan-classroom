import { getCurrentScope, onScopeDispose } from 'vue'

export interface LatestRequestGuard {
  /** Begin a new request generation and return its monotonic token. */
  next(): number
  /** Return true iff `token` is still the latest active request generation. */
  isCurrent(token: number): boolean
  /** Invalidate any in-flight request (e.g. on clear/reset/dialog close). */
  invalidate(): void
}

/**
 * Monotonic request-generation guard that prevents stale out-of-order async
 * responses from overwriting newer UI/store state and prevents stale `finally`
 * blocks from clearing `loading` while a newer request is still in flight.
 *
 * When created inside a Vue component setup or active effect scope, in-flight
 * requests are automatically invalidated when that scope is disposed.
 */
export function createLatestRequest(): LatestRequestGuard {
  let latest = 0
  const guard: LatestRequestGuard = {
    next(): number {
      latest += 1
      return latest
    },
    isCurrent(token: number): boolean {
      return token === latest
    },
    invalidate(): void {
      latest += 1
    },
  }
  if (getCurrentScope()) {
    onScopeDispose(() => {
      guard.invalidate()
    })
  }
  return guard
}

export interface KeyedLatestRequestGuard<K = string> {
  /** Begin a new request generation for `key` and return its monotonic token. */
  next(key: K): number
  /** Return true iff `token` is still the latest active request for `key`. */
  isCurrent(key: K, token: number): boolean
  /** Invalidate any in-flight request for `key`. */
  invalidate(key: K): void
  /** Invalidate all in-flight requests across all keys. */
  invalidateAll(): void
}

/**
 * Keyed variant of `createLatestRequest()` for stores/views that maintain
 * independent async state per entity key (e.g. per device or per tab).
 */
export function createKeyedLatestRequest<K = string>(): KeyedLatestRequestGuard<K> {
  let seq = 0
  const latestByKey = new Map<K, number>()
  const guard: KeyedLatestRequestGuard<K> = {
    next(key: K): number {
      seq += 1
      latestByKey.set(key, seq)
      return seq
    },
    isCurrent(key: K, token: number): boolean {
      return latestByKey.get(key) === token
    },
    invalidate(key: K): void {
      latestByKey.delete(key)
    },
    invalidateAll(): void {
      latestByKey.clear()
    },
  }
  if (getCurrentScope()) {
    onScopeDispose(() => {
      guard.invalidateAll()
    })
  }
  return guard
}

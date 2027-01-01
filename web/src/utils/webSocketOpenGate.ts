export function createWebSocketOpenGate() {
  let generation = 0
  let opening = false

  return {
    begin(): number | null {
      if (opening) return null
      opening = true
      generation += 1
      return generation
    },
    isCurrent(token: number | null): boolean {
      return token !== null && opening && token === generation
    },
    finish(token: number | null): void {
      if (token !== null && token === generation) opening = false
    },
    invalidate(): void {
      generation += 1
      opening = false
    },
  }
}

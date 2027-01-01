export class BroadcastSessionGeneration {
  private generation = 0
  private sessionId = ''

  start(sessionId: string): number {
    this.generation += 1
    this.sessionId = sessionId
    return this.generation
  }

  accepts(token: number, sessionId: string): boolean {
    return !!sessionId && token === this.generation && sessionId === this.sessionId
  }

  invalidate(): void {
    this.generation += 1
    this.sessionId = ''
  }
}

export interface BroadcastSessionRebindRequest<TDemand> {
  previousSessionId: string
  nextSessionId: string
  hasLiveMediaStream: boolean
  initialDemand: TDemand
}

export interface BroadcastSessionRebindActions<TDemand> {
  invalidatePipeline: () => void | Promise<void>
  startSession: (sessionId: string) => void
  applyInitialDemand: (demand: TDemand) => void
  rebuildPipelineFromExistingStream: () => void | Promise<void>
  forceKeyframe: () => void
}

export async function rebindBroadcastSession<TDemand>(
  request: BroadcastSessionRebindRequest<TDemand>,
  actions: BroadcastSessionRebindActions<TDemand>,
): Promise<boolean> {
  if (!request.hasLiveMediaStream || !request.nextSessionId) return false
  if (request.nextSessionId === request.previousSessionId) return false

  await actions.invalidatePipeline()
  actions.startSession(request.nextSessionId)
  actions.applyInitialDemand(request.initialDemand)
  await actions.rebuildPipelineFromExistingStream()
  actions.forceKeyframe()
  return true
}

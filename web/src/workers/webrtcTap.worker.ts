/**
 * Dedicated WebRTC Encoded Transform Worker (RTCRtpScriptTransform).
 *
 * Runs as a zero-overhead pass-through when idle so real-time remote desktop
 * decoding is unaffected. When recording starts, clones only the compressed
 * H.264/Opus RTP payload bytes and transfers the ArrayBuffer to the recorder
 * controller while immediately forwarding the original frame to the decoder.
 */

interface TapControlMessage {
  type: 'set-tapping'
  enabled: boolean
}

let tapping = false

function nowEpochMs(): number {
  return typeof performance !== 'undefined' && Number.isFinite(performance.timeOrigin)
    ? performance.timeOrigin + performance.now()
    : Date.now()
}

const workerScope = self as unknown as {
  onmessage: ((ev: MessageEvent<TapControlMessage>) => void) | null
  onrtctransform: ((ev: any) => void) | null
  postMessage: (msg: unknown, transfer?: Transferable[]) => void
}

workerScope.onmessage = (ev: MessageEvent<TapControlMessage>) => {
  if (ev.data?.type === 'set-tapping') {
    tapping = !!ev.data.enabled
  }
}

workerScope.onrtctransform = (event: any) => {
  const transformer = event?.transformer
  if (!transformer?.readable || !transformer?.writable) return
  const kind: 'video' | 'audio' = transformer.options?.kind === 'audio' ? 'audio' : 'video'

  try {
    workerScope.postMessage({ type: 'attached', kind })
  } catch {
    // ignore
  }

  const transformStream = new TransformStream({
    transform(encodedFrame: any, controller: TransformStreamDefaultController<any>) {
      if (tapping && encodedFrame?.data && encodedFrame.data.byteLength > 0) {
        try {
          const src = new Uint8Array(encodedFrame.data)
          const copy = new Uint8Array(src.byteLength)
          copy.set(src)
          const meta =
            typeof encodedFrame.getMetadata === 'function' ? encodedFrame.getMetadata() : undefined
          const rtpTimestamp =
            typeof meta?.rtpTimestamp === 'number'
              ? meta.rtpTimestamp
              : typeof encodedFrame.timestamp === 'number'
                ? encodedFrame.timestamp
                : undefined
          workerScope.postMessage(
            {
              type: 'frame',
              kind,
              data: copy.buffer,
              arrivalMs: nowEpochMs(),
              rtpTimestamp,
              isKey: encodedFrame.type === 'key',
            },
            [copy.buffer],
          )
        } catch {
          // Never block or break frame forwarding on copy failure
        }
      }
      controller.enqueue(encodedFrame)
    },
  })

  transformer.readable.pipeThrough(transformStream).pipeTo(transformer.writable).catch(() => {
    // Stream closed on peer disconnect
  })
}

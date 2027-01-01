import { describe, expect, it } from 'vitest'
import { fixWebmDuration, patchWebmHeaderBytes } from './webmDurationFix'

/** Build a minimal synthetic Chromium-style WebM header with EBML + Segment + Info + Cluster. */
function makeSyntheticWebm(opts: { unknownSegmentSize?: boolean; includeDuration?: number } = {}): Uint8Array {
  const ebmlBody = new Uint8Array([0x42, 0x82, 0x84, 0x77, 0x65, 0x62, 0x6d]) // DocType = "webm"
  const ebml = new Uint8Array([0x1a, 0x45, 0xdf, 0xa3, 0x80 | ebmlBody.length, ...ebmlBody])

  // Info: TimecodeScale (0x2AD7B1) = 1_000_000 (0x0F4240)
  const infoChildren: number[] = [0x2a, 0xd7, 0xb1, 0x83, 0x0f, 0x42, 0x40]
  if (opts.includeDuration !== undefined) {
    const f = new Uint8Array(8)
    new DataView(f.buffer).setFloat64(0, opts.includeDuration, false)
    infoChildren.push(0x44, 0x89, 0x88, ...f)
  }
  const info = new Uint8Array([0x15, 0x49, 0xa9, 0x66, 0x80 | infoChildren.length, ...infoChildren])

  // Dummy Cluster element after Info
  const cluster = new Uint8Array([0x1f, 0x43, 0xb6, 0x75, 0x84, 0xde, 0xad, 0xbe, 0xef])

  const segBodyLen = info.length + cluster.length
  const segSizeBytes = opts.unknownSegmentSize
    ? new Uint8Array([0x01, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff])
    : new Uint8Array([0x80 | segBodyLen])
  const segId = new Uint8Array([0x18, 0x53, 0x80, 0x67])

  const out = new Uint8Array(ebml.length + segId.length + segSizeBytes.length + info.length + cluster.length)
  let off = 0
  out.set(ebml, off); off += ebml.length
  out.set(segId, off); off += segId.length
  out.set(segSizeBytes, off); off += segSizeBytes.length
  out.set(info, off); off += info.length
  out.set(cluster, off)
  return out
}

function findDurationFloat64(buf: Uint8Array): number | null {
  for (let i = 0; i + 11 <= buf.length; i++) {
    if (buf[i] === 0x44 && buf[i + 1] === 0x89 && buf[i + 2] === 0x88) {
      return new DataView(buf.buffer, buf.byteOffset + i + 3, 8).getFloat64(0, false)
    }
  }
  return null
}

describe('webmDurationFix', () => {
  it('injects Duration into Chromium unknown-length Segment WebM without touching Cluster body', async () => {
    const raw = makeSyntheticWebm({ unknownSegmentSize: true })
    expect(findDurationFloat64(raw)).toBeNull()

    const blob = new Blob([raw as BlobPart], { type: 'video/webm' })
    const fixed = await fixWebmDuration(blob, 12_345)
    const fixedBytes = new Uint8Array(await fixed.arrayBuffer())

    expect(findDurationFloat64(fixedBytes)).toBeCloseTo(12_345, 3)
    // Cluster bytes preserved verbatim at tail
    expect(Array.from(fixedBytes.slice(-9))).toEqual([0x1f, 0x43, 0xb6, 0x75, 0x84, 0xde, 0xad, 0xbe, 0xef])
  })

  it('updates finite Segment size accurately when injecting Duration', () => {
    const raw = makeSyntheticWebm({ unknownSegmentSize: false })
    const res = patchWebmHeaderBytes(raw, 5_000)
    expect(res).not.toBeNull()
    const combined = new Uint8Array(res!.patchedPrefix.length + (raw.length - res!.consumedLength))
    combined.set(res!.patchedPrefix, 0)
    combined.set(raw.subarray(res!.consumedLength), res!.patchedPrefix.length)

    expect(findDurationFloat64(combined)).toBeCloseTo(5_000, 3)
    // Segment size byte sits after EBML (12 bytes) + SegID (4 bytes) = index 16
    const newSegSize = combined[16] & 0x7f
    expect(newSegSize).toBe(combined.length - 17)
  })

  it('patches zero Duration in-place and leaves existing positive Duration untouched', () => {
    const zeroDur = makeSyntheticWebm({ unknownSegmentSize: true, includeDuration: 0 })
    const patched = patchWebmHeaderBytes(zeroDur, 8_800)
    expect(patched).not.toBeNull()
    expect(findDurationFloat64(patched!.patchedPrefix)).toBeCloseTo(8_800, 3)

    const validDur = makeSyntheticWebm({ unknownSegmentSize: true, includeDuration: 9_999 })
    expect(patchWebmHeaderBytes(validDur, 1_234)).toBeNull()
  })

  it('returns original blob unchanged for non-WebM inputs', async () => {
    const junk = new Blob([new Uint8Array([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15])], {
      type: 'application/octet-stream',
    })
    const out = await fixWebmDuration(junk, 5000)
    expect(out).toBe(junk)
  })
})

import { describe, expect, it, vi } from 'vitest'
import {
  Fmp4Muxer,
  concatBytes,
  parseH264Sps,
  parseOpusPacketSamples,
  splitAnnexBNalus,
} from './fmp4Muxer'

/** Helper to pack Exp-Golomb bitfields for building valid test H.264 SPS NALUs. */
class BitWriter {
  private bits: number[] = []
  writeBits(val: number, count: number): void {
    for (let i = count - 1; i >= 0; i--) {
      this.bits.push((val >>> i) & 1)
    }
  }
  writeUE(val: number): void {
    const codeNum = val + 1
    let bitLen = 0
    for (let v = codeNum; v > 0; v >>= 1) bitLen++
    const leadingZeros = bitLen - 1
    for (let i = 0; i < leadingZeros; i++) this.bits.push(0)
    this.writeBits(codeNum, bitLen)
  }
  toBytes(): Uint8Array {
    // RBSP trailing stop bit
    this.bits.push(1)
    while (this.bits.length % 8 !== 0) this.bits.push(0)
    const out = new Uint8Array(this.bits.length / 8)
    for (let i = 0; i < out.length; i++) {
      let b = 0
      for (let j = 0; j < 8; j++) b = (b << 1) | this.bits[i * 8 + j]
      out[i] = b
    }
    return out
  }
}

function makeTestSps(width: number, height: number, profileIdc = 100): Uint8Array {
  const mbW = Math.ceil(width / 16)
  const mbH = Math.ceil(height / 16)
  const cropRight = (mbW * 16 - width) / 2
  const cropBottom = (mbH * 16 - height) / 2
  const bw = new BitWriter()
  bw.writeBits(profileIdc, 8)
  bw.writeBits(0x00, 8) // constraint flags
  bw.writeBits(40, 8) // level 4.0
  bw.writeUE(0) // sps_id
  if (profileIdc === 100) {
    bw.writeUE(1) // chroma_format_idc = 4:2:0
    bw.writeUE(0) // bit_depth_luma_minus8
    bw.writeUE(0) // bit_depth_chroma_minus8
    bw.writeBits(0, 1) // qpprime_y_zero_transform_bypass
    bw.writeBits(0, 1) // seq_scaling_matrix_present
  }
  bw.writeUE(0) // log2_max_frame_num_minus4
  bw.writeUE(0) // pic_order_cnt_type
  bw.writeUE(0) // log2_max_pic_order_cnt_lsb_minus4
  bw.writeUE(1) // max_num_ref_frames
  bw.writeBits(0, 1) // gaps_in_frame_num_value_allowed
  bw.writeUE(mbW - 1)
  bw.writeUE(mbH - 1)
  bw.writeBits(1, 1) // frame_mbs_only_flag
  bw.writeBits(1, 1) // direct_8x8_inference_flag
  if (cropRight > 0 || cropBottom > 0) {
    bw.writeBits(1, 1)
    bw.writeUE(0)
    bw.writeUE(cropRight)
    bw.writeUE(0)
    bw.writeUE(cropBottom)
  } else {
    bw.writeBits(0, 1)
  }
  bw.writeBits(0, 1) // vui_parameters_present_flag

  const rbsp = bw.toBytes()
  // Escape 00 00 00/01/02/03 -> insert 0x03 emulation prevention byte
  const escaped: number[] = [0x67]
  let zeros = 0
  for (const b of rbsp) {
    if (zeros === 2 && b <= 3) {
      escaped.push(3)
      zeros = 0
    }
    escaped.push(b)
    zeros = b === 0 ? zeros + 1 : 0
  }
  return new Uint8Array(escaped)
}

function makeAnnexB(nalus: Uint8Array[]): Uint8Array {
  const sc = new Uint8Array([0, 0, 0, 1])
  const parts: Uint8Array[] = []
  for (const n of nalus) {
    parts.push(sc, n)
  }
  return concatBytes(parts)
}

function readBoxTypes(buf: Uint8Array): string[] {
  const types: string[] = []
  const dv = new DataView(buf.buffer, buf.byteOffset, buf.byteLength)
  let off = 0
  while (off + 8 <= buf.length) {
    const size = dv.getUint32(off, false)
    if (size < 8 || off + size > buf.length) break
    const t = String.fromCharCode(buf[off + 4], buf[off + 5], buf[off + 6], buf[off + 7])
    types.push(t)
    off += size
  }
  return types
}

function createMemTarget() {
  const chunks: Uint8Array[] = []
  return {
    write(c: Uint8Array) {
      chunks.push(new Uint8Array(c))
    },
    patch(offset: number, data: Uint8Array) {
      let rem = data.length
      let srcOff = 0
      let cur = 0
      for (const c of chunks) {
        const end = cur + c.length
        if (offset + srcOff < end && rem > 0) {
          const local = Math.max(0, offset + srcOff - cur)
          const len = Math.min(rem, c.length - local)
          c.set(data.subarray(srcOff, srcOff + len), local)
          srcOff += len
          rem -= len
        }
        cur = end
      }
    },
    toBytes() {
      return concatBytes(chunks)
    },
  }
}

describe('fmp4Muxer', () => {
  it('splits 3-byte and 4-byte Annex-B start codes cleanly', () => {
    const raw = new Uint8Array([
      0, 0, 0, 1, 0x67, 0x64, 0x00, 0x28,
      0, 0, 1, 0x68, 0xee, 0x3c,
      0, 0, 0, 1, 0x65, 0x88, 0x84,
    ])
    const nalus = splitAnnexBNalus(raw)
    expect(nalus).toHaveLength(3)
    expect(nalus[0][0] & 0x1f).toBe(7)
    expect(nalus[1][0] & 0x1f).toBe(8)
    expect(nalus[2][0] & 0x1f).toBe(5)
  })

  it('parses H.264 High Profile 1920x1080 SPS with crop flags and Baseline 1280x720 SPS', () => {
    const sps1080 = makeTestSps(1920, 1080, 100)
    const parsed1080 = parseH264Sps(sps1080)
    expect(parsed1080).not.toBeNull()
    expect(parsed1080!.width).toBe(1920)
    expect(parsed1080!.height).toBe(1080)
    expect(parsed1080!.profileIdc).toBe(100)
    expect(parsed1080!.chromaFormatIdc).toBe(1)

    const sps720 = makeTestSps(1280, 720, 66)
    const parsed720 = parseH264Sps(sps720)
    expect(parsed720).not.toBeNull()
    expect(parsed720!.width).toBe(1280)
    expect(parsed720!.height).toBe(720)
    expect(parsed720!.profileIdc).toBe(66)
  })

  it('parses Opus TOC packet sample counts accurately at 48kHz', () => {
    // config=16 (CELT 2.5ms = 120 samples), code=0 (1 frame)
    expect(parseOpusPacketSamples(new Uint8Array([(16 << 3) | 0]))).toBe(120)
    // config=19 (CELT 20ms = 960 samples), code=0 (1 frame)
    expect(parseOpusPacketSamples(new Uint8Array([(19 << 3) | 0]))).toBe(960)
    // config=19 (20ms), code=1 (2 frames -> 1920 samples)
    expect(parseOpusPacketSamples(new Uint8Array([(19 << 3) | 1]))).toBe(1920)
    // config=1 (SILK 20ms), code=3, 3 frames -> 2880 samples
    expect(parseOpusPacketSamples(new Uint8Array([(1 << 3) | 3, 3]))).toBe(2880)
  })

  it('waits for first IDR, muxes VFR H.264 + Opus into valid fMP4 with mfra and patched mehd', async () => {
    const target = createMemTarget()
    const muxer = new Fmp4Muxer({ target, hasAudio: true, fragmentDurationMs: 500 })

    const sps = makeTestSps(1920, 1080, 100)
    const pps = new Uint8Array([0x68, 0xee, 0x3c, 0x80])
    const pFrame = new Uint8Array([0x41, 0x9a, 0x22, 0x11])
    const idrFrame = new Uint8Array([0x65, 0x88, 0x84, 0x21, 0x99])

    // Leading P-frame before first IDR is ignored safely
    muxer.addVideoFrame({ data: makeAnnexB([pFrame]), arrivalMs: 100, rtpTimestamp: 9000 })
    expect(muxer.isInitialized).toBe(false)

    // Pre-init Opus packet buffered
    muxer.addAudioFrame({ data: new Uint8Array([(19 << 3), 0xaa, 0xbb]), arrivalMs: 200 })

    // First IDR initializes ftyp + moov
    muxer.addVideoFrame({
      data: makeAnnexB([sps, pps, idrFrame]),
      arrivalMs: 200,
      rtpTimestamp: 18000,
      isKeyHint: true,
    })
    expect(muxer.isInitialized).toBe(true)

    // Variable frame rate: 1200ms static screen gap, then 33ms motion frame
    muxer.addVideoFrame({ data: makeAnnexB([pFrame]), arrivalMs: 1400, rtpTimestamp: 18000 + 108000 })
    muxer.addAudioFrame({ data: new Uint8Array([(19 << 3), 0xcc, 0xdd]), arrivalMs: 1400 })
    muxer.addVideoFrame({ data: makeAnnexB([pFrame]), arrivalMs: 1433, rtpTimestamp: 18000 + 111000 })

    const summary = await muxer.finalize(1500)
    expect(summary.videoFrames).toBe(3)
    expect(summary.durationMs).toBeGreaterThanOrEqual(1250)
    expect(summary.durationMs).toBeLessThanOrEqual(1400)

    const out = target.toBytes()
    const topBoxes = readBoxTypes(out)
    expect(topBoxes[0]).toBe('ftyp')
    expect(topBoxes[1]).toBe('moov')
    expect(topBoxes).toContain('moof')
    expect(topBoxes).toContain('mdat')
    expect(topBoxes[topBoxes.length - 1]).toBe('mfra')

    // Verify mehd fragment_duration was patched to non-zero duration matching summary.durationMs
    const mehdStr = 'mehd'
    let mehdIdx = -1
    for (let i = 0; i < out.length - 16; i++) {
      if (
        out[i] === mehdStr.charCodeAt(0) &&
        out[i + 1] === mehdStr.charCodeAt(1) &&
        out[i + 2] === mehdStr.charCodeAt(2) &&
        out[i + 3] === mehdStr.charCodeAt(3)
      ) {
        mehdIdx = i
        break
      }
    }
    expect(mehdIdx).toBeGreaterThan(0)
    const dv = new DataView(out.buffer, out.byteOffset, out.byteLength)
    const patchedHi = dv.getUint32(mehdIdx + 8, false)
    const patchedLo = dv.getUint32(mehdIdx + 12, false)
    const patchedDuration = patchedHi * 0x100000000 + patchedLo
    expect(patchedDuration).toBe(summary.durationMs)
  })

  it('detects mid-stream SPS dimension changes and returns false so caller can rotate cleanly', () => {
    const target = createMemTarget()
    const onConfigChange = vi.fn()
    const muxer = new Fmp4Muxer({ target, onConfigChange })

    const sps720 = makeTestSps(1280, 720, 100)
    const sps1080 = makeTestSps(1920, 1080, 100)
    const pps = new Uint8Array([0x68, 0xee, 0x3c, 0x80])
    const idr = new Uint8Array([0x65, 0x88, 0x84])

    expect(
      muxer.addVideoFrame({ data: makeAnnexB([sps720, pps, idr]), arrivalMs: 100, isKeyHint: true }),
    ).toBe(true)
    expect(muxer.currentSps?.width).toBe(1280)

    const accepted = muxer.addVideoFrame({
      data: makeAnnexB([sps1080, pps, idr]),
      arrivalMs: 500,
      isKeyHint: true,
    })
    expect(accepted).toBe(false)
    expect(onConfigChange).toHaveBeenCalledTimes(1)
    expect(onConfigChange.mock.calls[0][0].width).toBe(1920)
    expect(onConfigChange.mock.calls[0][0].height).toBe(1080)
  })

  it('writes exact ISO-BMFF avcC byte length with zero trailing padding for High and Baseline profiles', async () => {
    const findAvcCSize = (buf: Uint8Array): number => {
      const dv = new DataView(buf.buffer, buf.byteOffset, buf.byteLength)
      for (let i = 4; i < buf.length - 4; i++) {
        if (buf[i] === 0x61 && buf[i + 1] === 0x76 && buf[i + 2] === 0x63 && buf[i + 3] === 0x43) {
          return dv.getUint32(i - 4, false)
        }
      }
      return -1
    }

    const pps = new Uint8Array([0x68, 0xee, 0x3c, 0x80])
    const idr = new Uint8Array([0x65, 0x88, 0x84])

    // High profile (100): 8(box hdr) + 6(avcC hdr) + 2+sps + 1 + 2+pps + 4(ext)
    const highSps = makeTestSps(1920, 1080, 100)
    const tHigh = createMemTarget()
    const mHigh = new Fmp4Muxer({ target: tHigh })
    mHigh.addVideoFrame({ data: makeAnnexB([highSps, pps, idr]), arrivalMs: 100, isKeyHint: true })
    await mHigh.finalize(133)
    expect(findAvcCSize(tHigh.toBytes())).toBe(8 + 6 + 2 + highSps.length + 1 + 2 + pps.length + 4)

    // Baseline profile (66): no 4-byte ext
    const baseSps = makeTestSps(1280, 720, 66)
    const tBase = createMemTarget()
    const mBase = new Fmp4Muxer({ target: tBase })
    mBase.addVideoFrame({ data: makeAnnexB([baseSps, pps, idr]), arrivalMs: 100, isKeyHint: true })
    await mBase.finalize(133)
    expect(findAvcCSize(tBase.toBytes())).toBe(8 + 6 + 2 + baseSps.length + 1 + 2 + pps.length)
  })

  it('flushes audio fragments during >15s static screen and propagates async write errors via onWriteError', async () => {
    const target = createMemTarget()
    const muxer = new Fmp4Muxer({ target, hasAudio: true, fragmentDurationMs: 500 })
    const sps = makeTestSps(1280, 720, 66)
    const pps = new Uint8Array([0x68, 0xee, 0x3c, 0x80])
    const idr = new Uint8Array([0x65, 0x88, 0x84])
    const pFrame = new Uint8Array([0x41, 0x9a, 0x22])

    muxer.addVideoFrame({ data: makeAnnexB([sps, pps, idr]), arrivalMs: 1000, rtpTimestamp: 90000, isKeyHint: true })
    const bytesAfterInit = muxer.totalBytesWritten
    // 60 Opus 20ms packets (= 1.2s) during completely static screen -> must flush audio fragment
    for (let i = 0; i < 60; i++) {
      muxer.addAudioFrame({ data: new Uint8Array([(19 << 3), 0x11, 0x22]), arrivalMs: 1000 + i * 20 })
    }
    expect(muxer.totalBytesWritten).toBeGreaterThan(bytesAfterInit)

    // Video resumes after 15 seconds static gap -> not clamped to 10s
    muxer.addVideoFrame({
      data: makeAnnexB([pFrame]),
      arrivalMs: 16_000,
      rtpTimestamp: 90000 + 15 * 90000,
    })
    const summary = await muxer.finalize(16_033)
    expect(summary.durationMs).toBeGreaterThanOrEqual(15_000)

    // Async write error reported cleanly via onWriteError
    const onWriteError = vi.fn()
    const failingMuxer = new Fmp4Muxer({
      target: {
        write: async () => {
          throw new Error('QuotaExceededError')
        },
      },
      onWriteError,
    })
    failingMuxer.addVideoFrame({ data: makeAnnexB([sps, pps, idr]), arrivalMs: 100, isKeyHint: true })
    await expect(failingMuxer.finalize(133)).rejects.toThrow('QuotaExceededError')
    expect(onWriteError).toHaveBeenCalledTimes(1)
  })
})

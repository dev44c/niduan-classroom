/**
 * Zero-dependency ISO-BMFF Fragmented MP4 (fMP4) muxer for raw WebRTC bitstreams.
 *
 * Supports:
 * - H.264 Annex-B (Baseline / Main / High profile) via Exp-Golomb SPS parsing -> avc1 + avcC
 * - Optional Opus audio frames -> Opus + dOps (ISO-BMFF Opus spec)
 * - Streaming moof/mdat fragments with accurate VFR sample durations
 * - Random-access seek table (mfra / tfra / mfro) and finalize-time mehd duration patch
 * - SPS/dimension change detection for clean automatic segment rotation
 */

export interface ParsedH264Sps {
  raw: Uint8Array
  width: number
  height: number
  profileIdc: number
  profileCompat: number
  levelIdc: number
  chromaFormatIdc: number
  bitDepthLumaMinus8: number
  bitDepthChromaMinus8: number
}

export interface Fmp4VideoFrameInput {
  /** Raw H.264 Annex-B byte buffer (one access unit). */
  data: Uint8Array
  /** Frame arrival time in milliseconds (monotonic, e.g. performance.now()). */
  arrivalMs: number
  /** Optional 90kHz RTP timestamp (32-bit unsigned). */
  rtpTimestamp?: number
  /** Optional hint from RTCEncodedVideoFrame.type === 'key'. */
  isKeyHint?: boolean
}

export interface Fmp4AudioFrameInput {
  /** Raw Opus packet bytes. */
  data: Uint8Array
  /** Frame arrival time in milliseconds (monotonic). */
  arrivalMs: number
  /** Optional 48kHz RTP timestamp (32-bit unsigned). */
  rtpTimestamp?: number
}

export interface Fmp4OutputTarget {
  /** Append bytes to the output stream. */
  write(chunk: Uint8Array): void | Promise<void>
  /** Optional random-access patch used on finalize to write exact mehd duration. */
  patch?(offset: number, data: Uint8Array): void | Promise<void>
}

export interface Fmp4MuxerOptions {
  /** Output byte sink. */
  target: Fmp4OutputTarget
  /** Enable Opus audio track in moov (must be known before moov is emitted). */
  hasAudio?: boolean
  /** Audio channel count (default 2 per WebRTC Opus SDP). */
  audioChannels?: number
  /** Opus sample rate (default 48000). */
  audioSampleRate?: number
  /** Flush a moof+mdat fragment after approximately this many ms (default 1000). */
  fragmentDurationMs?: number
  /** Called if SPS changes mid-stream (e.g. resolution/monitor switch). Caller should rotate segment. */
  onConfigChange?: (nextSps: ParsedH264Sps, nextPps: Uint8Array | null) => void
  /** Called immediately if an async output target write fails (e.g. OPFS quota exceeded). */
  onWriteError?: (err: unknown) => void
}

export const VIDEO_TIMESCALE = 90000
export const AUDIO_TIMESCALE = 48000
export const MOVIE_TIMESCALE = 1000

const HIGH_PROFILE_IDCS = new Set([100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135])
const AVCC_EXT_PROFILE_IDCS = new Set([100, 110, 122, 144])

// ============================================================================
// H.264 Annex-B & SPS Exp-Golomb Parser
// ============================================================================

export function splitAnnexBNalus(data: Uint8Array): Uint8Array[] {
  const nalus: Uint8Array[] = []
  const len = data.length
  let i = 0

  const findStartCode = (from: number): { pos: number; scLen: number } | null => {
    for (let p = from; p + 2 < len; p++) {
      if (data[p] === 0 && data[p + 1] === 0) {
        if (data[p + 2] === 1) return { pos: p, scLen: 3 }
        if (p + 3 < len && data[p + 2] === 0 && data[p + 3] === 1) return { pos: p, scLen: 4 }
      }
    }
    return null
  }

  const first = findStartCode(0)
  if (!first) return nalus
  i = first.pos + first.scLen

  while (i < len) {
    const next = findStartCode(i)
    const end = next ? next.pos : len
    if (end > i) {
      nalus.push(data.subarray(i, end))
    }
    if (!next) break
    i = next.pos + next.scLen
  }
  return nalus
}

/** Remove H.264 emulation prevention bytes (00 00 03 -> 00 00) to get raw RBSP. */
function annexBToRbsp(nalu: Uint8Array): Uint8Array {
  const out = new Uint8Array(nalu.length)
  let j = 0
  let zeros = 0
  for (let i = 0; i < nalu.length; i++) {
    const b = nalu[i]
    if (zeros === 2 && b === 3) {
      zeros = 0
      continue
    }
    out[j++] = b
    zeros = b === 0 ? zeros + 1 : 0
  }
  return out.subarray(0, j)
}

class BitReader {
  private readonly buf: Uint8Array
  private bytePos = 0
  private bitPos = 0
  constructor(buf: Uint8Array) {
    this.buf = buf
  }

  get bitsRemaining(): number {
    return (this.buf.length - this.bytePos) * 8 - this.bitPos
  }

  readBits(n: number): number {
    let val = 0
    for (let i = 0; i < n; i++) {
      if (this.bytePos >= this.buf.length) return val
      val = (val << 1) | ((this.buf[this.bytePos] >> (7 - this.bitPos)) & 1)
      this.bitPos++
      if (this.bitPos === 8) {
        this.bitPos = 0
        this.bytePos++
      }
    }
    return val >>> 0
  }

  readBit(): number {
    return this.readBits(1)
  }

  readUE(): number {
    let leadingZeros = 0
    while (this.bitsRemaining > 0 && this.readBit() === 0) {
      leadingZeros++
      if (leadingZeros > 31) return 0
    }
    if (leadingZeros === 0) return 0
    const suffix = this.readBits(leadingZeros)
    return ((1 << leadingZeros) - 1) + suffix
  }

  readSE(): number {
    const code = this.readUE()
    return (code & 1) !== 0 ? (code + 1) >> 1 : -(code >> 1)
  }

  skipScalingList(size: number): void {
    let lastScale = 8
    let nextScale = 8
    for (let i = 0; i < size; i++) {
      if (nextScale !== 0) {
        const delta = this.readSE()
        nextScale = (lastScale + delta + 256) % 256
      }
      lastScale = nextScale === 0 ? lastScale : nextScale
    }
  }
}

export function parseH264Sps(spsNalu: Uint8Array): ParsedH264Sps | null {
  if (spsNalu.length < 4) return null
  if ((spsNalu[0] & 0x1f) !== 7) return null

  const rbsp = annexBToRbsp(spsNalu.subarray(1))
  if (rbsp.length < 3) return null
  const br = new BitReader(rbsp)

  const profileIdc = br.readBits(8)
  const profileCompat = br.readBits(8)
  const levelIdc = br.readBits(8)
  br.readUE() // seq_parameter_set_id

  let chromaFormatIdc = 1
  let separateColourPlaneFlag = 0
  let bitDepthLumaMinus8 = 0
  let bitDepthChromaMinus8 = 0

  if (HIGH_PROFILE_IDCS.has(profileIdc)) {
    chromaFormatIdc = br.readUE()
    if (chromaFormatIdc === 3) {
      separateColourPlaneFlag = br.readBit()
    }
    bitDepthLumaMinus8 = br.readUE()
    bitDepthChromaMinus8 = br.readUE()
    br.readBit() // qpprime_y_zero_transform_bypass_flag
    const seqScalingMatrixPresent = br.readBit()
    if (seqScalingMatrixPresent) {
      const count = chromaFormatIdc !== 3 ? 8 : 12
      for (let i = 0; i < count; i++) {
        if (br.readBit()) {
          br.skipScalingList(i < 6 ? 16 : 64)
        }
      }
    }
  }

  br.readUE() // log2_max_frame_num_minus4
  const picOrderCntType = br.readUE()
  if (picOrderCntType === 0) {
    br.readUE() // log2_max_pic_order_cnt_lsb_minus4
  } else if (picOrderCntType === 1) {
    br.readBit() // delta_pic_order_always_zero_flag
    br.readSE() // offset_for_non_ref_pic
    br.readSE() // offset_for_top_to_bottom_field
    const numRefFramesInPicOrderCntCycle = br.readUE()
    for (let i = 0; i < numRefFramesInPicOrderCntCycle && br.bitsRemaining > 0; i++) {
      br.readSE()
    }
  }

  br.readUE() // max_num_ref_frames
  br.readBit() // gaps_in_frame_num_value_allowed_flag

  const picWidthInMbsMinus1 = br.readUE()
  const picHeightInMapUnitsMinus1 = br.readUE()
  const frameMbsOnlyFlag = br.readBit()
  if (!frameMbsOnlyFlag) {
    br.readBit() // mb_adaptive_frame_field_flag
  }
  br.readBit() // direct_8x8_inference_flag

  let cropLeft = 0
  let cropRight = 0
  let cropTop = 0
  let cropBottom = 0
  if (br.readBit()) {
    cropLeft = br.readUE()
    cropRight = br.readUE()
    cropTop = br.readUE()
    cropBottom = br.readUE()
  }

  const chromaArrayType = separateColourPlaneFlag ? 0 : chromaFormatIdc
  const subWidthC = chromaArrayType === 1 || chromaArrayType === 2 ? 2 : 1
  const subHeightC = chromaArrayType === 1 ? 2 : 1
  const cropUnitX = chromaArrayType === 0 ? 1 : subWidthC
  const cropUnitY = (chromaArrayType === 0 ? 1 : subHeightC) * (2 - frameMbsOnlyFlag)

  const width = (picWidthInMbsMinus1 + 1) * 16 - (cropLeft + cropRight) * cropUnitX
  const height = (2 - frameMbsOnlyFlag) * (picHeightInMapUnitsMinus1 + 1) * 16 - (cropTop + cropBottom) * cropUnitY
  if (width <= 0 || height <= 0 || width > 16384 || height > 16384) return null

  return {
    raw: new Uint8Array(spsNalu),
    width,
    height,
    profileIdc,
    profileCompat,
    levelIdc,
    chromaFormatIdc,
    bitDepthLumaMinus8,
    bitDepthChromaMinus8,
  }
}

/** Parse Opus packet TOC byte (RFC 6716 §3.1) for exact sample duration at 48kHz. */
export function parseOpusPacketSamples(packet: Uint8Array): number {
  if (packet.length === 0) return 960
  const toc = packet[0]
  const config = (toc >> 3) & 0x1f
  const code = toc & 0x03

  let frameSamples = 960
  if (config < 12) {
    const idx = config % 4
    frameSamples = [480, 960, 1920, 2880][idx]
  } else if (config < 16) {
    frameSamples = config % 2 === 0 ? 480 : 960
  } else {
    const idx = config % 4
    frameSamples = [120, 240, 480, 960][idx]
  }

  let frames = 1
  if (code === 1 || code === 2) {
    frames = 2
  } else if (code === 3 && packet.length >= 2) {
    frames = Math.max(1, packet[1] & 0x3f)
  }
  return frameSamples * frames
}

// ============================================================================
// ISO-BMFF Box Builders
// ============================================================================

function writeU32(view: DataView, off: number, val: number): void {
  view.setUint32(off, val >>> 0, false)
}

function writeU64(view: DataView, off: number, val: number): void {
  const safe = Math.max(0, Math.floor(val))
  const hi = Math.floor(safe / 0x100000000)
  const lo = safe >>> 0
  view.setUint32(off, hi >>> 0, false)
  view.setUint32(off + 4, lo, false)
}

function asciiBytes(str: string): Uint8Array {
  const out = new Uint8Array(str.length)
  for (let i = 0; i < str.length; i++) out[i] = str.charCodeAt(i) & 0xff
  return out
}

function concatBytes(parts: Uint8Array[]): Uint8Array {
  let total = 0
  for (const p of parts) total += p.length
  const out = new Uint8Array(total)
  let off = 0
  for (const p of parts) {
    out.set(p, off)
    off += p.length
  }
  return out
}

function box(type: string, ...payloads: Uint8Array[]): Uint8Array {
  let payloadLen = 0
  for (const p of payloads) payloadLen += p.length
  const size = 8 + payloadLen
  const out = new Uint8Array(size)
  const view = new DataView(out.buffer)
  writeU32(view, 0, size)
  out.set(asciiBytes(type), 4)
  let off = 8
  for (const p of payloads) {
    out.set(p, off)
    off += p.length
  }
  return out
}

function fullBox(type: string, version: number, flags: number, ...payloads: Uint8Array[]): Uint8Array {
  const hdr = new Uint8Array(4)
  hdr[0] = version & 0xff
  hdr[1] = (flags >> 16) & 0xff
  hdr[2] = (flags >> 8) & 0xff
  hdr[3] = flags & 0xff
  return box(type, hdr, ...payloads)
}

function buildFtyp(): Uint8Array {
  const body = new Uint8Array(8 + 16)
  body.set(asciiBytes('isom'), 0)
  const v = new DataView(body.buffer)
  writeU32(v, 4, 0x200)
  body.set(asciiBytes('isom'), 8)
  body.set(asciiBytes('iso6'), 12)
  body.set(asciiBytes('avc1'), 16)
  body.set(asciiBytes('mp41'), 20)
  return box('ftyp', body)
}

function buildMvhd(nextTrackId: number): Uint8Array {
  const body = new Uint8Array(96)
  const v = new DataView(body.buffer)
  writeU32(v, 8, MOVIE_TIMESCALE)
  writeU32(v, 12, 0) // duration = 0 for fragmented MP4 (mehd carries real duration)
  writeU32(v, 16, 0x00010000) // rate 1.0
  v.setUint16(20, 0x0100, false) // volume 1.0
  // unity matrix (36 bytes at offset 32)
  writeU32(v, 32, 0x00010000)
  writeU32(v, 48, 0x00010000)
  writeU32(v, 64, 0x40000000)
  writeU32(v, 92, nextTrackId)
  return fullBox('mvhd', 0, 0, body)
}

function buildTkhd(trackId: number, width: number, height: number, isAudio: boolean): Uint8Array {
  const body = new Uint8Array(80)
  const v = new DataView(body.buffer)
  writeU32(v, 8, trackId)
  // duration = 0 (fragmented)
  v.setUint16(32, isAudio ? 0x0100 : 0, false) // volume
  // unity matrix (offset 36)
  writeU32(v, 36, 0x00010000)
  writeU32(v, 52, 0x00010000)
  writeU32(v, 68, 0x40000000)
  writeU32(v, 72, isAudio ? 0 : (width << 16))
  writeU32(v, 76, isAudio ? 0 : (height << 16))
  // flags: 0x000003 (track_enabled | track_in_movie)
  return fullBox('tkhd', 0, 0x000003, body)
}

function buildMdhd(timescale: number): Uint8Array {
  const body = new Uint8Array(20)
  const v = new DataView(body.buffer)
  writeU32(v, 8, timescale)
  v.setUint16(16, 0x55c4, false) // 'und' language
  return fullBox('mdhd', 0, 0, body)
}

function buildHdlr(handlerType: 'vide' | 'soun', name: string): Uint8Array {
  const nameBytes = asciiBytes(name + '\0')
  const body = new Uint8Array(20 + nameBytes.length)
  body.set(asciiBytes(handlerType), 4)
  body.set(nameBytes, 20)
  return fullBox('hdlr', 0, 0, body)
}

function buildDinf(): Uint8Array {
  const url = fullBox('url ', 0, 1) // self-contained
  const count = new Uint8Array(4)
  writeU32(new DataView(count.buffer), 0, 1)
  return box('dinf', fullBox('dref', 0, 0, count, url))
}

function buildEmptySampleTable(stsd: Uint8Array): Uint8Array {
  const zero4 = new Uint8Array(4)
  const zero8 = new Uint8Array(8)
  return box(
    'stbl',
    stsd,
    fullBox('stts', 0, 0, zero4),
    fullBox('stsc', 0, 0, zero4),
    fullBox('stsz', 0, 0, zero8),
    fullBox('stco', 0, 0, zero4),
  )
}

function buildAvcC(sps: ParsedH264Sps, pps: Uint8Array): Uint8Array {
  const includeExt = AVCC_EXT_PROFILE_IDCS.has(sps.profileIdc)
  const extLen = includeExt ? 4 : 0
  // 6-byte header (version..numOfSPS) + 2+sps + 1(numOfPPS) + 2+pps + optional high-profile ext(4)
  const body = new Uint8Array(6 + 2 + sps.raw.length + 1 + 2 + pps.length + extLen)
  const v = new DataView(body.buffer)
  let off = 0
  body[off++] = 1 // configurationVersion
  body[off++] = sps.profileIdc & 0xff
  body[off++] = sps.profileCompat & 0xff
  body[off++] = sps.levelIdc & 0xff
  body[off++] = 0xff // 6 reserved 1s + lengthSizeMinusOne=3 (4-byte lengths)
  body[off++] = 0xe1 // 3 reserved 1s + numOfSPS=1
  v.setUint16(off, sps.raw.length, false)
  off += 2
  body.set(sps.raw, off)
  off += sps.raw.length
  body[off++] = 1 // numOfPPS=1
  v.setUint16(off, pps.length, false)
  off += 2
  body.set(pps, off)
  off += pps.length
  if (includeExt) {
    body[off++] = 0xfc | (sps.chromaFormatIdc & 0x03)
    body[off++] = 0xf8 | (sps.bitDepthLumaMinus8 & 0x07)
    body[off++] = 0xf8 | (sps.bitDepthChromaMinus8 & 0x07)
    body[off++] = 0x00 // numOfSequenceParameterSetExt
  }
  return box('avcC', body)
}

function buildVideoStsd(sps: ParsedH264Sps, pps: Uint8Array): Uint8Array {
  const sampleEntry = new Uint8Array(78)
  const v = new DataView(sampleEntry.buffer)
  v.setUint16(6, 1, false) // data_reference_index = 1
  v.setUint16(24, sps.width, false)
  v.setUint16(26, sps.height, false)
  writeU32(v, 28, 0x00480000) // horizresolution 72 dpi
  writeU32(v, 32, 0x00480000) // vertresolution 72 dpi
  v.setUint16(40, 1, false) // frame_count = 1
  v.setUint16(74, 0x0018, false) // depth = 24
  v.setInt16(76, -1, false) // pre_defined = -1
  const avc1 = box('avc1', sampleEntry, buildAvcC(sps, pps))
  const count = new Uint8Array(4)
  writeU32(new DataView(count.buffer), 0, 1)
  return fullBox('stsd', 0, 0, count, avc1)
}

function buildOpusStsd(channels: number, sampleRate: number): Uint8Array {
  const ch = Math.max(1, Math.min(2, channels))
  const dOpsBody = new Uint8Array(11)
  const dv = new DataView(dOpsBody.buffer)
  dOpsBody[0] = 0 // Version = 0
  dOpsBody[1] = ch // OutputChannelCount
  dv.setUint16(2, 312, false) // PreSkip (standard 6.5ms @ 48kHz)
  writeU32(dv, 4, sampleRate) // InputSampleRate
  dv.setInt16(8, 0, false) // OutputGain
  dOpsBody[10] = 0 // ChannelMappingFamily = 0 (mono/stereo)
  const dOps = box('dOps', dOpsBody)

  const sampleEntry = new Uint8Array(28)
  const v = new DataView(sampleEntry.buffer)
  v.setUint16(6, 1, false) // data_reference_index = 1
  v.setUint16(16, ch, false) // channelcount
  v.setUint16(18, 16, false) // samplesize
  writeU32(v, 24, (sampleRate & 0xffff) << 16) // samplerate 16.16 fixed
  const opusEntry = box('Opus', sampleEntry, dOps)

  const count = new Uint8Array(4)
  writeU32(new DataView(count.buffer), 0, 1)
  return fullBox('stsd', 0, 0, count, opusEntry)
}

function buildVideoTrak(sps: ParsedH264Sps, pps: Uint8Array): Uint8Array {
  const vmhd = fullBox('vmhd', 0, 1, new Uint8Array(8))
  const stbl = buildEmptySampleTable(buildVideoStsd(sps, pps))
  const minf = box('minf', vmhd, buildDinf(), stbl)
  const mdia = box('mdia', buildMdhd(VIDEO_TIMESCALE), buildHdlr('vide', 'VideoHandler'), minf)
  return box('trak', buildTkhd(1, sps.width, sps.height, false), mdia)
}

function buildAudioTrak(channels: number, sampleRate: number): Uint8Array {
  const smhd = fullBox('smhd', 0, 0, new Uint8Array(4))
  const stbl = buildEmptySampleTable(buildOpusStsd(channels, sampleRate))
  const minf = box('minf', smhd, buildDinf(), stbl)
  const mdia = box('mdia', buildMdhd(AUDIO_TIMESCALE), buildHdlr('soun', 'SoundHandler'), minf)
  return box('trak', buildTkhd(2, 0, 0, true), mdia)
}

function buildTrex(trackId: number): Uint8Array {
  const body = new Uint8Array(20)
  const v = new DataView(body.buffer)
  writeU32(v, 0, trackId)
  writeU32(v, 4, 1) // default_sample_description_index = 1
  return fullBox('trex', 0, 0, body)
}

function buildMoovWithMehdOffset(
  sps: ParsedH264Sps,
  pps: Uint8Array,
  hasAudio: boolean,
  audioChannels: number,
  audioSampleRate: number,
): { bytes: Uint8Array; mehdDurationRelOffset: number } {
  const mvhd = buildMvhd(hasAudio ? 3 : 2)
  const videoTrak = buildVideoTrak(sps, pps)
  const audioTrak = hasAudio ? buildAudioTrak(audioChannels, audioSampleRate) : null

  const mehdBody = new Uint8Array(8) // 64-bit fragment_duration (version 1)
  const mehd = fullBox('mehd', 1, 0, mehdBody)
  const trex1 = buildTrex(1)
  const trex2 = hasAudio ? buildTrex(2) : null
  const mvex = trex2 ? box('mvex', mehd, trex1, trex2) : box('mvex', mehd, trex1)

  const children = audioTrak ? [mvhd, videoTrak, audioTrak, mvex] : [mvhd, videoTrak, mvex]
  const moov = box('moov', ...children)

  // Offset of the 8-byte fragment_duration field inside moov:
  // moov header(8) + mvhd + videoTrak + [audioTrak] + mvex header(8) + mehd fullBox header(12)
  let rel = 8 + mvhd.length + videoTrak.length + (audioTrak ? audioTrak.length : 0) + 8 + 12
  return { bytes: moov, mehdDurationRelOffset: rel }
}

interface PendingVideoSample {
  avccData: Uint8Array
  isKey: boolean
  arrivalMs: number
  rtpTimestamp?: number
  durationTicks: number
}

interface PendingAudioSample {
  data: Uint8Array
  durationTicks: number
  arrivalMs: number
}

interface SyncFragmentEntry {
  timeTicks: number
  moofOffset: number
}

function buildTrun(
  samples: Array<{ duration: number; size: number; flags?: number }>,
  withFlags: boolean,
): { boxBytes: Uint8Array; dataOffsetPosInTrun: number } {
  // flags: 0x000001 data_offset | 0x000100 sample_duration | 0x000200 sample_size | (0x000400 sample_flags)
  const trunFlags = withFlags ? 0x000701 : 0x000301
  const stride = withFlags ? 12 : 8
  const body = new Uint8Array(8 + samples.length * stride)
  const v = new DataView(body.buffer)
  writeU32(v, 0, samples.length)
  writeU32(v, 4, 0) // data_offset placeholder
  let off = 8
  for (const s of samples) {
    writeU32(v, off, s.duration)
    writeU32(v, off + 4, s.size)
    if (withFlags) {
      writeU32(v, off + 8, s.flags ?? 0x01010000)
    }
    off += stride
  }
  // Inside fullBox('trun', 0, trunFlags, body): 8 (size+type) + 4 (ver+flags) + 4 (sample_count) = 16
  return { boxBytes: fullBox('trun', 0, trunFlags, body), dataOffsetPosInTrun: 16 }
}

function buildTraf(
  trackId: number,
  baseDecodeTime: number,
  samples: Array<{ duration: number; size: number; flags?: number }>,
  withFlags: boolean,
): { boxBytes: Uint8Array; dataOffsetPosInTraf: number } {
  // tfhd: flags 0x020000 = default-base-is-moof
  const tfhdBody = new Uint8Array(4)
  writeU32(new DataView(tfhdBody.buffer), 0, trackId)
  const tfhd = fullBox('tfhd', 0, 0x020000, tfhdBody)

  const tfdtBody = new Uint8Array(8)
  writeU64(new DataView(tfdtBody.buffer), 0, baseDecodeTime)
  const tfdt = fullBox('tfdt', 1, 0, tfdtBody)

  const { boxBytes: trun, dataOffsetPosInTrun } = buildTrun(samples, withFlags)
  const traf = box('traf', tfhd, tfdt, trun)
  const dataOffsetPosInTraf = 8 + tfhd.length + tfdt.length + dataOffsetPosInTrun
  return { boxBytes: traf, dataOffsetPosInTraf }
}

function buildMfra(syncEntries: SyncFragmentEntry[]): Uint8Array {
  // tfra v1 (64-bit time & moof_offset, 1-byte traf/trun/sample indices)
  const entrySize = 8 + 8 + 3
  const tfraBody = new Uint8Array(12 + syncEntries.length * entrySize)
  const v = new DataView(tfraBody.buffer)
  writeU32(v, 0, 1) // track_id = 1 (video)
  writeU32(v, 4, 0) // length_size_of_traf/trun/sample_num = 0 (each 1 byte)
  writeU32(v, 8, syncEntries.length)
  let off = 12
  for (const e of syncEntries) {
    writeU64(v, off, e.timeTicks)
    writeU64(v, off + 8, e.moofOffset)
    tfraBody[off + 16] = 1
    tfraBody[off + 17] = 1
    tfraBody[off + 18] = 1
    off += entrySize
  }
  const tfra = fullBox('tfra', 1, 0, tfraBody)
  const mfroPlaceholder = fullBox('mfro', 0, 0, new Uint8Array(4))
  const mfra = box('mfra', tfra, mfroPlaceholder)
  // Last 4 bytes of mfro hold the total size of mfra
  writeU32(new DataView(mfra.buffer), mfra.length - 4, mfra.length)
  return mfra
}

function bytesEqual(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) return false
  }
  return true
}

function unwrapRtpDelta(prev: number, curr: number): number {
  return (curr - prev) >>> 0
}

// ============================================================================
// Streaming Fragmented MP4 Muxer
// ============================================================================

export class Fmp4Muxer {
  private readonly target: Fmp4OutputTarget
  private readonly hasAudio: boolean
  private readonly audioChannels: number
  private readonly audioSampleRate: number
  private readonly fragmentDurationMs: number
  private readonly onConfigChange?: (nextSps: ParsedH264Sps, nextPps: Uint8Array | null) => void
  private readonly onWriteError?: (err: unknown) => void

  private initialized = false
  private finalized = false
  private bytesWritten = 0
  private mehdDurationOffset = -1
  private seqNumber = 0

  private sps: ParsedH264Sps | null = null
  private pps: Uint8Array | null = null
  private pendingSps: ParsedH264Sps | null = null
  private pendingPps: Uint8Array | null = null

  private videoBaseDecodeTime = 0
  private audioBaseDecodeTime = 0
  private videoTotalTicks = 0
  private audioTotalTicks = 0
  private videoFrameCount = 0
  private audioFrameCount = 0

  /** Hold 1 video sample to compute exact duration from next sample's arrival/RTP delta. */
  private heldVideo: PendingVideoSample | null = null
  private videoQueue: PendingVideoSample[] = []
  private audioQueue: PendingAudioSample[] = []
  private preInitAudioQueue: Fmp4AudioFrameInput[] = []
  private fragmentVideoTicks = 0
  private fragmentAudioTicks = 0

  private syncEntries: SyncFragmentEntry[] = []
  private writeChain: Promise<void> = Promise.resolve()
  private writeError: unknown = null

  constructor(options: Fmp4MuxerOptions) {
    this.target = options.target
    this.hasAudio = !!options.hasAudio
    this.audioChannels = options.audioChannels ?? 2
    this.audioSampleRate = options.audioSampleRate ?? AUDIO_TIMESCALE
    this.fragmentDurationMs = Math.max(200, options.fragmentDurationMs ?? 1000)
    this.onConfigChange = options.onConfigChange
    this.onWriteError = options.onWriteError
  }

  get isInitialized(): boolean {
    return this.initialized
  }

  get totalBytesWritten(): number {
    return this.bytesWritten
  }

  get totalVideoFrames(): number {
    return this.videoFrameCount
  }

  get durationMs(): number {
    const vMs = Math.round((this.videoTotalTicks * 1000) / VIDEO_TIMESCALE)
    const aMs = Math.round((this.audioTotalTicks * 1000) / AUDIO_TIMESCALE)
    return Math.max(vMs, aMs)
  }

  get currentSps(): ParsedH264Sps | null {
    return this.sps
  }

  get currentPps(): Uint8Array | null {
    return this.pps
  }

  /** Seed initial SPS/PPS before the first IDR arrives (e.g. after segment rotation). */
  seedConfig(sps: ParsedH264Sps | null, pps: Uint8Array | null): void {
    if (sps) this.pendingSps = sps
    if (pps) this.pendingPps = new Uint8Array(pps)
  }

  /**
   * Feed one H.264 Annex-B access unit.
   * Returns `false` if SPS changed mid-stream (caller should rotate to a new segment and re-feed this frame).
   */
  addVideoFrame(input: Fmp4VideoFrameInput): boolean {
    if (this.finalized || input.data.length === 0) return true

    const nalus = splitAnnexBNalus(input.data)
    if (nalus.length === 0) return true

    let frameSps: ParsedH264Sps | null = null
    let framePps: Uint8Array | null = null
    let hasIdr = false
    const vclNalus: Uint8Array[] = []

    for (const nalu of nalus) {
      const naluType = nalu[0] & 0x1f
      if (naluType === 7) {
        const parsed = parseH264Sps(nalu)
        if (parsed) frameSps = parsed
      } else if (naluType === 8) {
        framePps = new Uint8Array(nalu)
      } else if (naluType === 9) {
        // AUD (Access Unit Delimiter) — omit in avc1 samples
        continue
      } else {
        if (naluType === 5) hasIdr = true
        vclNalus.push(nalu)
      }
    }

    if (frameSps) this.pendingSps = frameSps
    if (framePps) this.pendingPps = framePps

    if (vclNalus.length === 0) return true
    const isKey = hasIdr || (!!input.isKeyHint && (frameSps !== null || this.initialized))

    // Detect SPS/dimension change after initialization -> notify caller to rotate segment
    const effectiveSps = frameSps ?? this.pendingSps
    if (this.initialized && effectiveSps && this.sps && !bytesEqual(effectiveSps.raw, this.sps.raw)) {
      if (
        effectiveSps.width !== this.sps.width ||
        effectiveSps.height !== this.sps.height ||
        effectiveSps.profileIdc !== this.sps.profileIdc ||
        effectiveSps.levelIdc !== this.sps.levelIdc
      ) {
        this.onConfigChange?.(effectiveSps, framePps ?? this.pendingPps)
        return false
      }
    }

    // Must start on a keyframe with valid SPS + PPS
    if (!this.initialized) {
      if (!isKey) return true
      const initSps = frameSps ?? this.pendingSps
      const initPps = framePps ?? this.pendingPps
      if (!initSps || !initPps) return true
      this.sps = initSps
      this.pps = initPps
      this.emitInitSegment(initSps, initPps)
      this.initialized = true
      // Drain buffered audio frames that arrived near the first video keyframe
      if (this.hasAudio && this.preInitAudioQueue.length > 0) {
        for (const af of this.preInitAudioQueue) {
          if (af.arrivalMs >= input.arrivalMs - 40) {
            this.enqueueAudioSample(af)
          }
        }
        this.preInitAudioQueue = []
      }
    }

    // Convert VCL NALUs to 4-byte length-prefixed AVCC sample
    let totalAvccLen = 0
    for (const n of vclNalus) totalAvccLen += 4 + n.length
    const avcc = new Uint8Array(totalAvccLen)
    const dv = new DataView(avcc.buffer)
    let off = 0
    for (const n of vclNalus) {
      writeU32(dv, off, n.length)
      avcc.set(n, off + 4)
      off += 4 + n.length
    }

    const sample: PendingVideoSample = {
      avccData: avcc,
      isKey,
      arrivalMs: input.arrivalMs,
      rtpTimestamp: input.rtpTimestamp,
      durationTicks: 3000, // default 33.3ms (30fps) until next sample refines it
    }

    if (this.heldVideo) {
      this.heldVideo.durationTicks = this.computeVideoDurationTicks(this.heldVideo, sample)
      this.videoQueue.push(this.heldVideo)
      this.videoTotalTicks += this.heldVideo.durationTicks
      this.fragmentVideoTicks += this.heldVideo.durationTicks
      this.videoFrameCount++

      // Flush on new keyframe (clean GOP/fragment boundary) or when fragment reaches target duration
      const fragMs = (this.fragmentVideoTicks * 1000) / VIDEO_TIMESCALE
      if ((sample.isKey && this.videoQueue.length > 0) || fragMs >= this.fragmentDurationMs) {
        this.flushFragment()
      }
    }

    this.heldVideo = sample
    return true
  }

  addAudioFrame(input: Fmp4AudioFrameInput): void {
    if (this.finalized || !this.hasAudio || input.data.length === 0) return
    if (!this.initialized) {
      // Keep at most 2 seconds of pre-init audio (~100 frames @ 20ms)
      this.preInitAudioQueue.push({
        data: new Uint8Array(input.data),
        arrivalMs: input.arrivalMs,
        rtpTimestamp: input.rtpTimestamp,
      })
      if (this.preInitAudioQueue.length > 100) {
        this.preInitAudioQueue.shift()
      }
      return
    }
    this.enqueueAudioSample(input)
  }

  private enqueueAudioSample(input: Fmp4AudioFrameInput): void {
    const durationTicks = parseOpusPacketSamples(input.data)
    this.audioQueue.push({
      data: new Uint8Array(input.data),
      durationTicks,
      arrivalMs: input.arrivalMs,
    })
    this.audioTotalTicks += durationTicks
    this.fragmentAudioTicks += durationTicks
    this.audioFrameCount++

    // Flush audio-only fragments on static screens so Opus packets never queue unboundedly in RAM
    const audioFragMs = (this.fragmentAudioTicks * 1000) / AUDIO_TIMESCALE
    if (audioFragMs >= this.fragmentDurationMs) {
      this.flushFragment()
    }
  }

  private computeVideoDurationTicks(prev: PendingVideoSample, curr: PendingVideoSample): number {
    const maxTicks = VIDEO_TIMESCALE * 300 // 5 minutes ceiling (well within uint32 trun sample_duration)
    const wallDeltaMs = curr.arrivalMs - prev.arrivalMs
    const wallTicks = Math.round(Math.max(1, wallDeltaMs) * (VIDEO_TIMESCALE / 1000))

    if (prev.rtpTimestamp !== undefined && curr.rtpTimestamp !== undefined) {
      const rtpDelta = unwrapRtpDelta(prev.rtpTimestamp, curr.rtpTimestamp)
      // Accept RTP delta when positive (< 5m) and consistent with wall-clock
      // (protects against helper-swap PTS resets while preserving sub-ms capture pacing)
      if (rtpDelta > 0 && rtpDelta < maxTicks) {
        const rtpMs = (rtpDelta * 1000) / VIDEO_TIMESCALE
        if (wallDeltaMs <= 0 || Math.abs(rtpMs - wallDeltaMs) < Math.max(500, wallDeltaMs * 0.6)) {
          return Math.max(90, rtpDelta) // >= 1ms
        }
      }
    }
    // Clamp wall-clock delta safely between 1ms and 5m to preserve A/V sync across static screens
    return Math.max(90, Math.min(maxTicks, wallTicks))
  }

  private emitInitSegment(sps: ParsedH264Sps, pps: Uint8Array): void {
    const ftyp = buildFtyp()
    const { bytes: moov, mehdDurationRelOffset } = buildMoovWithMehdOffset(
      sps,
      pps,
      this.hasAudio,
      this.audioChannels,
      this.audioSampleRate,
    )
    this.mehdDurationOffset = ftyp.length + mehdDurationRelOffset
    this.enqueueWrite(ftyp)
    this.enqueueWrite(moov)
  }

  private flushFragment(): void {
    if (this.videoQueue.length === 0 && this.audioQueue.length === 0) return

    const vSamples = this.videoQueue
    const aSamples = this.audioQueue
    this.videoQueue = []
    this.audioQueue = []
    this.fragmentVideoTicks = 0
    this.fragmentAudioTicks = 0

    const moofOffset = this.bytesWritten
    const seq = ++this.seqNumber
    const mfhdBody = new Uint8Array(4)
    writeU32(new DataView(mfhdBody.buffer), 0, seq)
    const mfhd = fullBox('mfhd', 0, 0, mfhdBody)

    let videoTrafInfo: { boxBytes: Uint8Array; dataOffsetPosInTraf: number } | null = null
    let audioTrafInfo: { boxBytes: Uint8Array; dataOffsetPosInTraf: number } | null = null
    let videoMdatBytes = 0
    let videoFragTicks = 0
    let audioFragTicks = 0

    if (vSamples.length > 0) {
      if (vSamples[0].isKey) {
        this.syncEntries.push({ timeTicks: this.videoBaseDecodeTime, moofOffset })
      }
      const trunSamples = vSamples.map((s) => {
        videoMdatBytes += s.avccData.length
        videoFragTicks += s.durationTicks
        return {
          duration: s.durationTicks,
          size: s.avccData.length,
          flags: s.isKey ? 0x02000000 : 0x01010000,
        }
      })
      videoTrafInfo = buildTraf(1, this.videoBaseDecodeTime, trunSamples, true)
      this.videoBaseDecodeTime += videoFragTicks
    }

    if (aSamples.length > 0 && this.hasAudio) {
      const trunSamples = aSamples.map((s) => {
        audioFragTicks += s.durationTicks
        return {
          duration: s.durationTicks,
          size: s.data.length,
        }
      })
      audioTrafInfo = buildTraf(2, this.audioBaseDecodeTime, trunSamples, false)
      this.audioBaseDecodeTime += audioFragTicks
    }

    const moofParts: Uint8Array[] = [mfhd]
    if (videoTrafInfo) moofParts.push(videoTrafInfo.boxBytes)
    if (audioTrafInfo) moofParts.push(audioTrafInfo.boxBytes)
    const moof = box('moof', ...moofParts)
    const moofView = new DataView(moof.buffer)

    let trafCursor = 8 + mfhd.length
    if (videoTrafInfo) {
      writeU32(moofView, trafCursor + videoTrafInfo.dataOffsetPosInTraf, moof.length + 8)
      trafCursor += videoTrafInfo.boxBytes.length
    }
    if (audioTrafInfo) {
      writeU32(
        moofView,
        trafCursor + audioTrafInfo.dataOffsetPosInTraf,
        moof.length + 8 + videoMdatBytes,
      )
    }

    const mdatParts: Uint8Array[] = []
    for (const s of vSamples) mdatParts.push(s.avccData)
    for (const s of aSamples) mdatParts.push(s.data)
    const mdat = box('mdat', ...mdatParts)

    this.enqueueWrite(moof)
    this.enqueueWrite(mdat)
  }

  private enqueueWrite(chunk: Uint8Array): void {
    if (this.writeError !== null) return
    this.bytesWritten += chunk.length
    this.writeChain = this.writeChain
      .then(() => {
        if (this.writeError !== null) return
        return this.target.write(chunk)
      })
      .catch((err) => {
        if (this.writeError === null) {
          this.writeError = err
          this.onWriteError?.(err)
        }
      })
  }

  async finalize(stopArrivalMs?: number): Promise<{ bytes: number; durationMs: number; videoFrames: number }> {
    if (this.finalized) {
      await this.writeChain
      if (this.writeError !== null) throw this.writeError
      return { bytes: this.bytesWritten, durationMs: this.durationMs, videoFrames: this.videoFrameCount }
    }
    this.finalized = true

    if (this.initialized && this.writeError === null) {
      if (this.heldVideo) {
        // Assign realistic duration to the final held frame (elapsed time up to stop, clamped 16ms..2s)
        let lastTicks = 3000
        if (stopArrivalMs !== undefined && stopArrivalMs > this.heldVideo.arrivalMs) {
          const dtMs = Math.max(16, Math.min(2000, stopArrivalMs - this.heldVideo.arrivalMs))
          lastTicks = Math.round(dtMs * (VIDEO_TIMESCALE / 1000))
        }
        this.heldVideo.durationTicks = lastTicks
        this.videoQueue.push(this.heldVideo)
        this.videoTotalTicks += lastTicks
        this.videoFrameCount++
        this.heldVideo = null
      }
      this.flushFragment()

      if (this.syncEntries.length > 0) {
        this.enqueueWrite(buildMfra(this.syncEntries))
      }

      if (this.mehdDurationOffset >= 0 && this.target.patch && this.writeError === null) {
        const durBytes = new Uint8Array(8)
        writeU64(new DataView(durBytes.buffer), 0, this.durationMs)
        const offset = this.mehdDurationOffset
        this.writeChain = this.writeChain
          .then(() => {
            if (this.writeError !== null) return
            return this.target.patch!(offset, durBytes)
          })
          .catch((err) => {
            if (this.writeError === null) {
              this.writeError = err
              this.onWriteError?.(err)
            }
          })
      }
    }

    await this.writeChain
    if (this.writeError !== null) throw this.writeError
    return {
      bytes: this.bytesWritten,
      durationMs: this.durationMs,
      videoFrames: this.videoFrameCount,
    }
  }
}

export { concatBytes }

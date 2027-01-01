/**
 * Zero-dependency WebM EBML Duration patcher for Chromium MediaRecorder outputs.
 *
 * Chromium's MediaRecorder produces WebM files without an EBML `Info.Duration`
 * element, causing many players (Windows Media Player, VLC, video editors) to
 * display missing/infinite duration and fail to seek cleanly.
 *
 * This helper inspects only the leading header window (<= 64 KB) of the Blob,
 * injects or updates `Info.Duration` (0x4489, IEEE-754 float64) using the
 * segment's `TimecodeScale`, and returns a new Blob without copying the rest
 * of the video payload into RAM.
 */

const ID_EBML = 0x1a45dfa3
const ID_SEGMENT = 0x18538067
const ID_INFO = 0x1549a966
const ID_TIMECODE_SCALE = 0x2ad7b1
const ID_DURATION = 0x4489

const DEFAULT_TIMECODE_SCALE = 1_000_000 // 1 ms in nanoseconds
const HEADER_SCAN_BYTES = 65_536

interface VintRead {
  value: number
  length: number
  isUnknown?: boolean
}

/** Read an EBML element ID (preserves the leading marker bit). */
function readElementId(buf: Uint8Array, pos: number): VintRead | null {
  if (pos >= buf.length) return null
  const first = buf[pos]
  if (first === 0) return null
  let mask = 0x80
  let length = 1
  while (length <= 4 && (first & mask) === 0) {
    mask >>= 1
    length++
  }
  if (length > 4 || pos + length > buf.length) return null
  let value = 0
  for (let i = 0; i < length; i++) {
    value = value * 256 + buf[pos + i]
  }
  return { value, length }
}

/** Read an EBML data size VINT (strips the leading marker bit). */
function readVintSize(buf: Uint8Array, pos: number): VintRead | null {
  if (pos >= buf.length) return null
  const first = buf[pos]
  if (first === 0) return null
  let mask = 0x80
  let length = 1
  while (length <= 8 && (first & mask) === 0) {
    mask >>= 1
    length++
  }
  if (length > 8 || pos + length > buf.length) return null
  const firstVal = first & (mask - 1)
  let value = firstVal
  let allOnes = firstVal === mask - 1
  for (let i = 1; i < length; i++) {
    const b = buf[pos + i]
    if (b !== 0xff) allOnes = false
    value = value * 256 + b
  }
  return { value, length, isUnknown: allOnes }
}

/** Encode a non-negative integer as an EBML VINT size with exact byte width `width` (1..8). */
function encodeVintSize(value: number, width: number): Uint8Array | null {
  if (width < 1 || width > 8 || value < 0) return null
  // Maximum representable value for width (excluding all-ones unknown marker)
  const maxVal = Math.pow(2, 7 * width) - 2
  if (value > maxVal) return null
  const out = new Uint8Array(width)
  let remaining = Math.floor(value)
  for (let i = width - 1; i >= 0; i--) {
    out[i] = remaining & 0xff
    remaining = Math.floor(remaining / 256)
  }
  out[0] |= 1 << (8 - width)
  return out
}

function readUintBE(buf: Uint8Array, pos: number, len: number): number {
  let val = 0
  for (let i = 0; i < len && pos + i < buf.length; i++) {
    val = val * 256 + buf[pos + i]
  }
  return val
}

function writeFloat64BE(val: number): Uint8Array {
  const out = new Uint8Array(8)
  new DataView(out.buffer).setFloat64(0, val, false)
  return out
}

function writeFloat32BE(val: number): Uint8Array {
  const out = new Uint8Array(4)
  new DataView(out.buffer).setFloat32(0, val, false)
  return out
}

/**
 * Patch a WebM byte buffer's Info.Duration element if present/absent in the leading header.
 * Returns the patched prefix and the original byte boundary it replaced, or null if untouched.
 */
export function patchWebmHeaderBytes(
  header: Uint8Array,
  durationMs: number,
): { patchedPrefix: Uint8Array; consumedLength: number } | null {
  if (!Number.isFinite(durationMs) || durationMs <= 0 || header.length < 16) return null

  // 1) Validate EBML header element
  const ebmlId = readElementId(header, 0)
  if (!ebmlId || ebmlId.value !== ID_EBML) return null
  const ebmlSize = readVintSize(header, ebmlId.length)
  if (!ebmlSize || ebmlSize.isUnknown) return null
  const segPos = ebmlId.length + ebmlSize.length + ebmlSize.value
  if (segPos >= header.length) return null

  // 2) Locate Segment element
  const segId = readElementId(header, segPos)
  if (!segId || segId.value !== ID_SEGMENT) return null
  const segSizePos = segPos + segId.length
  const segSize = readVintSize(header, segSizePos)
  if (!segSize) return null
  const segDataStart = segSizePos + segSize.length

  // 3) Scan top-level children of Segment to find Info (0x1549A966)
  let cursor = segDataStart
  let infoPos = -1
  let infoSizePos = -1
  let infoSize: VintRead | null = null

  while (cursor < header.length) {
    const id = readElementId(header, cursor)
    if (!id) break
    const sz = readVintSize(header, cursor + id.length)
    if (!sz) break
    if (id.value === ID_INFO) {
      infoPos = cursor
      infoSizePos = cursor + id.length
      infoSize = sz
      break
    }
    if (sz.isUnknown) break
    cursor = cursor + id.length + sz.length + sz.value
  }

  if (infoPos < 0 || !infoSize || infoSize.isUnknown) return null
  const infoDataStart = infoSizePos + infoSize.length
  const infoEnd = infoDataStart + infoSize.value
  if (infoEnd > header.length) return null

  // 4) Parse Info children: TimecodeScale + existing Duration
  let timecodeScale = DEFAULT_TIMECODE_SCALE
  let durDataPos = -1
  let durDataLen = 0
  let p = infoDataStart
  while (p < infoEnd) {
    const cid = readElementId(header, p)
    if (!cid) break
    const csz = readVintSize(header, p + cid.length)
    if (!csz || csz.isUnknown) break
    const cData = p + cid.length + csz.length
    if (cData + csz.value > infoEnd) break
    if (cid.value === ID_TIMECODE_SCALE && csz.value >= 1 && csz.value <= 8) {
      const parsed = readUintBE(header, cData, csz.value)
      if (parsed > 0) timecodeScale = parsed
    } else if (cid.value === ID_DURATION && (csz.value === 4 || csz.value === 8)) {
      durDataPos = cData
      durDataLen = csz.value
    }
    p = cData + csz.value
  }

  const durationValue = (durationMs * 1_000_000) / timecodeScale

  // Case A: Duration element already exists -> patch value in-place (0 bytes size change!)
  if (durDataPos >= 0) {
    const out = new Uint8Array(header.subarray(0, infoEnd))
    if (durDataLen === 8) {
      const existing = new DataView(out.buffer, out.byteOffset + durDataPos, 8).getFloat64(0, false)
      if (Number.isFinite(existing) && existing > 0) {
        return null // Already has a valid positive duration
      }
      out.set(writeFloat64BE(durationValue), durDataPos)
    } else {
      const existing = new DataView(out.buffer, out.byteOffset + durDataPos, 4).getFloat32(0, false)
      if (Number.isFinite(existing) && existing > 0) {
        return null
      }
      out.set(writeFloat32BE(durationValue), durDataPos)
    }
    return { patchedPrefix: out, consumedLength: infoEnd }
  }

  // Case B: Inject new Duration element [0x44, 0x89, 0x88, ...float64] (11 bytes) at end of Info
  const durEl = new Uint8Array(11)
  durEl[0] = 0x44
  durEl[1] = 0x89
  durEl[2] = 0x88 // VINT size = 8
  durEl.set(writeFloat64BE(durationValue), 3)

  const newInfoBodyLen = infoSize.value + durEl.length
  let newInfoSizeWidth = infoSize.length
  let newInfoSizeBytes = encodeVintSize(newInfoBodyLen, newInfoSizeWidth)
  while (!newInfoSizeBytes && newInfoSizeWidth < 8) {
    newInfoSizeWidth++
    newInfoSizeBytes = encodeVintSize(newInfoBodyLen, newInfoSizeWidth)
  }
  if (!newInfoSizeBytes) return null

  const sizeDelta = durEl.length + (newInfoSizeWidth - infoSize.length)
  // If Segment has a known finite size (rare in MediaRecorder, common in tests), update it too
  let newSegSizeBytes: Uint8Array | null = null
  if (!segSize.isUnknown) {
    newSegSizeBytes = encodeVintSize(segSize.value + sizeDelta, segSize.length)
    if (!newSegSizeBytes) return null
  }

  const outLen = infoEnd + sizeDelta
  const out = new Uint8Array(outLen)
  let w = 0
  // Copy everything before Info size VINT
  out.set(header.subarray(0, infoSizePos), w)
  if (newSegSizeBytes) {
    out.set(newSegSizeBytes, segSizePos)
  }
  w = infoSizePos
  // Write updated Info size VINT
  out.set(newInfoSizeBytes, w)
  w += newInfoSizeBytes.length
  // Copy original Info payload
  out.set(header.subarray(infoDataStart, infoEnd), w)
  w += infoEnd - infoDataStart
  // Append Duration element
  out.set(durEl, w)

  return { patchedPrefix: out, consumedLength: infoEnd }
}

/**
 * Return a WebM Blob with a valid `Info.Duration` header (zero-copy for body beyond the header).
 */
export async function fixWebmDuration(blob: Blob, durationMs: number): Promise<Blob> {
  if (!blob || blob.size < 16 || !Number.isFinite(durationMs) || durationMs <= 0) {
    return blob
  }
  try {
    const headLen = Math.min(blob.size, HEADER_SCAN_BYTES)
    const headBuf = new Uint8Array(await blob.slice(0, headLen).arrayBuffer())
    const patched = patchWebmHeaderBytes(headBuf, durationMs)
    if (!patched) return blob
    return new Blob([patched.patchedPrefix as BlobPart, blob.slice(patched.consumedLength)], {
      type: blob.type || 'video/webm',
    })
  } catch {
    return blob
  }
}

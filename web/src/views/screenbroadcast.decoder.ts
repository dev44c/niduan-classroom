/**
 * 学生投屏「来源预览」— WebCodecs H.264 解码器封装
 * =================================================
 *
 * 服务端把学生投屏源(v3)的 H.264 Annex-B 帧经 admin WS 以 BCFR 二进制帧转发给
 * 教师 WebUI(见 server/routers/screenbroadcast.py::_forward_frame_to_preview)。
 * 这里负责:①解出 BCFR 帧;②用 WebCodecs VideoDecoder 解 H.264 → VideoFrame。
 *
 * - 源端 (_h264_stream_encoder.py) 产 Annex-B NALU,故解码器不带 description,
 *   由 SPS 内嵌参数起解(Annex-B 模式)。
 * - 必须从关键帧(IDR)起解:未配置前丢弃 P 帧,并回调催一帧 IDR。
 * - 解码出错(丢包/花屏)→ 重置解码器 + 催关键帧恢复。
 */

/** 解析 BCFR 明文帧(对应 frame_codec.pack_raw_frame)。失败返回 null。 */
export function unpackBcfrFrame(
  buf: ArrayBuffer,
): { header: any, payload: Uint8Array } | null {
  const u8 = new Uint8Array(buf)
  if (u8.length < 8) return null
  // magic "BCFR"
  if (u8[0] !== 0x42 || u8[1] !== 0x43 || u8[2] !== 0x46 || u8[3] !== 0x52) return null
  const headerLen = new DataView(buf).getUint32(4, false) // big-endian
  if (headerLen > 64 * 1024 || 8 + headerLen > u8.length) return null
  let header: any
  try {
    header = JSON.parse(new TextDecoder().decode(u8.subarray(8, 8 + headerLen)))
  } catch {
    return null
  }
  return { header, payload: u8.subarray(8 + headerLen) }
}

/**
 * 在 Annex-B 码流里找 SPS(NALU type 7),读 profile_idc/constraint/level_idc,
 * 拼成 WebCodecs 需要的 codec 串 avc1.PPCCLL。找不到返回 null(调用方回退默认)。
 */
function codecStringFromAnnexB(data: Uint8Array): string | null {
  const n = data.length
  let i = 0
  while (i + 4 < n) {
    if (data[i] === 0 && data[i + 1] === 0) {
      let start = -1
      if (data[i + 2] === 1) start = i + 3
      else if (data[i + 2] === 0 && data[i + 3] === 1) start = i + 4
      if (start >= 0 && start < n) {
        const nalType = data[start] & 0x1f
        if (nalType === 7) {
          // SPS: 紧随 NALU 头的 3 字节 = profile_idc / constraint_flags / level_idc
          if (start + 3 < n) {
            const hex = (v: number) => v.toString(16).padStart(2, '0')
            return `avc1.${hex(data[start + 1])}${hex(data[start + 2])}${hex(data[start + 3])}`
          }
          return null
        }
        i = start
        continue
      }
    }
    i++
  }
  return null
}

export class BroadcastPreviewDecoder {
  private decoder: any = null
  private configured = false
  private closed = false
  private askedKey = false
  private onFrame: (f: any) => void
  private onNeedKeyframe: () => void

  constructor(onFrame: (f: any) => void, onNeedKeyframe: () => void) {
    this.onFrame = onFrame
    this.onNeedKeyframe = onNeedKeyframe
  }

  static isSupported(): boolean {
    return typeof (window as any).VideoDecoder !== 'undefined'
      && typeof (window as any).EncodedVideoChunk !== 'undefined'
  }

  decode(header: any, payload: Uint8Array): void {
    if (this.closed) return
    const VD = (window as any).VideoDecoder
    const EVC = (window as any).EncodedVideoChunk
    if (!VD || !EVC) return
    const isKey = !!header.key

    if (!this.configured) {
      if (!isKey) {
        // 尚未起解且非关键帧 → 丢弃,催一帧 IDR(只催一次,避免刷屏)
        if (!this.askedKey) { this.askedKey = true; this.onNeedKeyframe() }
        return
      }
      const codec = header.codec === 'vp8'
        ? 'vp8'
        : (codecStringFromAnnexB(payload) || 'avc1.42E01F')
      try {
        this.decoder = new VD({
          output: (f: any) => {
            if (this.closed) { try { f.close() } catch { /* ignore */ } ; return }
            try { this.onFrame(f) } catch { try { f.close() } catch { /* ignore */ } }
          },
          error: () => this._reset(),
        })
        this.decoder.configure({ codec, optimizeForLatency: true })
        this.configured = true
        this.askedKey = false
      } catch {
        this._reset()
        return
      }
    }

    try {
      // timestamp 用严格递增的 seq(µs),保证解码器输出顺序,值本身不影响即时显示
      const chunk = new EVC({
        type: isKey ? 'key' : 'delta',
        timestamp: (Number(header.seq) || 0) * 1000,
        data: payload,
      })
      this.decoder.decode(chunk)
    } catch {
      this._reset()
    }
  }

  private _reset(): void {
    try { this.decoder?.close() } catch { /* ignore */ }
    this.decoder = null
    this.configured = false
    if (!this.closed) { this.askedKey = true; this.onNeedKeyframe() }
  }

  close(): void {
    this.closed = true
    try { this.decoder?.close() } catch { /* ignore */ }
    this.decoder = null
    this.configured = false
  }
}

/**
 * 屏幕广播 — WebCodecs H.264 编码器封装
 * =====================================
 *
 * 教师 WebUI 用 WebCodecs VideoEncoder 把屏幕采集的 VideoFrame 实时编为
 * H.264 NALU (Annex-B), 通过 WebSocket binary frame 发送给服务端。
 *
 * 设计要点:
 *  - 输入 VideoFrame 强制 resize 到 encoder 配置的 width/height (createImageBitmap)
 *  - 输出 chunk 走 copyTo(ArrayBuffer) 而非 toBlob, 零中转
 *  - Annex-B 输出 (start-code NALU) → 服务端透传 → 学生 PyAV 直接喂
 *  - keyframe-on-demand: requestKeyframe()
 *  - 失败/不支持时 throw, 调用方走 MJPEG 兜底
 */

export interface EncoderConfig {
  codec: 'h264' | 'vp8'
  width: number
  height: number
  framerate: number
  /** 目标码率, kbps */
  bitrateKbps: number
  /** 关键帧间隔 (秒), 默认 2s */
  keyframeIntervalSec?: number
  /** 硬件加速偏好: 'prefer-hardware' | 'prefer-software' | 'no-preference' */
  hardwarePref?: HardwarePreference
}

type HardwarePreference = 'prefer-hardware' | 'prefer-software' | 'no-preference'

export interface EncodedFrame {
  payload: Uint8Array
  key: boolean
  timestamp: number
  width: number
  height: number
  codec: 'h264' | 'vp8'
}

// H.264 profile 前缀 (profile_idc + constraint_set flags); 末尾的 level_idc 必须按
// 分辨率/帧率动态计算 —— 不能写死。
// ⚠ 历史 bug: 旧实现固定 'avc1.xxxx1F' (level 3.1, MaxFS=3600 宏块 ≈ 1280×720),
// 于是 1920×1080 (8160 宏块) 被 VideoEncoder.isConfigSupported 直接判 false —— 软硬件
// 一律失败,跟有没有硬件编码器无关 —— 导致 1080p 永远报"不支持硬件 H.264"。
const H264_PROFILE_PREFIX = ['42E0', '4D40', '6400']  // baseline / main / high (兼容性优先在前)

// H.264 level 表: [MaxFS(宏块), MaxMBPS(宏块/秒), level_idc(hex)], 升序。摘自 H.264 spec Table A-1。
const H264_LEVELS: Array<[number, number, string]> = [
  [1620,    40500, '1e'],  // 3.0
  [3600,   108000, '1f'],  // 3.1  (≈1280×720@30)
  [5120,   216000, '20'],  // 3.2  (≈1280×720@60)
  [8192,   245760, '28'],  // 4.0  (≈1920×1080@30)
  [8192,   245760, '29'],  // 4.1
  [8704,   522240, '2a'],  // 4.2  (≈1920×1080@60)
  [22080,  589824, '32'],  // 5.0
  [36864,  983040, '33'],  // 5.1
  [36864, 2073600, '34'],  // 5.2  (≈4K@60)
]

/** 按分辨率 + 帧率挑出满足 H.264 level 限制的最小 level_idc(hex)。 */
function h264LevelHex(width: number, height: number, framerate: number): string {
  const fs = Math.ceil(width / 16) * Math.ceil(height / 16)        // 帧尺寸 (宏块数)
  const mbps = fs * Math.max(1, framerate)                         // 宏块/秒
  for (const [maxFs, maxMbps, lvl] of H264_LEVELS) {
    if (fs <= maxFs && mbps <= maxMbps) return lvl
  }
  return '34'  // 超 5.2 也兜底到 5.2, 让浏览器自行定夺
}

const CODEC_STRINGS: Record<'h264' | 'vp8', string[]> = {
  h264: [],   // 不再写死: H.264 候选由 h264LevelHex 动态生成 (见 isEncoderConfigSupported)
  vp8: ['vp8'],
}

export async function isEncoderConfigSupported(cfg: EncoderConfig): Promise<string | null> {
  if (typeof (window as any).VideoEncoder === 'undefined') return null
  const candidates = cfg.codec === 'h264'
    ? H264_PROFILE_PREFIX.map((p) => `avc1.${p}${h264LevelHex(cfg.width, cfg.height, cfg.framerate)}`)
    : (CODEC_STRINGS[cfg.codec] || [])
  for (const codecStr of candidates) {
    try {
      const support = await (window as any).VideoEncoder.isConfigSupported({
        codec: codecStr,
        width: cfg.width,
        height: cfg.height,
        bitrate: cfg.bitrateKbps * 1000,
        framerate: cfg.framerate,
        hardwareAcceleration: cfg.hardwarePref || 'no-preference',
        avc: cfg.codec === 'h264' ? { format: 'annexb' } : undefined,
      })
      if (support && support.supported) {
        return codecStr
      }
    } catch { /* 继续试下一个候选 */ }
  }
  return null
}

export class WebCodecsEncoder {
  private encoder: any = null
  private codecStr = ''
  private cfg: EncoderConfig
  private onEncoded: (frame: EncodedFrame) => void
  private onError: (err: Error) => void
  private framesSinceKey = 0
  private closed = false

  constructor(
    cfg: EncoderConfig,
    onEncoded: (frame: EncodedFrame) => void,
    onError: (err: Error) => void,
  ) {
    this.cfg = cfg
    this.onEncoded = onEncoded
    this.onError = onError
  }

  async init(): Promise<void> {
    const codecStr = await isEncoderConfigSupported(this.cfg)
    if (!codecStr) {
      throw new Error(`VideoEncoder unsupported for codec=${this.cfg.codec} ${this.cfg.width}x${this.cfg.height}`)
    }
    this.codecStr = codecStr
    const VE = (window as any).VideoEncoder
    this.encoder = new VE({
      output: (chunk: any) => {
        if (this.closed) return
        try {
          const buf = new ArrayBuffer(chunk.byteLength)
          chunk.copyTo(buf)
          const payload = new Uint8Array(buf)
          const isKey = chunk.type === 'key'
          this.onEncoded({
            payload,
            key: isKey,
            timestamp: chunk.timestamp,
            width: this.cfg.width,
            height: this.cfg.height,
            codec: this.cfg.codec,
          })
        } catch (e) {
          this.onError(e instanceof Error ? e : new Error(String(e)))
        }
      },
      error: (e: Error) => this.onError(e),
    })
    this.encoder.configure({
      codec: codecStr,
      width: this.cfg.width,
      height: this.cfg.height,
      bitrate: this.cfg.bitrateKbps * 1000,
      framerate: this.cfg.framerate,
      hardwareAcceleration: this.cfg.hardwarePref || 'no-preference',
      avc: this.cfg.codec === 'h264' ? { format: 'annexb' } : undefined,
      latencyMode: 'realtime',
    })
  }

  get codecString(): string { return this.codecStr }

  /** 强制下一帧为关键帧。 */
  requestKeyframe() {
    this.framesSinceKey = Number.MAX_SAFE_INTEGER
  }

  /**
   * 把一帧 VideoFrame 喂给编码器。
   * - 自动 resize 到 encoder 配置的 width/height
   * - 自动按 keyframeIntervalSec 插关键帧
   * - 调用方负责 frame.close() (我们内部新建的 sizedFrame 自己 close)
   */
  async encode(frame: any): Promise<void> {
    if (this.closed || !this.encoder) return
    const targetW = this.cfg.width
    const targetH = this.cfg.height
    const srcW = frame.displayWidth || frame.codedWidth
    const srcH = frame.displayHeight || frame.codedHeight

    let sizedFrame: any = frame
    let createdSized = false
    if (srcW !== targetW || srcH !== targetH) {
      try {
        const bitmap = await createImageBitmap(frame, 0, 0, srcW, srcH, {
          resizeWidth: targetW,
          resizeHeight: targetH,
          resizeQuality: 'medium',
        })
        const VF = (window as any).VideoFrame
        sizedFrame = new VF(bitmap, { timestamp: frame.timestamp })
        bitmap.close()
        createdSized = true
      } catch (e) {
        // 抓帧 resize 失败, 直接丢这一帧
        return
      }
    }

    const keyIntervalFrames =
      Math.max(1, Math.round((this.cfg.keyframeIntervalSec || 2) * this.cfg.framerate))
    const isKey = this.framesSinceKey >= keyIntervalFrames
    this.framesSinceKey = isKey ? 1 : this.framesSinceKey + 1
    try {
      this.encoder.encode(sizedFrame, { keyFrame: isKey })
    } catch (e) {
      this.onError(e instanceof Error ? e : new Error(String(e)))
    } finally {
      if (createdSized) {
        try { sizedFrame.close() } catch { /* ignore */ }
      }
    }
  }

  async flush(): Promise<void> {
    if (this.encoder && !this.closed) {
      try { await this.encoder.flush() } catch { /* ignore */ }
    }
  }

  close() {
    this.closed = true
    if (this.encoder) {
      try { this.encoder.close() } catch { /* ignore */ }
      this.encoder = null
    }
  }
}

/**
 * 把已编码的 NALU 打包成 BCFR 二进制 WS 帧 (对应服务端 frame_codec.unpack_raw_frame)。
 *
 * 布局:
 *   "BCFR"(4) | header_len(4 BE) | header_json | payload
 */
export function packBcfrFrame(header: object, payload: Uint8Array): ArrayBuffer {
  const headerBytes = new TextEncoder().encode(JSON.stringify(header))
  const total = 4 + 4 + headerBytes.byteLength + payload.byteLength
  const buf = new ArrayBuffer(total)
  const view = new DataView(buf)
  const u8 = new Uint8Array(buf)
  // magic "BCFR"
  u8[0] = 0x42; u8[1] = 0x43; u8[2] = 0x46; u8[3] = 0x52
  view.setUint32(4, headerBytes.byteLength, false)
  u8.set(headerBytes, 8)
  u8.set(payload, 8 + headerBytes.byteLength)
  return buf
}

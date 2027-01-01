// Minimal QR code generator (no external deps).
// - Supports byte mode (UTF-8) for typical URLs like /rollcall/join?code=...
// - Produces SVG data URLs for <img :src="..."> rendering.

export type QrEcLevel = 'L' | 'M' | 'Q' | 'H'

// Public API: generate an SVG data URL.
export function qrSvgDataUrl(
  text: string,
  opts?: { size?: number; margin?: number; ecLevel?: QrEcLevel }
): string {
  const payload = String(text || '')
  if (!payload) {
    return ''
  }
  const size = Math.max(80, Math.floor(opts?.size ?? 220))
  const margin = Math.max(0, Math.floor(opts?.margin ?? 2))
  const ecLevel = (opts?.ecLevel ?? 'M') as QrEcLevel

  const qr = new QRCode(0, ecLevel)
  qr.addData(payload)
  qr.make()

  const count = qr.getModuleCount()
  const total = count + margin * 2
  const svg = buildSvg(qr, total, margin, size)
  // Keep svg compact, but preserve unicode via encodeURIComponent.
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`
}

function buildSvg(qr: QRCode, total: number, margin: number, size: number): string {
  const n = qr.getModuleCount()
  let out = ''
  out += `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 ${total} ${total}" shape-rendering="crispEdges">`
  out += `<rect width="100%" height="100%" fill="#fff"/>`
  out += `<g fill="#000">`
  for (let r = 0; r < n; r++) {
    for (let c = 0; c < n; c++) {
      if (!qr.isDark(r, c)) continue
      out += `<rect x="${c + margin}" y="${r + margin}" width="1" height="1"/>`
    }
  }
  out += `</g></svg>`
  return out
}

// ===== QR implementation below =====

const MODE_8BIT_BYTE = 4

const EC_LEVEL_ORDER: Record<QrEcLevel, number> = { L: 0, M: 1, Q: 2, H: 3 }
const EC_LEVEL_BITS: Record<QrEcLevel, number> = { L: 1, M: 0, Q: 3, H: 2 }

const MASK_PATTERNS = {
  PATTERN000: 0,
  PATTERN001: 1,
  PATTERN010: 2,
  PATTERN011: 3,
  PATTERN100: 4,
  PATTERN101: 5,
  PATTERN110: 6,
  PATTERN111: 7
} as const

type Module = boolean | null

class QRCode {
  private typeNumber: number
  private errorCorrectLevel: QrEcLevel
  private modules: Module[][] = []
  private moduleCount = 0
  private dataCache: number[] | null = null
  private dataList: QR8BitByte[] = []

  constructor(typeNumber: number, errorCorrectLevel: QrEcLevel) {
    this.typeNumber = typeNumber
    this.errorCorrectLevel = errorCorrectLevel
  }

  addData(data: string): void {
    this.dataList.push(new QR8BitByte(data))
    this.dataCache = null
  }

  isDark(row: number, col: number): boolean {
    if (row < 0 || this.moduleCount <= row || col < 0 || this.moduleCount <= col) return false
    return !!this.modules[row]?.[col]
  }

  getModuleCount(): number {
    return this.moduleCount
  }

  make(): void {
    if (this.typeNumber < 1) {
      // auto select minimal version
      for (let t = 1; t <= 40; t++) {
        try {
          this.typeNumber = t
          this.makeImpl(false, this.getBestMaskPattern())
          return
        } catch {
          // try next
        }
      }
      throw new Error('QR too large')
    }
    this.makeImpl(false, this.getBestMaskPattern())
  }

  private makeImpl(test: boolean, maskPattern: number): void {
    this.moduleCount = this.typeNumber * 4 + 17
    this.modules = new Array(this.moduleCount)
    for (let r = 0; r < this.moduleCount; r++) {
      this.modules[r] = new Array(this.moduleCount).fill(null)
    }

    this.setupPositionProbePattern(0, 0)
    this.setupPositionProbePattern(this.moduleCount - 7, 0)
    this.setupPositionProbePattern(0, this.moduleCount - 7)
    this.setupPositionAdjustPattern()
    this.setupTimingPattern()
    this.setupTypeInfo(test, maskPattern)
    if (this.typeNumber >= 7) {
      this.setupTypeNumber(test)
    }

    if (this.dataCache === null) {
      this.dataCache = QRCode.createData(this.typeNumber, this.errorCorrectLevel, this.dataList)
    }
    this.mapData(this.dataCache, maskPattern)
  }

  private setupPositionProbePattern(row: number, col: number): void {
    for (let r = -1; r <= 7; r++) {
      if (row + r <= -1 || this.moduleCount <= row + r) continue
      for (let c = -1; c <= 7; c++) {
        if (col + c <= -1 || this.moduleCount <= col + c) continue
        const isBorder = r === -1 || r === 7 || c === -1 || c === 7
        const isInner = (0 <= r && r <= 6 && (c === 0 || c === 6)) || (0 <= c && c <= 6 && (r === 0 || r === 6))
        const isCenter = 2 <= r && r <= 4 && 2 <= c && c <= 4
        this.modules[row + r][col + c] = isBorder || isInner || isCenter
      }
    }
  }

  private getBestMaskPattern(): number {
    let minLostPoint = Infinity
    let bestPattern = 0
    for (let p = 0; p < 8; p++) {
      this.makeImpl(true, p)
      const lostPoint = QRUtil.getLostPoint(this)
      if (lostPoint < minLostPoint) {
        minLostPoint = lostPoint
        bestPattern = p
      }
    }
    return bestPattern
  }

  private setupTimingPattern(): void {
    for (let i = 8; i < this.moduleCount - 8; i++) {
      if (this.modules[i][6] !== null) continue
      this.modules[i][6] = i % 2 === 0
      if (this.modules[6][i] !== null) continue
      this.modules[6][i] = i % 2 === 0
    }
  }

  private setupPositionAdjustPattern(): void {
    const pos = QRUtil.getPatternPosition(this.typeNumber)
    for (let i = 0; i < pos.length; i++) {
      for (let j = 0; j < pos.length; j++) {
        const row = pos[i]
        const col = pos[j]
        if (this.modules[row][col] !== null) continue
        for (let r = -2; r <= 2; r++) {
          for (let c = -2; c <= 2; c++) {
            this.modules[row + r][col + c] =
              r === -2 || r === 2 || c === -2 || c === 2 || (r === 0 && c === 0)
          }
        }
      }
    }
  }

  private setupTypeNumber(test: boolean): void {
    const bits = QRUtil.getBCHTypeNumber(this.typeNumber)
    for (let i = 0; i < 18; i++) {
      const mod = !test && ((bits >> i) & 1) === 1
      this.modules[Math.floor(i / 3)][(i % 3) + this.moduleCount - 8 - 3] = mod
      this.modules[(i % 3) + this.moduleCount - 8 - 3][Math.floor(i / 3)] = mod
    }
  }

  private setupTypeInfo(test: boolean, maskPattern: number): void {
    const data = (EC_LEVEL_BITS[this.errorCorrectLevel] << 3) | maskPattern
    const bits = QRUtil.getBCHTypeInfo(data)

    // vertical
    for (let i = 0; i < 15; i++) {
      const mod = !test && ((bits >> i) & 1) === 1
      if (i < 6) this.modules[i][8] = mod
      else if (i < 8) this.modules[i + 1][8] = mod
      else this.modules[this.moduleCount - 15 + i][8] = mod
    }

    // horizontal
    for (let i = 0; i < 15; i++) {
      const mod = !test && ((bits >> i) & 1) === 1
      if (i < 8) this.modules[8][this.moduleCount - i - 1] = mod
      else if (i < 9) this.modules[8][15 - i - 1 + 1] = mod
      else this.modules[8][15 - i - 1] = mod
    }

    // fixed module
    this.modules[this.moduleCount - 8][8] = !test
  }

  private mapData(data: number[], maskPattern: number): void {
    let inc = -1
    let row = this.moduleCount - 1
    let bitIndex = 7
    let byteIndex = 0

    for (let col = this.moduleCount - 1; col > 0; col -= 2) {
      if (col === 6) col--
      while (true) {
        for (let c = 0; c < 2; c++) {
          if (this.modules[row][col - c] !== null) continue
          let dark = false
          if (byteIndex < data.length) {
            dark = ((data[byteIndex] >>> bitIndex) & 1) === 1
          }
          const mask = QRUtil.getMask(maskPattern, row, col - c)
          this.modules[row][col - c] = mask ? !dark : dark

          bitIndex--
          if (bitIndex === -1) {
            byteIndex++
            bitIndex = 7
          }
        }
        row += inc
        if (row < 0 || this.moduleCount <= row) {
          row -= inc
          inc = -inc
          break
        }
      }
    }
  }

  private static createData(typeNumber: number, errorCorrectLevel: QrEcLevel, dataList: QR8BitByte[]): number[] {
    const rsBlocks = QRRSBlock.getRSBlocks(typeNumber, errorCorrectLevel)
    const buffer = new QRBitBuffer()

    for (const data of dataList) {
      buffer.put(data.getMode(), 4)
      buffer.put(data.getLength(), QRUtil.getLengthInBits(data.getMode(), typeNumber))
      data.write(buffer)
    }

    // terminator
    const totalDataCount = rsBlocks.reduce((sum, b) => sum + b.dataCount, 0)
    if (buffer.getLengthInBits() > totalDataCount * 8) {
      throw new Error('code length overflow')
    }
    if (buffer.getLengthInBits() + 4 <= totalDataCount * 8) {
      buffer.put(0, 4)
    }

    // pad to byte
    while (buffer.getLengthInBits() % 8 !== 0) buffer.putBit(false)

    // pad bytes
    const pad0 = 0xec
    const pad1 = 0x11
    while (buffer.getLengthInBits() < totalDataCount * 8) {
      buffer.put(pad0, 8)
      if (buffer.getLengthInBits() >= totalDataCount * 8) break
      buffer.put(pad1, 8)
    }

    return QRCode.createBytes(buffer, rsBlocks)
  }

  private static createBytes(buffer: QRBitBuffer, rsBlocks: QRRSBlock[]): number[] {
    let offset = 0

    let maxDcCount = 0
    let maxEcCount = 0

    const dcdata: number[][] = new Array(rsBlocks.length)
    const ecdata: number[][] = new Array(rsBlocks.length)

    for (let r = 0; r < rsBlocks.length; r++) {
      const dcCount = rsBlocks[r].dataCount
      const ecCount = rsBlocks[r].totalCount - dcCount
      maxDcCount = Math.max(maxDcCount, dcCount)
      maxEcCount = Math.max(maxEcCount, ecCount)

      dcdata[r] = new Array(dcCount)
      for (let i = 0; i < dcdata[r].length; i++) {
        dcdata[r][i] = 0xff & buffer.getBuffer()[i + offset]
      }
      offset += dcCount

      const rsPoly = QRUtil.getErrorCorrectPolynomial(ecCount)
      const rawPoly = new QRPolynomial(dcdata[r], rsPoly.getLength() - 1)
      const modPoly = rawPoly.mod(rsPoly)

      ecdata[r] = new Array(rsPoly.getLength() - 1)
      for (let i = 0; i < ecdata[r].length; i++) {
        const modIndex = i + modPoly.getLength() - ecdata[r].length
        ecdata[r][i] = modIndex >= 0 ? modPoly.getAt(modIndex) : 0
      }
    }

    const totalCodeCount = rsBlocks.reduce((sum, b) => sum + b.totalCount, 0)
    const data: number[] = new Array(totalCodeCount)
    let idx = 0

    for (let i = 0; i < maxDcCount; i++) {
      for (let r = 0; r < rsBlocks.length; r++) {
        if (i < dcdata[r].length) data[idx++] = dcdata[r][i]
      }
    }
    for (let i = 0; i < maxEcCount; i++) {
      for (let r = 0; r < rsBlocks.length; r++) {
        if (i < ecdata[r].length) data[idx++] = ecdata[r][i]
      }
    }

    return data
  }
}

class QR8BitByte {
  private dataBytes: Uint8Array
  constructor(data: string) {
    this.dataBytes = new TextEncoder().encode(String(data || ''))
  }
  getMode(): number {
    return MODE_8BIT_BYTE
  }
  getLength(): number {
    return this.dataBytes.length
  }
  write(buffer: QRBitBuffer): void {
    for (let i = 0; i < this.dataBytes.length; i++) {
      buffer.put(this.dataBytes[i], 8)
    }
  }
}

class QRBitBuffer {
  private buffer: number[] = []
  private length = 0

  getBuffer(): number[] {
    return this.buffer
  }

  getLengthInBits(): number {
    return this.length
  }

  put(num: number, length: number): void {
    for (let i = 0; i < length; i++) {
      this.putBit(((num >>> (length - i - 1)) & 1) === 1)
    }
  }

  putBit(bit: boolean): void {
    const bufIndex = Math.floor(this.length / 8)
    if (this.buffer.length <= bufIndex) {
      this.buffer.push(0)
    }
    if (bit) {
      this.buffer[bufIndex] |= 0x80 >>> this.length % 8
    }
    this.length++
  }
}

class QRRSBlock {
  totalCount: number
  dataCount: number
  constructor(totalCount: number, dataCount: number) {
    this.totalCount = totalCount
    this.dataCount = dataCount
  }

  static getRSBlocks(typeNumber: number, ecLevel: QrEcLevel): QRRSBlock[] {
    const ecIndex = EC_LEVEL_ORDER[ecLevel]
    const rsBlock = RS_BLOCK_TABLE[(typeNumber - 1) * 4 + ecIndex]
    if (!rsBlock) {
      throw new Error('bad rs block')
    }
    const list: QRRSBlock[] = []
    for (let i = 0; i < rsBlock.length; i += 3) {
      const count = rsBlock[i]
      const totalCount = rsBlock[i + 1]
      const dataCount = rsBlock[i + 2]
      for (let j = 0; j < count; j++) {
        list.push(new QRRSBlock(totalCount, dataCount))
      }
    }
    return list
  }
}

class QRUtil {
  static getBCHTypeInfo(data: number): number {
    let d = data << 10
    while (QRUtil.getBCHDigit(d) - QRUtil.getBCHDigit(G15) >= 0) {
      d ^= G15 << (QRUtil.getBCHDigit(d) - QRUtil.getBCHDigit(G15))
    }
    return ((data << 10) | d) ^ G15_MASK
  }

  static getBCHTypeNumber(data: number): number {
    let d = data << 12
    while (QRUtil.getBCHDigit(d) - QRUtil.getBCHDigit(G18) >= 0) {
      d ^= G18 << (QRUtil.getBCHDigit(d) - QRUtil.getBCHDigit(G18))
    }
    return (data << 12) | d
  }

  static getBCHDigit(data: number): number {
    let digit = 0
    while (data !== 0) {
      digit++
      data >>>= 1
    }
    return digit
  }

  static getPatternPosition(typeNumber: number): number[] {
    return PATTERN_POSITION_TABLE[typeNumber - 1] || []
  }

  static getMask(maskPattern: number, i: number, j: number): boolean {
    switch (maskPattern) {
      case MASK_PATTERNS.PATTERN000:
        return (i + j) % 2 === 0
      case MASK_PATTERNS.PATTERN001:
        return i % 2 === 0
      case MASK_PATTERNS.PATTERN010:
        return j % 3 === 0
      case MASK_PATTERNS.PATTERN011:
        return (i + j) % 3 === 0
      case MASK_PATTERNS.PATTERN100:
        return (Math.floor(i / 2) + Math.floor(j / 3)) % 2 === 0
      case MASK_PATTERNS.PATTERN101:
        return ((i * j) % 2) + ((i * j) % 3) === 0
      case MASK_PATTERNS.PATTERN110:
        return (((i * j) % 2) + ((i * j) % 3)) % 2 === 0
      case MASK_PATTERNS.PATTERN111:
        return (((i + j) % 2) + ((i * j) % 3)) % 2 === 0
      default:
        return false
    }
  }

  static getErrorCorrectPolynomial(errorCorrectLength: number): QRPolynomial {
    let a = new QRPolynomial([1], 0)
    for (let i = 0; i < errorCorrectLength; i++) {
      a = a.multiply(new QRPolynomial([1, QRMath.gexp(i)], 0))
    }
    return a
  }

  static getLengthInBits(mode: number, typeNumber: number): number {
    if (1 <= typeNumber && typeNumber < 10) {
      switch (mode) {
        case MODE_8BIT_BYTE:
          return 8
        default:
          return 8
      }
    } else if (typeNumber < 27) {
      switch (mode) {
        case MODE_8BIT_BYTE:
          return 16
        default:
          return 16
      }
    } else {
      switch (mode) {
        case MODE_8BIT_BYTE:
          return 16
        default:
          return 16
      }
    }
  }

  static getLostPoint(qrCode: QRCode): number {
    const moduleCount = qrCode.getModuleCount()
    let lostPoint = 0

    // level 1
    for (let row = 0; row < moduleCount; row++) {
      for (let col = 0; col < moduleCount; col++) {
        let sameCount = 0
        const dark = qrCode.isDark(row, col)
        for (let r = -1; r <= 1; r++) {
          if (row + r < 0 || moduleCount <= row + r) continue
          for (let c = -1; c <= 1; c++) {
            if (col + c < 0 || moduleCount <= col + c) continue
            if (r === 0 && c === 0) continue
            if (dark === qrCode.isDark(row + r, col + c)) sameCount++
          }
        }
        if (sameCount > 5) lostPoint += 3 + sameCount - 5
      }
    }

    // level 2
    for (let row = 0; row < moduleCount - 1; row++) {
      for (let col = 0; col < moduleCount - 1; col++) {
        let count = 0
        if (qrCode.isDark(row, col)) count++
        if (qrCode.isDark(row + 1, col)) count++
        if (qrCode.isDark(row, col + 1)) count++
        if (qrCode.isDark(row + 1, col + 1)) count++
        if (count === 0 || count === 4) lostPoint += 3
      }
    }

    // level 3
    for (let row = 0; row < moduleCount; row++) {
      for (let col = 0; col < moduleCount - 6; col++) {
        if (
          qrCode.isDark(row, col) &&
          !qrCode.isDark(row, col + 1) &&
          qrCode.isDark(row, col + 2) &&
          qrCode.isDark(row, col + 3) &&
          qrCode.isDark(row, col + 4) &&
          !qrCode.isDark(row, col + 5) &&
          qrCode.isDark(row, col + 6)
        ) {
          lostPoint += 40
        }
      }
    }
    for (let col = 0; col < moduleCount; col++) {
      for (let row = 0; row < moduleCount - 6; row++) {
        if (
          qrCode.isDark(row, col) &&
          !qrCode.isDark(row + 1, col) &&
          qrCode.isDark(row + 2, col) &&
          qrCode.isDark(row + 3, col) &&
          qrCode.isDark(row + 4, col) &&
          !qrCode.isDark(row + 5, col) &&
          qrCode.isDark(row + 6, col)
        ) {
          lostPoint += 40
        }
      }
    }

    // level 4
    let darkCount = 0
    for (let col = 0; col < moduleCount; col++) {
      for (let row = 0; row < moduleCount; row++) {
        if (qrCode.isDark(row, col)) darkCount++
      }
    }
    const ratio = Math.abs((100 * darkCount) / moduleCount / moduleCount - 50) / 5
    lostPoint += ratio * 10

    return lostPoint
  }
}

class QRMath {
  private static EXP_TABLE: number[] = new Array(256)
  private static LOG_TABLE: number[] = new Array(256)

  static init(): void {
    for (let i = 0; i < 8; i++) QRMath.EXP_TABLE[i] = 1 << i
    for (let i = 8; i < 256; i++) {
      QRMath.EXP_TABLE[i] =
        QRMath.EXP_TABLE[i - 4] ^
        QRMath.EXP_TABLE[i - 5] ^
        QRMath.EXP_TABLE[i - 6] ^
        QRMath.EXP_TABLE[i - 8]
    }
    for (let i = 0; i < 255; i++) {
      QRMath.LOG_TABLE[QRMath.EXP_TABLE[i]] = i
    }
  }

  static glog(n: number): number {
    if (n < 1) throw new Error('glog')
    return QRMath.LOG_TABLE[n]
  }

  static gexp(n: number): number {
    let nn = n
    while (nn < 0) nn += 255
    while (nn >= 256) nn -= 255
    return QRMath.EXP_TABLE[nn]
  }
}

class QRPolynomial {
  private num: number[]
  constructor(num: number[], shift: number) {
    let offset = 0
    while (offset < num.length && num[offset] === 0) offset++
    this.num = new Array(num.length - offset + shift)
    for (let i = 0; i < num.length - offset; i++) {
      this.num[i] = num[i + offset]
    }
  }

  getAt(index: number): number {
    return this.num[index]
  }

  getLength(): number {
    return this.num.length
  }

  multiply(e: QRPolynomial): QRPolynomial {
    const num: number[] = new Array(this.getLength() + e.getLength() - 1).fill(0)
    for (let i = 0; i < this.getLength(); i++) {
      for (let j = 0; j < e.getLength(); j++) {
        num[i + j] ^= QRMath.gexp(QRMath.glog(this.getAt(i)) + QRMath.glog(e.getAt(j)))
      }
    }
    return new QRPolynomial(num, 0)
  }

  mod(e: QRPolynomial): QRPolynomial {
    if (this.getLength() - e.getLength() < 0) return this

    const ratio = QRMath.glog(this.getAt(0)) - QRMath.glog(e.getAt(0))
    const num: number[] = new Array(this.getLength())
    for (let i = 0; i < this.getLength(); i++) num[i] = this.getAt(i)
    for (let i = 0; i < e.getLength(); i++) {
      num[i] ^= QRMath.gexp(QRMath.glog(e.getAt(i)) + ratio)
    }
    return new QRPolynomial(num, 0).mod(e)
  }
}

// Init gf(256) tables once.
QRMath.init()

const G15 = 0x0537
const G18 = 0x1f25
const G15_MASK = 0x5412

// Pattern positions per version.
const PATTERN_POSITION_TABLE: number[][] = [
  [],
  [6, 18],
  [6, 22],
  [6, 26],
  [6, 30],
  [6, 34],
  [6, 22, 38],
  [6, 24, 42],
  [6, 26, 46],
  [6, 28, 50],
  [6, 30, 54],
  [6, 32, 58],
  [6, 34, 62],
  [6, 26, 46, 66],
  [6, 26, 48, 70],
  [6, 26, 50, 74],
  [6, 30, 54, 78],
  [6, 30, 56, 82],
  [6, 30, 58, 86],
  [6, 34, 62, 90],
  [6, 28, 50, 72, 94],
  [6, 26, 50, 74, 98],
  [6, 30, 54, 78, 102],
  [6, 28, 54, 80, 106],
  [6, 32, 58, 84, 110],
  [6, 30, 58, 86, 114],
  [6, 34, 62, 90, 118],
  [6, 26, 50, 74, 98, 122],
  [6, 30, 54, 78, 102, 126],
  [6, 26, 52, 78, 104, 130],
  [6, 30, 56, 82, 108, 134],
  [6, 34, 60, 86, 112, 138],
  [6, 30, 58, 86, 114, 142],
  [6, 34, 62, 90, 118, 146],
  [6, 30, 54, 78, 102, 126, 150],
  [6, 24, 50, 76, 102, 128, 154],
  [6, 28, 54, 80, 106, 132, 158],
  [6, 32, 58, 84, 110, 136, 162],
  [6, 26, 54, 82, 110, 138, 166],
  [6, 30, 58, 86, 114, 142, 170]
]

// RS block table in order [L, M, Q, H] per version (1..40).
// Each entry is [count, totalCount, dataCount, ...] groups.
const RS_BLOCK_TABLE: number[][] = [
  // 1
  [1, 26, 19],
  [1, 26, 16],
  [1, 26, 13],
  [1, 26, 9],
  // 2
  [1, 44, 34],
  [1, 44, 28],
  [1, 44, 22],
  [1, 44, 16],
  // 3
  [1, 70, 55],
  [1, 70, 44],
  [2, 35, 17],
  [2, 35, 13],
  // 4
  [1, 100, 80],
  [2, 50, 32],
  [2, 50, 24],
  [4, 25, 9],
  // 5
  [1, 134, 108],
  [2, 67, 43],
  [2, 33, 15, 2, 34, 16],
  [2, 33, 11, 2, 34, 12],
  // 6
  [2, 86, 68],
  [4, 43, 27],
  [4, 43, 19],
  [4, 43, 15],
  // 7
  [2, 98, 78],
  [4, 49, 31],
  [2, 32, 14, 4, 33, 15],
  [4, 39, 13, 1, 40, 14],
  // 8
  [2, 121, 97],
  [2, 60, 38, 2, 61, 39],
  [4, 40, 18, 2, 41, 19],
  [4, 40, 14, 2, 41, 15],
  // 9
  [2, 146, 116],
  [3, 58, 36, 2, 59, 37],
  [4, 36, 16, 4, 37, 17],
  [4, 36, 12, 4, 37, 13],
  // 10
  [2, 86, 68, 2, 87, 69],
  [4, 69, 43, 1, 70, 44],
  [6, 43, 19, 2, 44, 20],
  [6, 43, 15, 2, 44, 16],
  // 11
  [4, 101, 81],
  [1, 80, 50, 4, 81, 51],
  [4, 50, 22, 4, 51, 23],
  [3, 36, 12, 8, 37, 13],
  // 12
  [2, 116, 92, 2, 117, 93],
  [6, 58, 36, 2, 59, 37],
  [4, 46, 20, 6, 47, 21],
  [7, 42, 14, 4, 43, 15],
  // 13
  [4, 133, 107],
  [8, 59, 37, 1, 60, 38],
  [8, 44, 20, 4, 45, 21],
  [12, 33, 11, 4, 34, 12],
  // 14
  [3, 145, 115, 1, 146, 116],
  [4, 64, 40, 5, 65, 41],
  [11, 36, 16, 5, 37, 17],
  [11, 36, 12, 5, 37, 13],
  // 15
  [5, 109, 87, 1, 110, 88],
  [5, 65, 41, 5, 66, 42],
  [5, 54, 24, 7, 55, 25],
  [11, 36, 12, 7, 37, 13],
  // 16
  [5, 122, 98, 1, 123, 99],
  [7, 73, 45, 3, 74, 46],
  [15, 43, 19, 2, 44, 20],
  [3, 45, 15, 13, 46, 16],
  // 17
  [1, 135, 107, 5, 136, 108],
  [10, 74, 46, 1, 75, 47],
  [1, 50, 22, 15, 51, 23],
  [2, 42, 14, 17, 43, 15],
  // 18
  [5, 150, 120, 1, 151, 121],
  [9, 69, 43, 4, 70, 44],
  [17, 50, 22, 1, 51, 23],
  [2, 42, 14, 19, 43, 15],
  // 19
  [3, 141, 113, 4, 142, 114],
  [3, 70, 44, 11, 71, 45],
  [17, 47, 21, 4, 48, 22],
  [9, 39, 13, 16, 40, 14],
  // 20
  [3, 135, 107, 5, 136, 108],
  [3, 67, 41, 13, 68, 42],
  [15, 54, 24, 5, 55, 25],
  [15, 43, 15, 10, 44, 16],
  // 21
  [4, 144, 116, 4, 145, 117],
  [17, 68, 42],
  [17, 50, 22, 6, 51, 23],
  [19, 46, 16, 6, 47, 17],
  // 22
  [2, 139, 111, 7, 140, 112],
  [17, 74, 46],
  [7, 54, 24, 16, 55, 25],
  [34, 37, 13],
  // 23
  [4, 151, 121, 5, 152, 122],
  [4, 75, 47, 14, 76, 48],
  [11, 54, 24, 14, 55, 25],
  [16, 45, 15, 14, 46, 16],
  // 24
  [6, 147, 117, 4, 148, 118],
  [6, 73, 45, 14, 74, 46],
  [11, 54, 24, 16, 55, 25],
  [30, 46, 16, 2, 47, 17],
  // 25
  [8, 132, 106, 4, 133, 107],
  [8, 75, 47, 13, 76, 48],
  [7, 54, 24, 22, 55, 25],
  [22, 45, 15, 13, 46, 16],
  // 26
  [10, 142, 114, 2, 143, 115],
  [19, 74, 46, 4, 75, 47],
  [28, 50, 22, 6, 51, 23],
  [33, 46, 16, 4, 47, 17],
  // 27
  [8, 152, 122, 4, 153, 123],
  [22, 73, 45, 3, 74, 46],
  [8, 53, 23, 26, 54, 24],
  [12, 45, 15, 28, 46, 16],
  // 28
  [3, 147, 117, 10, 148, 118],
  [3, 73, 45, 23, 74, 46],
  [4, 54, 24, 31, 55, 25],
  [11, 45, 15, 31, 46, 16],
  // 29
  [7, 146, 116, 7, 147, 117],
  [21, 73, 45, 7, 74, 46],
  [1, 53, 23, 37, 54, 24],
  [19, 45, 15, 26, 46, 16],
  // 30
  [5, 145, 115, 10, 146, 116],
  [19, 75, 47, 10, 76, 48],
  [15, 54, 24, 25, 55, 25],
  [23, 45, 15, 25, 46, 16],
  // 31
  [13, 145, 115, 3, 146, 116],
  [2, 74, 46, 29, 75, 47],
  [42, 54, 24, 1, 55, 25],
  [23, 45, 15, 28, 46, 16],
  // 32
  [17, 145, 115],
  [10, 74, 46, 23, 75, 47],
  [10, 54, 24, 35, 55, 25],
  [19, 45, 15, 35, 46, 16],
  // 33
  [17, 145, 115, 1, 146, 116],
  [14, 74, 46, 21, 75, 47],
  [29, 54, 24, 19, 55, 25],
  [11, 45, 15, 46, 46, 16],
  // 34
  [13, 145, 115, 6, 146, 116],
  [14, 74, 46, 23, 75, 47],
  [44, 54, 24, 7, 55, 25],
  [59, 46, 16, 1, 47, 17],
  // 35
  [12, 151, 121, 7, 152, 122],
  [12, 75, 47, 26, 76, 48],
  [39, 54, 24, 14, 55, 25],
  [22, 45, 15, 41, 46, 16],
  // 36
  [6, 151, 121, 14, 152, 122],
  [6, 75, 47, 34, 76, 48],
  [46, 54, 24, 10, 55, 25],
  [2, 45, 15, 64, 46, 16],
  // 37
  [17, 152, 122, 4, 153, 123],
  [29, 74, 46, 14, 75, 47],
  [49, 54, 24, 10, 55, 25],
  [24, 45, 15, 46, 46, 16],
  // 38
  [4, 152, 122, 18, 153, 123],
  [13, 74, 46, 32, 75, 47],
  [48, 54, 24, 14, 55, 25],
  [42, 45, 15, 32, 46, 16],
  // 39
  [20, 147, 117, 4, 148, 118],
  [40, 75, 47, 7, 76, 48],
  [43, 54, 24, 22, 55, 25],
  [10, 45, 15, 67, 46, 16],
  // 40
  [19, 148, 118, 6, 149, 119],
  [18, 75, 47, 31, 76, 48],
  [34, 54, 24, 34, 55, 25],
  [20, 45, 15, 61, 46, 16]
]

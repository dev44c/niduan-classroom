/**
 * 前端生成并下载 CSV。
 *
 * - 前置 UTF-8 BOM：Excel 直接打开中文不乱码。
 * - 走 Blob + <a download>，不经过任何鉴权端点（数据已在前端内存里）。
 */

export type CsvCell = string | number | null | undefined

function escapeCell(v: CsvCell): string {
  const s = v === null || v === undefined ? '' : String(v)
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}

export function downloadCsv(filename: string, header: string[], rows: CsvCell[][]): void {
  const lines = [header, ...rows].map((r) => r.map(escapeCell).join(','))
  const blob = new Blob(['﻿' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename.toLowerCase().endsWith('.csv') ? filename : `${filename}.csv`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  setTimeout(() => URL.revokeObjectURL(url), 500)
}

/** 文件名里的日期戳（本地时区）：2026-07-04_1530 */
export function csvTimestamp(): string {
  const n = new Date()
  const p = (x: number) => String(x).padStart(2, '0')
  return `${n.getFullYear()}-${p(n.getMonth() + 1)}-${p(n.getDate())}_${p(n.getHours())}${p(n.getMinutes())}`
}

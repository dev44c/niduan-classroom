const DEFAULT_PALETTE = [
  'oklch(0.72 0.13 220)', 'oklch(0.72 0.13 160)', 'oklch(0.75 0.13 75)',
  'oklch(0.70 0.14 25)',  'oklch(0.70 0.13 295)', 'oklch(0.72 0.13 255)',
]
export function useHashColor(palette: string[] = DEFAULT_PALETTE) {
  return (name: string): string => {
    const s = name || '?'
    let h = 0
    for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0
    return palette[h % palette.length]
  }
}

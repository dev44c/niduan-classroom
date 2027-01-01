// 每个值是 <svg viewBox="0 0 24 24"> 内的 path d 串(stroke 风格)
export const ICONS: Record<string, string> = {
  refresh: 'M21 12a9 9 0 1 1-3-6.7 M21 4v5h-5',
  search: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14 M21 21l-4-4',
  plus: 'M12 5v14 M5 12h14',
  chevronRight: 'M9 18l6-6-6-6',
  chevronLeft: 'M15 18l-6-6 6-6',
  check: 'M20 6 9 17l-5-5',
  alert: 'M12 9v4 M12 17h.01 M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z',
  download: 'M12 3v12 M7 10l5 5 5-5 M5 21h14',
  more: 'M12 5h.01 M12 12h.01 M12 19h.01',
  upload: 'M12 3v12 M7 8l5-5 5 5 M5 21h14',
  grid: 'M4 4h7v7H4z M13 4h7v7h-7z M4 13h7v7H4z M13 13h7v7h-7z',
  list: 'M8 6h12 M8 12h12 M8 18h12 M3 6h.01 M3 12h.01 M3 18h.01',
  chevronDown: 'M6 9l6 6 6-6',
  trash: 'M4 7h16 M10 4h4 M6 7l1 13h10l1-13 M10 11v6 M14 11v6',
}
export type IconName = keyof typeof ICONS

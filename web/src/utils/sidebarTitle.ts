/** Fit the sidebar's 138px text area at 18px, reserving a little font slack. */
const MAX_CHINESE_PER_LINE = 7

export function formatSidebarTitle(title: string): string {
  const text = title.replace(/\r\n?/g, '\n')
  // Explicit administrator layout wins. The browser still wraps oversized lines.
  // Mixed/Latin text uses native word boundaries and balanced CSS wrapping.
  if (text.includes('\n') || !/^\p{Script=Han}+$/u.test(text)) return text
  const chars = Array.from(text)
  const rows = Math.ceil(chars.length / MAX_CHINESE_PER_LINE)
  if (rows <= 1) return text
  const target = chars.length / rows
  const memo = new Map<string, { score: number; lines: string[] }>()
  function arrange(start: number, remaining: number): { score: number; lines: string[] } {
    if (!remaining) return { score: start === chars.length ? 0 : Infinity, lines: [] }
    const key = `${start}:${remaining}`
    const cached = memo.get(key)
    if (cached) return cached
    let best = { score: Infinity, lines: [] as string[] }
    for (let size = 1; size <= MAX_CHINESE_PER_LINE && start + size <= chars.length; size++) {
      const end = start + size
      const line = chars.slice(start, end).join('')
      const rest = chars.slice(end).join('')
      let score = (size - target) ** 2
      if (rest) {
        // Prefer an administrative-name boundary when reasonably balanced.
        if (/[省市县区镇乡]$/.test(line)) score -= 5
        // Avoid breaking an ordinal or a common school-type word.
        if (/第[一二三四五六七八九十百零〇]*$/.test(line)) score += 12
        if (['小学', '中学', '学校', '学院', '大学', '幼儿园'].some(word =>
          Array.from(word).slice(1).some((_, i) => line.endsWith(word.slice(0, i + 1)) && rest.startsWith(word.slice(i + 1))),
        )) score += 12
      }
      const tail = arrange(end, remaining - 1)
      score += tail.score
      if (score < best.score) best = { score, lines: [line, ...tail.lines] }
    }
    memo.set(key, best)
    return best
  }
  return arrange(0, rows).lines.join('\n')
}

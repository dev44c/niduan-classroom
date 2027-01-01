import { describe, expect, it } from 'vitest'
import { formatSidebarTitle } from './sidebarTitle'

describe('sidebar brand title wrapping', () => {
  it('balances the requested school name at its county boundary', () => {
    expect(formatSidebarTitle('连州市品众县第七完美小学')).toBe('连州市品众县\n第七完美小学')
  })

  it('prefers a nearby administrative boundary over splitting the school name', () => {
    expect(formatSidebarTitle('北京市海淀区实验小学')).toBe('北京市海淀区\n实验小学')
  })

  it('keeps short names and empty values unchanged', () => {
    expect(formatSidebarTitle('课堂管控')).toBe('课堂管控')
    expect(formatSidebarTitle('')).toBe('')
  })

  it('honors explicit line breaks instead of rebalancing the administrator layout', () => {
    expect(formatSidebarTitle('连州市\r\n品众县第七完美小学')).toBe('连州市\n品众县第七完美小学')
  })

  it('balances long Chinese names without losing or truncating characters', () => {
    const name = '广东省连州市品众县第七完美小学智慧教育管理平台'
    const lines = formatSidebarTitle(name).split('\n')
    expect(lines.join('')).toBe(name)
    expect(lines.every(line => Array.from(line).length <= 7)).toBe(true)
    expect(lines.every(line => Array.from(line).length > 1)).toBe(true)
  })

  it('leaves mixed and English names to the browser word wrapping', () => {
    expect(formatSidebarTitle('Classroom Control School')).toBe('Classroom Control School')
    expect(formatSidebarTitle('智慧校园 AI 平台')).toBe('智慧校园 AI 平台')
  })
})

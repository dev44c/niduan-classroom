import { describe, it, expect } from 'vitest'
import {
  resolveWallStreamParams,
  filterAndSortWallDevices,
  paginateWallDevices,
  formatFrameFreshness,
  adjacentDeviceId,
} from '../screenwatchWall'

const makeDevice = (overrides: Record<string, any> = {}) => ({
  id: 'd1',
  name: 'PC-1',
  ip: '192.168.1.10',
  online: true,
  group_id: 1,
  group_name: '一班',
  bound_student_name: '',
  foreground_app: '',
  foreground_title: '',
  ...overrides,
})

describe('screenwatchWall utils', () => {
  it('resolves adaptive stream params per wall layout and clamps custom bounds', () => {
    expect(resolveWallStreamParams('auto', '2x2')).toEqual({
      fps: 2,
      max_width: 960,
      max_height: 540,
      quality: 65,
      monitor_index: 0,
    })
    expect(resolveWallStreamParams('auto', '5x5')).toEqual({
      fps: 1,
      max_width: 320,
      max_height: 180,
      quality: 42,
      monitor_index: 0,
    })
    expect(resolveWallStreamParams('custom', '4x4', {
      fps: 99,
      max_width: 9999,
      max_height: 10,
      quality: 5,
      monitor_index: -2,
    })).toEqual({
      fps: 5,
      max_width: 1920,
      max_height: 90,
      quality: 20,
      monitor_index: 0,
    })
  })

  it('filters by scope/offline/search and sorts pinned -> online -> natural name', () => {
    const list = [
      makeDevice({ id: 'd10', name: 'PC-10', online: true, group_id: 1, foreground_app: 'chrome.exe' }),
      makeDevice({ id: 'd2', name: 'PC-2', online: true, group_id: 1, bound_student_name: '' }),
      makeDevice({ id: 'd3', name: 'PC-3', online: false, group_id: 1 }),
      makeDevice({ id: 'd4', name: 'PC-4', online: true, group_id: 2, foreground_title: 'Minecraft 1.20' }),
    ]

    // 默认隐藏离线，星标置顶优先，自然序 PC-2 < PC-4（避免依赖不同系统 locale 中英混排顺序）
    const allOnline = filterAndSortWallDevices(list, {
      scopeMode: 'all',
      pinnedIds: new Set(['d10']),
      showOffline: false,
    })
    expect(allOnline.map(d => d.id)).toEqual(['d10', 'd2', 'd4'])

    // 按前台程序/窗口搜索
    const byApp = filterAndSortWallDevices(list, {
      scopeMode: 'all',
      search: 'minecraft',
      showOffline: false,
    })
    expect(byApp.map(d => d.id)).toEqual(['d4'])

    // 按班级 + 显示离线（在线优先于离线，且数字自然序 PC-2 < PC-10）
    const group1 = filterAndSortWallDevices(list, {
      scopeMode: 'group',
      groupId: 1,
      showOffline: true,
    })
    expect(group1.map(d => d.id)).toEqual(['d2', 'd10', 'd3'])
  })

  it('paginates fixed wall layouts and keeps pinned tiles sticky across pages', () => {
    const devices = Array.from({ length: 10 }, (_, i) => ({ id: `d${i + 1}` }))
    const pinned = new Set(['d1'])

    // 2x2 每页 4 格，d1 常驻第 1 格，其余 9 台按每页 3 台分 3 页
    const p1 = paginateWallDevices(devices, '2x2', 1, pinned, true)
    expect(p1.totalPages).toBe(3)
    expect(p1.items.map(d => d.id)).toEqual(['d1', 'd2', 'd3', 'd4'])

    const p2 = paginateWallDevices(devices, '2x2', 2, pinned, true)
    expect(p2.items.map(d => d.id)).toEqual(['d1', 'd5', 'd6', 'd7'])

    // 超出页码自动夹紧到最后一页
    const p99 = paginateWallDevices(devices, '2x2', 99, pinned, true)
    expect(p99.page).toBe(3)
    expect(p99.items.map(d => d.id)).toEqual(['d1', 'd8', 'd9', 'd10'])

    // 滚动模式不分页
    const auto = paginateWallDevices(devices, 'auto', 2, pinned, true)
    expect(auto.totalPages).toBe(1)
    expect(auto.items).toHaveLength(10)
  })

  it('formats freshness using local receivedAt and cycles adjacent devices', () => {
    const now = 1_000_000
    expect(formatFrameFreshness(now - 2000, '', now)).toEqual({ text: '实时', stale: false })
    expect(formatFrameFreshness(now - 15_000, '', now)).toEqual({ text: '15秒前', stale: false })
    expect(formatFrameFreshness(now - 120_000, '', now)).toEqual({ text: '静止 2分', stale: true })
    expect(formatFrameFreshness(undefined, '2027-01-02T09:30:45', now)).toEqual({ text: '09:30:45', stale: false })

    const list = [{ id: 'a' }, { id: 'b' }, { id: 'c' }]
    expect(adjacentDeviceId(list, 'a', -1)).toBe('c')
    expect(adjacentDeviceId(list, 'c', 1)).toBe('a')
    expect(adjacentDeviceId(list, 'b', 1)).toBe('c')
  })
})

import { beforeEach, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import { getRestrictions } from '@/api/sysctl'
import { useRestrictionStatus } from './useRestrictionStatus'

vi.mock('@/api/sysctl', () => ({ getRestrictions: vi.fn() }))
beforeEach(() => vi.resetAllMocks())

it('counts only known restrictions without displaying unknown devices', async () => {
  vi.mocked(getRestrictions).mockResolvedValue({ ok: true, results: {
    a: { ok: true, restrictions: { usb: true, dvd: false } },
    b: { ok: true, restrictions: { usb: false } },
    c: { ok: false },
  } })
  const status = useRestrictionStatus(ref(['a', 'b', 'c']))
  await status.refresh()
  expect(status.items.value.find(r => r.key === 'usb')?.text).toBe('1/2 台已启用')
  expect(status.items.value.find(r => r.key === 'dvd')?.text).toBe('未锁')
})

it('refreshes confirmed state after an operation and clears stale state on errors', async () => {
  vi.mocked(getRestrictions)
    .mockResolvedValueOnce({ ok: true, results: { a: { ok: true, restrictions: { usb: true } } } })
    .mockResolvedValueOnce({ ok: true, results: { a: { ok: true, restrictions: { usb: false } } } })
    .mockRejectedValueOnce(new Error('offline'))
  const status = useRestrictionStatus(ref(['a']))
  await status.refresh()
  expect(status.items.value[0].text).toBe('1 台已启用')
  await status.refresh()
  expect(status.items.value[0].text).toBe('未锁')
  await status.refresh()
  expect(status.items.value[0].text).toBe('—')
  expect(status.loading.value).toBe(false)
})

it('ignores an older request arriving after a newer refresh', async () => {
  let finish!: (value: Awaited<ReturnType<typeof getRestrictions>>) => void
  vi.mocked(getRestrictions).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    .mockResolvedValueOnce({ ok: true, results: { a: { ok: true, restrictions: { usb: false } } } })
  const status = useRestrictionStatus(ref(['a']))
  const old = status.refresh()
  await status.refresh()
  finish({ ok: true, results: { a: { ok: true, restrictions: { usb: true } } } })
  await old
  expect(status.items.value[0].text).toBe('未锁')
})

it('shows no count for no targets and invalidates pending responses', async () => {
  const ids = ref<string[]>([])
  const status = useRestrictionStatus(ids)
  await status.refresh()
  expect(getRestrictions).not.toHaveBeenCalled()
  expect(status.items.value[0].text).toBe('—')
  let finish!: (value: Awaited<ReturnType<typeof getRestrictions>>) => void
  vi.mocked(getRestrictions).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  ids.value = ['a']
  const pending = status.refresh()
  status.invalidate()
  finish({ ok: true, results: { a: { ok: true, restrictions: { usb: true } } } })
  await pending
  expect(status.items.value[0].text).toBe('—')
})

// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import DispatchProgressDrawer from './DispatchProgressDrawer.vue'
import { useFileTransferStore, type DispatchTask } from '@/stores/fileTransfer'
import { useDevicesStore } from '@/stores/devices'

vi.mock('@/api/files', () => ({
  dismissDispatch: vi.fn().mockResolvedValue({ ok: true }),
  cancelDispatch: vi.fn().mockResolvedValue({ ok: true, cancelled_device_ids: [] }),
  cancelDispatchForDevice: vi.fn().mockResolvedValue({ ok: true }),
  pauseDispatch: vi.fn().mockResolvedValue({ ok: true, file_id: '', paused: true, changed_device_ids: [] }),
  resumeDispatch: vi.fn().mockResolvedValue({ ok: true, file_id: '', paused: false, changed_device_ids: [] }),
  pauseDispatchForDevice: vi.fn().mockResolvedValue({ ok: true, file_id: '', paused: true, changed_device_ids: [] }),
  resumeDispatchForDevice: vi.fn().mockResolvedValue({ ok: true, file_id: '', paused: false, changed_device_ids: [] }),
  listActiveDispatches: vi.fn().mockResolvedValue({ ok: true, dispatches: [] }),
}))

const stubs = {
  ElDrawer: { props: ['modelValue'], template: '<div v-if="modelValue" class="el-drawer-stub"><slot /></div>' },
  ElButton: {
    props: ['disabled', 'loading', 'icon', 'title'],
    template: '<button :disabled="disabled || loading" :title="title" @click="$emit(\'click\', $event)"><slot /></button>',
  },
  ElIcon: { template: '<i class="el-icon-stub"><slot /></i>' },
}

function makeTask(overrides: Partial<DispatchTask> & { file_id: string; filename: string }): DispatchTask {
  return {
    id: overrides.file_id,
    size: 1024,
    sha256: 'abc',
    save_as: overrides.filename,
    target_device_ids: ['d1', 'd2'],
    results: {
      d1: { ok: true, status: 'accepted' },
      d2: { ok: true, status: 'completed' },
    },
    status: 'done',
    created_at: '2026-11-27T10:00:00Z',
    ...overrides,
  }
}

describe('DispatchProgressDrawer', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    const devStore = useDevicesStore()
    devStore.devices = [
      { id: 'd1', name: '机房-01' } as any,
      { id: 'd2', name: '机房-02' } as any,
    ]
  })

  it('auto-expands single-file dispatch and renders UiProgressBar', () => {
    const store = useFileTransferStore()
    store.progressDrawerVisible = true
    store.dispatchTasks.set('f1', makeTask({ file_id: 'f1', filename: '实验指导.pdf' }))

    const wrapper = mount(DispatchProgressDrawer, { global: { stubs } })
    expect(wrapper.text()).toContain('实验指导.pdf')
    // 单文件默认展开设备明细
    expect(wrapper.findAll('.device-row')).toHaveLength(2)
    expect(wrapper.findAll('[role="progressbar"]').length).toBeGreaterThanOrEqual(2)
    wrapper.unmount()
  })

  it('groups multi-file batch tasks collapsed by default and supports file/device view switching', async () => {
    const store = useFileTransferStore()
    store.progressDrawerVisible = true
    store.dispatchTasks.set('f1', makeTask({
      file_id: 'f1',
      batch_id: 'batch_1',
      filename: '课件A.pptx',
      results: {
        d1: { ok: true, status: 'accepted' },
        d2: { ok: false, status: 'failed', error: '磁盘空间不足' },
      },
    }))
    store.dispatchTasks.set('f2', makeTask({
      file_id: 'f2',
      batch_id: 'batch_1',
      filename: '素材B.zip',
      results: {
        d1: { ok: true, status: 'completed' },
        d2: { ok: true, status: 'completed' },
      },
    }))

    const wrapper = mount(DispatchProgressDrawer, { global: { stubs } })

    // 多文件归入一个批次卡片，且各文件设备明细默认折叠不刷屏
    expect(wrapper.find('.batch-card').exists()).toBe(true)
    expect(wrapper.text()).toContain('批量下发 · 2 个文件')
    expect(wrapper.text()).toContain('课件A.pptx')
    expect(wrapper.text()).toContain('素材B.zip')
    expect(wrapper.findAll('.device-row')).toHaveLength(0)

    // 点击第一个文件展开设备列表，且失败设备优先排在最前
    await wrapper.findAll('.file-card-head')[0].trigger('click')
    const deviceNames = wrapper.findAll('.device-row .device-name').map(n => n.text())
    expect(deviceNames).toEqual(['机房-02(d2)', '机房-01(d1)'])

    // 切到"异常"筛选：只保留有失败的文件
    const errPill = wrapper.findAll('.filter-pill').find(b => b.text().includes('异常'))
    expect(errPill).toBeDefined()
    await errPill!.trigger('click')
    expect(wrapper.text()).toContain('课件A.pptx')
    expect(wrapper.text()).not.toContain('素材B.zip')

    // 切回"全部"并切换到"按设备"视图
    await wrapper.findAll('.filter-pill')[0].trigger('click')
    const deviceTab = wrapper.findAll('.view-tab').find(b => b.text().includes('按设备'))
    await deviceTab!.trigger('click')
    expect(wrapper.text()).toContain('机房-02')
    expect(wrapper.text()).toContain('机房-01')

    // 点击"清理已完成"仅移除已结算的 f2，保留进行中的 f1
    const clearBtn = wrapper.findAll('button').find(b => b.text().includes('清理已完成'))
    expect(clearBtn).toBeDefined()
    await clearBtn!.trigger('click')
    expect(store.dispatchTasks.has('f1')).toBe(true)
    expect(store.dispatchTasks.has('f2')).toBe(false)

    wrapper.unmount()
  })
})

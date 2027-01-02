// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { defineComponent, h, nextTick } from 'vue'
import { createPinia, setActivePinia, type Pinia } from 'pinia'
import DeviceCommandPanel from './DeviceCommandPanel.vue'

let licenseHasRd = true
let authHasRd = true
let mockMobileViewport = false
let mockAutoConnected = true
let mockFetchHiresResult: any = null
let mockVideoFrameResult: any = null
const mockApplyControlMode = vi.fn().mockResolvedValue(undefined)
const mockConnect = vi.fn()
const mockToggleFullscreen = vi.fn()
const mockFetchHires = vi.fn(async () => mockFetchHiresResult)
let lastRdProps: Record<string, any> = {}

vi.mock('@/utils/responsive', async () => {
  const { ref } = await import('vue')
  return {
    useIsMobile: () => ref(mockMobileViewport),
  }
})

vi.mock('@/views/RemoteDesktop.vue', () => ({
  default: defineComponent({
    name: 'RemoteDesktop',
    props: [
      'deviceId', 'deviceName', 'computerName', 'embed', 'autoconnect', 'initialControlMode',
      'initialClipboard', 'drawerPreview', 'posterUrl', 'silentConnectToast',
    ],
    emits: ['state-change', 'webrtc-failed'],
    setup(props, { emit, expose }) {
      lastRdProps = { ...props }
      expose({
        applyControlMode: mockApplyControlMode,
        connect: mockConnect,
        disconnect: vi.fn(),
        toggleFullscreen: mockToggleFullscreen,
        toggleKeyboard: vi.fn(),
        captureVideoFrame: () => mockVideoFrameResult,
        onComboCommand: vi.fn(),
        onTierCommand: vi.fn(),
        onMonitorChange: vi.fn(),
        toggleRecording: vi.fn(),
        openFileTransfer: vi.fn(),
        setClipboardEnabled: vi.fn(),
        setAudioEnabled: vi.fn((val: boolean) => {
          emit('state-change', { connected: true, connecting: false, failed: false, mode: 'webrtc', audioEnabled: !!val })
        }),
        setScrollSpeed: vi.fn(),
        switchProtocol: vi.fn(),
        isConnected: { value: mockAutoConnected },
        isConnecting: { value: false },
      })
      if (mockAutoConnected) {
        emit('state-change', { connected: true, connecting: false, failed: false, mode: 'webrtc', controlMode: props.initialControlMode || 'view_only' })
      }
      return () => h('div', {
        class: 'mock-rd',
        'data-device-id': props.deviceId,
        'data-device-name': props.deviceName,
        'data-initial-control-mode': props.initialControlMode,
        'data-drawer-preview': String(!!props.drawerPreview),
        onClick: () => emit('webrtc-failed', '测试连接失败'),
      })
    },
  }),
}))

vi.mock('@/components/process/ProcessPanel.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/components/device/OpenWebpage.vue', () => ({ default: { template: '<div />' } }))
const mockScreenwatchStore = {
  frames: { 'dev-1': { image_data_url: 'data:image/jpeg;base64,thumb' } } as Record<string, any>,
  hiresFrame: null as any,
  fetchHires: mockFetchHires,
  fetchMonitors: vi.fn().mockResolvedValue([]),
}
vi.mock('@/stores/screenwatch', () => ({
  useScreenwatchStore: () => mockScreenwatchStore,
}))
vi.mock('@/stores/license', () => ({
  useLicenseStore: () => ({
    hasFeature: (k: string) => (k === 'remotedesktop' ? licenseHasRd : false),
  }),
}))
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({
    hasFeature: (k: string) => (k === 'remotedesktop' ? authHasRd : false),
  }),
}))
vi.mock('@/stores/notifications', () => ({
  useNotificationsStore: () => ({
    isHandRaised: () => false,
    hasPendingHelp: () => false,
    unreadChatOf: () => 0,
  }),
}))
vi.mock('@/api/netguard', () => ({ getDeviceAuditLog: vi.fn().mockResolvedValue({ logs: [] }) }))
vi.mock('@/api/sysctl', () => ({
  shutdownDevices: vi.fn(), restartDevices: vi.fn(), logoutDevices: vi.fn(),
  sleepDevices: vi.fn(), cancelShutdown: vi.fn(), sendVolumeCommand: vi.fn(),
  setRestrictions: vi.fn(), getRestrictions: vi.fn().mockResolvedValue({ restrictions: {} }),
  sendKeys: vi.fn(),
}))
vi.mock('@/api/classroom', () => ({
  lockScreens: vi.fn(), unlockScreens: vi.fn(), lockInput: vi.fn(), unlockInput: vi.fn(),
  lockDesktop: vi.fn(), unlockDesktop: vi.fn(), blockHotkeys: vi.fn(), unblockHotkeys: vi.fn(),
}))
vi.mock('@/api/devices', () => ({
  deviceDisplayName: (d: any) => d.name || d.id,
  deviceFriendlyName: (d: any) => (d.bound_student_name && String(d.bound_student_name).trim()) || d.name || d.id,
  deviceNameWithId: (d: any) => d.id,
}))
vi.mock('@/utils/webview2Status', () => ({
  webview2ShortLabel: () => '', webview2TagType: () => 'info', webview2Tooltip: () => '',
}))
vi.mock('element-plus', () => ({
  ElMessage: { success: vi.fn(), warning: vi.fn(), error: vi.fn(), info: vi.fn() },
  ElMessageBox: { confirm: vi.fn() },
}))

const globalStubs = {
  ElButton: { emits: ['click'], template: '<button @click="$emit(\'click\', $event)"><slot /></button>' },
  ElTag: { template: '<span><slot /></span>' },
  ElTooltip: { template: '<span><slot /></span>' },
  ElIcon: { template: '<i><slot /></i>' },
  ElPopover: { template: '<div class="el-popover-stub"><slot name="reference" /><slot /></div>' },
  ElDropdown: { template: '<div><slot /><slot name="dropdown" /></div>' },
  ElDropdownMenu: { template: '<div><slot /></div>' },
  ElDropdownItem: { template: '<div><slot /></div>' },
  ElSelect: { template: '<div><slot /></div>' },
  ElOption: true,
  ElCollapse: { template: '<div><slot /></div>' },
  ElCollapseItem: { template: '<div><slot name="title" /><slot /></div>' },
  ElTable: true, ElTableColumn: true, ElSwitch: true, ElSlider: true, ElInput: true,
  ElDialog: { props: ['modelValue', 'title'], template: '<div v-if="modelValue" class="el-dialog-stub"><slot /><slot name="footer" /></div>' },
  Monitor: true, Refresh: true, Position: true, Camera: true, Download: true, Picture: true,
  Connection: true, Lightning: true, Close: true, Operation: true, FullScreen: true,
  View: true, Mouse: true, Lock: true, ArrowDown: true, VideoCamera: true, MoreFilled: true,
}

describe('DeviceCommandPanel read-only WebRTC drawer preview', () => {
  let pinia: Pinia
  let wrappers: VueWrapper[] = []

  beforeEach(() => {
    pinia = createPinia()
    setActivePinia(pinia)
    licenseHasRd = true
    authHasRd = true
    mockMobileViewport = false
    mockAutoConnected = true
    mockFetchHiresResult = null
    mockVideoFrameResult = null
    mockScreenwatchStore.hiresFrame = null
    lastRdProps = {}
    vi.clearAllMocks()
  })

  afterEach(() => {
    for (const w of wrappers) w.unmount()
    wrappers = []
  })

  it('mounts read-only RemoteDesktop inline with cached poster and switches control with zero layout jump', async () => {
    const w = mount(DeviceCommandPanel, {
      props: { device: { id: 'dev-1', name: 'PC-01', bound_student_name: '陈思远', online: true } as any },
      global: { plugins: [pinia], stubs: globalStubs },
    })
    wrappers.push(w)
    await flushPromises()
    await nextTick()

    const rd = w.find('.mock-rd')
    expect(rd.exists()).toBe(true)
    expect(rd.attributes('data-device-id')).toBe('dev-1')
    expect(rd.attributes('data-device-name')).toBe('陈思远')
    expect(rd.attributes('data-drawer-preview')).toBe('true')
    expect(lastRdProps.initialControlMode).toBe('view_only')
    expect(lastRdProps.posterUrl).toBe('data:image/jpeg;base64,thumb')
    expect(w.find('.dcp-screen').classes()).not.toContain('is-remote')

    const viewBtn = w.findAll('button.dcp-mode-btn').find(b => b.text().includes('仅观看'))!
    const sharedBtn = w.findAll('button.dcp-mode-btn').find(b => b.text().includes('协同控制'))!
    const lockBtn = w.findAll('button.dcp-mode-btn').find(b => b.text().includes('独占控制'))!
    expect(viewBtn.exists()).toBe(true)
    expect(sharedBtn.exists()).toBe(true)
    expect(lockBtn.exists()).toBe(true)

    await sharedBtn.trigger('click')
    await nextTick()
    expect(mockApplyControlMode).toHaveBeenCalledWith('shared')
    expect(w.find('.mock-rd').attributes('data-drawer-preview')).toBe('true')
    expect(w.find('.dcp-screen').classes()).not.toContain('is-remote')
    expect(w.find('.dcp-screen').text()).not.toContain('协同控制')

    await lockBtn.trigger('click')
    await nextTick()
    expect(mockApplyControlMode).toHaveBeenCalledWith('teacher_only')
    expect(w.find('.dcp-screen').classes()).not.toContain('is-remote')
    expect(w.find('.dcp-screen').text()).not.toContain('独占控制')

    await viewBtn.trigger('click')
    await nextTick()
    expect(mockApplyControlMode).toHaveBeenCalledWith('view_only')
    expect(w.find('.mock-rd').attributes('data-drawer-preview')).toBe('true')
  })

  it('falls back silently to screenwatch image on initial view_only failure, keeps control buttons, and prompts retry if control attempt fails', async () => {
    const { ElMessage } = await import('element-plus')
    authHasRd = false
    const w1 = mount(DeviceCommandPanel, {
      props: { device: { id: 'dev-1', name: 'PC-01', online: true } as any },
      global: { plugins: [pinia], stubs: globalStubs },
    })
    wrappers.push(w1)
    await flushPromises()
    expect(w1.find('.mock-rd').exists()).toBe(false)
    expect(w1.find('.dcp-screen-img img').exists()).toBe(true)
    expect(w1.findAll('button.dcp-mode-btn')).toHaveLength(0)

    authHasRd = true
    const w2 = mount(DeviceCommandPanel, {
      props: { device: { id: 'dev-1', name: 'PC-01', online: true } as any },
      global: { plugins: [pinia], stubs: globalStubs },
    })
    wrappers.push(w2)
    await flushPromises()
    expect(w2.find('.mock-rd').exists()).toBe(true)
    await w2.find('.mock-rd').trigger('click') // 初始 view_only 失败
    await nextTick()
    expect(w2.emitted('webrtc-fallback')?.[0]).toEqual([true])
    expect(w2.find('.dcp-screen-img img').exists()).toBe(true)
    // 初始失败静默退回：不弹窗、不展示重试条，但仍保留三态控制按钮
    expect(ElMessage.warning).not.toHaveBeenCalled()
    expect(w2.find('.dcp-retry-bar').exists()).toBe(false)
    expect(w2.findAll('button.dcp-mode-btn')).toHaveLength(3)

    // 从降级看屏点击「协同控制」：再次尝试连接 WebRTC；若连接仍失败则提示可重试
    mockAutoConnected = false
    const sharedBtn = w2.findAll('button.dcp-mode-btn').find(b => b.text().includes('协同控制'))!
    await sharedBtn.trigger('click')
    await nextTick()
    expect(w2.emitted('webrtc-fallback')?.[1]).toEqual([false])
    expect(w2.find('.mock-rd').attributes('data-initial-control-mode')).toBe('shared')

    await w2.find('.mock-rd').trigger('click') // 控制连接再次失败
    await nextTick()
    expect(w2.find('.dcp-screen-img img').exists()).toBe(true)
    expect(ElMessage.warning).toHaveBeenCalledTimes(1)
    const retryBar = w2.find('.dcp-retry-bar')
    expect(retryBar.exists()).toBe(true)
    expect(retryBar.text()).toContain('重试')

    const retryBtn = retryBar.findAll('button').find(b => b.text().includes('重试连接'))!
    await retryBtn.trigger('click')
    await nextTick()
    expect(w2.find('.mock-rd').attributes('data-initial-control-mode')).toBe('shared')
  })

  it('captures hires screenshot via fetchHires return value and falls back to live video frame when unavailable', async () => {
    mockFetchHiresResult = {
      device_id: 'dev-1',
      image_data_url: 'data:image/jpeg;base64,hires123',
      width: 1920,
      height: 1080,
      captured_at: '2026-12-19T10:00:00',
      monitor_index: 0,
      frame_hash: '',
    }
    const w = mount(DeviceCommandPanel, {
      props: { device: { id: 'dev-1', name: 'PC-01', online: true } as any },
      global: { plugins: [pinia], stubs: globalStubs },
    })
    wrappers.push(w)
    await flushPromises()

    const shotBtn = w.findAll('.dcp-dock-tools button').find(b => b.attributes('disabled') === undefined && b.find('camera-stub').exists() || b.html().includes('camera'))
    // 通过 vm 直接定位或按索引触发截屏按钮（工具区：组合键 / 画质 / 截图 / 更多 / 全屏）
    const dockBtns = w.findAll('.dcp-dock-tools button')
    const captureBtn = dockBtns[2]
    expect(shotBtn || captureBtn).toBeTruthy()
    await captureBtn.trigger('click')
    await flushPromises()
    expect(mockFetchHires).toHaveBeenCalledWith('dev-1')
    expect(w.find('.el-dialog-stub').exists()).toBe(true)
    expect(w.find('.el-dialog-stub img.hires-img').attributes('src')).toBe('data:image/jpeg;base64,hires123')

    // 当 hires API 未返回时，回退至当前 WebRTC 视频帧截屏
    await w.findAll('.el-dialog-stub button').find(b => b.text().includes('关闭'))!.trigger('click')
    mockFetchHiresResult = null
    mockVideoFrameResult = {
      image_data_url: 'data:image/jpeg;base64,livevideo',
      width: 1280,
      height: 720,
      captured_at: '2026-12-19T10:01:00',
    }
    await captureBtn.trigger('click')
    await flushPromises()
    expect(w.find('.el-dialog-stub img.hires-img').attributes('src')).toBe('data:image/jpeg;base64,livevideo')
  })

  it('uses inline tray instead of floating el-popover when tapping "更多" on mobile viewports', async () => {
    mockMobileViewport = true
    const w = mount(DeviceCommandPanel, {
      props: { device: { id: 'dev-1', name: 'PC-01', online: true } as any },
      global: { plugins: [pinia], stubs: globalStubs },
    })
    wrappers.push(w)
    await flushPromises()

    const moreBtn = w.find('button.dcp-more-mobile-btn')
    expect(moreBtn.exists()).toBe(true)
    expect(w.find('.el-popover-stub').exists()).toBe(false)
    expect(w.find('.dcp-more-pop').exists()).toBe(false)
    expect(w.find('.dcp-more-tray').exists()).toBe(false)

    // ElButton stub declares emits:['click'] so fallthrough native click doesn't double-toggle mobileMoreOpen
    const nativeBtn = moreBtn.element as HTMLButtonElement
    nativeBtn.click()
    await nextTick()
    expect(w.find('.dcp-more-tray').exists()).toBe(true)
    expect(w.find('.dcp-more-tray').text()).toContain('双向剪贴板同步')

    const collapseBtn = w.findAll('.dcp-more-tray button').find(b => b.text().includes('收起'))!
    ;(collapseBtn.element as HTMLButtonElement).click()
    await nextTick()
    expect(w.find('.dcp-more-tray').exists()).toBe(false)
  })

  it('disables remote audio switch when disconnected and resets audio state on failure or offline', async () => {
    mockAutoConnected = false
    const w = mount(DeviceCommandPanel, {
      props: { device: { id: 'dev-1', name: 'PC-01', online: true } as any },
      global: { plugins: [pinia], stubs: globalStubs },
    })
    wrappers.push(w)
    await flushPromises()
    await nextTick()

    const audioRow = w.findAll('.dcp-more-row').find(r => r.text().includes('远端声音'))!
    expect(audioRow.exists()).toBe(true)
    expect(audioRow.find('el-switch-stub').attributes('disabled')).toBe('true')

    // Simulate connected + audio enabled, then failure -> audio resets to false
    mockAutoConnected = true
    const w2 = mount(DeviceCommandPanel, {
      props: { device: { id: 'dev-1', name: 'PC-01', online: true } as any },
      global: { plugins: [pinia], stubs: globalStubs },
    })
    wrappers.push(w2)
    await flushPromises()
    await nextTick()
    const audioRow2 = w2.findAll('.dcp-more-row').find(r => r.text().includes('远端声音'))!
    expect(audioRow2.find('el-switch-stub').attributes('disabled')).toBe('false')
    const switches = w2.findAllComponents({ name: 'ElSwitch' })
    const audioSwitch = switches.find(sw => audioRow2.element.contains(sw.element))!
    expect(audioSwitch).toBeTruthy()
    audioSwitch.vm.$emit('change', true)
    await nextTick()
    expect(audioRow2.find('el-switch-stub').attributes('model-value')).toBe('true')

    await w2.find('.mock-rd').trigger('click') // emits webrtc-failed
    await nextTick()
    expect(audioRow2.find('el-switch-stub').attributes('model-value')).toBe('false')
    expect(audioRow2.find('el-switch-stub').attributes('disabled')).toBe('true')

    // Offline transition also resets remoteAudio to false
    const w3 = mount(DeviceCommandPanel, {
      props: { device: { id: 'dev-1', name: 'PC-01', online: true } as any },
      global: { plugins: [pinia], stubs: globalStubs },
    })
    wrappers.push(w3)
    await flushPromises()
    await nextTick()
    const audioRow3 = w3.findAll('.dcp-more-row').find(r => r.text().includes('远端声音'))!
    const audioSwitch3 = w3.findAllComponents({ name: 'ElSwitch' }).find(sw => audioRow3.element.contains(sw.element))!
    audioSwitch3.vm.$emit('change', true)
    await nextTick()
    expect(audioRow3.find('el-switch-stub').attributes('model-value')).toBe('true')
    await w3.setProps({ device: { id: 'dev-1', name: 'PC-01', online: false } as any })
    await nextTick()
    expect(audioRow3.find('el-switch-stub').attributes('model-value')).toBe('false')
    expect(audioRow3.find('el-switch-stub').attributes('disabled')).toBe('true')
  })
})

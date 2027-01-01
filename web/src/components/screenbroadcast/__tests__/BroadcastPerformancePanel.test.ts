// @vitest-environment jsdom
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import BroadcastPerformancePanel from '../BroadcastPerformancePanel.vue'

describe('BroadcastPerformancePanel', () => {
  it('shows target and actual values separately', () => {
    const wrapper = mount(BroadcastPerformancePanel, {
      props: {
        targetFps: 60,
        source: { capture_fps: 59, encode_fps: 58, ingress_fps: 58 },
        devices: [{
          id: 'pc1',
          displayed_fps: 57,
          route: 'primary',
          renderer: 'mpv',
          primary_ready: true,
          reason: '',
        }],
      },
    })

    expect(wrapper.text()).toContain('目标 60')
    expect(wrapper.text()).toContain('显示 57')
    expect(wrapper.text()).toContain('硬件主通道')
  })

  it('renders unknown display telemetry truthfully instead of zero or target', () => {
    const wrapper = mount(BroadcastPerformancePanel, {
      props: {
        targetFps: 60,
        source: {},
        devices: [{
          id: 'pc-unknown',
          displayed_fps: null,
          received_fps: 58,
          route: 'primary',
          renderer: 'mpv_sw',
          reason: '',
        }],
      },
    })

    const row = wrapper.get('[data-device-id="pc-unknown"]')
    expect(row.text()).toContain('显示 未上报')
    expect(row.text()).not.toContain('显示 0')
    expect(row.text()).not.toContain('显示 60')
  })

  it('labels static mode separately from low fps and maps stable enums', () => {
    const wrapper = mount(BroadcastPerformancePanel, {
      props: {
        targetFps: 30,
        source: { static_mode: true, capture_fps: 1, encode_fps: 1 },
        devices: [{
          id: 'pc-static',
          displayed_fps: 1,
          received_fps: 1,
          route: 'compat',
          renderer: 'software_tk',
          reason: 'send_backlog',
          static_mode: true,
        }, {
          id: 'pc-probe',
          displayed_fps: null,
          route: 'primary_probe',
          renderer: 'mpv',
          reason: 'recovery_probe',
        }],
      },
    })

    expect(wrapper.text()).toContain('静态画面')
    expect(wrapper.text()).toContain('兼容通道')
    expect(wrapper.text()).toContain('发送积压')
    expect(wrapper.text()).toContain('探测中')
  })

  it('keeps selected-device display controls and emits exact selected ids', async () => {
    const wrapper = mount(BroadcastPerformancePanel, {
      props: {
        targetFps: 60,
        source: {},
        devices: [
          { id: 'pc1', route: 'primary', renderer: 'mpv_hw', reason: '' },
          { id: 'pc2', route: 'compat', renderer: 'software_tk', reason: 'send_backlog' },
        ],
        selectedIds: ['pc2'],
      },
    })

    expect(wrapper.get('[data-test="selected-fullscreen"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-test="selected-windowed"]').trigger('click')

    expect(wrapper.emitted('set-mode')).toEqual([['windowed', ['pc2']]])
  })

  it('blocks concurrent display-mode commands while a change is in flight', async () => {
    const wrapper = mount(BroadcastPerformancePanel, {
      props: {
        targetFps: 60,
        source: {},
        devices: [{ id: 'pc1', route: 'primary', renderer: 'mpv_hw' }],
        selectedIds: ['pc1'],
        modeChanging: true,
      },
    })
    expect(wrapper.get('[data-test="selected-fullscreen"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-test="selected-fullscreen"]').trigger('click')
    expect(wrapper.emitted('set-mode')).toBeUndefined()
  })

  it('maps every stable route reason to Chinese instead of leaking enum values', () => {
    const reasons = [
      'initial_primary', 'initial_primary_probe', 'initial_compat',
      'start_response_hardware_active', 'send_backlog', 'send_timeout',
      'display_fps_low', 'receive_fps_low', 'frame_stale',
      'renderer_write_failed', 'renderer_state_failed', 'renderer_start_failed',
      'renderer_prepare_failed', 'renderer_surface_unavailable',
      'renderer_pause_failed', 'renderer_screenshot_failed', 'runtime_unavailable',
      'process_start_failed', 'pipe_unavailable', 'ipc_connect_failed',
      'pipe_write_failed', 'ipc_read_failed', 'ipc_command_failed',
      'recovery_probe', 'primary_key_received', 'primary_not_ready',
      'recovery_observing', 'route_cooldown', 'active', 'fallback',
    ]
    const wrapper = mount(BroadcastPerformancePanel, {
      props: {
        targetFps: 60,
        source: {},
        devices: reasons.map((reason, index) => ({
          id: `pc-${index}`, route: 'compat', renderer: 'software_tk', reason,
        })),
      },
    })

    for (const reason of reasons) expect(wrapper.text()).not.toContain(reason)
    expect(wrapper.text()).toContain('初始主通道')
    expect(wrapper.text()).toContain('硬件运行时不可用')
    expect(wrapper.text()).toContain('通道切换冷却中')
  })
})

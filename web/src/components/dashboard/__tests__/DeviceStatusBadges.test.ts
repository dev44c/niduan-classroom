// @vitest-environment jsdom
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import DeviceStatusBadges from '../DeviceStatusBadges.vue'

const device = {
  id: 'device-1',
  lock_screen: true,
  input_lock: true,
  desktop_lock: true,
  hotkey_block: true,
}

describe('DeviceStatusBadges', () => {
  it('shows active classroom lock badges', () => {
    const wrapper = mount(DeviceStatusBadges, { props: { device } })
    expect(wrapper.findAll('.device-badge.lock, .device-badge.inputlock, .device-badge.desktoplock, .device-badge.hotkeyblock')).toHaveLength(4)
  })

  it('renders no badge when the device has no active state', () => {
    const wrapper = mount(DeviceStatusBadges, { props: { device: { id: 'quiet' } } })
    expect(wrapper.findAll('.device-badge')).toHaveLength(0)
  })
})

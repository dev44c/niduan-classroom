// @vitest-environment jsdom
import { describe, expect, it } from 'vitest'
import { nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import BroadcastProfileControls from '../BroadcastProfileControls.vue'

const profile = {
  resolution: '720p' as const,
  fps: 30,
  quality: 60,
  encoderMode: 'auto' as const,
  mode: 'fullscreen' as const,
  lockInput: true,
}

describe('BroadcastProfileControls', () => {
  it('keeps live display controls enabled while running and emits a mode change', async () => {
    const wrapper = mount(BroadcastProfileControls, {
      props: { modelValue: profile, running: true },
      global: { plugins: [ElementPlus] },
    })

    expect((wrapper.find('[data-test="profile-fps"] input').element as HTMLInputElement).disabled).toBe(false)
    expect((wrapper.find('[data-test="profile-quality"] input').element as HTMLInputElement).disabled).toBe(false)
    expect((wrapper.find('[data-test="profile-mode"] input').element as HTMLInputElement).disabled).toBe(false)
    expect((wrapper.find('[data-test="profile-resolution"] input').element as HTMLInputElement).disabled).toBe(true)
    expect((wrapper.find('[data-test="profile-encoder"] input').element as HTMLInputElement).disabled).toBe(true)

    await wrapper.find('[data-test="profile-mode"] input').trigger('click')
    await nextTick()
    const windowed = Array.from(document.querySelectorAll<HTMLElement>('.el-select-dropdown__item'))
      .find((item) => item.textContent?.includes('窗口'))
    expect(windowed).toBeTruthy()
    windowed!.click()
    await nextTick()
    expect(wrapper.emitted('mode-change')).toEqual([['windowed']])
  })
})

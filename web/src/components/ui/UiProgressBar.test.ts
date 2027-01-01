// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import UiProgressBar from './UiProgressBar.vue'

describe('UiProgressBar', () => {
  it('renders determinate progress with semantic tones and custom colors', async () => {
    const wrapper = mount(UiProgressBar, {
      props: { value: 64, tone: 'brand', showText: true, smooth: false },
    })

    expect(wrapper.attributes('role')).toBe('progressbar')
    expect(wrapper.attributes('aria-valuenow')).toBe('64')
    expect(wrapper.find('.ui-prog__fill').attributes('style')).toContain('width: 64%')
    expect(wrapper.attributes('style')).toContain('--ui-prog-color: var(--brand)')
    expect(wrapper.find('.ui-prog__text').text()).toBe('64%')

    // 切换语义色（如传输蓝 -> 完成绿）
    await wrapper.setProps({ tone: 'good', value: 100 })
    expect(wrapper.attributes('style')).toContain('--ui-prog-color: var(--good)')
    expect(wrapper.find('.ui-prog__text').text()).toBe('100%')

    // 自定义颜色覆盖默认 tone
    await wrapper.setProps({ color: '#8b5cf6' })
    expect(wrapper.attributes('style')).toContain('--ui-prog-color: #8b5cf6')
    wrapper.unmount()
  })

  it('renders soft light-sweep bar in indeterminate mode and respects custom color', () => {
    const wrapper = mount(UiProgressBar, {
      props: { indeterminate: true, color: '#18A957', showText: true },
    })

    expect(wrapper.classes()).toContain('is-indeterminate')
    expect(wrapper.attributes('aria-valuenow')).toBeUndefined()
    expect(wrapper.find('.ui-prog__sweep').exists()).toBe(true)
    expect(wrapper.find('.ui-prog__fill').exists()).toBe(false)
    expect(wrapper.find('.ui-prog__text').exists()).toBe(false)
    expect(wrapper.attributes('style')).toContain('--ui-prog-color: #18A957')
    wrapper.unmount()
  })

  it('supports custom format and text-inside contrast fallback for small values', async () => {
    const wrapper = mount(UiProgressBar, {
      props: {
        value: 10,
        textInside: true,
        smooth: false,
        format: (v: number) => `${v} MB`,
      },
    })

    expect(wrapper.find('.ui-prog__inside-text--outside').text()).toBe('10 MB')

    await wrapper.setProps({ value: 50 })
    expect(wrapper.find('.ui-prog__inside-text--outside').exists()).toBe(false)
    expect(wrapper.find('.ui-prog__fill .ui-prog__inside-text').text()).toBe('50 MB')
    wrapper.unmount()
  })
})

// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import UiButton from './UiButton.vue'
import UiIcon from './UiIcon.vue'

describe('UiButton', () => {
  it('replaces the #icon slot with UiSpinner while loading and restores it after', async () => {
    const wrapper = mount(UiButton, {
      props: { variant: 'primary', loading: false },
      slots: {
        icon: '<span class="custom-check-icon">✓</span>',
        default: '确认',
      },
    })

    // 空闲态：展示原图标，不显示加载圆环
    expect(wrapper.find('.custom-check-icon').exists()).toBe(true)
    expect(wrapper.find('.ui-spinner').exists()).toBe(false)
    expect(wrapper.attributes('disabled')).toBeUndefined()

    // 加载态：原图标替换为圆环，不再出现"圆环+图标+文字"并排，按钮被禁用
    await wrapper.setProps({ loading: true })
    expect(wrapper.find('.custom-check-icon').exists()).toBe(false)
    expect(wrapper.find('.ui-spinner').exists()).toBe(true)
    expect(wrapper.classes()).toContain('is-loading')
    expect(wrapper.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toBe('确认')

    // 结束后：恢复原图标，移除加载圆环
    await wrapper.setProps({ loading: false })
    expect(wrapper.find('.custom-check-icon').exists()).toBe(true)
    expect(wrapper.find('.ui-spinner').exists()).toBe(false)
    expect(wrapper.attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('works cleanly with UiIcon in #icon slot', async () => {
    const wrapper = mount(UiButton, {
      props: { loading: true, size: 'sm' },
      global: { components: { UiIcon } },
      slots: {
        icon: '<UiIcon name="check" :size="14" />',
        default: '确认',
      },
    })
    expect(wrapper.find('.ui-icon').exists()).toBe(false)
    expect(wrapper.find('.ui-spinner').exists()).toBe(true)
    expect(wrapper.find('.ui-spinner').attributes('style')).toContain('12px')
    wrapper.unmount()
  })
})

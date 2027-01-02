// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { hostBridge } from '../bridge'
import { applyColorScheme } from '../theme'
import InteractionApp from './InteractionApp.vue'

describe('InteractionApp', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.useFakeTimers()
    hostBridge.setMockHandler(null)
  })

  afterEach(() => {
    hostBridge.setMockHandler(null)
    vi.useRealTimers()
  })

  it('subscribes before signalReady and handles rollcall submit + close guard', async () => {
    const order: string[] = []
    const origOnEvent = hostBridge.onEvent.bind(hostBridge)
    vi.spyOn(hostBridge, 'onEvent').mockImplementation((fn) => {
      order.push('onEvent')
      return origOnEvent(fn)
    })
    vi.spyOn(hostBridge, 'signalReady').mockImplementation((surface) => {
      order.push(`signalReady:${surface}`)
    })

    const calls: Array<{ op: string; payload: Record<string, unknown> }> = []
    hostBridge.setMockHandler(async (op, payload) => {
      calls.push({ op, payload })
      if (op === 'submit') {
        return { ok: true, allow_close: true, auto_close_sec: 0 }
      }
      return { ok: true, dismissed: true }
    })

    const wrapper = mount(InteractionApp)
    await flushPromises()
    expect(order).toEqual(['onEvent', 'signalReady:interaction'])

    hostBridge.emitMockEvent('popup_show', {
      generation: 1,
      session_id: 101,
      session_type: 'rollcall',
      title: '第一节课点名',
      remaining_ms: 45000,
      allow_close: false,
      ended: false,
      responded: false,
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="rollcall-title"]').text()).toBe('第一节课点名')
    expect(wrapper.get('[data-testid="countdown-pill"]').text()).toContain('45s')
    expect((wrapper.get('[data-testid="close-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    // close_requested before responding must NOT dismiss
    hostBridge.emitMockEvent('close_requested', {})
    await flushPromises()
    expect(calls.some((c) => c.op === 'dismiss')).toBe(false)
    expect(wrapper.get('[data-testid="status-text"]').text()).toContain('请先完成响应')

    // Click rollcall button
    await wrapper.get('[data-testid="rollcall-submit-btn"]').trigger('click')
    await flushPromises()

    const submitCall = calls.find((c) => c.op === 'submit')
    expect(submitCall?.payload).toMatchObject({
      session_id: 101,
      session_type: 'rollcall',
      action: 'rollcall_checkin',
      option_index: -1,
    })
    expect(wrapper.get('[data-testid="status-text"]').text()).toContain('签到成功')
    expect((wrapper.get('[data-testid="close-btn"]').element as HTMLButtonElement).disabled).toBe(false)

    // Dismiss now succeeds
    await wrapper.get('[data-testid="close-btn"]').trigger('click')
    await flushPromises()
    expect(calls.some((c) => c.op === 'dismiss' && c.payload.session_id === 101)).toBe(true)

    wrapper.unmount()
  })

  it('handles quick_answer buzz by updating the button label directly without a redundant banner', async () => {
    const calls: Array<{ op: string; payload: Record<string, unknown> }> = []
    let replyPayload: Record<string, unknown> = { ok: true, is_winner: true, rank: 1, allow_close: true }
    hostBridge.setMockHandler(async (op, payload) => {
      calls.push({ op, payload })
      if (op === 'submit') {
        return replyPayload
      }
      return { ok: true }
    })

    const wrapper = mount(InteractionApp)
    hostBridge.emitMockEvent('popup_show', {
      generation: 2,
      session_id: 202,
      session_type: 'quick_answer',
      question: '请抢答：TCP 三次握手第二步标志位？',
      remaining_ms: 20000,
      allow_close: false,
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="quick-answer-question"]').text()).toContain('TCP')
    expect(wrapper.get('[data-testid="quick-answer-btn"]').text()).toBe('抢答')
    expect(wrapper.find('[data-testid="quick-answer-result"]').exists()).toBe(false)

    await wrapper.get('[data-testid="quick-answer-btn"]').trigger('click')
    await flushPromises()

    expect(calls.find((c) => c.op === 'submit')?.payload).toMatchObject({
      session_id: 202,
      session_type: 'quick_answer',
      action: 'quick_answer_buzz',
    })
    expect(wrapper.get('[data-testid="quick-answer-btn"]').text()).toContain('抢答成功')
    expect(wrapper.get('[data-testid="quick-answer-btn"]').text()).toContain('第 1 名')
    expect(wrapper.find('[data-testid="quick-answer-result"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="status-text"]').text()).toContain('胜者')

    // Non-winner participation also updates the button text directly with no extra banner
    replyPayload = { ok: true, is_winner: false, rank: 3, allow_close: true }
    hostBridge.emitMockEvent('popup_show', {
      generation: 3,
      session_id: 203,
      session_type: 'quick_answer',
      question: '第二轮抢答',
      remaining_ms: 20000,
      allow_close: false,
    })
    await flushPromises()

    await wrapper.get('[data-testid="quick-answer-btn"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="quick-answer-btn"]').text()).toBe('已参与抢答（第 3 位）')
    expect(wrapper.find('[data-testid="quick-answer-result"]').exists()).toBe(false)

    wrapper.unmount()
  })

  it('handles poll voting and readonly poll_results animated bars', async () => {
    const calls: Array<{ op: string; payload: Record<string, unknown> }> = []
    hostBridge.setMockHandler(async (op, payload) => {
      calls.push({ op, payload })
      if (op === 'submit') return { ok: true, allow_close: true }
      return { ok: true }
    })

    const wrapper = mount(InteractionApp)
    hostBridge.emitMockEvent('popup_show', {
      generation: 3,
      session_id: 301,
      session_type: 'poll',
      question: '下周实验主题选择',
      options: ['Python 爬虫', 'Web 前端', '数据库设计'],
      remaining_ms: 60000,
      allow_close: false,
    })
    await flushPromises()

    await wrapper.get('[data-testid="poll-option-1"]').trigger('click')
    await flushPromises()
    expect(calls.find((c) => c.op === 'submit')?.payload).toMatchObject({
      session_id: 301,
      session_type: 'poll',
      action: 'poll_vote',
      option_index: 1,
    })
    expect(wrapper.get('[data-testid="status-text"]').text()).toContain('Web 前端')

    // Switch to poll_results (readonly & immediately closable)
    hostBridge.emitMockEvent('popup_show', {
      generation: 4,
      session_id: 301,
      session_type: 'poll_results',
      question: '下周实验主题选择',
      options: ['Python 爬虫', 'Web 前端', '数据库设计'],
      poll_counts: [10, 25, 5],
      response_count: 40,
      target_count: 45,
      status: 'closed',
      allow_close: true,
      ended: true,
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="poll-results-meta"]').text()).toContain('40 / 45')
    expect(wrapper.get('[data-testid="poll-result-row-1"]').text()).toContain('25 票 · 63%')
    expect((wrapper.get('[data-testid="close-btn"]').element as HTMLButtonElement).disabled).toBe(false)

    wrapper.unmount()
  })

  it('handles random_pick synced reveal_pick, avatar resourceUrl, and i_am_picked celebration', async () => {
    const calls: Array<{ op: string; payload: Record<string, unknown> }> = []
    hostBridge.setMockHandler(async (op, payload) => {
      calls.push({ op, payload })
      return { ok: true, allow_close: true }
    })

    const wrapper = mount(InteractionApp)
    hostBridge.emitMockEvent('popup_show', {
      generation: 5,
      session_id: 401,
      session_type: 'random_pick',
      title: '随机抽查背诵',
      candidates: [
        { id: 'd1', name: '张三', avatar_resource_id: 'asset:av_1' },
        { id: 'd2', name: '李四', avatar_resource_id: '' },
      ],
      picked: [{ id: 'd1', name: '张三', avatar_resource_id: 'asset:av_1' }],
      i_am_picked: true,
      draw_no: 2,
      draw_id: 'draw-abc',
      sync_reveal: true,
      skip_animation: false,
      allow_close: false,
      ended: false,
    })
    await flushPromises()

    // While spinning, celebration banner not yet visible and close blocked
    expect(wrapper.find('[data-testid="pick-i-am-picked"]').exists()).toBe(false)
    expect((wrapper.get('[data-testid="close-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    // Wrong draw_id is ignored
    hostBridge.emitMockEvent('popup_reveal_pick', {
      session_id: 401,
      draw_no: 2,
      draw_id: 'old-draw',
      revealed_count: 1,
    })
    await flushPromises()
    expect(wrapper.find('[data-testid="pick-i-am-picked"]').exists()).toBe(false)

    // Matching reveal_pick immediately reveals winner + avatar + celebration banner
    hostBridge.emitMockEvent('popup_reveal_pick', {
      session_id: 401,
      draw_no: 2,
      draw_id: 'draw-abc',
      revealed_count: 1,
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="pick-display-name"]').text()).toBe('张三')
    expect(wrapper.get('[data-testid="pick-avatar-img"]').attributes('src')).toBe(
      'https://assets.classroom.local/__res/asset%3Aav_1'
    )
    expect(wrapper.get('[data-testid="pick-i-am-picked"]').text()).toContain('恭喜！你被选中了！')
    expect((wrapper.get('[data-testid="close-btn"]').element as HTMLButtonElement).disabled).toBe(false)
    expect(calls.some((c) => c.op === 'pick_animation_done' && c.payload.session_id === 401)).toBe(true)

    wrapper.unmount()
  })

  it('handles quick_quiz multi-select, image lightbox, and quick_quiz_results highlights', async () => {
    const calls: Array<{ op: string; payload: Record<string, unknown> }> = []
    hostBridge.setMockHandler(async (op, payload) => {
      calls.push({ op, payload })
      if (op === 'submit') return { ok: true, allow_close: true }
      return { ok: true }
    })

    const wrapper = mount(InteractionApp)
    hostBridge.emitMockEvent('popup_show', {
      generation: 6,
      session_id: 501,
      session_type: 'quick_quiz',
      question_type: 'multiple',
      stem: '以下哪些属于无损压缩格式？',
      stem_images: ['quizimg:6_0'],
      quiz_options: [
        { text: 'PNG', images: [] },
        { text: 'JPEG', images: [] },
        { text: 'FLAC', images: ['quizimg:6_1'] },
      ],
      remaining_ms: 90000,
      allow_close: false,
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="quiz-type-badge"]').text()).toBe('多选题')
    expect(wrapper.get('[data-testid="stem-img-0"]').attributes('src')).toBe(
      'https://assets.classroom.local/__res/quizimg%3A6_0'
    )

    // Open image lightbox and close with Escape
    await wrapper.get('[data-testid="stem-img-btn-0"]').trigger('click')
    await flushPromises()
    expect(document.body.querySelector('[data-testid="quiz-lightbox"]')).not.toBeNull()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(document.body.querySelector('[data-testid="quiz-lightbox"]')).toBeNull()

    // Select A and C then submit
    await wrapper.get('[data-testid="quiz-option-0"]').trigger('click')
    await wrapper.get('[data-testid="quiz-option-2"]').trigger('click')
    await wrapper.get('[data-testid="quiz-submit-btn"]').trigger('click')
    await flushPromises()

    expect(calls.find((c) => c.op === 'submit')?.payload).toMatchObject({
      session_id: 501,
      session_type: 'quick_quiz',
      selected: [0, 2],
    })

    // Show quick_quiz_results with wrong selection
    hostBridge.emitMockEvent('popup_show', {
      generation: 7,
      session_id: 501,
      session_type: 'quick_quiz_results',
      question_type: 'multiple',
      stem: '以下哪些属于无损压缩格式？',
      stem_images: [],
      quiz_options: [
        { text: 'PNG', images: [] },
        { text: 'JPEG', images: [] },
        { text: 'FLAC', images: [] },
      ],
      correct_answer: [0, 2],
      my_selected: [0, 1],
      my_correct: false,
      accuracy: 72.5,
      correct_count: 29,
      response_count: 40,
      target_count: 42,
      analysis: 'PNG 与 FLAC 为无损压缩，JPEG 为有损压缩。',
      allow_close: true,
      ended: true,
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="quiz-my-badge"]').text()).toContain('错误')
    expect(wrapper.get('[data-testid="quiz-option-0"]').classes()).toContain('correct')
    expect(wrapper.get('[data-testid="quiz-option-1"]').classes()).toContain('wrong')
    expect(wrapper.get('[data-testid="quiz-option-2"]').classes()).toContain('correct')
    expect(wrapper.get('[data-testid="quiz-accuracy"]').text()).toContain('72.5%')
    expect(wrapper.get('[data-testid="quiz-analysis"]').text()).toContain('JPEG 为有损压缩')

    wrapper.unmount()
  })

  it('preserves typed checkin student_id & password across live popup_update_meta and retries on error', async () => {
    let attempt = 0
    const calls: Array<{ op: string; payload: Record<string, unknown> }> = []
    hostBridge.setMockHandler(async (op, payload) => {
      calls.push({ op, payload })
      if (op === 'submit') {
        attempt += 1
        if (attempt === 1) {
          return { ok: false, error: '学号或密码错误', allow_close: false }
        }
        return { ok: true, student_name: '林晓明', allow_close: true, auto_close_sec: 3 }
      }
      return { ok: true }
    })

    const wrapper = mount(InteractionApp)
    hostBridge.emitMockEvent('popup_show', {
      generation: 8,
      session_id: 601,
      session_type: 'checkin',
      title: '上午信息技术课签到',
      class_name: '高一(1)班',
      require_password: true,
      remaining_ms: 120000,
      allow_close: false,
    })
    await flushPromises()

    const idInput = wrapper.get('[data-testid="checkin-student-id"]')
    const pwInput = wrapper.get('[data-testid="checkin-password"]')
    await idInput.setValue('20260108')
    await pwInput.setValue('pass123')

    // Live meta update changes title, class_name, and countdown WITHOUT clearing typed inputs!
    hostBridge.emitMockEvent('popup_update_meta', {
      session_id: 601,
      title: '上午信息技术课签到（延时）',
      class_name: '高一(1)班 · 机房A',
      remaining_ms: 300000,
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="checkin-title"]').text()).toBe('上午信息技术课签到（延时）')
    expect(wrapper.get('[data-testid="checkin-class-name"]').text()).toBe('高一(1)班 · 机房A')
    expect(wrapper.get('[data-testid="countdown-pill"]').text()).toContain('5:00')
    expect((idInput.element as HTMLInputElement).value).toBe('20260108')
    expect((pwInput.element as HTMLInputElement).value).toBe('pass123')

    // First submit returns friendly error and keeps inputs editable
    await wrapper.get('[data-testid="checkin-submit-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="status-text"]').text()).toBe('学号或密码错误')
    expect((wrapper.get('[data-testid="close-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    // Retry with corrected password via Enter
    await pwInput.setValue('correctpw')
    await pwInput.trigger('keydown.enter')
    await flushPromises()

    const secondSubmit = calls.filter((c) => c.op === 'submit')[1]
    expect(secondSubmit.payload).toMatchObject({
      session_id: 601,
      session_type: 'checkin',
      student_id: '20260108',
      password: 'correctpw',
    })
    expect(wrapper.get('[data-testid="status-text"]').text()).toContain('签到成功：林晓明')
    expect((wrapper.get('[data-testid="close-btn"]').element as HTMLButtonElement).disabled).toBe(false)
    expect(wrapper.find('[data-testid="auto-close-chip"]').exists()).toBe(true)

    wrapper.unmount()
  })

  it('handles number_bomb multi-turn updates, spectator lock, and explosion close unlock', async () => {
    const calls: Array<{ op: string; payload: Record<string, unknown> }> = []
    hostBridge.setMockHandler(async (op, payload) => {
      calls.push({ op, payload })
      return { ok: true, allow_close: false, auto_close_sec: 0 }
    })

    const wrapper = mount(InteractionApp)
    hostBridge.emitMockEvent('popup_show', {
      generation: 9,
      session_id: 707,
      session_type: 'number_bomb',
      title: '中雷表演才艺',
      min_val: 1,
      max_val: 100,
      current_low: 1,
      current_high: 100,
      round_no: 1,
      turn_no: 1,
      current_device_id: 'dev-1',
      current_name: '张三',
      my_device_id: 'dev-1',
      is_my_turn: true,
      current_choices: [12, 25, 40, 62, 78, 91],
      turn_timeout_sec: 12,
      turn_remaining_ms: 12000,
      danger_level: 'normal',
      allow_close: false,
      ended: false,
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="header-badge"]').text()).toBe('数字炸弹')
    expect(wrapper.get('[data-testid="nb-range-text"]').text()).toContain('1')
    expect(wrapper.get('[data-testid="nb-range-text"]').text()).toContain('100')
    expect(wrapper.get('[data-testid="nb-my-turn-badge"]').text()).toContain('轮到你拆弹')
    expect((wrapper.get('[data-testid="close-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    // Pick 25 in turn 1
    await wrapper.get('[data-testid="nb-choice-25"]').trigger('click')
    await flushPromises()
    expect(calls.find((c) => c.op === 'submit')?.payload).toMatchObject({
      session_id: 707,
      session_type: 'number_bomb',
      action: 'number_bomb_pick',
      number: 25,
      turn_no: 1,
    })
    // Still locked until game ends
    expect((wrapper.get('[data-testid="close-btn"]').element as HTMLButtonElement).disabled).toBe(true)

    // Update to turn 2 (spectator mode: 李四's turn)
    hostBridge.emitMockEvent('popup_number_bomb_update', {
      session_id: 707,
      round_no: 1,
      turn_no: 2,
      current_low: 26,
      current_high: 100,
      current_device_id: 'dev-2',
      current_name: '李四',
      is_my_turn: false,
      current_choices: [30, 44, 50, 66, 79, 95],
      last_move: {
        turn_no: 1,
        round_no: 1,
        device_id: 'dev-1',
        name: '张三',
        number: 25,
        result: 'safe',
        low_before: 1,
        high_before: 100,
        low_after: 26,
        high_after: 100,
      },
      danger_level: 'normal',
      exploded: false,
      ended: false,
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="nb-watch-badge"]').text()).toContain('观战同步')
    expect(wrapper.get('[data-testid="nb-range-text"]').text()).toContain('26')
    expect(wrapper.get('[data-testid="nb-last-move"]').text()).toContain('张三')
    expect((wrapper.get('[data-testid="nb-choice-50"]').element as HTMLButtonElement).disabled).toBe(true)

    // Explosion ends session and unlocks close
    hostBridge.emitMockEvent('popup_number_bomb_update', {
      session_id: 707,
      round_no: 1,
      turn_no: 2,
      current_low: 50,
      current_high: 50,
      exploded: true,
      exploded_device_id: 'dev-2',
      exploded_name: '李四',
      exploded_number: 50,
      bomb: 50,
      ended: true,
      status: 'closed',
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="nb-boom-card"]').text()).toContain('李四')
    expect(wrapper.get('[data-testid="nb-boom-card"]').text()).toContain('50')
    expect((wrapper.get('[data-testid="close-btn"]').element as HTMLButtonElement).disabled).toBe(false)

    wrapper.unmount()
  })

  it('supports light scheme, turn cue transitions, final trap, mute toggle, and emoji-free number_bomb stage', async () => {
    applyColorScheme('light')
    const wrapper = mount(InteractionApp)
    try {
      hostBridge.emitMockEvent('popup_show', {
        generation: 10,
        session_id: 708,
        session_type: 'number_bomb',
        title: '中雷回答：TCP 三次握手',
        min_val: 1,
        max_val: 100,
        current_low: 48,
        current_high: 56,
        round_no: 2,
        turn_no: 7,
        current_device_id: 'dev-1',
        current_name: '林知夏',
        my_device_id: 'dev-1',
        is_my_turn: true,
        current_choices: [49, 51, 53, 55],
        turn_timeout_sec: 12,
        turn_remaining_ms: 3000,
        danger_level: 'critical',
        allow_close: false,
        ended: false,
      })
      await flushPromises()

      const stage = wrapper.get('[data-testid="number-bomb-stage"]')
      expect(stage.classes()).toContain('scheme-light')
      expect(stage.classes()).toContain('danger-critical')
      expect(stage.text()).not.toMatch(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u)
      expect(wrapper.get('[data-testid="nb-turn-cue"]').text()).toContain('轮到你拆弹')

      // Toggle mute button without emoji
      const muteBtn = wrapper.get('[data-testid="nb-mute-btn"]')
      expect(muteBtn.text()).toContain('音效已开')
      await muteBtn.trigger('click')
      expect(muteBtn.text()).toContain('已静音')

      // Hover keycap reveals ruler aim tag
      await wrapper.get('[data-testid="nb-choice-53"]').trigger('mouseenter')
      expect(stage.text()).toContain('落点 53')
      await wrapper.get('[data-testid="nb-choice-53"]').trigger('mouseleave')

      // Switch to spectator turn
      hostBridge.emitMockEvent('popup_number_bomb_update', {
        session_id: 708,
        round_no: 2,
        turn_no: 8,
        current_low: 53,
        current_high: 53,
        current_device_id: 'dev-2',
        current_name: '陈思远',
        is_my_turn: false,
        current_choices: [53],
        danger_level: 'final',
        is_final_trap: true,
        exploded: false,
        ended: false,
      })
      await flushPromises()

      expect(wrapper.get('[data-testid="nb-final-trap"]').text()).toContain('绝杀收口')
      expect(wrapper.get('[data-testid="nb-watch-badge"]').text()).toContain('观战同步')
      expect(wrapper.get('[data-testid="nb-turn-cue"]').text()).toContain('陈思远')

      // Teacher ends game early
      hostBridge.emitMockEvent('popup_number_bomb_update', {
        session_id: 708,
        exploded: false,
        ended: true,
        status: 'closed',
        bomb: 53,
      })
      await flushPromises()

      expect(wrapper.get('[data-testid="nb-closed-card"]').text()).toContain('53')
      expect((wrapper.get('[data-testid="close-btn"]').element as HTMLButtonElement).disabled).toBe(false)
    } finally {
      wrapper.unmount()
      applyColorScheme('dark')
    }
  })
})

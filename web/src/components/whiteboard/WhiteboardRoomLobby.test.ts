// @vitest-environment jsdom
import { defineComponent } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import WhiteboardRoomLobby from './WhiteboardRoomLobby.vue'

const api = vi.hoisted(() => ({ list: vi.fn(), classes: vi.fn(), create: vi.fn(), teacher: vi.fn(), manage: vi.fn() }))
vi.mock('@/api/whiteboardRooms', () => ({ roomsApi: api }))
const Select = defineComponent({ props: ['modelValue'], emits: ['update:modelValue', 'change'], template: '<div><slot /></div>' })
const Button = defineComponent({ props: ['disabled'], template: '<button :disabled="disabled"><slot /></button>' })
const stubs = { ElSelect: Select, ElButton: Button, ElOption: true, ElAlert: { props: ['title'], template: '<div>{{ title }}</div>' }, WhiteboardRoom: true }
const setup = () => mount(WhiteboardRoomLobby, { props: { boardId: 'board', revision: 3, canCreate: true }, global: { stubs } })
beforeEach(() => {
  vi.resetAllMocks()
  api.list.mockResolvedValue([])
  api.classes.mockResolvedValue([{ id: 7, title: '数学课', class_name: '一班', created_by: 'alice', expires_at: '' }])
  api.create.mockResolvedValue({ id: 'room' })
  api.teacher.mockReturnValue({ read: vi.fn(), send: vi.fn() })
})

describe('explicit class binding', () => {
  it('requires a deliberate selection and submits the selected class', async () => {
    const wrapper = setup(); await flushPromises()
    const create = wrapper.findAll('button').find(button => button.text() === '新建协作课堂')!
    expect(create.attributes('disabled')).toBeDefined()
    wrapper.findComponent(Select).vm.$emit('update:modelValue', 7)
    wrapper.findComponent(Select).vm.$emit('change', 7)
    await flushPromises()
    expect(wrapper.text()).toContain('不会自动验证班级成员身份')
    await create.trigger('click'); await flushPromises()
    expect(api.create).toHaveBeenCalledWith('board', 3, 7)
    wrapper.unmount()
  })
  it('allows an explicit unbound room without guessing the latest class', async () => {
    const wrapper = setup(); await flushPromises()
    wrapper.findComponent(Select).vm.$emit('update:modelValue', 0)
    wrapper.findComponent(Select).vm.$emit('change', 0)
    await flushPromises()
    expect(wrapper.text()).toContain('此房间不随下课结束')
    await wrapper.findAll('button').find(button => button.text() === '新建协作课堂')!.trigger('click')
    await flushPromises()
    expect(api.create).toHaveBeenCalledWith('board', 3, undefined)
    wrapper.unmount()
  })
  it('clears an ended selection instead of silently creating an unbound room', async () => {
    const wrapper = setup(); await flushPromises()
    wrapper.findComponent(Select).vm.$emit('update:modelValue', 7)
    await flushPromises()
    api.classes.mockResolvedValueOnce([])
    await wrapper.findAll('button').find(button => button.text() === '刷新课堂')!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('此前选择的课堂已结束或不可访问')
    expect(wrapper.findComponent(Select).props('modelValue')).toBeUndefined()
    expect(wrapper.findAll('button').find(button => button.text() === '新建协作课堂')!.attributes('disabled')).toBeDefined()
    expect(api.create).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})

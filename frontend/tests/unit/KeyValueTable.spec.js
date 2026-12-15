import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { ref, nextTick, h } from 'vue'
import KeyValueTable from '@/components/KeyValueTable.vue'
import { toRows, toObject } from '@/utils/serverState'

// 用父组件包一层，验证 v-model 双向绑定
function mountWithModel(initial, props = {}) {
  const model = ref(initial)
  const wrapper = mount({
    setup: () => () => h(KeyValueTable, {
      modelValue: model.value,
      'onUpdate:modelValue': (v) => { model.value = v },
      ...props
    })
  })
  return { wrapper, model }
}

const buttons = (wrapper) => wrapper.findAll('button')
const addButton = (wrapper) => buttons(wrapper).find(b => b.text().startsWith('+ 添加'))
const removeButtons = (wrapper) => buttons(wrapper).filter(b => b.text() === '删除')

describe('components/KeyValueTable', () => {
  it('按行渲染键 / 值输入框', () => {
    const { wrapper } = mountWithModel([{ key: 'a', value: '1' }, { key: 'b', value: '2' }])
    expect(wrapper.findAll('.kv-row')).toHaveLength(2)
    const inputs = wrapper.findAll('input')
    expect(inputs.map(i => i.element.value)).toEqual(['a', '1', 'b', '2'])
  })

  it('添加行：追加一条空键值（不改动原数组）', async () => {
    const initial = [{ key: 'a', value: '1' }]
    const { wrapper, model } = mountWithModel(initial, { addLabel: '标签' })
    expect(addButton(wrapper).text()).toBe('+ 添加标签')
    await addButton(wrapper).trigger('click')
    await nextTick()
    expect(model.value).toEqual([{ key: 'a', value: '1' }, { key: '', value: '' }])
    expect(initial).toHaveLength(1)
    expect(wrapper.findAll('.kv-row')).toHaveLength(2)
  })

  it('删除行：按下标移除', async () => {
    const { wrapper, model } = mountWithModel([
      { key: 'a', value: '1' }, { key: 'b', value: '2' }, { key: 'c', value: '3' }
    ])
    await removeButtons(wrapper)[1].trigger('click')
    await nextTick()
    expect(model.value.map(r => r.key)).toEqual(['a', 'c'])
  })

  it('编辑输入框直接写回行对象', async () => {
    const { wrapper, model } = mountWithModel([{ key: '', value: '' }])
    const [keyInput, valueInput] = wrapper.findAll('input')
    await keyInput.setValue('LOG_LEVEL')
    await valueInput.setValue('DEBUG')
    expect(toObject(model.value)).toEqual({ LOG_LEVEL: 'DEBUG' })
  })

  it('secret 模式下值输入框为密码框', () => {
    const { wrapper } = mountWithModel([{ key: 'TOKEN', value: 'x' }], { secret: true })
    const inputs = wrapper.findAll('input')
    expect(inputs[1].attributes('type')).toBe('password')
  })
})

describe('键值行 ↔ 对象转换（utils/serverState，KeyValueTable 的配套函数）', () => {
  it('toRows：对象转行，值统一转字符串，null 为空串', () => {
    expect(toRows({ a: 1, b: null, c: 'x' })).toEqual([
      { key: 'a', value: '1' }, { key: 'b', value: '' }, { key: 'c', value: 'x' }
    ])
    expect(toRows(null)).toEqual([])
  })

  it('toObject：空键过滤、键去首尾空格、后者覆盖前者', () => {
    expect(toObject([
      { key: ' a ', value: '1' },
      { key: '', value: 'ignored' },
      { key: '   ', value: 'ignored' },
      { key: 'b', value: undefined },
      { key: 'a', value: '2' }
    ])).toEqual({ a: '2', b: '' })
    expect(toObject(undefined)).toEqual({})
  })

  it('往返一致', () => {
    const obj = { REGION: 'sh', LEVEL: 'DEBUG' }
    expect(toObject(toRows(obj))).toEqual(obj)
  })
})

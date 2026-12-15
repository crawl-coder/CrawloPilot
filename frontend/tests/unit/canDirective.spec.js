import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { h, nextTick, ref, withDirectives } from 'vue'

vi.mock('@/api/auth', () => ({ getCurrentUser: vi.fn() }))

const { default: can } = await import('@/directives/can')
const { useUserStore } = await import('@/stores/user')

// v-can 的实现：无权限时把元素 display 设为 none（保留节点），有权限时恢复原 display。
// 用渲染函数挂载（测试环境不带模板编译器）
function mountCan(valueGetter, attrs = {}) {
  return mount({
    setup: () => () => withDirectives(h('button', attrs, 'x'), [[can, valueGetter()]])
  })
}

describe('directives/can (v-can)', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    const store = useUserStore()
    store.user = {
      platform_permissions: ['platform:users'],
      teams: [
        { id: 1, permissions: ['spider:write'] },
        { id: 2, permissions: ['task:run'] }
      ]
    }
    store.setCurrentTeam(1)
  })

  const display = (w) => w.find('button').element.style.display

  it('有权限：正常显示', () => {
    expect(display(mountCan(() => 'spider:write'))).toBe('')
  })

  it('无权限：隐藏（display: none）', () => {
    expect(display(mountCan(() => 'task:run'))).toBe('none')
  })

  it('对象写法按指定团队判断（team / teamId）', () => {
    expect(display(mountCan(() => ({ perm: 'task:run', team: 2 })))).toBe('')
    expect(display(mountCan(() => ({ perm: 'task:run', teamId: 1 })))).toBe('none')
  })

  it('平台权限与空值', () => {
    expect(display(mountCan(() => 'platform:users'))).toBe('')
    expect(display(mountCan(() => 'platform:alerts'))).toBe('none')
    expect(display(mountCan(() => null))).toBe('')
  })

  it('保留元素原有的 display，并在组件更新时重新计算', async () => {
    const perm = ref('task:run')
    const w = mountCan(() => perm.value, { style: 'display: inline-flex' })
    expect(display(w)).toBe('none')
    perm.value = 'spider:write'
    await nextTick()
    expect(display(w)).toBe('inline-flex')
  })

  it('切换当前团队后，组件更新时按新团队判断', async () => {
    const tick = ref(0)
    const w = mountCan(() => (tick.value, 'task:run'))
    expect(display(w)).toBe('none')
    useUserStore().setCurrentTeam(2)
    tick.value++
    await nextTick()
    expect(display(w)).toBe('')
  })
})

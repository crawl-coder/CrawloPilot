import { describe, it, expect, beforeEach, vi } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

vi.mock('@/api/auth', () => ({ getCurrentUser: vi.fn() }))

const { useUserStore } = await import('@/stores/user')

const USER = {
  username: 'alice',
  platform_permissions: ['platform:users', 'metrics:read'],
  teams: [
    { id: 1, name: 'A', permissions: ['spider:write', 'task:run'] },
    { id: 2, name: 'B', permissions: ['task:run', 'alert:write'] }
  ]
}

function makeStore({ user = USER, currentTeamId = null } = {}) {
  const store = useUserStore()
  store.user = user
  store.setCurrentTeam(currentTeamId)
  return store
}

describe('stores/user can(perm, teamId)', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
  })

  it('空权限码视为允许', () => {
    const store = makeStore()
    expect(store.can('')).toBe(true)
    expect(store.can(undefined)).toBe(true)
  })

  it('平台权限（platform:* 与 metrics:read）只看 platform_permissions', () => {
    const store = makeStore({ currentTeamId: 1 })
    expect(store.can('platform:users')).toBe(true)
    expect(store.can('metrics:read')).toBe(true)
    expect(store.can('platform:alerts')).toBe(false)
    // 指定团队也不影响平台权限的判断
    expect(store.can('platform:users', 2)).toBe(true)
  })

  it('指定团队：只看该团队的权限（支持字符串 id）', () => {
    const store = makeStore()
    expect(store.can('spider:write', 1)).toBe(true)
    expect(store.can('spider:write', 2)).toBe(false)
    expect(store.can('alert:write', '2')).toBe(true)
    expect(store.can('task:run', 99)).toBe(false)
  })

  it('未指定团队时按当前团队判断', () => {
    const store = makeStore({ currentTeamId: 2 })
    expect(store.can('alert:write')).toBe(true)
    expect(store.can('spider:write')).toBe(false)
  })

  it('无当前团队（全部团队）时：任意团队有该权限即可', () => {
    const store = makeStore({ currentTeamId: null })
    expect(store.currentTeamId).toBe(null)
    expect(store.can('spider:write')).toBe(true)
    expect(store.can('alert:write')).toBe(true)
    expect(store.can('project:delete')).toBe(false)
  })

  it('没有任何团队的用户：团队权限一律不可用', () => {
    const store = makeStore({ user: { username: 'bob', teams: [], platform_permissions: [] } })
    expect(store.can('spider:write')).toBe(false)
    expect(store.can('spider:write', 1)).toBe(false)
    expect(store.canAny('task:run')).toBe(false)
  })

  it('canAny / teamsWith', () => {
    const store = makeStore({ currentTeamId: 1 })
    expect(store.canAny('alert:write')).toBe(true)
    expect(store.canAny('platform:users')).toBe(true)
    expect(store.teamsWith('task:run').map(t => t.id)).toEqual([1, 2])
    expect(store.teamsWith('spider:write').map(t => t.id)).toEqual([1])
  })

  it('setCurrentTeam 持久化到 localStorage', () => {
    const store = makeStore()
    store.setCurrentTeam('2')
    expect(store.currentTeamId).toBe(2)
    expect(localStorage.getItem('currentTeamId')).toBe('2')
    store.setCurrentTeam(null)
    expect(localStorage.getItem('currentTeamId')).toBe(null)
  })
})

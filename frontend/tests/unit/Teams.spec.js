// Teams：新建团队后自动选中新团队（E2E 发现：此前刷新后仍停留在原来选中的团队）
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/api/auth', () => ({ getCurrentUser: vi.fn() }))
vi.mock('@/api/team', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    addTeamMember: vi.fn(), archiveTeam: vi.fn(), createTeam: vi.fn(), getTeamMembers: vi.fn(),
    getTeams: vi.fn(), removeTeamMember: vi.fn(), updateTeam: vi.fn(), updateTeamMember: vi.fn()
  }
})
vi.mock('@/api/user', () => ({ getUsers: vi.fn() }))
vi.mock('@/api/project', () => ({ getProjects: vi.fn() }))
vi.mock('@/api/spider', () => ({ getSpiders: vi.fn() }))
vi.mock('@/api/server', () => ({ getServers: vi.fn() }))
vi.mock('@/api/alert', () => ({ getAlertChannels: vi.fn() }))
vi.mock('@/api/monitoring', () => ({ getDashboardData: vi.fn() }))

const teamApi = await import('@/api/team')
const authApi = await import('@/api/auth')
const { useUserStore } = await import('@/stores/user')
const { default: Teams } = await import('@/views/Teams.vue')

const DEFAULT = { id: 1, name: '默认团队', slug: 'default', my_role: 'owner', member_count: 1, permissions: ['team:write', 'team:members'] }
const NEW = { id: 7, name: '新团队', slug: 'new', my_role: 'owner', member_count: 1, permissions: ['team:write', 'team:members'] }

describe('views/Teams', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    const me = { is_superuser: true, platform_permissions: ['platform:teams', 'platform:users'], teams: [{ ...DEFAULT, role: 'owner' }] }
    useUserStore().user = me
    authApi.getCurrentUser.mockResolvedValue(me)
    teamApi.getTeamMembers.mockResolvedValue([])
  })

  it('新建团队后选中新团队', async () => {
    teamApi.getTeams.mockResolvedValueOnce([DEFAULT]).mockResolvedValue([DEFAULT, NEW])
    teamApi.createTeam.mockResolvedValue(NEW)
    const wrapper = mount(Teams, { global: { stubs: { SecretManager: true, SharedGitCredentialCard: true } } })
    await flushPromises()
    expect(wrapper.find('.team-name').text()).toBe('默认团队')

    wrapper.vm.$.setupState.teamForm.name = '新团队'
    await wrapper.vm.$.setupState.handleSaveTeam()
    await flushPromises()

    expect(teamApi.createTeam).toHaveBeenCalledWith({ name: '新团队', description: '' })
    expect(wrapper.find('.team-name').text()).toBe('新团队')
    expect(teamApi.getTeamMembers).toHaveBeenLastCalledWith(7)
  })

  it('编辑团队后仍停留在当前团队', async () => {
    teamApi.getTeams.mockResolvedValue([DEFAULT, NEW])
    teamApi.updateTeam.mockResolvedValue({ ...DEFAULT })
    const wrapper = mount(Teams, { global: { stubs: { SecretManager: true, SharedGitCredentialCard: true } } })
    await flushPromises()
    const state = wrapper.vm.$.setupState
    state.openTeamDialog(DEFAULT)
    state.teamForm.description = 'x'
    await state.handleSaveTeam()
    await flushPromises()
    expect(teamApi.updateTeam).toHaveBeenCalledWith(1, { name: '默认团队', description: 'x', slug: 'default' })
    expect(wrapper.find('.team-name').text()).toBe('默认团队')
  })
})

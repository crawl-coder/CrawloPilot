// ProjectDetail 拆分后的父子协作冒烟测试：项目加载、各页签数据加载、?tab= 深链、Git 同步轮询结束后统一刷新
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const route = { params: { id: '5' }, query: {} }
vi.mock('vue-router', () => ({
  useRoute: () => route,
  useRouter: () => ({ push: vi.fn(), back: vi.fn() })
}))
vi.mock('@/api/auth', () => ({ getCurrentUser: vi.fn() }))
vi.mock('@/api/project', () => ({ getProject: vi.fn(), updateProject: vi.fn() }))
vi.mock('@/api/spider', () => ({ getSpiders: vi.fn(), updateSpider: vi.fn() }))
vi.mock('@/api/git-credential', () => ({ getGitCredentials: vi.fn() }))
vi.mock('@/api/revision', () => ({
  listRevisions: vi.fn(), getRevision: vi.fn(), getRevisionEvents: vi.fn(), publishRevision: vi.fn(),
  discoverProject: vi.fn(), syncProject: vi.fn(), getProjectJob: vi.fn(), listProjectJobs: vi.fn(),
  uploadRevision: vi.fn()
}))

const projectApi = await import('@/api/project')
const spiderApi = await import('@/api/spider')
const revisionApi = await import('@/api/revision')
const credentialApi = await import('@/api/git-credential')
const { useUserStore } = await import('@/stores/user')
const { default: ProjectDetail } = await import('@/views/ProjectDetail.vue')
const { default: can } = await import('@/directives/can')

const PROJECT = {
  id: 5, name: 'demo', team_id: 1, source_type: 'git', git_url: 'https://git.example.com/a/b.git',
  git_ref: 'main', current_revision_id: 11, status: 'active'
}

const stubs = {
  RevisionFileBrowser: true, SecretManager: true, RunDialog: true, SpiderFormDialog: true, RuntimeConfigForm: true
}

function mountPage() {
  return mount(ProjectDetail, {
    global: { directives: { can }, stubs, mocks: { $router: { back: vi.fn(), push: vi.fn() } } }
  })
}

describe('views/ProjectDetail（拆分后）', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    const store = useUserStore()
    store.user = { platform_permissions: [], teams: [{ id: 1, name: 'T', permissions: ['project:write', 'code:write'] }] }
    route.query = {}
    projectApi.getProject.mockResolvedValue({ ...PROJECT })
    revisionApi.getRevision.mockResolvedValue({ id: 11, seq: 3, digest: 'abcdef0123456789', events: [] })
    revisionApi.listRevisions.mockResolvedValue({ items: [{ id: 11, seq: 3, is_current: true, status: 'ready' }], total: 1, current_revision_id: 11 })
    spiderApi.getSpiders.mockResolvedValue({ items: [{ id: 1, name: 's1' }], total: 1 })
    credentialApi.getGitCredentials.mockResolvedValue([])
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('挂载时加载项目、当前版本、版本列表与爬虫，标题显示当前版本', async () => {
    const w = mountPage()
    await flushPromises()
    expect(projectApi.getProject).toHaveBeenCalledWith('5', { silent: true })
    expect(revisionApi.getRevision).toHaveBeenCalledWith('5', 11)
    expect(revisionApi.listRevisions).toHaveBeenCalledTimes(1)
    expect(spiderApi.getSpiders).toHaveBeenCalledTimes(1)
    expect(w.text()).toContain('demo')
    expect(w.text()).toContain('当前版本 #3 · abcdef012345')
    // 设置页签已按项目回填表单
    const nameInput = w.findAll('input').find(i => i.element.value === 'demo')
    expect(nameInput).toBeTruthy()
  })

  it('项目不存在（404 / 已删除）：显示空状态，不渲染页签、不再加载版本与爬虫', async () => {
    projectApi.getProject.mockRejectedValue({ isAxiosError: true, config: { silent: true }, response: { status: 404 } })
    const w = mountPage()
    await flushPromises()
    expect(w.text()).toContain('项目不存在或已删除')
    expect(w.text()).toContain('返回项目列表')
    expect(w.find('.workspace-tabs').exists()).toBe(false)
    expect(revisionApi.listRevisions).not.toHaveBeenCalled()
    expect(spiderApi.getSpiders).not.toHaveBeenCalled()
  })

  it('?tab=settings 深链：挂载时加载凭据', async () => {
    route.query = { tab: 'settings' }
    mountPage()
    await flushPromises()
    expect(credentialApi.getGitCredentials).toHaveBeenCalledTimes(1)
  })

  it('Git 同步：轮询作业直到结束，然后刷新项目、版本与爬虫', async () => {
    vi.useFakeTimers()
    revisionApi.syncProject.mockResolvedValue({ id: 9, status: 'pending' })
    revisionApi.getProjectJob
      .mockResolvedValueOnce({ id: 9, status: 'running' })
      .mockResolvedValueOnce({ id: 9, status: 'succeeded', message: 'ok' })
    const w = mountPage()
    await flushPromises()
    const syncBtn = w.findAll('button').find(b => b.text().includes('从 Git 同步'))
    await syncBtn.trigger('click')
    await flushPromises()
    expect(revisionApi.syncProject).toHaveBeenCalledWith('5')
    projectApi.getProject.mockClear()
    revisionApi.listRevisions.mockClear()
    spiderApi.getSpiders.mockClear()
    await vi.advanceTimersByTimeAsync(1500)
    expect(revisionApi.getProjectJob).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1500)
    expect(revisionApi.getProjectJob).toHaveBeenCalledTimes(2)
    await flushPromises()
    expect(projectApi.getProject).toHaveBeenCalledTimes(1)
    expect(revisionApi.listRevisions).toHaveBeenCalledTimes(1)
    expect(spiderApi.getSpiders).toHaveBeenCalledTimes(1)
    // 作业结束后停止轮询
    await vi.advanceTimersByTimeAsync(10000)
    expect(revisionApi.getProjectJob).toHaveBeenCalledTimes(2)
    w.unmount()
  })
})

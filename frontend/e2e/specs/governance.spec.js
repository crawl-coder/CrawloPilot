// 升级待办：各项计数与总数一致、按团队筛选、条目跳转；团队 maintainer 只看本团队
import { expect, uniqName, Api, loginWithToken } from '../fixtures/index.js'
import { test, uniqIdent, pickOption as chooseOption } from '../fixtures/admin-helpers.js'

const PASSWORD = 'E2e-Passw0rd-1'

const todoCard = (page, title) => page.locator('.todo-card').filter({ has: page.locator('.title', { hasText: title }) })

/** 在新团队里造出三类待办：无版本项目、未绑定渠道的启用规则、未绑定 host 的团队 Git 凭据 */
async function seedTodos(api) {
  const team = await api.post('/teams', { name: uniqName('gov') })
  const project = await api.createProject({ name: uniqName('govp'), teamId: team.id })
  const rule = await api.post('/alerts/rules', { name: uniqName('govr'), rule_type: 'run_failed', team_id: team.id, scope_type: 'team' })
  const cred = await api.post('/git-credentials', {
    name: uniqName('govc'), scope: 'team', team_id: team.id, auth_type: 'password', username: 'bot', password: 'x-token'
  })
  return { team, project, rule, cred }
}

/** 页面显示的总数 */
async function pageTotal(page) {
  return Number((await page.locator('.filters .total').innerText()).match(/共 (\d+) 项/)[1])
}

/** 卡片计数之和与总数的差（重新加载过程中可能短暂不一致，用 expect.poll 等到一致） */
async function countMismatch(page) {
  return (await sumCardCounts(page)) - (await pageTotal(page))
}

/** 页面上各卡片计数之和 */
async function sumCardCounts(page) {
  const counts = await page.locator('.todo-card .card-header .el-tag').allInnerTexts()
  return counts.reduce((s, c) => s + Number(c.trim()), 0)
}

test.describe('升级待办', () => {
  test('全平台视图：各项计数之和等于总数；按团队筛选后看到本团队待办并可跳转', async ({ adminPage: page, api }) => {
    const { team, project, rule, cred } = await seedTodos(api)
    await api.createUser({ username: uniqIdent('govu'), password: PASSWORD, mustChange: true })

    await page.goto('/governance/todos')
    await expect(page.getByRole('heading', { name: '升级待办' })).toBeVisible()
    await expect(page.locator('.page-subtitle')).toContainText('全平台')
    await expect(page.locator('.page-subtitle')).toContainText('旧执行器 已关闭')
    await expect(page.locator('.todo-card')).toHaveCount(7)
    await expect(page.locator('.filters .total')).toContainText(/共 \d+ 项待处理/)
    await expect.poll(() => countMismatch(page)).toBe(0)
    // 必须改密的用户至少有刚建的一个
    const pwdCard = todoCard(page, '弱口令 / 必须改密的用户')
    const mustChange = Number(await pwdCard.locator('.counts b').first().innerText())
    expect(mustChange).toBeGreaterThanOrEqual(1)

    // 按团队筛选
    await chooseOption(page, page.locator('.filters .el-select'), team.name)
    const projCard = todoCard(page, '没有当前版本的项目')
    await expect(projCard.locator('.card-header .el-tag')).toHaveText('1')
    await expect(projCard.locator('.el-table__body tr')).toHaveCount(1)
    await expect(projCard).toContainText(project.name)
    await expect(projCard).toContainText(team.name)
    await expect(todoCard(page, '未绑定任何通知渠道的启用告警规则')).toContainText(rule.name)
    await expect(todoCard(page, '未绑定主机（host 为空）的 Git 凭据')).toContainText(cred.name)
    await expect.poll(() => countMismatch(page)).toBe(0)
    // 与接口一致（同一团队筛选）
    const apiData = await api.get(`/governance/todos?team_id=${team.id}`)
    expect(apiData.items.find((i) => i.key === 'projects_without_revision').count).toBe(1)

    // 点击项目名跳转项目工作台
    await projCard.getByRole('link', { name: project.name }).click()
    await expect(page).toHaveURL(new RegExp(`/projects/${project.id}$`))
  })

  test('团队 maintainer 只看本团队的待办', async ({ page, api }) => {
    const { team, project } = await seedTodos(api)
    const other = await api.createProject({ name: uniqName('govother') })
    const username = uniqIdent('govm')
    await api.createUser({ username, password: PASSWORD, teamId: team.id, role: 'maintainer' })
    const m = await Api.login(username, PASSWORD)

    await loginWithToken(page, m.token, '/governance/todos')
    await expect(page.getByRole('heading', { name: '升级待办' })).toBeVisible()
    await expect(page.locator('.page-subtitle')).toContainText('只显示你有 audit:read 的团队')
    const projCard = todoCard(page, '没有当前版本的项目')
    await expect(projCard).toContainText(project.name)
    await expect(projCard).not.toContainText(other.name)
    // 侧边栏"系统管理"下有"安全审计""升级待办"，没有"用户管理"（maintainer 无 platform:users）
    await expect(page.locator('.el-aside').getByText('系统管理')).toBeVisible()
    await expect(page.locator('.el-aside').getByText('升级待办')).toBeVisible()
    await expect(page.locator('.el-aside').getByText('安全审计')).toBeVisible()
    await expect(page.locator('.el-aside').getByText('用户管理')).toHaveCount(0)
  })

  test('普通 developer 无权访问升级待办（跳回仪表盘）', async ({ page, api }) => {
    const username = uniqIdent('govd')
    await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId(), role: 'developer' })
    const d = await Api.login(username, PASSWORD)
    await loginWithToken(page, d.token, '/governance/todos')
    await expect(page).toHaveURL(/\/dashboard/)
    await expect(page.locator('.el-aside').getByText('升级待办')).toHaveCount(0)
  })
})

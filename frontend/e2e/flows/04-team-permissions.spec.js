// 流程 4（团队与权限）：管理员建用户 → 加入团队为 viewer → 以该用户登录：能看不能运行（按钮隐藏，直接调接口 403）
// → 提升为 developer → 可以运行
import { test, expect, expectMessage, chooseOption, dialog, formItem, tableRow, Api, uniqName } from '../fixtures/index.js'
import { uniqIdent } from '../fixtures/admin-helpers.js'
import { runHeaderStatus } from '../fixtures/flow-helpers.js'

const INITIAL_PASSWORD = 'E2e-Init-Passw0rd'
const PASSWORD = 'E2e-Flow-Passw0rd'

async function selectTeam(page, name) {
  await page.locator('.el-col').first().locator('.el-table__body tr').filter({ hasText: name }).first().click()
  await expect(page.locator('.team-name')).toHaveText(name)
}

test('团队与权限：viewer 只读 → developer 可运行', async ({ browser, adminPage: page, api }) => {
  test.setTimeout(180_000)
  // 前置：独立团队 + 该团队的项目与爬虫
  const teamName = uniqName('flow-team')
  const team = await api.post('/teams', { name: teamName })
  const seed = await api.seedProject({ name: uniqName('flow-perm'), teamId: team.id, spiders: [{ name: 'perm_ok', kind: 'ok' }] })
  const spider = seed.spiders.perm_ok
  const username = uniqIdent('perm')

  // 1. 管理员在用户管理里建用户（首次登录须改密，不加团队）
  await page.goto('/users')
  await page.getByRole('button', { name: '创建用户' }).click()
  const udlg = dialog(page, '创建用户')
  await formItem(udlg, '用户名').locator('input').fill(username)
  await formItem(udlg, '密码').locator('input').fill(INITIAL_PASSWORD)
  await udlg.getByRole('button', { name: '确定' }).click()
  await expectMessage(page, '创建成功')
  const user = api.items(await api.get(`/users?username=${username}`)).find((u) => u.username === username)
    || api.items(await api.get('/users?limit=200')).find((u) => u.username === username)
  expect(user).toBeTruthy()

  // 2. 团队页：加入团队为 viewer
  await page.goto('/teams')
  await selectTeam(page, teamName)
  const pane = page.locator('.el-tab-pane:visible')
  const userSelect = pane.locator('.members-toolbar .el-select').first()
  await chooseOption(page, userSelect, `${username}（#${user.id}）`, username)
  await chooseOption(page, pane.locator('.members-toolbar .el-select').nth(1), '只读（viewer）')
  await pane.getByRole('button', { name: '添加成员' }).click()
  await expectMessage(page, '已添加')
  await expect(tableRow(pane, username).locator('.el-select')).toContainText('只读（viewer）')

  // 3. 以该用户在另一个浏览器上下文登录（登录页 → 首次改密）
  const ctx = await browser.newContext()
  const up = await ctx.newPage()
  try {
    await up.goto('/login')
    await up.getByPlaceholder('用户名或手机号').fill(username)
    await up.getByPlaceholder('密码').fill(INITIAL_PASSWORD)
    await up.getByRole('button', { name: '登录' }).click()
    await expect(up).toHaveURL(/\/change-password/)
    await up.getByLabel('当前密码').fill(INITIAL_PASSWORD)
    await up.getByLabel('新密码', { exact: true }).fill(PASSWORD)
    await up.getByLabel('确认新密码').fill(PASSWORD)
    await up.getByRole('button', { name: '保存' }).click()
    await expect(up).not.toHaveURL(/\/change-password/)

    // viewer：能看到爬虫与详情，看不到运行 / 删除按钮
    await up.goto('/spiders')
    await expect(up.getByText('perm_ok').first()).toBeVisible()
    await up.goto(`/spiders/${spider.id}`)
    await expect(up.locator('.top-bar-right')).toContainText('前往项目')
    await expect(up.getByRole('button', { name: '运行', exact: true })).toHaveCount(0)
    await expect(up.getByRole('button', { name: '删除' })).toHaveCount(0)
    // 侧边栏没有系统管理 / 服务器
    await expect(up.getByText('系统管理')).toHaveCount(0)

    // 直接调接口：403
    const userApi = await Api.login(username, PASSWORD)
    const denied = await userApi.raw('POST', '/runs', { spider_id: spider.id, target: { any: true } })
    expect(denied.status).toBe(403)

    // 4. 管理员把角色提升为 developer
    await chooseOption(page, tableRow(pane, username).locator('.el-select'), '开发（developer）')
    await expectMessage(page, '角色已更新')

    // 5. 用户刷新后可以运行
    await up.reload()
    const runBtn = up.getByRole('button', { name: '运行', exact: true })
    await expect(runBtn).toBeVisible()
    await runBtn.click()
    const rdlg = up.locator('.el-dialog:visible').filter({ hasText: '运行爬虫 -' })
    await rdlg.getByRole('button', { name: '确认运行' }).click()
    await expect(up).toHaveURL(/\/tasks\/\d+/)
    await expect(runHeaderStatus(up)).toHaveText('成功', { timeout: 90_000 })
    const runId = Number(up.url().match(/\/tasks\/(\d+)/)[1])
    const run = await api.get(`/runs/${runId}`)
    expect(run.triggered_by).toBe(user.id)
    // developer 仍不能删除爬虫（spider:delete 需 maintainer）
    await up.goto(`/spiders/${spider.id}`)
    await expect(up.getByRole('button', { name: '删除' })).toHaveCount(0)
  } finally {
    await ctx.close()
  }
})

// 流程 7（API Token）：个人中心建 Token → 用 Token 调 /api/v1/runs 创建运行 → 界面上看到该运行 → 吊销后再调返回 401
import { test, expect, expectMessage, dialog, formItem, confirmBox, tableRow, Api, loginWithToken, uniqName } from '../fixtures/index.js'
import { uniqIdent } from '../fixtures/admin-helpers.js'
import { taskRow, runHeaderStatus } from '../fixtures/flow-helpers.js'

const PASSWORD = 'E2e-Passw0rd-1'

test('API Token：新建 → 调接口创建运行 → 界面可见 → 吊销后 401', async ({ page, api, stack }) => {
  // 前置：developer 用户 + 一个可运行的爬虫
  const username = uniqIdent('tok')
  const user = await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId(), role: 'developer' })
  const seed = await api.seedProject({ name: uniqName('flow-tok'), spiders: [{ name: 'tok_ok', kind: 'ok' }] })
  const spiderId = seed.spiders.tok_ok.id
  const userApi = await Api.login(username, PASSWORD)
  await loginWithToken(page, userApi.token, '/profile')

  // 1. 个人中心新建 Token（明文只显示一次）
  const card = page.locator('.el-card').filter({ hasText: 'API Token' }).first()
  await card.getByRole('button', { name: '新建 Token' }).click()
  const dlg = dialog(page, '新建 API Token')
  await formItem(dlg, '名称').locator('input').fill('e2e-flow-ci')
  await dlg.getByRole('button', { name: '创建' }).click()
  const plain = await dlg.locator('.token-plain input').inputValue()
  expect(plain).toMatch(/^cpt_/)
  await dlg.getByRole('button', { name: '完成' }).click()
  await expect(tableRow(card, 'e2e-flow-ci')).toContainText('有效')

  // 2. 用 Token 调接口创建运行
  const tokenApi = new Api(stack.backendUrl, plain)
  const created = await tokenApi.raw('POST', '/runs', { spider_id: spiderId, target: { server_id: stack.serverId } })
  expect(created.status).toBe(201)
  const runId = created.data.id
  expect(created.data.triggered_by).toBe(user.id)

  // 3. 界面：任务列表出现该运行并成功，详情可打开
  await page.goto('/tasks')
  const row = taskRow(page, runId)
  await expect(row).toBeVisible()
  await expect(async () => {
    await page.getByRole('button', { name: '刷新' }).click()
    await expect(row).toContainText('成功', { timeout: 2000 })
  }).toPass({ timeout: 90_000 })
  await row.locator('.clickable').first().click()
  await expect(runHeaderStatus(page)).toHaveText('成功')

  // 4. 吊销 → 再调返回 401
  await page.goto('/profile')
  await tableRow(card, 'e2e-flow-ci').getByRole('button', { name: '吊销' }).click()
  await confirmBox(page)
  await expectMessage(page, '已吊销')
  await expect(tableRow(card, 'e2e-flow-ci')).toContainText('已吊销')
  const after = await tokenApi.raw('POST', '/runs', { spider_id: spiderId, target: { server_id: stack.serverId } })
  expect(after.status).toBe(401)
  // 登录会话不受影响
  expect((await userApi.raw('GET', '/auth/me')).status).toBe(200)
})

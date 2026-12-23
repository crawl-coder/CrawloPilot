// 流程 12（团队 A / B 隔离）：A 团队的项目 / 爬虫 / 运行 / 调度 / 密钥 / 告警渠道对 B 团队成员不可见，
// 跨团队直接打开详情链接显示"不存在"（接口 404，不泄露存在性）；A 团队成员能正常看到
import { test, expect, poll, uniqName, loginWithToken, Api, tableRow } from '../fixtures/index.js'
import { uniqIdent, uniqWebhook } from '../fixtures/admin-helpers.js'

const PASSWORD = 'E2e-Passw0rd-1'

test('团队 A / B 隔离：列表不可见、跨团队链接 404', async ({ browser, api }) => {
  test.setTimeout(180_000)
  const teamA = await api.post('/teams', { name: uniqName('isoA') })
  const teamB = await api.post('/teams', { name: uniqName('isoB') })
  const ua = uniqIdent('ua')
  const ub = uniqIdent('ub')
  await api.createUser({ username: ua, password: PASSWORD, teamId: teamA.id, role: 'developer' })
  await api.createUser({ username: ub, password: PASSWORD, teamId: teamB.id, role: 'maintainer' })

  // A 团队的资源：项目 + 爬虫 + 一次运行 + 调度 + 项目密钥 + 告警渠道
  const spider = uniqIdent('iso')
  const projName = uniqName('isoproj')
  const seed = await api.seedProject({ name: projName, teamId: teamA.id, spiders: [{ name: spider, kind: 'ok' }] })
  const spiderId = seed.spiders[spider].id
  const run = await api.startRun(spiderId)
  await api.waitRun(run.id)
  const sched = await api.post('/schedules', {
    spider_id: spiderId, name: uniqName('isos'), schedule_type: 'interval', interval_seconds: 3600, enabled: false, target: { any: true }
  })
  const secretName = `ISO_${uniqIdent('s').toUpperCase()}`
  await api.post('/secrets', { name: secretName, value: 'iso-value', project_id: seed.project.id })
  const channelName = uniqName('isoch')
  await api.post('/alerts/channels', { name: channelName, channel_type: 'webhook', team_id: teamA.id, config: { url: uniqWebhook('iso').url } })

  const apiA = await Api.login(ua, PASSWORD)
  const apiB = await Api.login(ub, PASSWORD)

  // ---------- B：界面上全都看不到 ----------
  const ctxB = await browser.newContext()
  const pageB = await ctxB.newPage()
  await loginWithToken(pageB, apiB.token, '/projects')
  await expect(pageB.locator('.el-table')).toBeVisible()
  await expect(pageB.locator('.el-table__body tr').filter({ hasText: projName })).toHaveCount(0)
  await pageB.goto('/spiders')
  await expect(pageB.getByText(spider)).toHaveCount(0)
  await pageB.goto('/tasks')
  await expect(pageB.locator('.tasks-container .el-table')).toBeVisible()
  await expect(pageB.locator('.el-table__body tr').filter({ hasText: spider })).toHaveCount(0)
  await pageB.goto('/schedules')
  await expect(pageB.locator('.el-table__body tr').filter({ hasText: spider })).toHaveCount(0)
  await pageB.goto('/alerts/channels')
  await expect(pageB.getByRole('heading', { name: '通知渠道' })).toBeVisible()
  await expect(pageB.locator('.el-table__body tr').filter({ hasText: channelName })).toHaveCount(0)
  // 团队切换器里没有 A 团队
  await expect(pageB.locator('.el-header')).not.toContainText(teamA.name)

  // 跨团队直接打开链接：项目详情显示"不存在"，爬虫 / 运行详情提示资源不存在，且不渲染 A 的数据
  await pageB.goto(`/projects/${seed.project.id}`)
  await expect(pageB.getByText('项目不存在或已删除')).toBeVisible()
  await expect(pageB.locator('body')).not.toContainText(projName)
  await pageB.goto(`/spiders/${spiderId}`)
  await expect(pageB.locator('.el-message--error').first()).toBeVisible()
  await expect(pageB.locator('.el-main')).not.toContainText(projName)
  await pageB.goto(`/tasks/${run.id}`)
  await expect(pageB.locator('.el-message--error').first()).toBeVisible()
  await expect(pageB.locator('.el-main')).not.toContainText(spider)

  // 接口层面：一律 404（不是 403，不泄露存在性）；列表里没有
  for (const p of [`/projects/${seed.project.id}`, `/spiders/${spiderId}`, `/runs/${run.id}`, `/schedules/${sched.id}`]) {
    expect((await apiB.raw('GET', p)).status, p).toBe(404)
  }
  expect((await apiB.raw('POST', '/runs', { spider_id: spiderId, target: { any: true } })).status).toBe(404)
  expect(apiB.items(await apiB.get('/secrets')).find((s) => s.name === secretName)).toBeUndefined()
  expect(apiB.items(await apiB.get('/runs?limit=100')).find((r) => r.id === run.id)).toBeUndefined()
  await ctxB.close()

  // ---------- A：都能看到 ----------
  const ctxA = await browser.newContext()
  const pageA = await ctxA.newPage()
  await loginWithToken(pageA, apiA.token, '/projects')
  await expect(tableRow(pageA, projName)).toBeVisible()
  await pageA.goto(`/projects/${seed.project.id}`)
  await expect(pageA.locator('.page-title')).toHaveText(projName)
  await pageA.goto(`/tasks/${run.id}`)
  await expect(pageA.locator('.el-page-header')).toContainText(`任务 #${run.id}`)
  await expect(pageA.locator('.el-descriptions').first()).toContainText(spider)
  await poll(async () => (await apiA.raw('GET', `/schedules/${sched.id}`)).status === 200, { what: 'A 可见调度' })
  await ctxA.close()
})

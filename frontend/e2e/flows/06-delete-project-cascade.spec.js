// 流程 6（删除项目级联）：带启用调度的项目被删除 → 调度停用、项目详情 404 / 列表消失、运行历史仍可查
import { test, expect, expectMessage, uniqName } from '../fixtures/index.js'
import { uniqIdent } from '../fixtures/admin-helpers.js'
import { confirmMessageBox, scheduleRow, taskRow, runHeaderStatus } from '../fixtures/flow-helpers.js'

test('删除项目级联：调度停用、详情 404、列表消失、运行历史保留', async ({ adminPage: page, api }) => {
  const spider = uniqIdent('cas')
  const seed = await api.seedProject({ name: uniqName('flow-del'), spiders: [{ name: spider, kind: 'ok' }] })
  const spiderId = seed.spiders[spider].id
  // 前置：一次成功运行 + 一个启用中的间隔调度（60 分钟，不会在用例内自动触发）
  const run = await api.startRun(spiderId)
  expect((await api.waitRun(run.id)).status).toBe('success')
  const sched = await api.post('/schedules', {
    spider_id: spiderId, schedule_type: 'interval', interval_seconds: 3600, enabled: true, target: { any: true }
  })
  expect(sched.enabled).toBe(true)
  await page.goto('/schedules')
  await expect(scheduleRow(page, spider).locator('.el-switch')).toHaveClass(/is-checked/)

  // 界面删除项目
  await page.goto('/projects')
  const row = page.locator('.el-table__body tr').filter({ hasText: seed.project.name }).first()
  await row.getByRole('button', { name: '删除' }).click()
  await confirmMessageBox(page, '确定')
  await expectMessage(page, '删除成功')
  await expect(page.locator('.el-table__body tr').filter({ hasText: seed.project.name })).toHaveCount(0)

  // 项目详情：接口 404，页面提示错误
  expect((await api.raw('GET', `/projects/${seed.project.id}`)).status).toBe(404)
  await page.goto(`/projects/${seed.project.id}`)
  // 回归：此前显示两条英文 "Project not found" 提示与空白页签；现在是明确的空状态
  await expect(page.getByText('项目不存在或已删除')).toBeVisible()
  await expect(page.locator('.workspace-tabs')).toHaveCount(0)
  await expect(page.locator('.el-message--error')).toHaveCount(0)
  await page.getByRole('button', { name: '返回项目列表' }).click()
  await expect(page).toHaveURL(/\/projects$/)

  // 调度：已停用（或随项目删除），不会再触发；也不能重新启用
  const s = await api.raw('GET', `/schedules/${sched.id}`)
  if (s.status === 200) {
    expect(s.data.enabled).toBe(false)
    const reenable = await api.raw('POST', `/schedules/${sched.id}/enable`)
    expect(reenable.status).toBeGreaterThanOrEqual(400)
  } else {
    expect(s.status).toBe(404)
  }
  await page.goto('/schedules')
  const srow = scheduleRow(page, spider)
  if (await srow.count()) await expect(srow.locator('.el-switch')).not.toHaveClass(/is-checked/)

  // 爬虫列表中不再出现；不能再创建运行
  const blocked = await api.raw('POST', '/runs', { spider_id: spiderId, target: { any: true } })
  expect(blocked.status).toBeGreaterThanOrEqual(400)

  // 运行历史仍可查：任务列表与详情
  await page.goto('/tasks')
  await expect(taskRow(page, run.id)).toContainText(spider)
  await expect(taskRow(page, run.id)).toContainText('成功')
  await page.goto(`/tasks/${run.id}`)
  await expect(runHeaderStatus(page)).toHaveText('成功')
  await expect(page.locator('body')).toContainText(seed.project.name)
})

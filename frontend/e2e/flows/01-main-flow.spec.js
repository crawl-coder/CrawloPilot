// 流程 1（主流程）：创建项目（上传演示项目）→ 发布版本 → 爬虫自动出现 → 运行（目标 = 本机服务器）→ 任务列表转为成功
// → 运行详情日志与统计（条目 > 0）→ 为该爬虫建间隔调度 → 立即执行 / 调度器按间隔触发 → 触发记录 → 调度运行成功 → 停用调度
import { test, expect, expectMessage, poll, rowWithCell } from '../fixtures/index.js'
import { makeZip } from '../fixtures/projects-helpers.js'
import { uniqIdent } from '../fixtures/admin-helpers.js'
import {
  createUploadProjectViaUi, uploadAndPublish, openTab, projectSpiderRow, dialogByTitle, taskRow,
  runHeaderStatus, openScheduleCreate, scheduleRow
} from '../fixtures/flow-helpers.js'

test('主流程：项目 → 发布 → 运行 → 任务成功 → 日志统计 → 调度 → 调度运行成功 → 停用', async ({ adminPage: page, api, stack }) => {
  test.setTimeout(240_000)
  const spider = uniqIdent('main')
  let scheduleId
  try {
    // 1. 创建上传型项目并上传、发布 v1
    const projectName = await createUploadProjectViaUi(page)
    const { pkg, zip } = makeZip([{ name: spider, kind: 'ok' }])
    await uploadAndPublish(page, zip, 1, '主流程 v1')

    // 2. 爬虫自动出现
    await openTab(page, '爬虫')
    const row = projectSpiderRow(page, pkg, spider)
    await expect(row).toBeVisible()
    await expect(row).toContainText('启用')

    // 3. 运行：对话框默认目标为在线的本机服务器
    await row.getByRole('button', { name: '运行' }).click()
    const runDlg = dialogByTitle(page, `运行爬虫 - ${spider}`)
    await expect(runDlg.locator('.el-form-item', { hasText: '服务器' }).locator('.el-select').first()).toContainText(stack.serverName)
    await runDlg.getByRole('button', { name: '确认运行' }).click()
    await expect(runDlg).toBeHidden()
    const spiderObj = (await api.spiders((await api.get('/projects?limit=200')).items.find((p) => p.name === projectName).id))
      .find((s) => s.name === spider)
    const run = await poll(async () => (await api.get(`/runs?spider_id=${spiderObj.id}`)).items?.[0], { what: '运行创建' })

    // 4. 任务列表出现该运行并转为成功（列表自动刷新 / 手动刷新）
    await page.goto('/tasks')
    const tr = taskRow(page, run.id)
    await expect(tr).toBeVisible()
    await expect(async () => {
      await page.getByRole('button', { name: '刷新' }).click()
      await expect(tr).toContainText('成功', { timeout: 2000 })
    }).toPass({ timeout: 90_000 })
    await expect(tr).toContainText(spider)
    await expect(tr).toContainText(stack.serverName)

    // 5. 运行详情：日志与统计（条目 > 0）
    await tr.locator('.clickable').first().click()
    await expect(page).toHaveURL(new RegExp(`/tasks/${run.id}$`))
    await expect(runHeaderStatus(page)).toHaveText('成功')
    await openTab(page, '日志')
    await expect(page.locator('.log-box .line').first()).toBeVisible()
    await expect(page.locator('.log-box')).toContainText('Starting spider')
    await openTab(page, '指标')
    const itemsKpi = page.locator('.kpi').filter({ has: page.locator('.kpi-label', { hasText: /^条目$/ }) })
    await expect(itemsKpi.locator('.kpi-value')).toHaveText('3')
    expect((await api.get(`/runs/${run.id}`)).items).toBeGreaterThan(0)

    // 6. 为该爬虫建间隔调度（每 1 分钟），立即启用
    const dlg = await openScheduleCreate(page, projectName, spider)
    await dlg.getByText('间隔', { exact: true }).click()
    const minutes = dlg.locator('.el-form-item').filter({ hasText: '间隔(分钟)' }).locator('input')
    await minutes.fill('1')
    await minutes.blur()
    await dlg.getByRole('button', { name: '预览下次触发' }).click()
    await expect(dlg.locator('.preview-item')).toHaveCount(5)
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '定时任务已创建')
    const srow = scheduleRow(page, spider)
    await expect(srow).toContainText('每 1 分钟')
    await expect(srow.locator('.el-switch')).toHaveClass(/is-checked/)
    scheduleId = (await api.get('/schedules?limit=200')).find((s) => s.spider_name === spider && s.spider_id === spiderObj.id).id

    // 7. 立即执行 → 调度产生的运行成功
    await srow.getByRole('button', { name: '运行', exact: true }).click()
    const msg = page.locator('.el-message').filter({ hasText: '已触发立即执行' }).first()
    await expect(msg).toBeVisible()
    const nowRunId = Number((await msg.innerText()).match(/#(\d+)/)[1])
    const nowRun = await api.waitRun(nowRunId)
    expect(nowRun.status).toBe('success')
    expect(nowRun.trigger).toBe('schedule')
    expect(nowRun.schedule_id).toBe(scheduleId)

    // 8. 调度器按间隔自动触发（不经过"立即执行"）
    const autoFire = await poll(async () => {
      const fires = api.items(await api.get(`/schedules/${scheduleId}/fires?limit=50`))
      return fires.find((f) => f.run_id && f.run_id !== nowRunId)
    }, { timeout: 130_000, interval: 3000, what: '调度器按间隔自动触发' })
    const autoRun = await api.waitRun(autoFire.run_id)
    expect(autoRun.status).toBe('success')

    // 9. 触发记录抽屉：两次触发都在
    await page.getByRole('button', { name: '刷新' }).click()
    await srow.getByRole('button', { name: '记录' }).click()
    const fires = page.locator('.el-drawer').filter({ hasText: `触发记录 - ${spider}` })
    await expect(fires).toBeVisible()
    for (const id of [nowRunId, autoFire.run_id]) {
      await expect(rowWithCell(fires, id)).toContainText('已触发')
    }
    await fires.locator('.el-drawer__close-btn').click()

    // 任务列表按"调度"触发能看到调度产生的运行
    await page.goto('/tasks')
    await expect(taskRow(page, autoFire.run_id)).toContainText('成功')

    // 10. 停用调度
    await page.goto('/schedules')
    await scheduleRow(page, spider).locator('.el-switch').click()
    await expectMessage(page, '已停用')
    await expect(scheduleRow(page, spider).locator('.el-switch')).not.toHaveClass(/is-checked/)
    expect((await api.get(`/schedules/${scheduleId}`)).enabled).toBe(false)
  } finally {
    if (scheduleId) await api.del(`/schedules/${scheduleId}`).catch(() => {})
  }
})

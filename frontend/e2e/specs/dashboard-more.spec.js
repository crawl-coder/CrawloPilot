// 仪表盘（补充）：汇总卡片跳转后任务页应用状态筛选、服务器卡"管理"、最近运行"查看全部"、刷新；
// 失败最多的爬虫（项目链接 / 最近失败链接）、长时间未成功（有启用调度但没有成功）、告警卡（触发中计数 / 条目 / 全部）
import { expect, poll, uniqName } from '../fixtures/index.js'
import { test, uniqIdent, uniqWebhook, sqliteExec } from '../fixtures/admin-helpers.js'

const panel = (page, title) => page.locator('.el-card').filter({ has: page.getByRole('heading', { name: title }) }).first()
/** 仪表盘加载中会重渲染（点击可能落空）：重试点击直到跳转 */
async function clickTo(page, locator, url) {
  await expect(async () => {
    await locator.click({ timeout: 2000 })
    await expect(page).toHaveURL(url, { timeout: 2000 })
  }).toPass({ timeout: 20_000 })
}
const kpi = (page, label) => page.locator('.kpi', { has: page.locator('.kpi-label', { hasText: label }) })

test.describe('仪表盘（补充）', () => {
  test('卡片跳转：运行中/排队、失败 → 任务页预填状态；服务器"管理"；"查看全部"；刷新', async ({ adminPage: page }) => {
    await page.goto('/dashboard')
    await kpi(page, '运行中 / 排队').click()
    await expect(page).toHaveURL(/\/tasks\?status=running,pending/)
    const statusSel = page.locator('.filter-form .el-form-item').filter({ hasText: '状态' }).locator('.el-select')
    await expect(statusSel).toContainText('运行中')
    await page.goBack()
    await kpi(page, /^失败$/).click()
    await expect(page).toHaveURL(/\/tasks\?status=failed,timeout,lost/)
    await expect(statusSel).toContainText('失败')
    await page.goBack()

    await clickTo(page, panel(page, '服务器').locator('.el-link', { hasText: '管理' }), /\/servers$/)
    await page.goBack()
    await clickTo(page, page.locator('.el-link', { hasText: '查看全部' }), /\/tasks$/)
    await page.goBack()

    const resp = page.waitForResponse((r) => r.url().includes('/monitoring/dashboard'))
    await page.locator('.page-header .el-button.is-circle, .el-button.is-circle').first().click()
    expect((await resp).status()).toBe(200)
  })

  test('失败最多的爬虫：项目链接与最近失败链接；告警卡：触发中计数、条目点击、"全部"', async ({ adminPage: page, api }) => {
    test.setTimeout(180_000)
    const spider = uniqIdent('dbf')
    const seed = await api.seedProject({ name: uniqName('dbf'), spiders: [{ name: spider, kind: 'fail' }] })
    const spiderId = seed.spiders[spider].id
    await api.put(`/spiders/${spiderId}`, { max_concurrent: 0 })
    const hook = uniqWebhook('dbf')
    const ch = await api.post('/alerts/channels', { name: uniqName('dbfch'), channel_type: 'webhook', team_id: await api.defaultTeamId(), config: { url: hook.url } })
    const ruleName = uniqName('dbfrule')
    const rule = await api.post('/alerts/rules', {
      name: ruleName, rule_type: 'run_failed', team_id: await api.defaultTeamId(), scope_type: 'spider', spider_id: spiderId,
      cooldown_minutes: 0, channel_ids: [ch.id], severity: 'critical'
    })
    try {
      // 失败 5 次：保证进入"失败最多"的前几名
      let last
      for (let i = 0; i < 5; i++) {
        last = await api.startRun(spiderId)
        await api.waitRun(last.id)
      }
      await poll(async () => api.items(await api.get(`/alerts/records?limit=50`)).some((r) => r.rule_id === rule.id && r.status === 'firing'),
        { what: '告警触发' })

      await page.goto('/dashboard')
      const failed = panel(page, '失败最多的爬虫')
      const row = failed.locator('.el-table__body tr').filter({ hasText: spider })
      await expect(row).toBeVisible()
      await expect(row).toContainText('5')
      await clickTo(page, row.locator('.el-link').filter({ hasText: seed.project.name }), new RegExp(`/projects/${seed.project.id}$`))
      await page.goBack()
      await clickTo(page, row.locator('.el-link').last(), new RegExp(`/tasks/${last.id}$`))
      await page.goBack()

      // 告警卡：触发中计数与条目
      const alerts = panel(page, '告警')
      await expect(alerts.locator('h3 .el-tag')).toContainText('触发中')
      const item = alerts.locator('.alert-item').filter({ hasText: ruleName })
      await expect(item).toBeVisible()
      await clickTo(page, item, /\/alerts\/records$/)
      await page.goBack()
      await clickTo(page, panel(page, '告警').locator('.el-link', { hasText: '全部' }), /\/alerts\/records$/)
    } finally {
      await api.del(`/alerts/rules/${rule.id}`).catch(() => {})
      await api.del(`/alerts/channels/${ch.id}`).catch(() => {})
    }
  })

  test('长时间未成功：窗口前就有的启用调度、范围内没有成功运行的爬虫出现在列表中', async ({ adminPage: page, api }) => {
    const spider = uniqIdent('dbs')
    const seed = await api.seedProject({ name: uniqName('dbs'), spiders: [{ name: spider, kind: 'ok' }] })
    const sched = await api.post('/schedules', {
      spider_id: seed.spiders[spider].id, name: uniqName('dbss'), schedule_type: 'cron', cron_expr: '0 3 1 1 *',
      enabled: true, target: { any: true }
    })
    // 统计只看"窗口开始前就已存在"的调度（避免新建调度误报）：把创建时间回拨 2 天
    sqliteExec("update schedule set created_at = datetime(created_at, '-2 days') where id = ?", [sched.id])
    try {
      await page.goto('/dashboard')
      const stale = panel(page, '长时间未成功')
      await expect(stale.locator('.el-table__body tr').filter({ hasText: spider })).toBeVisible()
      await expect(stale.locator('.el-table__body tr').filter({ hasText: spider })).toContainText(seed.project.name)
    } finally {
      await api.del(`/schedules/${sched.id}`).catch(() => {})
    }
  })
})

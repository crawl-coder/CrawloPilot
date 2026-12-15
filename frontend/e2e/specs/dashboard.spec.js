// 仪表盘：团队与时间范围切换、卡片与表格渲染、点击跳转
import { expect, uniqName, chooseOption } from '../fixtures/index.js'
import { test } from '../fixtures/projects-helpers.js'

test.describe('仪表盘', () => {
  test('卡片与最近运行表格渲染，点击行跳转任务详情', async ({ api, adminPage: page }) => {
    // 前置：一个成功运行 + 一个失败运行（失败最多的爬虫表格有数据）
    const seed = await api.seedProject({
      name: uniqName('dash'),
      spiders: [{ name: 'dash_ok', kind: 'ok' }, { name: 'dash_fail', kind: 'fail' }]
    })
    const okRun = await api.startRun(seed.spiders.dash_ok.id)
    const failRun = await api.startRun(seed.spiders.dash_fail.id)
    await api.waitRun(okRun.id)
    await api.waitRun(failRun.id)

    await page.goto('/dashboard')
    await expect(page.getByRole('heading', { name: '仪表盘' })).toBeVisible()
    // 六张汇总卡片
    for (const label of ['运行总数', '成功率', '失败', '运行中 / 排队', '采集条目', '平均 / P95 时长']) {
      await expect(page.locator('.kpi .kpi-label', { hasText: label }).first()).toBeVisible()
    }
    await expect(page.locator('.page-subtitle')).toContainText('最近 24 小时')
    // 服务器卡：本机 Agent 在线 ≥ 1
    const serverCard = page.locator('.side-card').filter({ has: page.getByRole('heading', { name: '服务器' }) })
    await expect(serverCard.locator('.mini-stats b.ok')).not.toHaveText('0')

    // 最近运行表格有这两条运行
    const recent = page.locator('.panel-card').filter({ has: page.getByRole('heading', { name: '最近运行' }) })
    const okRow = recent.locator('.el-table__body tr')
      .filter({ has: page.locator('td:first-child', { hasText: new RegExp(`^${okRun.id}$`) }) })
    await expect(okRow).toBeVisible()
    // 失败最多的爬虫表格包含失败爬虫
    const topFailed = page.locator('.panel-card').filter({ has: page.getByRole('heading', { name: '失败最多的爬虫' }) })
    const failRow = topFailed.locator('.el-table__body tr', { hasText: seed.project.name })
    await expect(failRow).toContainText('dash_fail')

    // 点击最近运行行 → 任务详情
    await okRow.click()
    await expect(page).toHaveURL(new RegExp(`/tasks/${okRun.id}$`))

    // 失败爬虫行 → 爬虫详情
    await page.goto('/dashboard')
    // 点"爬虫"单元格（"项目"列是指向项目的链接）
    await failRow.locator('td').first().click()
    await expect(page).toHaveURL(new RegExp(`/spiders/${seed.spiders.dash_fail.id}$`))
  })

  test('时间范围切换与汇总卡片跳转', async ({ adminPage: page }) => {
    await page.goto('/dashboard')
    const respPromise = page.waitForResponse((r) => r.url().includes('/monitoring/dashboard') && r.url().includes('range=7d'))
    await page.locator('.el-radio-button', { hasText: '7 天' }).click()
    expect((await respPromise).status()).toBe(200)
    await expect(page.locator('.page-subtitle')).toContainText('最近 7 天')
    await expect(page.getByRole('heading', { name: '运行趋势（按天）' })).toBeVisible()

    await page.locator('.el-radio-button', { hasText: '30 天' }).click()
    await expect(page.locator('.page-subtitle')).toContainText('最近 30 天')

    await page.locator('.el-radio-button', { hasText: '24 小时' }).click()
    await expect(page.getByRole('heading', { name: '运行趋势（按小时）' })).toBeVisible()

    // 点击"失败"卡片 → 任务列表（带状态筛选）
    await page.locator('.kpi', { has: page.locator('.kpi-label', { hasText: /^失败$/ }) }).click()
    await expect(page).toHaveURL(/\/tasks\?status=failed,timeout,lost/)
    await page.goBack()
    await page.locator('.kpi', { has: page.locator('.kpi-label', { hasText: '运行总数' }) }).click()
    await expect(page).toHaveURL(/\/tasks$/)
    // 调度卡"查看"链接
    await page.goBack()
    await expect(page.getByRole('heading', { name: '仪表盘' })).toBeVisible()
    const scheduleLink = page.locator('.side-card').filter({ has: page.getByRole('heading', { name: '调度' }) })
      .locator('.el-link', { hasText: '查看' })
    await expect(async () => {
      await scheduleLink.click()
      await expect(page).toHaveURL(/\/schedules$/, { timeout: 2000 })
    }).toPass()
  })

  test('团队切换：选新团队后数据按团队过滤', async ({ api, adminPage: page }) => {
    const teamName = uniqName('dteam')
    await api.post('/teams', { name: teamName })

    await page.goto('/dashboard')
    const recent = page.locator('.panel-card').filter({ has: page.getByRole('heading', { name: '最近运行' }) })
    await expect(page.locator('.page-subtitle')).toContainText('最近 24 小时')

    const respPromise = page.waitForResponse((r) => r.url().includes('/monitoring/dashboard') && r.url().includes('team_id='))
    await chooseOption(page, page.locator('.team-select'), teamName)
    expect((await respPromise).status()).toBe(200)
    await expect(page.locator('.page-subtitle')).toContainText(teamName)
    // 新团队没有任何运行
    await expect(recent.getByText('暂无运行记录')).toBeVisible()
    await expect(page.locator('.kpi', { has: page.locator('.kpi-label', { hasText: '运行总数' }) }).locator('.kpi-value')).toHaveText('0')

    // 清空 → 回到全部团队
    await page.locator('.team-select').hover()
    await page.locator('.team-select .el-select__clear').click()
    await expect(page.locator('.page-subtitle')).toContainText('全部团队（平台）')
  })
})

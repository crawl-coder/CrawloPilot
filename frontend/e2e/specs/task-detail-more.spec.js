// 任务详情（补充）：日志页签的关键词搜索 / 级别筛选 / 刷新 / 下载按钮；指标页签"与上次成功运行对比"；
// 概览里爬虫 / 服务器链接跳转
import { expect, uniqName } from '../fixtures/index.js'
import { test } from '../fixtures/runs-helpers.js'
import { openTab } from '../fixtures/flow-helpers.js'

test.describe('任务详情（补充）', () => {
  test('日志：关键词搜索、级别筛选、刷新、下载；指标：与上次成功运行对比；爬虫 / 服务器链接', async ({ adminPage: page, api, stack }) => {
    const seed = await api.seedProject({ name: uniqName('tdl'), spiders: [{ name: 'tdl_ok', kind: 'ok' }] })
    const spiderId = seed.spiders.tdl_ok.id
    const first = await api.startRun(spiderId)
    await api.waitRun(first.id)
    const second = await api.startRun(spiderId)
    expect((await api.waitRun(second.id)).status).toBe('success')

    await page.goto(`/tasks/${second.id}`)
    // 指标：与上次成功运行（第一次）对比
    await openTab(page, '指标')
    const cmp = page.locator('.el-card').filter({ hasText: '与上次成功运行对比' })
    await expect(cmp).toBeVisible()
    await expect(cmp.locator('a', { hasText: `#${first.id}` })).toBeVisible()

    // 日志
    await openTab(page, '日志')
    const viewer = page.locator('.run-log-viewer')
    const box = viewer.locator('.log-box')
    await expect(box).toContainText('运行完成')
    const kw = viewer.getByPlaceholder('关键词（回车搜索）')
    await kw.fill('Starting spider')
    await kw.press('Enter')
    await expect(box).toContainText('Starting spider')
    await expect(box).not.toContainText('运行完成')
    await kw.fill('e2e-no-such-line-xyz')
    await kw.press('Enter')
    await expect(viewer).toContainText('没有匹配的日志行')
    await kw.fill('')
    await kw.press('Enter')
    await expect(box).toContainText('运行完成')
    // 级别 ≥ ERROR：成功运行没有错误日志
    await viewer.locator('.el-select').filter({ hasText: '全部级别' }).click()
    await page.locator('.el-select-dropdown__item:visible', { hasText: '≥ ERROR' }).click()
    await expect(viewer).toContainText('没有匹配的日志行')
    await viewer.locator('.el-select').filter({ hasText: '≥ ERROR' }).click()
    await page.locator('.el-select-dropdown__item:visible', { hasText: '≥ INFO' }).click()
    await expect(box).toContainText('INFO')
    await viewer.getByRole('button', { name: '刷新' }).click()
    await expect(box).toContainText('INFO')
    // 下载：浏览器收到文件
    const dl = page.waitForEvent('download')
    await viewer.getByRole('button', { name: '下载' }).click()
    const file = await dl
    expect(file.suggestedFilename()).toMatch(new RegExp(`${second.id}`))

    // 概览：爬虫链接 / 服务器链接
    await openTab(page, '概览')
    await page.locator('.el-descriptions').first().locator('a', { hasText: stack.serverName }).click()
    await expect(page).toHaveURL(new RegExp(`/servers/${stack.serverId}$`))
    await page.goBack()
    // 返回后详情重新加载：数据就绪前点击爬虫链接不跳转，重试直到跳转
    await expect(async () => {
      await page.locator('.el-descriptions').first().locator('.el-link', { hasText: 'tdl_ok' }).click({ timeout: 2000 })
      await expect(page).toHaveURL(new RegExp(`/spiders/${spiderId}`), { timeout: 2000 })
    }).toPass({ timeout: 20_000 })
  })
})

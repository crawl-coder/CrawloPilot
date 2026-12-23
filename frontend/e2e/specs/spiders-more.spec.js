// 爬虫管理（补充）：状态"启用"筛选、卡片视图的运行 / 代码 / 更多（编辑、删除）；
// 详情页：运行记录里失败运行的"重试"、所属项目链接、删除爬虫
import { expect, uniqName, expectMessage, poll } from '../fixtures/index.js'
import { test, dialogByTitle, confirmMessageBox } from '../fixtures/projects-helpers.js'
import { openTab } from '../fixtures/flow-helpers.js'

const card = (page, name) => page.locator('.spider-card').filter({ hasText: name }).first()

test.describe('爬虫管理（补充）', () => {
  test('卡片视图：状态"启用"筛选；运行（对话框）、代码（详情）、更多 → 编辑 / 删除', async ({ api, adminPage: page }) => {
    const seed = await api.seedProject({ name: uniqName('scard'), spiders: [{ name: 'card_a', kind: 'ok' }, { name: 'card_b', kind: 'ok' }] })
    await api.patch(`/spiders/${seed.spiders.card_b.id}`, { enabled: false, status: 'disabled' })
    await page.goto(`/spiders?project_id=${seed.project.id}`)
    await page.locator('.el-radio-button', { hasText: '卡片' }).click()

    // 状态：启用 → 只剩 card_a
    await page.locator('.el-form-item', { hasText: '状态' }).locator('.el-select').click()
    await page.locator('.el-select-dropdown__item:visible', { hasText: /^启用$/ }).click()
    await page.getByRole('button', { name: '搜索' }).click()
    await expect(page.getByText('共 1 个爬虫')).toBeVisible()
    await expect(card(page, 'card_a')).toBeVisible()

    // 运行 → 运行对话框（取消）
    await card(page, 'card_a').getByRole('button', { name: '运行' }).click()
    const runDlg = page.locator('.el-dialog:visible').filter({ hasText: '运行爬虫 - card_a' })
    await expect(runDlg).toBeVisible()
    await runDlg.getByRole('button', { name: '取消' }).click()

    // 更多 → 编辑：改描述
    await card(page, 'card_a').locator('.card-actions .el-dropdown .el-button').click()
    await page.locator('.el-dropdown-menu__item:visible', { hasText: '编辑' }).click()
    const dlg = dialogByTitle(page, '编辑爬虫')
    await expect(dlg).toBeVisible()
    await dlg.locator('.el-form-item', { hasText: '描述' }).locator('textarea, input').first().fill('卡片里编辑的描述')
    await dlg.locator('.el-dialog__footer .el-button--primary').click()
    await expectMessage(page, '更新成功')
    await poll(async () => (await api.get(`/spiders/${seed.spiders.card_a.id}`)).description === '卡片里编辑的描述', { what: '描述已保存' })

    // 代码 → 详情页
    await card(page, 'card_a').getByRole('button', { name: '代码' }).click()
    await expect(page).toHaveURL(new RegExp(`/spiders/${seed.spiders.card_a.id}`))
    await page.goBack()

    // 更多 → 删除（重置筛选后删已禁用的 card_b）
    await page.getByRole('button', { name: '重置' }).click()
    await page.goto(`/spiders?project_id=${seed.project.id}`)
    await page.locator('.el-radio-button', { hasText: '卡片' }).click()
    await card(page, 'card_b').locator('.card-actions .el-dropdown .el-button').click()
    await page.locator('.el-dropdown-menu__item:visible', { hasText: '删除' }).click()
    await confirmMessageBox(page, '确定')
    await expectMessage(page, '删除成功')
    await expect(page.locator('.spider-card').filter({ hasText: 'card_b' })).toHaveCount(0)
  })

  test('详情：运行记录里失败运行"重试"、所属项目链接、删除爬虫', async ({ api, adminPage: page }) => {
    const seed = await api.seedProject({ name: uniqName('sdet'), spiders: [{ name: 'det_fail', kind: 'fail' }] })
    const spiderId = seed.spiders.det_fail.id
    const run = await api.startRun(spiderId)
    await api.waitRun(run.id)

    await page.goto(`/spiders/${spiderId}`)
    await openTab(page, '运行记录')
    const row = page.locator('.el-table__body tr').filter({ hasText: `#${run.id}` }).first()
    await expect(row).toContainText('失败')
    await row.getByRole('button', { name: '重试' }).click()
    await expectMessage(page, '重试已提交: 新任务 #')
    const retry = await poll(async () => api.items(await api.get(`/runs?spider_id=${spiderId}&limit=10`)).find((r) => r.retry_of_run_id === run.id), { what: '重试运行' })
    await api.waitRun(retry.id)

    await openTab(page, '概览')
    await page.locator('.el-link', { hasText: seed.project.name }).first().click()
    await expect(page).toHaveURL(new RegExp(`/projects/${seed.project.id}`))

    await page.goto(`/spiders/${spiderId}`)
    await page.locator('.top-bar-right').getByRole('button', { name: '删除' }).click()
    await confirmMessageBox(page, '确定')
    await expectMessage(page, '删除成功')
    await expect(page).toHaveURL(/\/spiders$/)
    expect((await api.raw('GET', `/spiders/${spiderId}`)).status).toBe(404)
  })
})

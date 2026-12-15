// 爬虫：列表（视图切换 / 筛选）、登记爬虫、编辑（重试策略）、删除；
// 详情：概览 / 运行记录 / 只读代码 / 设置（默认参数、超时、启用、断点续爬）；missing 提示
import { expect, uniqName, expectMessage, poll } from '../fixtures/index.js'
import { test, makeZip, dialogByTitle, confirmMessageBox } from '../fixtures/projects-helpers.js'

/** 列表视图中的爬虫行 */
const listRow = (page, name) => page.locator('.spiders-container .el-table__body tr').filter({ hasText: name }).first()

async function openSpiderList(page, projectId) {
  await page.goto(`/spiders?project_id=${projectId}`)
  await expect(page.locator('.spiders-container')).toBeVisible()
}

test.describe('爬虫管理', () => {
  test('列表：卡片 / 列表视图切换、按项目与状态筛选', async ({ api, adminPage: page }) => {
    const seed = await api.seedProject({
      name: uniqName('slist'),
      spiders: [{ name: 'list_a', kind: 'ok' }, { name: 'list_b', kind: 'ok' }]
    })
    await api.patch(`/spiders/${seed.spiders.list_b.id}`, { enabled: false, status: 'disabled' })
    // 另一个项目的爬虫：保证"重置筛选后多于 2 个"不依赖其他用例先建的数据
    await api.seedProject({ name: uniqName('slist-other'), spiders: [{ name: 'list_c', kind: 'ok' }] })

    await openSpiderList(page, seed.project.id)
    await expect(page.getByText('共 2 个爬虫')).toBeVisible()
    // 少量爬虫默认卡片视图
    await page.locator('.el-radio-button', { hasText: '卡片' }).click()
    const cardA = page.locator('.spider-card').filter({ hasText: 'list_a' })
    await expect(cardA).toContainText(seed.project.name)
    await expect(cardA).toContainText('未运行')
    await expect(page.locator('.spider-card').filter({ hasText: 'list_b' })).toContainText('已禁用')
    await expect(page.locator('.spider-card').filter({ hasText: 'list_b' }).getByRole('button', { name: '运行' })).toBeDisabled()

    // 切到列表视图（记住到 localStorage）
    await page.locator('.el-radio-button', { hasText: '列表' }).click()
    await expect(listRow(page, 'list_a')).toContainText(seed.project.name)
    await expect(listRow(page, 'list_a')).toContainText('Crawlo⭐')
    expect(await page.evaluate(() => localStorage.getItem('spiderViewMode'))).toBe('list')

    // 状态筛选：已禁用
    await page.locator('.el-form-item', { hasText: '状态' }).locator('.el-select').click()
    await page.locator('.el-select-dropdown__item:visible', { hasText: '已禁用' }).click()
    await page.getByRole('button', { name: '搜索' }).click()
    await expect(page.getByText('共 1 个爬虫')).toBeVisible()
    await expect(listRow(page, 'list_b')).toBeVisible()
    await expect(page.locator('.spiders-container .el-table__body tr').filter({ hasText: 'list_a' })).toHaveCount(0)

    // 重置：清掉项目与状态筛选 → 全部爬虫（多于 2 个）
    await page.getByRole('button', { name: '重置' }).click()
    await expect(page.locator('.el-form-item', { hasText: '项目' }).locator('.el-select')).not.toContainText(seed.project.name)
    await expect.poll(async () => Number((await page.getByText(/共 \d+ 个爬虫/).textContent()).match(/\d+/)[0])).toBeGreaterThan(2)

    // 详情按钮跳转
    await openSpiderList(page, seed.project.id)
    await listRow(page, 'list_a').getByRole('button', { name: '详情' }).click()
    await expect(page).toHaveURL(new RegExp(`/spiders/${seed.spiders.list_a.id}$`))
  })

  test('登记爬虫（表单校验）→ 编辑重试策略 → 删除', async ({ api, adminPage: page }) => {
    const seed = await api.seedProject({ name: uniqName('sreg'), spiders: [{ name: 'existing', kind: 'ok' }] })
    const newName = `manual_${Date.now()}`
    await page.goto('/spiders')
    await page.getByRole('button', { name: '登记爬虫' }).click()
    const dlg = dialogByTitle(page, '登记爬虫')
    await dlg.getByRole('button', { name: '确定' }).click()
    // 只匹配校验错误（"请选择项目"也是下拉框占位符，直接 getByText 会命中两个元素）
    await expect(dlg.locator('.el-form-item__error', { hasText: '请输入爬虫名称' })).toBeVisible()
    await expect(dlg.locator('.el-form-item__error', { hasText: '请选择项目' })).toBeVisible()

    await dlg.getByPlaceholder('请输入爬虫名称（与代码中 Spider.name 一致）').fill(newName)
    const projectSelect = dlg.locator('.el-form-item', { hasText: '所属项目' }).locator('.el-select')
    await projectSelect.click()
    await page.keyboard.type(seed.project.name)
    await page.locator('.el-select-dropdown__item:visible', { hasText: seed.project.name }).click()
    await dlg.getByPlaceholder('请输入爬虫描述').fill('手工登记')
    const argsItem = dlg.locator('.el-form-item').filter({ has: page.locator('.el-form-item__label', { hasText: '默认参数（-a）' }) })
    await argsItem.getByPlaceholder('如 start_date').fill('start_date')
    await argsItem.getByPlaceholder('如 2026-12-01').fill('2026-12-01')
    await dlg.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '爬虫登记成功')
    await expect(dlg).toBeHidden()

    const created = await poll(async () => (await api.spiders(seed.project.id)).find((s) => s.name === newName), { what: '登记的爬虫' })
    expect(created.default_args).toEqual({ start_date: '2026-12-01' })
    expect(created.description).toBe('手工登记')
    expect(created.retry_policy).toMatchObject({ max_attempts: 1, retry_on: ['lost', 'env_error'] })

    // 编辑：重试策略（最大尝试 3、退避 30、加上"一般失败"）
    await openSpiderList(page, seed.project.id)
    await page.locator('.el-radio-button', { hasText: '列表' }).click()
    await listRow(page, newName).getByRole('button', { name: '编辑' }).click()
    const edit = dialogByTitle(page, '编辑爬虫')
    await expect(edit.getByPlaceholder('请输入爬虫名称（与代码中 Spider.name 一致）')).toHaveValue(newName)
    await expect(edit.locator('.el-form-item', { hasText: '所属项目' }).locator('.el-select__wrapper')).toHaveClass(/is-disabled/)
    const attempts = edit.locator('.el-form-item', { hasText: '最大尝试次数' }).locator('input')
    await attempts.fill('3')
    await attempts.blur()
    const backoff = edit.locator('.el-form-item', { hasText: '退避（秒）' }).locator('input')
    await backoff.fill('30')
    await backoff.blur()
    await edit.locator('.el-checkbox', { hasText: '一般失败' }).click()
    await edit.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '更新成功')
    const updated = await api.get(`/spiders/${created.id}`)
    expect(updated.retry_policy.max_attempts).toBe(3)
    expect(updated.retry_policy.backoff_seconds).toBe(30)
    expect(updated.retry_policy.retry_on).toEqual(expect.arrayContaining(['lost', 'env_error', 'failed']))

    // 删除（先取消再确认）
    await listRow(page, newName).getByRole('button', { name: '删除' }).click()
    await confirmMessageBox(page, '取消')
    await expect(listRow(page, newName)).toBeVisible()
    await listRow(page, newName).getByRole('button', { name: '删除' }).click()
    await confirmMessageBox(page, '确定')
    await expectMessage(page, '删除成功')
    await expect(page.locator('.spiders-container .el-table__body tr').filter({ hasText: newName })).toHaveCount(0)
    expect((await api.spiders(seed.project.id)).some((s) => s.name === newName)).toBe(false)
  })

  test('详情：概览、运行（跳转任务详情）、运行记录、只读代码', async ({ api, adminPage: page }) => {
    const seed = await api.seedProject({ name: uniqName('sdet'), spiders: [{ name: 'detail_ok', kind: 'ok' }] })
    const spider = seed.spiders.detail_ok
    await page.goto(`/spiders/${spider.id}`)
    await expect(page.locator('.spider-title')).toHaveText('detail_ok')

    // 概览
    const desc = page.locator('.el-tab-pane:visible .el-descriptions')
    await expect(desc).toContainText(seed.project.name)
    await expect(desc).toContainText(`${seed.pkg}.spiders.detail_ok`)
    await expect(desc).toContainText('DetailOkSpider')
    await expect(desc).toContainText('默认（全局）')
    await expect(desc).toContainText('未开启')
    await expect(desc).toContainText('总运行 0 次')

    // 运行 → 对话框 → 跳转任务详情
    await page.locator('.top-bar-right').getByRole('button', { name: '运行' }).click()
    const runDlg = dialogByTitle(page, '运行爬虫 - detail_ok')
    await expect(runDlg.locator('.el-form-item', { hasText: '服务器' }).locator('.el-select')).toContainText('e2e-local')
    await runDlg.getByRole('button', { name: '确认运行' }).click()
    await expect(page).toHaveURL(/\/tasks\/\d+$/)
    const runId = Number(page.url().match(/\/tasks\/(\d+)$/)[1])
    const done = await api.waitRun(runId)
    expect(done.status).toBe('success')
    expect(done.items).toBeGreaterThan(0)

    // 运行记录页签
    await page.goto(`/spiders/${spider.id}`)
    await page.locator('.el-tabs__item', { hasText: '运行记录' }).click()
    const runRow = page.locator('.el-tab-pane:visible .el-table__body tr').filter({ hasText: `#${runId}` })
    await expect(runRow).toContainText('e2e-local')
    await expect(runRow).toContainText(`条 ${done.items}`)
    await expect(runRow).toContainText('finished')
    await runRow.getByRole('button', { name: '详情' }).click()
    await expect(page).toHaveURL(new RegExp(`/tasks/${runId}$`))

    // 概览统计更新
    await page.goto(`/spiders/${spider.id}`)
    await expect(page.locator('.el-tab-pane:visible .el-descriptions')).toContainText('总运行 1 次 · 成功 1')

    // 代码页签：只读浏览项目当前版本
    await page.locator('.el-tabs__item', { hasText: '代码' }).click()
    const codePane = page.locator('.el-tab-pane:visible')
    await expect(codePane.getByText('项目当前版本代码（只读）')).toBeVisible()
    await expect(codePane.getByText('版本 #1')).toBeVisible()
    await codePane.locator('.el-tree-node__content', { hasText: 'crawlo.cfg' }).click()
    await expect(codePane.locator('.code-content')).toContainText(`${seed.pkg}.settings`)
    await expect(codePane.locator('textarea, [contenteditable=true]')).toHaveCount(0)
    // 前往项目工作台
    await codePane.getByRole('button', { name: '前往项目工作台' }).click()
    await expect(page).toHaveURL(new RegExp(`/projects/${seed.project.id}\\?tab=code`))
  })

  test('详情设置：默认参数、超时、断点续爬、禁用', async ({ api, adminPage: page }) => {
    const seed = await api.seedProject({ name: uniqName('sset'), spiders: [{ name: 'set_me', kind: 'ok' }] })
    const spider = seed.spiders.set_me
    await page.goto(`/spiders/${spider.id}`)
    await page.locator('.el-tabs__item', { hasText: '设置' }).click()
    const pane = page.locator('.spider-settings-tab')
    const kv = (label) => pane.locator('.el-form-item').filter({ has: page.locator('.el-form-item__label', { hasText: label }) })

    await kv('默认参数（-a）').getByPlaceholder('如 start_date').fill('category')
    await kv('默认参数（-a）').getByPlaceholder('如 2026-12-01').fill('news')
    await kv('默认设置（-s）').getByPlaceholder('如 LOG_LEVEL').fill('LOG_LEVEL')
    await kv('默认设置（-s）').getByPlaceholder('如 DEBUG').fill('DEBUG')
    await kv('默认环境变量').getByPlaceholder('如 API_REGION').fill('API_REGION')
    await kv('默认环境变量').getByPlaceholder('值，或 secret:<名称>').fill('sh')
    const timeout = kv('超时（秒）').locator('input')
    await timeout.fill('120')
    await timeout.blur()
    await kv('断点续爬').locator('.el-switch').click()
    const keep = kv('保留检查点份数').locator('input')
    await keep.fill('3')
    await keep.blur()
    await pane.getByRole('button', { name: '保存设置' }).click()
    await expectMessage(page, '设置已保存')

    const saved = await api.get(`/spiders/${spider.id}`)
    expect(saved.default_args).toEqual({ category: 'news' })
    expect(saved.default_settings).toEqual({ LOG_LEVEL: 'DEBUG' })
    expect(saved.default_env).toEqual({ API_REGION: 'sh' })
    expect(saved.timeout_seconds).toBe(120)
    expect(saved.checkpoint_enabled).toBe(true)
    expect(saved.checkpoint_keep_runs).toBe(3)

    // 概览反映设置
    await page.locator('.el-tabs__item', { hasText: '概览' }).click()
    const desc = page.locator('.el-tab-pane:visible .el-descriptions')
    await expect(desc).toContainText('category=news')
    await expect(desc).toContainText('LOG_LEVEL=DEBUG')
    await expect(desc).toContainText('API_REGION=sh')
    await expect(desc).toContainText('已开启（保留 3 份）')
    await expect(desc.locator('.el-descriptions__cell', { hasText: '超时（秒）' }).locator('xpath=following-sibling::*[1]')).toHaveText('120')

    // 运行对话框提示断点续爬、超时占位为爬虫默认值
    await page.locator('.top-bar-right').getByRole('button', { name: '运行' }).click()
    const runDlg = dialogByTitle(page, '运行爬虫 - set_me')
    await expect(runDlg.getByText('该爬虫已开启断点续爬')).toBeVisible()
    await expect(runDlg.getByText('（120s）')).toBeVisible()
    await runDlg.getByRole('button', { name: '取消' }).click()

    // 禁用 → 顶部提示、运行被拦截
    await page.locator('.el-tabs__item', { hasText: '设置' }).click()
    await kv('启用').locator('.el-switch').click()
    await pane.getByRole('button', { name: '保存设置' }).click()
    await expect(page.locator('.top-alert', { hasText: '该爬虫已禁用，无法运行' })).toBeVisible()
    expect((await api.get(`/spiders/${spider.id}`)).enabled).toBe(false)
    await page.locator('.top-bar-right').getByRole('button', { name: '运行' }).click()
    await expectMessage(page, '爬虫已禁用')
    await expect(dialogByTitle(page, '运行爬虫 - set_me')).toHaveCount(0)
  })

  test('missing 提示：新版本去掉的爬虫标记为"版本中已不存在"且不能运行', async ({ api, adminPage: page }) => {
    const seed = await api.seedProject({
      name: uniqName('smiss'),
      spiders: [{ name: 'keep_me', kind: 'ok' }, { name: 'drop_me', kind: 'ok' }]
    })
    // 前置：发布只含 keep_me 的 v2
    const { zip } = makeZip([{ name: 'keep_me', kind: 'ok' }], { pkg: seed.pkg, tag: 'v2' })
    const rev2 = await api.uploadRevision(seed.project.id, zip, 'drop drop_me')
    await api.publish(seed.project.id, rev2.id)
    await poll(async () => (await api.get(`/spiders/${seed.spiders.drop_me.id}`)).missing, { what: 'drop_me missing' })

    // 列表：状态标签 + 运行按钮禁用
    await openSpiderList(page, seed.project.id)
    await page.locator('.el-radio-button', { hasText: '列表' }).click()
    await expect(listRow(page, 'drop_me')).toContainText('版本中已不存在')
    await expect(listRow(page, 'drop_me').getByRole('button', { name: '运行' })).toBeDisabled()
    await expect(listRow(page, 'keep_me').getByRole('button', { name: '运行' })).toBeEnabled()

    // 详情：醒目提示 + 概览状态 + 运行被拦截 + 设置里启用开关禁用
    await page.goto(`/spiders/${seed.spiders.drop_me.id}`)
    await expect(page.locator('.top-alert', { hasText: '该爬虫在当前版本中已不存在（missing），无法运行' })).toBeVisible()
    await expect(page.locator('.el-tab-pane:visible .el-descriptions')).toContainText('版本中已不存在（missing）')
    await page.locator('.top-bar-right').getByRole('button', { name: '运行' }).click()
    await expectMessage(page, '爬虫在当前版本中已不存在')
    await page.locator('.el-tabs__item', { hasText: '设置' }).click()
    const enableItem = page.locator('.spider-settings-tab .el-form-item').filter({ has: page.locator('.el-form-item__label', { hasText: '启用' }) })
    await expect(enableItem.locator('.el-switch')).toHaveClass(/is-disabled/)
    await expect(enableItem).toContainText('爬虫在当前版本中已不存在')
    // 提示中的链接 → 项目工作台
    await page.locator('.top-alert').getByRole('button', { name: '前往项目工作台' }).click()
    await expect(page).toHaveURL(new RegExp(`/projects/${seed.project.id}`))

    // 接口同样拒绝运行
    const res = await api.raw('POST', '/runs', { spider_id: seed.spiders.drop_me.id, target: { server_id: (await api.get('/servers?limit=200')).items.find((s) => s.name === 'e2e-local').id } })
    expect(res.status).toBeGreaterThanOrEqual(400)
  })
})

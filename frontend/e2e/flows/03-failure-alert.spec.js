// 流程 3（失败与告警）：建 Webhook 渠道 → 建"运行失败"规则并绑定 → 运行失败爬虫 → 任务失败 → 告警记录（触发中）
// → mock webhook 收到通知 → 手动解决（收到恢复通知）→ 再失败一次 → 修复代码后再跑成功 → 告警自动恢复
import { test, expect, expectMessage, chooseOption, dialog, formItem, confirmBox, tableRow, poll, uniqName } from '../fixtures/index.js'
import { uniqIdent, uniqWebhook, waitWebhook, webhookRequests } from '../fixtures/admin-helpers.js'
import { makeZip } from '../fixtures/projects-helpers.js'
import { runFromSpiderDetail, runHeaderStatus } from '../fixtures/flow-helpers.js'

test('失败与告警：渠道 → 规则 → 失败运行 → 告警 → 通知 → 解决 → 成功后自动恢复', async ({ adminPage: page, api }) => {
  test.setTimeout(240_000)
  const spider = uniqIdent('alert')
  const seed = await api.seedProject({ name: uniqName('flow-alert'), spiders: [{ name: spider, kind: 'fail' }] })
  const spiderId = seed.spiders[spider].id
  const hook = uniqWebhook('flow-alert')
  const channelName = uniqName('flow-ch')
  const ruleName = uniqName('flow-rule')
  let rule
  try {
    // 1. 通知渠道：新建 Webhook → 测试发送 → mock 收到
    await page.goto('/alerts/channels')
    await page.getByRole('button', { name: '新建渠道' }).click()
    const cdlg = dialog(page, '新建通知渠道')
    await formItem(cdlg, '渠道名称').locator('input').fill(channelName)
    await chooseOption(page, formItem(cdlg, '渠道类型').locator('.el-select'), '通用 Webhook')
    await chooseOption(page, formItem(cdlg, '归属').locator('.el-select'), '默认团队')
    await formItem(cdlg, 'Webhook URL').locator('input').fill(hook.url)
    await cdlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '渠道已创建')
    await tableRow(page, channelName).getByRole('button', { name: '测试发送' }).click()
    await waitWebhook(hook.path, (r) => r.body?.event === 'alert.test')

    // 2. 规则：运行失败（默认类型）、作用域 = 该爬虫、冷却 0、绑定渠道、恢复时通知
    await page.goto('/alerts/rules')
    await page.getByRole('button', { name: '新建规则' }).click()
    const rdlg = dialog(page, '新建规则')
    await formItem(rdlg, '规则名称').locator('input').fill(ruleName)
    await expect(formItem(rdlg, '规则类型').locator('.el-select')).toContainText('运行失败')
    await chooseOption(page, formItem(rdlg, '所属团队').locator('.el-select'), '默认团队')
    await rdlg.locator('.el-radio-button').filter({ hasText: '爬虫' }).click()
    await chooseOption(page, formItem(rdlg, '爬虫').locator('.el-select'), spider, spider)
    const cooldown = formItem(rdlg, '冷却期(分)').locator('input')
    await cooldown.fill('0')
    await cooldown.blur()
    await chooseOption(page, formItem(rdlg, '绑定渠道').locator('.el-select'), channelName, channelName)
    await formItem(rdlg, '规则名称').locator('input').click() // 收起多选下拉
    await formItem(rdlg, '恢复时通知').locator('.el-switch').click()
    await rdlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '规则已创建')
    await expect(tableRow(page, ruleName)).toContainText(channelName)
    rule = api.items(await api.get('/alerts/rules?limit=200')).find((r) => r.name === ruleName)
    expect(rule).toMatchObject({ rule_type: 'run_failed', scope_type: 'spider', cooldown_minutes: 0, notify_on_resolve: true })

    // 3. 运行失败爬虫 → 任务失败
    const run1 = await runFromSpiderDetail(page, spiderId)
    await expect(runHeaderStatus(page)).toHaveText('失败', { timeout: 90_000 })
    await expect(page.locator('.el-alert--error')).toBeVisible()

    // 4. 告警记录：触发中；mock webhook 收到 firing 通知
    const firing = await waitWebhook(hook.path, (r) => r.body?.event === 'alert.firing')
    expect(firing.body.record.rule_name).toBe(ruleName)
    await page.goto('/alerts/records')
    await chooseOption(page, page.locator('.filters .el-select').filter({ hasText: '规则' }).last(), ruleName, ruleName)
    const recRows = page.locator('.el-table__body tr.el-table__row').filter({ hasText: ruleName })
    await expect(recRows).toHaveCount(1)
    await expect(recRows.first()).toContainText('触发中')

    // 5. 手动解决 → 已恢复，收到 resolved 通知
    await recRows.first().getByRole('button', { name: '解决' }).click()
    await confirmBox(page)
    await expectMessage(page, '已解决')
    await expect(recRows.first()).toContainText('已恢复')
    await waitWebhook(hook.path, (r) => r.body?.event === 'alert.resolved')
    expect((await api.get(`/runs/${run1}`)).status).toBe('failed')

    // 6. 再失败一次 → 新的触发中记录（冷却 0）
    const run2 = await api.startRun(spiderId)
    expect((await api.waitRun(run2.id)).status).toBe('failed')
    await poll(async () => api.items(await api.get(`/alerts/records?rule_id=${rule.id}`)).filter((r) => r.status === 'firing').length === 1,
      { timeout: 60_000, what: '第二条告警触发' })

    // 7. 修复代码（发布 v2：同名爬虫改为正常）→ 界面运行成功 → 告警自动恢复，收到第二条 resolved 通知
    const { zip } = makeZip([{ name: spider, kind: 'ok' }], { pkg: seed.pkg, tag: 'v2' })
    const rev2 = await api.uploadRevision(seed.project.id, zip, '修复')
    await api.publish(seed.project.id, rev2.id)
    await runFromSpiderDetail(page, spiderId)
    await expect(runHeaderStatus(page)).toHaveText('成功', { timeout: 90_000 })
    await poll(async () => (await webhookRequests(hook.path)).filter((r) => r.body?.event === 'alert.resolved').length === 2,
      { timeout: 60_000, what: '自动恢复通知' })
    await page.goto('/alerts/records')
    await chooseOption(page, page.locator('.filters .el-select').filter({ hasText: '规则' }).last(), ruleName, ruleName)
    await expect(recRows).toHaveCount(2)
    await expect(recRows.filter({ hasText: '触发中' })).toHaveCount(0)
    await expect(recRows.filter({ hasText: '已恢复' })).toHaveCount(2)
  } finally {
    if (rule) await api.del(`/alerts/rules/${rule.id}`).catch(() => {})
    const ch = api.items(await api.get('/alerts/channels')).find((c) => c.name === channelName)
    if (ch) await api.del(`/alerts/channels/${ch.id}`).catch(() => {})
  }
})

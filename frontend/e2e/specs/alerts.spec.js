// 告警：通知渠道（Webhook 新建 → 测试发送 → mock 收到 / 停用 / 删除）、规则（新建、绑定渠道、静默、删除）、
// 记录（真实失败运行触发 → 确认 → 解决，mock 收到触发与恢复通知）
import {
  expect, expectMessage, uniqName, dialog, formItem, confirmBox, tableRow, poll
} from '../fixtures/index.js'
import { test, uniqWebhook, waitWebhook, webhookRequests, uniqIdent, pickOption as chooseOption } from '../fixtures/admin-helpers.js'

test.describe('告警 · 通知渠道', () => {
  test('新建 Webhook 渠道 → 测试发送 → mock 收到带签名的测试通知 → 停用 → 删除', async ({ adminPage: page, api }) => {
    let name = uniqName('ch')
    const hook = uniqWebhook('ch')
    await page.goto('/alerts/channels')
    await expect(page.getByRole('heading', { name: '通知渠道' })).toBeVisible()

    await page.getByRole('button', { name: '新建渠道' }).click()
    const dlg = dialog(page, '新建通知渠道')
    await formItem(dlg, '渠道名称').locator('input').fill(name)
    await chooseOption(page, formItem(dlg, '渠道类型').locator('.el-select'), '通用 Webhook')
    await chooseOption(page, formItem(dlg, '归属').locator('.el-select'), '默认团队')
    // 未填 URL 时前端校验
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '请填写 Webhook URL')
    await formItem(dlg, 'Webhook URL').locator('input').fill(hook.url)
    await formItem(dlg, 'HMAC 密钥').locator('input').fill('e2e-hmac-secret')
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '渠道已创建')

    let row = tableRow(page, name)
    await expect(row).toBeVisible()
    await expect(row).toContainText('通用 Webhook')
    await expect(row).toContainText('默认团队')
    await expect(row).toContainText('已设加签密钥')
    // 配置摘要不回显完整地址里的密钥（只校验不出现 HMAC 明文）
    await expect(row).not.toContainText('e2e-hmac-secret')

    await row.getByRole('button', { name: '测试发送' }).click()
    await expect(page.locator('.el-message--success').first()).toBeVisible()
    const req = await waitWebhook(hook.path)
    expect(req.body.event).toBe('alert.test')
    expect(req.body.source).toBe('crawlopilot')
    expect(req.headers['x-crawlopilot-signature']).toMatch(/^sha256=[0-9a-f]{64}$/)

    // 编辑：改名，URL / 密钥留空保持不变（再次测试发送仍到同一地址）
    await row.getByRole('button', { name: '编辑' }).click()
    const edlg = dialog(page, '编辑通知渠道')
    await expect(formItem(edlg, 'Webhook URL')).toContainText('留空保持不变')
    await expect(formItem(edlg, 'Webhook URL').locator('input')).toHaveValue('')
    await formItem(edlg, '渠道名称').locator('input').fill(`${name}-v2`)
    await edlg.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '渠道已更新')
    name = `${name}-v2`
    row = tableRow(page, name)
    await expect(row).toContainText('已设加签密钥')
    await row.getByRole('button', { name: '测试发送' }).click()
    await expect.poll(async () => (await webhookRequests(hook.path)).length).toBe(2)

    // 停用
    await row.locator('.el-switch').click()
    await expect.poll(async () => {
      const list = api.items(await api.get('/alerts/channels'))
      return list.find((c) => c.name === name)?.enabled
    }).toBe(false)

    // 删除
    await row.getByRole('button', { name: '删除' }).click()
    await confirmBox(page)
    await expectMessage(page, '渠道已删除')
    await expect(tableRow(page, name)).toHaveCount(0)
  })

  test('测试发送失败时提示错误（目标地址不可达）', async ({ adminPage: page, api }) => {
    const name = uniqName('chbad')
    // 端口 1 不会有服务监听：发送失败
    await api.post('/alerts/channels', {
      name, channel_type: 'webhook', team_id: await api.defaultTeamId(), config: { url: 'http://127.0.0.1:1/x' }
    })
    await page.goto('/alerts/channels')
    const row = tableRow(page, name)
    await row.getByRole('button', { name: '测试发送' }).click()
    await expect(page.locator('.el-message--error').filter({ hasText: '测试发送失败' })).toBeVisible()
  })
})

test.describe('告警 · 规则', () => {
  test('新建规则（爬虫作用域 + 绑定渠道）→ 静默 → 解除静默 → 删除', async ({ adminPage: page, api }) => {
    const spiderName = uniqIdent('rf')
    const seeded = await api.seedProject({ name: uniqName('arp'), spiders: [{ name: spiderName, kind: 'fail' }] })
    const hook = uniqWebhook('rule')
    const channelName = uniqName('rch')
    await api.post('/alerts/channels', {
      name: channelName, channel_type: 'webhook', team_id: seeded.project.team_id, config: { url: hook.url }
    })
    const ruleName = uniqName('rule')

    await page.goto('/alerts/rules')
    await page.getByRole('button', { name: '新建规则' }).click()
    const dlg = dialog(page, '新建规则')
    // 必填校验
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '请填写规则名称')
    await formItem(dlg, '规则名称').locator('input').fill(ruleName)
    await chooseOption(page, formItem(dlg, '所属团队').locator('.el-select'), '默认团队')
    await dlg.locator('.el-radio-button').filter({ hasText: '爬虫' }).click()
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '请选择爬虫')
    const spiderSelect = formItem(dlg, '爬虫').locator('.el-select')
    await chooseOption(page, spiderSelect, spiderName, spiderName)
    const chSelect = formItem(dlg, '绑定渠道').locator('.el-select')
    await chooseOption(page, chSelect, channelName, channelName)
    await formItem(dlg, '规则名称').locator('input').click() // 收起多选下拉
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '规则已创建')

    const row = tableRow(page, ruleName)
    await expect(row).toBeVisible()
    await expect(row).toContainText('运行失败')
    await expect(row).toContainText(channelName)
    await expect(row).toContainText(spiderName)

    const rule = api.items(await api.get('/alerts/rules?limit=100')).find((r) => r.name === ruleName)
    expect(rule.scope_type).toBe('spider')
    expect(rule.channels.map((c) => c.name)).toEqual([channelName])

    // 编辑：类型不可改，作用域回显爬虫；改严重级别
    await row.getByRole('button', { name: '编辑' }).click()
    const edlg = dialog(page, '编辑规则')
    await expect(formItem(edlg, '规则类型').locator('.el-select__wrapper')).toHaveClass(/is-disabled/)
    await expect(formItem(edlg, '爬虫').locator('.el-select')).toContainText(spiderName)
    await expect(formItem(edlg, '绑定渠道').locator('.el-select')).toContainText(channelName)
    await chooseOption(page, formItem(edlg, '严重级别').locator('.el-select'), 'critical')
    await edlg.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '规则已更新')
    await expect(row).toContainText('critical')

    // 静默 30 分钟
    await row.getByRole('button', { name: '静默' }).click()
    const sd = dialog(page, '静默规则')
    await formItem(sd, '分钟数').locator('input').fill('30')
    await sd.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '已静默')
    await expect(row).toContainText('剩余')
    await row.getByRole('button', { name: '解除' }).click()
    await expectMessage(page, '已解除静默')
    await expect(row.getByRole('button', { name: '静默' })).toBeVisible()

    // 删除
    await row.getByRole('button', { name: '删除' }).click()
    await confirmBox(page)
    await expectMessage(page, '规则已删除')
    await expect(tableRow(page, ruleName)).toHaveCount(0)
  })

  test('筛选：按规则类型过滤', async ({ adminPage: page, api }) => {
    const teamId = await api.defaultTeamId()
    const zeroName = uniqName('zr')
    await api.post('/alerts/rules', { name: zeroName, rule_type: 'zero_items', team_id: teamId, scope_type: 'team', enabled: false })
    await page.goto('/alerts/rules')
    await chooseOption(page, page.locator('.filters .el-select').filter({ hasText: '规则类型' }), '0 条数据')
    await expect(tableRow(page, zeroName)).toBeVisible()
    // 过滤生效后所有行都是该类型（用可重试断言，避免读到筛选前的列表）
    await expect(page.locator('.el-table__body tr.el-table__row').filter({ hasNotText: '0 条数据' })).toHaveCount(0)
  })
})

test.describe('告警 · 记录', () => {
  test('失败运行触发告警 → mock 收到触发通知 → 确认 → 解决 → 收到恢复通知', async ({ adminPage: page, api }) => {
    const spiderName = uniqIdent('af')
    const seeded = await api.seedProject({ name: uniqName('arec'), spiders: [{ name: spiderName, kind: 'fail' }] })
    const spider = seeded.spiders[spiderName]
    const hook = uniqWebhook('rec')
    const channel = await api.post('/alerts/channels', {
      name: uniqName('rech'), channel_type: 'webhook', team_id: seeded.project.team_id, config: { url: hook.url }
    })
    const ruleName = uniqName('recrule')
    const rule = await api.post('/alerts/rules', {
      name: ruleName, rule_type: 'run_failed', team_id: seeded.project.team_id, scope_type: 'spider',
      spider_id: spider.id, severity: 'critical', notify_on_resolve: true, channel_ids: [channel.id]
    })

    const run = await api.startRun(spider.id)
    const done = await api.waitRun(run.id)
    expect(done.status).toBe('failed')

    // 告警引擎产生记录（触发中）并发送通知
    await poll(async () => api.items(await api.get(`/alerts/records?rule_id=${rule.id}`)).length > 0,
      { timeout: 60_000, what: '告警记录产生' })
    const firing = await waitWebhook(hook.path, (r) => r.body?.event === 'alert.firing')
    expect(firing.body.record.rule_name).toBe(ruleName)
    expect(firing.body.record.severity).toBe('critical')

    await page.goto('/alerts/records')
    const ruleFilter = page.locator('.filters .el-select').filter({ hasText: '规则' }).last()
    await chooseOption(page, ruleFilter, ruleName, ruleName)
    const row = tableRow(page, ruleName)
    await expect(row).toContainText('触发中')
    await expect(row).toContainText('未确认')
    await expect(row).toContainText('critical')
    await expect(page.locator('.el-table__body tr').filter({ hasText: ruleName })).toHaveCount(1)

    await row.getByRole('button', { name: '确认' }).click()
    await expectMessage(page, '已确认')
    await expect(row).toContainText('已确认')

    await row.getByRole('button', { name: '解决' }).click()
    await confirmBox(page)
    await expectMessage(page, '已解决')
    await expect(row).toContainText('已恢复')
    await expect(row.getByRole('button', { name: '解决' })).toHaveCount(0)

    // 规则开启了"恢复时通知"：mock 收到 resolved 通知
    const resolved = await waitWebhook(hook.path, (r) => r.body?.event === 'alert.resolved')
    expect(resolved.body.record.status).toBe('resolved')

    // 状态筛选：已恢复
    await chooseOption(page, page.locator('.filters .el-select').filter({ hasText: '状态' }).first(), '已恢复')
    await expect(tableRow(page, ruleName)).toBeVisible()
    await chooseOption(page, page.locator('.filters .el-select').filter({ hasText: '已恢复' }).first(), '触发中')
    await expect(tableRow(page, ruleName)).toHaveCount(0)
  })

  test('批量确认：勾选两条触发中的记录一起确认', async ({ adminPage: page, api }) => {
    const spiderName = uniqIdent('ab')
    const seeded = await api.seedProject({ name: uniqName('abatch'), spiders: [{ name: spiderName, kind: 'fail' }] })
    const spider = seeded.spiders[spiderName]
    const prefix = uniqName('batch')
    const rules = []
    for (const [i, type] of [['a', 'run_failed'], ['b', 'consecutive_failures']]) {
      rules.push(await api.post('/alerts/rules', {
        name: `${prefix}-${i}`, rule_type: type, team_id: seeded.project.team_id, scope_type: 'spider',
        spider_id: spider.id, config: type === 'consecutive_failures' ? { count: 1 } : undefined
      }))
    }
    const run = await api.startRun(spider.id)
    await api.waitRun(run.id)
    for (const r of rules) {
      await poll(async () => api.items(await api.get(`/alerts/records?rule_id=${r.id}`)).length > 0,
        { timeout: 60_000, what: `规则 ${r.name} 产生告警记录` })
    }

    await page.goto('/alerts/records')
    const mine = page.locator('.el-table__body tr.el-table__row').filter({ hasText: prefix })
    await expect(mine).toHaveCount(2)
    for (let i = 0; i < 2; i++) await mine.nth(i).locator('.el-checkbox').click()
    const batchBtn = page.getByRole('button', { name: /批量确认（2）/ })
    await expect(batchBtn).toBeEnabled()
    await batchBtn.click()
    await expectMessage(page, '已确认 2 条')
    await expect(mine.filter({ hasText: '已确认' })).toHaveCount(2)

    // 清理：手动解决，避免触发中的告警影响其他用例的计数
    for (const r of rules) {
      for (const rec of api.items(await api.get(`/alerts/records?rule_id=${r.id}`))) {
        await api.post(`/alerts/records/${rec.id}/resolve`)
      }
    }
  })
})

// 流程 15（告警静默）：渠道 + "运行失败"规则（冷却 0）→ 界面静默 1 分钟 → 静默期间失败运行不出记录、不发通知
// → 静默到期（列表不再显示静默）→ 再次失败 → 产生记录并发出通知
import { test, expect, expectMessage, formItem, tableRow, poll, sleep, uniqName } from '../fixtures/index.js'
import { uniqIdent, uniqWebhook, webhookRequests, waitWebhook } from '../fixtures/admin-helpers.js'

test('告警静默期间不发通知、静默结束后恢复', async ({ adminPage: page, api }) => {
  test.setTimeout(300_000)
  const spider = uniqIdent('sil')
  const seed = await api.seedProject({ name: uniqName('flow-sil'), spiders: [{ name: spider, kind: 'fail' }] })
  const spiderId = seed.spiders[spider].id
  const hook = uniqWebhook('sil')
  const teamId = await api.defaultTeamId()
  const channel = await api.post('/alerts/channels', { name: uniqName('silch'), channel_type: 'webhook', team_id: teamId, config: { url: hook.url } })
  const ruleName = uniqName('silrule')
  const rule = await api.post('/alerts/rules', {
    name: ruleName, rule_type: 'run_failed', team_id: teamId, scope_type: 'spider', spider_id: spiderId,
    cooldown_minutes: 0, channel_ids: [channel.id]
  })
  const records = async () => api.items(await api.get(`/alerts/records?rule_id=${rule.id}&limit=50`))
    .filter((r) => r.rule_id === rule.id)
  try {
    // 1. 界面静默 1 分钟
    await page.goto('/alerts/rules')
    const row = tableRow(page, ruleName)
    await row.getByRole('button', { name: '静默' }).click()
    const dlg = page.locator('.el-dialog:visible').filter({ hasText: '静默规则' })
    const minutes = formItem(dlg, '分钟数').locator('input')
    await minutes.fill('1')
    await minutes.blur()
    await dlg.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '静默')
    await expect(row.getByRole('button', { name: '解除' })).toBeVisible()
    const silencedAt = Date.now()

    // 2. 静默期间失败：运行失败，但没有告警记录、mock 没收到通知
    const run1 = await api.startRun(spiderId)
    expect((await api.waitRun(run1.id)).status).toBe('failed')
    await sleep(8000) // 告警引擎周期 2 秒：留出几轮评估
    expect(await records()).toHaveLength(0)
    expect(await webhookRequests(hook.path)).toHaveLength(0)

    // 3. 等静默到期：规则列表不再显示静默（出现"静默"按钮）
    await sleep(Math.max(0, silencedAt + 62_000 - Date.now()))
    await expect(async () => {
      await page.reload()
      await expect(tableRow(page, ruleName).getByRole('button', { name: '静默' })).toBeVisible({ timeout: 2000 })
    }).toPass({ timeout: 30_000 })
    expect(api.items(await api.get('/alerts/rules?limit=200')).find((r) => r.id === rule.id).is_silenced).toBe(false)

    // 4. 静默结束后再失败：产生记录并发出通知（针对这次运行）
    const run2 = await api.startRun(spiderId)
    expect((await api.waitRun(run2.id)).status).toBe('failed')
    const firing = await waitWebhook(hook.path, (r) => r.body?.event === 'alert.firing', 60_000)
    expect(firing.body.record.rule_name).toBe(ruleName)
    await poll(async () => (await records()).length >= 1, { what: '静默结束后产生告警记录' })
    await page.goto('/alerts/records')
    await expect(tableRow(page, ruleName)).toBeVisible()
  } finally {
    await api.del(`/alerts/rules/${rule.id}`).catch(() => {})
    await api.del(`/alerts/channels/${channel.id}`).catch(() => {})
  }
})

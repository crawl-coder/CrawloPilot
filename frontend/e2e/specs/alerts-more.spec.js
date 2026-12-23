// 告警（补充）：其他规则类型与作用域（连续失败 + 项目作用域；服务器离线 + 服务器标签作用域）、
// 规则列表的作用域 / 启用状态筛选与启停开关、静默到指定时间；
// 连续失败真实触发 → 告警记录按严重级别 / 确认状态 / 团队 / 时间范围筛选
import { expect, expectMessage, uniqName, dialog, formItem, tableRow, poll } from '../fixtures/index.js'
import { test, uniqIdent, pickOption } from '../fixtures/admin-helpers.js'

function fmt(d) {
  const p = (n) => String(n).padStart(2, '0')
  const t = new Date(d.getTime() + 8 * 3600_000)
  return `${t.getUTCFullYear()}-${p(t.getUTCMonth() + 1)}-${p(t.getUTCDate())} ${p(t.getUTCHours())}:${p(t.getUTCMinutes())}:${p(t.getUTCSeconds())}`
}

/** 时间范围选择器：打开面板，在面板顶部的日期 / 时间输入框里输入，点"确定" */
async function setRange(page, from, to) {
  const panel = page.locator('.el-date-range-picker:visible')
  await expect(async () => {
    await page.locator('.el-date-editor').getByPlaceholder('开始时间').click({ timeout: 2000 })
    await expect(panel).toBeVisible({ timeout: 2000 })
  }).toPass({ timeout: 20_000 })
  const [d1, t1] = fmt(from).split(' ')
  const [d2, t2] = fmt(to).split(' ')
  for (const [ph, v] of [['开始日期', d1], ['开始时间', t1], ['结束日期', d2], ['结束时间', t2]]) {
    const input = panel.getByPlaceholder(ph)
    await input.fill(v)
    await input.press('Enter')
  }
  await panel.locator('.el-picker-panel__footer').getByRole('button', { name: '确定' }).click()
}

test.describe('告警（补充）', () => {
  test('规则：连续失败 + 项目作用域、服务器离线 + 服务器标签作用域；作用域 / 启用筛选；启停开关；静默到指定时间', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('alp'), spiders: [{ name: 'okal', kind: 'ok' }] })
    const r1 = uniqName('cf')
    const r2 = uniqName('off')
    await page.goto('/alerts/rules')

    // 1. 连续失败 + 项目作用域 + 次数 3 + critical + 统计窗口 120
    await page.getByRole('button', { name: '新建规则' }).click()
    let dlg = dialog(page, '新建规则')
    await formItem(dlg, '规则名称').locator('input').fill(r1)
    await pickOption(page, formItem(dlg, '规则类型').locator('.el-select'), '连续失败')
    await pickOption(page, formItem(dlg, '所属团队').locator('.el-select'), '默认团队')
    await dlg.locator('.el-radio-button').filter({ hasText: '项目' }).click()
    await pickOption(page, formItem(dlg, '项目').locator('.el-select'), seed.project.name, seed.project.name)
    const times = formItem(dlg, '连续失败次数').locator('input')
    await times.fill('3')
    await times.blur()
    await pickOption(page, formItem(dlg, '严重级别').locator('.el-select'), 'critical')
    const win = formItem(dlg, '统计窗口(分)').locator('input')
    await win.fill('120')
    await win.blur()
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '规则已创建')
    const rule1 = await poll(async () => api.items(await api.get('/alerts/rules?limit=200')).find((r) => r.name === r1), { what: '规则 1 已创建' })
    expect(rule1).toMatchObject({ rule_type: 'consecutive_failures', scope_type: 'project', severity: 'critical', window_minutes: 120 })
    expect(JSON.stringify(rule1)).toContain('3')

    // 2. 服务器离线 + 服务器标签作用域（标签 e2e=true）
    await page.getByRole('button', { name: '新建规则' }).click()
    dlg = dialog(page, '新建规则')
    await formItem(dlg, '规则名称').locator('input').fill(r2)
    await pickOption(page, formItem(dlg, '规则类型').locator('.el-select'), '服务器离线')
    await pickOption(page, formItem(dlg, '所属团队').locator('.el-select'), '默认团队')
    await dlg.locator('.el-radio-button').filter({ hasText: '服务器标签' }).click()
    const labels = formItem(dlg, '服务器标签')
    await labels.locator('input').nth(0).fill('e2e')
    await labels.locator('input').nth(1).fill('true')
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '规则已创建')
    // 上一条"规则已创建"提示可能还在：以接口结果为准
    const rule2 = await poll(async () => api.items(await api.get('/alerts/rules?limit=200')).find((r) => r.name === r2), { what: '规则 2 已创建' })
    expect(rule2).toMatchObject({ rule_type: 'node_offline', scope_type: 'server_label' })
    expect(JSON.stringify(rule2.scope_ref)).toContain('e2e')

    try {
      // 3. 作用域筛选：服务器标签 → 只有 r2
      await pickOption(page, page.locator('.el-select').filter({ hasText: '作用域' }).first(), '服务器标签')
      await expect(tableRow(page, r2)).toBeVisible()
      await expect(page.locator('.el-table__body tr').filter({ hasText: r1 })).toHaveCount(0)
      await page.getByRole('button', { name: '刷新' }).click()
      await expect(tableRow(page, r2)).toBeVisible()

      // 4. 启停开关：停用 r2 → "已停用"筛选可见，"已启用"筛选不可见
      await tableRow(page, r2).locator('.el-switch').click()
      await poll(async () => api.items(await api.get('/alerts/rules?limit=200')).find((r) => r.id === rule2.id).enabled === false, { what: '规则停用' })
      await pickOption(page, page.locator('.el-select').filter({ hasText: '启用状态' }).first(), '已停用')
      await expect(tableRow(page, r2)).toBeVisible()
      await pickOption(page, page.locator('.el-select').filter({ hasText: '已停用' }).first(), '已启用')
      await expect(page.locator('.el-table__body tr').filter({ hasText: r2 })).toHaveCount(0)

      // 5. 静默到指定时间（r1）：清空筛选后操作
      await page.goto('/alerts/rules')
      await tableRow(page, r1).getByRole('button', { name: '静默' }).click()
      const sdlg = page.locator('.el-dialog:visible').filter({ hasText: '静默规则' })
      await sdlg.locator('.el-radio', { hasText: '到指定时间' }).click()
      const until = new Date(Date.now() + 2 * 3600_000)
      const input = formItem(sdlg, '截止时间').locator('input')
      await input.click()
      await input.fill(fmt(until))
      await input.press('Enter')
      await sdlg.getByRole('button', { name: '确定' }).click()
      await expectMessage(page, '静默')
      await expect(tableRow(page, r1).getByRole('button', { name: '解除' })).toBeVisible()
      const silenced = api.items(await api.get('/alerts/rules?limit=200')).find((r) => r.id === rule1.id)
      expect(silenced.is_silenced).toBe(true)
      const remainH = (new Date(silenced.silenced_until || silenced.silence_until || until) - Date.now()) / 3600_000
      expect(remainH).toBeGreaterThan(1.8)
      expect(remainH).toBeLessThan(2.2)
    } finally {
      await api.del(`/alerts/rules/${rule1.id}`).catch(() => {})
      await api.del(`/alerts/rules/${rule2.id}`).catch(() => {})
    }
  })

  test('连续失败 3 次触发告警 → 记录按严重级别 / 确认状态 / 团队 / 时间范围筛选', async ({ adminPage: page, api }) => {
    test.setTimeout(180_000)
    const spider = uniqIdent('cf')
    const seed = await api.seedProject({ name: uniqName('alcf'), spiders: [{ name: spider, kind: 'fail' }] })
    await api.put(`/spiders/${seed.spiders[spider].id}`, { max_concurrent: 0 })
    const ruleName = uniqName('cfr')
    const teamId = await api.defaultTeamId()
    const rule = await api.post('/alerts/rules', {
      name: ruleName, rule_type: 'consecutive_failures', team_id: teamId, scope_type: 'spider',
      spider_id: seed.spiders[spider].id, threshold: 3, config: { count: 3, threshold: 3 }, cooldown_minutes: 0, severity: 'critical'
    })
    try {
      for (let i = 0; i < 3; i++) await api.waitRun((await api.startRun(seed.spiders[spider].id)).id)
      await poll(async () => api.items(await api.get('/alerts/records?limit=100')).find((r) => r.rule_id === rule.id), { what: '连续失败告警' })

      await page.goto('/alerts/records')
      const row = () => tableRow(page, ruleName)
      await expect(row()).toBeVisible()
      await expect(row()).toContainText('critical')
      // 严重级别：info → 看不到；critical → 看得到
      await pickOption(page, page.locator('.el-select').filter({ hasText: '严重级别' }).first(), 'info')
      await expect(page.locator('.el-table__body tr').filter({ hasText: ruleName })).toHaveCount(0)
      await pickOption(page, page.locator('.el-select').filter({ hasText: 'info' }).first(), 'critical')
      await expect(row()).toBeVisible()
      // 确认状态：已确认 → 看不到；未确认 → 看得到
      await pickOption(page, page.locator('.el-select').filter({ hasText: '确认状态' }).first(), '已确认')
      await expect(page.locator('.el-table__body tr').filter({ hasText: ruleName })).toHaveCount(0)
      await pickOption(page, page.locator('.el-select').filter({ hasText: '已确认' }).first(), '未确认')
      await expect(row()).toBeVisible()
      // 团队：默认团队 → 看得到
      await pickOption(page, page.locator('.el-select').filter({ hasText: '全部团队' }).first(), '默认团队')
      await expect(row()).toBeVisible()
      // 时间范围：明天 → 看不到；最近一小时 → 看得到
      const now = new Date()
      await setRange(page, new Date(now.getTime() + 24 * 3600_000), new Date(now.getTime() + 48 * 3600_000))
      await expect(page.locator('.el-table__body tr').filter({ hasText: ruleName })).toHaveCount(0)
      await setRange(page, new Date(now.getTime() - 3600_000), new Date(now.getTime() + 3600_000))
      await expect(row()).toBeVisible()
      await page.getByRole('button', { name: '刷新' }).click()
      await expect(row()).toBeVisible()
    } finally {
      await api.del(`/alerts/rules/${rule.id}`).catch(() => {})
    }
  })
})

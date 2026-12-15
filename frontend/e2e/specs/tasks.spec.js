// 任务（运行）：列表筛选与自动刷新、运行对话框（目标 / 参数 / env 引用密钥）、
// 运行详情（实时日志 SSE、统计、停止、重试、停止并保留断点 → 从断点继续）
import { expect, expectMessage, uniqName, confirmBox, tableRow, poll, rowWithCell } from '../fixtures/index.js'
import { test, stopIfActive } from '../fixtures/runs-helpers.js'

/** 运行详情页头的状态标签 */
const headerStatus = (page) => page.locator('.el-page-header .el-tag').first()

test.describe('任务管理', () => {
  test('运行对话框：指定服务器 + 爬虫参数 + env 引用密钥 → 详情显示脱敏参数、统计与日志', async ({ adminPage: page, api, stack }) => {
    const seed = await api.seedProject({ name: uniqName('runp'), spiders: [{ name: 'ok', kind: 'ok' }] })
    const spider = seed.spiders.ok
    const secretName = `e2e_tok_${Date.now()}`
    await api.post('/secrets', { name: secretName, value: 'S3cr3t-Value-xyz', team_id: seed.project.team_id, project_id: seed.project.id })

    await page.goto(`/spiders/${spider.id}`)
    await page.getByRole('button', { name: '运行', exact: true }).click()
    const dlg = page.locator('.el-dialog').filter({ hasText: `运行爬虫 - ${spider.name}` })
    await expect(dlg).toBeVisible()

    // 目标：指定服务器 → e2e-local（在线）
    await expect(dlg.getByText('指定服务器')).toBeVisible()
    const serverSelect = dlg.locator('.el-form-item').filter({ hasText: '服务器' }).filter({ hasNotText: '运行目标' }).locator('.el-select').first()
    await serverSelect.click()
    const opt = page.locator('.el-select-dropdown__item:visible').filter({ hasText: stack.serverName }).first()
    await expect(opt).toContainText('在线')
    await opt.click()

    // 爬虫参数（-a）
    await dlg.getByRole('button', { name: '+ 添加参数（-a）' }).click()
    await dlg.getByPlaceholder('如 start_date').fill('e2e_arg')
    await dlg.getByPlaceholder('如 2026-12-01（留空用默认）').fill('hello')
    // 环境变量：一个明文、一个引用密钥
    await dlg.getByRole('button', { name: '+ 添加环境变量' }).click()
    await dlg.getByRole('button', { name: '+ 添加环境变量' }).click()
    const envKeys = dlg.getByPlaceholder('如 API_REGION')
    const envVals = dlg.getByPlaceholder('值，或 secret:<名称>（留空用默认）')
    await envKeys.nth(0).fill('E2E_PLAIN')
    await envVals.nth(0).fill('plain-v')
    await envKeys.nth(1).fill('E2E_TOKEN')
    await envVals.nth(1).fill(`secret:${secretName}`)

    await dlg.getByRole('button', { name: '确认运行' }).click()
    await expect(page).toHaveURL(/\/tasks\/\d+/)
    const runId = Number(page.url().match(/\/tasks\/(\d+)/)[1])

    await expect(headerStatus(page)).toHaveText('成功', { timeout: 90_000 })
    const run = await api.get(`/runs/${runId}`)
    expect(run.target).toEqual({ server_id: stack.serverId })
    expect(run.spider_args).toMatchObject({ e2e_arg: 'hello' })

    // 概览：来源与目标、参数（密钥引用显示 ******，明文原样）
    await expect(page.locator('.el-descriptions').filter({ hasText: '来源与目标' }).or(page.locator('.el-card').filter({ hasText: '来源与目标' })).first()).toContainText(stack.serverName)
    const params = page.locator('.el-card').filter({ hasText: '参数' }).filter({ hasText: '环境变量' })
    await expect(params).toContainText('e2e_arg=hello')
    await expect(params).toContainText('E2E_TOKEN=******')
    await expect(params).toContainText('E2E_PLAIN=plain-v')
    await expect(params).not.toContainText('S3cr3t-Value-xyz')

    // 指标：条目 = 3
    await page.getByRole('tab', { name: '指标' }).click()
    const itemsKpi = page.locator('.kpi').filter({ has: page.locator('.kpi-label', { hasText: /^条目$/ }) })
    await expect(itemsKpi.locator('.kpi-value')).toHaveText('3')

    // 日志：有内容
    await page.getByRole('tab', { name: '日志' }).click()
    await expect(page.locator('.log-box .line').first()).toBeVisible()
  })

  test('运行对话框：选"按标签"未填标签时提示', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('runl'), spiders: [{ name: 'ok', kind: 'ok' }] })
    await page.goto(`/spiders/${seed.spiders.ok.id}`)
    await page.getByRole('button', { name: '运行', exact: true }).click()
    const dlg = page.locator('.el-dialog').filter({ hasText: '运行爬虫 -' })
    await dlg.getByText('按标签').click()
    await expect(dlg.getByText('标签全部匹配')).toBeVisible()
    await dlg.getByRole('button', { name: '确认运行' }).click()
    await expectMessage(page, '请至少填写一个标签')
    await dlg.getByRole('button', { name: '取消' }).click()
    await expect(dlg).toBeHidden()
  })

  test('列表：按爬虫 / 状态 / 触发筛选、重置、统计条', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('flt'), spiders: [{ name: 'okf', kind: 'ok' }, { name: 'failf', kind: 'fail' }] })
    const okRun = await api.startRun(seed.spiders.okf.id)
    const failRun = await api.startRun(seed.spiders.failf.id)
    await api.waitRun(okRun.id)
    const failed = await api.waitRun(failRun.id)
    expect(failed.status).toBe('failed')

    await page.goto('/tasks')
    await expect(page.getByRole('heading', { name: '任务管理' })).toBeVisible()
    await expect(page.locator('.stats-bar')).toContainText('总任务')

    // 按爬虫筛选（爬虫名在不同项目里重复，用 filterable 输入后按项目唯一的 id 校验）
    const spiderSelect = page.locator('.filter-form .el-form-item').filter({ hasText: '爬虫' }).locator('.el-select')
    await spiderSelect.click()
    await page.locator('.el-select-dropdown__item:visible').filter({ hasText: /^failf$/ }).last().click()
    // 选项里可能有同名爬虫（其他用例），以表格结果为准：只剩 failf 的记录
    await expect(rowWithCell(page, failRun.id)).toBeVisible()
    await expect(page.locator('.el-table__body tr').filter({ hasText: 'okf' })).toHaveCount(0)

    await page.getByRole('button', { name: '重置' }).click()
    await expect(tableRow(page, 'okf')).toBeVisible()

    // 按状态筛选：失败
    const statusSelect = page.locator('.filter-form .el-form-item').filter({ hasText: '状态' }).locator('.el-select')
    await statusSelect.click()
    await page.locator('.el-select-dropdown__item:visible').filter({ hasText: /^失败$/ }).click()
    await page.keyboard.press('Escape')
    // 先等筛选结果生效（成功的 okf 记录消失），再检查每一行都是失败
    await expect(page.locator('.el-table__body tr').filter({ hasText: 'okf' })).toHaveCount(0)
    await expect(tableRow(page, 'failf')).toBeVisible()
    const rows = page.locator('.el-table__body-wrapper .el-table__body tr')
    for (const txt of await rows.allInnerTexts()) expect(txt).toContain('失败')

    // 触发：API 触发的运行（本用例都由接口创建 → trigger=api 或 manual）；筛"调度"时本用例的运行不出现
    await page.getByRole('button', { name: '重置' }).click()
    const trigSelect = page.locator('.filter-form .el-form-item').filter({ hasText: '触发' }).locator('.el-select')
    await trigSelect.click()
    await page.locator('.el-select-dropdown__item:visible').filter({ hasText: /^调度$/ }).click()
    await expect(page.locator('.el-table__body tr').filter({ hasText: 'failf' })).toHaveCount(0)

    // 点击 ID 进入详情
    await page.getByRole('button', { name: '重置' }).click()
    await tableRow(page, 'failf').locator('.clickable').click()
    await expect(page).toHaveURL(new RegExp(`/tasks/${failRun.id}$`))
    await expect(headerStatus(page)).toHaveText('失败')
    await expect(page.locator('.el-alert--error')).toBeVisible()
  })

  test('列表：自动刷新与手动刷新显示新运行', async ({ adminPage: page, api }) => {
    test.setTimeout(150_000)
    const seed = await api.seedProject({ name: uniqName('ar'), spiders: [{ name: 'okar', kind: 'ok' }] })
    await page.goto('/tasks')
    await expect(page.getByRole('heading', { name: '任务管理' })).toBeVisible()
    const autoSwitch = page.locator('.auto-refresh .el-switch')
    await expect(autoSwitch).toHaveClass(/is-checked/)

    // 自动刷新（30 秒一次）：页面不动，接口创建的运行会出现在列表里
    const r1 = await api.startRun(seed.spiders.okar.id)
    await expect(tableRow(page, 'okar')).toBeVisible({ timeout: 45_000 })
    await expect(page.locator('.el-table__body tr').filter({ hasText: 'okar' }).first()).toContainText(String(r1.id))

    // 关闭自动刷新后，用"刷新"按钮手动刷新
    await autoSwitch.click()
    await expect(autoSwitch).not.toHaveClass(/is-checked/)
    await api.waitRun(r1.id)
    const r2 = await api.startRun(seed.spiders.okar.id)
    await page.getByRole('button', { name: '刷新' }).click()
    await expect(rowWithCell(page, r2.id).filter({ hasText: 'okar' })).toBeVisible()
    await api.waitRun(r2.id)
  })

  test('运行详情：实时日志（SSE）、停止与结束后统计', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('sse'), spiders: [{ name: 'slowsse', kind: 'slow' }] })
    // LOG_INTERVAL=3：Crawlo 每 3 秒打印一次进度，日志持续增长，便于验证 SSE 实时推送
    const run = await api.startRun(seed.spiders.slowsse.id, { settings: { LOG_INTERVAL: '3' } })
    try {
      await api.waitRun(run.id, ['running'], 60_000)
      await page.goto(`/tasks/${run.id}?tab=logs`)
      await expect(headerStatus(page)).toHaveText('运行中')
      await expect(page.getByText('实时推送中')).toBeVisible()
      // 日志随运行持续增长（SSE 推送，不刷新页面）
      const lines = page.locator('.log-box .line')
      await expect(lines.first()).toBeVisible()
      const n0 = await lines.count()
      await expect.poll(async () => lines.count(), { timeout: 30_000 }).toBeGreaterThan(n0)

      // 停止
      await page.getByRole('button', { name: '停止', exact: true }).click()
      await confirmBox(page, '确定')
      await expectMessage(page, '停止请求已发送')
      await expect(headerStatus(page)).toHaveText('已取消', { timeout: 60_000 })
      await expect(page.getByRole('button', { name: '停止', exact: true })).toHaveCount(0)
      // 已取消可重试（按钮出现）
      await expect(page.getByRole('button', { name: '重试' })).toBeVisible()
      // 停止指令也出现在日志里
      await expect(page.locator('.log-box')).toContainText('收到停止指令')

      // 统计：结束后显示 Crawlo 统计记录（请求 / 条目 > 0）。
      // 注：Agent 只在进程结束时上报统计记录，运行中 KPI 不会实时变化（已记录为已知限制）
      await page.getByRole('tab', { name: '指标' }).click()
      const kpi = (label) => page.locator('.kpi').filter({ has: page.locator('.kpi-label', { hasText: new RegExp(`^${label}$`) }) }).locator('.kpi-value')
      await expect.poll(async () => Number((await kpi('请求').innerText()).replace(/,/g, '')) || 0).toBeGreaterThan(0)
      await expect.poll(async () => Number((await kpi('条目').innerText()).replace(/,/g, '')) || 0).toBeGreaterThan(0)
    } finally {
      await stopIfActive(api, run.id)
    }
  })

  test('列表删除任务；删除最新一条后新建的运行仍能正常执行（回归：SQLite ID 复用）', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('del'), spiders: [{ name: 'okdel', kind: 'ok' }] })
    const r1 = await api.startRun(seed.spiders.okdel.id)
    expect((await api.waitRun(r1.id)).status).toBe('success')

    await page.goto('/tasks')
    const rowOf = (id) => page.locator('.el-table__body-wrapper .el-table__body tr')
      .filter({ has: page.locator('.clickable', { hasText: new RegExp(`^\\s*${id}\\s*$`) }) })
    await expect(rowOf(r1.id)).toBeVisible()
    await rowOf(r1.id).getByRole('button', { name: '删除' }).click()
    await confirmBox(page, '确定')
    await expectMessage(page, '任务删除成功')
    await expect(rowOf(r1.id)).toHaveCount(0)
    expect((await api.raw('GET', `/runs/${r1.id}`)).status).toBe(404)

    // r1 很可能是最新一条：SQLite 会把它的 ID 复用给下一条运行。
    // 修复前：新运行继承旧 run_event / 日志，Agent 以"已在本机结束过"忽略 → 失联（lost）
    const r2 = await api.startRun(seed.spiders.okdel.id)
    const done = await api.waitRun(r2.id)
    expect(done.status).toBe('success')
    expect(done.items).toBe(3)
    await page.goto(`/tasks/${r2.id}?tab=logs`)
    await expect(headerStatus(page)).toHaveText('成功')
    // 日志只有一次"下载代码包 / 启动"（不混入被删运行的日志）
    await expect(page.locator('.log-box .line').filter({ hasText: '[crawlo-agent' }).filter({ hasText: '启动：' })).toHaveCount(1)
  })

  test('运行详情：失败任务重试生成第 2 次尝试', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('rty'), spiders: [{ name: 'failr', kind: 'fail' }] })
    const run = await api.startRun(seed.spiders.failr.id)
    await api.waitRun(run.id)
    await page.goto(`/tasks/${run.id}`)
    await expect(headerStatus(page)).toHaveText('失败')
    await page.getByRole('button', { name: '重试' }).click()
    await expectMessage(page, '重试已提交')
    await expect(page).not.toHaveURL(new RegExp(`/tasks/${run.id}$`))
    const newId = Number(page.url().match(/\/tasks\/(\d+)/)[1])
    expect(newId).toBeGreaterThan(run.id)
    await expect(page.getByText('第 2 次尝试')).toBeVisible()
    await expect(page.getByRole('link', { name: `（重试自 #${run.id}）` })).toBeVisible()
    await expect(headerStatus(page)).toHaveText('失败', { timeout: 60_000 })
    const retry = await api.get(`/runs/${newId}`)
    expect(retry.retry_of_run_id).toBe(run.id)
    expect(retry.trigger).toBe('retry')
  })

  test('断点续爬：停止并保留断点 → 有断点 → 从断点继续', async ({ adminPage: page, api }) => {
    test.setTimeout(180_000)
    const seed = await api.seedProject({ name: uniqName('ckp'), spiders: [{ name: 'slowck', kind: 'slow' }] })
    const sp = seed.spiders.slowck
    await api.patch(`/spiders/${sp.id}`, { checkpoint_enabled: true })
    const run = await api.startRun(sp.id)
    let resumedId = null
    try {
      await api.waitRun(run.id, ['running'], 60_000)
      // 至少抓取几条后再停
      await poll(async () => ((await api.get(`/runs/${run.id}`)).requests || 0) >= 2 || null, { timeout: 30_000, what: '已有请求' }).catch(() => null)
      await page.goto(`/tasks/${run.id}`)
      await expect(headerStatus(page)).toHaveText('运行中')
      await page.getByRole('button', { name: '停止并保留断点' }).click()
      await confirmBox(page, '停止并保留断点')
      await expectMessage(page, '停止并保留断点请求已发送')
      await expect(page.getByText('有断点').first()).toBeVisible({ timeout: 60_000 })
      await expect(headerStatus(page)).toHaveText('已取消')
      await expect(page.locator('.el-descriptions').filter({ hasText: '检查点' }).first()).toContainText('有可用断点')

      await page.getByRole('button', { name: '从断点继续' }).click()
      await expectMessage(page, '已创建续跑任务')
      await expect(page).not.toHaveURL(new RegExp(`/tasks/${run.id}$`))
      resumedId = Number(page.url().match(/\/tasks\/(\d+)/)[1])
      const resumed = await api.get(`/runs/${resumedId}`)
      expect(resumed.resume_from_run_id).toBe(run.id)
      expect(resumed.trigger).toBe('resume')
      await expect(page.locator('.el-descriptions').filter({ hasText: '触发方式' }).first()).toContainText('续跑')
    } finally {
      await stopIfActive(api, run.id)
      if (resumedId) await stopIfActive(api, resumedId)
    }
  })
})

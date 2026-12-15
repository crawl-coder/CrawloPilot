// 流程 8（服务器维护）：服务器设为维护 → 新运行无法派发（指定该服务器时提示拒绝；"任意服务器"时排队不领取）
// → 恢复后派发成功。会短暂改变共享的本机服务器状态，结束时无论成败都恢复为 active。
import { test, expect, poll, sleep, uniqName } from '../fixtures/index.js'
import { switchServerState, runHeaderStatus } from '../fixtures/flow-helpers.js'

test('服务器维护：维护中不派发 → 恢复后派发成功', async ({ adminPage: page, api, stack }) => {
  test.setTimeout(180_000)
  const seed = await api.seedProject({ name: uniqName('flow-mnt'), spiders: [{ name: 'mnt_ok', kind: 'ok' }] })
  const spiderId = seed.spiders.mnt_ok.id
  let queuedRunId
  try {
    // 1. 服务器详情 → 切换为维护
    await page.goto(`/servers/${stack.serverId}`)
    await expect(page.locator('.el-page-header .el-tag').first()).toHaveText('正常')
    await switchServerState(page, '维护')
    expect((await api.get(`/servers/${stack.serverId}`)).admin_state).toBe('maintenance')
    // 服务器列表同样显示维护
    await page.goto('/nodes')
    await expect(page.locator('.el-table__body tr').filter({ hasText: stack.serverName })).toContainText('维护')

    // 2. 运行对话框：指定服务器选不到维护中的 e2e-local，或提交时被拒绝（提示）
    await page.goto(`/spiders/${spiderId}`)
    await page.getByRole('button', { name: '运行', exact: true }).click()
    const dlg = page.locator('.el-dialog:visible').filter({ hasText: '运行爬虫 -' })
    await expect(dlg).toBeVisible()
    const serverSelect = dlg.locator('.el-form-item').filter({ hasText: '服务器' }).filter({ hasNotText: '运行目标' }).locator('.el-select').first()
    await serverSelect.click()
    const opt = page.locator('.el-select-dropdown__item:visible').filter({ hasText: stack.serverName }).first()
    if (await opt.count() && !(await opt.getAttribute('class')).includes('is-disabled')) {
      await opt.click()
      await dlg.getByRole('button', { name: '确认运行' }).click()
      await expect(page.locator('.el-message--error, .el-message--warning').filter({ hasText: /maintenance|维护|不接受新任务/ }).first()).toBeVisible()
    } else {
      await page.keyboard.press('Escape')
    }
    await dlg.getByRole('button', { name: '取消' }).click()
    // 接口层面：指定维护中的服务器 → 409
    const direct = await api.raw('POST', '/runs', { spider_id: spiderId, target: { server_id: stack.serverId } })
    expect(direct.status).toBe(409)

    // 3. "任意服务器"的运行：排队，不被领取
    await page.getByRole('button', { name: '运行', exact: true }).click()
    await dlg.getByText('任意服务器').click()
    await dlg.getByRole('button', { name: '确认运行' }).click()
    await expect(page).toHaveURL(/\/tasks\/\d+/)
    queuedRunId = Number(page.url().match(/\/tasks\/(\d+)/)[1])
    await sleep(8000) // 留出 Agent 至少一轮领取（claim 长轮询 5 秒）的时间
    const queued = await api.get(`/runs/${queuedRunId}`)
    expect(['pending', 'queued']).toContain(queued.status)
    expect(queued.claimed_at).toBeNull()
    await expect(runHeaderStatus(page)).not.toHaveText('成功')

    // 4. 恢复为正常 → 排队的运行被派发并成功
    await page.goto(`/servers/${stack.serverId}`)
    await switchServerState(page, '正常')
    const done = await api.waitRun(queuedRunId)
    expect(done.status).toBe('success')
    expect(done.server_id).toBe(stack.serverId)
    await page.goto(`/tasks/${queuedRunId}`)
    await expect(runHeaderStatus(page)).toHaveText('成功')
  } finally {
    const s = await api.get(`/servers/${stack.serverId}`)
    if (s.admin_state !== 'active') await api.patch(`/servers/${stack.serverId}/admin`, { admin_state: 'active' })
    await poll(async () => (await api.get(`/servers/${stack.serverId}`)).admin_state === 'active', { what: '恢复 active' })
  }
})

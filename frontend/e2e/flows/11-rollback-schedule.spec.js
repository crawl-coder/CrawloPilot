// 流程 11（版本回滚 → 调度触发）：v1 / v2 两个版本（爬虫打印各自的代码标记）→ 当前 v2 时建好调度（停用）
// → 项目版本页回滚到 v1 → 定时任务页启用调度 → 到点自动触发的运行使用回滚后的 v1 代码（调度跟随当前版本）
import crypto from 'node:crypto'
import { test, expect, expectMessage, poll, uniqName } from '../fixtures/index.js'
import { makeZip } from '../fixtures/projects-helpers.js'
import { openTab, revisionRow, confirmMessageBox, scheduleRow } from '../fixtures/flow-helpers.js'

test('版本回滚后，调度触发的运行使用回滚后的版本', async ({ adminPage: page, api }) => {
  test.setTimeout(240_000)
  const spider = `e2e_rb_${crypto.randomBytes(3).toString('hex')}`
  const pkg = `e2e_${crypto.randomBytes(3).toString('hex')}`
  const project = await api.createProject({ name: uniqName('flow-rbs') })
  const v1 = await api.uploadRevision(project.id, makeZip([{ name: spider, kind: 'tagged' }], { pkg, tag: 'v1' }).zip)
  await api.publish(project.id, v1.id)
  const v2 = await api.uploadRevision(project.id, makeZip([{ name: spider, kind: 'tagged' }], { pkg, tag: 'v2' }).zip)
  await api.publish(project.id, v2.id)
  const sp = await poll(async () => (await api.spiders(project.id)).find((s) => s.name === spider), { what: '爬虫发现' })
  // 当前是 v2 时建一次性调度（约 45 秒后触发；先停用，回滚后再启用）
  const sched = await api.post('/schedules', {
    spider_id: sp.id, name: uniqName('rbs'), schedule_type: 'once', run_at: new Date(Date.now() + 45_000).toISOString(),
    enabled: false, target: { any: true }
  })
  try {
    // 1. 版本页回滚到 v1
    await page.goto(`/projects/${project.id}`)
    await openTab(page, '版本')
    await expect(page.locator('.title-tag', { hasText: '当前版本 #2' })).toBeVisible()
    await revisionRow(page, 1).getByRole('button', { name: '回滚到此版本' }).click()
    await confirmMessageBox(page, '回滚到该版本')
    await expectMessage(page, '回滚成功')
    await expect(page.locator('.title-tag', { hasText: '当前版本 #1' })).toBeVisible()

    // 2. 定时任务页启用调度
    await page.goto('/schedules')
    const row = scheduleRow(page, spider)
    await row.locator('.el-switch').click()
    await expect(row.locator('.el-switch')).toHaveClass(/is-checked/)

    // 3. 等调度自动触发 → 运行使用 v1（版本 #1、日志里打印 v1 标记）
    const run = await poll(async () => {
      const items = api.items(await api.get(`/runs?spider_id=${sp.id}&limit=5`))
      return items.find((r) => r.trigger === 'schedule')
    }, { timeout: 90_000, interval: 2000, what: '调度触发的运行' })
    const done = await api.waitRun(run.id)
    expect(done.status).toBe('success')
    expect(done.schedule_id).toBe(sched.id)
    expect(done.revision.seq).toBe(1)
    const logs = await api.get(`/runs/${run.id}/logs?q=E2E_CODE_TAG&limit=50`)
    const text = logs.lines.map((l) => l.text).join('\n')
    expect(text).toContain('E2E_CODE_TAG=v1')
    expect(text).not.toContain('E2E_CODE_TAG=v2')

    // 运行详情：代码版本显示 r1，触发方式为调度
    await page.goto(`/tasks/${run.id}`)
    await expect(page.locator('.el-descriptions').first()).toContainText('r1')
    await expect(page.locator('.el-descriptions').first()).toContainText('调度')
  } finally {
    await api.patch(`/schedules/${sched.id}`, { enabled: false }).catch(() => {})
  }
})

// 任务 / 定时任务的界面细节：列表"保留断点"、详情返回、指标分组卡与无指标提示、日志实时跟随开关、
// 定时任务爬虫名链接、新建定时任务选分布式 + Worker 数
import { expect, uniqName, expectMessage, poll, confirmBox } from '../fixtures/index.js'
import { test, stopIfActive } from '../fixtures/runs-helpers.js'
import { taskRow, openScheduleCreate, scheduleRow } from '../fixtures/flow-helpers.js'
import { uniqIdent } from '../fixtures/admin-helpers.js'

const headerStatus = (page) => page.locator('.el-page-header .el-tag').first()

test.describe('任务 · 界面细节', () => {
  test('运行中：指标来自汇总列、日志"实时跟随"开关（关闭断开推送 / 打开恢复）；列表"保留断点"停止后有断点', async ({ adminPage: page, api }) => {
    test.setTimeout(180_000)
    const seed = await api.seedProject({ name: uniqName('tckp'), spiders: [{ name: 'slowck', kind: 'slow' }] })
    const sp = seed.spiders.slowck
    await api.patch(`/spiders/${sp.id}`, { checkpoint_enabled: true })
    const run = await api.startRun(sp.id)
    try {
      await api.waitRun(run.id, ['running'], 60_000)
      await page.goto(`/tasks/${run.id}`)
      await expect(headerStatus(page)).toHaveText('运行中')

      // 指标页签：运行未结束、没有 Crawlo 统计记录 → 指标来自汇总列
      await page.locator('.el-tabs__item', { hasText: '指标' }).click()
      await expect(page.locator('.source-tip')).toContainText('数据来源：汇总列')

      // 日志页签：实时跟随默认开启（实时推送中）→ 关闭后推送断开 → 再打开恢复
      await page.locator('.el-tabs__item', { hasText: '日志' }).click()
      const viewer = page.locator('.run-log-viewer')
      const follow = viewer.locator('.el-switch', { hasText: '实时跟随' })
      await expect(follow).toHaveClass(/is-checked/)
      await expect(viewer.getByText('实时推送中')).toBeVisible()
      await follow.click()
      await expect(follow).not.toHaveClass(/is-checked/)
      await expect(viewer.getByText('实时推送中')).toBeHidden()
      await follow.click()
      await expect(follow).toHaveClass(/is-checked/)
      await expect(viewer.getByText('实时推送中')).toBeVisible()

      // 列表行操作：保留断点（只对开启断点续爬的运行中任务显示）
      await page.goto('/tasks')
      const row = taskRow(page, run.id)
      await row.getByRole('button', { name: '保留断点' }).click()
      await confirmBox(page, '确定')
      await expectMessage(page, '停止并保留断点请求已发送')
      const done = await api.waitRun(run.id, ['cancelled', 'success', 'failed'], 90_000)
      expect(done.status).toBe('cancelled')
      await poll(async () => (await api.get(`/runs/${run.id}`)).has_checkpoint || null, { timeout: 60_000, what: '断点' })
      await page.goto(`/tasks/${run.id}`)
      await expect(page.getByRole('button', { name: '从断点继续' })).toBeVisible()
    } finally {
      await stopIfActive(api, run.id)
    }
  })

  test('成功运行：指标页签显示结构化指标分组卡；详情"返回"回到任务列表；无 metrics 时显示提示', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('tmet') })
    const run = await api.startRun(seed.spiders.ok.id)
    await api.waitRun(run.id, ['success'])
    await page.goto('/tasks')
    await taskRow(page, run.id).locator('td').first().getByText(String(run.id)).click()
    await expect(page).toHaveURL(new RegExp(`/tasks/${run.id}$`))

    await page.locator('.el-tabs__item', { hasText: '指标' }).click()
    await expect(page.getByText('暂无结构化指标')).toHaveCount(0)
    await expect(page.locator('.source-tip')).toContainText('数据来源')
    const cards = page.locator('.group-card')
    expect(await cards.count()).toBeGreaterThanOrEqual(3)
    for (const title of ['结果', '请求']) {
      await expect(cards.filter({ has: page.locator('.el-card__header', { hasText: new RegExp(`^${title}$`) }) })).toBeVisible()
    }
    // "结果"卡里有条目数（ok 爬虫产出 3 条）
    await expect(cards.filter({ has: page.locator('.el-card__header', { hasText: /^结果$/ }) }).locator('table.kv')).toContainText('3')

    await page.locator('.el-page-header__back').click()
    await expect(page).toHaveURL(/\/tasks(\?|$)/)

    // 无结构化指标提示：后端运行详情总会带 metrics（至少回退到汇总列），这里拦截接口去掉 metrics 验证界面分支
    await page.route(new RegExp(`/api/v1/runs/${run.id}$`), async (route) => {
      const res = await route.fetch()
      const body = await res.json()
      delete body.metrics
      await route.fulfill({ response: res, json: body })
    })
    await page.goto(`/tasks/${run.id}`)
    await page.locator('.el-tabs__item', { hasText: '指标' }).click()
    await expect(page.getByText('暂无结构化指标（运行未结束，或执行方式未上报 Crawlo 统计记录）')).toBeVisible()
    await expect(page.locator('.group-card')).toHaveCount(0)
  })
})

test.describe('定时任务 · 界面细节', () => {
  test('爬虫名链接跳转爬虫详情；新建时选分布式 + Worker 数 → 保存 → 编辑回显', async ({ adminPage: page, api }) => {
    const sp = uniqIdent('sdist')
    const seed = await api.seedProject({ name: uniqName('sdst'), spiders: [{ name: sp, kind: 'ok' }] })
    const dlg = await openScheduleCreate(page, seed.project.name, sp)
    await dlg.getByPlaceholder('如 */5 * * * *（每5分钟）').fill('0 3 1 1 *')
    await expect(dlg.locator('.el-form-item').filter({ hasText: 'Worker 数' })).toHaveCount(0)
    await dlg.locator('.el-radio-button', { hasText: '分布式' }).click()
    await expect(dlg.getByText('分布式按调度创建 N 个 worker 的运行')).toBeVisible()
    const workers = dlg.locator('.el-form-item').filter({ hasText: 'Worker 数' }).locator('input')
    await workers.fill('3')
    await workers.blur()
    await dlg.locator('.el-form-item').filter({ hasText: '立即启用' }).locator('.el-switch').click()
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '定时任务已创建')
    const [sched] = (await api.get('/schedules?limit=200')).filter((s) => s.spider_name === sp)
    try {
      expect(sched).toMatchObject({ mode: 'distributed', worker_count: 3, enabled: false })

      const row = scheduleRow(page, sp)
      await row.getByRole('button', { name: '编辑' }).click()
      const edit = page.locator('.el-dialog').filter({ hasText: '编辑定时任务' })
      await expect(edit.locator('.el-radio-button.is-active')).toContainText(['分布式'])
      await expect(edit.locator('.el-form-item').filter({ hasText: 'Worker 数' }).locator('input')).toHaveValue('3')
      await edit.getByRole('button', { name: '取消' }).click()

      // 爬虫名链接
      await row.locator('.el-link', { hasText: sp }).click()
      await expect(page).toHaveURL(new RegExp(`/spiders/${seed.spiders[sp].id}$`))
      await expect(page.locator('.spider-title')).toHaveText(sp)
    } finally {
      await api.del(`/schedules/${sched.id}`).catch(() => {})
    }
  })
})

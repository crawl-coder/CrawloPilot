// 任务管理（补充）：单机暂停 / 恢复（列表暂停 → 心跳继续 → 详情恢复 → 继续爬完）、列表行内停止 / 重试 / 日志、
// 按服务器 / 创建时间范围筛选、从仪表盘带 ?status= 预填、分页与每页条数
import { expect, expectMessage, confirmBox, rowWithCell, poll } from '../fixtures/index.js'
import { test, stopIfActive } from '../fixtures/runs-helpers.js'
import { uniqIdent, pickOption } from '../fixtures/admin-helpers.js'
import { runHeaderStatus } from '../fixtures/flow-helpers.js'

const filterItem = (page, label) => page.locator('.filter-form .el-form-item').filter({ hasText: label })
const bodyRows = (page) => page.locator('.tasks-container .el-table__body-wrapper .el-table__body tr')

/** 任务列表按（唯一名称的）爬虫筛选 */
async function filterBySpider(page, spiderName) {
  await pickOption(page, filterItem(page, '爬虫').locator('.el-select'), spiderName, spiderName)
}

/** 两位补零的本地时间文本（浏览器时区为 Asia/Shanghai） */
function fmt(d) {
  const p = (n) => String(n).padStart(2, '0')
  const t = new Date(d.getTime() + 8 * 3600_000) // 转为北京时间的"墙上时间"
  return `${t.getUTCFullYear()}-${p(t.getUTCMonth() + 1)}-${p(t.getUTCDate())} ${p(t.getUTCHours())}:${p(t.getUTCMinutes())}:${p(t.getUTCSeconds())}`
}

/** 创建时间范围选择器：直接在开始 / 结束输入框里输入并回车 */
async function setRange(page, from, to) {
  const item = filterItem(page, '创建时间')
  const start = item.getByPlaceholder('开始')
  const end = item.getByPlaceholder('结束')
  await start.click()
  await start.fill(fmt(from))
  await start.press('Enter')
  await end.click()
  await end.fill(fmt(to))
  await end.press('Enter')
  await page.keyboard.press('Escape')
}

test.describe('任务管理（补充）', () => {
  test('单机暂停 / 恢复：列表暂停 → 已暂停且心跳继续 → 详情恢复 → 继续爬完全部页面', async ({ adminPage: page, api }) => {
    test.setTimeout(180_000)
    const name = uniqIdent('pz')
    const { spiders } = await api.seedProject({ name: uniqIdent('pzp'), spiders: [{ name, kind: 'pausable' }] })
    const run = await api.startRun(spiders[name].id)
    try {
      await api.waitRun(run.id, ['running'], 60_000)
      await page.goto('/tasks')
      await filterBySpider(page, name)
      const row = rowWithCell(page, run.id)
      await row.getByRole('button', { name: '暂停' }).click()
      await confirmBox(page)
      await expectMessage(page, '任务已暂停')
      await poll(async () => (await api.get(`/runs/${run.id}`)).status === 'paused', { timeout: 30_000, what: '进入已暂停' })
      await page.getByRole('button', { name: '刷新' }).click()
      await expect(rowWithCell(page, run.id)).toContainText('已暂停')
      await expect(rowWithCell(page, run.id).getByRole('button', { name: '恢复' })).toBeVisible()

      // 暂停期间：心跳照常上报（不会被判失联），日志不再增长
      const before = await api.get(`/runs/${run.id}`)
      const logLines = async () => (await api.get(`/runs/${run.id}/logs?q=E2E_PAGE&limit=1000`)).lines.length
      const pagesBefore = await logLines()
      await poll(async () => (await api.get(`/runs/${run.id}`)).last_heartbeat_at !== before.last_heartbeat_at,
        { timeout: 30_000, what: '暂停期间心跳更新' })
      expect((await api.get(`/runs/${run.id}`)).status).toBe('paused')
      expect(await logLines()).toBe(pagesBefore)

      // 详情页恢复 → 继续运行到成功，12 个页面全部爬到
      await rowWithCell(page, run.id).locator('.clickable').click()
      await expect(runHeaderStatus(page)).toHaveText('已暂停')
      await page.getByRole('button', { name: '恢复', exact: true }).click()
      await expectMessage(page, '任务已恢复')
      const done = await api.waitRun(run.id, ['success', 'failed', 'cancelled', 'lost'], 120_000)
      expect(done.status).toBe('success')
      expect(done.items).toBe(12)
      await page.getByRole('button', { name: '刷新' }).click()
      await expect(runHeaderStatus(page)).toHaveText('成功')
    } finally {
      await stopIfActive(api, run.id)
    }
  })

  test('列表行内操作：停止运行中的任务 → 重试生成新运行 → 日志按钮跳到详情日志页签', async ({ adminPage: page, api }) => {
    const name = uniqIdent('row')
    const { spiders } = await api.seedProject({ name: uniqIdent('rowp'), spiders: [{ name, kind: 'slow' }] })
    const run = await api.startRun(spiders[name].id)
    let retryId
    try {
      await api.waitRun(run.id, ['running'], 60_000)
      await page.goto('/tasks')
      await filterBySpider(page, name)
      await rowWithCell(page, run.id).getByRole('button', { name: '停止', exact: true }).click()
      await confirmBox(page, '确定')
      await expectMessage(page, '任务停止请求已发送')
      await api.waitRun(run.id, ['cancelled', 'success', 'failed'], 60_000)

      await page.getByRole('button', { name: '刷新' }).click()
      await expect(rowWithCell(page, run.id)).toContainText('已取消')
      await rowWithCell(page, run.id).getByRole('button', { name: '重试' }).click()
      await confirmBox(page)
      await expectMessage(page, '重试请求已提交')
      retryId = await poll(async () => {
        const items = api.items(await api.get(`/runs?spider_id=${spiders[name].id}&limit=10`))
        return items.find((r) => r.retry_of_run_id === run.id)?.id
      }, { what: '重试生成的新运行' })
      await page.getByRole('button', { name: '刷新' }).click()
      await expect(rowWithCell(page, retryId)).toBeVisible()
      await stopIfActive(api, retryId)

      await rowWithCell(page, run.id).getByRole('button', { name: '日志' }).click()
      await expect(page).toHaveURL(new RegExp(`/tasks/${run.id}`))
      await expect(page.locator('.el-tabs__item.is-active')).toHaveText('日志')
    } finally {
      await stopIfActive(api, run.id)
      if (retryId) await stopIfActive(api, retryId)
    }
  })

  test('筛选：按服务器、按创建时间范围；从仪表盘带 ?status= 进入时预填状态', async ({ adminPage: page, api, stack }) => {
    const name = uniqIdent('rng')
    const { spiders } = await api.seedProject({ name: uniqIdent('rngp'), spiders: [{ name, kind: 'ok' }] })
    const run = await api.startRun(spiders[name].id)
    await api.waitRun(run.id)

    await page.goto('/tasks')
    await filterBySpider(page, name)
    await expect(rowWithCell(page, run.id)).toBeVisible()

    // 按服务器：本机服务器 → 可见
    await pickOption(page, filterItem(page, '服务器').locator('.el-select'), stack.serverName)
    await expect(rowWithCell(page, run.id)).toBeVisible()
    await expect(rowWithCell(page, run.id)).toContainText(stack.serverName)

    // 时间范围：明天一整天 → 没有记录；覆盖现在的范围 → 可见
    const now = new Date()
    await setRange(page, new Date(now.getTime() + 24 * 3600_000), new Date(now.getTime() + 48 * 3600_000))
    await expect(page.locator('.tasks-container .el-table__empty-text')).toBeVisible()
    await setRange(page, new Date(now.getTime() - 3600_000), new Date(now.getTime() + 3600_000))
    await expect(rowWithCell(page, run.id)).toBeVisible()

    // 重置清空全部筛选
    await page.getByRole('button', { name: '重置' }).click()
    await expect(filterItem(page, '创建时间').getByPlaceholder('开始')).toHaveValue('')

    // 仪表盘卡片跳转时带 ?status=failed：状态下拉预填"失败"
    await page.goto('/tasks?status=failed')
    await expect(filterItem(page, '状态').locator('.el-select')).toContainText('失败')
    for (const txt of await bodyRows(page).allInnerTexts()) expect(txt).toContain('失败')
  })

  test('分页：每页 20 条翻页、切换每页条数', async ({ adminPage: page, api }) => {
    test.setTimeout(180_000)
    // 25 条排队中的运行（按不存在的标签派发，不会被领取），只在本用例的爬虫下翻页；结束时删除
    const name = uniqIdent('pg')
    const { spiders } = await api.seedProject({ name: uniqIdent('pgp'), spiders: [{ name, kind: 'ok' }] })
    const ids = []
    // 爬虫并发上限默认 1：放开（0 = 不限）才能同时排队多条
    await api.put(`/spiders/${spiders[name].id}`, { max_concurrent: 0 })
    try {
      for (let i = 0; i < 25; i++) {
        ids.push((await api.post('/runs', { spider_id: spiders[name].id, target: { labels: { e2e_never: uniqIdent('n') } } })).id)
      }
      await page.goto('/tasks')
      await filterBySpider(page, name)
      const pager = page.locator('.tasks-container .el-pagination')
      await expect(pager.locator('.el-pagination__total')).toContainText('共 25 条')
      await expect(bodyRows(page)).toHaveCount(20)
      await pager.locator('.el-pager li').filter({ hasText: /^2$/ }).click()
      await expect(bodyRows(page)).toHaveCount(5)
      // 最早创建的运行在第 2 页
      await expect(rowWithCell(page, ids[0])).toBeVisible()
      await pickOption(page, pager.locator('.el-pagination__sizes .el-select'), '50条/页')
      await expect(bodyRows(page)).toHaveCount(25)
    } finally {
      for (const id of ids) {
        await stopIfActive(api, id)
        await api.del(`/execution/tasks/${id}`).catch(() => {})
      }
    }
  })
})
